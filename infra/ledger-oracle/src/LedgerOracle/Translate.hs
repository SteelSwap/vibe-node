{-# LANGUAGE DataKinds #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The era-translation endpoints (plan module m7.3.15): @translate_era@
-- and @translate_chain_dep_state@.
--
-- Both run the Cardano 'CanHardFork' instance's own 'hardForkEraTranslation'
-- (ouroboros-consensus-cardano 11.2.4,
-- @Ouroboros/Consensus/Cardano/CanHardFork.hs:139-174@) for the boundary
-- out of the state's current era, with the configs of both eras exactly as
-- the HFC builds them:
--
-- * @translate_era@: 'InPairs.requiringBoth' of the completed ledger
--   configs ('completeLedgerConfig''' of 'epochInfoLedger'), as
--   'extendToSlot''s @translateLS@ does
--   (@HardFork/Combinator/State.hs:327-330@), then 'translateLedgerStateWith'
--   at the given epoch of the 'forgetLedgerTables' state (State.hs:304-310).
--   Through the ledger's 'translateEra' this is
--   @Cardano.Ledger.{Allegra,Mary,Alonzo,Babbage,Conway}.Translation@.
-- * @translate_chain_dep_state@: 'InPairs.requiringBoth' of the completed
--   consensus configs, as 'translateConsensus' does
--   (@HardFork/Combinator/Protocol.hs:426-436@), then 'translateWith'.
--
-- The input is the disk encoding of the hard-fork value (what the golden
-- files @ouroboros-consensus-cardano/golden/cardano/disk/LedgerState_<Era>@
-- and @ChainDepState_<Era>@ hold), decoded with the node configuration's
-- codec config. First built in the wave-E3 image (README, "Pinned image").
module LedgerOracle.Translate (
  translateOps,
  translateOp,
) where

import Cardano.Ledger.Binary (serialize')
import Cardano.Ledger.Core (eraProtVerLow)
import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Slotting.EpochInfo (fixedEpochInfo)
import Cardano.Slotting.Slot (EpochNo (..), EpochSize (..))
import qualified Cardano.Tools.DBAnalyser.Block.Cardano as DBA
import Cardano.Tools.DBAnalyser.HasAnalysis (mkProtocolInfo)
import Codec.CBOR.Decoding (Decoder)
import qualified Codec.CBOR.Read as CBOR
import qualified Codec.CBOR.Write as CBOR
import Codec.Serialise (Serialise, serialise)
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy as BSL
import qualified Data.Map.Strict as Map
import Data.SOP.Functors (Flip (..))
import qualified Data.SOP.InPairs as InPairs
import Data.SOP.InPairs (InPairs (..))
import Data.SOP.Strict (NS (..), hcmap)
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word64)
import Ouroboros.Consensus.Block (BlockProtocol)
import Ouroboros.Consensus.BlockchainTime (slotLengthFromSec)
import Ouroboros.Consensus.Cardano.Block (CardanoBlock, CardanoEras)
import Ouroboros.Consensus.Config (TopLevelConfig, configCodec, configConsensus, configLedger)
import Ouroboros.Consensus.HardFork.Combinator (
  CanHardFork (hardForkEraTranslation),
  ConsensusConfig (HardForkConsensusConfig, hardForkConsensusConfigPerEra),
  HardForkLedgerConfig (..),
  LedgerState (HardForkLedgerState),
  PerEraConsensusConfig (..),
  PerEraLedgerConfig (..),
  proxySingle,
 )
import Ouroboros.Consensus.HardFork.Combinator.Basics (
  completeConsensusConfig'',
  completeLedgerConfig'',
 )
import Ouroboros.Consensus.HardFork.Combinator.Protocol (HardForkChainDepState)
import qualified Ouroboros.Consensus.HardFork.Combinator.State as State
import Ouroboros.Consensus.HardFork.Combinator.State.Types (
  Translate (..),
  TranslateLedgerState (..),
 )
import Ouroboros.Consensus.HardFork.Combinator.Translation (EraTranslation (..))
import Ouroboros.Consensus.Ledger.Tables (
  DiffMK (..),
  EmptyMK,
  LedgerTables (..),
  projectLedgerTables,
 )
import Ouroboros.Consensus.Ledger.Tables.Diff (Delta (..), Diff (..))
import Ouroboros.Consensus.Ledger.Tables.Utils (forgetLedgerTables)
import Ouroboros.Consensus.Node.ProtocolInfo (ProtocolInfo (..))
import Ouroboros.Consensus.Protocol.Abstract (ChainDepState)
import Ouroboros.Consensus.Shelley.Eras (ShelleyBasedEra)
import Ouroboros.Consensus.Shelley.Ledger (
  LedgerState (..),
  ShelleyBlock,
  ShelleyCompatible,
  encodeShelleyLedgerState,
 )
import Ouroboros.Consensus.Storage.Serialisation (DecodeDisk (decodeDisk))
import Ouroboros.Consensus.TypeFamilyWrappers (WrapChainDepState (..))

type Blk = CardanoBlock StandardCrypto

-- | The ops this module answers.
translateOps :: [Text]
translateOps = ["translate_era", "translate_chain_dep_state"]

-- | @{"op", "config": CONFIG, "cbor": HEX, "epoch": N}@.
translateOp :: Text -> A.Value -> IO (Either Text A.Value)
translateOp op val = case A.parseEither parseReq val of
  Left err -> pure (Left (T.pack err))
  Right (configPath, cbor, epoch) -> do
    pInfo <- mkProtocolInfo (DBA.CardanoBlockArgs configPath Nothing)
    let top = pInfoConfig pInfo
    pure $ case op of
      "translate_era" -> translateEraOp top cbor (EpochNo epoch)
      "translate_chain_dep_state" -> translateChainDepOp top cbor (EpochNo epoch)
      other -> Left ("unknown op: " <> other)

parseReq :: A.Value -> A.Parser (FilePath, BS.ByteString, Word64)
parseReq = A.withObject "translate request" $ \o -> do
  configPath <- o .: "config"
  cborHex <- o .: "cbor"
  cbor <- either (fail . ("cbor is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip cborHex)))
  epoch <- o .: "epoch"
  pure (configPath, cbor, epoch)

decodeWith :: (forall s. Decoder s a) -> BS.ByteString -> Either Text a
decodeWith dec bs = case CBOR.deserialiseFromBytes dec (BSL.fromStrict bs) of
  Left err -> Left ("decode: " <> T.pack (show err))
  Right (rest, a)
    | BSL.null rest -> Right a
    | otherwise -> Left ("decode: " <> T.pack (show (BSL.length rest)) <> " trailing bytes")

{-------------------------------------------------------------------------------
  translate_era
-------------------------------------------------------------------------------}

-- | Answer @{ok, from_era, to_era, ledger_state_cbor, nes_cbor, diff_inserts,
-- diff_deletes}@: @ledger_state_cbor@ is 'encodeShelleyLedgerState' of the
-- translated per-era state with its tables forgotten (the bytes vibe's
-- @encode_shelley_ledger_state@ writes), @nes_cbor@ the 'NewEpochState' at
-- the new era's 'eraProtVerLow', and the diff counts are the translation's
-- own UTxO table diff (Byron→Shelley inserts, Shelley→Allegra deletes the
-- AVVM outputs; every other boundary is empty).
translateEraOp :: TopLevelConfig Blk -> BS.ByteString -> EpochNo -> Either Text A.Value
translateEraOp top cbor epoch = do
  HardForkLedgerState hst <- decodeWith (decodeDisk @Blk @(LedgerState Blk EmptyMK) (configCodec top)) cbor
  let lcfg@HardForkLedgerConfig{hardForkLedgerConfigPerEra = PerEraLedgerConfig pcfgs} = configLedger top
      ei = State.epochInfoLedger lcfg hst
      cfgs = hcmap proxySingle (completeLedgerConfig'' ei) pcfgs
      pairs = InPairs.requiringBoth cfgs (translateLedgerState hardForkEraTranslation)
  fields <- translateAt epoch pairs (State.tip hst)
  pure (A.object (("ok" .= True) : fields))

translateAt ::
  EpochNo ->
  InPairs TranslateLedgerState (CardanoEras StandardCrypto) ->
  NS (Flip LedgerState EmptyMK) (CardanoEras StandardCrypto) ->
  Either Text [A.Pair]
translateAt e (PCons p0 (PCons p1 (PCons p2 (PCons p3 (PCons p4 (PCons p5 (PCons p6 PNil))))))) = \case
  Z (Flip s) -> out "byron" "shelley" (translateLedgerStateWith p0 e s)
  S (Z (Flip s)) -> out "shelley" "allegra" (translateLedgerStateWith p1 e s)
  S (S (Z (Flip s))) -> out "allegra" "mary" (translateLedgerStateWith p2 e s)
  S (S (S (Z (Flip s)))) -> out "mary" "alonzo" (translateLedgerStateWith p3 e s)
  S (S (S (S (Z (Flip s))))) -> out "alonzo" "babbage" (translateLedgerStateWith p4 e s)
  S (S (S (S (S (Z (Flip s)))))) -> out "babbage" "conway" (translateLedgerStateWith p5 e s)
  S (S (S (S (S (S (Z (Flip s))))))) -> out "conway" "dijkstra" (translateLedgerStateWith p6 e s)
  S (S (S (S (S (S (S (Z _))))))) -> Left "translate_era: Dijkstra is the last era"
 where
  out ::
    forall proto era.
    (ShelleyCompatible proto era, ShelleyBasedEra era) =>
    Text ->
    Text ->
    LedgerState (ShelleyBlock proto era) DiffMK ->
    Either Text [A.Pair]
  out from to st =
    let LedgerTables (DiffMK (Diff d)) = projectLedgerTables st
        (ins, dels) = Map.partition isInsert d
     in Right
          [ "from_era" .= from
          , "to_era" .= to
          , "ledger_state_cbor" .= hex (CBOR.toStrictByteString (encodeShelleyLedgerState (forgetLedgerTables st)))
          , "nes_cbor" .= hex (serialize' (eraProtVerLow @era) (shelleyLedgerState st))
          , "diff_inserts" .= Map.size ins
          , "diff_deletes" .= Map.size dels
          ]
  isInsert = \case
    Insert _ -> True
    Delete -> False

{-------------------------------------------------------------------------------
  translate_chain_dep_state
-------------------------------------------------------------------------------}

-- | Answer @{ok, from_era, to_era, chain_dep_state_cbor}@: the translated
-- per-era 'ChainDepState' in its own 'Serialise' encoding (TPraosState or
-- PraosState; the bytes inside the disk telescope).
translateChainDepOp :: TopLevelConfig Blk -> BS.ByteString -> EpochNo -> Either Text A.Value
translateChainDepOp top cbor epoch = do
  cds <- decodeWith (decodeDisk @Blk @(HardForkChainDepState (CardanoEras StandardCrypto)) (configCodec top)) cbor
  let HardForkConsensusConfig{hardForkConsensusConfigPerEra = PerEraConsensusConfig pcfgs} = configConsensus top
      -- 'completeConsensusConfig' puts the epoch info into the TPraos and
      -- Praos configs; no chain-dep translation reads it
      -- (CanHardFork.hs:388-417, ShelleyHFC.hs:272-287, Praos.hs:760-789),
      -- so a fixed one stands in for the summary 'translateConsensus' gets.
      ei = fixedEpochInfo (EpochSize 1) (slotLengthFromSec 1)
      cfgs = hcmap proxySingle (completeConsensusConfig'' ei) pcfgs
      pairs = InPairs.requiringBoth cfgs (translateChainDepState hardForkEraTranslation)
  fields <- chainDepAt epoch pairs (State.tip cds)
  pure (A.object (("ok" .= True) : fields))

chainDepAt ::
  EpochNo ->
  InPairs (Translate WrapChainDepState) (CardanoEras StandardCrypto) ->
  NS WrapChainDepState (CardanoEras StandardCrypto) ->
  Either Text [A.Pair]
chainDepAt e (PCons p0 (PCons p1 (PCons p2 (PCons p3 (PCons p4 (PCons p5 (PCons p6 PNil))))))) = \case
  Z s -> out "byron" "shelley" (translateWith p0 e s)
  S (Z s) -> out "shelley" "allegra" (translateWith p1 e s)
  S (S (Z s)) -> out "allegra" "mary" (translateWith p2 e s)
  S (S (S (Z s))) -> out "mary" "alonzo" (translateWith p3 e s)
  S (S (S (S (Z s)))) -> out "alonzo" "babbage" (translateWith p4 e s)
  S (S (S (S (S (Z s))))) -> out "babbage" "conway" (translateWith p5 e s)
  S (S (S (S (S (S (Z s)))))) -> out "conway" "dijkstra" (translateWith p6 e s)
  S (S (S (S (S (S (S (Z _))))))) -> Left "translate_chain_dep_state: Dijkstra is the last era"
 where
  out ::
    forall blk.
    Serialise (ChainDepState (BlockProtocol blk)) =>
    Text ->
    Text ->
    WrapChainDepState blk ->
    Either Text [A.Pair]
  out from to s =
    Right
      [ "from_era" .= from
      , "to_era" .= to
      , "chain_dep_state_cbor" .= hex (BSL.toStrict (serialise (unwrapChainDepState s)))
      ]

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
