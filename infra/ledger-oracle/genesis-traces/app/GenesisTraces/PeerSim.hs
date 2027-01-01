{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE StandaloneDeriving #-}
{-# LANGUAGE TypeApplications #-}
{-# OPTIONS_GHC -Wno-orphans #-}

-- | @genesis-traces peer-sim@ (T2): the upstream Genesis peer-simulator
-- scenarios of ouroboros-consensus-diffusion 5.5.0.0, run case by case with
-- fixed seeds. The CSJ governor's own operation-by-operation answers are
-- @csj-governor@ (T1(e), GenesisTraces/Csj.hs).
--
-- The scenarios are the Genesis 'TestSuite'
-- (@Test/Consensus/Genesis/Tests.hs:48-66@: Uniform, CSJ, GDD,
-- LongRangeAttack, LoE and LoP, each a set of 'ConformanceTest's), keyed by
-- the position of the key in 'getAllKeys' (the suite's own enumeration,
-- @TestSuite/SmallKey.hs:48@). For a key, case @i@ is drawn by the test's
-- 'ctGenerator' with seed @SEED0 + i@ and run with the test's
-- 'ctSchedulerConfig' through 'runGenesisTest'
-- (@Genesis/Setup.hs:157-194@), which is what 'runConformanceTest'
-- (:219-270) runs for each QuickCheck case. The verdict is the test's own:
-- @ctProperty genesisTest stateView .&&. hasOnlyExpectedExceptions
-- stateView@ (:270), evaluated once.
--
-- A record keeps the inputs (the 'GenesisTest': parameters, block tree and
-- point schedule) and what the node under test ended with ('StateView'
-- @svSelectedChain@, @svTipBlock@ and every peer component's result, with
-- the exception it ended on), plus a summary of the 'StateView''s
-- @svTrace@: the CSJ events and the chain-sync and block-fetch client
-- terminations. 'summary' would also keep the GDD's disconnections, the
-- dynamo rotations and the CSJ roles of a scheduler tick (when they change
-- from the last tick's), but none of those reach @svTrace@: only the
-- node's connection threads trace into it (PeerSimulator/Run.hs:530-536 at
-- the pin), while the GDD watcher and the BlockFetch logic trace to
-- @lrTracer@ (:484-505) and the scheduler to the test's own tracer
-- (:646-669), so the frozen records have none of them. The full
-- pretty-printed trace is kept as its SHA-256 only.
module GenesisTraces.PeerSim (runPeerSimList, runPeerSim) where

import Cardano.Ledger.BaseTypes (unNonZero)
import Cardano.Crypto.Hash.Class (hashToTextAsHex, hashWith)
import Cardano.Crypto.Hash.SHA256 (SHA256)
import Control.Exception (SomeException, evaluate, fromException, throwIO, try)
import Control.Monad.Class.MonadAsync (AsyncCancelled (..))

import qualified Data.Aeson as A
import qualified Data.Aeson.KeyMap as KM
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Aeson ((.=))
import qualified Data.List.NonEmpty as NE
import qualified Data.Map.Strict as Map
import Data.Maybe (mapMaybe)
import Data.Ratio (denominator, numerator)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import GenesisTraces.Common
import Cardano.Slotting.Slot (WithOrigin (..))
import Ouroboros.Consensus.Block (GenesisWindow (..), SlotNo (..))
import Ouroboros.Consensus.BlockchainTime (getSlotLength)
import Ouroboros.Consensus.Config.SecurityParam (SecurityParam (..))
import Ouroboros.Consensus.Genesis.Governor (TraceGDDEvent (..))
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client (ChainSyncClientException (..))
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client.Jumping (TraceEventCsj (..), TraceEventDbf (..))
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client.State
  ( ChainSyncJumpingJumperState (..)
  , ChainSyncJumpingState (..)
  )
import Ouroboros.Network.Driver.Limits (ProtocolLimitFailure (..))
import Test.Consensus.BlockTree (BlockTree (..), BlockTreeBranch (..))
import Test.Consensus.Genesis.Setup
  ( AdjustMaxSize (..)
  , AdjustTestCount (..)
  , ConformanceTest (..)
  , runGenesisTest
  )
import Test.Consensus.Genesis.Tests (testSuite)
import Test.Consensus.Genesis.TestSuite (TestSuiteData (..), at)
import Test.Consensus.Genesis.TestSuite.SmallKey (getAllKeys)
import Test.Consensus.PeerSimulator.Config ()
import Test.Consensus.PeerSimulator.StateView
  ( PeerSimulatorResult (..)
  , StateView (..)
  , pscrToException
  )
import Test.Consensus.PeerSimulator.Trace
  ( TraceBlockFetchClientTerminationEvent (..)
  , TraceChainSyncClientTerminationEvent (..)
  , TraceEvent (..)
  , TraceSchedulerEvent (..)
  )
import Test.Consensus.PointSchedule
  ( BlockFetchTimeout (..)
  , CSJParams (..)
  , ChainSyncTimeout (..)
  , GenesisTest (..)
  , GenesisTestFull
  , HasPointScheduleTestParams (..)
  , LoPBucketParams (..)
  , PointSchedule (..)
  , RunGenesisTestResult (..)
  )
import Test.Consensus.PointSchedule.Peers (PeerId (..), Peers (..))
import Test.Consensus.PointSchedule.SinglePeer (SchedulePoint (..))
import qualified Test.QuickCheck as QC
import Test.QuickCheck.Exception (isDiscard)
import Test.QuickCheck.Random (mkQCGen)
import Test.Util.TestBlock (TestBlock)

type Key = Int

suite :: [(Key, TestSuiteData TestBlock)]
suite = zip [0 ..] (map (at (testSuite @TestBlock)) getAllKeys)

-- | The test's tasty path: 'tsPrefix' holds the top-level group first
-- (TestSuite.hs:69-72: 'grouping' conses the outer group at :145, and
-- 'mkTestTrie' nests the head outermost at :169).
nameOf :: TestSuiteData TestBlock -> String
nameOf TestSuiteData{tsPrefix, tsTest} = concatMap (<> "/") tsPrefix <> ctDescription tsTest

-- | The default QuickCheck count (100) and maximum size (100) through the
-- test's own adjustments, as 'runConformanceTest' applies them to tasty's
-- defaults (Setup.hs:243).
adjusted :: ConformanceTest TestBlock -> (Int, Int)
adjusted ConformanceTest{ctAdjustTestCount = AdjustTestCount atc, ctAdjustMaxSize = AdjustMaxSize ams} =
  (atc 100, ams 100)

-- | @peer-sim list@: every key, its test name and its adjusted count and
-- maximum size.
runPeerSimList :: IO ()
runPeerSimList =
  mapM_
    ( \(k, d) ->
        let (n, s) = adjusted (tsTest d)
         in putJsonLine (A.object ["key" .= k, "name" .= nameOf d, "test_count" .= n, "max_size" .= s])
    )
    suite

{-------------------------------------------------------------------------------
  Inputs as JSON
-------------------------------------------------------------------------------}

withOriginBlockJ :: WithOrigin TestBlock -> A.Value
withOriginBlockJ = \case
  Origin -> "origin"
  At b -> blockJ b

schedulePointJ :: SchedulePoint TestBlock -> A.Value
schedulePointJ = \case
  ScheduleTipPoint b -> A.object ["kind" .= ("tip" :: String), "block" .= withOriginBlockJ b]
  ScheduleHeaderPoint b -> A.object ["kind" .= ("header" :: String), "block" .= withOriginBlockJ b]
  ScheduleBlockPoint b -> A.object ["kind" .= ("block" :: String), "block" .= withOriginBlockJ b]

peersJ :: (a -> A.Value) -> Peers a -> A.Value
peersJ f Peers{honestPeers, adversarialPeers} =
  A.toJSON $
    [A.object ["peer" .= show (HonestPeer k), "value" .= f v] | (k, v) <- Map.toList honestPeers]
      <> [A.object ["peer" .= show (AdversarialPeer k), "value" .= f v] | (k, v) <- Map.toList adversarialPeers]

-- The two timeout records of @Test/Consensus/PointSchedule.hs:565-576@
-- (ouroboros-consensus 5.5.0.0) derive no 'Show'; 'genesisTestJ' writes them
-- with 'show' like the other scenario parameters, so derive the stock one.
deriving instance Show BlockFetchTimeout
deriving instance Show ChainSyncTimeout

genesisTestJ :: GenesisTestFull TestBlock -> A.Value
genesisTestJ gt =
  A.object
    [ "k" .= unNonZero (maxRollbacks (gtSecurityParam gt))
    , "genesis_window" .= unGenesisWindow (gtGenesisWindow gt)
    , "forecast_range" .= show (gtForecastRange gt)
    , "delay" .= show (gtDelay gt)
    , "chain_sync_timeouts" .= show (gtChainSyncTimeouts gt)
    , "block_fetch_timeouts" .= show (gtBlockFetchTimeouts gt)
    , "lop" .= A.object ["capacity" .= lbpCapacity lop, "rate" .= [numerator (lbpRate lop), denominator (lbpRate lop)]]
    , "csj_jump_size" .= unSlotNo (csjpJumpSize (gtCSJParams gt))
    , "slot_length" .= nominalPicos (getSlotLength (gtSlotLength gt))
    , "extra_honest_peers" .= gtExtraHonestPeers gt
    , "block_tree"
        .= A.object
          [ "trunk" .= fragJ blockJ (btTrunk tree)
          , "branches"
              .= [ A.object
                     [ "prefix" .= fragJ blockJ (btbPrefix b)
                     , "suffix" .= fragJ blockJ (btbSuffix b)
                     , "trunk_suffix" .= fragJ blockJ (btbTrunkSuffix b)
                     ]
                 | b <- btBranches tree
                 ]
          ]
    , "schedule"
        .= A.object
          [ "peers" .= peersJ (\ps -> A.toJSON [A.object ["time" .= timeJ t, "point" .= schedulePointJ p] | (t, p) <- ps]) (psSchedule sched)
          , "start_order" .= map show (psStartOrder sched)
          , "min_end_time" .= timeJ (psMinEndTime sched)
          ]
    ]
 where
  lop = gtLoPBucketParams gt
  tree = gtBlockTree gt
  sched = gtSchedule gt

{-------------------------------------------------------------------------------
  Results as JSON
-------------------------------------------------------------------------------}

-- | The exceptions 'hasOnlyExpectedExceptions' accepts (Setup.hs:282-300),
-- by name; any other is "unexpected". 'EmptyBucket', 'DensityTooLow' and
-- 'CandidateTooSparse' are 'ChainSyncClientException's
-- (ChainSync/Client.hs), 'ExceededTimeLimit' a 'ProtocolLimitFailure'.
exceptionTag :: SomeException -> String
exceptionTag exn
  | Just EmptyBucket <- fromException exn = "EmptyBucket"
  | Just DensityTooLow <- fromException exn = "DensityTooLow"
  | Just (ExceededTimeLimit _) <- fromException exn = "ExceededTimeLimit"
  | Just AsyncCancelled <- fromException exn = "AsyncCancelled"
  | Just CandidateTooSparse{} <- fromException exn = "CandidateTooSparse"
  | otherwise = "unexpected"

exceptionJ :: SomeException -> A.Value
exceptionJ exn = A.object ["constructor" .= exceptionTag exn, "show" .= show exn]

-- | 'hasOnlyExpectedExceptions' (Setup.hs:282-300), as a 'Bool'.
onlyExpected :: StateView TestBlock -> Bool
onlyExpected StateView{svPeerSimulatorResults} =
  all ((/= "unexpected") . exceptionTag) (mapMaybe (pscrToException . pseResult) svPeerSimulatorResults)

csjRoleJ :: ChainSyncJumpingState m TestBlock -> A.Value
csjRoleJ = \case
  Dynamo{} -> "Dynamo"
  Objector{} -> "Objector"
  Disengaged{} -> "Disengaged"
  Jumper _ st -> case st of
    Happy{} -> "Jumper/Happy"
    LookingForIntersection{} -> "Jumper/LookingForIntersection"
    FoundIntersection{} -> "Jumper/FoundIntersection"

csTermJ :: TraceChainSyncClientTerminationEvent -> String
csTermJ = \case
  TraceExceededSizeLimitCS -> "TraceExceededSizeLimitCS"
  TraceExceededTimeLimitCS -> "TraceExceededTimeLimitCS"
  TraceTerminatedByGDDGovernor -> "TraceTerminatedByGDDGovernor"
  TraceTerminatedByLoP -> "TraceTerminatedByLoP"

bfTermJ :: TraceBlockFetchClientTerminationEvent -> String
bfTermJ = \case
  TraceExceededSizeLimitBF -> "TraceExceededSizeLimitBF"
  TraceExceededTimeLimitBF -> "TraceExceededTimeLimitBF"

-- | The parts of the test node's trace the record keeps. A 'TraceNewTick' is
-- kept only when the CSJ roles differ from the last kept tick's (the first
-- tick is always kept).
traceSummary :: [TraceEvent TestBlock] -> [A.Value]
traceSummary = dedupTicks Nothing . mapMaybe summary
 where
  dedupTicks _ [] = []
  dedupTicks prev (v : vs) = case rolesOf v of
    Nothing -> v : dedupTicks prev vs
    Just roles
      | Just roles == prev -> dedupTicks prev vs
      | otherwise -> v : dedupTicks (Just roles) vs
  rolesOf v = case v of
    A.Object o | KM.lookup "event" o == Just "NewTick" -> KM.lookup "csj_roles" o
    _ -> Nothing

summary :: TraceEvent TestBlock -> Maybe A.Value
summary = \case
  TraceGenesisDDEvent (TraceGDDDisconnected peers) ->
    Just (A.object ["event" .= ("GDDDisconnected" :: String), "peers" .= map show (NE.toList peers)])
  TraceChainSyncClientTerminationEvent p t ->
    Just (A.object ["event" .= ("ChainSyncClientTermination" :: String), "peer" .= show p, "reason" .= csTermJ t])
  TraceBlockFetchClientTerminationEvent p t ->
    Just (A.object ["event" .= ("BlockFetchClientTermination" :: String), "peer" .= show p, "reason" .= bfTermJ t])
  TraceCsjEvent p ev ->
    Just (A.object ["event" .= ("Csj" :: String), "peer" .= show p, "csj" .= show ev])
  TraceDbfEvent (RotatedDynamo from to) ->
    Just (A.object ["event" .= ("RotatedDynamo" :: String), "from" .= show from, "to" .= show to])
  TraceSchedulerEvent (TraceNewTick tick dur _ _ _ jumping) ->
    Just
      ( A.object
          [ "event" .= ("NewTick" :: String)
          , "tick" .= tick
          , "duration" .= picos dur
          , "csj_roles" .= [A.object ["peer" .= show p, "role" .= csjRoleJ s] | (p, s) <- jumping]
          ]
      )
  _ -> Nothing

{-------------------------------------------------------------------------------
  Running
-------------------------------------------------------------------------------}

-- | QuickCheck's verdict on the single case: 'QC.GaveUp' is a case the
-- property discarded (@==>@, e.g. Uniform.hs:119), which QuickCheck does not
-- count as a failure.
verdictTag :: QC.Result -> String
verdictTag = \case
  QC.Success{} -> "holds"
  QC.GaveUp{} -> "discarded"
  _ -> "fails"

-- | @peer-sim run KEY SEED0 COUNT@.
--
-- A draw that evaluates QuickCheck's 'QC.discard' (the generators of
-- LongRangeAttack.hs:73-82 and DensityDisconnect.hs:571-578 discard the trees
-- their property does not apply to) is recorded as @"discarded": true@ with
-- its seed and size and nothing else: QuickCheck counts such a case as
-- discarded (it recognises the exception with 'isDiscard', as here) and
-- draws another, so there is no answer to record.
runPeerSim :: Key -> Int -> Int -> IO ()
runPeerSim key seed0 count = do
  d <- case lookup key suite of
    Just d -> pure d
    Nothing -> fail ("no peer-simulator key " <> show key)
  args <- getProtocolInfoArgs @TestBlock
  let ct = tsTest d
      (_, maxSize) = adjusted ct
  mapM_ (one args d ct maxSize) [0 .. count - 1]
 where
  one args d ct maxSize i = do
    let seed = seed0 + i
        size = sizeAt maxSize count i
        base = ["key" .= key, "name" .= nameOf d, "case" .= i, "seed" .= seed, "size" .= size]
    r <- try (record args ct base (genAt (ctGenerator ct) seed size) seed size)
    case r of
      Right line -> BSL8.putStrLn line
      Left (exn :: SomeException)
        | isDiscard exn -> putJsonLine (A.object (base <> ["discarded" .= True]))
        | otherwise -> throwIO exn

  -- The whole record, encoded and forced, so that a 'QC.discard' anywhere in
  -- the drawn test surfaces here rather than half-way through the output line.
  record args ct base gt seed size = do
    let RunGenesisTestResult{rgtrTrace, rgtrStateView = sv} = runGenesisTest args (ctSchedulerConfig ct) gt
    verdict <-
      QC.quickCheckWithResult
        QC.stdArgs{QC.maxSuccess = 1, QC.chatty = False, QC.replay = Just (mkQCGen seed, size)}
        (ctProperty ct gt sv QC..&&. onlyExpected sv)
    let line =
          A.encode . A.object $
            base
              <> [ "discarded" .= False
                 , "genesis_test" .= genesisTestJ gt
                 , "selected_chain" .= fragJ headerJ (svSelectedChain sv)
                 , "tip_block" .= fmap blockJ (svTipBlock sv)
                 , "peer_results"
                    .= [ A.object
                           [ "peer" .= show (psePeerId r)
                           , "exception" .= fmap exceptionJ (pscrToException (pseResult r))
                           ]
                       | r <- svPeerSimulatorResults sv
                       ]
                 , "only_expected_exceptions" .= onlyExpected sv
                 , "verdict" .= verdictTag verdict
                 , "property_holds" .= QC.isSuccess verdict
                 , "events" .= traceSummary (svTrace sv)
                 , "trace_sha256" .= hashToTextAsHex (hashWith @SHA256 id (TE.encodeUtf8 (T.pack rgtrTrace)))
                 ]
    _ <- evaluate (BSL.length line)
    pure line
