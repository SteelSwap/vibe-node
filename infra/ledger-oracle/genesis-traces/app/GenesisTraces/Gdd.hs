{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}

-- | @genesis-traces gdd@ (T1(a)): the Genesis density disconnection's pure
-- functions of ouroboros-consensus 5.5.0.0
-- (@Ouroboros/Consensus/Genesis/Governor.hs@, linked):
--
-- * 'sharedCandidatePrefix' (Governor.hs:294-315): the LoE fragment and the
--   candidate suffixes after it, from the selection and the candidates;
-- * 'densityDisconnect' (:377 on): the peers that lose the density
--   comparison and every peer's 'DensityBounds'.
--
-- @gdd static@ draws its cases with the generator of the GDD test's
-- @prop_densityDisconnectStatic@
-- (@Test/Consensus/Genesis/Tests/DensityDisconnect.hs:225-243@, its @gen@ at :241-243:
-- @genChains (choose (1, 4)) >>= elements . staticCandidates@), and builds
-- the 'ChainSyncState's with that property's @mkState@ (:234-240). It
-- records the inputs that 'staticCandidates' (:178-212) gave
-- 'sharedCandidatePrefix' (the selection and the candidates), both
-- functions' answers and the property's verdict.
--
-- @gdd run@ takes the same inputs as JSON, with every peer's latest slot and
-- idling flag given (all 'densityDisconnect' reads of a 'ChainSyncState',
-- Governor.hs:394-398), so the vibe-side tests can ask edge cases the
-- generator does not reach (idling peers, peers that sent nothing).
--
-- Headers get their slot times as the test gives them
-- ('attachTimeUsingTestConfig', DensityDisconnect.hs:214-221:
-- 'singleNodeTestConfig'); 'densityDisconnect' does not read them.
module GenesisTraces.Gdd (runGddStatic, runGddRun) where

import Cardano.Ledger.BaseTypes (nonZero, unNonZero)
import Cardano.Slotting.Slot (WithOrigin (..))
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.KeyMap as KM
import qualified Data.Aeson.Types as A
import Data.Bifunctor (second)
import qualified Data.Map.Strict as Map
import Data.Maybe.Strict (StrictMaybe (..))
import Data.Word (Word64)
import GenesisTraces.Common
import Ouroboros.Consensus.Block (GenesisWindow (..), SlotNo (..))
import Ouroboros.Consensus.BlockchainTime.WallClock.Types (RelativeTime (..))
import Ouroboros.Consensus.Config.SecurityParam (SecurityParam (..))
import Ouroboros.Consensus.Genesis.Governor (DensityBounds (..), densityDisconnect, sharedCandidatePrefix)
import Ouroboros.Consensus.HeaderValidation (HeaderWithTime (..))
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client (ChainSyncState (..))
import Ouroboros.Network.AnchoredFragment (AnchoredFragment)
import qualified Ouroboros.Network.AnchoredFragment as AF
import Test.Consensus.BlockTree (BlockTree (..), BlockTreeBranch (..))
import Test.Consensus.Genesis.Setup.GenChains (genChains)
import Test.Consensus.Genesis.Tests.DensityDisconnect (attachTimeUsingTestConfig, toHeaders)
import Test.Consensus.PointSchedule (GenesisTest (..))
import Test.Consensus.PointSchedule.Peers (PeerId (..), enumerateAdversaries, isHonestPeerId)
import qualified Test.QuickCheck as QC
import Test.Util.TestBlock (TestBlock)

type HFrag = AnchoredFragment (HeaderWithTime TestBlock)

hwtJ :: HeaderWithTime TestBlock -> A.Value
hwtJ HeaderWithTime{hwtHeader, hwtSlotRelativeTime = RelativeTime t} =
  case headerJ hwtHeader of
    A.Object o -> A.Object (o <> KM.singleton "rel_time" (A.toJSON (nominalPicos t)))
    v -> v

withOriginJ :: WithOrigin SlotNo -> A.Value
withOriginJ = \case
  Origin -> "origin"
  At (SlotNo s) -> A.toJSON s

boundsJ :: DensityBounds TestBlock -> A.Value
boundsJ DensityBounds{clippedFragment, offersMoreThanK, lowerBound, upperBound, hasBlockAfter, latestSlot, idling} =
  A.object
    [ "clipped_fragment" .= fragJ headerJ clippedFragment
    , "offers_more_than_k" .= offersMoreThanK
    , "lower_bound" .= lowerBound
    , "upper_bound" .= upperBound
    , "has_block_after" .= hasBlockAfter
    , "latest_slot" .= withOriginJ latestSlot
    , "idling" .= idling
    ]

-- | Both functions on one input; @peerName@ writes the peer.
answer ::
  Ord peer =>
  (peer -> A.Value) ->
  GenesisWindow ->
  SecurityParam ->
  HFrag ->
  [(peer, HFrag)] ->
  -- | latest slot and idling for every peer, from its suffix
  (peer -> HFrag -> Maybe (StrictMaybe (WithOrigin SlotNo), Bool)) ->
  ([peer], [A.Pair])
