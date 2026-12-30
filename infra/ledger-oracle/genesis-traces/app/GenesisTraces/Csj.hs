{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeFamilies #-}

-- | @genesis-traces csj-governor@ (T1(e), M7.0.16c): ChainSync jumping of
-- ouroboros-consensus 5.5.0.0
-- (@Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs@, J below,
-- linked), driven at its hook level over a handle collection under IOSim.
--
-- Each stdin case is a script (vibe.tools.oracle.csj_governor_cases): a
-- jump size, a TestBlock tree and a list of operations. A case runs in one
-- @runSimOrThrow@ with one 'newChainSyncClientHandleCollection'
-- (@Client/State.hs:144-174@). Each operation is one invocation of one of
-- J's entry points or hooks, in the transaction shape the ChainSync client
-- (@MiniProtocol/ChainSync/Client.hs@ at the pin) gives it. The sequences
-- are not all ones the client can make: some call a hook on a peer whose
-- @jgNextInstruction@ is still blocked, and some send @JumpTo@ or
-- @JumpToGoodPoint@ results to a dynamo or a disengaged peer. Every answer
-- is still J's own, from the state the earlier calls left:
--
-- * @register@: 'makeContext' (J:341-349) and 'registerClient' (J:842-863)
--   in one transaction with a fresh 'ChainSyncState' (Client.hs:404-410)
--   and jump-info TVar, the handle built as @acquireContext@ builds it
--   (Client.hs:441-457, with a no-op GDD kill and GSM callback as
--   @Genesis/Tests/LoE/CaughtUp.hs:215-238@ does); its event traced and
--   the hooks made with 'mkJumping' (J:286-312), as Client.hs:436-438 does;
-- * @unregister@: 'unregisterClient' (J:886-900), its event traced
--   (@releaseContext@, Client.hs:459-461);
-- * @set_candidate@: 'jgUpdateJumpInfo' (J:737-745 through J:309), the
--   candidate and the latest slot in one transaction (Client.hs:1153-1156);
-- * @next_instruction@: 'jgNextInstruction' (J:296-304; @nextInstruction@,
--   J:424-459), under @timeout 1@. For a jumper with no jump the first
--   transaction takes the read-only @Left@ path (J:446-448: it reads the
--   next-jump TVar and writes nothing), then 'BlockedOnJump' is traced and
--   the second transaction blocks in @retry@ (what the client waits on at
--   Client.hs:1270); the timeout aborts that transaction, so the blocked
--   call commits nothing and the result is @null@;
-- * @roll_forward@, @roll_backward@, @await_reply@, @jump_result@: the
--   'jgOnRollForward', 'jgOnRollBackward', 'jgOnAwaitReply' and
--   'jgProcessJumpResult' hooks (J:305-308; @onRollForward@ J:471-511,
--   @onRollBackward@ J:518-540, @onAwaitReply@ J:546-566,
--   @processJumpResult@ J:574-735), each one transaction then its trace;
-- * @rotate_dynamo@: 'rotateDynamo' (J:908-947).
--
-- After each operation the exporter reads every handle of the collection
-- (in 'cschcSeq' order) and writes the operation's result, the events
-- traced during it ('TraceEventCsj' and 'TraceEventDbf', J:1077-1099) and
-- every peer's 'ChainSyncJumpingState', next jump, jump info, candidate and
-- 'csLatestSlot'. A fragment is written whole (anchor and every block); a
-- 'JumpInfo' as its 'jTheirFragment', the only field J reads; a @Maybe@
-- jump info as @null@ or that fragment, which is never @null@. The jump
-- infos the script gives carry 'genesisPoint', an empty own fragment and
-- the header-state history of the empty chain ('HeaderStateHistory.fromChain',
-- as @test/consensus-test/Test/Consensus/MiniProtocol/ChainSync/CSJ.hs:126-131@
-- builds it): J never reads them.
--
-- Hashes are hex: the TestHash path (oldest fork number first), each fork
-- number as 8 big-endian bytes; a block's number is its path length
-- (TestBlock.hs:218-233). The exporter fails (exit 1) on a case whose
-- blocks are not a TestBlock tree with rising slots, whose fragments do
-- not chain from their anchors, whose points are not blocks of the tree or
-- whose operations name a peer that is not registered. Headers get their
-- slot times from 'attachTimeUsingTestConfig' (DensityDisconnect.hs:214-221).
--
-- The scripts never reach J's @error@ calls (J:495, :638, :656-657, :934);
-- the Python test replays them through vibe-node's port first
-- (tests/conformance/network/test_csj_governor_vectors.py).
module GenesisTraces.Csj (runCsjGovernor) where

import Cardano.Slotting.Slot (WithOrigin (..))
import Control.Monad (foldM, foldM_, forM, forM_, when)
import Control.Monad.Class.MonadTimer.SI (timeout)
import Control.Monad.IOSim (IOSim, runSimOrThrow)
import Control.Tracer (Tracer, mkTracer, traceWith)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import Data.Foldable (toList, traverse_)
import qualified Data.Map.Strict as Map
import Data.Maybe.Strict (StrictMaybe (..))
import qualified Data.Set as Set
import Data.Text (Text)
import qualified Data.Text as T
import Data.Word (Word64)
import GenesisTraces.Common (forEachInputLine, hashPath, showT)
import Numeric (readHex)
import Ouroboros.Consensus.Block (BlockNo (..), ChainHash (..), Header, HeaderHash, Point, SlotNo (..), getHeader)
import Ouroboros.Consensus.HeaderStateHistory (HeaderStateHistory)
import qualified Ouroboros.Consensus.HeaderStateHistory as HeaderStateHistory
import Ouroboros.Consensus.HeaderValidation (HeaderWithTime)
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client.Jumping
  ( ContextWith (handle)
  , Instruction (..)
  , JumpInstruction (..)
  , JumpResult (..)
  , Jumping (..)
  , TraceEventCsj (..)
  , TraceEventDbf (..)
  , makeContext
  , mkJumping
  , registerClient
  , rotateDynamo
  , unregisterClient
  )
import Ouroboros.Consensus.MiniProtocol.ChainSync.Client.State
  ( ChainSyncClientHandle (..)
  , ChainSyncClientHandleCollection (..)
  , ChainSyncJumpingJumperState (..)
  , ChainSyncJumpingState (..)
  , ChainSyncState (..)
  , DynamoInitState (..)
  , JumpInfo (..)
  , newChainSyncClientHandleCollection
  )
import Ouroboros.Consensus.Node.GsmState (GsmState (..))
import Ouroboros.Consensus.Util.IOLike
  ( STM
  , StrictTVar
  , atomically
  , modifyTVar
  , newTVar
  , newTVarIO
  , readTVar
  , readTVarIO
  , uncheckedNewTVarM
  , writeTVar
  )
import Ouroboros.Network.AnchoredFragment (AnchoredFragment)
import qualified Ouroboros.Network.AnchoredFragment as AF
import Ouroboros.Network.Block (blockHash, blockPoint, genesisPoint, pointHash, pointSlot)
import qualified Ouroboros.Network.Mock.Chain as MockChain
import Test.Consensus.Genesis.Tests.DensityDisconnect (attachTimeUsingTestConfig)
import Test.Util.Orphans.IOLike ()
import Test.Util.TestBlock
  ( TestBlock
  , TestHash
  , Validity (..)
  , singleNodeTestConfig
  , testHashFromList
  , testInitExtLedger
  , unsafeTestBlockWithPayload
  )
import Text.Printf (printf)

type HFrag = AnchoredFragment (HeaderWithTime TestBlock)

-- | A peer's context as 'registerClient' returns it (J's @PeerContext@,
-- J:335-339, a type synonym J does not export).
type PCtx s = ContextWith Text (ChainSyncClientHandle (IOSim s) TestBlock) (IOSim s) Text TestBlock

