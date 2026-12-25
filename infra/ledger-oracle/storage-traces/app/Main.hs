{-# LANGUAGE CPP #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeFamilies #-}
{-# LANGUAGE TypeOperators #-}

-- | storage-traces: exports Haskell's own storage-test models as JSONL vectors.
--
-- See ../README.md ("Storage-model traces"). The generators and the
-- functions under test are Haskell's, linked or compiled from the
-- ouroboros-consensus 5.5.0.0 release that cardano-node 11.2.4 links:
--
-- * 'ReachableSetup', its 'Arbitrary' instance, 'generateChain',
--   'generateFork' and 'headersToBlockInfo' come from
--   @ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Paths.hs@,
--   compiled unchanged except that the export list @(tests)@ is dropped
--   (the Dockerfile checks the SHA-256 and that only that line changes);
-- * 'isReachable', 'computePath' and 'maximalCandidates' are the library's
--   @Ouroboros.Consensus.Storage.ChainDB.Impl.Paths@
--   (@src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs@);
-- * 'TestBlock' is @unstable-consensus-testlib@'s
--   @Test.Ouroboros.Storage.TestBlock@.
--
-- Pass 2 (the LedgerDB V2 state machine) is in "LedgerDBV2".
--
-- This file only picks the inputs of computePath and maximalCandidates
-- (Haskell has no generator for them), the extra isReachable inputs Haskell's
-- own generator never makes, and writes JSON. Every case is
-- @unGen gen (mkQCGen seed) size@, so a (seed, size) pair gives the same
-- case on every run.
module Main (main) where

import Cardano.Slotting.Block (BlockNo (..))
import Cardano.Slotting.Slot (EpochNo (..), SlotNo (..), WithOrigin (..))
import Control.Monad (filterM, forM_, replicateM)
import qualified Data.Aeson as A
import Data.Aeson ((.=))
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.List.NonEmpty as NE
import Data.Map.Strict (Map)
import qualified Data.Map.Strict as Map
import qualified Data.Set as Set
import Data.Word (Word64)
import Ouroboros.Consensus.Block
  ( ChainHash (..)
  , HeaderFields (..)
  , HeaderHash
  , IsEBB (..)
  , Point
  , RealPoint (..)
  , headerRealPoint
  , pattern BlockPoint
  , pattern GenesisPoint
  )
import Ouroboros.Consensus.Fragment.Diff (ChainDiff (..))
import Ouroboros.Consensus.Storage.ChainDB.Impl.Paths
  ( Path (..)
  , computePath
  , isReachable
  , maximalCandidates
  )
import Ouroboros.Consensus.Storage.Common (StreamFrom (..), StreamTo (..))
import qualified Ouroboros.Consensus.Storage.VolatileDB as VolatileDB
import Ouroboros.Network.AnchoredFragment (AnchoredFragment)
import qualified Ouroboros.Network.AnchoredFragment as AF
import System.Environment (getArgs, withArgs)
import Data.Version (showVersion)
import System.Exit (ExitCode (..), exitWith)
import System.Info (compilerName, fullCompilerVersion)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdout)
import Test.Ouroboros.Storage.ChainDB.Paths
  ( ReachableSetup (..)
  , currentChainBody
  , genChainHelper
  , generateChain
  , generateFork
  , headersToBlockInfo
  , tests
  )
import Test.Ouroboros.Storage.TestBlock
  ( ChainLength (..)
  , EBB (..)
  , Header (..)
  , TestBlock
  , TestBodyHash (..)
  , TestHeader (..)
  , TestHeaderHash (..)
  )
import Test.QuickCheck
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Random (mkQCGen)
import qualified Test.Tasty as Tasty
import LedgerDBV2 (ledgerDBMain, ledgerDBTests, ledgerDBVersions)
import GcSchedule (gcScheduleMain, gcScheduleTests, gcScheduleVersions)

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

-- | Every package whose code decides a case, as cabal linked it.
linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("ouroboros-network", VERSION_ouroboros_network)
  , ("cardano-slotting", VERSION_cardano_slotting)
  , ("QuickCheck", VERSION_QuickCheck)
  , ("splitmix", VERSION_splitmix)
  , ("hashable", VERSION_hashable)
  , ("containers", VERSION_containers)
  , ("aeson", VERSION_aeson)
  , ("tasty", VERSION_tasty)
  , ("tasty-quickcheck", VERSION_tasty_quickcheck)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  JSON form (README.md, "Storage-model traces"; the .meta.json files repeat it)
-------------------------------------------------------------------------------}

