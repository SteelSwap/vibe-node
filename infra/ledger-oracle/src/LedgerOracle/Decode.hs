{-# LANGUAGE AllowAmbiguousTypes #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | Strict decoding with the cardano-node 11.2.4 libraries.
--
-- Two families of decoders are exposed, and they differ in the one thing
-- that matters for conformance: the decoder 'Version'.
--
-- * Ledger kinds (@tx@, @txbody@, @witnesses@, @auxdata@, @header@, @block@)
--   call 'decodeFullAnnotator' directly, the way cardano-ledger's own golden
--   and round-trip tests do. The caller chooses the protocol version; when it
--   does not, the era's 'eraProtVerLow' is used, which is what the node does.
--
-- * Consensus kinds (@gentx@, @n2n-block@, @n2n-header@, @disk-block@) go
--   through the hard-fork-combinator codecs of
--   'Ouroboros.Consensus.Cardano.Block.CardanoBlock', byte for byte the code
--   path the node runs on the wire and on disk. Those codecs always decode
--   with 'eraProtVerLow' of the era named by the HFC tag
--   (@eraDecoder \@era@ in
--   vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:320-327);
--   the requested protocol version is ignored for them.
--
-- * Node-to-client kinds (@n2c-gentx@, @n2c-apply-tx-err@, m7.0.10b) run
--   'decodeNodeToClient' at 'CardanoNodeToClientVersion19', the only version
--   cardano-node 11.2.4 negotiates (@NodeToClientV_23@;
--   vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:303-316):
--   the decoders LocalTxSubmission runs on @MsgSubmitTx@ and a client runs on
--   @MsgRejectTx@ (HFC
--   vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:362-388).
--
-- Haskell counterparts (paths under vendor/, cardano-node 11.2.4 pins):
--
-- * cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:109-127
--   ('decodeFullDecoder': leftover bytes are an error) and :171-179
--   ('decodeFullAnnotator': the 'Annotator' is run over the full input, so
--   memoised types keep their original bytes).
-- * cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:176-222
--   and Hashes.hs:349-361: hashes are taken over the memoised original bytes.
-- * cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:672-675
--   ('txIdTx', 'txIdTxBody') and :506-507 ('hashTxAuxData').
-- * cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:172-175
--   ('headerHash'), :207-235 and :241-248 (the PV-gated 'HeaderBody' /
--   'HeaderRaw' decoders); .../TPraos/BlockHeader.hs:283-284 ('bhHash').
-- * ouroboros-consensus/.../HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58
--   ('decodeDiskHfcBlock') and SerialiseNodeToNode.hs:118-159 (N2N block,
--   header and GenTx).
module LedgerOracle.Decode (
  Kind (..),
  kindName,
  parseKind,
  allKinds,
  DecodeRequest (..),
  DecodeResult (..),
  decode,
  eraNames,
  genTxIdRaw,
  codecConfig,
) where

import qualified Cardano.Chain.Slotting as Byron
import qualified Cardano.Crypto.Hash as Hash
import Cardano.Ledger.Allegra (AllegraEra)
import Cardano.Ledger.Alonzo (AlonzoEra)
import Cardano.Ledger.Babbage (BabbageEra)
import Cardano.Ledger.Binary (
  Annotator,
  DecCBOR (decCBOR),
  DecoderError,
  EncCBOR,
  Version,
  decodeFullAnnotator,
  getVersion64,
  mkVersion,
  serialize',
 )
import Cardano.Ledger.Block (Block (..))
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Core (
  EraBlockBody,
  Tx,
  TxAuxData,
  TxBody,
  TxLevel (..),
  TxWits,
  eraProtVerLow,
  hashTxAuxData,
  txIdTx,
  txIdTxBody,
 )
import Cardano.Ledger.Dijkstra (DijkstraEra)
import Cardano.Ledger.Dijkstra.Tx (DijkstraEraTx (hashTx))
import Cardano.Ledger.Hashes (HashHeader (..), TxAuxDataHash (..), extractHash)
import Cardano.Ledger.Mary (MaryEra)
import Cardano.Ledger.Shelley (ShelleyEra)
import Cardano.Ledger.TxIn (TxId (..))
import Cardano.Protocol.Crypto (StandardCrypto)
import qualified Cardano.Protocol.Praos.BlockHeader as Praos
import qualified Cardano.Protocol.TPraos.BlockHeader as TPraos
import qualified Codec.CBOR.Decoding as CBOR (Decoder)
import qualified Codec.CBOR.Read as CBOR (deserialiseFromBytes)
import qualified Data.ByteString as BS
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Short as SBS
import Data.Text (Text)
import qualified Data.Text as T
import Data.Typeable (Typeable)
import Data.Word (Word64)
import Ouroboros.Consensus.Block (blockHash, headerHash)
import Ouroboros.Consensus.Byron.Ledger (CodecConfig (ByronCodecConfig))
import Ouroboros.Consensus.Cardano.Block (
  CardanoApplyTxErr,
  CardanoBlock,
  CardanoGenTx,
  CardanoHeader,
  CodecConfig (CardanoCodecConfig),
  pattern GenTxAllegra,
  pattern GenTxAlonzo,
  pattern GenTxBabbage,
  pattern GenTxByron,
  pattern GenTxConway,
  pattern GenTxDijkstra,
  pattern GenTxMary,
  pattern GenTxShelley,
 )
import Ouroboros.Consensus.Cardano.Node (
  pattern CardanoNodeToClientVersion19,
  pattern CardanoNodeToNodeVersion2,
 )
import Ouroboros.Consensus.HardFork.Combinator (
  HardForkApplyTxErr (HardForkApplyTxErrFromEra, HardForkApplyTxErrWrongEra),
  HardForkBlock (HardForkBlock),
  OneEraApplyTxErr (..),
  Header (HardForkHeader),
  OneEraBlock (..),
  OneEraHash (..),
  OneEraHeader (..),
 )
import Ouroboros.Consensus.HardFork.Combinator.Abstract.SingleEraBlock (
  eraIndexFromNS,
  eraIndexToInt,
 )
import Ouroboros.Consensus.Ledger.SupportsMempool (ConvertRawTxId (toRawTxIdHash), txId)
import Ouroboros.Consensus.Node.Serialisation (decodeNodeToClient, decodeNodeToNode)
import Ouroboros.Consensus.Shelley.Ledger (CodecConfig (ShelleyCodecConfig))
import Ouroboros.Consensus.Shelley.Ledger.SupportsProtocol ()
import Ouroboros.Consensus.Storage.Serialisation (decodeDisk)

-- | What to decode. The names are the wire names of the JSON RPC.
data Kind
  = KTx
  | KTxBody
  | KWitnesses
  | KAuxData
  | KHeader
  | KBlock
  | KGenTx
  | KN2NBlock
  | KN2NHeader
  | KDiskBlock
  | KN2CGenTx
  | KN2CApplyTxErr
  deriving (Eq, Show, Enum, Bounded)

kindName :: Kind -> Text
kindName = \case
  KTx -> "tx"
  KTxBody -> "txbody"
  KWitnesses -> "witnesses"
  KAuxData -> "auxdata"
  KHeader -> "header"
  KBlock -> "block"
  KGenTx -> "gentx"
  KN2NBlock -> "n2n-block"
  KN2NHeader -> "n2n-header"
  KDiskBlock -> "disk-block"
  KN2CGenTx -> "n2c-gentx"
  KN2CApplyTxErr -> "n2c-apply-tx-err"

allKinds :: [Kind]
allKinds = [minBound .. maxBound]

parseKind :: Text -> Maybe Kind
parseKind t = lookup t [(kindName k, k) | k <- allKinds]

-- | A decode question.
data DecodeRequest = DecodeRequest
  { reqKind :: !Kind
  , reqEra :: !(Maybe Text)
  -- ^ Required for the ledger kinds; ignored by the consensus kinds, whose
  -- era comes from the hard-fork tag in the bytes.
  , reqProtocolVersion :: !(Maybe (Word64, Word64))
  -- ^ (major, minor). Only the major version is a ledger decoder 'Version';
  -- the minor is accepted and ignored. 'Nothing' means 'eraProtVerLow'.
  , reqByronEpochSlots :: !Word64
  -- ^ Only for Byron blocks inside the consensus kinds (default 21600, the
  -- mainnet value). It changes the slot derived for EBBs, not validity.
  , reqCbor :: !BS.ByteString
  }

-- | The oracle's answer.
data DecodeResult = DecodeResult
  { resOk :: !Bool
  , resHash :: !(Maybe BS.ByteString)
  -- ^ hash_from_original_bytes (see 'resHashKind' for what it is)
  , resHashKind :: !(Maybe Text)
  , resReencode :: !(Maybe BS.ByteString)
  -- ^ canonical_reencode: the library's own encoder applied to the decoded
  -- value. For memoised types the encoder replays the original bytes.
  , resError :: !(Maybe Text)
  , resDecoderVersion :: !(Maybe Word64)
  -- ^ the ledger decoder 'Version' that was used (ledger kinds only)
  , resEraIndex :: !(Maybe Int)
  -- ^ hard-fork era index found in the bytes (consensus kinds only;
  -- 0 = Byron .. 7 = Dijkstra)
  , resExtra :: ![(Text, BS.ByteString)]
  -- ^ additional named hashes, e.g. Dijkstra's @hashTx@
  , resText :: !(Maybe Text)
  -- ^ the 'show' of the decoded value, for kinds whose value is the answer
  -- (@n2c-apply-tx-err@)
  }

failed :: Text -> DecodeResult
failed e = DecodeResult False Nothing Nothing Nothing (Just e) Nothing Nothing [] Nothing

-- | Supported era names. Byron has no ledger-kind decoder here (plan: Byron
-- is DEFER-LOW); Byron blocks and txs are still decoded by the consensus
-- kinds.
eraNames :: [Text]
eraNames = ["shelley", "allegra", "mary", "alonzo", "babbage", "conway", "dijkstra"]

{-------------------------------------------------------------------------------
  Eras
-------------------------------------------------------------------------------}

data HeaderProtocol = ViaTPraos | ViaPraos

-- | A Shelley-based era, with everything the ledger kinds need in scope.
data SomeEra where
  SomeEra ::
    forall era.
    ( EraBlockBody era
    , DecCBOR (Annotator (Block (TPraos.BHeader StandardCrypto) era))
    , DecCBOR (Annotator (Block (Praos.Header StandardCrypto) era))
    , EncCBOR (Block (TPraos.BHeader StandardCrypto) era)
    , EncCBOR (Block (Praos.Header StandardCrypto) era)
    ) =>
    HeaderProtocol ->
    -- | Dijkstra's whole-transaction hash, when the era has one.
    Maybe (Tx TopTx era -> BS.ByteString) ->
    Version ->
    SomeEra

lookupEra :: Text -> Either Text SomeEra
lookupEra = \case
  "shelley" -> Right $ SomeEra @ShelleyEra ViaTPraos Nothing (eraProtVerLow @ShelleyEra)
  "allegra" -> Right $ SomeEra @AllegraEra ViaTPraos Nothing (eraProtVerLow @AllegraEra)
  "mary" -> Right $ SomeEra @MaryEra ViaTPraos Nothing (eraProtVerLow @MaryEra)
  "alonzo" -> Right $ SomeEra @AlonzoEra ViaTPraos Nothing (eraProtVerLow @AlonzoEra)
  "babbage" -> Right $ SomeEra @BabbageEra ViaPraos Nothing (eraProtVerLow @BabbageEra)
  "conway" -> Right $ SomeEra @ConwayEra ViaPraos Nothing (eraProtVerLow @ConwayEra)
  "dijkstra" ->
    Right $
      SomeEra @DijkstraEra
        ViaPraos
        (Just (Hash.hashToBytes . extractHash . hashTx))
        (eraProtVerLow @DijkstraEra)
  "byron" -> Left "byron has no ledger-kind decoder in the oracle; use gentx, n2n-block or disk-block"
  other -> Left ("unknown era: " <> other)

{-------------------------------------------------------------------------------
  Entry point
-------------------------------------------------------------------------------}

-- | 'Left' is a malformed request (no or unknown era, unsupported protocol
-- version): the oracle was asked a question it cannot answer, which is not a
-- Haskell verdict on the bytes. The RPC layer answers it with an error object
-- (no @hash_from_original_bytes@ key), and the Python client raises instead of
-- reporting a rejection, so a differential test fails closed. 'Right' with
-- @resOk = False@ is Haskell rejecting the bytes.
decode :: DecodeRequest -> Either Text DecodeResult
decode req
  | reqKind req `elem` [KGenTx, KN2NBlock, KN2NHeader, KDiskBlock, KN2CGenTx, KN2CApplyTxErr] = Right (decodeConsensus req)
  | otherwise = case reqEra req of
      Nothing -> Left "era is required for ledger kinds"
      Just eraName -> lookupEra eraName >>= \someEra -> decodeLedger someEra req

{-------------------------------------------------------------------------------
  Ledger kinds
-------------------------------------------------------------------------------}

decodeLedger :: SomeEra -> DecodeRequest -> Either Text DecodeResult
decodeLedger (SomeEra (proto :: HeaderProtocol) (mHashTx :: Maybe (Tx TopTx era -> BS.ByteString)) low) req =
  chooseVersion >>= \v ->
    Right . withVersion v $ case reqKind req of
      KTx ->
        run v "Tx" $ \(tx :: Tx TopTx era) ->
          ( txIdBytes (txIdTx tx)
          , "txid (blake2b-256 of the original tx body bytes)"
          , serialize' v tx
          , [("hash_tx", f tx) | Just f <- [mHashTx]]
          )
      KTxBody ->
        run v "TxBody" $ \(body :: TxBody TopTx era) ->
          (txIdBytes (txIdTxBody body), "txid (blake2b-256 of the original tx body bytes)", serialize' v body, [])
      KWitnesses ->
        run v "TxWits" $ \(wits :: TxWits era) ->
          let bytes = serialize' v wits
           in (blake2b256 bytes, "blake2b-256 of the witness set as re-encoded (memoised original bytes)", bytes, [])
      KAuxData ->
        run v "TxAuxData" $ \(aux :: TxAuxData era) ->
          ( Hash.hashToBytes (extractHash (unTxAuxDataHash (hashTxAuxData aux)))
          , "auxiliary data hash (blake2b-256 of the original bytes)"
          , serialize' v aux
          , []
          )
      KHeader -> case proto of
        ViaTPraos ->
          run v "BHeader" $ \(h :: TPraos.BHeader StandardCrypto) ->
            (tpraosHash h, "header hash (blake2b-256 of the original header bytes)", serialize' v h, [])
        ViaPraos ->
          run v "Header" $ \(h :: Praos.Header StandardCrypto) ->
            (praosHash h, "header hash (blake2b-256 of the original header bytes)", serialize' v h, [])
      KBlock -> case proto of
        ViaTPraos ->
          run v "Block" $ \(b :: Block (TPraos.BHeader StandardCrypto) era) ->
            (tpraosHash (blockHeader b), "block header hash", serialize' v b, [])
        ViaPraos ->
          run v "Block" $ \(b :: Block (Praos.Header StandardCrypto) era) ->
            (praosHash (blockHeader b), "block header hash", serialize' v b, [])
      _ -> failed "not a ledger kind"
 where
  chooseVersion :: Either Text Version
  chooseVersion = case reqProtocolVersion req of
    Nothing -> Right low
    Just (major, _minor) ->
      maybe
        (Left ("unsupported protocol version " <> T.pack (show major) <> " (ledger decoders know 0..13)"))
        Right
        (mkVersion major)

  withVersion v r = r {resDecoderVersion = Just (getVersion64 v)}

  run ::
    forall a.
    (Typeable a, DecCBOR (Annotator a)) =>
    Version ->
    Text ->
    (a -> (BS.ByteString, Text, BS.ByteString, [(Text, BS.ByteString)])) ->
    DecodeResult
  run v lbl k =
    case decodeFullAnnotator v lbl decCBOR (BSL.fromStrict (reqCbor req)) :: Either DecoderError a of
      Left err -> failed (T.pack (show err))
      Right x ->
        let (h, hk, re, extra) = k x
         in DecodeResult True (Just h) (Just hk) (Just re) Nothing Nothing Nothing extra Nothing

txIdBytes :: TxId -> BS.ByteString
txIdBytes = Hash.hashToBytes . extractHash . unTxId

praosHash :: Praos.Header StandardCrypto -> BS.ByteString
praosHash = Hash.hashToBytes . Praos.headerHash

tpraosHash :: TPraos.BHeader StandardCrypto -> BS.ByteString
tpraosHash = Hash.hashToBytes . unHashHeader . TPraos.bhHash

blake2b256 :: BS.ByteString -> BS.ByteString
blake2b256 = Hash.hashToBytes . Hash.hashWith @Hash.Blake2b_256 id

{-------------------------------------------------------------------------------
  Consensus (hard-fork combinator) kinds
-------------------------------------------------------------------------------}

-- | The Cardano codec config. Only Byron's needs a parameter (epoch slots);
-- the Shelley-based ones are nullary (Shelley/Ledger/Config.hs:100).
codecConfig :: Word64 -> CodecConfig (CardanoBlock StandardCrypto)
codecConfig epochSlots =
  CardanoCodecConfig
    (ByronCodecConfig (Byron.EpochSlots epochSlots))
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig

decodeConsensus :: DecodeRequest -> DecodeResult
decodeConsensus req = case reqKind req of
  KDiskBlock ->
    case fullPlain (decodeDisk ccfg) of
      Left e -> failed e
      Right f -> case f lazyBytes :: Either DecoderError (CardanoBlock StandardCrypto) of
        Left err -> failed (T.pack (show err))
        Right blk -> blockResult blk
  KN2NBlock ->
    case fullPlain (decodeNodeToNode ccfg CardanoNodeToNodeVersion2) of
      Left e -> failed e
      Right (blk :: CardanoBlock StandardCrypto) -> blockResult blk
  KN2NHeader ->
    case fullPlain (decodeNodeToNode ccfg CardanoNodeToNodeVersion2) of
      Left e -> failed e
      Right (hdr :: CardanoHeader StandardCrypto) ->
        let HardForkHeader (OneEraHeader ns) = hdr
         in ok (oneEraHash (headerHash hdr)) "header hash" (eraIndexToInt (eraIndexFromNS ns))
  KGenTx ->
    case fullPlain (decodeNodeToNode ccfg CardanoNodeToNodeVersion2) of
      Left e -> failed e
      Right (gtx :: CardanoGenTx StandardCrypto) ->
        let (idx, raw) = genTxIdRaw gtx
         in ok (SBS.fromShort raw) "GenTxId (txid)" idx
  KN2CGenTx ->
    case fullPlain (decodeNodeToClient ccfg CardanoNodeToClientVersion19) of
      Left e -> failed e
      Right (gtx :: CardanoGenTx StandardCrypto) ->
        let (idx, raw) = genTxIdRaw gtx
         in ok (SBS.fromShort raw) "GenTxId (txid)" idx
  KN2CApplyTxErr ->
    case fullPlain (decodeNodeToClient ccfg CardanoNodeToClientVersion19) of
      Left e -> failed e
      Right (err :: CardanoApplyTxErr StandardCrypto) ->
        DecodeResult True Nothing Nothing Nothing Nothing Nothing (Just (applyTxErrEra err)) [] (Just (T.pack (show err)))
  _ -> failed "not a consensus kind"
 where
  ccfg = codecConfig (reqByronEpochSlots req)
  lazyBytes = BSL.fromStrict (reqCbor req)

  fullPlain :: (forall s. CBOR.Decoder s a) -> Either Text a
  fullPlain dec = case CBOR.deserialiseFromBytes dec lazyBytes of
    Left err -> Left (T.pack (show err))
    Right (rest, x)
      | BSL.null rest -> Right x
      | otherwise -> Left ("leftover bytes after the value: " <> T.pack (show (BSL.length rest)))

  blockResult :: CardanoBlock StandardCrypto -> DecodeResult
  blockResult blk =
    let HardForkBlock (OneEraBlock ns) = blk
     in ok (oneEraHash (blockHash blk)) "block header hash" (eraIndexToInt (eraIndexFromNS ns))

  ok h hk idx = DecodeResult True (Just h) (Just hk) Nothing Nothing Nothing (Just idx) [] Nothing

  oneEraHash :: OneEraHash xs -> BS.ByteString
  oneEraHash = SBS.fromShort . getOneEraHash

-- | Era index and raw tx id bytes of a Cardano 'GenTx'. The hard-fork
-- combinator has no 'ConvertRawTxId' instance of its own, so dispatch to the
-- per-era instances (Shelley/Ledger/Mempool.hs:258, Byron/Ledger/Mempool.hs:218).
genTxIdRaw :: CardanoGenTx StandardCrypto -> (Int, SBS.ShortByteString)
genTxIdRaw = \case
  GenTxByron g -> (0, toRawTxIdHash (txId g))
  GenTxShelley g -> (1, toRawTxIdHash (txId g))
  GenTxAllegra g -> (2, toRawTxIdHash (txId g))
  GenTxMary g -> (3, toRawTxIdHash (txId g))
  GenTxAlonzo g -> (4, toRawTxIdHash (txId g))
  GenTxBabbage g -> (5, toRawTxIdHash (txId g))
  GenTxConway g -> (6, toRawTxIdHash (txId g))
  GenTxDijkstra g -> (7, toRawTxIdHash (txId g))

-- | The era of an N2C 'ApplyTxErr': the era index of the error, or -1 for a
-- wrong-era rejection ('HardForkApplyTxErrWrongEra',
-- ouroboros-consensus HardFork/Combinator/Mempool.hs).
applyTxErrEra :: CardanoApplyTxErr StandardCrypto -> Int
applyTxErrEra = \case
  HardForkApplyTxErrFromEra (OneEraApplyTxErr ns) -> eraIndexToInt (eraIndexFromNS ns)
  HardForkApplyTxErrWrongEra _ -> -1
