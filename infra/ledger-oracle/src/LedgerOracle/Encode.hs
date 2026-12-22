{-# LANGUAGE DataKinds #-}
{-# LANGUAGE ExistentialQuantification #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The @encode@ and @update_cost_models@ endpoints: Haskell's own encoder for
-- a value given as JSON (or as CBOR), at a given protocol version.
--
-- The goldens and the memoised-bytes oracle cannot show what Haskell writes
-- for a value it constructed itself. These endpoints can: the value is built
-- with the type's own 'FromJSON' (or 'DecCBOR') instance and written with
-- @serialize' version@ (cardano-ledger-binary 1.10.1.0,
-- @libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding.hs:56-57@),
-- the function every ledger hash and every ledger-state snapshot uses. The
-- interesting cases are the version-gated container encoders:
-- 'encodeMap' / 'encodeSet' / 'encodeList' switch to indefinite length above
-- 23 entries from version 2 (@Encoding/Encoder.hs:390-491@,
-- 'variableMapLenEncoding', 'variableListLenEncoding', 'lengthThreshold').
--
-- Every answer carries @json@, the type's 'ToJSON' of the value it encoded, so
-- a caller can check that the JSON it sent meant what it thought.
--
-- @update_cost_models@ runs 'updateCostModels'
-- (@libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/CostModels.hs:469-483@)
-- on two cost-model maps built as the version-9+ decoder builds them
-- ('mkCostModelsLenientLazy', @CostModels.hs:374-376, 508-515@).
module LedgerOracle.Encode (
  encodeTypeNames,
  encodeOp,
  updateCostModelsOp,
) where

import Cardano.Ledger.BaseTypes (BlocksMade)
import Cardano.Ledger.Binary (
  DecCBOR (decCBOR),
  DecoderError,
  EncCBOR,
  Version,
  decodeFullDecoder,
  mkVersion64,
  serialize',
 )
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Conway.Governance (Vote, VotingProcedures)
import Cardano.Ledger.Core (PParams, PParamsUpdate)
import Cardano.Ledger.Credential (Credential)
import Cardano.Ledger.Keys (KeyRole (DRepRole, HotCommitteeRole))
import Cardano.Ledger.Plutus.CostModels (
  CostModels,
  CostModelsUpdate (..),
  costModelsUnknown,
  costModelsValid,
  flattenCostModels,
  getCostModelParams,
  mkCostModelsLenientLazy,
  updateCostModels,
 )
import Cardano.Ledger.Plutus.Language (languageToText)
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Key as AK
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import Data.Int (Int64)
import Data.Map.Strict (Map)
import qualified Data.Map.Strict as Map
import Data.Proxy (Proxy (..))
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64, Word8)

-- | One encodable type: built from JSON or CBOR, written with 'serialize''.
data Codec
  = forall a.
    (A.FromJSON a, A.ToJSON a, EncCBOR a, DecCBOR a) =>
    Codec (Proxy a)

-- | The wire names. Conway is the era the node is being repaired to; the
-- era-parameterised types are instantiated at 'ConwayEra'.
codecs :: [(Text, Codec)]
codecs =
  [ -- Cardano.Ledger.BaseTypes.BlocksMade (BaseTypes.hs:917-922): the
    -- newtype-derived 'Map' codec, 'encodeMap'.
    ("blocks_made", Codec (Proxy @BlocksMade))
  , -- Core/PParams.hs:197-209: 'encodeListLen' of the era's field count.
    ("pparams", Codec (Proxy @(PParams ConwayEra)))
  , -- Core/PParams.hs:250-262: a definite map of the fields that are set.
    ("pparams_update", Codec (Proxy @(PParamsUpdate ConwayEra)))
  , -- Conway/Governance/Procedures.hs:431-435: the newtype-derived nested
    -- 'Map' codec.
    ("voting_procedures", Codec (Proxy @(VotingProcedures ConwayEra)))
  , -- 'gasCommitteeVotes' / 'gasDRepVotes' of a GovActionState
    -- (Procedures.hs:236-240): plain 'Map' codecs.
    ("committee_votes", Codec (Proxy @(Map (Credential HotCommitteeRole) Vote)))
  , ("drep_votes", Codec (Proxy @(Map (Credential DRepRole) Vote)))
  , -- Plutus/CostModels.hs:548-549: 'encCBOR . flattenCostModels'.
    ("cost_models", Codec (Proxy @CostModels))
  ]

