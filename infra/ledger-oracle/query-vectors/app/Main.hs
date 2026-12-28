{-# LANGUAGE DataKinds #-}
{-# LANGUAGE PackageImports #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | query-vectors: see ../../README.md, "State-query vectors".
--
-- Runs cardano-ledger-api 1.15.0.0's own Cardano.Ledger.Api.State.Query
-- functions (and cardano-ledger-shelley 1.20.0.1's PoolRank.percentile' and
-- Shelley.API.Wallet.poolsByTotalStakeFraction) on the requests read from stdin, one request per line, and prints one answer
-- per line. Nothing here re-implements a query: each line decodes its inputs
-- with the ledger's DecCBOR at Conway's eraProtVerHigh, calls the library
-- function and prints the hex of its EncCBOR at the same version.
--
-- Requests:
--
--   <query> <NewEpochState ConwayEra, hex CBOR> <argument>...
--   pct <LogWeight, as the hex bits of a Float>...
--
-- An argument is the hex CBOR of the query's argument ("N" is Nothing); the
-- network argument is 0 (Testnet) or 1 (Mainnet); queryNonMyopicMemberRewards
-- takes maxLovelaceSupply (hex) before its set, and poolsByTotalStakeFraction
-- (GetStakeDistribution2's answer) takes maxLovelaceSupply (hex) alone. A pct answer is the hex bits
-- of the Double. A failing request answers "ERR <the exception's first line>".
module Main (main) where

import Cardano.Ledger.Api.State.Query
import Cardano.Ledger.BaseTypes
import Cardano.Ledger.Binary (DecCBOR, EncCBOR, decodeFull', serialize')
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Core (eraProtVerHigh)
import Cardano.Ledger.Shelley.LedgerState (NewEpochState)
import qualified Cardano.Ledger.Shelley.API.Wallet as Wallet
import Cardano.Ledger.Shelley.PoolRank (Likelihood (..), LogWeight (..), PerformanceEstimate (..), percentile')
import Cardano.Slotting.EpochInfo (fixedEpochInfo)
import Cardano.Slotting.Slot (EpochSize (..))
import Cardano.Slotting.Time (SystemStart (..), mkSlotLength)
import Control.Exception (SomeException, evaluate, try)
import qualified Data.ByteString as BS
import qualified "base16-bytestring" Data.ByteString.Base16 as B16
import qualified Data.ByteString.Char8 as BC
import Data.Maybe (fromJust)
import Data.Ratio ((%))
import qualified Data.Sequence.Strict as SS
import Data.Time.Clock.POSIX (posixSecondsToUTCTime)
import GHC.Float (castDoubleToWord64, castWord32ToFloat)
import Numeric (readHex, showHex)
import System.IO

v :: Version
v = eraProtVerHigh @ConwayEra

hex :: String -> Integer
hex s = case readHex s of
  [(n, "")] -> n
  _ -> error ("not hex: " <> s)

hexBytes :: String -> BS.ByteString
hexBytes = either error id . B16.decode . BC.pack

dec :: forall a. DecCBOR a => String -> a
dec s = either (error . show) id (decodeFull' v (hexBytes s))

enc :: EncCBOR a => a -> String
enc = BC.unpack . B16.encode . serialize' v

-- | Only maxLovelaceSupply is read (getNonMyopicMemberRewards, Wallet.hs:229;
-- getTotalStake, Wallet.hs:207); the other fields are fixed placeholders.
globals :: Integer -> Globals
globals maxSupply =
  Globals
    { epochInfo = fixedEpochInfo (EpochSize 100) (mkSlotLength 1)
    , slotsPerKESPeriod = 1
    , stabilityWindow = 1
    , randomnessStabilisationWindow = 1
    , securityParameter = knownNonZeroBounded @1
    , maxKESEvo = 1
    , quorum = 1
    , maxLovelaceSupply = fromIntegral maxSupply
    , activeSlotCoeff = mkActiveSlotCoeff (fromJust (boundRational (1 % 20)))
    , networkId = Testnet
    , systemStart = SystemStart (posixSecondsToUTCTime 0)
    }

network :: String -> Network
network "0" = Testnet
network "1" = Mainnet
network s = error ("bad network: " <> s)

answer :: [String] -> String
answer ("pct" : ws) =
  let lk = Likelihood (SS.fromList (LogWeight . castWord32ToFloat . fromIntegral . hex <$> ws))
   in showHex (castDoubleToWord64 (unPerformanceEstimate (percentile' lk))) ""
answer (q : nesHex : args) =
  let nes = dec @(NewEpochState ConwayEra) nesHex
   in case (q, args) of
        ("queryStakeSnapshots", ["N"]) -> enc (queryStakeSnapshots nes Nothing)
        ("queryStakeSnapshots", [s]) -> enc (queryStakeSnapshots nes (Just (dec s)))
        ("queryDRepState", [s]) -> enc (queryDRepState nes (dec s))
        ("queryDRepDelegations", [s]) -> enc (queryDRepDelegations nes (dec s))
        ("queryDRepStakeDistr", [s]) -> enc (queryDRepStakeDistr nes (dec s))
        ("queryRegisteredDRepStakeDistr", [s]) -> enc (queryRegisteredDRepStakeDistr nes (dec s))
        ("querySPOStakeDistr", [s]) -> enc (querySPOStakeDistr nes (dec s))
        ("queryCommitteeMembersState", [a, b, c]) ->
          enc (queryCommitteeMembersState (dec a) (dec b) (dec c) nes)
        ("queryStakePoolDelegsAndRewards", [s]) -> enc (queryStakePoolDelegsAndRewards nes (dec s))
        ("queryAccountsDeposits", [s]) -> enc (queryAccountsDeposits nes (dec s))
        ("queryDRepDelegatees", [s]) -> enc (queryDRepDelegatees nes (dec s))
        ("queryPoolState", [n, "N"]) -> enc (queryPoolState nes Nothing (network n))
        ("queryPoolState", [n, s]) -> enc (queryPoolState nes (Just (dec s)) (network n))
        ("queryPoolParameters", [n, s]) -> enc (queryPoolParameters (network n) nes (dec s))
        ("querySetSnapshotStakePoolDistr", [s]) -> enc (querySetSnapshotStakePoolDistr nes (dec s))
        ("queryStakePoolRelays", []) -> enc (queryStakePoolRelays nes)
        ("queryStakePoolDefaultVote", [k]) -> enc (queryStakePoolDefaultVote nes (dec k))
        ("queryNonMyopicMemberRewards", [ms, s]) ->
          enc (queryNonMyopicMemberRewards (globals (hex ms)) nes (dec s))
        ("poolsByTotalStakeFraction", [ms]) ->
          enc (Wallet.poolsByTotalStakeFraction (globals (hex ms)) nes)
        ("queryFuturePParams", []) -> enc (queryFuturePParams nes)
        ("queryCurrentEpochNo", []) -> enc (queryCurrentEpochNo nes)
        ("queryChainAccountState", []) -> enc (queryChainAccountState nes)
        _ -> error ("unknown request: " <> q)
answer _ = error "empty request"

main :: IO ()
main = do
  hSetBuffering stdout LineBuffering
  requests <- lines <$> getContents
  mapM_
    ( \l -> do
        r <- try (evaluate (let s = answer (words l) in length s `seq` s))
        putStrLn $ case r of
          Right s -> s
          Left (e :: SomeException) -> "ERR " <> takeWhile (/= '\n') (show e)
    )
    requests
