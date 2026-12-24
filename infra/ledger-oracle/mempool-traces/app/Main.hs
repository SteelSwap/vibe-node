{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE RecordWildCards #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TupleSections #-}
{-# LANGUAGE TypeApplications #-}

-- | mempool-traces: runs scripted command sequences against Haskell's own
-- mempool and writes what it answers, as JSON lines.
--
-- See ../README.md ("Mempool traces"). Everything under test is the
-- ouroboros-consensus 5.5.0.0 release that cardano-node 11.2.4 links:
--
-- * the mempool is the library's own ('openMempoolWithoutSyncThread' of
--   @Ouroboros.Consensus.Mempool.Init@, with @Impl.Common@, @Update@ and
--   @Query@ behind it), opened over a mocked 'LedgerInterface' exactly as
--   consensus-test's @withTestMempoolWithTimeoutConfig@ does
--   (@test/consensus-test/Test/Consensus/Mempool.hs:780-817@);
-- * the ledger is the mock UTxO ledger of the @unstable-mock-block@
--   sublibrary ('SimpleBftBlock' 'SimpleMockCrypto' 'BftMockCrypto');
-- * the test block, its genesis ledger ('testInitLedger', five addresses
--   with 1000 each), its ledger config ('mkTestLedgerConfig') and the two
--   ledger moves ('applyTxToLedger', 'bumpTip') come from consensus-test's
--   @Test.Consensus.Mempool.Util@, compiled unchanged from the 5.5.0.0
--   tarball (the Dockerfile checks its SHA-256).
--
-- Like @prop_Mempool_timeout@ (@Mempool.hs:1340-1387@), each script runs
-- in 'IOSim' ('runSimOrThrow'), so 'testTryAddTx''s injected durations are
-- exact and every answer is deterministic.
--
-- This file only parses the scripts, calls the mempool's record fields and
-- writes JSON. A script is one JSON object per input line:
--
-- > {"name": ..., "max_tx_size": null | n, "capacity_override": null | n,
-- >  "timeouts_ms": null | [soft, hard, capacity], "steps": [step, ...]}
--
-- and its answer is one JSON object per output line (see 'stepJ').
module Main (main) where

import qualified Cardano.Crypto.Hash as Hash
import Codec.Serialise (serialise)
import Control.Monad (forM)
import Control.Monad.Class.MonadTimer.SI (MonadTimer, timeout)
import Control.Monad.Except (runExcept)
import Control.Monad.IOSim (runSimOrThrow)
import Control.Tracer (mkTracer)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BL
import qualified Data.ByteString.Lazy.Char8 as BL8
import qualified Data.List.NonEmpty as NE
import qualified Data.Map.Strict as Map
import qualified Data.Measure as Measure
import qualified Data.Set as Set
import Data.String (fromString)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word32, Word64)
import Ouroboros.Consensus.Block
import Ouroboros.Consensus.Ledger.Abstract hiding (TxIn, TxOut, (.:))
import Ouroboros.Consensus.Ledger.SupportsMempool
import Ouroboros.Consensus.Ledger.Tables.Diff (Delta (..), Diff (..))
import Ouroboros.Consensus.Ledger.Tables.Utils
import Ouroboros.Consensus.Mempool
import Ouroboros.Consensus.Mempool.API (ExnMempoolTimeout (..), MempoolMeasure (..))
import Ouroboros.Consensus.Mempool.Impl.Common (MempoolLedgerDBView (..))
import Ouroboros.Consensus.Mempool.TxSeq (TicketNo (..))
import Ouroboros.Consensus.Mock.Ledger hiding (TxId)
import qualified Ouroboros.Consensus.Mock.Ledger.UTxO as Mock
import Ouroboros.Consensus.Storage.LedgerDB.Forker
import Ouroboros.Consensus.Util.Condense (condense)
import Ouroboros.Consensus.Util.Enclose (Enclosing' (..))
import Ouroboros.Consensus.Util.IOLike
import System.Environment (getArgs)
import System.Exit (exitFailure)
import System.IO (hPutStrLn, stderr)
import Test.Consensus.Mempool.Util
  ( TestBlock
  , TestTx
  , applyTxToLedger
  , bumpTip
  , mkTestLedgerConfig
  , testInitLedger
  )

{-------------------------------------------------------------------------------
  Scripts
-------------------------------------------------------------------------------}

data Who = Local | Remote

onBehalf :: Who -> AddTxOnBehalfOf
onBehalf Local = AddTxForLocalClient
onBehalf Remote = AddTxForRemotePeer

data Step
  = -- | 'addTx' (production), under a 'timeout' of one simulated hour so a
    -- tx that does not fit answers @"blocked"@ instead of deadlocking.
    SAdd Who TestTx
  | -- | 'testTryAddTx' with an injected duration in milliseconds.
    STryAdd Int Who TestTx
  | -- | 'removeTxsEvenIfValid' (non-empty).
    SRemove (NE.NonEmpty Mock.TxId)
  | -- | 'applyTxToLedger' on the mocked LedgerDB tip.
    SApplyToLedger TestTx
  | -- | 'bumpTip' on the mocked LedgerDB tip.
    SBumpTip
  | -- | 'testSyncWithLedger'.
    SSync
  | -- | @atomically getSnapshot@.
    SSnapshot
  | -- | 'getSnapshotFor' the LedgerDB tip ticked to its successor slot plus
    -- the offset.
    SSnapshotFor Word64
  | -- | @atomically getCapacity@.
    SCapacity

data Script = Script
  { scName :: T.Text
  , scMaxTxSize :: Maybe Word32
  , scCapOverride :: Maybe Word32
  , scTimeouts :: Maybe (Int, Int, Int)
  , scSteps :: [Step]
  }

instance A.FromJSON Script where
  parseJSON = A.withObject "Script" $ \o ->
    Script
      <$> o .: "name"
      <*> o .:? "max_tx_size"
      <*> o .:? "capacity_override"
      <*> o .:? "timeouts_ms"
      <*> (mapM parseStep =<< o .: "steps")

parseWho :: T.Text -> A.Parser Who
parseWho "local" = pure Local
parseWho "remote" = pure Remote
parseWho w = fail ("unknown who: " <> T.unpack w)

parseStep :: A.Value -> A.Parser Step
parseStep = A.withObject "Step" $ \o -> do
  op <- o .: "op"
  case op :: T.Text of
    "add" -> SAdd <$> (parseWho =<< o .: "who") <*> (parseTx =<< o .: "tx")
    "try_add" ->
      STryAdd <$> o .: "dt_ms" <*> (parseWho =<< o .: "who") <*> (parseTx =<< o .: "tx")
    "remove" -> do
      ids <- mapM parseHash =<< o .: "txids"
      maybe (fail "remove: empty txids") (pure . SRemove) (NE.nonEmpty ids)
    "apply_to_ledger" -> SApplyToLedger <$> (parseTx =<< o .: "tx")
    "bump_tip" -> pure SBumpTip
    "sync" -> pure SSync
    "snapshot" -> pure SSnapshot
    "snapshot_for" -> SSnapshotFor <$> o .: "slot_offset"
    "capacity" -> pure SCapacity
    _ -> fail ("unknown op: " <> T.unpack op)

parseHash :: Hash.HashAlgorithm h => T.Text -> A.Parser (Hash.Hash h a)
parseHash t = case B16.decode (TE.encodeUtf8 t) of
  Right bs | Just h <- Hash.hashFromBytes bs -> pure h
  _ -> fail ("bad hash: " <> T.unpack t)

-- | @{"expiry": null | slot, "ins": [[txid, ix], ...], "outs": [[addr, amount], ...]}@,
-- built with 'mkSimpleGenTx' (the tx id is 'hashWithSerialiser' of the tx).
parseTx :: A.Value -> A.Parser TestTx
parseTx = A.withObject "Tx" $ \o -> do
  expiry <- o .:? "expiry"
  ins <- o .: "ins"
  outs <- o .: "outs"
  ins' <- forM ins $ \(h, ix) -> (,ix) <$> parseHash h
  pure $
    mkSimpleGenTx $
      Mock.Tx
        (maybe Mock.DoNotExpire (Mock.ExpireAtOnsetOf . SlotNo) expiry)
        (Set.fromList ins')
        [(fromString a, n) | (a, n) <- outs :: [(String, Word)]]

{-------------------------------------------------------------------------------
  JSON of the answers
-------------------------------------------------------------------------------}

hexBS :: BS.ByteString -> T.Text
hexBS = TE.decodeUtf8 . B16.encode

hashHex :: Hash.Hash h a -> T.Text
hashHex = hexBS . Hash.hashToBytes

txIdOf :: TestTx -> T.Text
txIdOf = hashHex . simpleGenTxId

vtxIdOf :: Validated TestTx -> T.Text
vtxIdOf = txIdOf . txForgetValidated

txInJ :: Mock.TxIn -> A.Value
txInJ (h, ix) = A.toJSON (hashHex h, ix)

errJ :: MockError TestBlock -> A.Value
errJ = \case
  MockExpired s1 s2 -> A.object ["MockExpired" .= (unSlotNo s1, unSlotNo s2)]
  MockUtxoError (Mock.MissingInput i) -> A.object ["MissingInput" .= txInJ i]
  MockUtxoError (Mock.InputOutputMismatch a b) -> A.object ["InputOutputMismatch" .= (a, b)]
  MockInvalidHash a b -> A.object ["MockInvalidHash" .= (show a, show b)]
  MockTxSizeTooBig a b -> A.object ["MockTxSizeTooBig" .= (unByteSize32 a, unByteSize32 b)]
  MockMempoolError t -> A.object ["MockMempoolError" .= t]

sizeJ :: MempoolSize -> A.Value
sizeJ (MempoolSize n b) = A.toJSON (n, unByteSize32 b)

measureBytes :: TxMeasure TestBlock -> Word32
measureBytes = unByteSize32 . txMeasureByteSize

pointJ :: Point TestBlock -> A.Value
pointJ GenesisPoint = A.String "origin"
pointJ (BlockPoint s h) = A.toJSON (unSlotNo s, hashHex h)

chainHashJ :: ChainHash TestBlock -> A.Value
chainHashJ GenesisHash = A.String "genesis"
chainHashJ (BlockHash h) = A.String (hashHex h)

diffsJ :: LedgerTables TestBlock DiffMK -> A.Value
diffsJ (LedgerTables (DiffMK (Diff m))) =
  A.toJSON [A.toJSON (txInJ k, deltaJ d) | (k, d) <- Map.toList m]
 where
  deltaJ Delete = A.String "delete"
  deltaJ (Insert (addr, amt)) = A.object ["insert" .= (condense addr, amt)]

addResJ :: MempoolAddTxResult TestBlock -> A.Value
addResJ = \case
  MempoolTxAdded vtx df -> A.object ["added" .= vtxIdOf vtx, "diffs" .= diffsJ df]
  MempoolTxRejected tx err -> A.object ["rejected" .= txIdOf tx, "err" .= errJ err]

detailsJ :: MempoolRejectionDetails -> A.Value
detailsJ MempoolRejectedByLedger = A.String "ledger"
detailsJ (MempoolRejectedByTimeoutSoft d) =
  A.object ["timeout_soft" .= (realToFrac d :: Double)]

evJ :: TraceEventMempool TestBlock -> A.Value
evJ = \case
  TraceMempoolAddedTx vtx b a ->
    ev "added" ["txid" .= vtxIdOf vtx, "before" .= sizeJ b, "after" .= sizeJ a]
  TraceMempoolRejectedTx tx err det sz ->
    ev "rejected" ["txid" .= txIdOf tx, "err" .= errJ err, "details" .= detailsJ det, "size" .= sizeJ sz]
  TraceMempoolRemoveTxs xs sz ->
    ev "removed" ["txs" .= [A.toJSON (txIdOf t, errJ e) | (t, e) <- xs], "size" .= sizeJ sz]
  TraceMempoolManuallyRemovedTxs ids txs sz ->
    ev
      "manually_removed"
      [ "ids" .= map (hashHex . unSimpleGenTxId) (NE.toList ids)
      , "invalidated" .= map txIdOf txs
      , "size" .= sizeJ sz
      ]
  TraceMempoolSynced RisingEdge -> ev "synced" ["edge" .= ("rising" :: T.Text)]
  TraceMempoolSynced (FallingEdgeWith _) -> ev "synced" ["edge" .= ("falling" :: T.Text)]
  TraceMempoolCapacityChanged a b ->
    ev "capacity_changed" ["before" .= measureBytes a, "after" .= measureBytes b]
  TraceMempoolSyncNotNeeded p -> ev "sync_not_needed" ["point" .= pointJ p]
  TraceMempoolAttemptingAdd tx -> ev "attempting" ["txid" .= txIdOf tx]
  TraceMempoolTipMovedBetweenSTMBlocks -> ev "tip_moved" []
 where
  ev :: T.Text -> [A.Pair] -> A.Value
  ev name rest = A.object (("ev" .= name) : rest)

-- | Every field of the snapshot record: the txs with tickets and sizes,
-- 'snapshotTxsAfter' and 'snapshotLookupTx' for every ticket up to two past
-- the newest, 'snapshotHasTx' for every tx the script has named so far,
-- the size, slot, state hash and point, and 'snapshotPartition' at a fixed
-- list of block limits (with a zero endorser-block limit, as the forge).
snapJ :: [TestTx] -> MempoolSnapshot TestBlock -> A.Value
snapJ known MempoolSnapshot{..} =
  A.object
    [ "txs" .= [A.toJSON (vtxIdOf vtx, unTicket t, measureBytes sz) | (vtx, t, sz) <- snapshotTxs]
    , "after" .= [map (\(_, t, _) -> unTicket t) (snapshotTxsAfter (TicketNo n)) | n <- ticketRange]
    , "lookup" .= [maybe A.Null (A.String . vtxIdOf) (snapshotLookupTx (TicketNo n)) | n <- ticketRange]
    , "has" .= [snapshotHasTx (txId tx) | tx <- known]
    , "size" .= sizeJ snapshotMempoolSize
    , "slot" .= unSlotNo snapshotSlotNo
    , "state_hash" .= chainHashJ (castHash snapshotStateHash)
    , "point" .= pointJ (castPoint snapshotPoint)
    , "partition"
        .= [ let (inBlock, blockSize, inEb, _) = snapshotPartition (limit l) Measure.zero
              in A.toJSON (l, map vtxIdOf inBlock, measureBytes (mmTxMeasure blockSize), length inEb)
           | l <- partitionLimits
           ]
    ]
 where
  unTicket (TicketNo n) = n
  newest = maximum (0 : [unTicket t | (_, t, _) <- snapshotTxs])
  ticketRange = [0 .. newest + 2]
  limit l = TxMeasure (IgnoringOverflow (ByteSize32 l)) TrivialTxMeasurePhase2

partitionLimits :: [Word32]
partitionLimits = [0, 50, 100, 200, 300, 512, 1024, 4096]

{-------------------------------------------------------------------------------
  Running a script
-------------------------------------------------------------------------------}

fromMs :: Int -> DiffTime
fromMs x = fromIntegral x / 1000

execScript :: forall m. (IOLike m, MonadTimer m) => Script -> m A.Value
execScript Script{scName, scMaxTxSize, scCapOverride, scTimeouts, scSteps} = do
  ledgerVar <- uncheckedNewTVarM testInitLedger
  evVar <- uncheckedNewTVarM []
  knownVar <- uncheckedNewTVarM ([] :: [TestTx])
  -- consensus-test's withTestMempoolWithTimeoutConfig (Mempool.hs:784-802)
  let ledgerInterface =
        LedgerInterface
          { getCurrentLedgerState = do
              st <- readTVar ledgerVar
              pure $
                MempoolLedgerDBView
                  (forgetLedgerTables st)
                  ( pure $
                      Right $
                        ReadOnlyForker
                          { roforkerClose = pure ()
                          , roforkerReadTables =
                              pure . ltliftA2 restrictValuesMK (projectLedgerTables st)
                          , roforkerRangeReadTables = const $ pure (emptyLedgerTables, Nothing)
                          , roforkerGetLedgerState = pure $ forgetLedgerTables st
                          , roforkerReadStatistics = pure $ Statistics 0
                          }
                  )
          }
      tracer = mkTracer $ \e -> atomically $ modifyTVar evVar (e :)
  mempool <- openMempoolWithoutSyncThread ledgerInterface cfg override timeoutConfig tracer
  stepsJ <- forM scSteps $ \step -> do
    noteTxs knownVar step
    known <- atomically $ readTVar knownVar
    res <- runStep ledgerVar mempool known step
    evs <- atomically $ do
      es <- readTVar evVar
      writeTVar evVar []
      pure (reverse es)
    tip <- atomically $ ledgerTipPoint <$> readTVar ledgerVar
    pure $ A.object ["result" .= res, "trace" .= map evJ evs, "ledger_tip" .= pointJ tip]
  known <- atomically $ readTVar knownVar
  pure $
    A.object
      [ "name" .= scName
      , "steps" .= stepsJ
      , "txs" .= [A.toJSON (txIdOf tx, hexBS (BL.toStrict (serialise (simpleGenTx tx)))) | tx <- known]
      ]
 where
  cfg = mkTestLedgerConfig MockConfig{mockCfgMaxTxSize = ByteSize32 <$> scMaxTxSize}
  override =
    maybe NoMempoolCapacityBytesOverride (MempoolCapacityBytesOverride . ByteSize32) scCapOverride
  timeoutConfig =
    (\(s, h, c) -> MempoolTimeoutConfig (fromMs s) (fromMs h) (fromMs c)) <$> scTimeouts

  noteTxs :: StrictTVar m [TestTx] -> Step -> m ()
  noteTxs knownVar = \case
    SAdd _ tx -> note tx
    STryAdd _ _ tx -> note tx
    SApplyToLedger tx -> note tx
    _ -> pure ()
   where
    note tx = atomically $ modifyTVar knownVar $ \ks ->
      if txIdOf tx `elem` map txIdOf ks then ks else ks ++ [tx]

  timeoutJ :: Either ExnMempoolTimeout a -> (a -> A.Value) -> A.Value
  timeoutJ (Left (MkExnMempoolTimeout dur _)) _ =
    A.object ["exn_mempool_timeout" .= (realToFrac dur :: Double)]
  timeoutJ (Right a) k = k a

  runStep ::
    StrictTVar m (LedgerState TestBlock ValuesMK) ->
    Mempool m TestBlock ->
    [TestTx] ->
    Step ->
    m A.Value
  runStep ledgerVar mempool known = \case
    SAdd who tx -> do
      r <- try $ timeout 3600 (addTx mempool (onBehalf who) tx)
      pure $ timeoutJ r $ maybe (A.String "blocked") addResJ
    STryAdd ms who tx -> do
      r <- try $ testTryAddTx mempool (fromMs ms) (onBehalf who) tx
      pure $ timeoutJ r $ maybe (A.String "no_space") addResJ
    SRemove ids -> do
      removeTxsEvenIfValid mempool (SimpleGenTxId <$> ids)
      pure (A.String "ok")
    SApplyToLedger tx -> atomically $ do
      st <- readTVar ledgerVar
      case runExcept (applyTxToLedger cfg st tx) of
        Left e -> pure $ A.object ["ledger_error" .= errJ e]
        Right st' -> writeTVar ledgerVar st' >> pure (A.String "ok")
    SBumpTip -> do
      atomically $ modifyTVar ledgerVar bumpTip
      pure (A.String "ok")
    SSync -> snapJ known <$> testSyncWithLedger mempool
    SSnapshot -> snapJ known <$> atomically (getSnapshot mempool)
    SSnapshotFor offset -> do
      st <- atomically $ readTVar ledgerVar
      let slot0 = case ledgerTipSlot st of
            Origin -> 0
            NotOrigin s -> succ s
          slot = slot0 + SlotNo offset
          ticked = applyChainTick OmitLedgerEvents cfg slot (forgetLedgerTables st)
          readTables = pure . ltliftA2 restrictValuesMK (projectLedgerTables st)
      snap <- getSnapshotFor mempool slot ticked readTables
      pure $ A.object ["slot" .= unSlotNo slot, "snapshot" .= snapJ known snap]
    SCapacity -> A.toJSON . measureBytes <$> atomically (getCapacity mempool)

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

versions :: [(String, String)]
versions =
  [ ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("cardano-crypto-class", VERSION_cardano_crypto_class)
  , ("io-sim", VERSION_io_sim)
  , ("serialise", VERSION_serialise)
  , ("aeson", VERSION_aeson)
  , ("base", VERSION_base)
  ]

main :: IO ()
main =
  getArgs >>= \case
    ["--version"] -> putStrLn $ unwords [k <> "-" <> v | (k, v) <- versions]
    ["version", "--json"] -> BL8.putStrLn $ A.encode $ Map.fromList versions
    ["run"] -> do
      inp <- BL.getContents
      let scripts = filter (not . BL.null) (BL8.lines inp)
      mapM_ runLine scripts
    _ -> do
      hPutStrLn stderr "usage: mempool-traces --version | version --json | run < scripts.jsonl"
      exitFailure
 where
  runLine line = case A.eitherDecode line of
    Left e -> hPutStrLn stderr ("bad script: " <> e) >> exitFailure
    Right script -> BL8.putStrLn $ A.encode $ runSimOrThrow (execScript script)
