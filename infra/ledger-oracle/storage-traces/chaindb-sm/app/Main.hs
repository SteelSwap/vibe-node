{-# LANGUAGE CPP #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | chaindb-sm-traces: storage-traces pass 3, Haskell's own ChainDB
-- state machine as command/response traces (../../README.md,
-- "Storage-model traces", pass 3).
--
-- Everything that decides a command or a response is Haskell's, compiled
-- from ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4):
--
-- * the commands come from quickcheck-state-machine's own
--   'QSMS.generateCommands' over storage-test's state machine
--   ('SM.smUnused', @Test/Ouroboros/Storage/ChainDB/StateMachine.hs:2364-2378@:
--   'SM.generator', 'SM.precondition', 'SM.transition', 'SM.mock'), with
--   the security parameter from 'SM.genSecurityParam' (:2345-2350) and the
--   chunk size from @Arbitrary SmallChunkInfo@, exactly as
--   'SM.prop_sequential' draws them (:2380-2384);
-- * each response is the model's ('SM.lockstep' and 'SM.runPure',
--   :736-811, :1054-1100, over @Test/Ouroboros/Storage/ChainDB/Model.hs@);
-- * the same command list then runs against the real ChainDB
--   (@ouroboros-consensus@'s @ChainDB.Impl@, on fs-sim's in-memory file
--   system) through quickcheck-state-machine's 'QSM.runCommands'' with
--   storage-test's 'SM.semantics' and 'SM.postcondition', which requires every
--   real response to equal the model's (:1647-1674). 'runReal' is
--   'SM.runCmdsLockstep''s @test@ (:2410-2512) with the trace recorded. The
--   trace header says whether that run ended in 'QSM.Ok' with no leaked
--   handle or resource: only then are the recorded responses the real
--   ChainDB's too.
--
-- Two choices are this exporter's, not Haskell's, and the meta files record
-- them: the LoE is disabled (@LoEDisabled@, as half of Haskell's runs), and
-- the Peras commands (@AddPerasCert@, @AddPerasVote@,
-- @GetLatestPerasCertOnChainRound@) are not generated: 'noPeras' wraps
-- Haskell's generator in 'suchThat'. Peras is not active on any Cardano
-- network at cardano-node 11.2.4, and without Peras certificates chain
-- selection is by length, as on mainnet. Block bodies still carry
-- Haskell's random mock Peras certificates (@genBody@), which only change a
-- block's bytes.
--
-- This module only picks those options and writes JSON.
module Main (main) where

import Codec.Serialise (serialise)
import Control.Monad (forM_)
import Control.ResourceRegistry (closeRegistry, countResources, unsafeNewRegistry)
import qualified Data.Aeson as A
import Data.Aeson ((.=))
import qualified Data.ByteString.Lazy as BL
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Functor (($>))
import qualified Data.Map.Strict as Map
import Data.Maybe (isJust)
import Data.Version (showVersion)
import Data.Word (Word8)
import Numeric (showHex)
import Ouroboros.Consensus.Block
  ( ChainHash (..)
  , IsEBB (..)
  , Point
  , RealPoint (..)
  , blockHash
  , castPoint
  , pattern BlockPoint
  , pattern GenesisPoint
  )
import Ouroboros.Consensus.Config (configLedger)
import Ouroboros.Consensus.Config.SecurityParam (SecurityParam (..))
import Ouroboros.Consensus.Ledger.Tables (withLedgerTables)
import Ouroboros.Consensus.Ledger.Tables.Utils (emptyLedgerTables)
import Ouroboros.Consensus.Storage.ChainDB.API
  ( ChainDbError (..)
  , ChainType (..)
  , IteratorResult (..)
  , LoE (..)
  , UnknownRange (..)
  )
import Ouroboros.Consensus.Storage.Common (StreamFrom (..), StreamTo (..))
import qualified Ouroboros.Consensus.Storage.ImmutableDB as ImmutableDB
import Ouroboros.Consensus.Storage.ImmutableDB.Chunks.Internal (ChunkSize (..))
import Ouroboros.Consensus.Util.IOLike
import qualified Ouroboros.Network.AnchoredFragment as AF
import Ouroboros.Network.Block (ChainUpdate (..), MaxSlotNo (..))
import qualified Ouroboros.Network.Mock.Chain as Chain
import Ouroboros.Network.SizeInBytes (SizeInBytes (..))
import Cardano.Slotting.Block (BlockNo (..))
import Cardano.Slotting.Slot (EpochNo (..), SlotNo (..))
import Cardano.Ledger.BaseTypes (unNonZero)
import System.Environment (getArgs, withArgs)
import System.Exit (ExitCode (..), exitWith)
import System.Info (compilerName, fullCompilerVersion)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdout)
import qualified System.FS.Sim.MockFS as Mock
import qualified Test.Ouroboros.Storage.ChainDB.Model as DBM
import qualified Test.Ouroboros.Storage.ChainDB.StateMachine as SM
import Test.Ouroboros.Storage.TestBlock
  ( ChainLength (..)
  , EBB (..)
  , Header (..)
  , TestBlock (..)
  , TestBody (..)
  , TestBodyHash (..)
  , TestHeader (..)
  , TestHeaderHash (..)
  , testBlockToLazyByteString
  , testInitExtLedger
  )
