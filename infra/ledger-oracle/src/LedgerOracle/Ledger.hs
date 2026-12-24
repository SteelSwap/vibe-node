{-# LANGUAGE DataKinds #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The ledger-state endpoints: @load_snapshot@, @tick@, @apply_tx@,
-- @digests@ (module m7.0.10), @summary@ (module m7.3.12).
--
-- The oracle keeps ledger states in memory under small integer ids. Each
-- step reuses the 11.2.4 code path the node itself runs; nothing here
-- re-implements a ledger or LedgerDB rule. Haskell counterparts (ouroboros-
-- consensus 5.5.0.0, paths under @ouroboros-consensus/src/@):
--
-- * @load_snapshot@: the LedgerDB V2 in-memory backend's own snapshot loader,
--   'openStateRefFromSnapshot' of the @Mem@ backend
--   (@ouroboros-consensus/.../Storage/LedgerDB/V2/InMemory.hs:231-275@,
--   'loadSnapshot': metadata, @state@ file through
--   'decodeDiskExtLedgerState', @tables@ file, CRC check), then the handle's
--   'readAll' (@V2/LedgerSeq.hs:126@). The node configuration is read the way
--   db-analyser reads it ('mkProtocolInfo' of
--   @unstable-cardano-tools/Cardano/Tools/DBAnalyser/Block/Cardano.hs:142-168@).
-- * @tick@: the mempool's 'tickLedgerState'
--   (@.../Mempool/Impl/Common.hs:338-358@): 'applyChainTick' with
--   'OmitLedgerEvents', at the given slot or, by default, the slot after the
--   ledger tip ('ForgeInUnknownSlot').
-- * @apply_tx@: the mempool's add-transaction path for one transaction
--   (@.../Mempool/Update.hs:209@ 'txMeasurePhase1', @:239@ the tx's keys
--   read from the anchor's tables, @:338-347@ 'applyMempoolDiffs' and
--   'txMeasurePhase2', @Mempool/Impl/Common.hs:383-405@
--   'validateNewTransaction' = 'applyTx', then 'prependMempoolDiffs' so the
--   next transaction sees this one's outputs). Local submission uses
--   'Intervene' (@Mempool/Update.hs:99-131@), which is the default here.
-- * @digests@: hashes and encodings of the state; see 'digestsJson'.
-- * @summary@: the hard fork 'History.Summary' of a loaded (unticked) state,
--   'hardForkSummary' of the HFC 'HasHardForkHistory' instance
--   (@.../HardFork/Combinator/Ledger.hs:326-331@: 'State.reconstructSummaryLedger'
--   of the ledger config and the per-era telescope), wrapped by
--   'History.mkInterpreter' and written with its 'Serialise' instance
--   (@.../HardFork/History/Qry.hs:558-564@, @History/Summary.hs:573-632@):
--   the bytes a LocalStateQuery @GetInterpreter@ answer carries
--   (@HardFork/Combinator/Ledger/Query.hs:577-581@ 'encodeQueryHardForkResult').
module LedgerOracle.Ledger (
  LedgerEnv,
  newLedgerEnv,
  ledgerOp,
  ledgerOps,
) where

import qualified Cardano.Crypto.Hash as Hash
import Cardano.Ledger.Babbage (BabbageEra)
import Cardano.Ledger.Binary (
  Annotator,
  DecCBOR,
  DecoderError,
  EncCBOR,
  decCBOR,
  decodeFullAnnotator,
  serialize',
 )
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Core (Tx, TxLevel (TopTx), eraProtVerLow)
import Cardano.Ledger.Dijkstra (DijkstraEra)
import qualified Cardano.Ledger.Shelley.LedgerState as SL
import Cardano.Ledger.State (UTxO (..), utxoL)
import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Slotting.Slot (EpochNo (..), WithOrigin (..), withOriginToMaybe)
import qualified Cardano.Tools.DBAnalyser.Block.Cardano as DBA
import Cardano.Tools.DBAnalyser.HasAnalysis (mkProtocolInfo)
import qualified Codec.CBOR.Write as CBOR
import Codec.Serialise (Serialise, serialise)
import Control.Exception (SomeException, displayException, evaluate, try)
import Control.Monad.Except (runExcept, runExceptT)
import Control.ResourceRegistry (runWithTempRegistry)
import Control.Tracer (nullTracer)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.KeyMap as KM
import Data.Maybe (fromMaybe)
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Short as SBS
import Data.IORef
import qualified Data.Map.Strict as Map
import Data.Proxy (Proxy (..))
import Data.SOP.Functors (Flip (..))
import Data.SOP.Strict (NS (..))
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import Lens.Micro ((^.))
import LedgerOracle.Decode (genTxIdRaw)
import Ouroboros.Consensus.Block (
  ChainHash (..),
  Point,
  SlotNo (..),
  castPoint,
  pointHash,
  pointSlot,
 )
import Ouroboros.Consensus.Cardano.Block (
  CardanoBlock,
  CardanoEras,
  CardanoGenTx,
  pattern ApplyTxErrBabbage,
  pattern ApplyTxErrConway,
  pattern ApplyTxErrDijkstra,
  pattern GenTxBabbage,
  pattern GenTxConway,
  pattern GenTxDijkstra,
 )
import Ouroboros.Consensus.Cardano.Node (pattern CardanoNodeToClientVersion19)
import Ouroboros.Consensus.Config (TopLevelConfig, configCodec, configLedger)
import Ouroboros.Consensus.HardFork.Abstract (hardForkSummary)
import Ouroboros.Consensus.HardFork.Combinator (OneEraHash (..))
import qualified Ouroboros.Consensus.HardFork.History as History
import Ouroboros.Consensus.HardFork.Combinator.Basics (LedgerState (HardForkLedgerState))
import Ouroboros.Consensus.HardFork.Combinator.Ledger (
  FlipTickedLedgerState (..),
  Ticked (TickedHardForkLedgerState),
 )
import qualified Ouroboros.Consensus.HardFork.Combinator.State as State
import Ouroboros.Consensus.HeaderValidation (HeaderState (..))
import Ouroboros.Consensus.Ledger.Abstract (
  ComputeLedgerEvents (OmitLedgerEvents),
  applyChainTick,
  getTip,
 )
import Ouroboros.Consensus.Ledger.Extended (ExtLedgerState (..), encodeDiskExtLedgerState)
import Ouroboros.Consensus.Ledger.SupportsMempool (
  ApplyTxErr,
  WhetherToIntervene (..),
  applyMempoolDiffs,
  applyTx,
  getTransactionKeySets,
  prependMempoolDiffs,
  txMeasurePhase1,
  txMeasurePhase2,
 )
import Ouroboros.Consensus.Ledger.Tables (
  DiffMK (..),
  EmptyMK,
  KeysMK (..),
  LedgerTables (..),
  ValuesMK (..),
  ltliftA2,
  CanStowLedgerTables (stowLedgerTables),
  withLedgerTables,
 )
import Ouroboros.Consensus.Ledger.Tables.Diff (Diff (..))
import Ouroboros.Consensus.Ledger.Tables.Utils (forgetLedgerTables, ltprj, restrictValuesMK)
import Ouroboros.Consensus.Node.ProtocolInfo (ProtocolInfo (..))
import Ouroboros.Consensus.Node.Serialisation (encodeNodeToClient)
import Ouroboros.Consensus.Protocol.Abstract (ChainDepState)
import Ouroboros.Consensus.Block (BlockProtocol)
import Ouroboros.Consensus.Shelley.Ledger (
  LedgerState (..),
  ShelleyBlock,
  Ticked (..),
  mkShelleyTx,
 )
import Ouroboros.Consensus.Shelley.Eras (ShelleyBasedEra)
import Ouroboros.Consensus.Storage.LedgerDB.Snapshots (encodeL, snapshotFromPath)
import Ouroboros.Consensus.Storage.LedgerDB.V2.Backend (Backend (..))
import qualified Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory as InMemory
import qualified Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq as LS
import Ouroboros.Consensus.TypeFamilyWrappers (WrapChainDepState (..))
import System.FS.API (SomeHasFS (..))
import System.FS.API.Types (MountPoint (..))
import System.FS.IO (ioHasFS)
import System.FilePath (dropTrailingPathSeparator, splitFileName)

type Blk = CardanoBlock StandardCrypto

-- | A ledger state held by the oracle.
data Entry
  = -- | An unticked extended ledger state and its UTxO tables, as read from
    -- a snapshot.
    Unticked
      !(TopLevelConfig Blk)
      !(ExtLedgerState Blk EmptyMK)
      !(LedgerTables Blk ValuesMK)
  | -- | The mempool's view: the unticked state's tables, the ticked ledger
    -- state, and the diffs of every transaction applied since the tick
    -- (the mempool's @isLedgerState@).
    TickedSt
      !(TopLevelConfig Blk)
      !(ExtLedgerState Blk EmptyMK)
      !(LedgerTables Blk ValuesMK)
      !SlotNo
      !(Ticked LedgerState Blk DiffMK)
      !Int

data LedgerEnv = LedgerEnv
  { envConfigs :: IORef (Map.Map FilePath (TopLevelConfig Blk))
  , envStates :: IORef (Map.Map Int Entry)
  , envNext :: IORef Int
  }

newLedgerEnv :: IO LedgerEnv
newLedgerEnv = LedgerEnv <$> newIORef Map.empty <*> newIORef Map.empty <*> newIORef 0

-- | The ops this module answers.
ledgerOps :: [Text]
ledgerOps = ["load_snapshot", "tick", "apply_tx", "digests", "summary", "drop_state"]

-- | Answer one ledger op. 'Left' is an error the RPC layer reports as an
-- error object; ledger verdicts (a rejected transaction) are 'Right'.
ledgerOp :: LedgerEnv -> Text -> A.Value -> IO (Either Text A.Value)
ledgerOp env op val = do
  r <- try $ case op of
    "load_snapshot" -> withParsed parseLoad (loadSnapshotOp env)
    "tick" -> withParsed parseTick (tickOp env)
    "apply_tx" -> withParsed parseApply (applyTxOp env)
    "digests" -> withParsed parseDigests $ \(sid, wantNes) ->
      fmap (fmap (dropNes wantNes)) (digestsOp env sid)
    "summary" -> withParsed (A.withObject "summary" (.: "state")) (summaryOp env)
    "drop_state" -> withParsed (A.withObject "drop_state" (.: "state")) $ \sid -> do
      modifyIORef' (envStates env) (Map.delete sid)
      pure (Right (A.object ["ok" .= True]))
    other -> pure (Left ("unknown op: " <> other))
  case r of
    Right x -> pure x
    Left (e :: SomeException) -> pure (Left ("exception: " <> T.pack (displayException e)))
 where
  withParsed :: (A.Value -> A.Parser a) -> (a -> IO (Either Text A.Value)) -> IO (Either Text A.Value)
  withParsed p k = either (pure . Left . T.pack) k (A.parseEither p val)

-- | @{"state": id, "nes": bool?}@: with @nes@ the answer also carries
-- @nes_cbor@, the whole 'SL.NewEpochState' (UTxO stowed), so a ledger-rule
-- vector can hold its starting state. Off by default: it is as large as the
-- UTxO, and laziness means it is never encoded unless asked for.
parseDigests :: A.Value -> A.Parser (Int, Bool)
parseDigests = A.withObject "digests" $ \o -> (,) <$> o .: "state" <*> (fromMaybe False <$> o .:? "nes")

dropNes :: Bool -> A.Value -> A.Value
dropNes True v = v
dropNes False (A.Object o) = A.Object (KM.delete "nes_cbor" o)
dropNes False v = v

parseLoad :: A.Value -> A.Parser (FilePath, FilePath)
parseLoad = A.withObject "load_snapshot" $ \o -> (,) <$> o .: "path" <*> o .: "config"

parseTick :: A.Value -> A.Parser (Int, Maybe Word64)
parseTick = A.withObject "tick" $ \o -> (,) <$> o .: "state" <*> o .:? "slot"

data ApplyReq = ApplyReq
  { arState :: Int
  , arCbor :: BS.ByteString
  , arEra :: Maybe Text
  , arIntervene :: Bool
  }

parseApply :: A.Value -> A.Parser ApplyReq
parseApply = A.withObject "apply_tx" $ \o -> do
  sid <- o .: "state"
  cborHex <- o .: "cbor"
  cbor <- either (fail . ("cbor is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip cborHex)))
  era <- o .:? "era"
  intervene <- maybe True id <$> o .:? "intervene"
  pure (ApplyReq sid cbor era intervene)

store :: LedgerEnv -> Entry -> IO Int
store env e = do
  n <- atomicModifyIORef' (envNext env) (\i -> (i + 1, i + 1))
  modifyIORef' (envStates env) (Map.insert n e)
  pure n

lookupState :: LedgerEnv -> Int -> IO (Either Text Entry)
lookupState env sid =
  maybe (Left ("unknown state id " <> T.pack (show sid))) Right . Map.lookup sid <$> readIORef (envStates env)

getConfig :: LedgerEnv -> FilePath -> IO (TopLevelConfig Blk)
getConfig env path = do
  cached <- Map.lookup path <$> readIORef (envConfigs env)
  case cached of
    Just c -> pure c
    Nothing -> do
      pInfo <- mkProtocolInfo (DBA.CardanoBlockArgs path Nothing)
      let c = pInfoConfig pInfo
      modifyIORef' (envConfigs env) (Map.insert path c)
      pure c

{-------------------------------------------------------------------------------
  load_snapshot
-------------------------------------------------------------------------------}

loadSnapshotOp :: LedgerEnv -> (FilePath, FilePath) -> IO (Either Text A.Value)
loadSnapshotOp env (path, configPath) = do
  let (parent, name) = splitFileName (dropTrailingPathSeparator path)
  case snapshotFromPath name of
    Nothing -> pure (Left ("not a snapshot directory name (<slot>[_<suffix>]): " <> T.pack name))
    Just ds -> do
      top <- getConfig env configPath
      let shfs = SomeHasFS (ioHasFS (MountPoint parent))
      res <-
        runWithTempRegistry $
          (\r -> (r, ())) <$> mkResources (Proxy @Blk) nullTracer InMemory.InMemArgs shfs
      loaded <- runExceptT (openStateRefFromSnapshot nullTracer (configCodec top) shfs res ds)
      case loaded of
        Left err -> pure (Right (A.object ["ok" .= False, "error_text" .= show err]))
        Right (sref, _realPoint) -> do
          let ext = LS.state sref
          values <- LS.readAll (LS.tables sref) ext
          _ <- evaluate values
          sid <- store env (Unticked top ext values)
          pure . Right $
            A.object
              ( ["ok" .= True, "state" .= sid, "era" .= eraName (ledgerEraIndex (ledgerState ext))]
                  <> pointJson (castPoint (getTip ext))
              )

{-------------------------------------------------------------------------------
  tick
-------------------------------------------------------------------------------}

tickOp :: LedgerEnv -> (Int, Maybe Word64) -> IO (Either Text A.Value)
tickOp env (sid, mslot) =
  lookupState env sid >>= \case
    Left e -> pure (Left e)
    Right (TickedSt{}) -> pure (Left "state is already ticked; tick an unticked state (load_snapshot)")
    Right (Unticked top ext values) -> do
      let tipPoint = castPoint (getTip ext) :: Point Blk
          slot = case mslot of
            Just s -> SlotNo s
            Nothing -> case pointSlot tipPoint of
              -- Mempool/Impl/Common.hs:350-354: the slot after the tip.
              At s -> succ s
              Origin -> SlotNo 0
          ticked = applyChainTick OmitLedgerEvents (configLedger top) slot (ledgerState ext)
      _ <- evaluate ticked
      sid' <- store env (TickedSt top ext values slot ticked 0)
      pure . Right $
        A.object
          [ "ok" .= True
          , "state" .= sid'
          , "slot" .= unSlotNo slot
          , "era" .= eraName (tickedEraIndex ticked)
          ]


{-------------------------------------------------------------------------------
  apply_tx
-------------------------------------------------------------------------------}

applyTxOp :: LedgerEnv -> ApplyReq -> IO (Either Text A.Value)
applyTxOp env req =
  lookupState env (arState req) >>= \case
    Left e -> pure (Left e)
    Right Unticked{} -> pure (Left "apply_tx needs a ticked state (call tick first, as the mempool does)")
    Right (TickedSt top ext values slot ticked n) -> do
      let era = maybe (eraName (tickedEraIndex ticked)) T.toLower (arEra req)
      case decodeGenTx era (arCbor req) of
        Left e -> pure (Left e)
        Right (Left decodeErr) ->
          pure . Right $
            A.object
              [ "ok" .= True
              , "accepted" .= False
              , "stage" .= ("decode" :: Text)
              , "err_text" .= decodeErr
              ]
        Right (Right gtx) -> do
          let cfg = configLedger top
              wti = if arIntervene req then Intervene else DoNotIntervene
              -- Mempool/Update.hs:209: phase 1 on the state without values.
              phase1 = runExcept (txMeasurePhase1 cfg (forgetLedgerTables ticked) gtx)
              -- Mempool/Update.hs:239: the mempool reads only the tx's keys
              -- from the anchor ('roforkerReadTables'; the in-memory
              -- backend's 'implRead', V2/InMemory.hs:118-119, is
              -- 'Map.restrictKeys'), then (:342-347) reads them through the
              -- diffs of everything applied so far.
              keys = getTransactionKeySets gtx
              withValues = applyMempoolDiffs (ltliftA2 restrictValuesMK values keys) keys ticked
              phase2 = runExcept (txMeasurePhase2 cfg withValues gtx)
              applied = runExcept (applyTx cfg wti slot gtx withValues)
              rejected stage err =
                pure . Right $
                  A.object
                    [ "ok" .= True
                    , "accepted" .= False
                    , "stage" .= (stage :: Text)
                    , "err_text" .= show err
                    , "era_err_text" .= eraErrText err
                    , "err_cbor" .= hex (CBOR.toStrictByteString (encodeNodeToClient @Blk (configCodec top) CardanoNodeToClientVersion19 err))
                    , "n2c_version" .= ("NodeToClientV_23" :: Text)
                    ]
          case phase1 of
            Left err -> rejected "txMeasurePhase1" err
            Right _ -> case phase2 of
              Left err -> rejected "txMeasurePhase2" err
              Right _ -> case applied of
                Left err -> rejected "applyTx" err
                Right (st', _vtx) -> do
                  -- Mempool/Impl/Common.hs:400: isLedgerState = prependMempoolDiffs isLedgerState st'
                  let ticked' = prependMempoolDiffs ticked st'
                  _ <- evaluate ticked'
                  sid' <- store env (TickedSt top ext values slot ticked' (n + 1))
                  let (_, raw) = genTxIdRaw gtx
                  pure . Right $
                    A.object
                      [ "ok" .= True
                      , "accepted" .= True
                      , "txid" .= hex (SBS.fromShort raw)
                      , "state" .= sid'
                      ]

-- | Decode an era transaction the way the node's codecs do: the 'FromCBOR'
-- instance of 'GenTx' (@Shelley/Ledger/Mempool.hs:285-290@) is 'eraDecoder'
-- (the era's 'eraProtVerLow') inside a CBOR-in-CBOR wrapper that rejects
-- trailing bytes (ouroboros-network @Ouroboros/Network/Block.hs:477-486@);
-- here the payload is given unwrapped. Then wrap it as the era's 'GenTx'
-- ('mkShelleyTx', @Shelley/Ledger/Mempool.hs:228-230@).
-- Outer 'Left': unsupported era; inner 'Left': Haskell rejects the bytes.
decodeGenTx :: Text -> BS.ByteString -> Either Text (Either Text (CardanoGenTx StandardCrypto))
decodeGenTx era bytes = case era of
  "babbage" -> Right (GenTxBabbage . mkShelleyTx <$> dec @BabbageEra)
  "conway" -> Right (GenTxConway . mkShelleyTx <$> dec @ConwayEra)
  "dijkstra" -> Right (GenTxDijkstra . mkShelleyTx <$> dec @DijkstraEra)
  other -> Left ("apply_tx supports babbage, conway and dijkstra transactions, not " <> other)
 where
  dec :: forall e. (ShelleyBasedEra e, DecCBOR (Annotator (Tx TopTx e))) => Either Text (Tx TopTx e)
  dec =
    case decodeFullAnnotator (eraProtVerLow @e) "Tx" decCBOR (BSL.fromStrict bytes) :: Either DecoderError (Tx TopTx e) of
      Left err -> Left (T.pack (show err))
      Right tx -> Right tx

eraErrText :: ApplyTxErr Blk -> Maybe String
eraErrText = \case
  ApplyTxErrBabbage e -> Just (show e)
  ApplyTxErrConway e -> Just (show e)
  ApplyTxErrDijkstra e -> Just (show e)
  _ -> Nothing

{-------------------------------------------------------------------------------
  digests
-------------------------------------------------------------------------------}

digestsOp :: LedgerEnv -> Int -> IO (Either Text A.Value)
digestsOp env sid =
  lookupState env sid >>= \case
    Left e -> pure (Left e)
    Right (Unticked top ext values) -> do
      let extBytes = CBOR.toLazyByteString (encodeL (encodeDiskExtLedgerState (configCodec top)) ext)
          HardForkLedgerState perEra = withLedgerTables (ledgerState ext) values
      pure $ do
        view <- shelleyView (State.tip perEra) (\(Flip st) -> shelleyLedgerState (stowLedgerTables st))
        pure . A.object $
          [ "ok" .= True
          , "ticked" .= False
          , "ext_ledger_state_sha256" .= hex (sha256 (BSL.toStrict extBytes))
          , "praos_state_cbor" .= fmap hex (chainDepBytes (State.tip (headerStateChainDep (headerState ext))))
          ]
            <> view
            <> pointJson (castPoint (getTip ext))
    Right (TickedSt _top _ext values slot ticked n) -> do
      -- The whole UTxO the mempool sees: the snapshot's entries and every
      -- key the accepted transactions' diffs touch (their new outputs).
      let LedgerTables (ValuesMK m) = values
          LedgerTables (DiffMK (Diff d)) = ltprj ticked
          allKeys = LedgerTables (KeysMK (Map.keysSet m <> Map.keysSet d))
          TickedHardForkLedgerState _ perEra = applyMempoolDiffs values allKeys ticked
      pure $ do
        view <-
          shelleyView
            (State.tip perEra)
            (\(FlipTickedLedgerState st) -> tickedShelleyLedgerState (stowLedgerTables st))
        pure . A.object $
          [ "ok" .= True
          , "ticked" .= True
          , "slot" .= unSlotNo slot
          , "txs_applied" .= n
          , "ext_ledger_state_sha256" .= A.Null
          , "praos_state_cbor" .= A.Null
          ]
            <> view

-- | Digests of the current era's 'SL.NewEpochState', with the UTxO stowed
-- back into it ('stowLedgerTables', @Shelley/Ledger/Ledger.hs:422-450@).
-- Everything is encoded with the ledger's own 'EncCBOR' at the era's
-- 'eraProtVerLow', the version the node writes ledger state with
-- (@Shelley/Ledger/Ledger.hs@ 'encodeShelleyLedgerState').
--
-- * @utxo_sha256@: SHA-256 of the 'UTxO' encoding, a CBOR map in 'TxIn'
--   order (the ledger's @Map TxIn TxOut@).
-- * @pparams_cbor@: the current 'PParams' ('SL.curPParamsEpochStateL').
-- * @pool_distr_cbor@: 'SL.nesPd', the pool distribution the next epoch's
--   leader checks use.
-- * @gov_state_sha256@: SHA-256 of the era's 'GovState' ('SL.epochStateGovStateL').
digestNes :: forall era. ShelleyBasedEra era => SL.NewEpochState era -> [A.Pair]
digestNes nes =
  [ "utxo_sha256" .= hex (sha256 (enc (nes ^. utxoL)))
  , "utxo_size" .= Map.size (unUTxO (nes ^. utxoL))
  , "pparams_cbor" .= hex (enc (nes ^. SL.nesEsL . SL.curPParamsEpochStateL))
  , "pool_distr_cbor" .= hex (enc (nes ^. SL.nesPdL))
  , "gov_state_sha256" .= hex (sha256 (enc (nes ^. SL.nesEsL . SL.epochStateGovStateL)))
  , "epoch" .= unEpochNo (SL.nesEL nes)
  , "nes_cbor" .= hex (enc nes)
  ]
 where
  enc :: forall a. EncCBOR a => a -> BS.ByteString
  enc = serialize' (eraProtVerLow @era)

-- | Project the current era out of the hard-fork state and digest it.
shelleyView ::
  forall f.
  NS f (CardanoEras StandardCrypto) ->
  (forall proto era. ShelleyBasedEra era => f (ShelleyBlock proto era) -> SL.NewEpochState era) ->
  Either Text [A.Pair]
shelleyView ns get = case ns of
  Z _ -> Left "digests: the ledger is in the Byron era"
  S (Z x) -> named "shelley" x
  S (S (Z x)) -> named "allegra" x
  S (S (S (Z x))) -> named "mary" x
  S (S (S (S (Z x)))) -> named "alonzo" x
  S (S (S (S (S (Z x))))) -> named "babbage" x
  S (S (S (S (S (S (Z x)))))) -> named "conway" x
  S (S (S (S (S (S (S (Z x))))))) -> named "dijkstra" x
 where
  named :: forall proto era. ShelleyBasedEra era => Text -> f (ShelleyBlock proto era) -> Either Text [A.Pair]
  named n x = Right (("era" .= n) : digestNes (get x))

-- | The current era's chain-dependent protocol state (TPraos or Praos),
-- in its own 'Serialise' encoding (the one 'encodeDisk' uses for it).
chainDepBytes :: NS WrapChainDepState (CardanoEras StandardCrypto) -> Maybe BS.ByteString
chainDepBytes = \case
  Z _ -> Nothing
  S (Z x) -> ser x
  S (S (Z x)) -> ser x
  S (S (S (Z x))) -> ser x
  S (S (S (S (Z x)))) -> ser x
  S (S (S (S (S (Z x))))) -> ser x
  S (S (S (S (S (S (Z x)))))) -> ser x
  S (S (S (S (S (S (S (Z x))))))) -> ser x
 where
  ser :: Serialise (ChainDepState (BlockProtocol blk)) => WrapChainDepState blk -> Maybe BS.ByteString
  ser = Just . BSL.toStrict . serialise . unwrapChainDepState

{-------------------------------------------------------------------------------
  summary
-------------------------------------------------------------------------------}

-- | @{"state": id}@ of an unticked state: @interpreter_cbor@ is
-- 'encode' ('History.mkInterpreter' ('hardForkSummary' ('configLedger' cfg)
-- st)), the CBOR list of era summaries (@History/Summary.hs:630-631@);
-- @era@ is the name of the state's current era ('eraName'), and @tip_slot@
-- and @tip_hash@ are the state's tip ('pointJson', both null at Origin).
-- The summary is a function of the ledger config and the 'LedgerState'
-- only, so a ticked state (the mempool's view) is refused rather than
-- answered from its unticked origin.
summaryOp :: LedgerEnv -> Int -> IO (Either Text A.Value)
summaryOp env sid =
  lookupState env sid >>= \case
    Left e -> pure (Left e)
    Right TickedSt{} -> pure (Left "summary needs an unticked state (load_snapshot)")
    Right (Unticked top ext _values) -> do
      let summ = hardForkSummary (configLedger top) (ledgerState ext)
          bytes = BSL.toStrict (serialise (History.mkInterpreter summ))
      _ <- evaluate bytes
      pure . Right . A.object $
        [ "ok" .= True
        , "interpreter_cbor" .= hex bytes
        , "era" .= eraName (ledgerEraIndex (ledgerState ext))
        ]
          <> pointJson (castPoint (getTip ext))

{-------------------------------------------------------------------------------
  Helpers
-------------------------------------------------------------------------------}

eraNames :: [Text]
eraNames = ["byron", "shelley", "allegra", "mary", "alonzo", "babbage", "conway", "dijkstra"]

eraName :: Int -> Text
eraName i = if i >= 0 && i < length eraNames then eraNames !! i else T.pack (show i)

nsIndex :: NS f xs -> Int
nsIndex = \case
  Z _ -> 0
  S x -> 1 + nsIndex x

ledgerEraIndex :: LedgerState Blk mk -> Int
ledgerEraIndex (HardForkLedgerState st) = nsIndex (State.tip st)

tickedEraIndex :: Ticked LedgerState Blk mk -> Int
tickedEraIndex (TickedHardForkLedgerState _ st) = nsIndex (State.tip st)

pointJson :: Point Blk -> [A.Pair]
pointJson p =
  [ "tip_slot" .= fmap unSlotNo (withOriginToMaybe (pointSlot p))
  , "tip_hash" .= case pointHash p of
      GenesisHash -> Nothing
      BlockHash (OneEraHash h) -> Just (hex (SBS.fromShort h))
  ]

sha256 :: BS.ByteString -> BS.ByteString
sha256 = Hash.hashToBytes . Hash.hashWith @Hash.SHA256 id

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
