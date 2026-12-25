{-# LANGUAGE DataKinds #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}
{-# LANGUAGE TypeFamilies #-}

-- | The @decode_primitive@ endpoint: one cardano-ledger-binary decoder, run
-- with 'decodeFullDecoder' at a given protocol version.
--
-- This answers the binary-decoder corpus of module m7.1.1
-- (@packages/vibe-cardano/tests/binary/primitive_corpus.py@). Every decoder
-- name in that corpus's docstring table maps to exactly one ledger-binary
-- decoder here, so the verdict is the 11.2.4 library's own:
--
-- * 'decodeFullDecoder' (cardano-ledger-binary 1.10.1.0,
--   @libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:109-127@):
--   a decoder failure is @DecoderErrorDeserialiseFailure@, unconsumed input
--   is @DecoderErrorLeftover@.
-- * The decoders themselves: @Decoding/Decoder.hs@ (lifted cborg 0.2.10.0
--   primitives, the version-gated container decoders, 'decodeRational',
--   'decodeRecordNamed', 'decodeRecordSum', 'decodeSparseKeyed',
--   'decodeTerm'); 'decodeNestedCbor' is @Decoding.hs:213-226@;
--   'decodeFixedSized' is cardano-binary 1.9.1.0
--   @Cardano.Binary.FixedSizeCodec@ through ledger-binary @Decoder.hs:365-366@.
-- * The Coders decoders of module m7.1.3 (@coders_*@, 'LedgerOracle.Coders').
-- * @map_term@ and @set_term@ (VNODE-624): 'decodeMap' and 'decodeSet' over
--   cborg 'C.Term' keys, so the answer shows the derived @Ord Term@ order and
--   which of two equal keys @Map.fromList@ / @Set.fromList@ keep. They answer
--   the Term-ordering corpus
--   (@packages/vibe-cardano/tests/binary/term_ord_corpus.py@).
--
-- The JSON form of a decoded value is the corpus's @_json_value@: bytes as
-- @{"bytes": hex}@, sets as @{"set": [...]}@ (ascending), maps as
-- @{"map": [[k, v], ...]}@ (ascending keys, the 'Map' order), rationals as
-- @{"rational": [n, d]}@, infinities as @{"float": "inf"}@, NaN as
-- @"nan"@, cborg terms as @{"term": constructor, "value": ...}@. A key or
-- element of @map_term@ / @set_term@ is @{"term": termJson, "cbor": hex}@,
-- the hex being cborg's 'C.encodeTerm' of it, which shows the chunks of an
-- indefinite string that 'termJson' joins.
module LedgerOracle.Primitive (
  PrimitiveRequest (..),
  decodePrimitive,
  primitiveDecoderNames,
) where

import Cardano.Binary.FixedSizeCodec (FixedSizeCodec (..), guardFixedSized)
import Cardano.Ledger.Binary (
  Decoder,
  DecoderError (..),
  Version,
  decodeBool,
  decodeBytes,
  decodeDouble,
  decodeEither,
  decodeFixedSized,
  decodeFloat,
  decodeFullDecoder,
  decodeInt,
  decodeInt8,
  decodeInteger,
  decodeList,
  decodeListLen,
  decodeListLenOrIndef,
  decodeMap,
  decodeMapLenOrIndef,
  decodeMaybe,
  decodeNatural,
  decodeNestedCbor,
  decodeNonEmptyList,
  decodeNull,
  decodeRational,
  decodeRecordNamed,
  decodeRecordSum,
  decodeSet,
  decodeSimple,
  decodeSparseKeyed,
  decodeStrictMaybe,
  decodeString,
  decodeTag,
  decodeTerm,
  decodeWord,
  decodeWord16,
  decodeWord32,
  decodeWord64,
  decodeWord8,
  decodeWordCanonical,
  mkVersion64,
 )
import qualified Codec.CBOR.Term as C
import Codec.CBOR.Write (toStrictByteString)
import LedgerOracle.Coders (CoderDecoder (..), codersDecoders)
import Data.Aeson ((.=))
import qualified Data.Aeson as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import Data.Foldable (toList)
import Data.Maybe.Strict (strictMaybeToMaybe)
import qualified Data.Map.Strict as Map
import Data.Ratio (denominator, numerator)
import qualified Data.Set as Set
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import Prelude hiding (decodeFloat)

data PrimitiveRequest = PrimitiveRequest
  { primDecoder :: Text
  , primVersion :: Word64
  , primLabel :: Text
  , primCbor :: BS.ByteString
  }

-- | A two-byte value decoded with 'decodeFixedSized' (the corpus's
-- @fixed2@). Its instance is the shape of every 'FixedSizeCodec' instance in
-- cardano-crypto-class (for example @PackedBytes@): 'guardFixedSized' then
-- wrap.
newtype Fixed2 = Fixed2 BS.ByteString

instance FixedSizeCodec Fixed2 where
  type FixedSize Fixed2 = 2
  rawEncodeFixedSized (Fixed2 bs) = bs
  rawDecodeFixedSized bs = guardFixedSized @Fixed2 bs (pure (Fixed2 bs))

-- | One decoder of the corpus table: the ledger-binary decoder and the JSON
-- form of its result.
data Prim = forall a. Prim (forall s. Decoder s a) (a -> A.Value)

-- | The corpus's decoder names, in its docstring order.
primitiveDecoderNames :: [Text]
primitiveDecoderNames = map fst primitives

primitives :: [(Text, Prim)]
primitives =
  [ ("word", Prim decodeWord int)
  , ("word8", Prim decodeWord8 int)
  , ("word16", Prim decodeWord16 int)
  , ("word32", Prim decodeWord32 int)
  , ("word64", Prim decodeWord64 int)
  , ("word_canonical", Prim decodeWordCanonical int)
  , ("int", Prim decodeInt int)
  , ("int8", Prim decodeInt8 int)
  , ("integer", Prim decodeInteger A.toJSON)
  , ("natural", Prim decodeNatural (A.toJSON . toInteger))
  , ("double", Prim decodeDouble double)
  , ("float", Prim decodeFloat (double . realToFrac))
  , ("bool", Prim decodeBool A.toJSON)
  , ("null", Prim decodeNull (const A.Null))
  , ("simple", Prim decodeSimple int)
  , ("bytes", Prim decodeBytes bytes)
  , ("string", Prim decodeString A.toJSON)
  , ("fixed2", Prim (decodeFixedSized @Fixed2) (\(Fixed2 bs) -> bytes bs))
  , ("list_len", Prim decodeListLen int)
  , ("list_len_or_indef", Prim decodeListLenOrIndef (maybe A.Null int))
  , ("map_len_or_indef", Prim decodeMapLenOrIndef (maybe A.Null int))
  , ("tag", Prim decodeTag int)
  , ("set_int", Prim (decodeSet decodeInt) (\s -> A.object ["set" .= Set.toAscList s]))
  , ("map_int", Prim (decodeMap decodeInt decodeInt) intMap)
  , ("list_int", Prim (decodeList decodeInt) A.toJSON)
  , ("nonempty_int", Prim (decodeNonEmptyList decodeInt) (A.toJSON . toList))
  , ("maybe_int", Prim (decodeMaybe decodeInt) (maybe A.Null A.toJSON))
  , ("smaybe_int", Prim (decodeStrictMaybe decodeInt) (maybe A.Null A.toJSON . strictMaybeToMaybe))
  , ("either_int", Prim (decodeEither decodeInt decodeInt) eitherJson)
  , ("rational", Prim decodeRational (\r -> A.object ["rational" .= [numerator r, denominator r]]))
  , ("record2", Prim (decodeRecordNamed "R" (const 2) ((,) <$> decodeInt <*> decodeInt)) pairJson)
  , ("sum01", Prim (decodeRecordSum "S" sum01) id)
  , ("sparse", Prim (decodeSparseKeyed "R" [(0, "a")] Map.empty sparseKey) wordMap)
  , ("nested_int", Prim (decodeNestedCbor @Int) int)
  , ("term", Prim decodeTerm termJson)
  , ("map_term", Prim (decodeMap decodeTerm decodeTerm) termMap)
  , ("set_term", Prim (decodeSet decodeTerm) (\s -> A.object ["set" .= map termOut (Set.toAscList s)]))
  ]
    <> map (\(n, c) -> (n, case c of CoderDecoder d j -> Prim d j)) codersDecoders
 where
  int :: Integral i => i -> A.Value
  int = A.toJSON . toInteger
  pairJson (a, b) = A.toJSON [a, b :: Int]
  eitherJson = \case
    Left x -> A.toJSON [A.Bool False, A.toJSON (x :: Int)]
    Right x -> A.toJSON [A.Bool True, A.toJSON (x :: Int)]
  termMap :: Map.Map C.Term C.Term -> A.Value
  termMap m = A.object ["map" .= [[termOut k, termOut v] | (k, v) <- Map.toAscList m]]
  intMap :: Map.Map Int Int -> A.Value
  intMap m = A.object ["map" .= [[k, v] | (k, v) <- Map.toAscList m]]
  wordMap :: Map.Map Word Int -> A.Value
  wordMap m = A.object ["map" .= [[toInteger k, toInteger v] | (k, v) <- Map.toAscList m]]
  -- The corpus's sum: tag 0 has size 1 and no fields; tag 1 has size 2 and
  -- one Int (primitive_corpus.py docstring, row "sum01").
  sum01 :: Word -> Decoder s (Int, A.Value)
  sum01 = \case
    0 -> pure (1, A.String "C0")
    1 -> (\x -> (2, A.toJSON [A.String "C1", A.toJSON x])) <$> decodeInt
    t -> fail ("S: unknown tag " <> show t)
  -- Keys 0 and 1 are known and carry an Int; key 0 is required.
  sparseKey :: Map.Map Word Int -> Word -> Maybe (Decoder s (Map.Map Word Int))
  sparseKey acc k
    | k == 0 || k == 1 = Just ((\v -> Map.insert k v acc) <$> decodeInt)
    | otherwise = Nothing

bytes :: BS.ByteString -> A.Value
bytes bs = A.object ["bytes" .= TE.decodeUtf8 (B16.encode bs)]

double :: Double -> A.Value
double d
  | isNaN d = A.String "nan"
  | isInfinite d = A.object ["float" .= (if d > 0 then "inf" else "-inf" :: Text)]
  | otherwise = A.toJSON d

-- | A 'C.Term' with its cborg encoding: @{"term": termJson, "cbor": hex}@.
termOut :: C.Term -> A.Value
termOut t = A.object ["term" .= termJson t, "cbor" .= TE.decodeUtf8 (B16.encode (toStrictByteString (C.encodeTerm t)))]

-- | cborg's 'C.Term', constructor by constructor (the corpus's @TermKind@).
termJson :: C.Term -> A.Value
termJson t = case t of
  C.TInt i -> term "TInt" (A.toJSON i)
  C.TInteger i -> term "TInteger" (A.toJSON i)
  C.TBytes b -> term "TBytes" (bytes b)
  C.TBytesI b -> term "TBytesI" (bytes (BSL.toStrict b))
  C.TString s -> term "TString" (A.toJSON s)
  C.TStringI s -> term "TStringI" (A.toJSON s)
  C.TList xs -> term "TList" (A.toJSON (map termJson xs))
  C.TListI xs -> term "TListI" (A.toJSON (map termJson xs))
  C.TMap kvs -> term "TMap" (A.toJSON [[termJson k, termJson v] | (k, v) <- kvs])
  C.TMapI kvs -> term "TMapI" (A.toJSON [[termJson k, termJson v] | (k, v) <- kvs])
  C.TTagged tag x -> term "TTagged" (A.toJSON [A.toJSON tag, termJson x])
  C.TBool b -> term "TBool" (A.toJSON b)
  C.TNull -> term "TNull" A.Null
  C.TSimple w -> term "TSimple" (A.toJSON w)
  C.THalf f -> term "THalf" (double (realToFrac f))
  C.TFloat f -> term "TFloat" (double (realToFrac f))
  C.TDouble d -> term "TDouble" (double d)
 where
  term :: Text -> A.Value -> A.Value
  term k v = A.object ["term" .= k, "value" .= v]

-- | Run the named decoder with 'decodeFullDecoder' at the given version.
-- 'Left' is a request the oracle cannot answer (unknown decoder or version);
-- a decoder verdict, failure included, is always 'Right'.
decodePrimitive :: PrimitiveRequest -> Either Text A.Value
decodePrimitive req = do
  Prim dec toJson <-
    maybe
      (Left ("unknown decoder: " <> primDecoder req <> "; expected one of " <> T.pack (show primitiveDecoderNames)))
      Right
      (lookup (primDecoder req) primitives)
  version <-
    maybe
      (Left ("unsupported protocol version: " <> T.pack (show (primVersion req))))
      Right
      (mkVersion64 (primVersion req) :: Maybe Version)
  pure $ case decodeFullDecoder version (primLabel req) dec (BSL.fromStrict (primCbor req)) of
    Right v -> A.object ["ok" .= True, "value" .= toJson v]
    Left err -> A.object ["ok" .= False, "error" .= errorJson err]
 where
  errorJson = \case
    DecoderErrorDeserialiseFailure _ e -> A.object ["kind" .= ("DeserialiseFailure" :: Text), "text" .= show e]
    DecoderErrorLeftover _ rest ->
      A.object
        [ "kind" .= ("Leftover" :: Text)
        , "text" .= ("leftover " <> show (BS.length rest) <> " bytes: " <> show (B16.encode rest))
        ]
    other -> A.object ["kind" .= ("Other" :: Text), "text" .= show other]