import Test.QuickCheck (Gen, arbitrary, suchThat)
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Random (mkQCGen)
import qualified Test.StateMachine as QSM
import qualified Test.StateMachine.Sequential as QSMS
import qualified Test.StateMachine.Types as QSMT
import qualified Test.Tasty as Tasty
import Test.Util.ChainDB (NodeDBs (..), emptyNodeDBs)
import Test.Util.ChunkInfo (SmallChunkInfo (..))
import Test.Util.Tracer (recordingTracerIORef)

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("ouroboros-network", VERSION_ouroboros_network)
  , ("quickcheck-state-machine", VERSION_quickcheck_state_machine)
  , ("QuickCheck", VERSION_QuickCheck)
  , ("fs-sim", VERSION_fs_sim)
  , ("io-classes", VERSION_io_classes)
  , ("hashable", VERSION_hashable)
  , ("splitmix", VERSION_splitmix)
  , ("containers", VERSION_containers)
  , ("aeson", VERSION_aeson)
  , ("tasty", VERSION_tasty)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  JSON form (the README and every meta file repeat it)
-------------------------------------------------------------------------------}

type Blk = TestBlock

hex :: BL.ByteString -> A.Value
hex = A.toJSON . concatMap byte . BL.unpack
 where
  byte :: Word8 -> String
  byte w = let s = showHex w "" in if length s == 1 then '0' : s else s

hashJ :: TestHeaderHash -> A.Value
hashJ (TestHeaderHash h) = A.toJSON h

chainHashJ :: ChainHash Blk -> A.Value
chainHashJ GenesisHash = A.String "genesis"
chainHashJ (BlockHash h) = hashJ h

slotJ :: SlotNo -> A.Value
slotJ = A.toJSON . unSlotNo

pointJ :: Point Blk -> A.Value
pointJ GenesisPoint = A.String "origin"
pointJ (BlockPoint s h) = A.object ["slot" .= slotJ s, "hash" .= hashJ h]

realPointJ :: RealPoint Blk -> A.Value
realPointJ (RealPoint s h) = A.object ["slot" .= slotJ s, "hash" .= hashJ h]

-- | Every field of the block, and its disk encoding ('EncodeDisk' is
-- 'Serialise', @Test/Ouroboros/Storage/TestBlock.hs:873@).
blockJ :: Blk -> A.Value
blockJ blk@(TestBlock th body) =
  A.object
    [ "hash" .= hashJ (thHash th)
    , "prev" .= chainHashJ (castChainHash (thPrevHash th))
    , "body_hash" .= (let TestBodyHash b = thBodyHash th in b)
    , "slot" .= slotJ (thSlotNo th)
    , "block_no" .= unBlockNo (thBlockNo th)
    , "chain_length" .= (let ChainLength l = thChainLength th in l)
    , "ebb" .= case thIsEBB th of
        EBB e -> A.toJSON (unEpochNo e)
        RegularBlock -> A.Null
    , "fork_no" .= tbForkNo body
    , "is_valid" .= tbIsValid body
    , "has_peras_cert" .= isJust (tbPerasCert body)
    , "raw" .= hex (testBlockToLazyByteString blk)
    , "header_offset" .= (2 :: Int)
    , -- testBlockHeaderSize (TestBlock.hs:320-321), which is not exported
      "header_size" .= BL.length (serialise th)
    ]
 where
  castChainHash GenesisHash = GenesisHash
  castChainHash (BlockHash (TestHeaderHash h)) = BlockHash (TestHeaderHash h)

