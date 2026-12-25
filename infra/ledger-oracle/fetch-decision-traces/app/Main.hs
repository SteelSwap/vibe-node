{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE DerivingVia #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE FlexibleInstances #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE StandaloneDeriving #-}
{-# LANGUAGE TypeFamilies #-}

-- | fetch-decision-traces: runs ouroboros-network's own Praos block-fetch
-- decision ('fetchDecisions') on JSON-described inputs and writes what it
-- decides, as one JSON line per input.
--
-- See ../README.md ("Fetch-decision traces", m7.7.10). Every function whose
-- answer is recorded is the library's, linked from the cardano-node 11.2.4
-- build plan (ouroboros-network 2.1.1.0, ouroboros-consensus 5.5.0.0):
--
-- * 'fetchDecisions' and its exported stages ('filterPlausibleCandidates',
--   'selectForkSuffixes', 'filterNotAlreadyFetched',
--   'filterNotAlreadyInFlightWithPeer', 'prioritisePeerChains',
--   'filterNotAlreadyInFlightWithOtherPeers', 'fetchRequestDecisions'),
--   @Ouroboros.Network.BlockFetch.Decision@;
-- * 'calculatePeerFetchInFlightLimits', 'comparePeerGSV', 'comparePeerGSV'',
--   'estimateResponseDeadlineProbability', 'estimateExpectedResponseDuration',
--   @Ouroboros.Network.BlockFetch.DeltaQ@;
-- * 'hashWithSalt' (@Ouroboros.Network.Hashable@, over hashable's @Int@
--   instance), the peer tiebreak;
-- * 'compareAnchoredFragments' and 'preferAnchoredCandidate'
--   (@Ouroboros.Consensus.Util.AnchoredFragment@) on a header whose select
--   view is Praos's ('SelectView' over 'PraosTiebreakerView'), with an empty
--   Peras weight snapshot, as 11.2.4 runs them.
--
-- What this file adds: the header type 'B' (the smallest instance of
-- 'BlockSupportsProtocol' with @BlockProtocol B = Praos StandardCrypto@),
-- the JSON reader and writer, and 'praosComparison', which repeats the three
-- lines of @mkBlockFetchConsensusInterface@'s @readChainComparison@ /
-- @plausibleCandidateChain@ (ouroboros-consensus 5.5.0.0,
-- Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs:235-293),
-- a @where@-bound closure that cannot be imported.
module Main (main) where

import Cardano.Crypto.DSIGN (deriveVerKeyDSIGN, genKeyDSIGN)
import Cardano.Crypto.Seed (mkSeedFromBytes)
import Cardano.Crypto.VRF (mkTestOutputVRF)
import qualified Cardano.Ledger.Keys as SL
import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Slotting.Block (BlockNo (..))
import Cardano.Slotting.Slot (SlotNo (..))
import Control.Monad.Class.MonadTime.SI (Time (..))
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.Map.Strict as Map
import Data.Maybe (isJust)
import qualified Data.Set as Set
import Data.Time.Clock (DiffTime, diffTimeToPicoseconds, picosecondsToDiffTime)
import Data.Version (showVersion)
import Data.Word (Word32, Word64)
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
  )
import Ouroboros.Network.BlockFetch.ConsensusInterface
  ( ChainComparison (..)
  , FetchMode (..)
  , PraosFetchMode (..)
  )
import Ouroboros.Network.BlockFetch.Decision
import Ouroboros.Network.BlockFetch.DeltaQ
  ( PeerFetchInFlightLimits (..)
  , calculatePeerFetchInFlightLimits
  , comparePeerGSV
  , comparePeerGSV'
  , estimateExpectedResponseDuration
  , estimateResponseDeadlineProbability
  )
import Ouroboros.Network.DeltaQ
  ( PeerGSV (..)
  , ballisticGSV
  , degenerateDistribution
  )
import Ouroboros.Network.Hashable (Salt, hashWithSalt, mkUnsafeSalt)
import Ouroboros.Network.SizeInBytes (SizeInBytes (..))
import System.Environment (getArgs)
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdin, stdout)
import System.Info (compilerName, fullCompilerVersion)

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

-- | Every package whose code decides a case, as cabal linked it.
linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-network", VERSION_ouroboros_network)
  , ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("cardano-crypto-class", VERSION_cardano_crypto_class)
  , ("cardano-ledger-core", VERSION_cardano_ledger_core)
  , ("hashable", VERSION_hashable)
  , ("time", VERSION_time)
  , ("aeson", VERSION_aeson)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  The header type
-------------------------------------------------------------------------------}

-- | A block: just its header (block-fetch never looks at a body here).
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
  validateView _ _ = error "fetch-decision-traces: validateView is not used"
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

-- | A comparison whose plausibility check always says yes: the only way to
-- reach 'FetchDeclineChainIntersectionTooDeep' (the Praos one already says
-- no to a candidate that does not intersect).
constTrueComparison :: BlockConfig B -> ChainComparison H
constTrueComparison bcfg =
  (praosComparison bcfg) {plausibleCandidateChain = \_ _ -> True}

