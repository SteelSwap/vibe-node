{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}

-- | @genesis-traces leaky-bucket@ (T1(b)): the leaky bucket of
-- ouroboros-consensus 5.5.0.0 (@Ouroboros/Consensus/Util/LeakyBucket.hs@,
-- linked) run under IOSim on action lists.
--
-- The actions, their generator and their application are the bucket's own
-- tests' (@Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs@,
-- consensus-infra-test, compiled here unchanged but for its export list):
-- 'Action', 'genAction', 'TestConfig' and its 'Arbitrary' instance, the
-- generator of @prop_random@ (@liftArbitrary2 arbitrary (listOf1 genAction)@,
-- Tests.hs:424-428) and the model 'modelActions' (:394-420).
--
-- What the exporter adds is the recording: each case is run once in full and
-- once per prefix of its actions (the bucket's handlers expose no state, but
-- 'evalAgainstBucket' returns the 'State' at the end of the action, so the
-- run of the first @n@ actions gives the state after action @n@). Those runs
-- are @prop_random@'s own, with the test's 'mkConfig' (Tests.hs:131-143) and
-- 'applyActions' (:383-390). The times @onEmpty@ fires come from one more
-- run whose @onEmpty@ first reads the clock into a 'TVar': that extra
-- transaction in the bucket's thread could reorder events that fall on the
-- same simulated instant, so it never decides a recorded state.
module GenesisTraces.LeakyBucket (runLeakyBucketGen, runLeakyBucketRun) where

import Control.Concurrent.Class.MonadSTM (atomically, modifyTVar, newTVarIO, readTVarIO)
import Control.Monad (void)
import Control.Monad.Class.MonadThrow (MonadCatch (try), MonadThrow (throwIO))
import Control.Monad.Class.MonadTime.SI (getMonotonicTime)
import Control.Monad.Class.MonadTimer.SI (threadDelay)
import Control.Monad.IOSim (IOSim, runSimOrThrow)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import Data.Ratio ((%))
import Data.Time.Clock (picosecondsToDiffTime)
import GenesisTraces.Common
import Ouroboros.Consensus.Util.IOLike (Time)
import Ouroboros.Consensus.Util.LeakyBucket
  ( Config (..)
  , Handlers
  , State (..)
  , evalAgainstBucket
  , fill'
  , setPaused'
  , updateConfig'
  )
import Test.Ouroboros.Consensus.Util.LeakyBucket.Tests
  ( Action (..)
  , EmptyBucket (..)
  , TestConfig (..)
  , TestState (..)
  , applyActions
  , genAction
  , mkConfig
  , modelActions
  )
import Test.QuickCheck (arbitrary, listOf1)
import Test.QuickCheck.Arbitrary (liftArbitrary2)

data BucketCase = BucketCase
  { bcId :: Int
  , bcConfig :: TestConfig
  , bcActions :: [Action]
  }

-- | 'mkConfig' (Tests.hs:131-143) with an @onEmpty@ that first records the
-- time it fires.
recordingConfig :: (Time -> IOSim s ()) -> TestConfig -> Config (IOSim s)
recordingConfig record TestConfig{testCapacity, testRate, testThrowOnEmpty} =
  Config
    { capacity = testCapacity
    , rate = testRate
    , fillOnOverflow = True
    , onEmpty = do
        getMonotonicTime >>= record
        if testThrowOnEmpty then throwIO EmptyBucket else pure ()
    }

-- | 'applyActions' (Tests.hs:383-390), with 'recordingConfig' in place of
-- 'mkConfig' for 'SetConfigWait'.
applyRecording ::
  (Time -> IOSim s ()) ->
  Handlers (IOSim s) ->
  [Action] ->
  IOSim s ()
applyRecording record handlers = mapM_ $ \case
  Wait t -> threadDelay t
  Fill t -> void $ fill' handlers t
  SetPaused p -> setPaused' handlers p
  SetConfigWait cfg t -> do
    updateConfig' handlers $ (\(l, _) -> (l, recordingConfig record cfg))
    threadDelay t

-- | One run in IOSim of the first actions, as @prop_random@ runs them
-- (Tests.hs:430-435: 'try' over 'evalAgainstBucket' with 'mkConfig' and
-- 'applyActions'): the final 'State' (as the test's 'TestState', plus the
-- configuration generation that 'stateToTestState' drops) or 'EmptyBucket'.
-- 'evalAgainstBucket' (LeakyBucket.hs:197-208) returns the state at the end
-- of the action.
runPrefix :: TestConfig -> [Action] -> Either EmptyBucket (TestState, Int)
runPrefix cfg actions = runSimOrThrow $ do
  r <- try $ evalAgainstBucket (mkConfig cfg) (\h -> applyActions h actions)
  pure
    ( fmap
        ( \State{level, time, paused, configGeneration} ->
            (TestState{testLevel = level, testTime = time, testPaused = paused}, configGeneration)
        )
        r
    )

