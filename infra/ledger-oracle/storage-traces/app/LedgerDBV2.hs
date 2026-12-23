{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE FlexibleInstances #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE KindSignatures #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE MultiParamTypeClasses #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE StandaloneDeriving #-}
{-# LANGUAGE TypeApplications #-}
{-# LANGUAGE TypeFamilies #-}
{-# OPTIONS_GHC -Wno-orphans #-}

-- | storage-traces, pass 2: Haskell's LedgerDB V2 state machine as
-- command/response traces (README.md, "Storage-model traces").
--
-- Everything that decides a command or a response is Haskell's, compiled
-- from ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4):
--
-- * the commands come from quickcheck-dynamic's own generator
--   ('generateActionsWithOptions', i.e. @arbitrary :: Gen (Actions Model)@)
--   over storage-test's @instance StateModel Model@
--   (@Test/Ouroboros/Storage/LedgerDB/StateMachine.hs:288-423@);
-- * each command runs through storage-test's own @perform@
--   (@StateMachine.hs:601-662@) in the environment its property builds
--   (@initChainDB@, @initialEnvironment@ with @simulatedFS@ (fs-sim's
--   in-memory file system), @noFilePath@ and @inMemV2TestArguments@: the
--   in-memory V2 backend; @StateMachine.hs:107-206@);
-- * each response is checked with storage-test's own @postcondition@ /
--   @postconditionOnFailure@ (@StateMachine.hs:673-700@) and the run ends
--   with its @checkNoLeakedHandles@ (@StateMachine.hs:722-733@);
-- * Haskell's property @prop_sequential@ (@StateMachine.hs:94-126@) runs
--   on the same command list, and the trace header records that it held.
--
-- This module only logs: 'runTrace' is quickcheck-dynamic's @runSteps@
-- loop (StateModel.hs, @runSteps@) with a JSON line written per step. The
-- LSM backend is compiled (the test module imports it) but never run.
--
-- The supplementary modes ('XModel') cover what Haskell's generator never
-- runs, with Haskell's generator, commands and checks only:
--
-- * @negative@: the @ValidateAndCommit@ commands Haskell's @arbitraryAction@
--   makes with a rollback beyond the limit (@StateMachine.hs:326-330@) fail
--   its @precondition@ and quickcheck-dynamic drops them (its default
--   @validFailingAction@ is @False@), so @ValidateExceededRollBack@ never
--   happens in Haskell's own runs. Here they run as quickcheck-dynamic
--   negative actions, checked by Haskell's @postconditionOnFailure@.
-- * @forks@: as @negative@, and in half of the @ValidateAndCommit@ commands
--   the first new block is a fork (fork number 1-3; @genBlocks@ only ever
--   makes fork number 0, @TestBlock.hs:313-333@, so Haskell's runs never
--   switch to a different block).
-- * @invalid@: as @forks@, and in half of the @ValidateAndCommit@ commands
--   one more block is appended, marked @Invalid@ (fork number 7, so no
--   valid block ever has its hash). @perform@ calls @error@ on a ledger
--   error (@StateMachine.hs:647@); the message is the response.
module LedgerDBV2 (ledgerDBMain, ledgerDBTests, ledgerDBVersions) where

import Control.Exception (ErrorCall (..), throwIO, try)
import Control.Monad (forM, forM_)
import Control.Monad.State (StateT (..))
import Control.Monad.Writer (runWriterT)
import qualified Data.Aeson as A
import Data.Aeson ((.=))
import qualified Data.Aeson.Key as AK
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.List (intercalate, isPrefixOf)
import Data.List.NonEmpty (NonEmpty (..))
import qualified Data.List.NonEmpty as NE
import Data.Proxy (Proxy (..))
import qualified Data.Set as Set
import Data.Typeable (Typeable)
import Data.Word (Word64)
import Cardano.Ledger.BaseTypes (unNonZero)
import Ouroboros.Consensus.Block
  ( Point
  , SlotNo (..)
  , blockHash
  , blockPoint
  , castPoint
  , pattern BlockPoint
  , pattern GenesisPoint
  )
import Ouroboros.Consensus.Config (SecurityParam (..))
import Ouroboros.Consensus.Ledger.Abstract (GetTip (..))
import Ouroboros.Consensus.Ledger.Extended (ExtLedgerState (..))
import Ouroboros.Consensus.Storage.LedgerDB (TestInternals (..))
import qualified Ouroboros.Network.AnchoredSeq as AS
import System.FS.API
  ( HasFS (..)
  , OpenMode (..)
  , SomeHasFS (..)
  , mkFsPath
  , withFile
  )
import qualified Test.Ouroboros.Storage.LedgerDB.StateMachine as SM
-- Unqualified: the module has no export list (the Dockerfile drops it), and
-- this brings the constructors of its @Action Model@ instance into scope.
import Test.Ouroboros.Storage.LedgerDB.StateMachine hiding (tests)
import Test.Ouroboros.Storage.LedgerDB.StateMachine.TestBlock
  ( TValue (..)
  , TestBlock
  , Token (..)
  , Tx (..)
  , genBlock
  , genBlocks
  )
import Test.QuickCheck (Gen, Property, elements, frequency)
import qualified Test.QuickCheck as QC
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Monadic (monadic)
import Test.QuickCheck.Random (mkQCGen)
import Test.QuickCheck.StateModel
import qualified Test.Tasty as Tasty
import Test.Util.TestBlock
  ( LedgerState (lastAppliedPoint)
  , TestBlockWith (tbPayload, tbSlot, tbValid)
  , TestHash (..)
  , Validity (..)
  , unTestHash
  , unsafeTestBlockWithPayload
  )

type M = StateT Environment IO

-- | storage-test's own LedgerDB StateMachine tree (InMemV2 and LSM
-- properties; the build runs only InMemV2).
ledgerDBTests :: Tasty.TestTree
ledgerDBTests = SM.tests

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

ledgerDBVersions :: [(String, String)]
ledgerDBVersions =
  [ ("quickcheck-dynamic", VERSION_quickcheck_dynamic)
  , ("fs-api", VERSION_fs_api)
  , ("fs-sim", VERSION_fs_sim)
  , ("io-classes", VERSION_io_classes)
  , ("resource-registry", VERSION_resource_registry)
  , ("cardano-ledger-core", VERSION_cardano_ledger_core)
  , ("mtl", VERSION_mtl)
  ]

{-------------------------------------------------------------------------------
  JSON form (README.md, "Storage-model traces", pass 2; the meta repeats it)
-------------------------------------------------------------------------------}

-- | @"origin"@ or @{"slot", "hash"}@, the 'TestHash' path newest first
-- (@unTestHash@: @successorBlockWithPayload@ conses the new fork number).
pointJ :: Point TestBlock -> A.Value
pointJ GenesisPoint = A.String "origin"
pointJ (BlockPoint (SlotNo s) h) = A.object ["slot" .= s, "hash" .= NE.toList (unTestHash h)]

blockJ :: TestBlock -> A.Value
blockJ b =
  A.object
    [ "slot" .= unSlotNo (tbSlot b)
    , "hash" .= NE.toList (unTestHash (blockHash b))
    , "valid" .= (tbValid b == Valid)
    , "tx"
        .= let Tx{consumed = Token c, produced = (Token p, _)} = tbPayload b
            in A.object ["consumed" .= pointJ c, "produced" .= pointJ p]
    ]

cmdJ :: Action Model a -> [(A.Key, A.Value)]
cmdJ = \case
  WipeLedgerDB -> ["cmd" .= ("WipeLedgerDB" :: String)]
  TruncateSnapshots -> ["cmd" .= ("TruncateSnapshots" :: String)]
  DropAndRestore n salt -> ["cmd" .= ("DropAndRestore" :: String), "n" .= n, "salt" .= salt]
  ForceTakeSnapshot -> ["cmd" .= ("ForceTakeSnapshot" :: String)]
  GetState -> ["cmd" .= ("GetState" :: String)]
  Init (SecurityParam k) salt ->
    ["cmd" .= ("Init" :: String), "secParam" .= unNonZero k, "salt" .= salt]
  ValidateAndCommit n blks ->
    ["cmd" .= ("ValidateAndCommit" :: String), "rollback" .= n, "blocks" .= map blockJ blks]
  OpenAndCloseForker -> ["cmd" .= ("OpenAndCloseForker" :: String)]

-- | What @perform@ answered, in the form the replayer reads.
data XErr
  = -- | @perform@'s @Left ErrorValidateExceededRollback@ (StateMachine.hs:646).
    XExceeded
  | -- | @perform@'s @error@ on @ValidateLedgerError@ (StateMachine.hs:647).
    XLedgerError String

instance Show XErr where
  show XExceeded = "ErrorValidateExceededRollback"
  show (XLedgerError m) = m

respJ :: Action Model a -> Either XErr a -> [(A.Key, A.Value)]
respJ GetState (Right (imm, vol)) =
  ["resp" .= A.object ["imm" .= pointJ (castPoint (getTip imm)), "vol" .= pointJ (castPoint (getTip vol))]]
respJ ValidateAndCommit{} r = case r of
  Right () -> ["resp" .= ("ok" :: String)]
  Left XExceeded -> ["resp" .= ("exceeded" :: String)]
  Left (XLedgerError m) -> ["resp" .= ("invalid" :: String), "error" .= m]
respJ _ (Right _) = []
respJ _ (Left e) = ["resp_error" .= show e]

-- | Every file of the simulated file system with its size, after commands
-- that touch it.
fsJ :: SomeHasFS IO -> IO A.Value
fsJ (SomeHasFS fs) = A.object <$> go []
 where
  go dir = do
    names <- Set.toAscList <$> listDirectory fs (mkFsPath dir)
    concat
      <$> forM
        names
        ( \n -> do
            let p = dir ++ [n]
            isDir <- doesDirectoryExist fs (mkFsPath p)
            if isDir
              then go p
              else do
                sz <- withFile fs (mkFsPath p) ReadMode (hGetSize fs)
                pure [AK.fromString (intercalate "/" p) .= sz]
        )

touchesFS :: Action Model a -> Bool
touchesFS = \case
  Init{} -> True
  DropAndRestore{} -> True
  ForceTakeSnapshot -> True
  TruncateSnapshots -> True
  WipeLedgerDB -> True
  _ -> False

{-------------------------------------------------------------------------------
  Supplementary models: Haskell's Model with negative ValidateAndCommit
-------------------------------------------------------------------------------}

data XMode = XNegative | XForks | XInvalid

class KnownXMode (x :: XMode) where
  xMode :: Proxy x -> XMode

instance KnownXMode 'XNegative where xMode _ = XNegative
instance KnownXMode 'XForks where xMode _ = XForks
instance KnownXMode 'XInvalid where xMode _ = XInvalid

-- | storage-test's 'Model', with every method delegated to Haskell's
-- instance except: @validFailingAction@ holds for @ValidateAndCommit@ (so a
-- rollback past the limit runs as a negative action instead of being
-- dropped), and the fork / invalid-block rewrite of the generated blocks.
newtype XModel (x :: XMode) = XModel Model
  deriving Show

instance HasVariables (XModel x) where
  getAllVariables _ = mempty

hasInvalid :: Action Model a -> Bool
hasInvalid (ValidateAndCommit _ blks) = any ((== Invalid) . tbValid) blks
hasInvalid _ = False

-- | The tip the new blocks of @ValidateAndCommit n@ extend: Haskell's own
-- expression (StateMachine.hs:333-339).
tipAfterRollback :: Word64 -> Model -> Point TestBlock
tipAfterRollback n model = case SM.modelRollback n model of
  Model ch _ _ -> lastAppliedPoint . ledgerState . either id snd $ AS.head ch
  UnInit -> error "impossible"

-- | The fork of a block: @modifyFork@'s rule (Test/Util/TestBlock.hs:888-892,
-- typed for blocks without payload) with the payload rule of @genBlock@
-- (TestBlock.hs:321-340: consume the parent's token, produce the token of
-- the block's own point).
withForkNo :: Word64 -> Validity -> TestBlock -> TestBlock
withForkNo f v b = unsafeTestBlockWithPayload h (tbSlot b) v tx
 where
  _ :| older = unTestHash (blockHash b)
  h = TestHash (f :| older)
  tx = (tbPayload b){produced = (Token (BlockPoint (tbSlot b) h), TValue ())}

rewrite :: XMode -> Model -> Action Model a -> Gen (Action Model a)
rewrite mode model act = case (mode, act) of
  (XNegative, _) -> pure act
  (_, ValidateAndCommit n blks) -> do
    blks' <- case blks of
      b0 : rest ->
        frequency
          [ (1, pure blks)
          , ( 1
            , do
                f <- elements [1, 2, 3]
                let fb = withForkNo f Valid b0
                pure (fb : genBlocks (fromIntegral (length rest)) (blockPoint fb))
            )
          ]
      [] -> pure []
    case mode of
      XInvalid ->
        frequency
          [ (1, pure (ValidateAndCommit n blks'))
          , ( 1
            , do
                let parent = case reverse blks' of
                      b : _ -> blockPoint b
                      [] -> tipAfterRollback n model
                pure (ValidateAndCommit n (blks' ++ [withForkNo 7 Invalid (genBlock parent)]))
            )
          ]
      _ -> pure (ValidateAndCommit n blks')
  _ -> pure act

instance KnownXMode x => StateModel (XModel x) where
  newtype Action (XModel x) a = X (Action Model a)

  actionName (X a) = actionName a

  arbitraryAction ctx (XModel m) = do
    Some a <- arbitraryAction ctx m
    Some . X <$> rewrite (xMode (Proxy @x)) m a

  initialState = XModel initialState

  nextState (XModel m) (X a) v = XModel (nextState m a v)

  -- A block marked Invalid makes the command a negative one: the model does
  -- not change (Haskell's nextState gives the same model, see
  -- 'haskell_model_unchanged' in the trace), the LedgerDB must refuse it.
  precondition (XModel m) (X a) = precondition m a && not (hasInvalid a)

  validFailingAction _ (X ValidateAndCommit{}) = True
  validFailingAction _ _ = False

deriving instance Show (Action (XModel x) a)
deriving instance Eq (Action (XModel x) a)

instance HasVariables (Action (XModel x) a) where
  getAllVariables _ = mempty

-- | Haskell's @perform@; a ledger error's @error@ call becomes a response.
performX :: Typeable a => Model -> Action Model a -> M (Either XErr a)
performX m a = StateT $ \env -> do
  r <- try (runStateT (perform m a noLookUp) env)
  case r of
    Right (Right v, env') -> pure (Right v, env')
    Right (Left ErrorValidateExceededRollback, env') -> pure (Left XExceeded, env')
    Left (ErrorCall msg)
      | "Unexpected ledger error" `isPrefixOf` msg -> pure (Left (XLedgerError msg), env)
      | otherwise -> throwIO (ErrorCall msg)

toHaskell :: Either XErr a -> Either LedgerDBError a
toHaskell (Right v) = Right v
toHaskell (Left _) = Left ErrorValidateExceededRollback

instance KnownXMode x => RunModel (XModel x) M where
  type Error (XModel x) M = XErr

  perform (XModel m) (X a) _ = performX m a

  postcondition (XModel s, XModel s') (X a) l v = postcondition (s, s') a l v

  -- Haskell's postconditionOnFailure (StateMachine.hs:697-700), and an
  -- invalid block must be refused.
  postconditionOnFailure (XModel s, XModel s') (X a) l r
    | hasInvalid a = pure (either (const True) (const False) r)
    | otherwise = postconditionOnFailure (s, s') a l (toHaskell r)

noLookUp :: LookUp
noLookUp v = error ("storage-traces: unbound variable " <> show v)

{-------------------------------------------------------------------------------
  The property and the logged run
-------------------------------------------------------------------------------}

-- | @prop_sequential@'s runner (StateMachine.hs:101-126) over 'XModel':
-- the same setup, cleanup and leaked-handle check, Haskell's functions.
propX :: KnownXMode x => Actions (XModel x) -> Property
propX actions =
  monadic runner (() <$ runActions actions)
 where
  setup = do
    cdb <- SM.initChainDB
    SM.initialEnvironment SM.simulatedFS SM.noFilePath SM.inMemV2TestArguments cdb
  runner mprop = QC.ioProperty $ do
    env0 <- setup
    (prop1, env1) <- runStateT mprop env0
    p2 <- SM.checkNoLeakedHandles env1
    cleanupEnv env1
    pure (prop1 QC..&&. p2)

cleanupEnv :: Environment -> IO ()
cleanupEnv (Environment _ testInternals _ _ _ _ clean) = closeLedgerDB testInternals >> clean

-- | How the logged run reaches Haskell's Model and its RunModel methods.
class StateModel st => Traced st where
  inner :: st -> Model
  innerAction :: Action st a -> Action Model a
  runStep :: Typeable a => st -> Action st a -> M (Either XErr a)
  postStep :: (st, st) -> Action st a -> Either XErr a -> PostconditionM M Bool

instance Traced Model where
  inner = id
  innerAction = id
  runStep m a = performX m a
  postStep (s, s') a = \case
    Right v -> postcondition (s, s') a noLookUp v
    Left e -> postconditionOnFailure (s, s') a noLookUp (toHaskell (Left e))

instance KnownXMode x => Traced (XModel x) where
  inner (XModel m) = m
  innerAction (X a) = a
  runStep (XModel m) (X a) = performX m a
  postStep st a = \case
    Right v -> postcondition st a noLookUp v
    r -> postconditionOnFailure st a noLookUp r

-- | quickcheck-dynamic's @runSteps@ (precondition, perform, next state,
-- postcondition), one JSON line per step, and the leaked-handle check at
-- the end. Returns the lines, whether every postcondition held, and whether
-- the handle counts agreed after every step and at the end.
runTrace :: forall st. Traced st => [Step st] -> IO ([A.Value], Bool, Bool)
runTrace steps0 = do
  cdb <- SM.initChainDB
  env0 <- SM.initialEnvironment SM.simulatedFS SM.noFilePath SM.inMemV2TestArguments cdb
  go (initialAnnotatedState @st) env0 steps0 [] True True
 where
  go _ env [] acc okPost okHandles = do
    (a, b) <- handleCounts env
    cleanupEnv env
    pure (reverse acc, okPost, okHandles && a == b)
  go s env ((v := awp@(ActionWithPolarity act pol)) : rest) acc okPost okHandles = do
    let pre = computePrecondition s awp
        s' = computeNextState s awp v
        base = innerAction act
    (r, env') <- runStateT (runStep (underlyingState s) act) env
    (post, env'') <-
      runStateT
        (fst <$> runWriterT (runPost (postStep (underlyingState s, underlyingState s') act r)))
        env'
    (a, b) <- handleCounts env''
    fsV <- if touchesFS base then Just <$> fsJ (envFS env'') else pure Nothing
    let unchanged = case (pol, base) of
          (NegPolarity, ValidateAndCommit{})
            | hasInvalid base ->
                -- Haskell's own nextState on the refused command (its
                -- modelUpdateLedger keeps the model on a ledger error).
                [ "haskell_model_unchanged"
                    .= (show (nextState (inner (underlyingState s)) base v) == show (inner (underlyingState s)))
                ]
          _ -> []
        line =
          A.object $
            cmdJ base
              <> respJ base r
              <> [ "polarity" .= show pol
                 , "post" .= post
                 , "precondition" .= pre
                 , "handles" .= A.object ["ledgerdb" .= a, "traced" .= b]
                 ]
              <> maybe [] (\f -> ["fs" .= f]) fsV
              <> unchanged
        okPost' = okPost && post && pre && not (isPosFailure pol r)
    go s' env'' rest (line : acc) okPost' (okHandles && a == b)

  isPosFailure PosPolarity (Left _) = True
  isPosFailure _ _ = False

envFS :: Environment -> SomeHasFS IO
envFS (Environment _ _ _ _ fs _ _) = fs

handleCounts :: Environment -> IO (Word64, Word64)
handleCounts (Environment _ ti _ _ _ getOpen _) = do
  a <- getNumLedgerTablesHandles ti
  NumOpenHandles b <- getOpen
  pure (a, b)

{-------------------------------------------------------------------------------
  Cases
-------------------------------------------------------------------------------}

qcArgs :: Int -> Int -> QC.Args
qcArgs seed size = QC.stdArgs{QC.maxSuccess = 1, QC.chatty = False, QC.replay = Just (mkQCGen seed, size)}

holds :: QC.Result -> Bool
holds QC.Success{} = True
holds _ = False

emitCase ::
  Traced st =>
  Int ->
  Int ->
  Int ->
  Actions st ->
  Property ->
  IO ()
emitCase i seed size actions@(Actions steps) prop = do
  res <- QC.quickCheckWithResult (qcArgs seed size) prop
  (lines', okPost, okHandles) <- runTrace steps
  let Actions_ rejected _ = actions
  BSL8.putStrLn . A.encode $
    A.object
      [ "case" .= i
      , "seed" .= seed
      , "size" .= size
      , "steps" .= length lines'
      , "property_holds" .= holds res
      , "postconditions_held" .= okPost
      , "handles_balanced" .= okHandles
      , "rejected_by_precondition" .= length rejected
      ]
  forM_ lines' (BSL8.putStrLn . A.encode)

-- | Case @i@ uses seed @seed0 + i@ and size @i mod sizes@. Each case is a
-- header line (@"case"@ key) followed by its @steps@ command lines.
ledgerDBMain :: [String] -> IO ()
ledgerDBMain [kind, s, c, z] = do
  let seed0 = read s
      count = read c :: Int
      sizes = read z
  forM_ [0 .. count - 1] $ \i -> do
    let seed = seed0 + i
        size = i `mod` sizes
        gen :: forall st. StateModel st => Gen (Actions st)
        gen = generateActionsWithOptions defaultOptions
        at :: forall st. StateModel st => Actions st
        at = unGen gen (mkQCGen seed) size
    case kind of
      "state-machine" ->
        let as = at @Model
         in emitCase i seed size as (SM.prop_sequential 1 SM.inMemV2TestArguments SM.noFilePath SM.simulatedFS as)
      "negative" -> let as = at @(XModel 'XNegative) in emitCase i seed size as (propX as)
      "forks" -> let as = at @(XModel 'XForks) in emitCase i seed size as (propX as)
      "invalid" -> let as = at @(XModel 'XInvalid) in emitCase i seed size as (propX as)
      _ -> error ("storage-traces ledgerdb-v2: unknown kind " <> kind)
ledgerDBMain _ = error "usage: storage-traces ledgerdb-v2 (state-machine|negative|forks|invalid) SEED COUNT SIZES"
