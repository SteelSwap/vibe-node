{-# LANGUAGE OverloadedStrings #-}

-- | peer-hash-traces: writes what the libraries cardano-node 11.2.4 links
-- answer for the node's N2N peer type, @ConnectionId SockAddr@, one JSON line
-- per input line.
--
-- See ../README.md ("Peer-hash traces", m7.7.12d). Every answer recorded is
-- the libraries':
--
-- * 'hashWithSalt' of the 'ConnectionId' (ouroboros-network 2.1.1.0,
--   @Ouroboros.Network.ConnectionId@: @instance Hashable a => Hashable
--   (ConnectionId a)@, hashable's generic default) over the 'SockAddr'
--   instance of @Ouroboros.Network.Socket@, with hashable 1.5.1.0's tuple,
--   word, list and 'Char' instances;
-- * the 'SockAddr' itself ('hashWithSalt' of each address alone) and, for
--   an IPv4 address, the 'HostAddress' 'tupleToHostAddress' builds (it is in
--   host byte order, so the hash depends on the host's endianness);
-- * 'compare' of two connection ids (@instance Ord (ConnectionId addr)@:
--   remote address first, then local) and of two addresses (network
--   3.2.9.0's derived @Ord SockAddr@).
--
-- The block-fetch decision's peer tiebreak is @hashWithSalt salt peer@
-- (@comparePeerGSV@, @BlockFetch/DeltaQ.hs@) over this type, and the
-- decision lists peers in its 'Ord'. What this file adds is only the JSON
-- reader and writer.
module Main (main) where

import qualified Data.Aeson as A
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Hashable (hashWithSalt)
import Data.Word (Word16, Word32, Word8)
import Network.Socket (SockAddr (..), tupleToHostAddress, tupleToHostAddress6)
import Ouroboros.Network.ConnectionId (ConnectionId (..))
import Ouroboros.Network.Socket ()
import System.Environment (getArgs)
import System.IO (BufferMode (..), hSetBuffering, stdout)

-- | An address: @["inet", port, [b3, b2, b1, b0]]@, @["inet6", port, flow,
-- [w7 .. w0], scope]@ (eight 16-bit groups) or @["unix", path]@.
addr :: A.Value -> A.Parser SockAddr
addr v = do
  xs <- A.parseJSON v :: A.Parser [A.Value]
  case xs of
    [A.String "inet", p, a] -> do
      port <- A.parseJSON p :: A.Parser Word16
      bs <- A.parseJSON a :: A.Parser [Word8]
      case bs of
        [b3, b2, b1, b0] -> pure (SockAddrInet (fromIntegral port) (tupleToHostAddress (b3, b2, b1, b0)))
        _ -> fail "an IPv4 address has four bytes"
    [A.String "inet6", p, f, a, s] -> do
      port <- A.parseJSON p :: A.Parser Word16
      flow <- A.parseJSON f :: A.Parser Word32
      ws <- A.parseJSON a :: A.Parser [Word16]
      scope <- A.parseJSON s :: A.Parser Word32
      case ws of
        [w7, w6, w5, w4, w3, w2, w1, w0] ->
          pure (SockAddrInet6 (fromIntegral port) flow (tupleToHostAddress6 (w7, w6, w5, w4, w3, w2, w1, w0)) scope)
        _ -> fail "an IPv6 address has eight groups"
    [A.String "unix", p] -> SockAddrUnix <$> A.parseJSON p
    _ -> fail "an address is [\"inet\", ...], [\"inet6\", ...] or [\"unix\", ...]"

connId :: A.Value -> A.Parser (ConnectionId SockAddr)
connId v = do
  xs <- A.parseJSON v :: A.Parser [A.Value]
  case xs of
    [l, r] -> ConnectionId <$> addr l <*> addr r
    _ -> fail "a connection id is [local, remote]"

orderingName :: Ordering -> String
orderingName LT = "LT"
orderingName EQ = "EQ"
orderingName GT = "GT"

hostAddress :: SockAddr -> A.Value
hostAddress (SockAddrInet _ ha) = A.toJSON ha
hostAddress _ = A.Null

answer :: A.Value -> A.Parser A.Value
answer = A.withObject "case" $ \o -> do
  salt <- o .: "salt" :: A.Parser Int
  cid@(ConnectionId l r) <- o .: "conn" >>= connId
  other <- o .:? "other" >>= traverse connId
  pure $
    A.object
      [ "salt" .= salt
      , "hash" .= hashWithSalt salt cid
      , "hash_local" .= hashWithSalt salt l
      , "hash_remote" .= hashWithSalt salt r
      , "host_address" .= A.toJSON [hostAddress l, hostAddress r]
      , "compare_addrs" .= orderingName (compare l r)
      , "compare_other" .= fmap (orderingName . compare cid) other
      ]

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--version"] -> putStrLn "peer-hash-traces 0.1.0.0 (hashable 1.5.1.0, network 3.2.9.0, ouroboros-network 2.1.1.0)"
    _ -> do
      hSetBuffering stdout LineBuffering
      input <- BS.getContents
      mapM_ one (filter (not . BS.null) (BS8.lines input))
 where
  one line = case A.eitherDecodeStrict' line >>= A.parseEither answer of
    Left err -> error ("peer-hash-traces: " <> err)
    Right v -> BSL8.putStrLn (A.encode v)
