{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE RecordWildCards #-}
{-# LANGUAGE OverloadedStrings #-}

-- | @genesis-traces outbound-state@ (T1(d)): the trusted-state rule of
-- cardano-diffusion 1.4.1.0 (@Cardano/Network/PeerSelection/Governor/Types.hs@,
-- linked):
--
-- * 'readAssociationMode' (Types.hs:184-207): 'LocalRootsOnly' or
--   'Unrestricted' from the ledger-peers setting, peer sharing and the
--   bootstrap peers;
-- * 'outboundConnectionsState' (:59-121): 'TrustedStateWithExternalPeers' or
--   'UntrustedState', the value the GSM's Honest Availability Assumption
--   reads in Genesis mode.
--
-- The peer-selection state is 'emptyPeerSelectionState' (ouroboros-network
-- @PeerSelection/Governor/Types.hs:1132@) with the Cardano extra state
-- 'Cardano.empty' (@Governor/PeerSelectionState.hs:64-73@), the case's
-- bootstrap flag and local roots ('LocalRootPeers.fromGroups', which applies
-- its own structure invariant). The view is 'peerSelectionStateToView' of
-- that state with the four fields 'outboundConnectionsState' reads replaced
-- by the case's sets: established peers, active big ledger peers (only the
-- count is read), established and active bootstrap peers. Peers are integers.
module GenesisTraces.Outbound (runOutbound) where

import Cardano.Network.ConsensusMode (ConsensusMode (..))
import Cardano.Network.PeerSelection.Bootstrap (UseBootstrapPeers (..))
import qualified Cardano.Network.PeerSelection.ExtraRootPeers as Cardano
import Cardano.Network.PeerSelection.Governor.PeerSelectionState (ExtraState (..), NumberOfBigLedgerPeers (..))
import qualified Cardano.Network.PeerSelection.Governor.PeerSelectionState as CardanoState
import Cardano.Network.PeerSelection.Governor.Types (empty, outboundConnectionsState, readAssociationMode)
import Cardano.Network.PeerSelection.PeerTrustable (PeerTrustable (..))
import qualified Cardano.Network.PeerSelection.State.LocalRootPeers as CardanoLocalRoots
import Control.Concurrent.Class.MonadSTM (atomically)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.Map.Strict as Map
import qualified Data.Set as Set
import GenesisTraces.Common
import Ouroboros.Network.ConnectionManager.Types (Provenance (..))
import Ouroboros.Network.DiffusionMode (DiffusionMode (..))
import Ouroboros.Network.PeerSelection.Governor.Types
  ( PeerSelectionState (..)
  , PeerSelectionView (..)
  , emptyPeerSelectionState
  , peerSelectionStateToView
  )
import Ouroboros.Network.PeerSelection.LedgerPeers.Type (AfterSlot (..), UseLedgerPeers (..))
import Ouroboros.Network.PeerSelection.PeerAdvertise (PeerAdvertise (..))
import Ouroboros.Network.PeerSelection.PeerSharing (PeerSharing (..))
import Ouroboros.Network.PeerSelection.RelayAccessPoint (RelayAccessPoint (..))
import Ouroboros.Network.PeerSelection.State.LocalRootPeers
  ( HotValency (..)
  , LocalRootConfig (..)
  , WarmValency (..)
  )
import qualified Ouroboros.Network.PeerSelection.State.LocalRootPeers as LocalRootPeers
import System.Random (mkStdGen)

data Group = Group Int Int [(Int, Bool)]

data OutboundCase = OutboundCase
  { oId :: Int
  , oUseLedgerPeers :: Bool
  , oPeerSharing :: Bool
  , oBootstrap :: Maybe Int
  , oMode :: ConsensusMode
  , oMinBig :: Int
  , oGroups :: [Group]
  , oEstablished :: [Int]
  , oActiveBig :: Int
  , oEstablishedBootstrap :: [Int]
  , oActiveBootstrap :: [Int]
  }

parseMode :: A.Value -> A.Parser ConsensusMode
parseMode = A.withText "consensus mode" $ \t -> case t of
  "PraosMode" -> pure PraosMode
  "GenesisMode" -> pure GenesisMode
  _ -> fail "PraosMode or GenesisMode"

parseGroup :: A.Value -> A.Parser Group
parseGroup = A.withObject "local root group" $ \o ->
  Group
    <$> o .: "hot"
    <*> o .: "warm"
    <*> (o .: "peers" >>= mapM (A.withObject "local root" $ \p -> (,) <$> p .: "addr" <*> p .: "trustable"))

parseCase :: A.Value -> A.Parser OutboundCase
parseCase = A.withObject "outbound case" $ \o ->
  OutboundCase
    <$> o .: "id"
    <*> o .: "use_ledger_peers"
    <*> o .: "peer_sharing"
    <*> o .: "bootstrap_peers"
    <*> (o .: "consensus_mode" >>= parseMode)
    <*> o .: "min_big_ledger_peers"
    <*> (o .: "local_roots" >>= mapM parseGroup)
    <*> o .: "established"
    <*> o .: "active_big_ledger"
    <*> o .: "established_bootstrap"
    <*> o .: "active_bootstrap"

sized :: [Int] -> (Set.Set Int, Int)
sized xs = let s = Set.fromList xs in (s, Set.size s)

runCase :: OutboundCase -> IO A.Value
runCase OutboundCase{..} = do
  let useLedger = if oUseLedgerPeers then UseLedgerPeers Always else DontUseLedgerPeers
      sharing = if oPeerSharing then PeerSharingEnabled else PeerSharingDisabled
      -- Only whether the list is empty matters to these functions
      -- (Types.hs:203-206 and requiresBootstrapPeers is not called here).
      bootstrap = case oBootstrap of
        Nothing -> DontUseBootstrapPeers
        Just n -> UseBootstrapPeers [RelayAccessDomain "bootstrap.invalid" (fromIntegral (3000 + i)) | i <- [1 .. n]]
      extra = (CardanoState.empty oMode (NumberOfBigLedgerPeers oMinBig)){bootstrapPeersFlag = bootstrap}
      localRoots =
        LocalRootPeers.fromGroups
          [ ( HotValency h
            , WarmValency w
            , Map.fromList
                [ ( a
                  , LocalRootConfig
                      { peerAdvertise = DoNotAdvertisePeer
                      , diffusionMode = InitiatorAndResponderDiffusionMode
                      , localProvenance = Outbound
                      , extraLocalRootFlags = if t then IsTrustable else IsNotTrustable
                      }
                  )
                | (a, t) <- ps
                ]
            )
          | Group h w ps <- oGroups
          ]
      st0 = emptyPeerSelectionState (mkStdGen 0) extra Cardano.empty
      st = st0{localRootPeers = localRoots} :: PeerSelectionState ExtraState PeerTrustable (Cardano.ExtraPeers Int) Int ()
      view0 = peerSelectionStateToView st
      view =
        view0
          { viewEstablishedPeers = sized oEstablished
          , viewActiveBigLedgerPeers = sized [1000000 .. 1000000 + oActiveBig - 1]
          , viewExtraViews =
              empty
                { Cardano.viewEstablishedBootstrapPeers = sized oEstablishedBootstrap
                , Cardano.viewActiveBootstrapPeers = sized oActiveBootstrap
                }
          }
  mode <- atomically (readAssociationMode (pure useLedger) sharing bootstrap)
  pure $
    A.object
      [ "id" .= oId
      , "association_mode" .= show mode
      , "outbound_state" .= show (outboundConnectionsState mode view st)
      , "trustable_local_roots" .= Set.toList (CardanoLocalRoots.trustableKeysSet localRoots)
      , "local_roots_kept" .= Set.toList (LocalRootPeers.keysSet localRoots)
      ]

-- | @outbound-state@: cases from stdin.
runOutbound :: IO ()
runOutbound = forEachInputLine parseCase runCase