type Col s = ChainSyncClientHandleCollection Text (IOSim s) TestBlock

{-------------------------------------------------------------------------------
  Hashes, blocks and the case's tree
-------------------------------------------------------------------------------}

-- | A TestHash path as hex, each fork number as 8 big-endian bytes.
hexOfPath :: [Word64] -> Text
hexOfPath = T.pack . concatMap (\w -> printf "%016x" w :: String)

hexOfHash :: TestHash -> Text
hexOfHash = hexOfPath . hashPath

-- | The path a hex hash encodes: lower-case hex, a non-zero multiple of 16
-- digits (so every hex string reads back to one path only).
hexPath :: Text -> Maybe [Word64]
hexPath t
  | T.null t || T.length t `mod` 16 /= 0 || not (T.all (`elem` ("0123456789abcdef" :: String)) t) = Nothing
  | otherwise = mapM word (T.chunksOf 16 t)
 where
  word c = case readHex (T.unpack c) of
    [(w, "")] -> Just w
    _ -> Nothing

-- | A block of the case's tree: its path, slot and header.
data B = B {bPath :: [Word64], bSlot :: Word64, bHeader :: Header TestBlock}

type Tree = Map.Map Text B

parentHex :: B -> Maybe Text
parentHex B{bPath} = case bPath of
  [_] -> Nothing
  _ -> Just (hexOfPath (take (length bPath - 1) bPath))