headerHashJ :: Header Blk -> A.Value
headerHashJ (TestHeader' th) = hashJ (thHash th)

-- | 'SM.AllComponents' (@StateMachine.hs:347-378@): what every follower and
-- iterator response carries.
componentsJ :: SM.AllComponents Blk -> A.Value
componentsJ (vblk, blk, hdr, rawBlk, rawHdr, h, s, isEBB, blkSize, hdrSize, _ctxt) =
  A.object
    [ "verified_block" .= hashJ (blockHash vblk)
    , "block" .= hashJ (blockHash blk)
    , "header" .= headerHashJ hdr
    , "raw_block" .= hex rawBlk
    , "raw_header" .= hex rawHdr
    , "hash" .= hashJ h
    , "slot" .= slotJ s
    , "is_ebb" .= case isEBB of IsEBB -> True; IsNotEBB -> False
    , "block_size" .= getSizeInBytes blkSize
    , "header_size" .= hdrSize
    ]

streamFromJ :: StreamFrom Blk -> A.Value
streamFromJ (StreamFromInclusive rp) = A.object ["inclusive" .= realPointJ rp]
streamFromJ (StreamFromExclusive p) = A.object ["exclusive" .= pointJ p]

streamToJ :: StreamTo Blk -> A.Value
streamToJ (StreamToInclusive rp) = A.object ["inclusive" .= realPointJ rp]

tagged :: A.Key -> String -> [(A.Key, A.Value)] -> A.Value
tagged key t rest = A.object ((key .= t) : rest)

cmdJ :: SM.Cmd Blk DBM.IteratorId DBM.FollowerId -> A.Value
cmdJ = \case
  SM.AddBlock blk (SM.Persistent gap) ->
    c "AddBlock" ["block" .= blockJ blk, "gap_blocks" .= length gap]
  SM.GetCurrentChain -> c "GetCurrentChain" []
  SM.GetTipBlock -> c "GetTipBlock" []
  SM.GetTipHeader -> c "GetTipHeader" []
  SM.GetTipPoint -> c "GetTipPoint" []
  SM.GetBlockComponent rp -> c "GetBlockComponent" ["point" .= realPointJ rp]
  SM.GetGCedBlockComponent rp -> c "GetGCedBlockComponent" ["point" .= realPointJ rp]
  SM.GetMaxSlotNo -> c "GetMaxSlotNo" []
  SM.GetIsValid rp -> c "GetIsValid" ["point" .= realPointJ rp]
  SM.Stream from to -> c "Stream" ["from" .= streamFromJ from, "to" .= streamToJ to]
  SM.UpdateLoE _ -> c "UpdateLoE" []
  SM.IteratorNext it -> c "IteratorNext" ["iterator" .= it]
  SM.IteratorNextGCed it -> c "IteratorNextGCed" ["iterator" .= it]
  SM.IteratorClose it -> c "IteratorClose" ["iterator" .= it]
  SM.NewFollower ct -> c "NewFollower" ["chain_type" .= chainTypeJ ct]
  SM.FollowerInstruction f -> c "FollowerInstruction" ["follower" .= f]
  SM.FollowerForward f pts -> c "FollowerForward" ["follower" .= f, "points" .= map pointJ pts]
  SM.FollowerClose f -> c "FollowerClose" ["follower" .= f]
  SM.Close -> c "Close" []
  SM.Reopen -> c "Reopen" []
  SM.PersistBlks -> c "PersistBlks" []
  SM.PersistBlksThenGC -> c "PersistBlksThenGC" []
  SM.UpdateLedgerSnapshots -> c "UpdateLedgerSnapshots" []
  SM.WipeVolatileDB -> c "WipeVolatileDB" []
  SM.AddPerasCert{} -> c "AddPerasCert" []
  SM.AddPerasVote{} -> c "AddPerasVote" []
  SM.GetLatestPerasCertOnChainRound -> c "GetLatestPerasCertOnChainRound" []
 where
  c = tagged "cmd"

chainTypeJ :: ChainType -> String
chainTypeJ SelectedChain = "SelectedChain"
chainTypeJ TentativeChain = "TentativeChain"

iterResultJ :: IteratorResult Blk (SM.AllComponents Blk) -> A.Value
iterResultJ = \case
  IteratorExhausted -> A.object ["tag" .= ("IteratorExhausted" :: String)]
  IteratorResult b -> A.object ["tag" .= ("IteratorResult" :: String), "value" .= componentsJ b]
  IteratorBlockGCed rp -> A.object ["tag" .= ("IteratorBlockGCed" :: String), "point" .= realPointJ rp]

unknownRangeJ :: UnknownRange Blk -> A.Value
unknownRangeJ (MissingBlock rp) = A.object ["tag" .= ("MissingBlock" :: String), "point" .= realPointJ rp]
unknownRangeJ (ForkTooOld from) = A.object ["tag" .= ("ForkTooOld" :: String), "from" .= streamFromJ from]

chainUpdateJ :: ChainUpdate Blk (SM.AllComponents Blk) -> A.Value
chainUpdateJ (AddBlock b) = A.object ["tag" .= ("AddBlock" :: String), "value" .= componentsJ b]
chainUpdateJ (RollBack p) = A.object ["tag" .= ("RollBack" :: String), "point" .= pointJ p]

errorJ :: ChainDbError Blk -> A.Value
errorJ = \case
  ClosedDBError _ -> A.object ["error" .= ("ClosedDBError" :: String)]
  ClosedFollowerError -> A.object ["error" .= ("ClosedFollowerError" :: String)]
  InvalidIteratorRange from to ->
    A.object
      [ "error" .= ("InvalidIteratorRange" :: String)
      , "from" .= streamFromJ from
      , "to" .= streamToJ to
      ]

respJ :: SM.Resp Blk DBM.IteratorId DBM.FollowerId -> A.Value
respJ (SM.Resp (Left e)) = errorJ e
respJ (SM.Resp (Right ok)) = case ok of
  SM.Unit () -> t "Unit" []
  SM.Chain frag ->
    t "Chain" ["anchor" .= pointJ (castPoint (AF.anchorPoint frag)), "hashes" .= map headerHashJ (AF.toOldestFirst frag)]
  SM.MbBlock mb -> t "MbBlock" ["hash" .= fmap (hashJ . blockHash) mb]
  SM.MbAllComponents mb -> t "MbAllComponents" ["value" .= fmap componentsJ mb]
  SM.MbGCedAllComponents (SM.MaybeGCedBlock _ mb) -> t "MbGCedAllComponents" ["value" .= fmap componentsJ mb]
  SM.MbHeader mh -> t "MbHeader" ["hash" .= fmap headerHashJ mh]
  SM.Point p -> t "Point" ["point" .= pointJ p]
  SM.IsValid (SM.IsValidResult _ v) -> t "IsValid" ["valid" .= v]
  SM.UnknownRange ur -> t "UnknownRange" ["range" .= unknownRangeJ ur]
  SM.Iter it -> t "Iter" ["iterator" .= it]
  SM.IterResult r -> t "IterResult" ["result" .= iterResultJ r]
  SM.IterResultGCed (SM.IteratorResultGCed _ r) -> t "IterResultGCed" ["result" .= iterResultJ r]
  SM.Flr f -> t "Flr" ["follower" .= f]
  SM.MbChainUpdate mu -> t "MbChainUpdate" ["update" .= fmap chainUpdateJ mu]
  SM.MbPoint mp -> t "MbPoint" ["point" .= fmap pointJ mp]
  SM.MaxSlot NoMaxSlotNo -> t "MaxSlot" ["slot" .= A.Null]
  SM.MaxSlot (MaxSlotNo s) -> t "MaxSlot" ["slot" .= slotJ s]
  SM.MbPerasRoundNo _ -> t "MbPerasRoundNo" []
  SM.PerasCertRes _ -> t "PerasCertRes" []
  SM.PerasVoteRes _ -> t "PerasVoteRes" []
 where
  t = tagged "tag"

{-------------------------------------------------------------------------------
  Generation
-------------------------------------------------------------------------------}

isPeras :: SM.At SM.Cmd Blk IO r -> Bool
isPeras (SM.At cmd) = case cmd of
  SM.AddPerasCert{} -> True
  SM.AddPerasVote{} -> True
  SM.GetLatestPerasCertOnChainRound -> True
  _ -> False

-- | Haskell's state machine, its generator restricted to non-Peras commands.
noPeras ::
  QSM.StateMachine (SM.Model Blk IO) (SM.At SM.Cmd Blk IO) IO (SM.At SM.Resp Blk IO) ->
  QSM.StateMachine (SM.Model Blk IO) (SM.At SM.Cmd Blk IO) IO (SM.At SM.Resp Blk IO)
noPeras machine =
  machine{QSMT.generator = \m -> (`suchThat` (not . isPeras)) <$> QSMT.generator machine m}

loe :: LoE ()
loe = LoEDisabled

machineFor ::
  SecurityParam ->
  ImmutableDB.ChunkInfo ->
  QSM.StateMachine (SM.Model Blk IO) (SM.At SM.Cmd Blk IO) IO (SM.At SM.Resp Blk IO)
machineFor k chunkInfo = noPeras (SM.smUnused loe k chunkInfo)

-- | One case, as 'SM.prop_sequential' draws it.
genCase :: Gen (SecurityParam, ImmutableDB.ChunkInfo, QSMT.Commands (SM.At SM.Cmd Blk IO) (SM.At SM.Resp Blk IO))
genCase = do
  k <- SM.genSecurityParam
  SmallChunkInfo chunkInfo <- arbitrary
  cmds <- QSMS.generateCommands (machineFor k chunkInfo) Nothing
  pure (k, chunkInfo, cmds)

{-------------------------------------------------------------------------------
  The real ChainDB ('SM.runCmdsLockstep''s @test@, StateMachine.hs:2410-2512)
-------------------------------------------------------------------------------}

-- | Whether the real ChainDB gave the model's response to every command
-- ('QSM.Ok'), leaked no file handle and left no registered resource, and
-- the 'QSM.Reason' as text.
runReal ::
  SecurityParam ->
  ImmutableDB.ChunkInfo ->
  QSMT.Commands (SM.At SM.Cmd Blk IO) (SM.At SM.Resp Blk IO) ->
  IO (Bool, String)
runReal k chunkInfo cmds = do
  threadRegistry <- unsafeNewRegistry
  iteratorRegistry <- unsafeNewRegistry
  (tracer, _getTrace) <- recordingTracerIORef
  varNextId <- uncheckedNewTVarM 0
  nodeDBs <- emptyNodeDBs
  varLoEFragment <- newTVarIO $ AF.Empty AF.AnchorGenesis
  let testCfg = SM.mkTestCfg k chunkInfo
      args =
        SM.mkArgs
          testCfg
          chunkInfo
          (testInitExtLedger (configLedger testCfg) `withLedgerTables` emptyLedgerTables)
          threadRegistry
          nodeDBs
          tracer
          (loe $> varLoEFragment)
  res <- bracket
    (SM.open args >>= newTVarIO)
    (\varDB -> readTVarIO varDB >>= SM.close)
    $ \varDB -> do
      let env =
            SM.ChainDBEnv
              { SM.varDB = varDB
              , SM.registry = iteratorRegistry
              , SM.varNextId = varNextId
              , SM.varVolatileDbFs = nodeDBsVol nodeDBs
              , SM.varLoEFragment = varLoEFragment
              , SM.args = args
              }
          sm' =
            noPeras $
              SM.sm
                loe
                env
                (SM.genBlk chunkInfo loe)
                (SM.genPerasBoostedBlk chunkInfo loe)
                testCfg
                (testInitExtLedger (configLedger testCfg))
      (_hist, _model, res) <- QSMS.runCommands' sm' cmds
      return res
  closeRegistry threadRegistry
  remainingCleanups <- countResources iteratorRegistry
  closeRegistry iteratorRegistry
  fses <- atomically $ traverse readTMVar nodeDBs
  let handles = map Mock.numOpenHandles [nodeDBsImm fses, nodeDBsVol fses, nodeDBsLgr fses]
  pure (res == QSM.Ok && remainingCleanups == 0 && all (== 0) handles, show res)

{-------------------------------------------------------------------------------
  The model walk
-------------------------------------------------------------------------------}

chainHashes :: Chain.Chain Blk -> [A.Value]
chainHashes = map (hashJ . blockHash) . Chain.toOldestFirst

-- | One JSON line per command: the command and the model's response
-- ('SM.lockstep', as 'SM.execCmds' steps it, StateMachine.hs:1925-1945), then
-- the model after it: its selected chain ('DBM.currentChain') and the
-- blocks of its ImmutableDB ('DBM.immutableDbChain'), each only when it
-- changed (null otherwise), the tip of its immutable prefix
-- ('DBM.immutableChain'), and whether the ChainDB is open.
walk ::
  SecurityParam ->
  SM.Model Blk IO QSM.Symbolic ->
  [QSMT.Command (SM.At SM.Cmd Blk IO) (SM.At SM.Resp Blk IO)] ->
  [A.Value]
walk k = go 0 Nothing Nothing
 where
  go :: Int -> Maybe [A.Value] -> Maybe [A.Value] -> SM.Model Blk IO QSM.Symbolic -> [QSMT.Command (SM.At SM.Cmd Blk IO) (SM.At SM.Resp Blk IO)] -> [A.Value]
  go _ _ _ _ [] = []
  go i prevChain prevImm m (QSMT.Command cmd resp _vars : rest) =
    line : go (i + 1) (Just chainNow) (Just immNow) m' rest
   where
    ev = SM.lockstep m cmd resp
    m' = SM.eventAfter ev
    dbm = SM.dbModel m'
    chainNow = chainHashes (DBM.currentChain dbm)
    immNow = chainHashes (DBM.immutableDbChain dbm)
    changed prev now = if prev == Just now then A.Null else A.toJSON now
    line =
      A.object
        [ "step" .= i
        , "cmd" .= cmdJ (SM.toMock m cmd)
        , "resp" .= respJ (SM.eventMockResp ev)
        , "chain" .= changed prevChain chainNow
        , "imm_db" .= changed prevImm immNow
        , "immutable_tip" .= pointJ (Chain.headPoint (DBM.immutableChain k dbm))
        , "open" .= DBM.isOpen dbm
        ]

traceCase :: Int -> Int -> Int -> IO ()
traceCase caseNo seed size = do
  let (k, chunkInfo, cmds) = unGen genCase (mkQCGen seed) size
      ImmutableDB.UniformChunkSize ChunkSize{chunkCanContainEBB, numRegularBlocks} = chunkInfo
      cs = QSMT.unCommands cmds
      steps = walk k (QSMT.initModel (machineFor k chunkInfo)) cs
  (realOk, reason) <- runReal k chunkInfo cmds
  BSL8.putStrLn . A.encode $
    A.object
      [ "case" .= caseNo
      , "seed" .= seed
      , "size" .= size
      , "k" .= unNonZero (maxRollbacks k)
      , "chunk_size" .= numRegularBlocks
      , "chunk_can_contain_ebb" .= chunkCanContainEBB
      , "loe" .= ("LoEDisabled" :: String)
      , "steps" .= length cs
      , "real_ok" .= realOk
      , "reason" .= reason
      ]
  forM_ steps (BSL8.putStrLn . A.encode)

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

usage :: IO a
usage = do
  hPutStrLn stderr $
    unlines
      [ "usage: chaindb-sm-traces --version"
      , "       chaindb-sm-traces version --json"
      , "       chaindb-sm-traces chaindb-sm SEED0 COUNT SIZES"
      , "       chaindb-sm-traces tasty [TASTY-ARGS]   -- Haskell's own ChainDB q-s-m tree"
      ]
  exitWith (ExitFailure 64)

main :: IO ()
main = do
  hSetBinaryMode stdout True
  args <- getArgs
  case args of
    ["--version"] -> do
      putStrLn ("chaindb-sm-traces for cardano-node 11.2.4 (" <> compilerVersion <> ")")
      mapM_ (\(p, v) -> putStrLn (p <> " " <> v)) linkedVersions
    ["version", "--json"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "compiler" .= compilerVersion
          , "packages" .= Map.fromList linkedVersions
          ]
    -- Case i (from 0) uses seed SEED0 + i and size i mod SIZES; it prints a
    -- header line and then one line per command.
    ["chaindb-sm", s, c, z] -> do
      let seed0 = read s
          count = read c
          sizes = read z
      forM_ [0 .. count - 1] $ \i -> traceCase i (seed0 + i) (i `mod` sizes)
    ("tasty" : rest) -> withArgs rest (Tasty.defaultMain SM.tests)
    _ -> usage
