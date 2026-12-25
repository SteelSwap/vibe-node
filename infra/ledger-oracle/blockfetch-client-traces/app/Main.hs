{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE PatternSynonyms #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}
{-# LANGUAGE TypeFamilies #-}

-- | blockfetch-client-traces: runs ouroboros-network's own block-fetch client
-- ('blockFetchClient') and the 'ClientState' actions against scripted
-- servers, and ouroboros-consensus's own 'blockMatchesHeader' and
-- 'estimateBlockSize' on Cardano header/block pairs, and writes what they do
-- as one JSON line per input.
--
-- See ../README.md ("Block-fetch client traces", m7.7.9b). Every function
-- whose behaviour is recorded is the library's, linked from the
-- cardano-node 11.2.4 build plan (ouroboros-network 2.1.1.0,
-- ouroboros-consensus 5.5.0.0):
--
-- * @client@: 'blockFetchClient' (@Ouroboros.Network.BlockFetch.Client@) and
--   'addNewFetchRequest', 'newFetchClientStateVars', 'readFetchClientState'
--   (@Ouroboros.Network.BlockFetch.ClientState@), with the limits of
--   'calculatePeerFetchInFlightLimits'. The client runs in io-sim against a
--   non-pipelined scripted server, joined by typed-protocols'
--   'connectPipelined' with no interleaving choices (each reply is read
--   right after its request is sent). Every 'TraceFetchClientState' event is
--   recorded with the in-flight state and status it carries, and every
--   'addFetchedBlock' call; then the outcome (the exception, if any) and the
--   final 'FetchClientStateVars'.
-- * @golden@: 'decodeNodeToNode' of @Header (CardanoBlock StandardCrypto)@ and
--   @CardanoBlock StandardCrypto@ at 'CardanoNodeToNodeVersion2', then
--   'blockPoint' of each, 'blockMatchesHeader' (the hard fork combinator's,
--   @HardFork/Combinator/Block.hs:62-71@) and 'estimateBlockSize'
--   (@estimateHfcBlockSize@), each forced on its own so that a value that is
--   bottom is reported where it throws.
--
-- What this file adds: the header and block types 'H' and 'B' of the client
-- runs (a header names the body it expects; 'blockMatchesHeader' compares
-- that, as Shelley's compares the body hash), the scripted server, the JSON
-- reader and writer.
module Main (main) where

import Cardano.Chain.Slotting (EpochSlots (..))
import Cardano.Protocol.Crypto (StandardCrypto)
import Cardano.Slotting.Block (BlockNo (..))
import Cardano.Slotting.Slot (SlotNo (..), WithOrigin (..))
import qualified Codec.CBOR.Decoding as CBOR (Decoder)
import qualified Codec.CBOR.Read as CBOR (deserialiseFromBytes)
import Control.Concurrent.Class.MonadSTM
  ( atomically
  , modifyTVar
  , newTVarIO
  , readTVar
  , readTVarIO
  , writeTVar
  )
import Control.Exception (ErrorCall, SomeException, displayException, evaluate, fromException, try)
import Control.Monad (forM_, void, when)
import qualified Control.Monad.Class.MonadThrow as MT
import Control.Monad.IOSim (IOSim, runSim)
import Control.Tracer (Tracer, mkTracer, nullTracer)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.ByteString.Short as SBS
import qualified Data.Map.Strict as Map
import qualified Data.Set as Set
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Time.Calendar (fromGregorian)
import Data.Time.Clock (DiffTime, UTCTime (..), picosecondsToDiffTime)
import Data.Maybe (isJust)
import Data.Version (showVersion)
import Data.Word (Word32, Word64)
import Network.TypedProtocol.Peer.Server (Server, pattern Await, pattern Done, pattern Yield)
import Network.TypedProtocol.Core (IsPipelined (NonPipelined))
import Network.TypedProtocol.Proofs (connectPipelined)
import qualified Ouroboros.Consensus.Block as CB
import Ouroboros.Consensus.Byron.Ledger (CodecConfig (ByronCodecConfig))
import Ouroboros.Consensus.Cardano.Block (CardanoBlock, CardanoHeader, CodecConfig (CardanoCodecConfig))
import Ouroboros.Consensus.Cardano.Node (pattern CardanoNodeToNodeVersion2)
import Ouroboros.Consensus.HardFork.Combinator (Header (HardForkHeader), HardForkBlock (HardForkBlock), OneEraBlock (..), OneEraHash (..), OneEraHeader (..))
import Ouroboros.Consensus.HardFork.Combinator.Abstract.SingleEraBlock (eraIndexFromNS, eraIndexToInt)
import Ouroboros.Consensus.Node.Run (SerialiseNodeToNodeConstraints (estimateBlockSize))
import Ouroboros.Consensus.Node.Serialisation (decodeNodeToNode)
import Ouroboros.Consensus.Shelley.Ledger (CodecConfig (ShelleyCodecConfig))
import Ouroboros.Consensus.Shelley.Ledger.SupportsProtocol ()
import Ouroboros.Network.AnchoredFragment (AnchoredFragment)
import qualified Ouroboros.Network.AnchoredFragment as AF
import Ouroboros.Network.Block
  ( HasHeader (..)
  , HeaderFields (..)
  , HeaderHash
  , MaxSlotNo (..)
  , Point (..)
  , StandardHash
  , blockPoint
  , castHeaderFields
  )
import qualified Ouroboros.Network.Block as Block
import qualified Ouroboros.Network.Point as P
import Ouroboros.Network.BlockFetch.Client (BlockFetchProtocolFailure, blockFetchClient)
import Ouroboros.Network.BlockFetch.ClientState
  ( FetchClientContext (..)
  , FetchClientPolicy (..)
  , FetchRequest (..)
  , IsIdle (..)
  , PeerFetchInFlight (..)
  , PeerFetchStatus (..)
  , TraceFetchClientState (..)
  , addNewFetchRequest
  , newFetchClientStateVars
  , readFetchClientState
  )
import Ouroboros.Network.BlockFetch.DeltaQ (PeerFetchInFlightLimits (..))
import Ouroboros.Network.ControlMessage (ControlMessage (..))
import Ouroboros.Network.DeltaQ (PeerGSV (..), ballisticGSV, degenerateDistribution)
import Ouroboros.Network.Protocol.BlockFetch.Type
import Ouroboros.Network.SizeInBytes (SizeInBytes (..))
import Control.Monad.Class.MonadTime.SI (Time (..))
import System.Environment (getArgs)
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdin, stdout)
import System.Info (compilerName, fullCompilerVersion)

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-network", VERSION_ouroboros_network)
  , ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("typed-protocols", VERSION_typed_protocols)
  , ("io-sim", VERSION_io_sim)
  , ("io-classes", VERSION_io_classes)
  , ("contra-tracer", VERSION_contra_tracer)
  , ("cborg", VERSION_cborg)
  , ("aeson", VERSION_aeson)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  The header and block types of the client runs
-------------------------------------------------------------------------------}

-- | A header: point, block number, parent, the size 'blockFetchSize'
-- answers, and the body it names.
data H = H
  { hHash :: !Int
  , hSlot :: !Word64
  , hNo :: !Word64
  , hPrev :: !(Maybe Int)
  , hSize :: !Word32
  , hBody :: !Int
  }
  deriving (Show, Eq)

-- | A block: the header it carries and its body.
data B = B
  { bHeader :: !H
  , bBody :: !Int
  }
  deriving (Show, Eq)

type instance HeaderHash H = Int
type instance HeaderHash B = Int

instance StandardHash H
instance StandardHash B

instance HasHeader H where
  getHeaderFields h =
    HeaderFields
      { headerFieldSlot = SlotNo (hSlot h)
      , headerFieldBlockNo = BlockNo (hNo h)
      , headerFieldHash = hHash h
      }

instance HasHeader B where
  getHeaderFields = castHeaderFields . getHeaderFields . bHeader

{-------------------------------------------------------------------------------
  Input of a client case
-------------------------------------------------------------------------------}

data Reply = RNoBlocks | RBatch [(Int, Int)]

data Req = Req
  { rAfter :: Maybe Int
  , rRequest :: FetchRequest H
  }

data Case = Case
  { cId :: Int
  , cHeaders :: Map.Map Int H
  , cGSV :: PeerGSV
  , cRequests :: [Req]
  , cReplies :: [Reply]
  }

parseHeader :: A.Value -> A.Parser H
parseHeader v = do
  (h, s, n, p, sz, body) <- A.parseJSON v
  pure (H h s n p sz body)

parseAnchor :: Maybe (Word64, Int, Word64) -> AF.Anchor H
parseAnchor = \case
  Nothing -> AF.AnchorGenesis
  Just (s, h, n) -> AF.Anchor (SlotNo s) h (BlockNo n)

lookupH :: Map.Map Int H -> Int -> A.Parser H
lookupH hs h = maybe (fail ("unknown header " <> show h)) pure (Map.lookup h hs)

parseFragment :: Map.Map Int H -> A.Value -> A.Parser (AnchoredFragment H)
parseFragment hs = A.withObject "fragment" $ \o -> do
  anchor <- parseAnchor <$> o .: "anchor"
  blocks <- o .: "blocks" >>= mapM (lookupH hs)
  pure (AF.fromOldestFirst anchor blocks)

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

parseReq :: Map.Map Int H -> A.Value -> A.Parser Req
parseReq hs = A.withObject "request" $ \o -> do
  after <- o .: "after"
  frags <- o .: "fragments" >>= mapM (parseFragment hs)
  pure (Req after (FetchRequest frags))

parseReply :: A.Value -> A.Parser Reply
parseReply = A.withObject "reply" $ \o ->
  (o .: "tag" :: A.Parser String) >>= \case
    "noblocks" -> pure RNoBlocks
    "batch" -> RBatch <$> o .: "blocks"
    t -> fail ("unknown reply " <> t)

parseCase :: A.Value -> A.Parser Case
parseCase = A.withObject "case" $ \o -> do
  hdrs <- o .: "headers" >>= mapM parseHeader
  let hs = Map.fromList [(hHash h, h) | h <- hdrs]
  Case
    <$> o .: "id"
    <*> pure hs
    <*> (o .: "gsv" >>= parseGSV)
    <*> (o .: "requests" >>= mapM (parseReq hs))
    <*> (o .: "replies" >>= mapM parseReply)

{-------------------------------------------------------------------------------
  Output
-------------------------------------------------------------------------------}

pointJ :: Point H -> A.Value
pointJ (Point Origin) = A.Null
pointJ (Point (At (P.Block (SlotNo s) h))) = A.toJSON (s, h)

pointsJ :: Set.Set (Point H) -> A.Value
pointsJ = A.toJSON . map pointJ . Set.toAscList

anchorJ :: AF.Anchor H -> A.Value
anchorJ = \case
  AF.AnchorGenesis -> A.Null
  AF.Anchor (SlotNo s) h (BlockNo n) -> A.toJSON (s, h, n)

fragJ :: AnchoredFragment H -> A.Value
fragJ f = A.object ["anchor" .= anchorJ (AF.anchor f), "blocks" .= map hHash (AF.toOldestFirst f)]

requestJ :: FetchRequest H -> A.Value
requestJ (FetchRequest fs) = A.toJSON (map fragJ fs)

maxSlotJ :: MaxSlotNo -> A.Value
maxSlotJ = \case
  NoMaxSlotNo -> A.Null
  MaxSlotNo (SlotNo s) -> A.toJSON s

inflightJ :: PeerFetchInFlight H -> A.Value
inflightJ i =
  A.object
    [ "reqs" .= peerFetchReqsInFlight i
    , "bytes" .= getSizeInBytes (peerFetchBytesInFlight i)
    , "blocks" .= pointsJ (peerFetchBlocksInFlight i)
    , "max_slot" .= maxSlotJ (peerFetchMaxSlotNo i)
    ]

statusJ :: PeerFetchStatus H -> A.Value
statusJ = \case
  PeerFetchStatusShutdown -> A.object ["tag" .= ("shutdown" :: String)]
  PeerFetchStatusStarting -> A.object ["tag" .= ("starting" :: String)]
  PeerFetchStatusAberrant -> A.object ["tag" .= ("aberrant" :: String)]
  PeerFetchStatusBusy -> A.object ["tag" .= ("busy" :: String)]
  PeerFetchStatusReady bs idle ->
    A.object ["tag" .= ("ready" :: String), "blocks" .= pointsJ bs, "idle" .= (idle == IsIdle)]

limitsJ :: PeerFetchInFlightLimits -> A.Value
limitsJ l =
  A.toJSON
    ( getSizeInBytes (inFlightBytesLowWatermark l)
    , getSizeInBytes (inFlightBytesHighWatermark l)
    )

rangeJ :: ChainRange (Point H) -> A.Value
rangeJ (ChainRange a b) = A.toJSON [pointJ a, pointJ b]

-- | The event with the state it carries. Times ('NominalDiffTime') are left out.
eventJ :: TraceFetchClientState H -> A.Value
eventJ = \case
  AddedFetchRequest r i l s -> ev "added" ["request" .= requestJ r, "inflight" .= inflightJ i, "limits" .= limitsJ l, "status" .= statusJ s]
  AcknowledgedFetchRequest r -> ev "acknowledged" ["request" .= requestJ r]
  SendFetchRequest f _ -> ev "send" ["fragment" .= fragJ f]
  StartedFetchBatch r i l s -> ev "started" ["range" .= rangeJ r, "inflight" .= inflightJ i, "limits" .= limitsJ l, "status" .= statusJ s]
  CompletedBlockFetch p i l s _ sz -> ev "completed_block" ["point" .= pointJ p, "inflight" .= inflightJ i, "limits" .= limitsJ l, "status" .= statusJ s, "size" .= getSizeInBytes sz]
  CompletedFetchBatch r i l s -> ev "completed_batch" ["range" .= rangeJ r, "inflight" .= inflightJ i, "limits" .= limitsJ l, "status" .= statusJ s]
  RejectedFetchBatch r i l s -> ev "rejected" ["range" .= rangeJ r, "inflight" .= inflightJ i, "limits" .= limitsJ l, "status" .= statusJ s]
  ClientTerminating n -> ev "terminating" ["outstanding" .= n]
 where
  ev :: String -> [A.Pair] -> A.Value
  ev tag rest = A.object (("ev" .= tag) : rest)

isReceiverEvent :: TraceFetchClientState H -> Bool
isReceiverEvent = \case
  StartedFetchBatch {} -> True
  CompletedBlockFetch {} -> True
  CompletedFetchBatch {} -> True
  RejectedFetchBatch {} -> True
  _ -> False

isAck :: TraceFetchClientState H -> Bool
isAck = \case
  AcknowledgedFetchRequest {} -> True
  _ -> False

{-------------------------------------------------------------------------------
  The scripted server
-------------------------------------------------------------------------------}

type BF = BlockFetch B (Point B)

-- | Answers each 'MsgRequestRange' with the next reply of the script
-- ('MsgNoBlocks' once the script is used up); ends on 'MsgClientDone'.
serverIdle :: Map.Map Int H -> [Reply] -> Server BF 'NonPipelined 'BFIdle (IOSim s) ()
serverIdle hs replies = Await $ \msg -> case msg of
  MsgRequestRange _ -> case replies of
    [] -> Yield MsgNoBlocks (serverIdle hs [])
    (r : rs) -> serverReply hs r rs
  MsgClientDone -> Done ()

serverReply :: forall s. Map.Map Int H -> Reply -> [Reply] -> Server BF 'NonPipelined 'BFBusy (IOSim s) ()
serverReply hs RNoBlocks rs = Yield MsgNoBlocks (serverIdle hs rs)
serverReply hs (RBatch bs) rs = Yield MsgStartBatch (go bs)
 where
  go :: [(Int, Int)] -> Server BF 'NonPipelined 'BFStreaming (IOSim s) ()
  go [] = Yield MsgBatchDone (serverIdle hs rs)
  go ((h, body) : rest) = case Map.lookup h hs of
    Just hdr -> Yield (MsgBlock (B hdr body)) (go rest)
    Nothing -> error ("unknown block header " <> show h)

{-------------------------------------------------------------------------------
  Running one client case
-------------------------------------------------------------------------------}

-- | The fixed forge time 'headerForgeUTCTime' answers (the delay is not recorded).
forgeTime :: UTCTime
forgeTime = UTCTime (fromGregorian 2026 1 1) 0

outcomeJ :: SomeException -> A.Value
outcomeJ e = case fromException e :: Maybe BlockFetchProtocolFailure of
  Just f -> A.toJSON (show f)
  Nothing -> A.toJSON ("other: " <> displayException e)

runClient :: forall s. Case -> IOSim s A.Value
runClient c = do
  vars <- atomically newFetchClientStateVars
  ctrl <- newTVarIO Continue
  evsVar <- newTVarIO ([] :: [A.Value])
  storedVar <- newTVarIO ([] :: [A.Value])
  recvVar <- newTVarIO (0 :: Int)
  pendingVar <- newTVarIO [r | r@Req {rAfter = Just _} <- cRequests c]
  let size = SizeInBytes . hSize
      addReq :: Tracer (IOSim s) (TraceFetchClientState H) -> FetchRequest H -> IOSim s ()
      addReq tr r = void (addNewFetchRequest tr size r (cGSV c) vars)
      tracer :: Tracer (IOSim s) (TraceFetchClientState H)
      tracer = mkTracer $ \e -> do
        atomically $ modifyTVar evsVar (eventJ e :)
        when (isReceiverEvent e) $ do
          n <- atomically $ do
            k <- readTVar recvVar
            writeTVar recvVar (k + 1)
            pure k
          due <- atomically $ do
            p <- readTVar pendingVar
            let (now, later) = (filter ((== Just n) . rAfter) p, filter ((/= Just n) . rAfter) p)
            writeTVar pendingVar later
            pure now
          forM_ due (addReq tracer . rRequest)
        when (isAck e) $ do
          p <- readTVarIO pendingVar
          when (null p) $ atomically (writeTVar ctrl Terminate)
      policy =
        FetchClientPolicy
          { blockFetchSize = size
          , blockMatchesHeader = \h b -> if hBody h == bBody b then Just b else Nothing
          , addFetchedBlock = \p _ -> atomically (modifyTVar storedVar (pointJ (Block.castPoint p) :))
          , headerForgeUTCTime = const forgeTime
          }
      ctx =
        FetchClientContext
          { fetchClientCtxTracer = tracer
          , fetchClientCtxPolicy = policy
          , fetchClientCtxStateVars = vars
          }
  forM_ [r | r@Req {rAfter = Nothing} <- cRequests c] (addReq tracer . rRequest)
  result <-
    tryAll
      ( connectPipelined
          []
          (blockFetchClient (0 :: Int) (readTVar ctrl) nullTracer ctx)
          (serverIdle (cHeaders c) (cReplies c))
      )
  (status, inflight, _) <- atomically (readFetchClientState vars)
  evs <- reverse <$> readTVarIO evsVar
  stored <- reverse <$> readTVarIO storedVar
  pure $
    A.object
      [ "id" .= cId c
      , "events" .= evs
      , "stored" .= stored
      , "outcome" .= either outcomeJ (const (A.toJSON ("done" :: String))) result
      , "final" .= A.object ["status" .= statusJ status, "inflight" .= inflightJ inflight]
      ]

tryAll :: IOSim s a -> IOSim s (Either SomeException a)
tryAll = MT.try

runClientCase :: Case -> A.Value
runClientCase c = case runSim (runClient c) of
  Right v -> v
  Left failure -> A.object ["id" .= cId c, "outcome" .= ("sim: " <> show failure)]

{-------------------------------------------------------------------------------
  Golden mode: Cardano header/block pairs
-------------------------------------------------------------------------------}

-- | The Cardano codec config; only Byron's takes a parameter (epoch slots).
codecConfig :: Word64 -> CodecConfig (CardanoBlock StandardCrypto)
codecConfig epochSlots =
  CardanoCodecConfig
    (ByronCodecConfig (EpochSlots epochSlots))
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig
    ShelleyCodecConfig

full :: (forall s. CBOR.Decoder s a) -> BSL.ByteString -> Either String a
full dec bytes = case CBOR.deserialiseFromBytes dec bytes of
  Left err -> Left ("decode: " <> show err)
  Right (rest, x)
    | BSL.null rest -> Right x
    | otherwise -> Left ("leftover: " <> show (BSL.length rest))

-- | Evaluate a value in full (its JSON rendering); report the exception if
-- it is bottom, and whether it is an 'ErrorCall' (a pure @error@).
forced :: (a -> A.Value) -> a -> IO A.Value
forced f x = do
  r <- try (evaluate (A.encode (f x)) >>= \bs -> evaluate (BSL.length bs) >> pure (f x))
  pure $ case r of
    Right v -> A.object ["ok" .= True, "value" .= v]
    Left (e :: SomeException) -> excJ e

excJ :: SomeException -> A.Value
excJ e =
  A.object
    [ "ok" .= False
    , "error" .= displayException e
    , "error_call" .= isJust (fromException e :: Maybe ErrorCall)
    ]

cardanoPointJ :: Point (CardanoBlock StandardCrypto) -> A.Value
cardanoPointJ (Point Origin) = A.Null
cardanoPointJ (Point (At (P.Block (SlotNo s) h))) =
  A.toJSON (s, TE.decodeUtf8 (B16.encode (SBS.fromShort (getOneEraHash h))))

goldenCase :: A.Value -> IO A.Value
goldenCase v = case A.parseEither req v of
  Left err -> pure (A.object ["error" .= err])
  Right (i, hdrBytes, blkBytes, epochSlots) -> do
    let ccfg = codecConfig epochSlots
        hdrE = full (decodeNodeToNode ccfg CardanoNodeToNodeVersion2) hdrBytes :: Either String (CardanoHeader StandardCrypto)
        blkE = full (decodeNodeToNode ccfg CardanoNodeToNodeVersion2) blkBytes :: Either String (CardanoBlock StandardCrypto)
    hdrR <- try (evaluate hdrE)
    blkR <- try (evaluate blkE)
    case (hdrR, blkR) of
      (Left (e :: SomeException), _) -> pure (A.object ["id" .= i, "header_decode" .= excJ e])
      (_, Left (e :: SomeException)) -> pure (A.object ["id" .= i, "block_decode" .= excJ e])
      (Right (Left e), _) -> pure (A.object ["id" .= i, "header_decode" .= e])
      (_, Right (Left e)) -> pure (A.object ["id" .= i, "block_decode" .= e])
      (Right (Right hdr), Right (Right blk)) -> do
        let HardForkHeader (OneEraHeader hns) = hdr
            HardForkBlock (OneEraBlock bns) = blk
        hp <- forced cardanoPointJ (Block.castPoint (blockPoint hdr))
        bp <- forced cardanoPointJ (blockPoint blk)
        m <- forced A.toJSON (CB.blockMatchesHeader hdr blk)
        sz <- forced (A.toJSON . getSizeInBytes) (estimateBlockSize hdr)
        pure $
          A.object
            [ "id" .= i
            , "header_era" .= eraIndexToInt (eraIndexFromNS hns)
            , "block_era" .= eraIndexToInt (eraIndexFromNS bns)
            , "header_point" .= hp
            , "block_point" .= bp
            , "matches" .= m
            , "size" .= sz
            ]
 where
  req = A.withObject "pair" $ \o -> do
    i <- o .: "id" :: A.Parser Int
    h <- o .: "header" >>= unhex
    b <- o .: "block" >>= unhex
    es <- o .: "byron_epoch_slots"
    pure (i, BSL.fromStrict h, BSL.fromStrict b, es)
  unhex :: T.Text -> A.Parser BS.ByteString
  unhex t = either (fail . ("not hex: " <>)) pure (B16.decode (TE.encodeUtf8 t))

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

usage :: IO a
usage = do
  hPutStrLn stderr "usage: blockfetch-client-traces (--version | client | golden)  (JSON lines on stdin)"
  exitWith (ExitFailure 2)

main :: IO ()
main = do
  hSetBinaryMode stdin True
  hSetBinaryMode stdout True
  getArgs >>= \case
    ["--version"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "exporter" .= ("blockfetch-client-traces" :: String)
          , "compiler" .= compilerVersion
          , "linked" .= Map.fromList linkedVersions
          ]
    ["client"] -> eachLine $ \v -> case A.parseEither parseCase v of
      Left err -> hPutStrLn stderr ("bad case: " <> err) >> exitWith (ExitFailure 1)
      Right c -> BSL8.putStrLn (A.encode (runClientCase c))
    ["golden"] -> eachLine $ \v -> goldenCase v >>= BSL8.putStrLn . A.encode
    _ -> usage
 where
  eachLine k = do
    input <- BS.getContents
    forM_ (filter (not . BS.null) (BS8.lines input)) $ \l ->
      case A.eitherDecodeStrict l of
        Left err -> hPutStrLn stderr ("bad JSON: " <> err) >> exitWith (ExitFailure 1)
        Right v -> k v
