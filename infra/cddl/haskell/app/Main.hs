-- | Haskell-encoded peer-sharing messages (LIVE-5 check, m7.0.5).
--
-- The addresses are encoded by the unmodified ouroboros-network 2.1.1.0
-- 'encodeRemoteAddress'
-- (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-42),
-- which writes an IPv4 'HostAddress' with 'encodeWord32'. 'HostAddress' comes
-- from the network package: the address bytes read in host byte order, so
-- 127.0.0.1 is 0x0100007f on a little-endian host.
--
-- The message framing is 'codecPeerSharing.encodeMsg' (MsgSharePeers) and its
-- 'encodeListWith'
-- (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:50-53,81-84),
-- copied here because that module pulls in typed-protocols.
--
-- Output: one JSON object per line, {"name", "addresses", "cbor_hex"}.
module Main (main) where

import Codec.CBOR.Encoding qualified as CBOR
import Codec.CBOR.Write qualified as CBOR
import Data.ByteString qualified as BS
import Data.List (intercalate)
import Data.Word (Word16, Word8)
import Network.Socket (SockAddr (..), tupleToHostAddress, tupleToHostAddress6)
import Numeric (showHex)
import Ouroboros.Network.PeerSelection.PeerSharing.Codec (encodeRemoteAddress)

-- | MsgSharePeers, as codecPeerSharing.encodeMsg writes it (Codec.hs:50-53).
encodeSharePeers :: [SockAddr] -> CBOR.Encoding
encodeSharePeers peers =
  CBOR.encodeListLen 2 <> CBOR.encodeWord 1 <> encodeListWith (encodeRemoteAddress ()) peers

-- | Codec.hs:81-84 (defaultEncodeList indexed by an external encoder).
encodeListWith :: (a -> CBOR.Encoding) -> [a] -> CBOR.Encoding
encodeListWith _ [] = CBOR.encodeListLen 0
encodeListWith enc xs = CBOR.encodeListLenIndef <> foldr (\x r -> enc x <> r) CBOR.encodeBreak xs

data Addr = V4 (Word8, Word8, Word8, Word8) Word16 | V6 (Word16, Word16, Word16, Word16, Word16, Word16, Word16, Word16) Word16

toSockAddr :: Addr -> SockAddr
toSockAddr (V4 t p) = SockAddrInet (fromIntegral p) (tupleToHostAddress t)
toSockAddr (V6 t p) = SockAddrInet6 (fromIntegral p) 0 (tupleToHostAddress6 t) 0

render :: Addr -> String
render (V4 (a, b, c, d) p) = obj (intercalate "." (map show [a, b, c, d])) p False
render (V6 (a, b, c, d, e, f, g, h) p) =
  obj (intercalate ":" (map (`showHex` "") [a, b, c, d, e, f, g, h])) p True

obj :: String -> Word16 -> Bool -> String
obj ip p v6 =
  "{\"ip\":\"" <> ip <> "\",\"port\":" <> show p <> ",\"is_ipv6\":" <> (if v6 then "true" else "false") <> "}"

hex :: BS.ByteString -> String
hex = concatMap (\w -> let s = showHex w "" in if length s == 1 then '0' : s else s) . BS.unpack

-- Documentation addresses only (RFC 5737, RFC 3849) plus loopback.
cases :: [(String, [Addr])]
cases =
  [ ("ipv4-loopback", [V4 (127, 0, 0, 1) 3001])
  , ("ipv4-test-net", [V4 (192, 0, 2, 1) 3001, V4 (203, 0, 113, 77) 6000])
  , ("ipv6-documentation", [V6 (0x2001, 0xdb8, 0, 0, 0, 0, 0, 1) 3001])
  , ("mixed", [V4 (192, 0, 2, 200) 3001, V6 (0x2001, 0xdb8, 0x85a3, 0, 0, 0x8a2e, 0x370, 0x7334) 3002])
  , ("empty", [])
  ]

main :: IO ()
main =
  mapM_
    ( \(name, addrs) ->
        putStrLn $
          "{\"name\":\""
            <> name
            <> "\",\"addresses\":["
            <> intercalate "," (map render addrs)
            <> "],\"cbor_hex\":\""
            <> hex (CBOR.toStrictByteString (encodeSharePeers (map toSockAddr addrs)))
            <> "\"}"
    )
    cases
