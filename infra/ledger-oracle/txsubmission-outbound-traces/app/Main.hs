{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE GADTs #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RankNTypes #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | txsubmission-outbound-traces: runs ouroboros-network's own tx-submission
-- outbound side ('txSubmissionOutbound') on scripted request sequences and
-- writes what it answers, one JSON line per case.
--
-- See ../README.md ("Tx-submission outbound traces", m7.7.11a). Every
-- function whose behaviour is recorded is the library's, linked from the
-- cardano-node 11.2.4 build plan (ouroboros-network 2.1.1.0):
-- 'txSubmissionOutbound' (@Ouroboros.Network.TxSubmission.Outbound@), its
-- 'TxSubmissionProtocolError' and their 'displayException' texts, and
-- 'getReader' of @Ouroboros.Network.TxSubmission.Mempool.Simple@ over
-- 'Mempool.new'. The control message is a 'TVar' read as
-- 'ControlMessageSTM', so 'timeoutWithControlMessage' sees 'Terminate' as
-- the node does.
--
-- The client is driven directly through its 'ClientStIdle' record, as the
-- library's own test 'runRequests' does
-- (@Test/Ouroboros/Network/TxSubmission/Outbound.hs:136-170@), under
-- 'runSim'. A case is a mempool (txs @(txid, size)@ at indices @0 .. n-1@),
-- a window @max_unacked@ and steps:
--
-- * @ids@: 'recvMsgRequestTxIds' (blocking or not, @ack@, @req@). Its
--   optional @then@ mutations are applied in ONE transaction by a forked
--   thread after @threadDelay 1@ (simulated time): while a blocking request
--   waits, they wake it; otherwise they apply after the reply. The next step
--   runs once they are applied.
-- * @txs@: 'recvMsgRequestTxs'.
-- * @add@, @remove@, @readd@, @terminate@: one transaction on the mempool
--   'TVar' (as the library's tests @modifyTVar@ it) or the control 'TVar'.
--   @add@ appends under fresh indices, @remove@ drops every entry of the
--   txids, @readd@ moves the txids' entries to the end under fresh indices
--   (the test's 'reAddAnnounced' 'reAdd', Outbound.hs test:367-379).
--
-- Output per step: @{"ids": [[txid, size]], "waited": b}@,
-- @{"done": true, "waited": b}@ (@waited@: the reply came after simulated
-- time passed, that is after the @then@ mutations woke a blocking wait),
-- @{"txs": [[txid, size]]}@, @{"ok": true}@, or
-- @{"error": constructor, "show": .., "display": ..}@ which ends the case.
module Main (main) where

import qualified Control.Concurrent.Class.MonadSTM.Strict as S
import Control.Monad (forM_)
import Control.Monad.Class.MonadAsync (async, wait)
import Control.Exception (displayException)
import Control.Monad.Class.MonadThrow (try)
import Control.Monad.Class.MonadTime (getMonotonicTimeNSec)
import Control.Monad.Class.MonadTimer (threadDelay)
import Control.Monad.IOSim (IOSim, runSim)
import Control.Tracer (nullTracer)
import qualified Data.Aeson as A
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.Foldable as Foldable
import qualified Data.List.NonEmpty as NonEmpty
import qualified Data.Map.Strict as Map
import qualified Data.Sequence as Seq
import qualified Data.Set as Set
import qualified Data.Text as T
import Data.Version (showVersion)
import Data.Word (Word16, Word32)
import Ouroboros.Network.ControlMessage (ControlMessage (..))
import Ouroboros.Network.Protocol.TxSubmission2.Client
import Ouroboros.Network.Protocol.TxSubmission2.Type
import qualified Ouroboros.Network.TxSubmission.Mempool.Simple as Mempool
import Ouroboros.Network.TxSubmission.Outbound
import System.Environment (getArgs)
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdin, stdout)
import System.Info (compilerName, fullCompilerVersion)

linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-network", VERSION_ouroboros_network)
  , ("io-sim", VERSION_io_sim)
  , ("io-classes", VERSION_io_classes)
  , ("contra-tracer", VERSION_contra_tracer)
  , ("containers", VERSION_containers)
  , ("aeson", VERSION_aeson)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  Cases
-------------------------------------------------------------------------------}

type TxId = Int

-- | A tx is its id and its size: 'getReader' 'fst' 'snd'.
type Tx = (TxId, SizeInBytes)

data Mut
  = Add [Tx]
  | Remove [TxId]
  | ReAdd [TxId]
  | Terminate'

data Step
  = Ids Bool Word16 Word16 [Mut]
  | Txs [TxId]
  | Mut Mut

data Case = Case
  { caseId :: Int
  , caseMaxUnacked :: Word16
  , caseMempool :: [Tx]
  , caseSteps :: [Step]
  }

parseTx :: A.Value -> A.Parser Tx
parseTx v = do
  (t, s) <- A.parseJSON v :: A.Parser (Int, Word32)
  pure (t, SizeInBytes s)

parseMut :: A.Object -> T.Text -> A.Parser Mut
parseMut o = \case
  "add" -> Add <$> (o .: "txs" >>= mapM parseTx)
  "remove" -> Remove <$> o .: "txids"
  "readd" -> ReAdd <$> o .: "txids"
  "terminate" -> pure Terminate'
  op -> fail ("unknown mutation " <> T.unpack op)

parseStep :: A.Value -> A.Parser Step
parseStep = A.withObject "step" $ \o ->
  o .: "op" >>= \case
    "ids" -> do
      thens <- o .:? "then" >>= maybe (pure []) (mapM (A.withObject "mut" (\m -> m .: "op" >>= parseMut m)))
      Ids <$> o .: "blocking" <*> o .: "ack" <*> o .: "req" <*> pure thens
    "txs" -> Txs <$> o .: "txids"
    op -> Mut <$> parseMut o op

parseCase :: A.Value -> A.Parser Case
parseCase = A.withObject "case" $ \o ->
  Case
    <$> o .: "id"
    <*> o .: "max_unacked"
    <*> (o .: "mempool" >>= mapM parseTx)
    <*> (o .: "steps" >>= mapM parseStep)

{-------------------------------------------------------------------------------
  Running a case
-------------------------------------------------------------------------------}

txV :: Tx -> A.Value
txV (t, SizeInBytes s) = A.toJSON (t, s)

errV :: TxSubmissionProtocolError -> A.Value
errV e =
  A.object
    [ "error" .= ctor
    , "show" .= show e
    , "display" .= displayException e
    ]
 where
  ctor :: String
  ctor = case e of
    ProtocolErrorAckedTooManyTxids -> "ProtocolErrorAckedTooManyTxids"
    ProtocolErrorRequestedNothing -> "ProtocolErrorRequestedNothing"
    ProtocolErrorRequestedTooManyTxids {} -> "ProtocolErrorRequestedTooManyTxids"
    ProtocolErrorRequestBlocking -> "ProtocolErrorRequestBlocking"
    ProtocolErrorRequestNonBlocking -> "ProtocolErrorRequestNonBlocking"
    ProtocolErrorRequestedUnavailableTx -> "ProtocolErrorRequestedUnavailableTx"
    ProtocolErrorDuplicateTxIds {} -> "ProtocolErrorDuplicateTxIds"

applyMut
  :: S.StrictTVar (IOSim s) (Mempool.MempoolSeq TxId Tx)
  -> S.StrictTVar (IOSim s) ControlMessage
  -> Mut
  -> S.STM (IOSim s) ()
applyMut var ctl = \case
  Add txs -> S.modifyTVar var $ \ms@Mempool.MempoolSeq {Mempool.mempoolSet, Mempool.mempoolSeq, Mempool.nextIdx} ->
    ms
      { Mempool.mempoolSet = mempoolSet <> Set.fromList (map fst txs)
      , Mempool.mempoolSeq = mempoolSeq <> Seq.fromList (zipWith Mempool.WithIndex [nextIdx ..] txs)
      , Mempool.nextIdx = nextIdx + fromIntegral (length txs)
      }
  Remove txids -> S.modifyTVar var $ \ms@Mempool.MempoolSeq {Mempool.mempoolSet, Mempool.mempoolSeq} ->
    ms
      { Mempool.mempoolSet = mempoolSet Set.\\ Set.fromList txids
      , Mempool.mempoolSeq = Seq.filter ((`notElem` txids) . fst . Mempool.getTx) mempoolSeq
      }
  -- reAddAnnounced's reAdd (Test/Ouroboros/Network/TxSubmission/Outbound.hs:367-379)
  ReAdd txids -> S.modifyTVar var $ \ms@Mempool.MempoolSeq {Mempool.mempoolSeq, Mempool.nextIdx} ->
    let (moved, kept) = Seq.partition ((`elem` txids) . fst . Mempool.getTx) mempoolSeq
        moved' =
          Seq.fromList
            [ Mempool.WithIndex idx (Mempool.getTx wtx)
            | (idx, wtx) <- zip [nextIdx ..] (Foldable.toList moved)
            ]
     in ms
          { Mempool.mempoolSeq = kept <> moved'
          , Mempool.nextIdx = nextIdx + fromIntegral (Seq.length moved)
          }
  Terminate' -> S.writeTVar ctl Terminate

type Client s = ClientStIdle TxId Tx (IOSim s) ()

-- | One 'recvMsgRequestTxIds': the error, 'Nothing' for 'SendMsgDone', or
-- the reply and the next client.
requestTxIds
  :: Client s
  -> Bool
  -> Word16
  -> Word16
  -> IOSim s (Either TxSubmissionProtocolError (Maybe ([Tx], Client s)))
requestTxIds ClientStIdle {recvMsgRequestTxIds} blocking ack req
  | blocking = try $ do
      r <- recvMsgRequestTxIds SingBlocking (NumTxIdsToAck ack) (NumTxIdsToReq req)
      pure $ case r of
        SendMsgReplyTxIds (BlockingReply txs) k -> Just (NonEmpty.toList txs, k)
        SendMsgDone () -> Nothing
  | otherwise = try $ do
      r <- recvMsgRequestTxIds SingNonBlocking (NumTxIdsToAck ack) (NumTxIdsToReq req)
      pure $ case r of
        SendMsgReplyTxIds (NonBlockingReply txs) k -> Just (txs, k)

runCase :: Case -> A.Value
runCase Case {caseId, caseMaxUnacked, caseMempool, caseSteps} =
  case runSim sim of
    Right outs -> A.object ["id" .= caseId, "outputs" .= outs]
    Left failure -> A.object ["id" .= caseId, "sim_failure" .= show failure]
 where
  sim :: forall s. IOSim s [A.Value]
  sim = do
    mempool@(Mempool.Mempool var) <- Mempool.new fst caseMempool
    ctl <- S.newTVarIO Continue
    client <-
      runTxSubmissionClient $
        txSubmissionOutbound
          nullTracer
          (NumTxIdsToAck caseMaxUnacked)
          (Mempool.getReader fst snd mempool)
          ()
          (S.readTVar ctl)
    let go :: Client s -> [Step] -> [A.Value] -> IOSim s [A.Value]
        go _ [] acc = pure (reverse acc)
        go c (step : rest) acc = case step of
          Mut m -> do
            S.atomically (applyMut var ctl m)
            go c rest (A.object ["ok" .= True] : acc)
          Txs txids -> do
            r <- try (recvMsgRequestTxs c txids)
            case r of
              Left e -> pure (reverse (errV e : acc))
              Right (SendMsgReplyTxs txs k) ->
                go k rest (A.object ["txs" .= map txV txs] : acc)
          Ids blocking ack req thens -> do
            waker <-
              if null thens
                then pure Nothing
                else Just <$> async (threadDelay 1 >> S.atomically (mapM_ (applyMut var ctl) thens))
            t0 <- getMonotonicTimeNSec
            r <- requestTxIds c blocking ack req
            -- the request returned after the waker ran: it waited
            waited <- (> t0) <$> getMonotonicTimeNSec
            case r of
              Left e -> pure (reverse (errV e : acc))
              Right Nothing ->
                pure (reverse (A.object ["done" .= True, "waited" .= waited] : acc))
              Right (Just (txs, k)) -> do
                forM_ waker wait
                go k rest (A.object ["ids" .= map txV txs, "waited" .= waited] : acc)
    go client caseSteps []

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

usage :: IO a
usage = do
  hPutStrLn stderr "usage: txsubmission-outbound-traces (--version | outbound)  (JSON lines on stdin)"
  exitWith (ExitFailure 2)

main :: IO ()
main = do
  hSetBinaryMode stdin True
  hSetBinaryMode stdout True
  getArgs >>= \case
    ["--version"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "exporter" .= ("txsubmission-outbound-traces" :: String)
          , "compiler" .= compilerVersion
          , "linked" .= Map.fromList linkedVersions
          ]
    ["outbound"] -> do
      input <- BS.getContents
      forM_ (filter (not . BS.null) (BS8.lines input)) $ \l ->
        case A.eitherDecodeStrict l >>= A.parseEither parseCase of
          Left err -> hPutStrLn stderr ("bad case: " <> err) >> exitWith (ExitFailure 1)
          Right c -> BSL8.putStrLn (A.encode (runCase c))
    _ -> usage