{-------------------------------------------------------------------------------
  Input
-------------------------------------------------------------------------------}

data Case = Case
  { cId :: Int
  , cMode :: PraosFetchMode
  , cComparison :: String
  , cFlavor :: VRFTiebreakerFlavor
  , cMaxReqs :: Word
  , cMaxBulk :: Word
  , cMaxDeadline :: Word
  , cSalt :: Int
  , cBlocks :: Map.Map Int H
  , cCurrent :: AnchoredFragment H
  , cFetched :: Set.Set (Point B)
  , cFetchedMax :: MaxSlotNo
  , cPeers :: [PeerIn]
  }

data PeerIn = PeerIn
  { pPeer :: Int
  , pChain :: AnchoredFragment H
  , pStatus :: PeerFetchStatus H
  , pInFlight :: PeerFetchInFlight H
  , pGSV :: PeerGSV
  }

parseMode :: String -> A.Parser PraosFetchMode
parseMode = \case
  "bulk" -> pure FetchModeBulkSync
  "deadline" -> pure FetchModeDeadline
  m -> fail ("unknown mode " <> m)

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

parseCase :: A.Value -> A.Parser Case
parseCase = A.withObject "case" $ \o -> do
  hdrs <- o .: "blocks" >>= mapM parseHeader
  let blocks = Map.fromList [(hbHash h, h) | h <- hdrs]
  policy <- o .: "policy"
  Case
    <$> o .: "id"
    <*> (o .: "mode" >>= parseMode)
    <*> o .: "comparison"
    <*> (parseFlavor <$> o .: "flavor")
    <*> policy .: "max_reqs"
    <*> policy .: "max_bulk"
    <*> policy .: "max_deadline"
    <*> policy .: "salt"
    <*> pure blocks
    <*> (o .: "current" >>= parseFragment blocks)
    <*> (Set.fromList . map castPoint <$> (o .: "fetched" >>= mapM (pointOf blocks)))
    <*> (parseMaxSlot <$> o .: "fetched_max_slot")
    <*> (o .: "peers" >>= mapM (parsePeer blocks))

