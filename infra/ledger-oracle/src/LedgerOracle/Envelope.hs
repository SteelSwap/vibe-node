{-# LANGUAGE DataKinds #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The @envelope_checks@ and @verify_header_integrity@ endpoints: the Praos
-- header checks of plan module m7.3.8b, answered by the cardano-node 11.2.4
-- libraries (ouroboros-consensus 5.5.0.0 at 88ae3dbc).
--
-- * @envelope_checks@ runs the class method 'envelopeChecks' of
--   @ProtocolHeaderSupportsEnvelope (Praos StandardCrypto)@
--   (@ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs:58-75@),
--   which is what the Shelley block's 'additionalEnvelopeChecks' calls with
--   @configConsensus cfg@ (@Shelley/Ledger/Ledger.hs:746-752@). The
--   'PraosConfig' carries the given 'MaxMajorProtVer' and the
--   'PraosLedgerView' the given protocol version and size limits; every other
--   field is one 'envelopeChecks' never reads. The verdict is the library's
--   'EnvelopeError' (@Shelley/Protocol/EnvelopeChecks.hs:19-63@), with its
--   constructor and fields.
-- * @verify_header_integrity@ runs the class method 'verifyHeaderIntegrity'
--   of @ProtocolHeaderSupportsKES (Praos StandardCrypto)@ (@Praos.hs:80-96@),
--   re-exported by @Shelley/Ledger/Integrity.hs@.
--
-- Both decode the header as the node does, with 'decodeFullAnnotator' at the
-- given version (default 9, Conway's @eraProtVerLow@). A header that does not
-- decode is an error object, not a verdict.
module LedgerOracle.Envelope (
  envelopeChecksOp,
  verifyHeaderIntegrityOp,
) where

import Cardano.Ledger.BaseTypes (
  PositiveUnitInterval,
  ProtVer (..),
  boundRational,
  mkActiveSlotCoeff,
  nonZero,
  unsafeNonZero,
 )
import Cardano.Ledger.Binary (
  DecCBOR (decCBOR),
  DecoderError,
  Version,
  decodeFullAnnotator,
  getVersion64,
  mkVersion,
 )
import Cardano.Ledger.Coin (Coin (..))
import Cardano.Ledger.State (PoolDistr (..))
import Cardano.Protocol.Crypto (StandardCrypto)
import qualified Cardano.Protocol.Praos.BlockHeader as Praos
import Cardano.Slotting.EpochInfo (fixedEpochInfo)
import Cardano.Slotting.Slot (EpochSize (..))
import Cardano.Slotting.Time (mkSlotLength)
import Control.Monad.Except (runExcept)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import qualified Data.Map.Strict as Map
import Data.Ratio ((%))
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word16, Word32, Word64)
import Numeric.Natural (Natural)
import Ouroboros.Consensus.Config.SecurityParam (SecurityParam (..))
import Ouroboros.Consensus.Protocol.Praos (
  ConsensusConfig (PraosConfig),
  Praos,
  PraosParams (..),
 )
import Ouroboros.Consensus.Protocol.Praos.Common (MaxMajorProtVer (..))
import Ouroboros.Consensus.Protocol.Praos.Views (PraosLedgerView (..))
import Ouroboros.Consensus.Shelley.Protocol.Abstract (
  ProtocolHeaderSupportsEnvelope (envelopeChecks),
  ProtocolHeaderSupportsKES (verifyHeaderIntegrity),
 )
import Ouroboros.Consensus.Shelley.Protocol.EnvelopeChecks (EnvelopeError (..))
import Ouroboros.Consensus.Shelley.Protocol.Praos ()

-- | @{"header": hex, "header_version": V?, "max_major_pv": M,
-- "ledger_protocol_version": [major, minor], "max_header_size": W16,
-- "max_body_size": W32}@.
envelopeChecksOp :: A.Value -> Either Text A.Value
envelopeChecksOp = parsed $ \o -> do
  hdr <- headerField o
  maxPv <- versionField =<< o .: "max_major_pv"
  (lvMajor, lvMinor) <- o .: "ledger_protocol_version" :: A.Parser (Word64, Natural)
  lvPv <- versionField lvMajor
  maxHeader <- o .: "max_header_size" :: A.Parser Word16
  maxBody <- o .: "max_body_size" :: A.Parser Word32
  total <- maybe (fail "nonZero (Coin 1)") pure (nonZero (Coin 1))
  f <- maybe (fail "1/20 is a PositiveUnitInterval") (pure . mkActiveSlotCoeff) (boundRational (1 % 20) :: Maybe PositiveUnitInterval)
  let params =
        PraosParams
          { praosSlotsPerKESPeriod = 129600
          , praosLeaderF = f
          , praosSecurityParam = SecurityParam (unsafeNonZero 2160)
          , praosMaxKESEvo = 62
          , praosMaxMajorPV = MaxMajorProtVer maxPv
          , praosRandomnessStabilisationWindow = 0
          }
      cfg :: ConsensusConfig (Praos StandardCrypto)
      cfg = PraosConfig params (fixedEpochInfo (EpochSize 86400) (mkSlotLength 1))
      lv =
        PraosLedgerView
          { plvPoolDistr = PoolDistr Map.empty total
          , plvMaxHeaderSize = maxHeader
          , plvMaxBodySize = maxBody
          , plvProtocolVersion = ProtVer lvPv lvMinor
          }
  pure $ case runExcept (envelopeChecks cfg lv hdr) of
    Right () -> A.object ["ok" .= True, "accepted" .= True, "error" .= A.Null]
    Left e ->
      A.object
        [ "ok" .= True
        , "accepted" .= False
        , "error" .= envelopeErrorJson e
        , "show" .= T.pack (show e)
        ]

-- | @{"header": hex, "header_version": V?, "slots_per_kes_period": W64}@.
verifyHeaderIntegrityOp :: A.Value -> Either Text A.Value
verifyHeaderIntegrityOp = parsed $ \o -> do
  hdr <- headerField o
  spkp <- o .: "slots_per_kes_period" :: A.Parser Word64
  if spkp == 0
    then fail "slots_per_kes_period must be positive"
    else pure (A.object ["ok" .= True, "valid" .= verifyHeaderIntegrity @(Praos StandardCrypto) spkp hdr])

-- | @{"constructor": name, "fields": [...]}@ with the constructor's own fields.
envelopeErrorJson :: EnvelopeError -> A.Value
envelopeErrorJson e = case e of
  ObsoleteNode used maxPv -> con "ObsoleteNode" [toInteger (getVersion64 used), toInteger (getVersion64 maxPv)]
  HeaderSizeTooLarge size maxSize -> con "HeaderSizeTooLarge" [toInteger size, toInteger maxSize]
  BlockSizeTooLarge size maxSize -> con "BlockSizeTooLarge" [toInteger size, toInteger maxSize]
 where
  con :: Text -> [Integer] -> A.Value
  con name fields = A.object ["constructor" .= name, "fields" .= fields]

headerField :: A.Object -> A.Parser (Praos.Header StandardCrypto)
headerField o = do
  raw <- o .: "header" >>= unhex "header"
  v <- versionField =<< (maybe 9 id <$> o .:? "header_version")
  case decodeFullAnnotator v "Header" decCBOR (BSL.fromStrict raw) :: Either DecoderError (Praos.Header StandardCrypto) of
    Left err -> fail ("header does not decode: " <> show err)
    Right h -> pure h

versionField :: Word64 -> A.Parser Version
versionField w = maybe (fail ("unsupported protocol version " <> show w)) pure (mkVersion w)

parsed :: (A.Object -> A.Parser A.Value) -> A.Value -> Either Text A.Value
parsed p v = either (Left . T.pack) Right (A.parseEither (A.withObject "request" p) v)

unhex :: String -> Text -> A.Parser BS.ByteString
unhex what t = either (fail . ((what <> " is not hex: ") <>)) pure (B16.decode (TE.encodeUtf8 t))
