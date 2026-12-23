{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}
{-# LANGUAGE TypeOperators #-}

-- | hfc-history: exports Haskell's hard-fork history answers as JSONL vectors.
--
-- See ../README.md ("HFC history vectors"). Everything that decides an
-- answer is Haskell's, linked from the ouroboros-consensus 5.5.0.0 release
-- that cardano-node 11.2.4 links:
--
-- * the generators 'chooseEras', 'genSummary' and 'genShape' come from
--   @ouroboros-consensus/test/consensus-test/Test/Consensus/HardFork/Infra.hs@,
--   compiled unchanged (the Dockerfile checks its SHA-256); they are the
--   generators of Haskell's own History and Summary property tests;
-- * 'HF.summarize', 'HF.mkUpperBound', 'HF.invariantSummary',
--   'HF.runQueryEraIndexed' and the queries, 'HF.summaryToEpochInfo' and the
--   'Serialise' instances are the library's
--   @Ouroboros.Consensus.HardFork.History.*@.
--
-- This file only picks the query arguments (every slot and epoch up to just
-- past the horizon, the bound times and their neighbours, random times), the
-- transitions and ledger tip given to 'HF.summarize' (Haskell's History test
-- derives them from a generated event chain), a fixed list of hand-written
-- CBOR inputs for the decoders, and the era parameters of the
-- network-shaped summaries; and writes JSON. Every generated case is
-- @unGen gen (mkQCGen seed) size@, so a (seed, size) pair gives the same case
-- on every run.
module Main (main) where

import qualified Codec.CBOR.Read as CR
import qualified Codec.Serialise as S
import Control.Monad (forM_, replicateM)
import Control.Monad.Except (Except, runExcept)
import qualified Data.Aeson as A
import Data.Aeson ((.=))
import Data.Aeson.Types (Pair)
import qualified Data.Aeson.Key as AK
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Fixed (Fixed (..))
import Data.Foldable (toList)
import Data.List (nub, sort)
import Data.Traversable (mapAccumL)
import Data.Proxy (Proxy (..))
import Data.SOP.Counting (AtMost (..), Exactly (..), pattern ExactlyCons, pattern ExactlyNil)
import Data.SOP.Sing (SListI, lengthSList)
import Data.SOP.Strict (index_NS)
import Data.Time.Clock (NominalDiffTime, nominalDiffTimeToSeconds, secondsToNominalDiffTime)
import Data.Version (showVersion)
import Data.Word (Word64)
import Cardano.Slotting.EpochInfo.API
  ( epochInfoEpoch
  , epochInfoFirst
  , epochInfoSize
  , epochInfoSlotLength
  , epochInfoSlotToRelativeTime
  )
import Ouroboros.Consensus.Block
  ( EpochNo (..)
  , EpochSize (..)
  , GenesisWindow (..)
  , SlotNo (..)
  , WithOrigin (..)
  )
import Ouroboros.Consensus.BlockchainTime
  ( RelativeTime (..)
  , SlotLength
  , getSlotLength
  , slotLengthFromMillisec
  , slotLengthFromSec
  )
import qualified Ouroboros.Consensus.HardFork.History as HF
import System.Environment (getArgs)
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdout)
import System.Info (compilerName, fullCompilerVersion)
import Test.Consensus.HardFork.Infra (Eras (..), chooseEras, genShape, genSummary)
import Test.QuickCheck
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Random (mkQCGen)

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

-- | Every package whose code decides a case, as cabal linked it.
linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("cardano-slotting", VERSION_cardano_slotting)
  , ("serialise", VERSION_serialise)
  , ("QuickCheck", VERSION_QuickCheck)
  , ("splitmix", VERSION_splitmix)
  , ("sop-extras", VERSION_sop_extras)
  , ("aeson", VERSION_aeson)
  , ("time", VERSION_time)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  JSON form (README.md, "HFC history vectors"; the .meta.json files repeat it)
-------------------------------------------------------------------------------}

hex :: BS.ByteString -> String
hex = BS8.unpack . B16.encode

