{-# LANGUAGE DataKinds #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeFamilies #-}
{-# OPTIONS_GHC -Wno-orphans #-}

-- | @genesis-traces config@ (T9): what cardano-node 11.2.4 makes of the
-- Genesis keys of a legacy (flat) configuration file.
--
-- * @FromJSON GenesisConfigFlags@ below is cardano-node 11.2.4's own instance,
--   copied verbatim from @cardano-node/src/Cardano/Node/Orphans.hs:49-59@
--   (cardano-node is not on CHaP, so the exporter cannot link it; the offline
--   test checks the copy against vendor/cardano-node at 20629111).
-- * 'pomGenesis' repeats the three steps of @POM.hs@ that touch these keys:
--   the parse (@pncConsensusMode <- Last <$> v .:? "ConsensusMode"@, :398;
--   @pncGenesisConfigFlags <- Last <$> v .:? "LowLevelGenesisOptions"@,
--   :410), the defaults that the parsed 'Last' values override
--   (@defaultConsensusMode@, :835; @defaultGenesisConfigFlags@, :839) and
--   @makeNodeConfiguration@ (@PraosMode -> Nothing@, @GenesisMode -> Just
--   flags@, then @mkGenesisConfig@, :957-963).
-- * 'mkGenesisConfig' is the library's (ouroboros-consensus-diffusion,
--   @Ouroboros/Consensus/Node/Genesis.hs:108-190@), linked.
--
-- The envelope dialect (cardano-config via CardanoConfigAdapter.hs) is not
-- here: cardano-config is not vendored, and Q7 settles its defaults with the
-- 11.2.4 binary's start-up trace instead (docs/development/genesis-mode.md).
module GenesisTraces.Config (runConfig) where

import Cardano.Network.ConsensusMode (ConsensusMode (..), defaultConsensusMode)
import qualified Data.Aeson as A
import Data.Aeson ((.!=), (.:), (.:?), (.=))
import qualified Data.Aeson.Types as A
import Data.Maybe (fromMaybe)
import Data.Time.Clock (DiffTime)
import GHC.Generics (Generic (..), K1 (..), M1 (..))
import GenesisTraces.Common
import Ouroboros.Consensus.Block (SlotNo (..))
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client
  ( CSJConfig (..)
  , CSJEnabledConfig (..)
  , ChainSyncLoPBucketConfig (..)
  , ChainSyncLoPBucketEnabledConfig (..)
  )
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client.HistoricityCheck
  ( HistoricityCutoff (..)
  )
import Ouroboros.Consensus.Node.Genesis
  ( GenesisConfig (..)
  , GenesisConfigFlags (..)
  , LoEAndGDDConfig (..)
  , defaultGenesisConfigFlags
  , mkGenesisConfig
  )
import Ouroboros.Network.BlockFetch (GenesisBlockFetchConfiguration (..))

-- | cardano-node 11.2.4, @Cardano/Node/Orphans.hs:49-59@, verbatim.
instance A.FromJSON GenesisConfigFlags where
  parseJSON = A.withObject "GenesisConfigFlags" $ \v ->
    GenesisConfigFlags
      <$> v .:? "EnableCSJ"       .!= True
      <*> v .:? "EnableLoEAndGDD" .!= True
      <*> v .:? "EnableLoP"       .!= True
      <*> v .:? "BlockFetchGracePeriod"
      <*> v .:? "BucketCapacity"
      <*> v .:? "BucketRate"
      <*> v .:? "CSJJumpSize"
      <*> v .:? "GDDRateLimit"

data ConfigCase = ConfigCase
  { ccId :: Int
  , ccConfig :: A.Value
  }

parseCase :: A.Value -> A.Parser ConfigCase
parseCase = A.withObject "config case" $ \o -> ConfigCase <$> o .: "id" <*> o .: "config"

-- | POM.hs:398/:410 (parse), :835/:839 (defaults), :957-963.
pomGenesis :: A.Value -> A.Parser (ConsensusMode, Maybe GenesisConfigFlags)
pomGenesis = A.withObject "NodeConfiguration" $ \v -> do
  mMode <- v .:? "ConsensusMode"
  mFlags <- v .:? "LowLevelGenesisOptions"
  let mode = fromMaybe defaultConsensusMode mMode
      flags = fromMaybe defaultGenesisConfigFlags mFlags
  pure
    ( mode
    , case mode of
        PraosMode -> Nothing
        GenesisMode -> Just flags
    )

-- | The rate limit inside the (not exported) @LoEAndGDDParams@ newtype,
-- through its derived 'Generic' instance (Genesis.hs:192-198).
gddRateLimit ::
  (Generic p, Rep p ~ M1 d dm (M1 c cm (M1 s sm (K1 r DiffTime)))) =>
  p ->
  DiffTime
gddRateLimit = unK1 . unM1 . unM1 . unM1 . from

modeJ :: ConsensusMode -> A.Value
modeJ = \case
  PraosMode -> "PraosMode"
  GenesisMode -> "GenesisMode"

flagsJ :: GenesisConfigFlags -> A.Value
flagsJ f =
  A.object
    [ "enable_csj" .= gcfEnableCSJ f
    , "enable_loe_and_gdd" .= gcfEnableLoEAndGDD f
    , "enable_lop" .= gcfEnableLoP f
    , "block_fetch_grace_period" .= fmap picos (gcfBlockFetchGracePeriod f)
    , "bucket_capacity" .= gcfBucketCapacity f
    , "bucket_rate" .= gcfBucketRate f
    , "csj_jump_size" .= fmap unSlotNo (gcfCSJJumpSize f)
    , "gdd_rate_limit" .= fmap picos (gcfGDDRateLimit f)
    ]

genesisConfigJ :: GenesisConfig -> A.Value
genesisConfigJ gc =
  A.object
    [ "block_fetch_grace_period" .= picos (gbfcGracePeriod (gcBlockFetchConfig gc))
    , "lop" .= case gcChainSyncLoPBucketConfig gc of
        ChainSyncLoPBucketDisabled -> A.Null
        ChainSyncLoPBucketEnabled c ->
          A.object ["capacity" .= csbcCapacity c, "rate" .= ratJ (csbcRate c)]
    , "csj" .= case gcCSJConfig gc of
        CSJDisabled -> A.Null
        CSJEnabled c -> A.object ["jump_size" .= unSlotNo (csjcJumpSize c)]
    , "loe_and_gdd" .= case gcLoEAndGDDConfig gc of
        LoEAndGDDDisabled -> A.Null
        LoEAndGDDEnabled p -> A.object ["gdd_rate_limit" .= picos (gddRateLimit p)]
    , "historicity_cutoff" .= fmap (nominalPicos . getHistoricityCutoff) (gcHistoricityCutoff gc)
    , "show" .= show gc
    ]

runCase :: ConfigCase -> IO A.Value
runCase c = pure $ case A.parseEither pomGenesis (ccConfig c) of
  Left err -> A.object ["id" .= ccId c, "error" .= err]
  Right (mode, mFlags) ->
    A.object
      [ "id" .= ccId c
      , "consensus_mode" .= modeJ mode
      , "flags" .= fmap flagsJ mFlags
      , "genesis_config" .= genesisConfigJ (mkGenesisConfig mFlags)
      ]

-- | @genesis-traces config@: one case per stdin line,
-- @{"id": n, "config": <a configuration file's top-level object>}@.
runConfig :: IO ()
runConfig = forEachInputLine parseCase runCase