-- | @[[hash, slot, block_no], ...]@: each hash a TestHash path, its block
-- number the path's length, every parent listed and at an earlier slot.
parseTree :: [(Text, Word64, Word64)] -> A.Parser Tree
parseTree rows = do
  bs <- mapM one rows
  let tree = Map.fromList bs
  when (Map.size tree /= length bs) $ fail "csj-governor: a block is listed twice"
  forM_ bs $ \(h, b) -> case parentHex b of
    Nothing -> pure ()
    Just ph -> case Map.lookup ph tree of
      Nothing -> fail ("csj-governor: the parent of " <> T.unpack h <> " is not listed")
      Just parent ->
        when (bSlot parent >= bSlot b) $
          fail ("csj-governor: " <> T.unpack h <> " is not after its parent's slot")
  pure tree
 where
  one (h, s, n) = case hexPath h of
    Nothing -> fail ("csj-governor: not a TestHash in hex: " <> T.unpack h)
    Just path
      | fromIntegral (length path) /= n ->
          fail ("csj-governor: the block number of " <> T.unpack h <> " is not its path length")
      | otherwise ->
          pure
            ( h
            , B
                { bPath = path
                , bSlot = s
                , bHeader = getHeader (unsafeTestBlockWithPayload (testHashFromList path) (SlotNo s) Valid ())
                }
            )

lookupB :: Tree -> Text -> A.Parser B
lookupB tree h = maybe (fail ("csj-governor: not a block of the case: " <> T.unpack h)) pure (Map.lookup h tree)

-- | @{"anchor": null | [slot, hash, block_no], "blocks": [hash, ...]}@,
-- each block the child of the one before it (of the anchor for the first),
-- with its slot time attached.
parseFrag :: Tree -> A.Value -> A.Parser HFrag
parseFrag tree = A.withObject "fragment" $ \o -> do
  manchor <- o .: "anchor" :: A.Parser (Maybe (Word64, Text, Word64))
  hashes <- o .: "blocks"
  anchorB <- forM manchor $ \(s, h, n) -> do
    b <- lookupB tree h
    when (bSlot b /= s || fromIntegral (length (bPath b)) /= n) $
      fail ("csj-governor: the anchor " <> T.unpack h <> " has another slot or block number")
    pure b
  bs <- mapM (lookupB tree) hashes
  let prevs = fmap (hexOfPath . bPath) anchorB : map (Just . hexOfPath . bPath) bs
  forM_ (zip prevs bs) $ \(prev, b) ->
    when (parentHex b /= prev) $ fail "csj-governor: a fragment's blocks do not chain from its anchor"
  let anchor = case anchorB of
        Nothing -> AF.AnchorGenesis
        Just b ->
          AF.Anchor (SlotNo (bSlot b)) (testHashFromList (bPath b)) (BlockNo (fromIntegral (length (bPath b))))
  pure (attachTimeUsingTestConfig (AF.fromOldestFirst anchor (map bHeader bs)))