ser :: S.Serialise a => a -> String
ser = hex . BSL.toStrict . S.serialise

-- | A 'NominalDiffTime' as its exact number of picoseconds (it is a 'Pico').
ndtPs :: NominalDiffTime -> Integer
ndtPs t = let MkFixed i = nominalDiffTimeToSeconds t in i

psNdt :: Integer -> NominalDiffTime
psNdt = secondsToNominalDiffTime . MkFixed

relPs :: RelativeTime -> Integer
relPs (RelativeTime t) = ndtPs t

slPs :: SlotLength -> Integer
slPs = ndtPs . getSlotLength

-- | The answer of a query: @null@ (PastHorizonException) or
-- @[era index, value]@ ('HF.runQueryEraIndexed').
answer :: HF.Summary xs -> HF.Qry a -> (a -> A.Value) -> A.Value
answer s q f = case HF.runQueryEraIndexed q s of
  Left _ -> A.Null
  Right r -> A.toJSON [A.toJSON (index_NS (HF.eraIndexedToNS r)), f (HF.forgetEraIndex r)]

-- | An 'EpochInfo' answer: @null@ (PastHorizonException) or the value.
epochInfoAnswer :: Except HF.PastHorizonException a -> (a -> A.Value) -> A.Value
epochInfoAnswer m f = either (const A.Null) f (runExcept m)

-- | The last slot, epoch and time worth asking about: the end of the last
-- era, or three epochs into an unbounded one.
horizon :: HF.Summary xs -> (Word64, Word64, Integer)
horizon (HF.Summary ne) = case HF.eraEnd lastEra of
  HF.EraEnd b -> (unSlotNo (HF.boundSlot b), unEpochNo (HF.boundEpoch b), relPs (HF.boundTime b))
  HF.EraUnbounded ->
    ( unSlotNo (HF.boundSlot st) + 3 * z
    , unEpochNo (HF.boundEpoch st) + 3
    , relPs (HF.boundTime st) + fromIntegral (3 * z) * slPs (HF.eraSlotLength params)
    )
 where
  lastEra = last (toList ne)
  st = HF.eraStart lastEra
  params = HF.eraParams lastEra
  z = unEpochSize (HF.eraEpochSize params)

-- | Every bound of the summary (era starts and bounded ends).
bounds :: HF.Summary xs -> [HF.Bound]
bounds (HF.Summary ne) =
  concat [HF.eraStart e : [b | HF.EraEnd b <- [HF.eraEnd e]] | e <- toList ne]

-- | The summary's bytes, 'HF.invariantSummary' and the answers of every
-- query at the given arguments.
summaryFields ::
  forall xs. SListI xs => HF.Summary xs -> [Word64] -> [Word64] -> [Integer] -> [Pair]
