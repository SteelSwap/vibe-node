{-# LANGUAGE DataKinds #-}
{-# LANGUAGE DerivingVia #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE FlexibleInstances #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE StandaloneDeriving #-}
{-# LANGUAGE TypeFamilies #-}
{-# OPTIONS_GHC -Wno-orphans #-}

-- | @genesis-traces fetch-genesis@ (T8): the Genesis block-fetch decision of
-- ouroboros-network 2.1.1.0, 'fetchDecisionsGenesisM'
-- (@Ouroboros/Network/BlockFetch/Decision/Genesis.hs:162@ on, linked), run
-- in IOSim (it reads the monotonic clock) on one decision-loop round.
--
-- The header type, the Praos chain comparison and the case format are the
-- fetch-decision exporter's (../fetch-decision-traces/app/Main.hs, M7.7.10,
-- copied here so that both images keep their own pins): a header is a point,
-- a block number, a parent, the Praos tiebreak fields and a size, and the
-- comparison is @readChainComparison@'s with an empty Peras weight snapshot
-- (ouroboros-consensus @MiniProtocol/BlockFetch/ClientInterface.hs:235-293@).
--
-- To that format a case adds what the Genesis decision reads on top of the
-- Praos one: the 'PeersOrder' (current peer, all peers, start time), the
-- 'ChainSelStarvation', the time at which the round runs, and the grace
-- period. The answer records the decisions in the order the function
-- returns them, every 'PeersOrder' it wrote through @writePeersOrder@, every
-- peer it demoted through @demoteCSJDynamo@, and its trace events.
--
-- This is the Genesis half of design T8. It sits in genesis-traces rather
-- than in fetch-decision-traces so that the frozen M7.7.10 image and its
-- vectors keep their pins.
module GenesisTraces.FetchGenesis (runFetchGenesis) where

import Cardano.Crypto.DSIGN (deriveVerKeyDSIGN, genKeyDSIGN)
import Cardano.Crypto.Seed (mkSeedFromBytes)
import Cardano.Crypto.VRF (mkTestOutputVRF)
import qualified Cardano.Ledger.Keys as SL
import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Slotting.Block (BlockNo (..))
import Cardano.Slotting.Slot (SlotNo (..))
import Control.Concurrent.Class.MonadSTM (atomically, modifyTVar, newTVarIO, readTVarIO)
import Control.Monad.Class.MonadTime.SI (Time (..))
import Control.Monad.Class.MonadTimer.SI (threadDelay)
import Control.Monad.IOSim (runSimOrThrow)
import Control.Tracer (mkTracer)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import Data.Foldable (toList)
import qualified Data.Map.Strict as Map
import qualified Data.Sequence as Seq
import qualified Data.Set as Set
import Data.Time.Clock (DiffTime, picosecondsToDiffTime)
import Data.Word (Word32, Word64)
import GenesisTraces.Common (forEachInputLine, timeJ)
import NoThunks.Class (NoThunks, OnlyCheckWhnfNamed (..))
import Ouroboros.Consensus.Block
  ( BlockConfig
  , BlockProtocol
  , BlockSupportsProtocol (..)
  , CodecConfig
  , GetHeader (..)
  , GetPrevHash (..)
  , Header
  , StorageConfig
  , getBlockHeaderFields
  )
import Ouroboros.Consensus.Peras.Weight (emptyPerasWeightSnapshot)
import Ouroboros.Consensus.Protocol.Abstract (shouldSwitch)
import Ouroboros.Consensus.Protocol.Praos (Praos)
import Ouroboros.Consensus.Protocol.Praos.Common
  ( PraosTiebreakerView (..)
  , VRFTiebreakerFlavor (..)
  )
import Ouroboros.Consensus.Util.AnchoredFragment
  ( compareAnchoredFragments
  , preferAnchoredCandidate
  )
import Ouroboros.Network.AnchoredFragment (AnchoredFragment)
import qualified Ouroboros.Network.AnchoredFragment as AF
import Ouroboros.Network.Block
  ( ChainHash (..)
  , HasHeader (..)
  , HeaderFields (..)
  , HeaderHash
  , MaxSlotNo (..)
  , Point
  , StandardHash
  , blockPoint
  , castPoint
  )
import Ouroboros.Network.BlockFetch.ClientState
  ( FetchRequest (..)
  , IsIdle (..)
  , PeerFetchInFlight (..)
  , PeerFetchStatus (..)
  , PeersOrder (..)
  )
import Ouroboros.Network.BlockFetch.ConsensusInterface
  ( ChainComparison (..)
  , ChainSelStarvation (..)
  , FetchMode (..)
  , PraosFetchMode (..)
  )
import Ouroboros.Network.BlockFetch.Decision
import Ouroboros.Network.BlockFetch.Decision.Genesis (fetchDecisionsGenesisM)
import Ouroboros.Network.DeltaQ
  ( PeerGSV (..)
  , ballisticGSV
  , degenerateDistribution
  )
import Ouroboros.Network.Hashable (mkUnsafeSalt)
import Ouroboros.Network.SizeInBytes (SizeInBytes (..))

{-------------------------------------------------------------------------------
  The header type (fetch-decision-traces/app/Main.hs:157-245)
-------------------------------------------------------------------------------}

newtype B = B (Header B)

type instance HeaderHash B = Int

instance StandardHash B

-- | A header: point, block number, parent, the Praos tiebreak fields and the
-- size 'blockFetchSize' answers.
data instance Header B = HB
  { hbHash :: !Int
  , hbSlot :: !Word64
  , hbNo :: !Word64
  , hbPrev :: !(Maybe Int)
  , hbIssuer :: !Int
  , hbIssueNo :: !Word64
  , hbVrf :: !Integer
  , hbSize :: !Word32
  }
  deriving (Show, Eq)
  deriving NoThunks via OnlyCheckWhnfNamed "HB" (Header B)

instance HasHeader (Header B) where
  getHeaderFields h =
    HeaderFields
      { headerFieldSlot = SlotNo (hbSlot h)
      , headerFieldBlockNo = BlockNo (hbNo h)
      , headerFieldHash = hbHash h
      }

instance HasHeader B where
  getHeaderFields = getBlockHeaderFields

instance GetHeader B where
  getHeader (B h) = h
  blockMatchesHeader _ _ = True
  headerIsEBB _ = Nothing

instance GetPrevHash B where
  headerPrevHash = maybe GenesisHash BlockHash . hbPrev

type instance BlockProtocol B = Praos StandardCrypto

-- | The chain-order config: 'projectChainOrderConfig' answers the flavor.
newtype instance BlockConfig B = BCfg VRFTiebreakerFlavor
  deriving NoThunks via OnlyCheckWhnfNamed "BCfg" (BlockConfig B)

data instance CodecConfig B = CCfg
  deriving NoThunks via OnlyCheckWhnfNamed "CCfg" (CodecConfig B)

data instance StorageConfig B = SCfg
  deriving NoThunks via OnlyCheckWhnfNamed "SCfg" (StorageConfig B)

-- | A fixed issuer: the Ed25519 key of seed @replicate 32 i@ (as the
-- consensus-traces exporter makes them).
issuerKey :: Int -> SL.VKey SL.BlockIssuer
issuerKey i =
  SL.VKey (deriveVerKeyDSIGN (genKeyDSIGN (mkSeedFromBytes (BS.replicate 32 (fromIntegral i)))))

instance BlockSupportsProtocol B where
  -- Header validation is not part of the decision; never forced.
  validateView _ _ = error "genesis-traces: validateView is not used"
  tiebreakerView _ h =
    PraosTiebreakerView
      { ptvSlotNo = SlotNo (hbSlot h)
      , ptvIssuer = issuerKey (hbIssuer h)
      , ptvIssueNo = hbIssueNo h
      , ptvTieBreakVRF = mkTestOutputVRF (fromInteger (hbVrf h))
      }
  projectChainOrderConfig (BCfg flavor) = flavor

type H = Header B

-- | @readChainComparison@'s @mkChainComparison@ with an empty Peras weight
-- snapshot (ClientInterface.hs:235-293): @plausibleCandidateChain@ is
-- @False@ when the fragments do not intersect, else
-- @shouldSwitch (preferAnchoredCandidate bcfg weights ours cand)@;
-- @compareCandidateChains@ is @compareAnchoredFragments bcfg weights@.
praosComparison :: BlockConfig B -> ChainComparison H
praosComparison bcfg =
  ChainComparison
    { plausibleCandidateChain = \ours cand ->
        case AF.intersectionPoint ours cand of
          Nothing -> False
          Just _ -> shouldSwitch (preferAnchoredCandidate bcfg emptyPerasWeightSnapshot ours cand)
    , compareCandidateChains = compareAnchoredFragments bcfg emptyPerasWeightSnapshot
    }

{-------------------------------------------------------------------------------
  Input (fetch-decision-traces/app/Main.hs:285-361, plus the Genesis fields)
-------------------------------------------------------------------------------}

data PeerIn = PeerIn
  { pPeer :: Int
  , pChain :: AnchoredFragment H
  , pStatus :: PeerFetchStatus H
  , pInFlight :: PeerFetchInFlight H
  , pGSV :: PeerGSV
  }

parseFlavor :: Maybe Word64 -> VRFTiebreakerFlavor
parseFlavor = maybe UnrestrictedVRFTiebreaker (RestrictedVRFTiebreaker . SlotNo)

parseHeader :: A.Value -> A.Parser H
parseHeader v = do
  (h, s, n, p, i, ino, vrf, sz) <- A.parseJSON v
  pure (HB h s n p i ino vrf sz)

parseAnchor :: Maybe (Word64, Int, Word64) -> AF.Anchor H
parseAnchor = \case
  Nothing -> AF.AnchorGenesis
  Just (s, h, n) -> AF.Anchor (SlotNo s) h (BlockNo n)

parseFragment :: Map.Map Int H -> A.Value -> A.Parser (AnchoredFragment H)
parseFragment blocks = A.withObject "fragment" $ \o -> do
  anchor <- parseAnchor <$> o .: "anchor"
  hashes <- o .: "blocks"
  hs <- mapM (\h -> maybe (fail ("unknown block " <> show h)) pure (Map.lookup h blocks)) hashes
  pure (AF.fromOldestFirst anchor hs)

parseMaxSlot :: Maybe Word64 -> MaxSlotNo
parseMaxSlot = maybe NoMaxSlotNo (MaxSlotNo . SlotNo)

pointOf :: Map.Map Int H -> Int -> A.Parser (Point H)
pointOf blocks h = maybe (fail ("unknown block " <> show h)) (pure . blockPoint) (Map.lookup h blocks)

parseStatus :: Map.Map Int H -> A.Value -> A.Parser (PeerFetchStatus H)
parseStatus blocks = A.withObject "status" $ \o ->
  (o .: "tag" :: A.Parser String) >>= \case
    "shutdown" -> pure PeerFetchStatusShutdown
    "starting" -> pure PeerFetchStatusStarting
    "aberrant" -> pure PeerFetchStatusAberrant
    "busy" -> pure PeerFetchStatusBusy
    "ready" -> do
      pts <- o .: "blocks" >>= mapM (pointOf blocks)
      idle <- o .: "idle"
      pure (PeerFetchStatusReady (Set.fromList pts) (if idle then IsIdle else IsNotIdle))
    t -> fail ("unknown status " <> t)

-- | Picoseconds to 'DiffTime'.
ps :: Integer -> DiffTime
ps = picosecondsToDiffTime

parseGSV :: A.Value -> A.Parser PeerGSV
parseGSV v = do
  (gOut, sOut, vOut, gIn, sIn, vIn) <- A.parseJSON v
  pure
    PeerGSV
      { sampleTime = Time 0
      , outboundGSV = ballisticGSV (ps gOut) (ps sOut) (degenerateDistribution (ps vOut))
      , inboundGSV = ballisticGSV (ps gIn) (ps sIn) (degenerateDistribution (ps vIn))
      }

parsePeer :: Map.Map Int H -> A.Value -> A.Parser PeerIn
parsePeer blocks = A.withObject "peer" $ \o -> do
  peer <- o .: "peer"
  chain <- o .: "chain" >>= parseFragment blocks
  status <- o .: "status" >>= parseStatus blocks
  reqs <- o .: "reqs"
  bytes <- o .: "bytes"
  inflight <- o .: "inflight" >>= mapM (pointOf blocks)
  inflightMax <- parseMaxSlot <$> o .: "inflight_max_slot"
  gsv <- o .: "gsv" >>= parseGSV
  pure
    PeerIn
      { pPeer = peer
      , pChain = chain
      , pStatus = status
      , pInFlight =
          PeerFetchInFlight
            { peerFetchReqsInFlight = reqs
            , peerFetchBytesInFlight = SizeInBytes bytes
            , peerFetchBlocksInFlight = Set.fromList inflight
            , peerFetchMaxSlotNo = inflightMax
            }
      , pGSV = gsv
      }

data Case = Case
  { cId :: Int
  , cFlavor :: VRFTiebreakerFlavor
  , cMaxReqs :: Word
  , cMaxBulk :: Word
  , cMaxDeadline :: Word
  , cSalt :: Int
  , cGrace :: DiffTime
  , cNow :: DiffTime
  , cCurrent :: AnchoredFragment H
  , cFetched :: Set.Set (Point B)
  , cFetchedMax :: MaxSlotNo
  , cStarvation :: ChainSelStarvation
  , cOrder :: PeersOrder Int
  , cPeers :: [PeerIn]
  }

parseStarvation :: A.Value -> A.Parser ChainSelStarvation
parseStarvation = \case
  A.String "ongoing" -> pure ChainSelStarvationOngoing
  v -> A.withObject "starvation" (\o -> ChainSelStarvationEndedAt . Time . ps <$> o .: "ended_at") v

parseOrder :: A.Value -> A.Parser (PeersOrder Int)
parseOrder = A.withObject "peers order" $ \o ->
  PeersOrder
    <$> o .: "current"
    <*> (Seq.fromList <$> o .: "all")
    <*> (Time . ps <$> o .: "start")

-- | A case: the fetch-decision exporter's fields (its policy, current chain,
-- fetched set and peers) and the Genesis ones (@grace_period@, @now@,
-- @starvation@, @peers_order@). The Praos @mode@ and @comparison@ are not
-- read: the Genesis decision has no mode and the node's comparison is the
-- Praos one.
parseCase :: A.Value -> A.Parser Case
parseCase = A.withObject "case" $ \o -> do
  hdrs <- o .: "blocks" >>= mapM parseHeader
  let blocks = Map.fromList [(hbHash h, h) | h <- hdrs]
  policy <- o .: "policy"
  Case
    <$> o .: "id"
    <*> (parseFlavor <$> o .: "flavor")
    <*> policy .: "max_reqs"
    <*> policy .: "max_bulk"
    <*> policy .: "max_deadline"
    <*> policy .: "salt"
    <*> (ps <$> policy .: "grace_period")
    <*> (ps <$> o .: "now")
    <*> (o .: "current" >>= parseFragment blocks)
    <*> (Set.fromList . map castPoint <$> (o .: "fetched" >>= mapM (pointOf blocks)))
    <*> (parseMaxSlot <$> o .: "fetched_max_slot")
    <*> (o .: "starvation" >>= parseStarvation)
    <*> (o .: "peers_order" >>= parseOrder)
    <*> (o .: "peers" >>= mapM (parsePeer blocks))

{-------------------------------------------------------------------------------
  Output (fetch-decision-traces/app/Main.hs:387-437)
-------------------------------------------------------------------------------}

anchorJ :: AF.Anchor H -> A.Value
anchorJ = \case
  AF.AnchorGenesis -> A.Null
  AF.Anchor (SlotNo s) h (BlockNo n) -> A.toJSON (s, h, n)

fragJ :: AnchoredFragment H -> A.Value
fragJ f = A.object ["anchor" .= anchorJ (AF.anchor f), "blocks" .= map hbHash (AF.toOldestFirst f)]

modeJ :: FetchMode -> A.Value
modeJ = \case
  PraosFetchMode FetchModeBulkSync -> "FetchModeBulkSync"
  PraosFetchMode FetchModeDeadline -> "FetchModeDeadline"
  GenesisFetchMode -> "GenesisFetchMode"

sizeJ :: SizeInBytes -> A.Value
sizeJ = A.toJSON . getSizeInBytes

declineJ :: FetchDecline -> A.Value
declineJ = \case
  FetchDeclineChainNotPlausible -> d "FetchDeclineChainNotPlausible" []
  FetchDeclineChainIntersectionTooDeep -> d "FetchDeclineChainIntersectionTooDeep" []
  FetchDeclineAlreadyFetched -> d "FetchDeclineAlreadyFetched" []
  FetchDeclineInFlightThisPeer -> d "FetchDeclineInFlightThisPeer" []
  FetchDeclineInFlightOtherPeer -> d "FetchDeclineInFlightOtherPeer" []
  FetchDeclinePeerShutdown -> d "FetchDeclinePeerShutdown" []
  FetchDeclinePeerStarting -> d "FetchDeclinePeerStarting" []
  FetchDeclinePeerSlow -> d "FetchDeclinePeerSlow" []
  FetchDeclineReqsInFlightLimit n -> d "FetchDeclineReqsInFlightLimit" [A.toJSON n]
  FetchDeclineBytesInFlightLimit a b c -> d "FetchDeclineBytesInFlightLimit" [sizeJ a, sizeJ b, sizeJ c]
  FetchDeclinePeerBusy a b c -> d "FetchDeclinePeerBusy" [sizeJ a, sizeJ b, sizeJ c]
  FetchDeclineConcurrencyLimit m n -> d "FetchDeclineConcurrencyLimit" [modeJ m, A.toJSON n]
 where
  d :: String -> [A.Value] -> A.Value
  d tag args = A.object ["decline" .= tag, "args" .= args]

decisionJ :: (a -> A.Value) -> FetchDecision a -> A.Value
decisionJ f = either declineJ f

fragsJ :: [AnchoredFragment H] -> A.Value
fragsJ fs = A.object ["fragments" .= map fragJ fs]

requestJ :: FetchRequest H -> A.Value
requestJ (FetchRequest fs) = fragsJ fs

orderJ :: PeersOrder Int -> A.Value
orderJ PeersOrder{peersOrderCurrent, peersOrderAll, peersOrderStart} =
  A.object ["current" .= peersOrderCurrent, "all" .= toList peersOrderAll, "start" .= timeJ peersOrderStart]

{-------------------------------------------------------------------------------
  Running one round
-------------------------------------------------------------------------------}

runCase :: Case -> IO A.Value
runCase c = pure $ runSimOrThrow $ do
  written <- newTVarIO []
  demoted <- newTVarIO []
  events <- newTVarIO []
  -- The round runs at simulated time @now@.
  threadDelay (cNow c)
  -- contra-tracer 0.2.1.1 (the freeze pin): 'Tracer' wraps a 'TracerA' arrow;
  -- 'mkTracer' (Control/Tracer.hs:194) builds the emitting one from a callback.
  let tracer = mkTracer $ \ev -> atomically (modifyTVar events (show ev :))
  ds <-
    fetchDecisionsGenesisM
      tracer
      policy
      (praosComparison (BCfg (cFlavor c)))
      (cCurrent c)
      (\pt -> Set.member pt (cFetched c))
      (cFetchedMax c)
      (cStarvation c)
      ( cOrder c
      , \o -> atomically (modifyTVar written (o :))
      , \p -> atomically (modifyTVar demoted (p :))
      )
      [(pChain p, (pStatus p, pInFlight p, pGSV p, pPeer p, ())) | p <- cPeers c]
  w <- reverse <$> readTVarIO written
  d <- reverse <$> readTVarIO demoted
  e <- reverse <$> readTVarIO events
  pure $
    A.object
      [ "id" .= cId c
      , "decisions" .= [A.object ["peer" .= peer, "decision" .= decisionJ requestJ dec] | (dec, (_, _, _, peer, ())) <- ds]
      , "peers_order_written" .= map orderJ w
      , "demoted_dynamos" .= d
      , "trace" .= e
      ]
 where
  policy =
    FetchDecisionPolicy
      { maxInFlightReqsPerPeer = cMaxReqs c
      , maxConcurrencyBulkSync = cMaxBulk c
      , maxConcurrencyDeadline = cMaxDeadline c
      , decisionLoopIntervalGenesis = 0.04
      , decisionLoopIntervalPraos = 0.01
      , peerSalt = mkUnsafeSalt (cSalt c)
      , bulkSyncGracePeriod = cGrace c
      , blockFetchSize = SizeInBytes . hbSize
      }

-- | @fetch-genesis@: cases from stdin.
runFetchGenesis :: IO ()
runFetchGenesis = forEachInputLine parseCase runCase