-- | @null@ ('genesisPoint') or @[slot, hash]@, a block of the tree.
parsePoint :: Tree -> A.Value -> A.Parser (Point (Header TestBlock))
parsePoint tree = \case
  A.Null -> pure genesisPoint
  v -> do
    (s, h) <- A.parseJSON v :: A.Parser (Word64, Text)
    b <- lookupB tree h
    when (bSlot b /= s) $ fail ("csj-governor: the point " <> T.unpack h <> " has another slot")
    pure (blockPoint (bHeader b))

-- | The header-state history of the empty chain (CSJ.hs:126-131); J never
-- reads a jump info's history, but 'JumpInfo' is strict in it.
emptyHistory :: HeaderStateHistory TestBlock
emptyHistory = HeaderStateHistory.fromChain singleNodeTestConfig testInitExtLedger MockChain.Genesis

-- | A jump info whose fragment is the given one (what J reads, J:391-393,
-- :496-511, :667-709, :1001, :1006-1010).
mkJumpInfo :: HFrag -> JumpInfo TestBlock
mkJumpInfo frag =
  JumpInfo
    { jMostRecentIntersection = genesisPoint
    , jOurFragment = AF.Empty AF.AnchorGenesis
    , jTheirFragment = frag
    , jTheirHeaderStateHistory = emptyHistory
    }

{-------------------------------------------------------------------------------
  Cases
-------------------------------------------------------------------------------}

data Op
  = Register Text GsmState
  | Unregister Text
  | SetCandidate Text HFrag
  | NextInstruction Text
  | RollForward Text (Point (Header TestBlock))
  | RollBackward Text (WithOrigin SlotNo)
  | AwaitReply Text
  | ProcessJumpResult Text (JumpResult TestBlock)
  | RotateDynamo Text

data Case = Case {cId :: Int, cJumpSize :: Word64, cOps :: [Op]}

parseGsm :: Text -> A.Parser GsmState
parseGsm = \case
  "PreSyncing" -> pure PreSyncing
  "Syncing" -> pure Syncing
  "CaughtUp" -> pure CaughtUp
  g -> fail ("csj-governor: not a GsmState: " <> T.unpack g)

parseOp :: Tree -> A.Value -> A.Parser Op
parseOp tree = A.withObject "op" $ \o -> do
  kind <- o .: "op"
  p <- o .: "peer"
  case kind :: Text of
    "register" -> Register p <$> (o .: "gsm" >>= parseGsm)
    "unregister" -> pure (Unregister p)
    "set_candidate" -> SetCandidate p <$> (o .: "fragment" >>= parseFrag tree)
    "next_instruction" -> pure (NextInstruction p)
    "roll_forward" -> RollForward p <$> (o .: "point" >>= parsePoint tree)
    "roll_backward" -> RollBackward p . maybe Origin (At . SlotNo) <$> (o .: "slot" :: A.Parser (Maybe Word64))
    "await_reply" -> pure (AwaitReply p)
    "jump_result" -> do
      accepted <- o .: "accepted"
      ji <- mkJumpInfo <$> (o .: "fragment" >>= parseFrag tree)
      instr <-
        (o .: "kind" :: A.Parser Text) >>= \case
          "JumpTo" -> pure (JumpTo ji)
          "JumpToGoodPoint" -> pure (JumpToGoodPoint ji)
          k -> fail ("csj-governor: not a JumpInstruction: " <> T.unpack k)
      pure (ProcessJumpResult p (if accepted then AcceptedJump instr else RejectedJump instr))
    "rotate_dynamo" -> pure (RotateDynamo p)
    _ -> fail ("csj-governor: not an operation: " <> T.unpack kind)