-- | Every time @onEmpty@ fired in a run of all the actions with
-- 'recordingConfig' (kept apart from 'runPrefix', see the module header).
onEmptyTimes :: TestConfig -> [Action] -> [Time]
onEmptyTimes cfg actions = runSimOrThrow $ do
  fired <- newTVarIO []
  let record t = atomically (modifyTVar fired (t :))
  ignoreEmpty <$> try (evalAgainstBucket (recordingConfig record cfg) (\h -> applyRecording record h actions))
  reverse <$> readTVarIO fired
 where
  ignoreEmpty :: Either EmptyBucket a -> ()
  ignoreEmpty _ = ()

testStateJ :: TestState -> [A.Pair]
testStateJ TestState{testLevel, testTime, testPaused} =
  ["level" .= ratJ testLevel, "time" .= timeJ testTime, "paused" .= testPaused]

resultJ :: Either EmptyBucket (TestState, Int) -> A.Value
resultJ = \case
  Left EmptyBucket -> A.object ["exception" .= ("EmptyBucket" :: String)]
  Right (st, gen) -> A.object ["state" .= A.object (testStateJ st <> ["generation" .= gen])]

modelJ :: Either EmptyBucket TestState -> A.Value
modelJ = \case
  Left EmptyBucket -> A.object ["exception" .= ("EmptyBucket" :: String)]
  Right st -> A.object ["state" .= A.object (testStateJ st)]

actionJ :: Action -> A.Value
actionJ = \case
  Wait t -> A.object ["tag" .= ("Wait" :: String), "delay" .= picos t]
  Fill r -> A.object ["tag" .= ("Fill" :: String), "tokens" .= ratJ r]
  SetPaused p -> A.object ["tag" .= ("SetPaused" :: String), "paused" .= p]
  SetConfigWait c t -> A.object ["tag" .= ("SetConfigWait" :: String), "config" .= configJ c, "delay" .= picos t]

configJ :: TestConfig -> A.Value
configJ TestConfig{testCapacity, testRate, testThrowOnEmpty} =
  A.object ["capacity" .= ratJ testCapacity, "rate" .= ratJ testRate, "throw_on_empty" .= testThrowOnEmpty]

parseRat :: A.Value -> A.Parser Rational
parseRat v = do
  (n, d) <- A.parseJSON v
  if d == 0 then fail "zero denominator" else pure (n % d)

parseConfig :: A.Value -> A.Parser TestConfig
parseConfig = A.withObject "bucket config" $ \o ->
  TestConfig
    <$> (o .: "capacity" >>= parseRat)
    <*> (o .: "rate" >>= parseRat)
    <*> o .: "throw_on_empty"

parseAction :: A.Value -> A.Parser Action
parseAction = A.withObject "action" $ \o ->
  (o .: "tag" :: A.Parser String) >>= \case
    "Wait" -> Wait . picosecondsToDiffTime <$> o .: "delay"
    "Fill" -> Fill <$> (o .: "tokens" >>= parseRat)
    "SetPaused" -> SetPaused <$> o .: "paused"
    "SetConfigWait" -> SetConfigWait <$> (o .: "config" >>= parseConfig) <*> (picosecondsToDiffTime <$> o .: "delay")
    t -> fail ("unknown action " <> t)

parseCase :: A.Value -> A.Parser BucketCase
parseCase = A.withObject "bucket case" $ \o ->
  BucketCase <$> o .: "id" <*> (o .: "config" >>= parseConfig) <*> (o .: "actions" >>= mapM parseAction)

runCase :: BucketCase -> A.Value
runCase BucketCase{bcId, bcConfig, bcActions} =
  A.object
    [ "id" .= bcId
    , "config" .= configJ bcConfig
    , "actions" .= map actionJ bcActions
    , "steps"
        .= [ resultJ (runPrefix bcConfig (take n bcActions))
           | n <- [1 .. length bcActions]
           ]
    , "final" .= resultJ final
    , "on_empty" .= map timeJ (onEmptyTimes bcConfig bcActions)
    , "model" .= modelJ model
    , "model_agrees" .= agrees
    ]
 where
  final = runPrefix bcConfig bcActions
  model = modelActions bcConfig bcActions
  -- prop_random's own comparison, @result == modelResult@ (Tests.hs:448).
  agrees = fmap fst final == model

-- | @leaky-bucket gen SEED0 COUNT MAXSIZE@: case @i@ is drawn by
-- @prop_random@'s own generator with seed @SEED0 + i@ and size
-- @sizeAt MAXSIZE COUNT i@.
runLeakyBucketGen :: Int -> Int -> Int -> IO ()
runLeakyBucketGen seed0 count maxSize =
  mapM_
    ( \i ->
        let (cfg, actions) =
              genAt (liftArbitrary2 arbitrary (listOf1 genAction)) (seed0 + i) (sizeAt maxSize count i)
         in putJsonLine (runCase (BucketCase i cfg actions))
    )
    [0 .. count - 1]

-- | @leaky-bucket run@: cases from stdin, @{"id", "config", "actions"}@.
runLeakyBucketRun :: IO ()
runLeakyBucketRun = forEachInputLine parseCase (pure . runCase)