encodeTypeNames :: [Text]
encodeTypeNames = map fst codecs

-- | @{"op": "encode", "type": T, "version": V, "value": JSON}@ or
-- @{..., "value_cbor": hex}@ (the value decoded with 'decodeFullDecoder' at
-- the same version first).
encodeOp :: A.Value -> Either Text A.Value
encodeOp val = do
  (ty, version, input) <- first' (A.parseEither parseReq val)
  Codec (_ :: Proxy a) <- maybe (Left ("unknown type: " <> ty <> "; expected one of " <> T.pack (show encodeTypeNames))) Right (lookup ty codecs)
  v <- case input of
    Left json -> first' (A.parseEither (A.parseJSON @a) json)
    Right bytes ->
      either
        (\(e :: DecoderError) -> Left ("value_cbor does not decode: " <> T.pack (show e)))
        Right
        (decodeFullDecoder version ty decCBOR (BSL.fromStrict bytes))
  pure $
    A.object
      [ "ok" .= True
      , "type" .= ty
      , "cbor" .= hex (serialize' version v)
      , "json" .= A.toJSON v
      ]
 where
  parseReq = A.withObject "encode request" $ \o -> do
    ty <- o .: "type"
    version <- parseVersion o
    value <- o A..:? "value"
    cborHex <- o A..:? "value_cbor"
    input <- case (value, cborHex) of
      (Just j, Nothing) -> pure (Left j)
      (Nothing, Just h) -> Right <$> unhex h
      _ -> fail "give exactly one of value and value_cbor"
    pure (ty, version, input)

-- | @{"op": "update_cost_models", "version": V, "old": M, "update": M}@, where
-- each @M@ maps a language number (a JSON object key, @"0"@ = PlutusV1) to
-- its parameter list.
updateCostModelsOp :: A.Value -> Either Text A.Value
updateCostModelsOp val = do
  (version, old, upd) <- first' (A.parseEither parseReq val)
  let oldCms = mkCostModelsLenientLazy old
      updCms = mkCostModelsLenientLazy upd
      new = updateCostModels oldCms (CostModelsUpdate updCms)
  pure $
    A.object
      [ "ok" .= True
      , "result" .= describe new
      , "old" .= describe oldCms
      , "update" .= describe updCms
      , "cbor" .= hex (serialize' version new)
      ]
 where
  parseReq = A.withObject "update_cost_models request" $ \o -> do
    version <- parseVersion o
    old <- o .: "old"
    upd <- o .: "update"
    pure (version, old :: Map Word8 [Int64], upd :: Map Word8 [Int64])

  -- valid: the languages the ledger knows (by number, and its name);
  -- unknown: the numbers it keeps as raw lists; flat: what is serialised.
  describe cms =
    A.object
      [ "valid"
          .= A.object
            [ AK.fromString (show (fromEnum lang)) .= getCostModelParams cm
            | (lang, cm) <- Map.toList (costModelsValid cms)
            ]
      , "valid_names" .= map languageToText (Map.keys (costModelsValid cms))
      , "unknown" .= costModelsUnknown cms
      , "flat" .= flattenCostModels cms
      ]

parseVersion :: A.Object -> A.Parser Version
parseVersion o = do
  v <- o .: "version"
  maybe (fail ("unsupported version " <> show (v :: Word64))) pure (mkVersion64 v)

unhex :: Text -> A.Parser BS.ByteString
unhex t = either (fail . ("not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip t)))

first' :: Either String b -> Either Text b
first' = either (Left . T.pack) Right

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
