{-# LANGUAGE DataKinds #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | ChainDB session ops (module m7.0.11, part b): a real 11.2.4 'ChainDB'
-- held across requests, so a block sequence can be given to Haskell's own
-- chain selection one block at a time and its selected chain, tip and
-- invalid-block set read back.
--
-- Haskell counterparts (ouroboros-consensus 5.5.0.0, paths under
-- @ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/@):
--
-- * @chaindb_open@: the node's 'openChainDB'
--   (@ouroboros-consensus-diffusion/.../Ouroboros/Consensus/Node.hs:869-883@):
--   'completeChainDbArgs' (@Storage/ChainDB/Impl/Args.hs:177-247@) of the
--   node configuration's 'ProtocolInfo' (read as db-analyser reads it,
--   'mkProtocolInfo' of @unstable-cardano-tools/Cardano/Tools/DBAnalyser/Block/Cardano.hs:142-168@),
--   'nodeImmutableDbChunkInfo' and 'nodeCheckIntegrity' of its storage
--   config (@Node/InitStorage.hs:14-25@), the file systems of
--   'stdMkChainDbHasFS' (@Node.hs:1035-1040@) rooted at a fresh directory, and
--   the in-memory V2 LedgerDB backend; then 'ChainDB.openDB'
--   (@Storage/ChainDB/Impl.hs:125-139@: 'openDBInternal' with the background
--   threads, whose initial chain selection is 'initialChainSelection',
--   @Storage/ChainDB/Impl/ChainSel.hs:115-290@). The registry is
--   'unsafeNewRegistry', closed by @chaindb_close@, as the ChainDB's own unit
--   tests hold one (@ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Unit.hs:641-664@).
--   With @from@, the @immutable@ and @volatile@ directories of an existing
--   ChainDB are copied in first, so the open is Haskell's verdict on what that
--   ChainDB recorded.
-- * @chaindb_add_block@: 'addBlockAsync' with 'noPunishment', then
--   'blockWrittenToDisk' and 'blockProcessed' (@Storage/ChainDB/API.hs:180-204,543-591@;
--   the background 'chainSelSync', @ChainSel.hs:419-485@: 'olderThanImmTip',
--   'isMember', the invalid set, 'putBlock', 'chainSelectionForBlock').
-- * @chaindb_tip@: 'getTipPoint', 'getCurrentChain' (the last @k@ headers,
--   @Storage/ChainDB/Impl/Query.hs:141-151@), 'getIsInvalidBlock'
--   (@Query.hs:258-270@) of every block given to the session, and 'getIsValid'.
-- * @chaindb_reopen@: 'closeDB', then 'openDB' again on the same directory:
--   a restart, whose initial chain selection starts from the ImmutableDB tip
--   and whatever the VolatileDB holds.
-- * @chaindb_blocks@: 'streamAll' of 'GetRawBlock' (@API.hs:907-913@), the
--   selected chain from genesis as the ChainDB serves it.
-- * @chaindb_close@: 'closeDB', 'closeRegistry', and the directory removed.
module LedgerOracle.ChainDB (
  ChainDbEnv,
  newChainDbEnv,
  chainDbOp,
  chainDbOps,
) where

import Cardano.Ledger.BaseTypes (unNonZero)
import Cardano.Protocol.Crypto (StandardCrypto)
import qualified Cardano.Tools.DBAnalyser.Block.Cardano as DBA
import Cardano.Tools.DBAnalyser.HasAnalysis (mkProtocolInfo)
import Control.Exception (SomeException, displayException, onException, try)
import Control.ResourceRegistry (ResourceRegistry, closeRegistry, unsafeNewRegistry, withRegistry)
import Control.Tracer (Tracer, mkTracer)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Short as SBS
import Data.IORef
import qualified Data.Map.Strict as Map
import qualified Data.Set as Set
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import LedgerOracle.Ledger (decodeDiskBlock, extErrPath)
import Ouroboros.Consensus.Block (
  BlockNo (..),
  ChainHash (..),
  Header,
  HeaderHash,
  Point,
  RealPoint (..),
  SlotNo (..),
  blockHash,
  blockNo,
  blockPoint,
  blockRealPoint,
  blockSlot,
  castPoint,
  pointHash,
  pointSlot,
  realPointHash,
  withOriginToMaybe,
 )