opPeer :: Op -> Text
opPeer = \case
  Register p _ -> p
  Unregister p -> p
  SetCandidate p _ -> p
  NextInstruction p -> p
  RollForward p _ -> p
  RollBackward p _ -> p
  AwaitReply p -> p
  ProcessJumpResult p _ -> p
  RotateDynamo p -> p

-- | A peer registers once until it unregisters, and every operation but
-- @rotate_dynamo@ (which J answers for any peer, J:920-923) names a
-- registered peer.
checkPeers :: [Op] -> A.Parser ()
checkPeers = foldM_ go Set.empty
 where
  go registered op = case op of
    RotateDynamo _ -> pure registered
    Register p _
      | p `Set.member` registered -> fail ("csj-governor: " <> T.unpack p <> " is registered twice")
      | otherwise -> pure (Set.insert p registered)
    _
      | not (opPeer op `Set.member` registered) ->
          fail ("csj-governor: " <> T.unpack (opPeer op) <> " is not registered")
    Unregister p -> pure (Set.delete p registered)
    _ -> pure registered

parseCase :: A.Value -> A.Parser Case
parseCase = A.withObject "csj-governor case" $ \o -> do
  cId <- o .: "id"
  cJumpSize <- o .: "jump_size"
  tree <- o .: "blocks" >>= parseTree
  cOps <- o .: "ops" >>= mapM (parseOp tree)
  checkPeers cOps
  pure Case{cId, cJumpSize, cOps}

{-------------------------------------------------------------------------------
  JSON out
-------------------------------------------------------------------------------}

-- | @null@ for 'GenesisPoint', else @[slot, hash]@.
pointJ :: HeaderHash b ~ TestHash => Point b -> A.Value
pointJ p = case (pointSlot p, pointHash p) of
  (At (SlotNo s), BlockHash h) -> A.toJSON (s, hexOfHash h)
  _ -> A.Null

-- | A fragment in the input's form, @{"anchor": null | [slot, hash,
-- block_no], "blocks": [hash, ...]}@ (oldest first): J reads whole
-- fragments ('AF.splitAfterPoint', 'AF.dropNewest', 'AF.length',
-- 'AF.headSlot': J:688-710, :1001, :1006-1010), so all of it is recorded.
-- Never @null@, so a @Maybe@ slot's @null@ is always 'Nothing'.
fragJ :: HFrag -> A.Value
fragJ frag = A.object ["anchor" .= anchorJ (AF.anchor frag), "blocks" .= map (hexOfHash . blockHash) (AF.toOldestFirst frag)]
 where
  anchorJ :: AF.Anchor (HeaderWithTime TestBlock) -> A.Value
  anchorJ = \case
    AF.AnchorGenesis -> A.Null
    AF.Anchor (SlotNo s) h (BlockNo n) -> A.toJSON (s, hexOfHash h, n)

-- | A jump info as its 'jTheirFragment', the only field of it J reads (see
-- 'mkJumpInfo').
jiJ :: JumpInfo TestBlock -> A.Value
jiJ = fragJ . jTheirFragment

-- | A @Maybe@ jump info: @null@ is 'Nothing'; 'Just' is never @null@, even
-- for a jump info whose fragment is empty and anchored at genesis (what
-- @mkGoodJumpInfo@, J:672-678, makes of a genesis-anchored rejected jump).
maybeJiJ :: Maybe (JumpInfo TestBlock) -> A.Value
maybeJiJ = maybe A.Null jiJ

slotJ :: WithOrigin SlotNo -> A.Value
slotJ = \case
  Origin -> A.Null
  At (SlotNo s) -> A.toJSON s

-- | 'csLatestSlot': @null@ is 'SNothing'.
latestJ :: StrictMaybe (WithOrigin SlotNo) -> A.Value
latestJ = \case
  SNothing -> A.Null
  SJust Origin -> "origin"
  SJust (At (SlotNo s)) -> A.toJSON s