summaryFields s slots epochs times =
  [ "n_eras" .= lengthSList (Proxy :: Proxy xs)
  , "summary" .= ser s
  , "invariant" .= either Just (const Nothing) (runExcept (HF.invariantSummary s))
  , "slots" .= map slotRow slots
  , "epochs" .= map epochRow epochs
  , "times" .= map timeRow times
  ]
 where
  ei = HF.summaryToEpochInfo s
  slotRow w =
    let sl = SlotNo w
     in A.toJSON
          [ A.toJSON w
          , answer s (HF.slotToEpoch sl) (\(EpochNo e, a, b) -> A.toJSON [e, a, b])
          , answer s (HF.slotToEpoch' sl) (\(EpochNo e, a) -> A.toJSON [e, a])
          , answer s (HF.slotToWallclock sl) (\(t, l) -> A.toJSON [relPs t, slPs l])
          , answer s (HF.slotToSlotLength sl) (A.toJSON . slPs)
          , answer s (HF.qryFromExpr (HF.slotToGenesisWindow sl)) (A.toJSON . unGenesisWindow)
          , epochInfoAnswer (epochInfoEpoch ei sl) (A.toJSON . unEpochNo)
          , epochInfoAnswer (epochInfoSlotToRelativeTime ei sl) (A.toJSON . relPs)
          , epochInfoAnswer (epochInfoSlotLength ei sl) (A.toJSON . slPs)
          ]
  epochRow w =
    let e = EpochNo w
     in A.toJSON
          [ A.toJSON w
          , answer s (HF.epochToSlot e) (\(SlotNo x, EpochSize z) -> A.toJSON [x, z])
          , answer s (HF.epochToSlot' e) (\(SlotNo x) -> A.toJSON x)
          , answer s (HF.epochToSize e) (A.toJSON . unEpochSize)
          , epochInfoAnswer (epochInfoFirst ei e) (A.toJSON . unSlotNo)
          , epochInfoAnswer (epochInfoSize ei e) (A.toJSON . unEpochSize)
          ]
  timeRow p =
    A.toJSON
      [ A.toJSON p
      , answer
          s
          (HF.wallclockToSlot (RelativeTime (psNdt p)))
          (\(SlotNo x, a, b) -> A.toJSON [A.toJSON x, A.toJSON (ndtPs a), A.toJSON (ndtPs b)])
      ]

-- | Query arguments for a generated summary: every slot and epoch up to two
-- past the horizon, every bound time and its picosecond neighbours, and 40
-- random times (half at millisecond, half at picosecond resolution) up to
-- ten seconds past the horizon.
genArguments :: HF.Summary xs -> Gen ([Word64], [Word64], [Integer])
genArguments s = do
  let (hs, he, ht) = horizon s
      top = ht + 10 * 10 ^ (12 :: Int)
      edges = concat [[t - 1, t, t + 1] | b <- bounds s, let t = relPs (HF.boundTime b)]
  ms <- replicateM 20 ((* 10 ^ (9 :: Int)) <$> choose (0, top `div` 10 ^ (9 :: Int)))
  ps <- replicateM 20 (choose (0, top))
  pure ([0 .. hs + 2], [0 .. he + 2], nub (sort (filter (>= 0) (edges <> ms <> ps))))

caseHead :: Int -> Int -> [Pair]
caseHead seed size = ["seed" .= seed, "size" .= size]

nErasOf :: forall xs. SListI xs => Eras xs -> Int
nErasOf _ = lengthSList (Proxy :: Proxy xs)

{-------------------------------------------------------------------------------
  Generated summaries (genSummary) and summarize (genShape)
-------------------------------------------------------------------------------}

-- | A 'HF.Summary' from Haskell's own 'genSummary' (Infra.hs), the generator
-- of Test.Consensus.HardFork.Summary.
summaryCase :: Int -> Int -> A.Value
summaryCase seed size = unGen gen (mkQCGen seed) size
 where
  gen = chooseEras $ \eras -> do
    s <- genSummary eras
    (slots, epochs, times) <- genArguments s
    pure $ A.object (caseHead seed size <> summaryFields s slots epochs times)

shapeList :: HF.Shape xs -> [HF.EraParams]
shapeList (HF.Shape e) = go e
 where
  go :: Exactly ys HF.EraParams -> [HF.EraParams]
  go ExactlyNil = []
  go (ExactlyCons p rest) = p : go rest

-- | Transitions from a list of epochs (at most one fewer than the eras).
mkTransitions :: HF.Shape xs -> [Word64] -> Maybe (HF.Transitions xs)
mkTransitions (HF.Shape (ExactlyCons _ rest)) es = Just (HF.Transitions (go rest es))
 where
  go :: Exactly ys HF.EraParams -> [Word64] -> AtMost ys EpochNo
  go _ [] = AtMostNil
  go ExactlyNil _ = AtMostNil
  go (ExactlyCons _ r) (e : es') = AtMostCons (EpochNo e) (go r es')
mkTransitions (HF.Shape ExactlyNil) _ = Nothing

tipJ :: WithOrigin SlotNo -> A.Value
tipJ Origin = A.Null
tipJ (NotOrigin (SlotNo s)) = A.toJSON s

-- | 'HF.summarize' of a shape from Haskell's own 'genShape' (Infra.hs, the
-- generator of Test.Consensus.HardFork.History), strictly increasing
-- transition epochs for a prefix of the eras and a ledger tip (Origin in a
-- fifth of the cases); then the same queries as 'summaryCase'.
summarizeCase :: Int -> Int -> A.Value
summarizeCase seed size = unGen gen (mkQCGen seed) size
 where
  gen = chooseEras $ \eras -> do
    shape <- genShape eras
    k <- choose (0, nErasOf eras - 1)
    gaps <- replicateM k (choose (1, 10))
    let epochs = drop 1 (scanl (+) 0 gaps)
    tip <- frequency [(1, pure Origin), (4, NotOrigin . SlotNo <$> choose (0, 200))]
    case mkTransitions shape epochs of
      Nothing -> error "summarizeCase: empty shape"
      Just transitions -> do
        let s = HF.summarize tip shape transitions
        (slots, es, times) <- genArguments s
        pure $
          A.object $
            caseHead seed size
              <> [ "shape" .= map ser (shapeList shape)
                 , "transitions" .= epochs
                 , "ledger_tip" .= tipJ tip
                 ]
              <> summaryFields s slots es times

{-------------------------------------------------------------------------------
  Mutated summaries (invariantSummary verdicts)
-------------------------------------------------------------------------------}

-- | One field of one era of a 'genSummary' value moved by a small amount (or
-- an era end made unbounded, or an era collapsed to zero length), and
-- 'HF.invariantSummary''s verdict on the result. 'genSummary' only makes
-- valid summaries; these are the inputs that reach the failure branches.
-- Slots and epochs are 'Word64', so moving 0 down wraps, as in Haskell.
invariantCase :: Int -> Int -> A.Value
invariantCase seed size = unGen gen (mkQCGen seed) size
 where
  gen = chooseEras $ \eras -> do
    HF.Summary ne <- genSummary eras
    let n = nErasOf eras
    target <- choose (0, n - 1)
    delta <- elements [-10, -2, -1, 1, 2, 10 :: Integer]
    field <- elements mutations
    let mut e = snd (field delta e)
        label = fst (field delta (head (toList ne)))
        ne' = snd (mapAccumL (\i e -> (i + 1, if i == target then mut e else e)) (0 :: Int) ne)
        s' = HF.Summary ne'
    pure $
      A.object
        ( caseHead seed size
            <> [ "n_eras" .= n
               , "era" .= target
               , "mutation" .= label
               , "delta" .= delta
               , "summary" .= ser s'
               , "invariant" .= either Just (const Nothing) (runExcept (HF.invariantSummary s'))
               ]
        )
  mutations :: [Integer -> HF.EraSummary -> (String, HF.EraSummary)]
  mutations =
    [ \d e -> ("start_time", e {HF.eraStart = moveTime d (HF.eraStart e)})
    , \d e -> ("start_slot", e {HF.eraStart = moveSlot d (HF.eraStart e)})
    , \d e -> ("start_epoch", e {HF.eraStart = moveEpoch d (HF.eraStart e)})
    , \d e -> ("end_time", e {HF.eraEnd = onEnd (moveTime d) (HF.eraEnd e)})
    , \d e -> ("end_slot", e {HF.eraEnd = onEnd (moveSlot d) (HF.eraEnd e)})
    , \d e -> ("end_epoch", e {HF.eraEnd = onEnd (moveEpoch d) (HF.eraEnd e)})
    , \_ e -> ("end_unbounded", e {HF.eraEnd = HF.EraUnbounded})
    , \_ e -> ("zero_length", e {HF.eraEnd = HF.EraEnd (HF.eraStart e)})
    , \d e ->
        ( "epoch_size"
        , e
            { HF.eraParams =
                (HF.eraParams e)
                  {HF.eraEpochSize = EpochSize (wrap d (unEpochSize (HF.eraEpochSize (HF.eraParams e))))}
            }
        )
    ]
  onEnd f (HF.EraEnd b) = HF.EraEnd (f b)
  onEnd _ HF.EraUnbounded = HF.EraUnbounded
  wrap :: Integer -> Word64 -> Word64
  wrap d w = fromInteger ((toInteger w + d) `mod` 2 ^ (64 :: Int))
  moveTime d b =
    let t = relPs (HF.boundTime b) + d * 10 ^ (12 :: Int)
     in b {HF.boundTime = RelativeTime (psNdt (max 0 t))}
  moveSlot d b = b {HF.boundSlot = SlotNo (wrap d (unSlotNo (HF.boundSlot b)))}
  moveEpoch d b = b {HF.boundEpoch = EpochNo (wrap d (unEpochNo (HF.boundEpoch b)))}

{-------------------------------------------------------------------------------
  Network-shaped summaries (fixed inputs)
-------------------------------------------------------------------------------}

type Seven = '[(), (), (), (), (), (), ()]

-- | The seven Byron..Conway 'HF.EraParams' from a Byron and a Shelley-based value.
sevenShape :: HF.EraParams -> HF.EraParams -> HF.Shape Seven
sevenShape b s =
  HF.Shape $
    ExactlyCons b $
      ExactlyCons s $
        ExactlyCons s $
          ExactlyCons s $
            ExactlyCons s $
              ExactlyCons s $
                ExactlyCons s ExactlyNil

-- | @byronEraParams@ (Byron/Ledger/Ledger.hs:326-336) for k = 2160 and a
-- 20 s slot: epoch 10k, safe zone and genesis window 2k.
byronK2160 :: HF.EraParams
byronK2160 =
  HF.EraParams (EpochSize 21600) (slotLengthFromSec 20) (HF.StandardSafeZone 4320) (GenesisWindow 4320) HF.NoPerasEnabled

-- | @shelleyEraParams@ (Shelley/Ledger/Ledger.hs:164-181) for epoch length
-- 432000, a 1 s slot, k = 2160 and f = 1/20: safe zone and genesis window
-- @computeStabilityWindow k f@ = 3k/f = 129600; no Peras before Dijkstra.
shelleyK2160 :: HF.EraParams
shelleyK2160 =
  HF.EraParams (EpochSize 432000) (slotLengthFromSec 1) (HF.StandardSafeZone 129600) (GenesisWindow 129600) HF.NoPerasEnabled

-- | Every era at epoch 0 (all @Test*HardForkAtEpoch: 0@), as on a devnet;
-- k = 10, f = 1/10, a 100 ms Shelley slot and a 500-slot epoch.
devnetByron, devnetShelley :: HF.EraParams
devnetByron =
  HF.EraParams (EpochSize 100) (slotLengthFromSec 20) (HF.StandardSafeZone 20) (GenesisWindow 20) HF.NoPerasEnabled
devnetShelley =
  HF.EraParams (EpochSize 500) (slotLengthFromMillisec 100) (HF.StandardSafeZone 300) (GenesisWindow 300) HF.NoPerasEnabled

-- | Arguments around every bound and the horizon.
netArguments :: HF.Summary xs -> ([Word64], [Word64], [Integer])
netArguments s = (slots, epochs, times)
 where
  bs = bounds s <> [hb]
  (hs, he, ht) = horizon s
  hb = HF.Bound (RelativeTime (psNdt ht)) (SlotNo hs) (EpochNo he) 0
  slots = nub (sort [fromIntegral x | b <- bs, d <- [-3 .. 3 :: Integer], let x = fromIntegral (unSlotNo (HF.boundSlot b)) + d, x >= 0])
  epochs = nub (sort [fromIntegral x | b <- bs, d <- [-2 .. 2 :: Integer], let x = fromIntegral (unEpochNo (HF.boundEpoch b)) + d, x >= 0])
  half = 5 * 10 ^ (11 :: Int)
  times = nub (sort [x | b <- bs, let t = relPs (HF.boundTime b), d <- [-half, -1, 0, 1, half, 39 * half], let x = t + d, x >= 0])

networkCase :: String -> HF.Shape Seven -> [Word64] -> WithOrigin SlotNo -> A.Value
networkCase name shape epochs tip = case mkTransitions shape epochs of
  Nothing -> error "networkCase: empty shape"
  Just transitions ->
    let s = HF.summarize tip shape transitions
        (slots, es, times) = netArguments s
     in A.object $
          [ "name" .= name
          , "shape" .= map ser (shapeList shape)
          , "transitions" .= epochs
          , "ledger_tip" .= tipJ tip
          ]
            <> summaryFields s slots es times

-- | Era parameters and transition epochs shaped like the public networks
-- (inputs only: the network's real era history is checked live, plan module
-- 3.17). Byron→Shelley at epoch 208 (mainnet, slot 4492800) and 4 (preprod,
-- slot 86400).
networkCases :: [A.Value]
networkCases =
  [ networkCase "mainnet-shaped" (sevenShape byronK2160 shelleyK2160) [208, 236, 251, 290, 365, 507] (NotOrigin (SlotNo 175000000))
  , networkCase "preprod-shaped" (sevenShape byronK2160 shelleyK2160) [4, 5, 6, 7, 12, 163] (NotOrigin (SlotNo 115000000))
  , networkCase "preprod-shaped-byron-tip" (sevenShape byronK2160 shelleyK2160) [] (NotOrigin (SlotNo 80000))
  , networkCase "preprod-shaped-shelley-known" (sevenShape byronK2160 shelleyK2160) [4] (NotOrigin (SlotNo 85000))
  , networkCase "devnet-shaped" (sevenShape devnetByron devnetShelley) [0, 0, 0, 0, 0, 0] (NotOrigin (SlotNo 1234))
  , networkCase "devnet-shaped-origin" (sevenShape devnetByron devnetShelley) [0, 0, 0, 0, 0, 0] Origin
  ]

{-------------------------------------------------------------------------------
  Decoder verdicts on hand-written bytes
-------------------------------------------------------------------------------}

-- | Haskell's verdict on the bytes: the 'Serialise' decoder run by cborg's
-- 'CR.deserialiseFromBytes', so trailing bytes after a complete value are
-- reported (@leftover@) rather than judged. @ok@ is the decoder's verdict,
-- @reencode@ the 'Serialise' encoding of the value, and @whole_ok@ the
-- verdict of 'S.deserialiseOrFail' on the whole input (trailing bytes
-- included).
verdict :: forall a. S.Serialise a => Proxy a -> String -> String -> A.Value
verdict _ ty input =
  A.object
    [ "type" .= ty
    , "input" .= input
    , "ok" .= either (const False) (const True) result
    , "reencode" .= either (const Nothing) (Just . ser . snd) result
    , "leftover" .= either (const Nothing) (Just . hex . BSL.toStrict . fst) result
    , "whole_ok" .= either (const False) (const True) (S.deserialiseOrFail @a (BSL.fromStrict bytes))
    ]
 where
  bytes = either error id (B16.decode (BS8.pack input))
  result = CR.deserialiseFromBytes (S.decode @a) (BSL.fromStrict bytes)

codecCases :: [A.Value]
codecCases =
  map (verdict (Proxy @HF.Bound) "bound") boundInputs
    <> map (verdict (Proxy @HF.SafeZone) "safe_zone") safeZoneInputs
    <> map (verdict (Proxy @HF.EraParams) "era_params") eraParamsInputs
    <> map (verdict (Proxy @HF.EraEnd) "era_end") eraEndInputs
    <> map (verdict (Proxy @HF.EraSummary) "era_summary") eraSummaryInputs
    <> map (verdict (Proxy @(HF.Summary '[()])) "summary_1") summaryInputs
    <> map (verdict (Proxy @(HF.Summary '[(), ()])) "summary_2") summaryInputs
    <> map (verdict (Proxy @(HF.Summary Seven)) "summary_7") summaryInputs
 where
  params = "8418641903e88300148100" <> "14"
  bound0 = "8400000000"
  boundT = "841b0018de76816d80001903e80a00"
  es1 = "83" <> bound0 <> boundT <> params
  es2 = "83" <> boundT <> "f6" <> params
  boundInputs =
    [ bound0
    , "83000000"
    , "850000000000"
    , "820000"
    , "9f00000000ff"
    , "84c2410100" <> "0000"
    , "84c240000000"
    , boundT
    , "8420000000"
    , "8400180000" <> "00"
    , "84003a0000000000" <> "00"
    , "84000000"
    , "84001bffffffffffffffff0000"
    , "8400c249010000000000000000" <> "0000"
    , "8400000000" <> "00"
    , "830000"
    ]
  safeZoneInputs =
    [ "8300148100"
    , "830014820105"
    , "8101"
    , "820100"
    , "8301148100"
    , "8300148101"
    , "830014820005"
    , "80"
    , "831800148100"
    , "831901008100"
    , "8100"
    , "8300c2410581" <> "00"
    , "83001b00000001000000008100"
    ]
  eraParamsInputs =
    [ params
    , "8518641907d08300182281001822185a"
    , "8318641907d08300148100"
    , "8618641907d0830014810014" <> "0101"
    , "8401c241058101" <> "01"
    , "8401208101" <> "01"
    , "84011903e9810101"
    , "84001903e8810100"
    , "8401fb3ff00000000000008101" <> "01"
    , "9f0101810101ff"
    ]
  eraEndInputs = ["f6", bound0, "f7", "80", boundT]
  eraSummaryInputs =
    [ es1
    , es2
    , "84" <> bound0 <> "f6" <> params <> "00"
    , "9f" <> bound0 <> "f6" <> params <> "ff"
    , "83" <> bound0 <> "f7" <> params
    , "83" <> bound0 <> "f6" <> "83186419" <> "1b58" <> "8101"
    ]
  summaryInputs =
    [ "9f" <> es1 <> es2 <> "ff"
    , "82" <> es1 <> es2
    , "81" <> es1
    , "80"
    , "9fff"
    , "83" <> es1 <> es2 <> es2
    , "9f" <> es1 <> es2 <> "00ff"
    , "9f" <> es1 <> es2 <> "ff00"
    , "9f" <> es1 <> es2 <> es2 <> es2 <> es2 <> es2 <> es2 <> es2 <> "ff"
    ]

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

-- | Case @i@ uses seed @seed0 + i@ and size @i mod sizes@.
emit :: (Int -> Int -> A.Value) -> Int -> Int -> Int -> IO ()
emit mk seed0 count sizes =
  forM_ [0 .. count - 1] $ \i ->
    BSL8.putStrLn (A.encode (mk (seed0 + i) (i `mod` sizes)))

usage :: IO a
usage = do
  hPutStrLn stderr $
    unlines
      [ "usage: hfc-history --version"
      , "       hfc-history version --json"
      , "       hfc-history (summary|summarize|invariant) SEED COUNT SIZES"
      , "       hfc-history (network|codec)"
      ]
  exitWith (ExitFailure 64)

main :: IO ()
main = do
  hSetBinaryMode stdout True
  args <- getArgs
  case args of
    ["--version"] -> do
      putStrLn ("hfc-history for cardano-node 11.2.4 (" <> compilerVersion <> ")")
      mapM_ (\(p, v) -> putStrLn (p <> " " <> v)) linkedVersions
    ["version", "--json"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "compiler" .= compilerVersion
          , "packages" .= A.object [AK.fromString p .= v | (p, v) <- linkedVersions]
          ]
    ["summary", s, c, z] -> emit summaryCase (read s) (read c) (read z)
    ["summarize", s, c, z] -> emit summarizeCase (read s) (read c) (read z)
    ["invariant", s, c, z] -> emit invariantCase (read s) (read c) (read z)
    ["network"] -> mapM_ (BSL8.putStrLn . A.encode) networkCases
    ["codec"] -> mapM_ (BSL8.putStrLn . A.encode) codecCases
    _ -> usage
