{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}

-- | @genesis-traces gsm@ (T1(c)): the Genesis State Machine of
-- ouroboros-consensus-diffusion 5.5.0.0
-- (@Ouroboros/Consensus/Node/GSM.hs@, 'GSM.realGsmEntryPoints', linked) run
-- under IOSim on sequences of the GSM test's own actions.
--
-- Everything but the driving loop is the GSM test's
-- (@Test/Consensus/GSM.hs@, consensus-diffusion-test, compiled here
-- unchanged but for its export list):
--
-- * the system under test: 'setupVars', 'initVars', 'setupGsm' (the
--   'GSM.GsmView' the test builds, GSM.hs:160-187), the GSM thread started
--   with 'GSM.enterPreSyncing' or 'GSM.enterCaughtUp' as
--   'prop_sequential_iosim1' does (:189-211) and the test's own
--   'QD.perform' (:445-491), which yields ten times after each action;
-- * the model: 'initModel' (:289-307), 'transition' (:745-791),
--   'precondition' (:613-643);
-- * the generator: 'generator' (:645-721), with the actions drawn one at a
--   time from the model and kept only when 'precondition' holds (what
--   quickcheck-dynamic's 'QD.Actions' generator does; its shrinking and
--   variables do not matter to these actions).
--
-- Each step records the action, what 'QD.perform' returned, the GSM state and
-- the persistent marker the system under test holds after it, the model's
-- state after 'transition' (the whole model for the initial and the final
-- one), and the simulated clock. The run ends with the
-- property's own final 'ReadGsmState' (:234-240) and records the GSM
-- thread's events ('EvGsm', the 'GSM.TraceGsmEvent's) with their times and
-- whether the GSM thread died.
--
-- The Honest Availability Assumption function, a 'QC.Fun' in the test, is
-- written out as the list of the peer sets that satisfy it (all 32 sets of
-- the five 'UpstreamPeer's are enumerated).
module GenesisTraces.Gsm (runGsmGen, runGsmRun) where

import Cardano.Network.LedgerStateJudgement (LedgerStateJudgement (..))
import Control.Concurrent.Class.MonadSTM.Strict.TVar.Checked (readTVarIO)
import Control.Monad.Class.MonadAsync (async, poll, uninterruptibleCancel)
import qualified Control.Monad.Class.MonadTime.SI as SI
import Control.Monad.IOSim (IOSim, runSimOrThrow)
import Control.Monad.Reader (runReaderT)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import Data.List (subsequences)
import qualified Data.Map.Strict as Map
import qualified Data.Reflection as Reflection
import qualified Data.Set as Set
import qualified Data.Text as T
import GenesisTraces.Common
import qualified Ouroboros.Consensus.Node.GSM as GSM
-- The whole test module: its 'QD.Action' 'Model' constructors (Disconnect,
-- ExtendSelection, ...) are a data instance, exported with the module.
import Test.Consensus.GSM hiding (tests)
import qualified Test.QuickCheck as QC
import qualified Test.QuickCheck.StateModel as QD

data GsmCase = GsmCase
  { gcId :: Int
  , gcBound :: Maybe UpstreamPeer
  , gcJudgement :: LedgerStateJudgement
  , gcHaa :: [Set.Set UpstreamPeer]
  , gcActions :: [QD.Any (QD.Action Model)]
  }

allPeerSets :: [Set.Set UpstreamPeer]
allPeerSets = map Set.fromList (subsequences [minBound .. maxBound])

params :: GsmCase -> StaticParams
params GsmCase{gcBound, gcJudgement, gcHaa} =
  StaticParams
    { pUpstreamPeerBound = gcBound
    , pInitialJudgement = gcJudgement
    , pIsHaaSatisfied = (`elem` gcHaa)
    }

{-------------------------------------------------------------------------------
  JSON
-------------------------------------------------------------------------------}

peerJ :: UpstreamPeer -> A.Value
peerJ = showT

actionJ :: QD.Action Model a -> A.Value
actionJ = \case
  Disconnect p -> tag "Disconnect" ["peer" .= peerJ p]
  ExtendSelection (S s) -> tag "ExtendSelection" ["slots" .= s]
  ModifyCandidate p (B b) -> tag "ModifyCandidate" ["peer" .= peerJ p, "blocks" .= b]
  NewCandidate p (B b) -> tag "NewCandidate" ["peer" .= peerJ p, "blocks" .= b]
  ReadGsmState -> tag "ReadGsmState" []
  ReadMarker -> tag "ReadMarker" []
  StartIdling p -> tag "StartIdling" ["peer" .= peerJ p]
  TimePasses d -> tag "TimePasses" ["tenths" .= d]
 where
  tag :: String -> [A.Pair] -> A.Value
  tag t kvs = A.object (("tag" .= t) : kvs)