-- | 'ChainSyncJumpingState' (State.hs:216-306); the init states as 'show'.
stateJ :: ChainSyncJumpingState m TestBlock -> A.Value
stateJ = \case
  Dynamo ini lastJump ->
    A.object ["tag" .= ("Dynamo" :: Text), "init" .= dynInitJ ini, "last_jump_slot" .= slotJ lastJump]
  Objector ini good bad ->
    A.object ["tag" .= ("Objector" :: Text), "init" .= showT ini, "good" .= jiJ good, "bad" .= pointJ bad]
  Disengaged ini -> A.object ["tag" .= ("Disengaged" :: Text), "init" .= showT ini]
  Jumper _ js -> A.object ["tag" .= ("Jumper" :: Text), "state" .= jumperJ js]
 where
  dynInitJ = \case
    DynamoStarting ji -> A.object ["Starting" .= jiJ ji]
    DynamoStarted -> "Started"
  jumperJ = \case
    Happy ini lastAccepted ->
      A.object ["tag" .= ("Happy" :: Text), "init" .= showT ini, "last" .= maybeJiJ lastAccepted]
    LookingForIntersection good bad ->
      A.object ["tag" .= ("LookingForIntersection" :: Text), "good" .= jiJ good, "bad" .= jiJ bad]
    FoundIntersection ini good bad ->
      A.object
        ["tag" .= ("FoundIntersection" :: Text), "init" .= showT ini, "good" .= jiJ good, "bad" .= pointJ bad]

-- | 'Instruction' (J:358-366).
instructionJ :: Instruction TestBlock -> A.Value
instructionJ = \case
  RunNormally -> "RunNormally"
  Restart -> "Restart"
  JumpInstruction (JumpTo ji) -> A.object ["JumpTo" .= jiJ ji]
  JumpInstruction (JumpToGoodPoint ji) -> A.object ["JumpToGoodPoint" .= jiJ ji]

data Ev = EvCsj (TraceEventCsj Text TestBlock) | EvDbf (TraceEventDbf Text)

-- | 'TraceEventCsj' and 'TraceEventDbf' (J:1077-1099); reasons as 'show'.
eventJ :: Ev -> A.Value
eventJ = \case
  EvCsj (BecomingObjector prev) -> A.object ["BecomingObjector" .= prev]
  EvCsj BlockedOnJump -> "BlockedOnJump"
  EvCsj InitializedAsDynamo -> "InitializedAsDynamo"
  EvCsj (NoLongerDynamo new reason) -> A.object ["NoLongerDynamo" .= [A.toJSON new, showT reason]]
  EvCsj (NoLongerObjector new reason) -> A.object ["NoLongerObjector" .= [A.toJSON new, showT reason]]
  EvCsj (SentJumpInstruction p) -> A.object ["SentJumpInstruction" .= pointJ p]
  EvDbf (RotatedDynamo old new) -> A.object ["RotatedDynamo" .= [old, new]]

-- | Every handle of the collection, in 'cschcSeq' order.
snapshot :: Col s -> STM (IOSim s) [A.Pair]
snapshot col = do
  hs <- toList <$> cschcSeq col
  rows <- forM hs $ \(p, h) -> do
    st <- readTVar (cschJumping h)
    nextJump <- case st of
      Jumper var _ -> Just . maybeJiJ <$> readTVar var
      _ -> pure Nothing
    ji <- readTVar (cschJumpInfo h)
    cs <- readTVar (cschState h)
    pure (p, st, nextJump, ji, cs)
  pure
    [ "seq" .= [p | (p, _, _, _, _) <- rows]
    , "states" .= Map.fromList [(p, stateJ st) | (p, st, _, _, _) <- rows]
    , "next_jumps" .= Map.fromList [(p, v) | (p, _, Just v, _, _) <- rows]
    , "jump_infos" .= Map.fromList [(p, maybeJiJ ji) | (p, _, _, ji, _) <- rows]
    , "candidates" .= Map.fromList [(p, fragJ (csCandidate cs)) | (p, _, _, _, cs) <- rows]
    , "latest_slots" .= Map.fromList [(p, latestJ (csLatestSlot cs)) | (p, _, _, _, cs) <- rows]
    ]

{-------------------------------------------------------------------------------
  Running a case
-------------------------------------------------------------------------------}