hashJ :: TestHeaderHash -> A.Value
hashJ (TestHeaderHash h) = A.toJSON h

chainHashJ :: HeaderHash b ~ TestHeaderHash => ChainHash b -> A.Value
chainHashJ GenesisHash = A.String "genesis"
chainHashJ (BlockHash h) = hashJ h

slotJ :: SlotNo -> A.Value
slotJ = A.toJSON . unSlotNo

blockNoJ :: BlockNo -> A.Value
blockNoJ = A.toJSON . unBlockNo

pointJ :: Point TestBlock -> A.Value
pointJ GenesisPoint = A.String "origin"
pointJ (BlockPoint s h) = A.object ["slot" .= slotJ s, "hash" .= hashJ h]

realPointJ :: RealPoint TestBlock -> A.Value
realPointJ (RealPoint s h) = A.object ["slot" .= slotJ s, "hash" .= hashJ h]

headerJ :: Header TestBlock -> A.Value
headerJ (TestHeader' th) =
  A.object
    [ "hash" .= hashJ (thHash th)
    , "prev" .= chainHashJ (thPrevHash th)
    , "body_hash" .= (let TestBodyHash b = thBodyHash th in b)
    , "slot" .= slotJ (thSlotNo th)
    , "block_no" .= blockNoJ (thBlockNo th)
    , "chain_length" .= (let ChainLength l = thChainLength th in l)
    , "ebb" .= case thIsEBB th of
        EBB e -> A.toJSON (unEpochNo e)
        RegularBlock -> A.Null
    ]

blockInfoJ :: VolatileDB.BlockInfo TestBlock -> A.Value
blockInfoJ bi =
  A.object
    [ "hash" .= hashJ (VolatileDB.biHash bi)
    , "slot" .= slotJ (VolatileDB.biSlotNo bi)
    , "block_no" .= blockNoJ (VolatileDB.biBlockNo bi)
    , "prev" .= chainHashJ (VolatileDB.biPrevHash bi)
    , "is_ebb" .= isEBBJ (VolatileDB.biIsEBB bi)
    , "header_offset" .= VolatileDB.biHeaderOffset bi
    , "header_size" .= VolatileDB.biHeaderSize bi
    ]

isEBBJ :: IsEBB -> Bool
isEBBJ IsEBB = True
isEBBJ IsNotEBB = False

-- | 'Map.elems': ascending 'TestHeaderHash' (signed 'Int' order).
blockInfoMapJ :: Map TestHeaderHash (VolatileDB.BlockInfo TestBlock) -> A.Value
blockInfoMapJ = A.toJSON . map blockInfoJ . Map.elems

anchorJ :: HeaderHash b ~ TestHeaderHash => AF.Anchor b -> A.Value
anchorJ AF.AnchorGenesis = A.String "genesis"
anchorJ (AF.Anchor s h b) =
  A.object ["slot" .= slotJ s, "hash" .= hashJ h, "block_no" .= blockNoJ b]

fragmentJ :: AnchoredFragment (Header TestBlock) -> A.Value
fragmentJ frag =
  A.object
    [ "anchor" .= anchorJ (AF.anchor frag)
    , "headers" .= map headerJ (AF.toOldestFirst frag)
    ]

headerFieldsJ :: HeaderFields TestBlock -> A.Value
headerFieldsJ HeaderFields{headerFieldSlot, headerFieldBlockNo, headerFieldHash} =
  A.object
    [ "slot" .= slotJ headerFieldSlot
    , "hash" .= hashJ headerFieldHash
    , "block_no" .= blockNoJ headerFieldBlockNo
    ]

chainDiffJ :: Maybe (ChainDiff (HeaderFields TestBlock)) -> A.Value
chainDiffJ Nothing = A.Null
chainDiffJ (Just (ChainDiff rollback suffix)) =
  A.object
    [ "rollback" .= rollback
    , "suffix"
        .= A.object
          [ "anchor" .= anchorJ (AF.anchor suffix)
          , "headers" .= map headerFieldsJ (AF.toOldestFirst suffix)
          ]
    ]

streamFromJ :: StreamFrom TestBlock -> A.Value
streamFromJ (StreamFromInclusive rp) = A.object ["inclusive" .= realPointJ rp]
streamFromJ (StreamFromExclusive p) = A.object ["exclusive" .= pointJ p]

streamToJ :: StreamTo TestBlock -> A.Value
streamToJ (StreamToInclusive rp) = A.object ["inclusive" .= realPointJ rp]

pathJ :: Maybe (Path TestBlock) -> A.Value
pathJ Nothing = A.Null
pathJ (Just (NotInVolatileDB rp)) =
  A.object ["tag" .= ("NotInVolatileDB" :: String), "end" .= realPointJ rp]
pathJ (Just (CompletelyInVolatileDB pts)) =
  A.object ["tag" .= ("CompletelyInVolatileDB" :: String), "points" .= map realPointJ pts]
pathJ (Just (PartiallyInVolatileDB h pts)) =
  A.object
    [ "tag" .= ("PartiallyInVolatileDB" :: String)
    , "predecessor" .= hashJ h
    , "points" .= map realPointJ pts
    ]

{-------------------------------------------------------------------------------
  Volatile DB helpers
-------------------------------------------------------------------------------}

type BlockInfoMap = Map TestHeaderHash (VolatileDB.BlockInfo TestBlock)

-- | The VolatileDB's successor index, as 'Index.insert' builds
-- @currentSuccMap@ (VolatileDB/Impl/State.hs, @insertMapSet@) and
-- 'filterByPredecessor' reads it (VolatileDB/Impl.hs:545-551).
successorMap :: BlockInfoMap -> Map (ChainHash TestBlock) (Set.Set TestHeaderHash)
successorMap infos =
  Map.fromListWith
    Set.union
    [(VolatileDB.biPrevHash bi, Set.singleton (VolatileDB.biHash bi)) | bi <- Map.elems infos]

successorsJ :: Map (ChainHash TestBlock) (Set.Set TestHeaderHash) -> A.Value
successorsJ m =
  A.toJSON
    [ A.object ["prev" .= chainHashJ k, "succs" .= map hashJ (Set.toList v)]
    | (k, v) <- Map.toList m
    ]

biRealPoint :: VolatileDB.BlockInfo TestBlock -> RealPoint TestBlock
biRealPoint bi = RealPoint (VolatileDB.biSlotNo bi) (VolatileDB.biHash bi)

biPoint :: VolatileDB.BlockInfo TestBlock -> Point TestBlock
biPoint bi = BlockPoint (VolatileDB.biSlotNo bi) (VolatileDB.biHash bi)

-- | The block and its ancestors in the map, newest first.
ancestors :: BlockInfoMap -> TestHeaderHash -> [VolatileDB.BlockInfo TestBlock]
ancestors infos = go
 where
  go h = case Map.lookup h infos of
    Nothing -> []
    Just bi -> bi : case VolatileDB.biPrevHash bi of
      GenesisHash -> []
      BlockHash p -> go p

-- | Keep each entry with probability 1 - 1/n (blocks garbage-collected or
-- not yet arrived).
dropSome :: Int -> BlockInfoMap -> Gen BlockInfoMap
dropSome n infos =
  Map.fromList <$> filterM (const ((/= 0) <$> choose (0, n - 1))) (Map.toList infos)

freshHash :: BlockInfoMap -> Gen TestHeaderHash
freshHash infos = (TestHeaderHash <$> arbitrary) `suchThat` (`Map.notMember` infos)

elementsOr :: Gen a -> [a] -> Gen a
elementsOr fallback [] = fallback
elementsOr _ xs = elements xs

{-------------------------------------------------------------------------------
  Cases
-------------------------------------------------------------------------------}

caseHead :: Int -> Int -> [(A.Key, A.Value)]
caseHead seed size = ["seed" .= seed, "size" .= size]

-- | (a) prop_isReachable: Haskell's own 'ReachableSetup' generator.
isReachableCase :: Int -> Int -> A.Value
isReachableCase seed size =
  A.object $
    caseHead seed size
      <> [ "current_chain" .= fragmentJ currentChain
         , "fork_tip" .= realPointJ forkTip
         , "block_info" .= blockInfoMapJ blockInfo
         , "expected" .= chainDiffJ fork
         , "is_reachable" .= chainDiffJ result
         , "property_holds" .= (result == fork)
         ]
 where
  ReachableSetup{currentChain, forkTip, fork, blockInfo} =
    unGen arbitrary (mkQCGen seed) size
  result = isReachable (flip Map.lookup blockInfo) currentChain forkTip

-- | (a') isReachable on the inputs Haskell's own 'ReachableSetup' never
-- makes, so that every branch of 'isReachable' (Impl/Paths.hs:445-482) has
-- cases: the generator always stores the whole fork and current chain, and
-- its forks never branch off below the chain's anchor. A third each:
--
-- * a 'ReachableSetup' with some blocks missing from the VolatileDB (P
--   itself in some cases), P sometimes another stored block;
-- * a connected 'ReachableSetup' without its intersection block, so the
--   reverse path stops ('StoppedAt') at the anchor or at a chain block;
-- * a chain from genesis ('genChainHelper'), the current chain its newest
--   part (as 'generateChain' cuts it; in a quarter of the cases all but the
--   first block, so the anchor has block number 0), and a fork of the whole
--   chain ('generateFork'), which can branch off below the anchor, or, in a
--   quarter of the cases, a fork of the empty chain (a chain of its own from
--   genesis); every block stored, some removed in a quarter of the cases.
genReachableExtra ::
  Gen (AnchoredFragment (Header TestBlock), RealPoint TestBlock, BlockInfoMap)
genReachableExtra = frequency [(1, gcSetup), (1, dropIntersection), (1, deepFork)]
 where
  gcSetup = do
    ReachableSetup{currentChain, forkTip, blockInfo} <- arbitrary
    infos <- dropSome 3 blockInfo
    tip <-
      frequency
        [(4, pure forkTip), (1, elementsOr (pure forkTip) (map biRealPoint (Map.elems blockInfo)))]
    pure (currentChain, tip, infos)

  dropIntersection = do
    (s, intersection) <-
      (arbitrary :: Gen (ReachableSetup TestBlock))
        `suchThatMap` \s -> (\(ChainDiff _ suffix) -> (s, AF.anchor suffix)) <$> fork s
    let ReachableSetup{currentChain, forkTip, blockInfo} = s
        infos = case intersection of
          AF.AnchorGenesis -> blockInfo
          AF.Anchor _ h _ -> Map.delete h blockInfo
    pure (currentChain, forkTip, infos)

  deepFork = sized $ \size -> do
    full <- genChainHelper (pure currentChainBody) size Origin
    takeNewestN <- frequency [(3, choose (0, size)), (1, pure (max 0 (size - 1)))]
    (_, forkHdrs) <-
      frequency
        [(3, generateFork (full, Nothing)), (1, generateFork (AF.Empty AF.AnchorGenesis, Nothing))]
    let chain = AF.anchorNewest (fromIntegral takeNewestN) full
        infos0 = headersToBlockInfo (AF.toOldestFirst full) <> headersToBlockInfo forkHdrs
        stored = map biRealPoint (Map.elems infos0)
    infos <- frequency [(3, pure infos0), (1, dropSome 4 infos0)]
    tip <- case reverse forkHdrs of
      newest : _ ->
        frequency [(4, pure (headerRealPoint newest)), (1, elementsOr (pure (headerRealPoint newest)) stored)]
      [] -> elementsOr (RealPoint (SlotNo 0) <$> freshHash infos0) stored
    pure (chain, tip, infos)

isReachableExtraCase :: Int -> Int -> A.Value
isReachableExtraCase seed size =
  A.object $
    caseHead seed size
      <> [ "current_chain" .= fragmentJ chain
         , "fork_tip" .= realPointJ tip
         , "block_info" .= blockInfoMapJ infos
         , "is_reachable" .= chainDiffJ (isReachable (flip Map.lookup infos) chain tip)
         ]
 where
  (chain, tip, infos) = unGen genReachableExtra (mkQCGen seed) size

-- | (b) computePath over the block info of a 'ReachableSetup' (Haskell's
-- generator) or, in a quarter of the cases, of a chain from genesis and a
-- fork of it; some blocks removed in a third of the cases; bounds drawn
-- from the end point's ancestors, other blocks and fresh hashes.
genComputePath :: Gen (BlockInfoMap, StreamFrom TestBlock, StreamTo TestBlock)
genComputePath = do
  full <- frequency [(3, blockInfo <$> (arbitrary :: Gen (ReachableSetup TestBlock))), (1, genesisRooted)]
  vol <- frequency [(2, pure full), (1, dropSome 4 full)]
  let fullInfos = Map.elems full
      volInfos = Map.elems vol
  end <-
    frequency
      [ (6, biRealPoint <$> elementsOr (elements fullInfos) volInfos)
      , (1, biRealPoint <$> elements fullInfos)
      , (1, RealPoint <$> (SlotNo <$> choose (0, 200)) <*> freshHash full)
      ]
  let anc = ancestors full (realPointHash' end)
      ancOr = elementsOr (elements fullInfos)
  from <-
    frequency
      [ (2, pure (StreamFromExclusive GenesisPoint))
      , (3, StreamFromExclusive . biPoint <$> ancOr anc)
      , (1, StreamFromExclusive . biPoint <$> elements fullInfos)
      , (3, StreamFromInclusive . biRealPoint <$> ancOr anc)
      , (1, StreamFromInclusive . biRealPoint <$> elements fullInfos)
      , -- the right hash in the wrong slot
        (1, StreamFromInclusive . shiftSlot . biRealPoint <$> ancOr anc)
      , (1, StreamFromExclusive <$> (BlockPoint <$> (SlotNo <$> choose (0, 200)) <*> freshHash full))
      ]
  pure (vol, from, StreamToInclusive end)
 where
  realPointHash' (RealPoint _ h) = h
  shiftSlot (RealPoint (SlotNo s) h) = RealPoint (SlotNo (s + 1)) h

-- | A VolatileDB that still holds every block back to genesis, so that
-- 'computeReversePath' ends in 'StoppedAtGenesis': a chain from genesis
-- ('genChainHelper' with the current-chain body, as 'generateChain' makes
-- it) and one fork of it ('generateFork').
genesisRooted :: Gen BlockInfoMap
genesisRooted = sized $ \size -> do
  chain <- genChainHelper (pure currentChainBody) size Origin
  (_, forkHdrs) <- generateFork (chain, Nothing)
  pure (headersToBlockInfo (AF.toOldestFirst chain) <> headersToBlockInfo forkHdrs)

computePathCase :: Int -> Int -> A.Value
computePathCase seed size =
  A.object $
    caseHead seed size
      <> [ "block_info" .= blockInfoMapJ vol
         , "from" .= streamFromJ from
         , "to" .= streamToJ to
         , "result" .= pathJ (computePath (flip Map.lookup vol) from to)
         ]
 where
  (vol, from, to) = unGen genComputePath (mkQCGen seed) size

-- | (c) maximalCandidates over a chain and up to four forks of it, all made
-- by Haskell's 'generateChain' / 'generateFork', with some blocks removed in
-- a quarter of the cases.
genMaximalCandidates :: Gen (BlockInfoMap, Point TestBlock, Maybe Word64)
genMaximalCandidates = do
  (chain, mbAnchorHdr) <- generateChain
  nForks <- choose (0, 4)
  forks <- replicateM nForks (generateFork (chain, mbAnchorHdr))
  let full =
        headersToBlockInfo mbAnchorHdr
          <> headersToBlockInfo (AF.toOldestFirst chain)
          <> foldMap (headersToBlockInfo . snd) forks
  vol <- frequency [(3, pure full), (1, dropSome 6 full)]
  b <- frequency [(1, pure GenesisPoint), (6, elementsOr (pure GenesisPoint) (map biPoint (Map.elems vol)))]
  limit <- frequency [(3, pure Nothing), (1, Just <$> choose (0, 12))]
  pure (vol, b, limit)

maximalCandidatesCase :: Int -> Int -> A.Value
maximalCandidatesCase seed size =
  A.object $
    caseHead seed size
      <> [ "block_info" .= blockInfoMapJ vol
         , "successors" .= successorsJ succs
         , "b" .= pointJ b
         , "size_limit" .= limit
         , "result" .= map (map hashJ . NE.toList) result
         ]
 where
  (vol, b, limit) = unGen genMaximalCandidates (mkQCGen seed) size
  succs = successorMap vol
  result = maximalCandidates (\h -> Map.findWithDefault Set.empty h succs) limit b

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

-- | Case @i@ uses seed @seed0 + i@ and size @i mod sizes@ (QuickCheck's own
-- schedule for 100 tests is sizes 0..99).
emit :: (Int -> Int -> A.Value) -> Int -> Int -> Int -> IO ()
emit mk seed0 count sizes =
  forM_ [0 .. count - 1] $ \i ->
    BSL8.putStrLn (A.encode (mk (seed0 + i) (i `mod` sizes)))

usage :: IO a
usage = do
  hPutStrLn stderr $
    unlines
      [ "usage: storage-traces --version"
      , "       storage-traces version --json [ledgerdb-v2]"
      , "       storage-traces paths (is-reachable|is-reachable-extra|compute-path|maximal-candidates) SEED COUNT SIZES"
      , "       storage-traces ledgerdb-v2 (state-machine|negative|forks|invalid) SEED COUNT SIZES"
      , "       storage-traces tasty [TASTY-ARGS]   -- Haskell's own Paths test tree"
      , "       storage-traces tasty-ledgerdb [TASTY-ARGS]   -- Haskell's own LedgerDB StateMachine tree"
      , "       storage-traces version --json gc-schedule"
      , "       storage-traces gc-schedule SEED COUNT SIZES"
      , "       storage-traces tasty-gc-schedule [TASTY-ARGS]   -- Haskell's own GcSchedule tree"
      ]
  exitWith (ExitFailure 64)

main :: IO ()
main = do
  hSetBinaryMode stdout True
  args <- getArgs
  case args of
    ["--version"] -> do
      putStrLn ("storage-traces for cardano-node 11.2.4 (" <> compilerVersion <> ")")
      mapM_ (\(p, v) -> putStrLn (p <> " " <> v)) (linkedVersions <> ledgerDBVersions)
    -- pass 2: the packages of pass 1 and those the LedgerDB state machine adds
    -- (pass 1's metas record the plain form, so it stays as it was)
    ["version", "--json", "ledgerdb-v2"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "compiler" .= compilerVersion
          , "packages" .= Map.fromList (linkedVersions <> ledgerDBVersions)
          ]
    -- pass 4: the packages of pass 1 and those the GC schedule test adds
    ["version", "--json", "gc-schedule"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "compiler" .= compilerVersion
          , "packages" .= Map.fromList (linkedVersions <> gcScheduleVersions)
          ]
    ["version", "--json"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "compiler" .= compilerVersion
          , "packages" .= Map.fromList linkedVersions
          ]
    ["paths", kind, s, c, z] -> do
      mk <- case kind of
        "is-reachable" -> pure isReachableCase
        "is-reachable-extra" -> pure isReachableExtraCase
        "compute-path" -> pure computePathCase
        "maximal-candidates" -> pure maximalCandidatesCase
        _ -> usage
      emit mk (read s) (read c) (read z)
    ("ledgerdb-v2" : rest) -> ledgerDBMain rest
    ("gc-schedule" : rest) -> gcScheduleMain rest
    ("tasty" : rest) -> withArgs rest (Tasty.defaultMain tests)
    ("tasty-ledgerdb" : rest) -> withArgs rest (Tasty.defaultMain ledgerDBTests)
    ("tasty-gc-schedule" : rest) -> withArgs rest (Tasty.defaultMain gcScheduleTests)
    _ -> usage
