{-# LANGUAGE DataKinds #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE ScopedTypeVariables #-}

-- | The @block_txids@ endpoint: every transaction of a disk-encoded block,
-- as the node holds it (VNODE-534 for M7.1.12, reused by M7.1.15
-- VNODE-561). First in the e7 image.
--
-- The request is a disk-encoded Cardano block, decoded as the ChainDB does
-- ('decodeDisk' of @CardanoBlock StandardCrypto@, the HFC instance at
-- @ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58@
-- at 88ae3dbc; 'LedgerOracle.BlockIntegrity.decodeBlock', the decoder the
-- @block_integrity@ op and the @disk-block@ decode kind use). For a
-- Shelley-based era block it walks the body's transactions with the lens
-- db-analyser uses (@body ^. txSeqBlockBodyL@,
-- @ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/DBAnalyser/Block/Shelley.hs:52-61@)
-- and answers, per transaction, in block order:
--
-- * @txid@: 'txIdTx' (@cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:671-675@:
--   the hash of the body's memoised bytes);
-- * @size@: @tx ^. sizeTxF@ (@Core.hs:200@; Shelley to Mary
--   @eras/shelley/impl/src/Cardano/Ledger/Shelley/Tx.hs:168-176@, Alonzo
--   onwards @eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:377@), the
--   size db-analyser's @blockTxSizes@ reports;
-- * @outputs@: @length (tx ^. bodyTxL . outputsTxBodyL)@, db-analyser's
--   @countTxOutputs@ per transaction;
-- * @is_valid@ (Alonzo onwards only): 'isPhase2ValidTxL'
--   (@Alonzo/Tx.hs:314-333@), the block producer's phase-2 flag. Shelley to
--   Mary have no flag, so the field is absent there.
--
-- @header_hash@ is 'shelleyBlockHeaderHash' (the HFC 'OneEraHash' bytes,
-- @ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:144-160@).
-- A block that does not decode, bytes left after it, or a Byron block is an
-- error object.
module LedgerOracle.BlockTxIds (
  blockTxIdsOp,
) where

import qualified Cardano.Crypto.Hash as Hash
import Cardano.Ledger.Alonzo.Tx (AlonzoEraTx (isPhase2ValidTxL), IsPhase2Valid (..))
import qualified Cardano.Ledger.Block as SL
import Cardano.Ledger.Core (
  EraBlockBody (txSeqBlockBodyL),
  EraTx (bodyTxL, sizeTxF),
  EraTxBody (outputsTxBodyL),
  Tx,
  TxLevel (TopTx),
  txIdTx,
 )
import Cardano.Ledger.Hashes (extractHash)
import Cardano.Ledger.TxIn (TxId (..))
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import Data.Foldable (toList)
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import Lens.Micro ((^.))
import LedgerOracle.BlockIntegrity (decodeBlock)
import Ouroboros.Consensus.Cardano.Block (
  pattern BlockAllegra,
  pattern BlockAlonzo,
  pattern BlockBabbage,
  pattern BlockByron,
  pattern BlockConway,
  pattern BlockDijkstra,
  pattern BlockMary,
  pattern BlockShelley,
 )
import Ouroboros.Consensus.Shelley.Ledger (
  ShelleyBlock (shelleyBlockHeaderHash, shelleyBlockRaw),
  ShelleyCompatible,
  ShelleyHash (unShelleyHash),
 )

-- | @{"block": hex (disk-encoded CardanoBlock), "byron_epoch_slots": W64?}@ →
-- @{"ok": true, "era": i, "header_hash": hex, "txs": [{"txid": hex, "size":
-- W32, "outputs": n, "is_valid": b?}, ...]}@.
blockTxIdsOp :: A.Value -> Either Text A.Value
blockTxIdsOp v = do
  (raw, epochSlots) <- either (Left . T.pack) Right (A.parseEither request v)
  blk <- decodeBlock epochSlots raw
  case blk of
    BlockByron _ -> Left "a Byron block has no Shelley-based transactions"
    BlockShelley b -> Right (answer 1 noFlag b)
    BlockAllegra b -> Right (answer 2 noFlag b)
    BlockMary b -> Right (answer 3 noFlag b)
    BlockAlonzo b -> Right (answer 4 phase2Flag b)
    BlockBabbage b -> Right (answer 5 phase2Flag b)
    BlockConway b -> Right (answer 6 phase2Flag b)
    BlockDijkstra b -> Right (answer 7 phase2Flag b)
 where
  request = A.withObject "request" $ \o -> do
    hexBlock <- o .: "block" :: A.Parser Text
    raw <- either (fail . ("block is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 hexBlock))
    epochSlots <- maybe 21600 id <$> o .:? "byron_epoch_slots"
    pure (BSL.fromStrict raw, epochSlots :: Word64)

-- | Shelley to Mary: no phase-2 flag.
noFlag :: Tx TopTx era -> [A.Pair]
noFlag _ = []

-- | Alonzo onwards: the transaction's 'IsPhase2Valid' flag as a Bool.
phase2Flag :: AlonzoEraTx era => Tx TopTx era -> [A.Pair]
phase2Flag tx =
  [ "is_valid" .= case tx ^. isPhase2ValidTxL of
      Phase2Valid -> True
      Phase2Invalid -> False
  ]

answer ::
  forall proto era.
  ShelleyCompatible proto era =>
  Int ->
  (Tx TopTx era -> [A.Pair]) ->
  ShelleyBlock proto era ->
  A.Value
answer era flag blk =
  let SL.Block _ body = shelleyBlockRaw blk
      txs = toList (body ^. txSeqBlockBodyL) :: [Tx TopTx era]
   in A.object
        [ "ok" .= True
        , "era" .= era
        , "header_hash" .= hex (Hash.hashToBytes (unShelleyHash (shelleyBlockHeaderHash blk)))
        , "txs"
            .= [ A.object
                   ( [ "txid" .= hex (Hash.hashToBytes (extractHash (unTxId (txIdTx tx))))
                     , "size" .= (tx ^. sizeTxF)
                     , "outputs" .= length (tx ^. bodyTxL . outputsTxBodyL)
                     ]
                       <> flag tx
                   )
               | tx <- txs
               ]
        ]

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