{-------------------------------------------------------------------------------
  Output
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

suffixJ :: ChainSuffix H -> A.Value
suffixJ s = A.object ["suffix" .= fragJ (getChainSuffix s), "full" .= fragJ (getFullCandidate s)]

candFragsJ :: CandidateFragments H -> A.Value
candFragsJ (s, fs) =
  A.object
    [ "suffix" .= fragJ (getChainSuffix s)
    , "full" .= fragJ (getFullCandidate s)
    , "fragments" .= map fragJ fs
    ]

orderingJ :: Ordering -> A.Value
orderingJ = \case LT -> A.toJSON (-1 :: Int); EQ -> A.toJSON (0 :: Int); GT -> A.toJSON (1 :: Int)

picos :: DiffTime -> Integer
picos = diffTimeToPicoseconds

{-------------------------------------------------------------------------------
  Running one case
-------------------------------------------------------------------------------}

type Info = (PeerFetchStatus H, PeerFetchInFlight H, PeerGSV, Int, Int)

runCase :: Case -> A.Value
runCase c =
  A.object
    [ "id" .= cId c
    , "plausible" .= [plausibleCandidateChain cmp (cCurrent c) (pChain p) | p <- cPeers c]
    , "suffixes" .= [decisionJ suffixJ d | (d, _) <- s2]
    , "not_fetched" .= [decisionJ candFragsJ d | (d, _) <- s3]
    , "not_in_flight_peer" .= [decisionJ candFragsJ d | (d, _) <- s4]
    , "prioritised" .= [A.object ["peer" .= peerOf i, "result" .= decisionJ fragsJ d] | (d, i) <- s5]
    , "not_in_flight_other" .= [A.object ["peer" .= peerOf i, "result" .= decisionJ fragsJ d] | (d, i) <- s6]
    , "staged" .= [A.object ["peer" .= peerOf i, "decision" .= decisionJ requestJ d] | (d, i) <- s7]
    , "decisions" .= [A.object ["peer" .= peerOf i, "decision" .= decisionJ requestJ d] | (d, i) <- final]
    , "limits"
        .= [ let l = calculatePeerFetchInFlightLimits (pGSV p)
              in (getSizeInBytes (inFlightBytesLowWatermark l), getSizeInBytes (inFlightBytesHighWatermark l))
           | p <- cPeers c
           ]
    , "estimates"
        .= [ [ A.object
                 [ "requested" .= getSizeInBytes req
                 , "duration" .= picos (estimateExpectedResponseDuration (pGSV p) (peerFetchBytesInFlight (pInFlight p)) req)
                 , "probability" .= estimateResponseDeadlineProbability (pGSV p) (peerFetchBytesInFlight (pInFlight p)) req 2
                 ]
             | req <- estimateSizes
             ]
           | p <- cPeers c
           ]
    , "peer_hash" .= [hashWithSalt salt (pPeer p) | p <- cPeers c]
    , "gsv_compare" .= [[orderingJ (comparePeerGSV' salt (pGSV a, pPeer a) (pGSV b, pPeer b)) | b <- cPeers c] | a <- cPeers c]
    , "gsv_compare_active" .= [[orderingJ (comparePeerGSV active salt (pGSV a, pPeer a) (pGSV b, pPeer b)) | b <- cPeers c] | a <- cPeers c]
    , "chain_compare"
        .= [ [ if isJust (AF.intersectionPoint (pChain a) (pChain b))
                 then orderingJ (compareCandidateChains cmp (pChain a) (pChain b))
                 else A.Null
             | b <- cPeers c
             ]
           | a <- cPeers c
           ]
    , "chain_prefer"
        .= [ [ if isJust (AF.intersectionPoint (pChain a) (pChain b))
                 then A.toJSON (shouldSwitch (preferAnchoredCandidate bcfg emptyPerasWeightSnapshot (pChain a) (pChain b)))
                 else A.Null
             | b <- cPeers c
             ]
           | a <- cPeers c
           ]
    ]
 where
  bcfg = BCfg (cFlavor c)
  cmp = case cComparison c of
    "const-true" -> constTrueComparison bcfg
    _ -> praosComparison bcfg
  salt :: Salt
  salt = mkUnsafeSalt (cSalt c)
  mode = cMode c
  policy =
    FetchDecisionPolicy
      { maxInFlightReqsPerPeer = cMaxReqs c
      , maxConcurrencyBulkSync = cMaxBulk c
      , maxConcurrencyDeadline = cMaxDeadline c
      , decisionLoopIntervalGenesis = 0.04
      , decisionLoopIntervalPraos = 0.01
      , peerSalt = salt
      , bulkSyncGracePeriod = 10
      , blockFetchSize = SizeInBytes . hbSize
      }
  fetched :: Point B -> Bool
  fetched pt = Set.member pt (cFetched c)
  active = Set.fromList [pPeer p | p <- cPeers c, peerFetchReqsInFlight (pInFlight p) > 0]
  estimateSizes = [0, 65536, 1000000]
  peerOf :: Info -> Int
  peerOf (_, _, _, p, _) = p
  chains0 :: [(AnchoredFragment H, Info)]
  chains0 = [(pChain p, (pStatus p, pInFlight p, pGSV p, pPeer p, pPeer p)) | p <- cPeers c]
  -- The stages of 'fetchDecisions', composed as Decision.hs:277-318 does,
  -- each through the library's exported function.
  s1 = filterPlausibleCandidates (plausibleCandidateChain cmp) (cCurrent c) chains0
  s2 = selectForkSuffixes (cCurrent c) s1
  s3 = filterNotAlreadyFetched fetched (cFetchedMax c) s2
  s4 = filterNotAlreadyInFlightWithPeer [(d, inflight, i) | (d, i@(_, inflight, _, _, _)) <- s3]
  s5 =
    prioritisePeerChains
      mode
      salt
      (compareCandidateChains cmp)
      (SizeInBytes . hbSize)
      [(d, inflight, gsv, peer, i) | (d, i@(_, inflight, gsv, peer, _)) <- s4]
  s6 =
    filterNotAlreadyInFlightWithOtherPeers
      mode
      [(d, status, inflight, i) | (d, i@(status, inflight, _, _, _)) <- s5]
  s7 =
    fetchRequestDecisions
      policy
      mode
      [(d, status, inflight, gsv, peer, i) | (d, i@(status, inflight, gsv, peer, _)) <- s6]
  final = fetchDecisions policy cmp mode (cCurrent c) fetched (cFetchedMax c) chains0
  requestJ :: FetchRequest H -> A.Value
  requestJ (FetchRequest fs) = fragsJ fs

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

usage :: IO a
usage = do
  hPutStrLn stderr "usage: fetch-decision-traces (--version | decide)  (decide reads JSON lines on stdin)"
  exitWith (ExitFailure 2)

main :: IO ()
main = do
  hSetBinaryMode stdin True
  hSetBinaryMode stdout True
  getArgs >>= \case
    ["--version"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "exporter" .= ("fetch-decision-traces" :: String)
          , "compiler" .= compilerVersion
          , "linked" .= Map.fromList linkedVersions
          ]
    ["decide"] -> do
      input <- BS.getContents
      let ls = filter (not . BS.null) (BS8.lines input)
      mapM_ decideLine ls
    _ -> usage
 where
  decideLine l =
    case A.eitherDecodeStrict l >>= A.parseEither parseCase of
      Left err -> hPutStrLn stderr ("bad case: " <> err) >> exitWith (ExitFailure 1)
      Right c -> BSL8.putStrLn (A.encode (runCase c))
