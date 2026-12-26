{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}

-- | JSON-lines RPC: one request object per input line, one response object
-- per output line, in order. See ../README.md for the wire format.
module LedgerOracle.Rpc (
  serve,
  handleLine,
  versionJson,
) where

import Control.Exception (SomeException, displayException, evaluate, try)
import Control.Monad (unless)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Key as AK
import qualified Data.Aeson.KeyMap as KM
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import LedgerOracle.BlockIntegrity (blockIntegrityOp)
import LedgerOracle.BlockTxIds (blockTxIdsOp)
import LedgerOracle.ChainDB (ChainDbEnv, chainDbOp, chainDbOps, newChainDbEnv)
import LedgerOracle.Coders (encodePrimitiveNames, encodePrimitiveOp)
import LedgerOracle.Decode
import LedgerOracle.Encode
import LedgerOracle.Envelope
import LedgerOracle.Leader
import LedgerOracle.Ledger
import LedgerOracle.Plutus (plutusOp, plutusOps)
import LedgerOracle.Primitive
import LedgerOracle.RealPoint (realPointOp, realPointOps)
import LedgerOracle.ScriptsNeeded (scriptsNeededOp)
import LedgerOracle.Translate (translateOp, translateOps)
import LedgerOracle.Version
import System.IO

-- | Serve requests from stdin until end of input.
serve :: IO ()
serve = do
  env <- newLedgerEnv
  cenv <- newChainDbEnv
  hSetBinaryMode stdin True
  hSetBinaryMode stdout True
  hSetBuffering stdout LineBuffering
  let loop = do
        eof <- isEOF
        unless eof $ do
          line <- BS.hGetLine stdin
          unless (BS.null (BS8.strip line)) $ do
            out <- handleLine env cenv line
            BSL8.hPutStrLn stdout out
            hFlush stdout
          loop
  loop

-- | Answer one request line. Never throws: a Haskell exception while decoding
-- (for example an 'error' inside a decoder) becomes an error response.
handleLine :: LedgerEnv -> ChainDbEnv -> BS.ByteString -> IO BSL.ByteString
handleLine env cenv line =
  case A.eitherDecodeStrict line of
    Left err -> pure (A.encode (errorObject A.Null ("bad request: " <> T.pack err)))
    Right val -> do
      let rid = case val of
            A.Object o -> maybe A.Null id (A.parseMaybe (.: "id") o)
            _ -> A.Null
      r <- try $ do
        answer <- case A.parseMaybe parseOp val of
          Just op | op `elem` ledgerOps -> do
            res <- ledgerOp env op val
            pure (either (errorObject rid) (withId rid) res)
          Just op | op `elem` chainDbOps -> do
            res <- chainDbOp cenv op val
            pure (either (errorObject rid) (withId rid) res)
          Just op | op `elem` translateOps -> do
            res <- translateOp op val
            pure (either (errorObject rid) (withId rid) res)
          _ -> pure (respond rid val)
        let bs = A.encode answer
        _ <- evaluate (BSL.length bs)
        pure bs
      pure $ case r of
        Right bs -> bs
        Left (e :: SomeException) ->
          A.encode (errorObject rid ("exception: " <> T.pack (displayException e)))

respond :: A.Value -> A.Value -> A.Value
respond rid val = case A.parseEither parseOp val of
  Left err -> errorObject rid (T.pack err)
  Right op -> case op of
    "ping" -> A.object ["id" .= rid, "ok" .= True]
    "version" -> withId rid versionJson
    "gen-header" ->
      errorObject
        rid
        "gen-header is its own executable in this image: docker run --entrypoint gen-header (README.md, \"Header generator (gen-header)\")"
    "encode" -> either (errorObject rid) (withId rid) (encodeOp val)
    "encode_primitive" -> either (errorObject rid) (withId rid) (encodePrimitiveOp val)
    "update_cost_models" -> either (errorObject rid) (withId rid) (updateCostModelsOp val)
    "leader_value" -> either (errorObject rid) (withId rid) (leaderValueOp val)
    "check_is_leader" -> either (errorObject rid) (withId rid) (checkIsLeaderOp val)
    "envelope_checks" -> either (errorObject rid) (withId rid) (envelopeChecksOp val)
    "verify_header_integrity" -> either (errorObject rid) (withId rid) (verifyHeaderIntegrityOp val)
    "block_integrity" -> either (errorObject rid) (withId rid) (blockIntegrityOp val)
    "block_txids" -> either (errorObject rid) (withId rid) (blockTxIdsOp val)
    "scripts_needed" -> either (errorObject rid) (withId rid) (scriptsNeededOp val)
    _ | op `elem` plutusOps -> either (errorObject rid) (withId rid) (plutusOp op val)
    _ | op `elem` realPointOps -> either (errorObject rid) (withId rid) (realPointOp op val)
    "decode_primitive" -> case A.parseEither parsePrimitive val of
      Left err -> errorObject rid (T.pack err)
      Right req -> either (errorObject rid) (withId rid) (decodePrimitive req)
    "decode" -> case A.parseEither parseDecode val of
      Left err -> errorObject rid (T.pack err)
      Right req -> case decode req of
        Left err -> errorObject rid err
        Right res -> withId rid (resultJson res)
    other -> errorObject rid ("unknown op: " <> other)

