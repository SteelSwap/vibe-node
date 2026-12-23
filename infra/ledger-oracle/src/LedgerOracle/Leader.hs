{-# LANGUAGE DataKinds #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The @leader_value@ and @check_is_leader@ endpoints: the Praos leader
-- lottery, answered by the cardano-node 11.2.4 libraries (plan module m7.3.6).
--
-- * @leader_value@ runs 'checkLeaderNatValue' (cardano-protocol 0.2.0.3,
--   @libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:377-406@)
--   on a 'BoundedNatural', a stake 'Rational' and an 'ActiveSlotCoeff' built
--   with 'mkActiveSlotCoeff' (cardano-ledger-core 1.23.0.0,
--   @BaseTypes.hs:742-762@). The verdict is the library's. Beside it the
--   answer reports the intermediate values of the same function body, built
--   from the same library functions, so a disagreement can be located:
--   @active_slot_log@ ('activeSlotLog'), @recip_q@ and @x@ (the raw
--   'FixedPoint' integers of @recip_q@ and @x@ in the @where@ clause), and
--   'taylorExpCmp' 3 recip_q x (non-integral 1.0.0.0,
--   @Cardano/Ledger/NonIntegral.hs:196-209@) with its constructor, raw
--   approximation and iteration count.
-- * @check_is_leader@ runs the 'ConsensusProtocol' method 'checkIsLeader' of
--   @Praos StandardCrypto@ (ouroboros-consensus 5.5.0.0,
--   @ouroboros-consensus-protocol/.../Protocol/Praos.hs:408-430@, which calls
--   'meetsLeaderThreshold' :541-561). The config and ticked state carry the
--   given active slot coefficient, epoch nonce and pool distribution; every
--   other field is one 'checkIsLeader' never reads. The answer also reports
--   'mkInputVRF', the certified VRF output and proof ('evalCertified') and
--   'vrfLeaderValue' (cardano-protocol @Praos/VRF.hs:64-118@).
module LedgerOracle.Leader (
  leaderValueOp,
  checkIsLeaderOp,
) where

import Cardano.Binary.FixedSizeCodec (FixedSizeCodec (rawDecodeFixedSized, rawEncodeFixedSized))
import Cardano.Crypto.DSIGN (DSIGNAlgorithm (VerKeyDSIGN), Ed25519DSIGN)
import qualified Cardano.Crypto.Hash as Hash
import Cardano.Crypto.Util (SignableRepresentation (getSignableRepresentation))
import Cardano.Crypto.VRF (
  CertifiedVRF (..),
  VRFAlgorithm (SignKeyVRF),
  evalCertified,
  getOutputVRFBytes,
 )
import Cardano.Crypto.VRF.Praos (PraosVRF)
import Cardano.Ledger.BaseTypes (
  ActiveSlotCoeff,
  FixedPoint,
  Nonce (..),
  PositiveUnitInterval,
  ProtVer (..),
  activeSlotLog,
  activeSlotVal,
  boundRational,
  mkActiveSlotCoeff,
  natVersion,
  nonZero,
  unsafeNonZero,
 )
import Cardano.Ledger.Coin (Coin (..), CompactForm (CompactCoin))
import Cardano.Ledger.Hashes (VRFVerKeyHash (..))
import Cardano.Ledger.Keys (KeyHash (..), VKey (..), hashKey)
import Cardano.Ledger.NonIntegral (CompareResult (..), taylorExpCmp)
import Cardano.Ledger.State (IndividualPoolStake (..), PoolDistr (..))
import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Protocol.Praos.VRF (mkInputVRF, vrfLeaderValue)
import Cardano.Protocol.TPraos.BlockHeader (
  BoundedNatural (..),
  assertBoundedNatural,
  checkLeaderNatValue,
 )
import Cardano.Slotting.EpochInfo (fixedEpochInfo)
import Cardano.Slotting.Slot (EpochSize (..), SlotNo (..), WithOrigin (..))
import Cardano.Slotting.Time (mkSlotLength)
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import Data.Fixed (Fixed (MkFixed))
import qualified Data.Map.Strict as Map
import Data.Maybe.Strict (StrictMaybe (SNothing))
import Data.Proxy (Proxy (..))
import Data.Ratio ((%))
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Numeric.Natural (Natural)
import Ouroboros.Consensus.Config.SecurityParam (SecurityParam (..))
import Ouroboros.Consensus.Protocol.Abstract (ConsensusProtocol (checkIsLeader))
import Ouroboros.Consensus.Protocol.Praos (
  ConsensusConfig (PraosConfig),
  Praos,
  PraosIsLeader (..),
  PraosParams (..),
  PraosState (..),
  Ticked (TickedPraosState),
 )
import Ouroboros.Consensus.Protocol.Praos.Common (
  MaxMajorProtVer (..),
  PraosCanBeLeader (..),
  PraosCredentialsSource (PraosCredentialsAgent),
 )
import Ouroboros.Consensus.Protocol.Praos.Views (PraosLedgerView (..))

-- | @{"cert_nat", "cert_nat_max", "sigma": [n, d], "f": [n, d]}@.
leaderValueOp :: A.Value -> Either Text A.Value
leaderValueOp = parsed $ \o -> do
  certNat <- o .: "cert_nat" :: A.Parser Natural
  certNatMax <- o .: "cert_nat_max" :: A.Parser Natural
  sigma <- rational =<< o .: "sigma"
  f <- activeSlotCoeff =<< o .: "f"
  if certNat > certNatMax
    then fail "cert_nat is greater than cert_nat_max"
    else pure (leaderValueAnswer (assertBoundedNatural certNatMax certNat) sigma f)

leaderValueAnswer :: BoundedNatural -> Rational -> ActiveSlotCoeff -> A.Value
leaderValueAnswer bn sigma f =
  A.object
    [ "ok" .= True
    , "leader" .= checkLeaderNatValue bn sigma f
    , "f_is_one" .= (activeSlotVal f == maxBound)
    , "active_slot_log" .= raw c
    , "recip_q" .= raw recipQ
    , "x" .= raw x
    , "taylor" .= case taylorExpCmp 3 recipQ x of
        ABOVE a n -> cmpJson "ABOVE" (Just a) n
        BELOW a n -> cmpJson "BELOW" (Just a) n
        MaxReached n -> cmpJson "MaxReached" Nothing n
    ]
 where
  -- The where clause of checkLeaderNatValue (BlockHeader.hs:394-406), with
  -- the same library functions.
  c, recipQ, x :: FixedPoint
  c = activeSlotLog f
  certNatMax = bvMaxValue bn
  certNat = bvValue bn
  recipQ =
    if certNatMax == certNat
      then fromIntegral certNatMax
      else fromRational (toInteger certNatMax % toInteger (certNatMax - certNat))
  x = -fromRational sigma * c
  cmpJson :: Text -> Maybe FixedPoint -> Int -> A.Value
  cmpJson k a n = A.object ["result" .= k, "approx" .= fmap raw a, "iterations" .= n]

-- | @{"vrf_sign_key": hex64, "cold_vk": hex32, "slot", "epoch_nonce": hex32 | null,
-- "f": [n, d], "pool_distr": [[pool_hash, [n, d], vrf_hash], ...],
-- "total_active_stake"}@.
checkIsLeaderOp :: A.Value -> Either Text A.Value
checkIsLeaderOp = parsed $ \o -> do
  skBytes <- hexField o "vrf_sign_key"
  sk <- rawDecodeFixedSized skBytes :: A.Parser (SignKeyVRF PraosVRF)
  vkBytes <- hexField o "cold_vk"
  coldVk <- VKey <$> (rawDecodeFixedSized vkBytes :: A.Parser (VerKeyDSIGN Ed25519DSIGN))
  slot <- SlotNo <$> o .: "slot"
  eta0 <-
    o .:? "epoch_nonce" >>= \case
      Nothing -> pure NeutralNonce
      Just h -> hashFrom "epoch_nonce" h >>= pure . Nonce
  f <- activeSlotCoeff =<< o .: "f"
  entries <- o .: "pool_distr" :: A.Parser [(Text, A.Value, Text)]
  pools <- traverse poolEntry entries
  total <- o .: "total_active_stake" :: A.Parser Integer
  totalNZ <- maybe (fail "total_active_stake must be positive") pure (nonZero (Coin total))
  let params =
        PraosParams
          { praosSlotsPerKESPeriod = 129600
          , praosLeaderF = f
          , praosSecurityParam = SecurityParam (unsafeNonZero 2160)
          , praosMaxKESEvo = 62
          , praosMaxMajorPV = MaxMajorProtVer (natVersion @11)
          , praosRandomnessStabilisationWindow = 0
          }
      cfg :: ConsensusConfig (Praos StandardCrypto)
      cfg = PraosConfig params (fixedEpochInfo (EpochSize 86400) (mkSlotLength 1))
      st =
        PraosState
          { praosStateLastSlot = Origin
          , praosStateOCertCounters = Map.empty
          , praosStateEvolvingNonce = NeutralNonce
          , praosStateCandidateNonce = NeutralNonce
          , praosStateEpochNonce = eta0
          , praosStatePreviousEpochNonce = NeutralNonce
          , praosStateLabNonce = NeutralNonce
          , praosStateLastEpochBlockNonce = NeutralNonce
          }
      lv =
        PraosLedgerView
          { plvPoolDistr = PoolDistr (Map.fromList pools) totalNZ
          , plvMaxHeaderSize = 1100
          , plvMaxBodySize = 90112
          , plvProtocolVersion = ProtVer (natVersion @10) 0
          }
      canBeLeader =
        PraosCanBeLeader
          { praosCanBeLeaderColdVerKey = coldVk
          , praosCanBeLeaderSignKeyVRF = sk
          , praosCanBeLeaderCredentialsSource = PraosCredentialsAgent "/nonexistent"
          }
      verdict = checkIsLeader cfg canBeLeader slot (TickedPraosState st lv)
      input = mkInputVRF slot eta0
      rho = evalCertified () input sk
  pure $
    A.object
      [ "ok" .= True
      , "is_leader" .= maybe False (const True) verdict
      , "is_leader_vrf_res"
          .= fmap (\(PraosIsLeader r) -> [hex (getOutputVRFBytes (certifiedOutput r)), hex (rawEncodeFixedSized (certifiedProof r))]) verdict
      , "input_vrf" .= hex (getSignableRepresentation input)
      , "vrf_output" .= hex (getOutputVRFBytes (certifiedOutput rho))
      , "vrf_proof" .= hex (rawEncodeFixedSized (certifiedProof rho))
      , "leader_value" .= bvValue (vrfLeaderValue (Proxy @StandardCrypto) rho)
      , "cold_key_hash" .= hex (Hash.hashToBytes (unKeyHash (hashKey coldVk)))
      ]
 where
  poolEntry (poolHex, stakeV, vrfHex) = do
    pool <- hashFrom "pool hash" poolHex
    stake <- rational stakeV
    vrf <- hashFrom "vrf hash" vrfHex
    pure
      ( KeyHash pool
      , IndividualPoolStake
          { individualPoolStake = stake
          , individualTotalPoolStake = CompactCoin 1
          , individualPoolStakeVrf = VRFVerKeyHash vrf
          , individualPoolStakeBls = SNothing
          }
      )

parsed :: (A.Object -> A.Parser A.Value) -> A.Value -> Either Text A.Value
parsed p v = either (Left . T.pack) Right (A.parseEither (A.withObject "request" p) v)

rational :: A.Value -> A.Parser Rational
rational v = do
  (n, d) <- A.parseJSON v :: A.Parser (Integer, Integer)
  if d <= 0 then fail "rational denominator must be positive" else pure (n % d)

activeSlotCoeff :: A.Value -> A.Parser ActiveSlotCoeff
activeSlotCoeff v = do
  r <- rational v
  maybe (fail "f is not a PositiveUnitInterval") (pure . mkActiveSlotCoeff) (boundRational r :: Maybe PositiveUnitInterval)

hexField :: A.Object -> A.Key -> A.Parser BS.ByteString
hexField o k = o .: k >>= unhex (show k)

unhex :: String -> Text -> A.Parser BS.ByteString
unhex what t = either (fail . ((what <> " is not hex: ") <>)) pure (B16.decode (TE.encodeUtf8 t))

hashFrom :: Hash.HashAlgorithm h => String -> Text -> A.Parser (Hash.Hash h a)
hashFrom what t = unhex what t >>= maybe (fail (what <> " has the wrong length")) pure . Hash.hashFromBytes

raw :: FixedPoint -> Integer
raw (MkFixed i) = i

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