import Ouroboros.Consensus.Cardano.Block (CardanoBlock)
import Ouroboros.Consensus.Config (configSecurityParam, configStorage)
import Ouroboros.Consensus.Config.SecurityParam (maxRollbacks)
import Ouroboros.Consensus.HardFork.Combinator (OneEraHash (..))
import Ouroboros.Consensus.Ledger.Extended (ExtValidationError)
import Ouroboros.Consensus.Node.InitStorage (nodeCheckIntegrity, nodeImmutableDbChunkInfo)
import Ouroboros.Consensus.Node.ProtocolInfo (ProtocolInfo (..))
import Ouroboros.Consensus.Storage.ChainDB.API (
  AddBlockPromise (..),
  AddBlockResult (..),
  ChainDB,
  Iterator (..),
  IteratorResult (..),
 )
import qualified Ouroboros.Consensus.Storage.ChainDB.API as ChainDB
import Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment (noPunishment)
import qualified Ouroboros.Consensus.Storage.ChainDB.Impl as ChainDBImpl
import Ouroboros.Consensus.Storage.ChainDB.Impl.Args (
  RelativeMountPoint (..),
  completeChainDbArgs,
  defaultArgs,
  updateTracer,
 )
import Ouroboros.Consensus.Storage.ChainDB.Impl.Types (
  TraceAddBlockEvent (..),
  TraceEvent (..),
  TraceInitChainSelEvent (..),
  TraceValidationEvent (..),
 )
import Ouroboros.Consensus.Storage.Common (BlockComponent (..))
import qualified Ouroboros.Consensus.Storage.LedgerDB as LedgerDB
import Ouroboros.Consensus.Storage.LedgerDB.V2.Backend (SomeBackendArgs (..))
import qualified Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory as InMemory
import Ouroboros.Consensus.Util.IOLike (atomically)
import Ouroboros.Consensus.Util.STM (WithFingerprint (..))
import qualified Ouroboros.Network.AnchoredFragment as AF
import System.Directory (
  copyFile,
  createDirectory,
  createDirectoryIfMissing,
  doesDirectoryExist,
  getTemporaryDirectory,
  listDirectory,
  removePathForcibly,
 )
import System.FS.API (SomeHasFS (..))
import System.FS.API.Types (MountPoint (..))
import System.FS.IO (ioHasFS)
import System.FilePath ((</>))
import System.Random (mkStdGen)

type Blk = CardanoBlock StandardCrypto

-- | One open ChainDB and what the session has given it.
data Session = Session
  { sPInfo :: !(ProtocolInfo Blk)
  , sDir :: !FilePath
  -- ^ The ChainDB's root (its @immutable@, @volatile@, @ledger@ and @gsm@
  -- directories), removed by @chaindb_close@.
  , sDb :: !(IORef (Maybe (ResourceRegistry IO, ChainDB IO Blk)))
  , sGiven :: !(IORef [(RealPoint Blk)])
  -- ^ Every decoded block given to the session, newest first: the hashes
  -- whose 'getIsInvalidBlock' answer @chaindb_tip@ reports.
  , sEvents :: !(IORef [A.Value])
  -- ^ The ChainDB's chain-selection trace events since the last answer,
  -- newest first.
  }

data ChainDbEnv = ChainDbEnv
  { cePInfos :: IORef (Map.Map FilePath (ProtocolInfo Blk))
  , ceSessions :: IORef (Map.Map Int Session)
  , ceNext :: IORef Int
  }

newChainDbEnv :: IO ChainDbEnv
newChainDbEnv = ChainDbEnv <$> newIORef Map.empty <*> newIORef Map.empty <*> newIORef 0

-- | The ops this module answers.
chainDbOps :: [Text]
chainDbOps =
  [ "chaindb_open"
  , "chaindb_add_block"
  , "chaindb_tip"
  , "chaindb_reopen"
  , "chaindb_blocks"
  , "chaindb_close"
  ]