answer peerName sgen k curChain candidates stateOf =
  ( disconnect
  , [ "loe_fragment" .= fragJ hwtJ loeFrag
    , "suffixes" .= [A.object ["peer" .= peerName p, "fragment" .= fragJ hwtJ f] | (p, f) <- suffixes]
    , "disconnect" .= map peerName disconnect
    , "density_bounds" .= [A.object ["peer" .= peerName p, "bounds" .= boundsJ b] | (p, b) <- bounds]
    ]
  )
 where
  (loeFrag, suffixes) = sharedCandidatePrefix curChain candidates
  states =
    Map.fromList
      [ (p, ChainSyncState{csCandidate = f, csLatestSlot = latest, csIdling = idle})
      | (p, f) <- suffixes
      , Just (latest, idle) <- [stateOf p f]
      ]
  (disconnect, bounds) = densityDisconnect sgen k states suffixes loeFrag

{-------------------------------------------------------------------------------
  gdd static
-------------------------------------------------------------------------------}

-- | @gdd static SEED0 COUNT MAXSIZE@. The draw is
-- @prop_densityDisconnectStatic@'s: 'genChains', then 'QC.elements' over the
-- tree's branches. 'staticCandidates' (DensityDisconnect.hs:178-212) keeps
-- the selection and the candidates to itself, so the exporter rebuilds them
-- with its definitions, one per branch, in its order, and 'QC.elements'
-- picks from a list of the same length (the same draw).
runGddStatic :: Int -> Int -> Int -> IO ()
runGddStatic seed0 count maxSize = mapM_ one [0 .. count - 1]
 where
  one i =
    let (gt, (curChain, candidates)) =
          genAt
            ( do
                gt' <- genChains (QC.choose (1, 4))
                pick <- QC.elements (selectionsOf gt')
                pure (gt', pick)
            )
            (seed0 + i)
            (sizeAt maxSize count i)
        GenesisTest{gtSecurityParam, gtGenesisWindow} = gt
        -- prop_densityDisconnectStatic's mkState (DensityDisconnect.hs:234-240)
        mkState _ frag = Just (SJust (AF.headSlot frag), False)
        (disconnect, pairs) = answer showT gtGenesisWindow gtSecurityParam curChain candidates mkState
     in putJsonLine $
          A.object $
            [ "id" .= i
            , "k" .= unNonZero (maxRollbacks gtSecurityParam)
            , "genesis_window" .= unGenesisWindow gtGenesisWindow
            , "cur_chain" .= fragJ hwtJ curChain
            , "candidates" .= [A.object ["peer" .= showT p, "fragment" .= fragJ hwtJ f] | (p, f) <- candidates]
            , "property_holds" .= (not (null disconnect) && not (any isHonestPeerId disconnect))
            ]
              <> pairs

  -- staticCandidates' selection and candidates (DensityDisconnect.hs:198-210).
  selectionsOf :: GenesisTest TestBlock s -> [(HFrag, [(PeerId, HFrag)])]
  selectionsOf GenesisTest{gtSecurityParam, gtBlockTree} =
    [ (attachTimeUsingTestConfig (toHeaders (selection b)), cands) | b <- branches ]
   where
    branches = btBranches gtBlockTree
    selection branch =
      AF.takeOldest
        (AF.length (btbPrefix branch) + fromIntegral (unNonZero (maxRollbacks gtSecurityParam)))
        (btbFull branch)
    chains = btTrunk gtBlockTree : (btbFull <$> branches)
    cands = map (second (attachTimeUsingTestConfig . toHeaders)) (zip (HonestPeer 1 : enumerateAdversaries) chains)

{-------------------------------------------------------------------------------
  gdd run
-------------------------------------------------------------------------------}

data GddCase = GddCase
  { gId :: Int
  , gK :: Word64
  , gWindow :: Word64
  , gCur :: HFrag
  , gCands :: [(String, HFrag)]
  , gStates :: Map.Map String (StrictMaybe (WithOrigin SlotNo), Bool)
  }

parseLatest :: A.Value -> A.Parser (StrictMaybe (WithOrigin SlotNo))
parseLatest = \case
  A.Null -> pure SNothing
  A.String "origin" -> pure (SJust Origin)
  v -> SJust . At . SlotNo <$> A.parseJSON v

parseCase :: A.Value -> A.Parser GddCase
parseCase = A.withObject "gdd case" $ \o -> do
  gId <- o .: "id"
  gK <- o .: "k"
  gWindow <- o .: "genesis_window"
  gCur <- attachTimeUsingTestConfig <$> (o .: "cur_chain" >>= parseHeaderFragment)
  cands <- o .: "candidates"
  gCands <- mapM (A.withObject "candidate" $ \c -> (,) <$> c .: "peer" <*> (attachTimeUsingTestConfig <$> (c .: "fragment" >>= parseHeaderFragment))) cands
  sts <- o .: "states"
  gStates <-
    Map.fromList
      <$> mapM
        (A.withObject "state" $ \c -> (\p l i -> (p, (l, i))) <$> c .: "peer" <*> (c .: "latest_slot" >>= parseLatest) <*> c .: "idling")
        sts
  pure GddCase{gId, gK, gWindow, gCur, gCands, gStates}

runCase :: GddCase -> IO A.Value
runCase GddCase{gId, gK, gWindow, gCur, gCands, gStates} =
  case nonZero gK of
    Nothing -> pure (A.object ["id" .= gId, "error" .= ("k must be positive" :: String)])
    Just k ->
      let (_, pairs) = answer A.toJSON (GenesisWindow gWindow) (SecurityParam k) gCur gCands (\p _ -> Map.lookup p gStates)
       in pure (A.object (["id" .= gId] <> pairs))

-- | @gdd run@: cases from stdin; a peer without a state is left out of the
-- state map, as a peer that has not sent a header yet is.
runGddRun :: IO ()
runGddRun = forEachInputLine parseCase runCase