data Env s = Env
  { eCol :: Col s
  , eJumpSize :: SlotNo
  , eEvents :: StrictTVar (IOSim s) [Ev]
  , eCsj :: Tracer (IOSim s) (TraceEventCsj Text TestBlock)
  , eDbf :: Tracer (IOSim s) (TraceEventDbf Text)
  }

type Peers s = Map.Map Text (PCtx s, Jumping (IOSim s) TestBlock)

-- | One operation (the module header says which call it is), then the step.
step :: Env s -> (Peers s, [A.Value]) -> Op -> IOSim s (Peers s, [A.Value])
step Env{eCol, eJumpSize, eEvents, eCsj, eDbf} (peers, acc) op = do
  atomically (writeTVar eEvents [])
  (peers', result) <- apply
  evs <- reverse <$> readTVarIO eEvents
  snap <- atomically (snapshot eCol)
  pure (peers', A.object (["result" .= result, "trace" .= map eventJ evs] <> snap) : acc)
 where
  -- checkPeers made every lookup safe.
  ctxOf p = fst (peers Map.! p)
  hooksOf p = snd (peers Map.! p)
  unit m = m >> pure (peers, A.Null)
  apply = case op of
    Register p gsm -> do
      csVar <-
        newTVarIO
          ChainSyncState{csCandidate = AF.Empty AF.AnchorGenesis, csLatestSlot = SNothing, csIdling = False}
      (pctx, mbEv) <- atomically $ do
        cschJumpInfo <- newTVar Nothing
        context <- makeContext eCol eJumpSize eCsj
        registerClient gsm context p csVar $ \cschJumping ->
          ChainSyncClientHandle
            { cschGDDKill = pure ()
            , cschOnGsmStateChanged = \_ _ -> pure ()
            , cschState = csVar
            , cschJumping
            , cschJumpInfo
            }
      traverse_ (traceWith eCsj) mbEv
      pure (Map.insert p (pctx, mkJumping pctx) peers, A.Null)
    Unregister p -> do
      mbEv <- atomically (unregisterClient (ctxOf p))
      traverse_ (traceWith eCsj) mbEv
      pure (Map.delete p peers, A.Null)
    SetCandidate p frag -> unit $ atomically $ do
      let csVar = cschState (handle (ctxOf p))
      jgUpdateJumpInfo (hooksOf p) (mkJumpInfo frag)
      modifyTVar csVar $ \cs -> cs{csCandidate = frag}
      modifyTVar csVar $ \cs -> cs{csLatestSlot = SJust (AF.headSlot frag)}
    NextInstruction p -> do
      r <- timeout 1 (jgNextInstruction (hooksOf p))
      pure (peers, maybe A.Null instructionJ r)
    RollForward p pt -> unit $ jgOnRollForward (hooksOf p) pt
    RollBackward p slot -> unit $ jgOnRollBackward (hooksOf p) slot
    AwaitReply p -> unit $ jgOnAwaitReply (hooksOf p)
    ProcessJumpResult p r -> unit $ jgProcessJumpResult (hooksOf p) r
    RotateDynamo p -> unit $ rotateDynamo eDbf eCol p

runCase :: Case -> IO A.Value
runCase Case{cId, cJumpSize, cOps} = pure $ runSimOrThrow $ do
  col <- atomically newChainSyncClientHandleCollection
  events <- uncheckedNewTVarM []
  let env =
        Env
          { eCol = col
          , eJumpSize = SlotNo cJumpSize
          , eEvents = events
          , eCsj = mkTracer $ \ev -> atomically (modifyTVar events (EvCsj ev :))
          , eDbf = mkTracer $ \ev -> atomically (modifyTVar events (EvDbf ev :))
          }
  (_, steps) <- foldM (step env) (Map.empty, []) cOps
  pure (A.object ["id" .= cId, "steps" .= reverse steps])

-- | @csj-governor@: scripts from stdin, one answer line each.
runCsjGovernor :: IO ()
runCsjGovernor = forEachInputLine parseCase runCase