-- | Answer one ChainDB op. 'Left' is an error the RPC layer reports as an
-- error object; chain-selection outcomes (a block not adopted, an invalid
-- block) are 'Right'.
chainDbOp :: ChainDbEnv -> Text -> A.Value -> IO (Either Text A.Value)
chainDbOp env op val = do
  r <- try $ case op of
    "chaindb_open" -> withParsed parseOpen (openOp env)
    "chaindb_add_block" -> withParsed parseAdd (\(sid, raw) -> withSession sid (addBlockOp raw))
    "chaindb_tip" -> withParsed sessionId (\sid -> withSession sid tipOp)
    "chaindb_reopen" -> withParsed sessionId (\sid -> withSession sid reopenOp)
    "chaindb_blocks" -> withParsed sessionId (\sid -> withSession sid blocksOp)
    "chaindb_close" -> withParsed sessionId (closeOp env)
    other -> pure (Left ("unknown op: " <> other))
  case r of
    Right x -> pure x
    Left (e :: SomeException) -> pure (Left ("exception: " <> T.pack (displayException e)))
 where
  withParsed :: (A.Value -> A.Parser a) -> (a -> IO (Either Text A.Value)) -> IO (Either Text A.Value)
  withParsed p k = either (pure . Left . T.pack) k (A.parseEither p val)
  withSession :: Int -> (Session -> IO (Either Text A.Value)) -> IO (Either Text A.Value)
  withSession sid k =
    Map.lookup sid <$> readIORef (ceSessions env) >>= \case
      Nothing -> pure (Left ("unknown session " <> T.pack (show sid)))
      Just s -> k s

sessionId :: A.Value -> A.Parser Int
sessionId = A.withObject "session request" (.: "session")

parseOpen :: A.Value -> A.Parser (FilePath, Maybe FilePath)
parseOpen = A.withObject "chaindb_open" $ \o -> (,) <$> o .: "config" <*> o .:? "from"