parseOp :: A.Value -> A.Parser Text
parseOp = A.withObject "request" $ \o -> maybe "decode" id <$> o .:? "op"

parseDecode :: A.Value -> A.Parser DecodeRequest
parseDecode = A.withObject "decode request" $ \o -> do
  kindT <- o .: "kind"
  kind <- maybe (fail ("unknown kind: " <> T.unpack kindT <> "; expected one of " <> show (map kindName allKinds))) pure (parseKind kindT)
  era <- o .:? "era"
  pv <-
    o .:? "protocol_version" >>= \case
      Nothing -> pure Nothing
      Just [major, minor] -> pure (Just (major, minor))
      Just [major] -> pure (Just (major, 0))
      Just _ -> fail "protocol_version must be [major, minor]"
  slots <- maybe 21600 id <$> o .:? "byron_epoch_slots"
  cborHex <- o .: "cbor"
  cbor <- either (fail . ("cbor is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip cborHex)))
  pure
    DecodeRequest
      { reqKind = kind
      , reqEra = T.toLower <$> era
      , reqProtocolVersion = pv :: Maybe (Word64, Word64)
      , reqByronEpochSlots = slots
      , reqCbor = cbor
      }

parsePrimitive :: A.Value -> A.Parser PrimitiveRequest
parsePrimitive = A.withObject "decode_primitive request" $ \o -> do
  decoder <- o .: "decoder"
  version <- o .: "version"
  label <- maybe "decode_primitive" id <$> o .:? "label"
  cborHex <- o .: "cbor"
  cbor <- either (fail . ("cbor is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip cborHex)))
  pure PrimitiveRequest{primDecoder = decoder, primVersion = version, primLabel = label, primCbor = cbor}

resultJson :: DecodeResult -> A.Value
resultJson r =
  A.object
    [ "ok" .= resOk r
    , "hash_from_original_bytes" .= fmap hex (resHash r)
    , "hash_kind" .= resHashKind r
    , "canonical_reencode" .= fmap hex (resReencode r)
    , "error_text" .= resError r
    , "decoder_version" .= resDecoderVersion r
    , "era_index" .= resEraIndex r
    , "extra" .= A.object [AK.fromText k .= hex v | (k, v) <- resExtra r]
    , "value_text" .= resText r
    ]

versionJson :: A.Value
versionJson =
  A.object
    [ "ok" .= True
    , "target" .= oracleTarget
    , "compiler" .= compilerVersionString
    , "packages" .= A.object [AK.fromString k .= v | (k, v) <- linkedVersions]
    , "kinds" .= map kindName allKinds
    , "eras" .= eraNames
    , "primitive_decoders" .= primitiveDecoderNames
    , "encode_types" .= encodeTypeNames
    , "primitive_encoders" .= encodePrimitiveNames
    , "ops" .= (["ping", "version", "decode", "decode_primitive", "encode", "encode_primitive", "update_cost_models", "leader_value", "check_is_leader", "envelope_checks", "verify_header_integrity", "block_integrity", "block_txids", "scripts_needed"] <> ledgerOps <> chainDbOps <> translateOps <> plutusOps <> realPointOps)
    ]

errorObject :: A.Value -> Text -> A.Value
errorObject rid e = A.object ["id" .= rid, "ok" .= False, "error_text" .= e]

withId :: A.Value -> A.Value -> A.Value
withId rid = \case
  A.Object o -> A.Object (KM.insert "id" rid o)
  v -> v

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