parsePeer :: A.Value -> A.Parser UpstreamPeer
parsePeer = A.withText "peer" $ \t ->
  case [p | p <- [minBound .. maxBound], show p == T.unpack t] of
    (p : _) -> pure p
    [] -> fail "unknown upstream peer"

parseAction :: A.Value -> A.Parser (QD.Any (QD.Action Model))
parseAction = A.withObject "gsm action" $ \o ->
  (o .: "tag" :: A.Parser String) >>= \case
    "Disconnect" -> QD.Some . Disconnect <$> (o .: "peer" >>= parsePeer)
    "ExtendSelection" -> QD.Some . ExtendSelection . S <$> o .: "slots"
    "ModifyCandidate" -> (\p b -> QD.Some (ModifyCandidate p (B b))) <$> (o .: "peer" >>= parsePeer) <*> o .: "blocks"
    "NewCandidate" -> (\p b -> QD.Some (NewCandidate p (B b))) <$> (o .: "peer" >>= parsePeer) <*> o .: "blocks"
    "ReadGsmState" -> pure (QD.Some ReadGsmState)
    "ReadMarker" -> pure (QD.Some ReadMarker)
    "StartIdling" -> QD.Some . StartIdling <$> (o .: "peer" >>= parsePeer)
    "TimePasses" -> QD.Some . TimePasses <$> o .: "tenths"
    t -> fail ("unknown gsm action " <> t)

parseJudgement :: A.Value -> A.Parser LedgerStateJudgement
parseJudgement = A.withText "judgement" $ \case
  "TooOld" -> pure TooOld
  "YoungEnough" -> pure YoungEnough
  _ -> fail "judgement is TooOld or YoungEnough"

parseCase :: A.Value -> A.Parser GsmCase
parseCase = A.withObject "gsm case" $ \o -> do
  gcId <- o .: "id"
  gcBound <- o .: "upstream_peer_bound" >>= \case
    A.Null -> pure Nothing
    v -> Just <$> parsePeer v
  gcJudgement <- o .: "initial_judgement" >>= parseJudgement
  haa <- o .: "haa_satisfied" >>= mapM (mapM parsePeer)
  gcActions <- o .: "actions" >>= mapM parseAction
  pure GsmCase{gcId, gcBound, gcJudgement, gcHaa = map Set.fromList haa, gcActions}

modelJ :: Model -> A.Value
modelJ Model{mState, mClock, mSelection = Selection (B b) (S s), mCandidates, mIdlers, mNotables} =
  A.object
    [ "gsm_state" .= showT (toGsmState mState)
    , "state" .= showT mState
    , "clock" .= timeJ mClock
    , "selection" .= A.object ["blocks" .= b, "slot" .= s]
    , "candidates" .= [(peerJ p, c) | (p, Candidate (B c)) <- Map.assocs mCandidates]
    , "idlers" .= map peerJ (Set.toList mIdlers)
    , "notables" .= map show (Set.toList mNotables)
    ]

-- | What a step keeps of the model: its GSM state, its state (with the time
-- of the last transition to CaughtUp) and its notables. The rest of the
-- model follows from the actions; 'modelJ' writes all of it for the initial
-- and the final model.
modelStepJ :: Model -> A.Value
modelStepJ Model{mState, mNotables} =
  A.object
    [ "gsm_state" .= showT (toGsmState mState)
    , "state" .= showT mState
    , "notables" .= map show (Set.toList mNotables)
    ]

{-------------------------------------------------------------------------------
  Running
-------------------------------------------------------------------------------}

-- | 'QD.perform' as 'takeActionInBoth' calls it (GSM.hs:528-547), branch by
-- branch so that each result has a concrete type.
performJ :: Reflection.Given StaticParams => Model -> QD.Action Model a -> RunMonad (IOSim s) A.Value
performJ model act = case act of
  ReadGsmState -> showT <$> QD.perform model act unused
  ReadMarker -> showT <$> QD.perform model act unused
  Disconnect{} -> A.Null <$ QD.perform model act unused
  ExtendSelection{} -> A.Null <$ QD.perform model act unused
  ModifyCandidate{} -> A.Null <$ QD.perform model act unused
  NewCandidate{} -> A.Null <$ QD.perform model act unused
  StartIdling{} -> A.Null <$ QD.perform model act unused
  TimePasses{} -> A.Null <$ QD.perform model act unused
 where
  unused = error "genesis-traces: the GSM test's actions use no variables"

