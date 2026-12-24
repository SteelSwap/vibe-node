{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# OPTIONS_GHC -Wno-orphans #-}

-- | The @plutus.*@ endpoints (plan module m7.5.7): plutus-ledger-api
-- 1.71.0.0 and plutus-core 1.71.0.0, exactly as cardano-node 11.2.4 links
-- them. Paths below are under @vendor/plutus@ (pin 261766ad).
--
-- * @plutus.deserialise_script@ runs 'deserialiseScript'
--   (@plutus-ledger-api/src/PlutusLedgerApi/Common/SerialisedScript.hs:244-278@):
--   the ledger language check, 'scriptCBORDecoder' (:195-239; cborg's
--   'Codec.CBOR.Decoding.decodeBytes' inside 'decodeViaFlatWith',
--   @plutus-core/plutus-core/src/Codec/Extras/SerialiseViaFlat.hs:28-32@)
--   and the remainder check. The answer is the decoded program's Plutus Core
--   version, or @show@ and @show (pretty ...)@ of the 'ScriptDecodeError'.
-- * @plutus.mk_evaluation_context@ runs @V<n>.mkEvaluationContext@
--   (@PlutusLedgerApi/V<n>/EvaluationContext.hs@) under
--   @runExcept . runWriterT@: the 'CostModelApplyWarn's (@pretty@) or the
--   'CostModelApplyError' (@show@ and @pretty@).
-- * @plutus.evaluate_script@ builds the evaluation context, deserialises
--   the script, then runs 'evaluateScriptRestricting' (or
--   'evaluateScriptCounting' when no budget is given;
--   @PlutusLedgerApi/Common/Eval.hs:254-304@) in 'Verbose' or 'Quiet' mode.
--   The arguments decode with 'Data''s 'Serialise' instance. The answer is
--   the logs and the budget, or @show@ of the 'EvaluationError'.
-- * @plutus.tx_info_to_data@ decodes one 'VersionedTxInfo' (the @tiResult@
--   field of a cardano-ledger @translations.cbor@ instance) with the
--   generic 'Serialise' instances that cardano-ledger-alonzo's testlib
--   declares (@eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/TranslationInstance.hs:44-203@,
--   copied below declaration for declaration), and answers
--   @serialise (toData txInfo)@: the bytes the @serialiseData@ builtin gives
--   for the 'TxInfo' as 'BuiltinData'. The request and answer shapes are
--   those m7.5.9a's recorder sends and reads.
-- * @plutus.ledger_api_from_data@ runs @fromData \@T@ (= @fromBuiltinData
--   (BuiltinData d)@, @plutus-tx/src/PlutusTx/IsData/Class.hs:224-225@) for
--   one of @V1.ScriptContext@, @V2.ScriptContext@, @V3.ScriptContext@,
--   @V1.TxInfo@, @V2.TxInfo@ (the instances plutus-ledger-api derives with
--   @makeIsDataSchemaIndexed@, @PlutusLedgerApi/V<n>/Contexts.hs@: V1 :305
--   and :314, V2 :280-281, V3 :745 and :748), and answers whether it parsed and, if it
--   did, @serialise (toData x)@ of the parsed value (module m7.5.9a).
module LedgerOracle.Plutus (
  plutusOps,
  plutusOp,
) where

import qualified Codec.Serialise as Cborg
import Control.Monad.Except (runExcept)
import Control.Monad.Writer.Strict (runWriterT)
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import Data.ByteString.Short (toShort)
import Data.Int (Int64)
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import GHC.Generics (Generic)
import PlutusCore.Version (Version (..))
import PlutusLedgerApi.Common hiding (Version (..))
import qualified PlutusLedgerApi.V1 as PV1
import qualified PlutusLedgerApi.V1.EvaluationContext as V1
import qualified PlutusLedgerApi.V2 as PV2
import qualified PlutusLedgerApi.V2.EvaluationContext as V2
import qualified PlutusLedgerApi.V3 as PV3
import qualified PlutusLedgerApi.V3.EvaluationContext as V3
import qualified PlutusLedgerApi.V4 as PV4
import qualified PlutusLedgerApi.V4.EvaluationContext as V4
import Prettyprinter (Pretty, pretty)
import qualified UntypedPlutusCore as UPLC

-- | The op names this module answers.
plutusOps :: [Text]
plutusOps =
  [ "plutus.deserialise_script"
  , "plutus.mk_evaluation_context"
  , "plutus.evaluate_script"
  , "plutus.tx_info_to_data"
  , "plutus.ledger_api_from_data"
  ]

-- | Answer one @plutus.*@ request. 'Left' is an oracle-level failure (a
-- request the oracle cannot parse, or an evaluation context that does not
-- build for @plutus.evaluate_script@), written as @error_text@ by the caller.
plutusOp :: Text -> A.Value -> Either Text A.Value
plutusOp = \case
  "plutus.deserialise_script" -> parsed $ \o -> do
    ll <- language =<< o .: "ll"
    pv <- MajorProtocolVersion <$> o .: "pv"
    bytes <- hexField o "hex"
    pure (deserialiseAnswer ll pv bytes)
  "plutus.mk_evaluation_context" -> parsed $ \o -> do
    ll <- language =<< o .: "ll"
    params <- o .: "params" :: A.Parser [Int64]
    pure (contextAnswer ll params)
  "plutus.evaluate_script" -> \val -> do
    req <- first' (A.parseEither evaluateRequest val)
    evaluateAnswer req
  "plutus.tx_info_to_data" -> parsed $ \o -> do
    bytes <- hexField o "tx_info"
    pure (txInfoAnswer bytes)
  "plutus.ledger_api_from_data" -> parsed $ \o -> do
    ty <- o .: "type"
    bytes <- hexField o "data"
    d <-
      either
        (fail . ("data is not Data: " <>) . show)
        pure
        (Cborg.deserialiseOrFail (BSL.fromStrict bytes) :: Either Cborg.DeserialiseFailure Data)
    fromDataAnswer ty d
  other -> const (Left ("unknown op: " <> other))

-- deserialiseScript ---------------------------------------------------------

deserialiseAnswer :: PlutusLedgerLanguage -> MajorProtocolVersion -> BS.ByteString -> A.Value
deserialiseAnswer ll pv bytes =
  case deserialiseScript ll pv (toShort bytes) of
    Left (e :: ScriptDecodeError) -> failure e
    Right s ->
      let ScriptNamedDeBruijn (UPLC.Program _ (Version a b c) _) = deserialisedScript s
       in A.object ["ok" .= True, "plc_version" .= [a, b, c]]

-- mkEvaluationContext -------------------------------------------------------

mkContext ::
  PlutusLedgerLanguage ->
  [Int64] ->
  Either CostModelApplyError (EvaluationContext, [CostModelApplyWarn])
mkContext ll params = runExcept (runWriterT (mk params))
 where
  mk = case ll of
    PlutusV1 -> V1.mkEvaluationContext
    PlutusV2 -> V2.mkEvaluationContext
    PlutusV3 -> V3.mkEvaluationContext
    PlutusV4 -> V4.mkEvaluationContext

contextAnswer :: PlutusLedgerLanguage -> [Int64] -> A.Value
contextAnswer ll params = case mkContext ll params of
  Left e -> failure e
  Right (_, ws) -> A.object ["ok" .= True, "warnings" .= map (T.pack . show . pretty) ws]

-- evaluateScriptRestricting / evaluateScriptCounting ------------------------

data EvaluateRequest = EvaluateRequest
  { erLanguage :: PlutusLedgerLanguage
  , erPv :: MajorProtocolVersion
  , erScript :: BS.ByteString
  , erArgs :: [Data]
  , erBudget :: Maybe ExBudget
  , erMode :: VerboseMode
  , erParams :: [Int64]
  }

evaluateRequest :: A.Value -> A.Parser EvaluateRequest
evaluateRequest = A.withObject "plutus.evaluate_script request" $ \o -> do
  ll <- language =<< o .: "ll"
  pv <- MajorProtocolVersion <$> o .: "pv"
  script <- hexField o "hex"
  argHexes <- o .: "args" :: A.Parser [Text]
  args <- mapM argument argHexes
  budget <-
    (o .: "budget" :: A.Parser (Maybe [Integer])) >>= \case
      Nothing -> pure Nothing
      Just [cpu, mem] -> pure (Just (ExBudget (ExCPU (fromInteger cpu)) (ExMemory (fromInteger mem))))
      Just _ -> fail "budget must be [cpu, mem] or null"
  verbose <- o .: "verbose"
  params <- o .: "params"
  pure
    EvaluateRequest
      { erLanguage = ll
      , erPv = pv
      , erScript = script
      , erArgs = args
      , erBudget = budget
      , erMode = if verbose then Verbose else Quiet
      , erParams = params
      }
 where
  argument h = do
    bytes <- unhex h
    either (fail . ("argument is not Data: " <>) . show) pure (Cborg.deserialiseOrFail (BSL.fromStrict bytes))

evaluateAnswer :: EvaluateRequest -> Either Text A.Value
evaluateAnswer req = case mkContext ll (erParams req) of
  Left e -> Left ("mkEvaluationContext failed: " <> T.pack (show e))
  Right (ctx, _) -> Right $ case deserialiseScript ll pv (toShort (erScript req)) of
    Left (e :: ScriptDecodeError) ->
      A.object
        [ "decoded" .= False
        , "decode_show" .= show e
        , "logs" .= ([] :: [Text])
        , "ok" .= False
        , "budget" .= A.Null
        , "show" .= A.Null
        ]
    Right script ->
      let (logs, res) = case erBudget req of
            Nothing -> evaluateScriptCounting ll pv (erMode req) ctx script (erArgs req)
            Just b -> evaluateScriptRestricting ll pv (erMode req) ctx b script (erArgs req)
       in A.object $
            ["decoded" .= True, "decode_show" .= A.Null, "logs" .= logs] <> case res of
              Left e -> ["ok" .= False, "budget" .= A.Null, "show" .= show e]
              Right (ExBudget (ExCPU cpu) (ExMemory mem)) ->
                [ "ok" .= True
                , "budget" .= [fromSatInt cpu :: Integer, fromSatInt mem]
                , "show" .= A.Null
                ]
 where
  ll = erLanguage req
  pv = erPv req

-- TxInfo to Data ------------------------------------------------------------

-- | @VersionedTxInfo@ of cardano-ledger-alonzo's testlib
-- (TranslationInstance.hs:44-49), with the same constructors in the same
-- order, so its generic 'Serialise' encoding is the same.
data VersionedTxInfo
  = TxInfoPV1 PV1.TxInfo
  | TxInfoPV2 PV2.TxInfo
  | TxInfoPV3 PV3.TxInfo
  | TxInfoPV4 PV4.TxInfo
  deriving (Generic)

-- | @{ok: true, version: "PV<n>", data}@ (the @TxInfoPV<n>@ constructor and
-- @serialise (toData txInfo)@), or @{ok: false, error: show err}@ when the
-- bytes are not a 'VersionedTxInfo'.
txInfoAnswer :: BS.ByteString -> A.Value
txInfoAnswer bytes = case Cborg.deserialiseOrFail (BSL.fromStrict bytes) of
  Left e -> A.object ["ok" .= False, "error" .= show e]
  Right (vti :: VersionedTxInfo) ->
    let (version, d) = case vti of
          TxInfoPV1 i -> ("PV1" :: Text, PV1.toData i)
          TxInfoPV2 i -> ("PV2", PV1.toData i)
          TxInfoPV3 i -> ("PV3", PV1.toData i)
          TxInfoPV4 i -> ("PV4", PV1.toData i)
     in A.object
          [ "ok" .= True
          , "version" .= version
          , "data" .= hex (BSL.toStrict (Cborg.serialise d))
          ]

-- fromData ------------------------------------------------------------------

-- | @{ok: true, parsed: false}@ for 'Nothing', or @{ok: true, parsed: true,
-- data}@ with @serialise (toData x)@ of the parsed @x@. An unknown type name
-- is an oracle-level failure.
fromDataAnswer :: Text -> Data -> A.Parser A.Value
fromDataAnswer ty d = case ty of
  "V1.ScriptContext" -> pure (reparse (PV1.fromData d :: Maybe PV1.ScriptContext))
  "V2.ScriptContext" -> pure (reparse (PV1.fromData d :: Maybe PV2.ScriptContext))
  "V3.ScriptContext" -> pure (reparse (PV1.fromData d :: Maybe PV3.ScriptContext))
  "V1.TxInfo" -> pure (reparse (PV1.fromData d :: Maybe PV1.TxInfo))
  "V2.TxInfo" -> pure (reparse (PV1.fromData d :: Maybe PV2.TxInfo))
  other -> fail ("unknown ledger API type: " <> T.unpack other)
 where
  reparse :: PV1.ToData a => Maybe a -> A.Value
  reparse = \case
    Nothing -> A.object ["ok" .= True, "parsed" .= False]
    Just x ->
      A.object
        [ "ok" .= True
        , "parsed" .= True
        , "data" .= hex (BSL.toStrict (Cborg.serialise (PV1.toData x)))
        ]

-- The generic Serialise instances of TranslationInstance.hs:51-203, in its order.
instance Cborg.Serialise PV1.DCert
instance Cborg.Serialise PV1.TxInInfo
instance Cborg.Serialise PV1.TxInfo
instance Cborg.Serialise PV1.TxOut
instance Cborg.Serialise PV2.ScriptPurpose
instance Cborg.Serialise PV2.TxId
instance Cborg.Serialise PV2.TxOutRef
instance Cborg.Serialise PV2.TxInInfo
instance Cborg.Serialise PV2.TxInfo
instance Cborg.Serialise PV3.Address
instance Cborg.Serialise PV3.BuiltinData
instance Cborg.Serialise PV3.ChangedParameters
instance Cborg.Serialise PV3.ColdCommitteeCredential
instance Cborg.Serialise PV3.Committee
instance Cborg.Serialise PV3.Constitution
instance Cborg.Serialise PV3.Credential
instance Cborg.Serialise PV3.CurrencySymbol
instance Cborg.Serialise PV3.DRep
instance Cborg.Serialise PV3.DRepCredential
instance Cborg.Serialise PV3.DatumHash
instance Cborg.Serialise PV3.Delegatee
instance Cborg.Serialise PV3.GovernanceAction
instance Cborg.Serialise PV3.GovernanceActionId
instance Cborg.Serialise PV3.HotCommitteeCredential
instance Cborg.Serialise PV3.Lovelace
instance Cborg.Serialise PV3.MintValue
instance Cborg.Serialise PV3.OutputDatum
instance Cborg.Serialise PV3.POSIXTime
instance Cborg.Serialise PV3.ProposalProcedure
instance Cborg.Serialise PV3.ProtocolVersion
instance Cborg.Serialise PV3.PubKeyHash
instance Cborg.Serialise PV3.ScriptHash
instance Cborg.Serialise PV3.ScriptPurpose
instance Cborg.Serialise PV3.StakingCredential
instance Cborg.Serialise PV3.TokenName
instance Cborg.Serialise PV3.TxCert
instance Cborg.Serialise PV3.TxId
instance Cborg.Serialise PV3.TxInInfo
instance Cborg.Serialise PV3.TxInfo
instance Cborg.Serialise PV3.TxOut
instance Cborg.Serialise PV3.TxOutRef
instance Cborg.Serialise PV3.Value
instance Cborg.Serialise PV3.Vote
instance Cborg.Serialise PV3.Voter
instance (Cborg.Serialise k, Cborg.Serialise v) => Cborg.Serialise (PV3.Map k v)
instance Cborg.Serialise a => Cborg.Serialise (PV3.Extended a)
instance Cborg.Serialise a => Cborg.Serialise (PV3.Interval a)
instance Cborg.Serialise a => Cborg.Serialise (PV3.LowerBound a)
instance Cborg.Serialise a => Cborg.Serialise (PV3.UpperBound a)
instance Cborg.Serialise PV3.Rational
instance Cborg.Serialise PV4.AccountId
instance Cborg.Serialise PV4.TxCert
instance Cborg.Serialise PV4.AccountBalanceInterval
instance Cborg.Serialise PV4.AccountBalanceIntervals
instance Cborg.Serialise PV4.ScriptPurpose
instance Cborg.Serialise PV4.Address
instance Cborg.Serialise PV4.TxOut
instance Cborg.Serialise PV4.TxOutRef
instance Cborg.Serialise PV4.TxInInfo
instance Cborg.Serialise PV4.POSIXTimeRange
instance Cborg.Serialise PV4.TxInfo
instance Cborg.Serialise VersionedTxInfo
instance Cborg.Serialise PV4.ProposalProcedure
instance Cborg.Serialise PV4.GovernanceActionId
instance Cborg.Serialise PV4.GovernanceAction
instance Cborg.Serialise PV4.ProtocolVersion
instance Cborg.Serialise PV4.Rational
instance Cborg.Serialise PV4.Constitution

-- helpers -------------------------------------------------------------------

-- | @{"ok": false, "show": show e, "pretty": show (pretty e)}@.
failure :: (Show e, Pretty e) => e -> A.Value
failure e = A.object ["ok" .= False, "show" .= show e, "pretty" .= show (pretty e)]

language :: Text -> A.Parser PlutusLedgerLanguage
language = \case
  "PlutusV1" -> pure PlutusV1
  "PlutusV2" -> pure PlutusV2
  "PlutusV3" -> pure PlutusV3
  "PlutusV4" -> pure PlutusV4
  other -> fail ("unknown ledger language: " <> T.unpack other)

hexField :: A.Object -> A.Key -> A.Parser BS.ByteString
hexField o k = unhex =<< o .: k

unhex :: Text -> A.Parser BS.ByteString
unhex t = either (fail . ("not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip t)))

parsed :: (A.Object -> A.Parser A.Value) -> A.Value -> Either Text A.Value
parsed p = first' . A.parseEither (A.withObject "request" p)

first' :: Either String a -> Either Text a
first' = either (Left . T.pack) Right

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
