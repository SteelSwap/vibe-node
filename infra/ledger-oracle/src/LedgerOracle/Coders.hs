{-# LANGUAGE DataKinds #-}
{-# LANGUAGE ExistentialQuantification #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The encoder and Coders corpus of module m7.1.3 (memobytes-coders).
--
-- Two things live here:
--
-- * 'encodePrimitiveOp', the @encode_primitive@ endpoint: one
--   cardano-ledger-binary encoder (cardano-ledger-binary 1.10.1.0,
--   @libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs@
--   and @Encoding/Coders.hs@) applied to a value given as JSON and written
--   with @serialize' version@ (@Encoding.hs:56-57@), so the bytes are what
--   cborg 0.2.10.0's @toBuilder@ writes at that version;
-- * 'codersDecoders', the Coders decoders that @decode_primitive@ runs
--   (@Decoding/Coders.hs@: 'RecD', 'SumD', 'Summands', 'SparseKeyed',
--   'field' / 'ofield' / 'fieldGuarded' / 'invalidField', 'TagD', 'Emit',
--   'ApplyErr', 'FromGroup', 'Map').
--
-- The Coders types are those of the ledger-binary test suite
-- (@libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/Vintage/Coders.hs@:
-- @Two@, @Test@, @Three@, @Big@, @Bigger@ and @M@ with its sparse and
-- virtual-constructor codecs), plus four small types for the guarded sparse
-- fields, 'TagD', 'ApplyErr' and 'FromGroup'. The vibe corpus that drives
-- both endpoints is @packages/vibe-cardano/tests/binary/coders_corpus.py@.
module LedgerOracle.Coders (
  CoderDecoder (..),
  codersDecoders,
  encodePrimitiveNames,
  encodePrimitiveOp,
) where

import Cardano.Ledger.Binary (
  CBORGroup (..),
  Decoder,
  EncCBOR (..),
  Encoding,
  Version,
  decodeFullDecoder,
  decodeInt,
  decodeTerm,
  encodeBool,
  encodeBytes,
  encodeDouble,
  encodeFloat,
  encodeFloat16,
  encodeFoldableAsDefLenList,
  encodeFoldableAsIndefLenList,
  encodeFoldableEncoder,
  encodeFoldableMapEncoder,
  encodeIPv4,
  encodeIPv6,
  encodeInt,
  encodeInt16,
  encodeInt32,
  encodeInt64,
  encodeInt8,
  encodeInteger,
  encodeList,
  encodeListLen,
  encodeMap,
  encodeMapLen,
  encodeMaybe,
  encodeNestedCbor,
  encodeNull,
  encodeNullMaybe,
  encodeNullStrictMaybe,
  encodePreEncoded,
  encodeRatioNoTag,
  encodeRatioWithTag,
  encodeSet,
  encodeSimple,
  encodeStrictMaybe,
  encodeStrictSeq,
  encodeString,
  encodeTag,
  encodeTerm,
  encodeTuple,
  encodeUndef,
  encodeVersion,
  encodeWord,
  encodeWord16,
  encodeWord32,
  encodeWord64,
  encodeWord8,
  mkVersion64,
  serialize',
 )
import Cardano.Ledger.Binary.Coders
import Control.Monad (when)
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Key as AK
import qualified Data.Aeson.KeyMap as KM
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import qualified Data.Map.Strict as Map
import Data.Maybe.Strict (StrictMaybe (..), maybeToStrictMaybe, strictMaybeToMaybe)
import Data.Ratio ((%))
import qualified Data.Sequence.Strict as SSeq
import qualified Data.Set as Set
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import GHC.Float (double2Float)
import Numeric.Natural (Natural)
import Prelude hiding (encodeFloat)

-- ---------------------------------------------------------------------------
-- The Coders types (Vintage/Coders.hs, plus four for the remaining coders)
-- ---------------------------------------------------------------------------

data Two = Two Int Bool

data Test = Test Int Two Integer

data Three = In Int | N Bool Integer | F Two

data Big = Big Int Bool Integer

data Bigger = Bigger Test Two Big

data M = M Int [Bool] Text

-- | A sparse record: key 0 required ('field'), key 1 a non-empty list
-- ('fieldGuarded', as the Conway TxBody guards its sets), key 2 optional
-- ('ofield'), key 3 'invalidField'.
data G = G Int (StrictMaybe [Int]) (StrictMaybe Integer)

-- | A 'Summands' and a 'D' inside a record.
data Wrap = Wrap Three Int

-- | A 'FromGroup' field (the @(a, a)@ 'DecCBORGroup' instance, Group.hs:58-65).
data P3 = P3 (Int, Int) Int

decTwo :: Decode (Closed Dense) Two
decTwo = RecD Two <! From <! From

encTwo :: Two -> Encode (Closed Dense) Two
encTwo (Two a b) = Rec Two !> To a !> To b

decTest :: Decode (Closed Dense) Test
decTest = RecD Test <! From <! decTwo <! From

encTest :: Test -> Encode (Closed Dense) Test
encTest (Test a b c) = Rec Test !> To a !> encTwo b !> To c

decThree :: Word -> Decode Open Three
decThree 0 = SumD In <! From
decThree 1 = SumD N <! From <! From
decThree 2 = SumD F <! decTwo
decThree k = Invalid k

encThree :: Three -> Encode Open Three
encThree (In x) = Sum In 0 !> To x
encThree (N b i) = Sum N 1 !> To b !> To i
encThree (F t) = Sum F 2 !> encTwo t

decBigger :: Decode (Closed Dense) Bigger
decBigger =
  RecD Bigger
    <! (RecD Test <! From <! (RecD Two <! From <! From) <! From)
    <! (RecD Two <! From <! From)
    <! (RecD Big <! From <! From <! From)

encBigger :: Bigger -> Encode (Closed Dense) Bigger
encBigger (Bigger (Test a (Two b c) d) (Two e f) (Big g h i)) =
  Rec Bigger
    !> (Rec Test !> To a !> (Rec Two !> To b !> To c) !> To d)
    !> (Rec Two !> To e !> To f)
    !> (Rec Big !> To g !> To h !> To i)

-- The virtual-constructor codec of M (Vintage/Coders.hs: encM, decM).
encMVirtual :: M -> Encode Open M
encMVirtual (M 0 [] t) = Sum M 0 !> OmitC 0 !> OmitC [] !> To t
encMVirtual (M 0 bs t) = Sum M 1 !> OmitC 0 !> To bs !> To t
encMVirtual (M n [] t) = Sum M 2 !> To n !> OmitC [] !> To t
encMVirtual (M n bs t) = Sum M 3 !> To n !> To bs !> To t

decMVirtual :: Word -> Decode Open M
decMVirtual 0 = SumD M <! Emit 0 <! Emit [] <! From
decMVirtual 1 = SumD M <! Emit 0 <! From <! From
decMVirtual 2 = SumD M <! From <! Emit [] <! From
decMVirtual 3 = SumD M <! From <! From <! From
decMVirtual n = Invalid n

-- The sparse codec of M (Vintage/Coders.hs: baz, boxM, decodeM).
encMSparse :: M -> Encode (Closed Sparse) M
encMSparse (M n xs t) = Keyed M !> Omit (== 0) (Key 0 (To n)) !> Omit null (Key 1 (To xs)) !> Key 2 (To t)

boxM :: Word -> Field M
boxM 0 = field (\n (M _ xs t) -> M n xs t) From
boxM 1 = field (\xs (M n _ t) -> M n xs t) From
boxM 2 = field (\t (M n xs _) -> M n xs t) From
boxM n = invalidField n

decMSparse :: Decode (Closed Dense) M
decMSparse = SparseKeyed "M" (M 0 [] (T.pack "a")) boxM [(2, "Stringpart")]

encG :: G -> Encode (Closed Sparse) G
encG (G a b c) = Keyed G !> Key 0 (To a) !> encodeKeyedStrictMaybe 1 b !> encodeKeyedStrictMaybe 2 c

boxG :: Word -> Field G
boxG 0 = field (\a (G _ b c) -> G a b c) From
boxG 1 = fieldGuarded "empty list" null (\b (G a _ c) -> G a (SJust b) c) From
boxG 2 = ofield (\c (G a b _) -> G a b c) From
boxG n = invalidField n

decG :: Decode (Closed Dense) G
decG = SparseKeyed "G" (G 0 SNothing SNothing) boxG [(0, "first")]

decWrap :: Decode (Closed Dense) Wrap
decWrap = RecD Wrap <! Summands "Three" decThree <! D decodeInt

encWrap :: Wrap -> Encode (Closed Dense) Wrap
encWrap (Wrap t i) = Rec Wrap !> E (encode . encThree) t !> To i

decP3 :: Decode (Closed Dense) P3
decP3 = RecD P3 <! FromGroup <! From

encP3 :: P3 -> Encode (Closed Dense) P3
encP3 (P3 p c) = Rec P3 !> ToGroup p !> To c

decTagged :: Decode (Closed Dense) Two
decTagged = TagD 30 (RecD Two <! From <! From)

encTagged :: Two -> Encode (Closed Dense) Two
encTagged (Two a b) = Tag 30 (Rec Two !> To a !> To b)

-- | 'ApplyErr': a record whose constructor refuses a negative field.
decNonNegative :: Decode (Closed Dense) Int
decNonNegative = RecD nonNegative <? From
 where
  nonNegative :: Int -> Either String Int
  nonNegative i = if i < 0 then Left "negative" else Right i

-- | 'Map' (mapCoder) over a one-field record.
decSucc :: Decode (Closed Dense) Int
decSucc = mapCoder (+ (1 :: Int)) (RecD id <! From)

-- ---------------------------------------------------------------------------
-- JSON forms
-- ---------------------------------------------------------------------------

twoJ :: Two -> A.Value
twoJ (Two a b) = A.toJSON [A.toJSON a, A.toJSON b]

testJ :: Test -> A.Value
testJ (Test a t c) = A.toJSON [A.toJSON a, twoJ t, A.toJSON c]

threeJ :: Three -> A.Value
threeJ = \case
  In i -> A.object ["In" .= i]
  N b i -> A.object ["N" .= [A.toJSON b, A.toJSON i]]
  F t -> A.object ["F" .= twoJ t]

bigJ :: Big -> A.Value
bigJ (Big a b c) = A.toJSON [A.toJSON a, A.toJSON b, A.toJSON c]

biggerJ :: Bigger -> A.Value
biggerJ (Bigger t w b) = A.toJSON [testJ t, twoJ w, bigJ b]

mJ :: M -> A.Value
mJ (M n bs t) = A.toJSON [A.toJSON n, A.toJSON bs, A.toJSON t]

gJ :: G -> A.Value
gJ (G a b c) = A.toJSON [A.toJSON a, A.toJSON (strictMaybeToMaybe b), A.toJSON (strictMaybeToMaybe c)]

wrapJ :: Wrap -> A.Value
wrapJ (Wrap t i) = A.toJSON [threeJ t, A.toJSON i]

p3J :: P3 -> A.Value
p3J (P3 (a, b) c) = A.toJSON [A.toJSON [a, b], A.toJSON c]

items :: A.Value -> A.Parser [A.Value]
items = A.parseJSON

twoP :: A.Value -> A.Parser Two
twoP v = items v >>= \case
  [a, b] -> Two <$> A.parseJSON a <*> A.parseJSON b
  _ -> fail "Two: [int, bool]"

testP :: A.Value -> A.Parser Test
testP v = items v >>= \case
  [a, t, c] -> Test <$> A.parseJSON a <*> twoP t <*> A.parseJSON c
  _ -> fail "Test: [int, Two, integer]"

threeP :: A.Value -> A.Parser Three
threeP = A.withObject "Three" $ \o -> case [(AK.toText k, x) | (k, x) <- KM.toList o] of
  [("In", x)] -> In <$> A.parseJSON x
  [("N", x)] -> items x >>= \case
    [b, i] -> N <$> A.parseJSON b <*> A.parseJSON i
    _ -> fail "N: [bool, integer]"
  [("F", x)] -> F <$> twoP x
  _ -> fail "Three: {In|N|F: ...}"

bigP :: A.Value -> A.Parser Big
bigP v = items v >>= \case
  [a, b, c] -> Big <$> A.parseJSON a <*> A.parseJSON b <*> A.parseJSON c
  _ -> fail "Big: [int, bool, integer]"

biggerP :: A.Value -> A.Parser Bigger
biggerP v = items v >>= \case
  [t, w, b] -> Bigger <$> testP t <*> twoP w <*> bigP b
  _ -> fail "Bigger: [Test, Two, Big]"

mP :: A.Value -> A.Parser M
mP v = items v >>= \case
  [n, bs, t] -> M <$> A.parseJSON n <*> A.parseJSON bs <*> A.parseJSON t
  _ -> fail "M: [int, [bool], text]"

gP :: A.Value -> A.Parser G
gP v = items v >>= \case
  [a, b, c] -> G <$> A.parseJSON a <*> (maybeToStrictMaybe <$> A.parseJSON b) <*> (maybeToStrictMaybe <$> A.parseJSON c)
  _ -> fail "G: [int, [int] | null, integer | null]"

wrapP :: A.Value -> A.Parser Wrap
wrapP v = items v >>= \case
  [t, i] -> Wrap <$> threeP t <*> A.parseJSON i
  _ -> fail "Wrap: [Three, int]"

p3P :: A.Value -> A.Parser P3
p3P v = items v >>= \case
  [p, c] -> P3 <$> A.parseJSON p <*> A.parseJSON c
  _ -> fail "P3: [[int, int], int]"

-- ---------------------------------------------------------------------------
-- decode_primitive: the Coders decoders
-- ---------------------------------------------------------------------------

-- | A decoder and the JSON form of its result (the shape of
-- 'LedgerOracle.Primitive'\'s @Prim@).
data CoderDecoder = forall a. CoderDecoder (forall s. Decoder s a) (a -> A.Value)

codersDecoders :: [(Text, CoderDecoder)]
codersDecoders =
  [ ("coders_two", CoderDecoder (decode decTwo) twoJ)
  , ("coders_test", CoderDecoder (decode decTest) testJ)
  , ("coders_three", CoderDecoder (decode (Summands "Three" decThree)) threeJ)
  , ("coders_bigger", CoderDecoder (decode decBigger) biggerJ)
  , ("coders_m_virtual", CoderDecoder (decode (Summands "M" decMVirtual)) mJ)
  , ("coders_m_sparse", CoderDecoder (decode decMSparse) mJ)
  , ("coders_g", CoderDecoder (decode decG) gJ)
  , ("coders_wrap", CoderDecoder (decode decWrap) wrapJ)
  , ("coders_p3", CoderDecoder (decode decP3) p3J)
  , ("coders_group", CoderDecoder (decode (From :: Decode (Closed Dense) (CBORGroup (Int, Int)))) (\(CBORGroup (a, b)) -> A.toJSON [a, b]))
  , ("coders_tagged", CoderDecoder (decode decTagged) twoJ)
  , ("coders_non_negative", CoderDecoder (decode decNonNegative) A.toJSON)
  , ("coders_succ", CoderDecoder (decode decSucc) A.toJSON)
  ]

-- ---------------------------------------------------------------------------
-- encode_primitive
-- ---------------------------------------------------------------------------

-- | One encoder: the value parsed from JSON, then its 'Encoding'.
type Enc = Version -> A.Value -> A.Parser Encoding

-- | @"nan"@, @"inf"@, @"-inf"@, @"-0"@ (a JSON number loses the sign of
-- zero) or a JSON number.
doubleP :: A.Value -> A.Parser Double
doubleP = \case
  A.String "-0" -> pure (-0.0)
  A.String "nan" -> pure (0 / 0)
  A.String "inf" -> pure (1 / 0)
  A.String "-inf" -> pure (-1 / 0)
  v -> A.parseJSON v

hexP :: A.Value -> A.Parser BS.ByteString
hexP = A.withText "hex" $ \t -> either (fail . ("not hex: " <>)) pure (B16.decode (TE.encodeUtf8 t))

-- | @[[k, v], ...]@.
pairsP :: A.FromJSON v => A.Value -> A.Parser [(Integer, v)]
pairsP = A.parseJSON

encoders :: [(Text, Enc)]
encoders =
  [ ("integer", const (fmap encodeInteger . A.parseJSON))
  , ("natural", const (fmap (encCBOR @Natural) . A.parseJSON))
  , ("word", const (fmap encodeWord . A.parseJSON))
  , ("word8", const (fmap encodeWord8 . A.parseJSON))
  , ("word16", const (fmap encodeWord16 . A.parseJSON))
  , ("word32", const (fmap encodeWord32 . A.parseJSON))
  , ("word64", const (fmap encodeWord64 . A.parseJSON))
  , ("int", const (fmap encodeInt . A.parseJSON))
  , ("int8", const (fmap encodeInt8 . A.parseJSON))
  , ("int16", const (fmap encodeInt16 . A.parseJSON))
  , ("int32", const (fmap encodeInt32 . A.parseJSON))
  , ("int64", const (fmap encodeInt64 . A.parseJSON))
  , ("bytes", const (fmap encodeBytes . hexP))
  , ("string", const (fmap encodeString . A.parseJSON))
  , ("bool", const (fmap encodeBool . A.parseJSON))
  , ("null", \_ _ -> pure encodeNull)
  , ("undef", \_ _ -> pure encodeUndef)
  , ("simple", const (fmap encodeSimple . A.parseJSON))
  , ("tag", const (\v -> A.parseJSON v >>= \(t, x) -> pure (encodeTag t <> encodeInteger x)))
  , -- double2Float, not realToFrac: realToFrac keeps NaN and -0 only when
    -- GHC's realToFrac/Double->Float RULE fires (it rewrites to double2Float);
    -- without it the value goes through Rational. The half reference is
    -- therefore double -> Float (IEEE round-to-nearest-even) -> cborg's half.
    ("half", const (fmap (encodeFloat16 . double2Float) . doubleP))
  , ("float", const (fmap (encodeFloat . double2Float) . doubleP))
  , ("double", const (fmap encodeDouble . doubleP))
  , ("list_len", const (fmap encodeListLen . A.parseJSON))
  , ("map_len", const (fmap encodeMapLen . A.parseJSON))
  , ("pre_encoded", const (fmap encodePreEncoded . hexP))
  , ("term", \version v -> hexP v >>= \bs -> either (fail . show) (pure . encodeTerm) (decodeFullDecoder version "term" decodeTerm (BSL.fromStrict bs)))
  , ("list", const (fmap (encodeList encodeInteger) . A.parseJSON))
  , ("nested_list", const (fmap (encodeList (encodeList encodeInteger)) . A.parseJSON))
  , ("seq", const (fmap (encodeStrictSeq encodeInteger . SSeq.fromList) . A.parseJSON))
  , ("set", const (fmap (encodeSet encodeInteger . Set.fromList) . A.parseJSON))
  , ("map", const (fmap (encodeMap encodeInteger encodeInteger . Map.fromList) . pairsP))
  , ("map_of_sets", const (fmap (encodeMap encodeInteger (encodeSet encodeInteger) . Map.fromList . map (fmap Set.fromList)) . pairsP))
  , ("foldable_encoder", const (fmap (encodeFoldableEncoder encodeInteger) . A.parseJSON @[Integer]))
  , ("def_len_list", const (fmap (encodeFoldableAsDefLenList encodeInteger) . A.parseJSON @[Integer]))
  , ("indef_len_list", const (fmap (encodeFoldableAsIndefLenList encodeInteger) . A.parseJSON @[Integer]))
  , ( "foldable_map_encoder"
    , const (fmap (encodeFoldableMapEncoder (\i -> fmap (\x -> encodeWord i <> encodeInteger x))) . A.parseJSON @[Maybe Integer])
    )
  , ("maybe", const (fmap (encodeMaybe encodeInteger) . A.parseJSON))
  , ("strict_maybe", const (fmap (encodeStrictMaybe encodeInteger . maybeToStrictMaybe) . A.parseJSON))
  , ("null_maybe", const (fmap (encodeNullMaybe encodeInteger) . A.parseJSON))
  , ("null_strict_maybe", const (fmap (encodeNullStrictMaybe encodeInteger . maybeToStrictMaybe) . A.parseJSON))
  , ("tuple", const (fmap (encodeTuple encodeInteger encodeInteger) . A.parseJSON))
  , ("rational", const (fmap (encCBOR @Rational) . ratioP))
  , ("ratio_no_tag", const (fmap (encodeRatioNoTag encodeInteger) . ratioP))
  , ("ratio_with_tag", const (fmap (encodeRatioWithTag encodeInteger) . ratioP))
  , ("version", const (\v -> A.parseJSON v >>= \w -> maybe (fail "unsupported version") (pure . encodeVersion) (mkVersion64 (w :: Word64))))
  , ("ipv4", const (fmap encodeIPv4 . A.parseJSON))
  , ("ipv6", const (fmap encodeIPv6 . A.parseJSON))
  , ("nested_cbor", const (fmap (encodeNestedCbor @Integer) . A.parseJSON))
  , ("coders_two", const (fmap (encode . encTwo) . twoP))
  , ("coders_test", const (fmap (encode . encTest) . testP))
  , ("coders_three", const (fmap (encode . encThree) . threeP))
  , ("coders_bigger", const (fmap (encode . encBigger) . biggerP))
  , ("coders_m_virtual", const (fmap (encode . encMVirtual) . mP))
  , ("coders_m_sparse", const (fmap (encode . encMSparse) . mP))
  , ("coders_g", const (fmap (encode . encG) . gP))
  , ("coders_wrap", const (fmap (encode . encWrap) . wrapP))
  , ("coders_p3", const (fmap (encode . encP3) . p3P))
  , ("coders_group", const (fmap (\(a, b) -> encCBOR (CBORGroup (a :: Int, b :: Int))) . A.parseJSON))
  , ("coders_tagged", const (fmap (encode . encTagged) . twoP))
  ]
 where
  ratioP v = do
    (n, d) <- A.parseJSON v
    when (d == 0) (fail "zero denominator")
    pure (n % d :: Rational)

encodePrimitiveNames :: [Text]
encodePrimitiveNames = map fst encoders

-- | @{"op": "encode_primitive", "encoder": E, "version": V, "value": JSON}@:
-- @{"ok": true, "cbor": hex}@ with @serialize' version@ of the encoding. A
-- value the encoder's parser refuses (out of range for a bounded type, a
-- zero denominator, malformed JSON) is a request error, not a verdict.
encodePrimitiveOp :: A.Value -> Either Text A.Value
encodePrimitiveOp val = do
  (name, version, value) <- first' (A.parseEither parseReq val)
  enc <-
    maybe
      (Left ("unknown encoder: " <> name <> "; expected one of " <> T.pack (show encodePrimitiveNames)))
      Right
      (lookup name encoders)
  encoding <- first' (A.parseEither (enc version) value)
  pure (A.object ["ok" .= True, "encoder" .= name, "cbor" .= hex (serialize' version (EncodingOf encoding))])
 where
  parseReq = A.withObject "encode_primitive request" $ \o -> do
    name <- o .: "encoder"
    v <- o .: "version"
    version <- maybe (fail ("unsupported version " <> show (v :: Word64))) pure (mkVersion64 v)
    value <- o .: "value"
    pure (name, version, value)

-- | Lets 'serialize'' write an 'Encoding' as it is.
newtype EncodingOf = EncodingOf Encoding

instance EncCBOR EncodingOf where
  encCBOR (EncodingOf e) = e

first' :: Either String b -> Either Text b
first' = either (Left . T.pack) Right

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