runCase :: GsmCase -> A.Value
runCase c@GsmCase{gcId, gcBound, gcJudgement, gcHaa, gcActions} =
  Reflection.give (params c) $
    runSimOrThrow $ do
      -- runIOSimProp's 'sim' (GSM.hs:494-526), then prop_sequential_iosim1
      -- (:189-211).
      vars <- setupVars TooOld
      initVars gcJudgement vars
      let gsm = setupGsm (pIsHaaSatisfied (params c)) vars
          entry = case gcJudgement of
            TooOld -> GSM.enterPreSyncing gsm
            YoungEnough -> GSM.enterCaughtUp gsm
      h <- async entry
      yieldSeveralTimes
      let go model acc [] = pure (model, reverse acc, Nothing)
          go model acc (QD.Some act : rest)
            | not (precondition model act) = pure (model, reverse acc, Just (length acc))
            | otherwise = do
                r <- runReaderT (runMonad (performJ model act)) vars
                let model' = transition model act
                st <- readTVarIO (varGsmState vars)
                mk <- readTVarIO (varMarker vars)
                now <- SI.getMonotonicTime
                let step =
                      A.object
                        [ "action" .= actionJ act
                        , "result" .= r
                        , "sut_gsm_state" .= showT st
                        , "sut_marker" .= showT mk
                        , "clock" .= timeJ now
                        , "model" .= modelStepJ model'
                        ]
                go model' (step : acc) rest
      (model, steps, stopped) <- go initModel [] gcActions
      died <- poll h
      _ <- uninterruptibleCancel h
      -- The property's final 'ReadGsmState' (GSM.hs:234-240).
      final <- runReaderT (runMonad (performJ model ReadGsmState)) vars
      events <- dumpEvents (varEvents vars)
      pure $
        A.object
          [ "id" .= gcId
          , "upstream_peer_bound" .= fmap peerJ gcBound
          , "initial_judgement" .= showT gcJudgement
          , "haa_satisfied" .= [map peerJ (Set.toList s) | s <- allPeerSets, s `elem` gcHaa]
          , "initial_model" .= modelJ initModel
          , "steps" .= steps
          , "precondition_failed_at" .= stopped
          , "final_sut_gsm_state" .= final
          , "final_model" .= modelJ model
          , "gsm_died" .= case died of
              Just (Left exn) -> Just (show exn)
              _ -> Nothing
          , "events" .= [A.toJSON (timeJ t, show ev) | (t, ev) <- events]
          ]

-- | The test's generator, one action at a time, kept when 'precondition'
-- holds.
genActions :: Reflection.Given StaticParams => Int -> QC.Gen [QD.Any (QD.Action Model)]
genActions = go initModel
 where
  go _ 0 = pure []
  go model k = do
    a <- generator model `QC.suchThat` (\(QD.Some act) -> precondition model act)
    case a of
      QD.Some act -> (a :) <$> go (transition model act) (k - 1)

-- | The draws of case @i@: the bound cycles through the six bounds that
-- 'tests' runs (no peers, then at most 1 to 5 peers, GSM.hs:70-87); the
-- initial judgement and the HAA function are 'QC.arbitrary', as in
-- 'prop_sequential_iosim'; the number of actions is @choose (0, size)@.
genCase :: Int -> QC.Gen GsmCase
genCase i = do
  let gcBound = ([Nothing] <> map Just [minBound .. maxBound]) !! (i `mod` 6)
  gcJudgement <- QC.elements [TooOld, YoungEnough]
  QC.Fun _ haa <- QC.arbitrary :: QC.Gen (QC.Fun (Set.Set UpstreamPeer) Bool)
  n <- QC.sized $ \s -> QC.choose (0, s)
  let partial = GsmCase{gcId = i, gcBound, gcJudgement, gcHaa = filter haa allPeerSets, gcActions = []}
  acts <- Reflection.give (params partial) (genActions n)
  pure partial{gcActions = acts}

-- | @gsm gen SEED0 COUNT MAXSIZE@.
runGsmGen :: Int -> Int -> Int -> IO ()
runGsmGen seed0 count maxSize =
  mapM_
    (\i -> putJsonLine (runCase (genAt (genCase i) (seed0 + i) (sizeAt maxSize count i))))
    [0 .. count - 1]

-- | @gsm run@: cases from stdin.
runGsmRun :: IO ()
runGsmRun = forEachInputLine parseCase (pure . runCase)