parseAdd :: A.Value -> A.Parser (Int, BSL.ByteString)
parseAdd = A.withObject "chaindb_add_block" $ \o -> do
  sid <- o .: "session"
  blockHex <- o .: "block"
  raw <- either (fail . ("block is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip blockHex)))
  pure (sid, BSL.fromStrict raw)

getPInfo :: ChainDbEnv -> FilePath -> IO (ProtocolInfo Blk)
getPInfo env path =
  Map.lookup path <$> readIORef (cePInfos env) >>= \case
    Just p -> pure p
    Nothing -> do
      p <- mkProtocolInfo (DBA.CardanoBlockArgs path Nothing)
      modifyIORef' (cePInfos env) (Map.insert path p)
      pure p

{-------------------------------------------------------------------------------
  Opening and closing
-------------------------------------------------------------------------------}

-- | A fresh, empty directory for one session's ChainDB.
newSessionDir :: ChainDbEnv -> IO (Int, FilePath)
newSessionDir env = do
  tmp <- getTemporaryDirectory
  let root = tmp </> "ledger-oracle-chaindb"
  createDirectoryIfMissing True root
  let go = do
        n <- atomicModifyIORef' (ceNext env) (\i -> (i + 1, i + 1))
        let dir = root </> show n
        r <- try (createDirectory dir)
        case r of
          Right () -> pure (n, dir)
          Left (_ :: SomeException) -> go
  go

-- | Copy a directory tree (regular files and directories only).
copyTree :: FilePath -> FilePath -> IO ()
copyTree src dst = do
  createDirectoryIfMissing True dst
  entries <- listDirectory src
  mapM_
    ( \e -> do
        isDir <- doesDirectoryExist (src </> e)
        if isDir then copyTree (src </> e) (dst </> e) else copyFile (src </> e) (dst </> e)
    )
    entries

openOp :: ChainDbEnv -> (FilePath, Maybe FilePath) -> IO (Either Text A.Value)
openOp env (configPath, from) = do
  pinfo <- getPInfo env configPath
  (sid, dir) <- newSessionDir env
  copied <- case from of
    Nothing -> pure (Right [])
    Just src -> do
      subs <-
        filter snd
          <$> mapM (\d -> (,) d <$> doesDirectoryExist (src </> d)) ["immutable", "volatile"]
      if null subs
        then pure (Left ("no immutable or volatile directory under " <> T.pack src))
        else do
          mapM_ (\(d, _) -> copyTree (src </> d) (dir </> d)) subs
          pure (Right (map (T.pack . fst) subs))
  case copied of
    Left e -> removePathForcibly dir >> pure (Left e)
    Right subs -> do
      s <- Session pinfo dir <$> newIORef Nothing <*> newIORef [] <*> newIORef []
      opened <- openChainDb s `onException` removePathForcibly dir
      writeIORef (sDb s) (Just opened)
      modifyIORef' (ceSessions env) (Map.insert sid s)
      st <- stateJson s
      evs <- takeEvents s
      let k = unNonZero (maxRollbacks (configSecurityParam (pInfoConfig pinfo)))
      pure . Right . A.object $
        ["ok" .= True, "session" .= sid, "k" .= k, "copied" .= subs, "events" .= evs] <> st

-- | The node's 'openChainDB' (@Node.hs:869-883@) over the session's directory,
-- with the in-memory V2 LedgerDB (db-analyser's and db-synthesizer's
-- default, @DBSynthesizer/Run.hs:160-176@), a fixed snapshot-delay seed (it
-- only times snapshot writes) and the trace events recorded.
openChainDb :: Session -> IO (ResourceRegistry IO, ChainDB IO Blk)
openChainDb s = do
  reg <- unsafeNewRegistry
  let ProtocolInfo{pInfoConfig = cfg, pInfoInitLedger = initLedger} = sPInfo s
      -- 'stdMkChainDbHasFS' (Node.hs:1035-1040).
      mkFS (RelativeMountPoint rel) = SomeHasFS (ioHasFS (MountPoint (sDir s </> rel)))
      args =
        updateTracer (sessionTracer s) $
          completeChainDbArgs
            reg
            cfg
            initLedger
            (nodeImmutableDbChunkInfo (configStorage cfg))
            (nodeCheckIntegrity (configStorage cfg))
            mkFS
            mkFS
            (mkStdGen 0)
            (LedgerDB.LedgerDbBackendArgsV2 (SomeBackendArgs InMemory.InMemArgs))
            defaultArgs
  db <- ChainDBImpl.openDB args `onException` closeRegistry reg
  pure (reg, db)

closeChainDb :: Session -> IO ()
closeChainDb s =
  readIORef (sDb s) >>= \case
    Nothing -> pure ()
    Just (reg, db) -> do
      writeIORef (sDb s) Nothing
      ChainDB.closeDB db
      closeRegistry reg

reopenOp :: Session -> IO (Either Text A.Value)
reopenOp s = do
  closeChainDb s
  _ <- takeEvents s
  opened <- openChainDb s
  writeIORef (sDb s) (Just opened)
  st <- stateJson s
  evs <- takeEvents s
  pure . Right . A.object $ ["ok" .= True, "events" .= evs] <> st

closeOp :: ChainDbEnv -> Int -> IO (Either Text A.Value)
closeOp env sid =
  Map.lookup sid <$> readIORef (ceSessions env) >>= \case
    Nothing -> pure (Left ("unknown session " <> T.pack (show sid)))
    Just s -> do
      modifyIORef' (ceSessions env) (Map.delete sid)
      closeChainDb s
      removePathForcibly (sDir s)
      pure (Right (A.object ["ok" .= True]))

{-------------------------------------------------------------------------------
  Adding a block
-------------------------------------------------------------------------------}

-- | 'addBlockAsync' with 'noPunishment', then wait for 'blockWrittenToDisk'
-- and 'blockProcessed' (ChainDB/API.hs:543-591): the ChainDB has run chain
-- selection for the block when the answer is written. A block that does not
-- decode never reaches a ChainDB (BlockFetch decodes it first); it is the
-- answer @{given: false, stage: "decode"}@.
addBlockOp :: BSL.ByteString -> Session -> IO (Either Text A.Value)
addBlockOp raw s =
  readIORef (sDb s) >>= \case
    Nothing -> pure (Left "the session's ChainDB is closed")
    Just (_, db) -> case decodeDiskBlock (pInfoConfig (sPInfo s)) raw of
      Left err ->
        pure . Right $
          A.object ["ok" .= True, "given" .= False, "stage" .= ("decode" :: Text), "err_text" .= err]
      Right blk -> do
        _ <- takeEvents s
        let rp = blockRealPoint blk
        modifyIORef' (sGiven s) (rp :)
        promise <- ChainDB.addBlockAsync db noPunishment blk
        written <- atomically (blockWrittenToDisk promise)
        processed <- atomically (blockProcessed promise)
        (isInvalid, isValid, chain) <-
          atomically $
            (,,)
              <$> (forgetFingerprint <$> ChainDB.getIsInvalidBlock db)
              <*> ChainDB.getIsValid db
              <*> ChainDB.getCurrentChain db
        st <- stateJson s
        evs <- takeEvents s
        pure . Right . A.object $
          [ "ok" .= True
          , "given" .= True
          , "written" .= written
          , "processed" .= case processed of
              SuccesfullyAddedBlock _ -> A.Null
              FailedToAddBlock msg -> A.toJSON msg
          , "block_slot" .= unSlotNo (blockSlot blk)
          , "block_no" .= unBlockNo (blockNo blk)
          , "block_hash" .= hashHex (blockHash blk)
          , "in_fragment" .= AF.pointOnFragment (castPoint (blockPoint blk)) chain
          , "valid" .= isValid rp
          , "block_invalid" .= fmap invalidJson (isInvalid (blockHash blk))
          , "events" .= evs
          ]
            <> st

{-------------------------------------------------------------------------------
  Reading the state
-------------------------------------------------------------------------------}

tipOp :: Session -> IO (Either Text A.Value)
tipOp s = do
  st <- stateJson s
  pure . Right . A.object $ ["ok" .= True] <> st

-- | The tip, the current chain fragment and the invalid blocks among those
-- given to the session.
stateJson :: Session -> IO [A.Pair]
stateJson s =
  readIORef (sDb s) >>= \case
    Nothing -> pure ["open" .= False]
    Just (_, db) -> do
      (tip, tipNo, chain, isInvalid) <-
        atomically $
          (,,,)
            <$> ChainDB.getTipPoint db
            <*> ChainDB.getTipBlockNo db
            <*> ChainDB.getCurrentChain db
            <*> (forgetFingerprint <$> ChainDB.getIsInvalidBlock db)
      given <- reverse <$> readIORef (sGiven s)
      let invalid = dedupe [(rp, e) | rp <- given, Just e <- [isInvalid (realPointHash rp)]]
      pure $
        pointJson "tip" tip
          <> [ "tip_block_no" .= fmap unBlockNo (withOriginToMaybe tipNo)
             , "anchor" .= anchorJson (AF.anchor chain)
             , "chain" .= map headerJson (AF.toOldestFirst chain)
             , "invalid"
                 .= [ A.object (realPointJson rp <> ["err_path" .= fst (extErrPath e), "err_text" .= show e])
                    | (rp, e) <- invalid
                    ]
             ]
 where
  dedupe = go Set.empty
   where
    go _ [] = []
    go seen ((rp, e) : rest)
      | realPointHash rp `Set.member` seen = go seen rest
      | otherwise = (rp, e) : go (Set.insert (realPointHash rp) seen) rest

-- | The selected chain from genesis: 'streamAll' of the raw block and its
-- header (ChainDB/API.hs:907-913), as the ChainDB serves it to BlockFetch.
blocksOp :: Session -> IO (Either Text A.Value)
blocksOp s =
  readIORef (sDb s) >>= \case
    Nothing -> pure (Left "the session's ChainDB is closed")
    Just (_, db) -> withRegistry $ \reg -> do
      it <- ChainDB.streamAll db reg ((,) <$> GetRawBlock <*> GetHeader)
      let loop acc =
            iteratorNext it >>= \case
              IteratorExhausted -> pure (Right (reverse acc))
              IteratorResult (bytes, hdr) -> loop (blockJson bytes hdr : acc)
              IteratorBlockGCed rp -> pure (Left ("block garbage-collected while streaming: " <> T.pack (show rp)))
      r <- loop []
      iteratorClose it
      pure $ fmap (\bs -> A.object ["ok" .= True, "blocks" .= bs]) r
 where
  blockJson :: BSL.ByteString -> Header Blk -> A.Value
  blockJson bytes hdr =
    A.object
      [ "slot" .= unSlotNo (blockSlot hdr)
      , "hash" .= hashHex (blockHash hdr)
      , "block_no" .= unBlockNo (blockNo hdr)
      , "cbor" .= hex (BSL.toStrict bytes)
      ]

{-------------------------------------------------------------------------------
  Trace events
-------------------------------------------------------------------------------}

-- | Records the chain-selection outcome events of 'TraceAddBlockEvent'
-- (@Storage/ChainDB/Impl/Types.hs:903-990@) and the validation events of
-- initial chain selection, in a compact form: the constructor, the block's
-- point, and for 'InvalidBlock' the error path.
sessionTracer :: Session -> Tracer IO (TraceEvent Blk)
sessionTracer s = mkTracer $ \ev -> case eventJson ev of
  Nothing -> pure ()
  Just v -> atomicModifyIORef' (sEvents s) (\vs -> (v : vs, ()))

takeEvents :: Session -> IO [A.Value]
takeEvents s = reverse <$> atomicModifyIORef' (sEvents s) (\vs -> ([], vs))

eventJson :: TraceEvent Blk -> Maybe A.Value
eventJson = \case
  TraceAddBlockEvent ev -> addBlockEvent ev
  TraceInitChainSelEvent (InitChainSelValidation v) -> validationEvent "init" v
  _ -> Nothing
 where
  at name rp extra = Just (A.object (["ev" .= (name :: Text)] <> realPointJson rp <> extra))
  newTip name frag = Just (A.object (["ev" .= (name :: Text)] <> pointJson "tip" (castPoint (AF.headPoint frag))))
  addBlockEvent = \case
    IgnoreBlockOlderThanImmTip rp -> at "IgnoreBlockOlderThanImmTip" rp []
    IgnoreBlockAlreadyInVolatileDB rp -> at "IgnoreBlockAlreadyInVolatileDB" rp []
    IgnoreInvalidBlock rp e -> at "IgnoreInvalidBlock" rp ["err_path" .= fst (extErrPath e)]
    TryAddToCurrentChain rp -> at "TryAddToCurrentChain" rp []
    TrySwitchToAFork rp _ -> at "TrySwitchToAFork" rp []
    StoreButDontChange rp -> at "StoreButDontChange" rp []
    AddedToCurrentChain _ _ _ new _ -> newTip "AddedToCurrentChain" new
    SwitchedToAFork _ _ _ new _ -> newTip "SwitchedToAFork" new
    AddBlockValidation v -> validationEvent "add" v
    _ -> Nothing
  validationEvent :: Text -> TraceValidationEvent Blk -> Maybe A.Value
  validationEvent phase = \case
    InvalidBlock e rp -> at "InvalidBlock" rp ["phase" .= phase, "err_path" .= fst (extErrPath e)]
    ValidCandidate frag ->
      Just (A.object (["ev" .= ("ValidCandidate" :: Text), "phase" .= phase] <> pointJson "tip" (castPoint (AF.headPoint frag))))
    _ -> Nothing

{-------------------------------------------------------------------------------
  JSON helpers
-------------------------------------------------------------------------------}

invalidJson :: ExtValidationError Blk -> A.Value
invalidJson e = A.object ["err_path" .= fst (extErrPath e), "err_text" .= show e]

hashHex :: HeaderHash Blk -> Text
hashHex (OneEraHash h) = hex (SBS.fromShort h)

realPointJson :: RealPoint Blk -> [A.Pair]
realPointJson (RealPoint slot h) = ["slot" .= unSlotNo slot, "hash" .= hashHex h]

pointJson :: A.Key -> Point Blk -> [A.Pair]
pointJson prefix p =
  [ (prefix <> "_slot") .= fmap unSlotNo (withOriginToMaybe (pointSlot p))
  , (prefix <> "_hash") .= case pointHash p of
      GenesisHash -> Nothing
      BlockHash h -> Just (hashHex h)
  ]

headerJson :: Header Blk -> A.Value
headerJson hdr =
  A.object
    [ "slot" .= unSlotNo (blockSlot hdr)
    , "hash" .= hashHex (blockHash hdr)
    , "block_no" .= unBlockNo (blockNo hdr)
    ]

anchorJson :: AF.Anchor (Header Blk) -> A.Value
anchorJson = \case
  AF.AnchorGenesis -> A.Null
  AF.Anchor slot h bno ->
    A.object ["slot" .= unSlotNo slot, "hash" .= hashHex h, "block_no" .= unBlockNo bno]

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
