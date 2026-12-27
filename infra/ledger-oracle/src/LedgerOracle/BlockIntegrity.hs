{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}

-- | The @block_integrity@ endpoint: the Shelley block's body checks of plan
-- module m7.3.8c (VNODE-646), answered by the cardano-node 11.2.4 libraries
-- (ouroboros-consensus 5.5.0.0 at 88ae3dbc).
--
-- The request is a disk-encoded Cardano block, decoded as the ChainDB does
-- ('decodeDisk' of @CardanoBlock StandardCrypto@, the same decoder as the
-- @disk-block@ decode kind). For a Shelley-based era block it answers
--
-- * @matches_header@: the class method 'blockMatchesHeader' of
--   @GetHeader (ShelleyBlock proto era)@ on @getHeader blk@ and @blk@
--   (@ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:211-223@):
--   @SL.hashBlockBody blockBody == pHeaderBodyHash shelleyHdr@;
-- * @integrity@: 'verifyBlockIntegrity'
--   (@Shelley/Ledger/Integrity.hs:15-22@): 'verifyHeaderIntegrity' of the
--   protocol header (TPraos for Shelley to Alonzo, Praos for Babbage and
--   Conway) and then 'blockMatchesHeader'.
--
-- Decoding does not check the body hash, so a block whose header names
-- another body (the swapped-body case) decodes and gets a verdict. A block
-- that does not decode, or a Byron block, is an error object.
module LedgerOracle.BlockIntegrity (
  blockIntegrityOp,
  decodeBlock,
) where

import Cardano.Ledger.Binary (DecoderError)
import Cardano.Protocol.Crypto (StandardCrypto)
import qualified Codec.CBOR.Read as CBOR (deserialiseFromBytes)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import Ouroboros.Consensus.Block (GetHeader (blockMatchesHeader, getHeader))
import Ouroboros.Consensus.Cardano.Block (
  CardanoBlock,
  pattern BlockAllegra,
  pattern BlockAlonzo,
  pattern BlockBabbage,
  pattern BlockByron,
  pattern BlockConway,
  pattern BlockDijkstra,
  pattern BlockMary,
  pattern BlockShelley,
 )
import LedgerOracle.Decode (codecConfig)
import Ouroboros.Consensus.Shelley.Ledger (ShelleyBlock, ShelleyCompatible)
import Ouroboros.Consensus.Shelley.Ledger.Integrity (verifyBlockIntegrity)
import Ouroboros.Consensus.Shelley.Ledger.SupportsProtocol ()
import Ouroboros.Consensus.Storage.Serialisation (decodeDisk)

-- | @{"block": hex (disk-encoded CardanoBlock), "slots_per_kes_period": W64,
-- "byron_epoch_slots": W64?}@ →
-- @{"ok": true, "era": i, "matches_header": b, "integrity": b}@.
blockIntegrityOp :: A.Value -> Either Text A.Value
blockIntegrityOp v = do
  (raw, spkp, epochSlots) <- either (Left . T.pack) Right (A.parseEither request v)
  if spkp == 0
    then Left "slots_per_kes_period must be positive"
    else do
      blk <- decodeBlock epochSlots raw
      case blk of
        BlockByron _ -> Left "a Byron block has no Shelley body hash"
        BlockShelley b -> Right (verdict 1 spkp b)
        BlockAllegra b -> Right (verdict 2 spkp b)
        BlockMary b -> Right (verdict 3 spkp b)
        BlockAlonzo b -> Right (verdict 4 spkp b)
        BlockBabbage b -> Right (verdict 5 spkp b)
        BlockConway b -> Right (verdict 6 spkp b)
        BlockDijkstra b -> Right (verdict 7 spkp b)
 where
  request = A.withObject "request" $ \o -> do
    hexBlock <- o .: "block" :: A.Parser Text
    raw <- either (fail . ("block is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 hexBlock))
    spkp <- o .: "slots_per_kes_period" :: A.Parser Word64
    epochSlots <- maybe 21600 id <$> o .:? "byron_epoch_slots"
    pure (BSL.fromStrict raw, spkp, epochSlots)

verdict :: ShelleyCompatible proto era => Int -> Word64 -> ShelleyBlock proto era -> A.Value
verdict era spkp blk =
  A.object
    [ "ok" .= True
    , "era" .= era
    , "matches_header" .= blockMatchesHeader (getHeader blk) blk
    , "integrity" .= verifyBlockIntegrity spkp blk
    ]

-- | 'decodeDisk' of @CardanoBlock StandardCrypto@ over the whole input (bytes
-- left after the block are an error), with the Byron codec at
-- @byron_epoch_slots@. Also @block_txids@'s decoder ("LedgerOracle.BlockTxIds").
decodeBlock :: Word64 -> BSL.ByteString -> Either Text (CardanoBlock StandardCrypto)
decodeBlock epochSlots bytes = case CBOR.deserialiseFromBytes (decodeDisk ccfg) bytes of
  Left err -> Left ("block does not decode: " <> T.pack (show err))
  Right (rest, f)
    | not (BSL.null rest) -> Left ("leftover bytes after the value: " <> T.pack (show (BSL.length rest)))
    | otherwise -> case f bytes :: Either DecoderError (CardanoBlock StandardCrypto) of
        Left err -> Left ("block does not decode: " <> T.pack (show err))
        Right blk -> Right blk
 where
  ccfg = codecConfig epochSlots
