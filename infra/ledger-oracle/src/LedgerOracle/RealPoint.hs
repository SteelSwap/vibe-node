{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The @encode_real_point@, @decode_real_point@ and @decode_snapshot_envelope@
-- endpoints: the Cardano block's 'RealPoint' codec, answered by the
-- cardano-node 11.2.4 libraries (ouroboros-consensus 5.5.0.0 at 88ae3dbc),
-- for VNODE-637 (m7.3.0a follow-up).
--
-- The block is @CardanoBlock StandardCrypto@ and the hash codec is
-- @Serialise (HeaderHash blk)@, i.e. 'OneEraHash''s, which is
-- 'ShortByteString''s (@HardFork/Combinator/AcrossEras.hs:436-437@): the one
-- the LedgerDB passes as @decHash@ (@readExtLedgerState … decode@,
-- @Storage/LedgerDB/V2/InMemory.hs:257@).
--
-- * @encode_real_point@ writes 'encodeRealPoint' @encode@
--   (@Block/RealPoint.hs:78-86@), or with @with_origin@
--   'encodeWithOrigin' of it (@Util/CBOR.hs:344-345@, cardano-binary
--   'encodeMaybe').
-- * @decode_real_point@ runs 'decodeRealPoint' @decode@
--   (@Block/RealPoint.hs:88-93@), or with @with_origin@
--   'decodeWithOrigin' of it (@Util/CBOR.hs:347-348@, cardano-binary
--   'decodeMaybe'), with cborg's 'CBOR.deserialiseFromBytes': the bytes after
--   the value are left over, not an error, so @consumed@ says where it
--   stopped.
-- * @decode_snapshot_envelope@ runs 'decodeLBackwardsCompatible'
--   (@Storage/LedgerDB/Snapshots.hs:486-511@) with @pure ()@ as the ledger
--   decoder, so it reads only the envelope: @[1, …]@ (the versioned format)
--   or the old format's tip @WithOrigin (RealPoint blk)@ and chain length
--   (@decodeOldFormat (Just 3)@, which is where the LedgerDB itself uses
--   @decodeWithOrigin (decodeRealPoint decodeHash)@).
module LedgerOracle.RealPoint (
  realPointOps,
  realPointOp,
) where

import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Slotting.Slot (SlotNo (..), WithOrigin (..)) -- @At@ is consensus's @NotOrigin@ (Block/Abstract.hs:325-326)
import qualified Codec.CBOR.Read as CBOR
import qualified Codec.CBOR.Write as CBOR
import Codec.Serialise (decode, encode)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Short as SBS
import Data.Proxy (Proxy (..))
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import Ouroboros.Consensus.Block.RealPoint (
  RealPoint (..),
  decodeRealPoint,
  encodeRealPoint,
 )
import Ouroboros.Consensus.Cardano.Block (CardanoBlock)
import Ouroboros.Consensus.HardFork.Combinator (OneEraHash (..))
import Ouroboros.Consensus.Storage.LedgerDB.Snapshots (decodeLBackwardsCompatible)
import Ouroboros.Consensus.Util.CBOR (decodeWithOrigin, encodeWithOrigin)

type Blk = CardanoBlock StandardCrypto

realPointOps :: [Text]
realPointOps = ["encode_real_point", "decode_real_point", "decode_snapshot_envelope"]

realPointOp :: Text -> A.Value -> Either Text A.Value
realPointOp op = case op of
  "encode_real_point" -> parsed encodeReq
  "decode_real_point" -> parsed decodeReq
  "decode_snapshot_envelope" -> parsed envelopeReq
  _ -> const (Left ("unknown real point op: " <> op))

-- | @{"point": {"slot": W64, "hash": hex} | null, "with_origin": bool?}@.
-- A @null@ point is 'Origin' and needs @with_origin@.
encodeReq :: A.Object -> A.Parser A.Value
encodeReq o = do
  withOrigin <- maybe False id <$> o .:? "with_origin"
  mp <- o .:? "point"
  wo <- maybe (pure Origin) (fmap At . pointField) mp
  enc <- case (withOrigin, wo) of
    (True, _) -> pure (encodeWithOrigin (encodeRealPoint @Blk encode) wo)
    (False, At rp) -> pure (encodeRealPoint @Blk encode rp)
    (False, Origin) -> fail "a RealPoint is never Origin: give a point, or with_origin"
  pure (A.object ["ok" .= True, "cbor" .= hex (CBOR.toStrictByteString enc)])

-- | @{"cbor": hex, "with_origin": bool?}@.
decodeReq :: A.Object -> A.Parser A.Value
decodeReq o = do
  withOrigin <- maybe False id <$> o .:? "with_origin"
  raw <- o .: "cbor" >>= unhex "cbor"
  let input = BSL.fromStrict raw
  pure $
    if withOrigin
      then answer raw (CBOR.deserialiseFromBytes (decodeWithOrigin (decodeRealPoint @Blk decode)) input) pointJson
      else answer raw (CBOR.deserialiseFromBytes (decodeRealPoint @Blk decode) input) (pointJson . At)

-- | @{"cbor": hex}@: the snapshot @state@ file's envelope, up to the ledger state.
envelopeReq :: A.Object -> A.Parser A.Value
envelopeReq o = do
  raw <- o .: "cbor" >>= unhex "cbor"
  pure $
    answer
      raw
      (CBOR.deserialiseFromBytes (decodeLBackwardsCompatible (Proxy @Blk) (pure ()) decode) (BSL.fromStrict raw))
      (const [])

-- | @accepted@, the value's fields and @consumed@ (bytes read), or the cborg
-- failure's offset and 'show'.
answer ::
  BS.ByteString ->
  Either CBOR.DeserialiseFailure (BSL.ByteString, a) ->
  (a -> [A.Pair]) ->
  A.Value
answer raw r fields = case r of
  Right (rest, v) ->
    A.object $
      ["ok" .= True, "accepted" .= True, "consumed" .= (BS.length raw - fromIntegral (BSL.length rest))]
        <> fields v
  Left e@(CBOR.DeserialiseFailure off _) ->
    A.object
      ["ok" .= True, "accepted" .= False, "error_offset" .= off, "error" .= T.pack (show e)]

pointJson :: WithOrigin (RealPoint Blk) -> [A.Pair]
pointJson = \case
  Origin -> ["origin" .= True, "point" .= A.Null]
  At (RealPoint (SlotNo s) (OneEraHash h)) ->
    ["origin" .= False, "point" .= A.object ["slot" .= s, "hash" .= hex (SBS.fromShort h)]]

pointField :: A.Value -> A.Parser (RealPoint Blk)
pointField = A.withObject "point" $ \p -> do
  s <- p .: "slot" :: A.Parser Word64
  h <- p .: "hash" >>= unhex "hash"
  pure (RealPoint (SlotNo s) (OneEraHash (SBS.toShort h)))

parsed :: (A.Object -> A.Parser A.Value) -> A.Value -> Either Text A.Value
parsed p v = either (Left . T.pack) Right (A.parseEither (A.withObject "request" p) v)

unhex :: String -> Text -> A.Parser BS.ByteString
unhex what t = either (fail . ((what <> " is not hex: ") <>)) pure (B16.decode (TE.encodeUtf8 t))

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
