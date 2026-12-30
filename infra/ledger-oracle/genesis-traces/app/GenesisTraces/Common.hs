{-# LANGUAGE FlexibleContexts #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeFamilies #-}

-- | Shared JSON forms of the genesis-traces exporter (M7.0.16).
--
-- The forms are documented in tests/conformance/vectors/genesis/README.md
-- ("JSON forms"); this module is the only place that writes or reads them,
-- except for csj-governor's own forms (hex hashes, GenesisTraces/Csj.hs).
-- Nothing here decides anything: every answer the vectors record comes from
-- the library or test code the subcommand modules call.
module GenesisTraces.Common
  ( -- * Running a seeded generator
    genAt
  , sizeAt

    -- * Numbers and time
  , ratJ
  , picos
  , picosJ
  , timeJ
  , nominalPicos

    -- * TestBlock forms
  , hashPath
  , blockJ
  , headerJ
  , pointJ
  , anchorJ
  , fragJ
  , parseBlock
  , parseAnchor
  , parseHeaderFragment
  , parseBlockFragment

    -- * Line-oriented I/O
  , forEachInputLine
  , putJsonLine
  , showT
  ) where

import qualified Data.Aeson as A
import Data.Aeson ((.:), (.:?), (.=))
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Fixed (Fixed (MkFixed))
import qualified Data.List.NonEmpty as NE
import Data.Maybe (fromMaybe)
import Data.Ratio (denominator, numerator)
import Data.Time.Clock (DiffTime, NominalDiffTime, diffTimeToPicoseconds, nominalDiffTimeToSeconds)
import Data.Word (Word64)
import Control.Monad.Class.MonadTime.SI (Time (..))
import Ouroboros.Consensus.Block (BlockNo (..), ChainHash (..), Header, HeaderHash, Point, SlotNo (..), getHeader)
import Ouroboros.Network.AnchoredFragment (AnchoredFragment)
import qualified Ouroboros.Network.AnchoredFragment as AF
import Ouroboros.Network.Block (HasHeader, blockHash, blockSlot, pointHash, pointSlot)
import Cardano.Slotting.Slot (WithOrigin (..))
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, stderr)
import Test.QuickCheck.Gen (Gen, unGen)
import Test.QuickCheck.Random (mkQCGen)
import Test.Util.TestBlock
  ( Header (..)
  , TestBlock
  , TestBlockWith (tbValid)
  , TestHash
  , Validity (..)
  , testHashFromList
  , unTestHash
  , unsafeTestBlockWithPayload
  )

{-------------------------------------------------------------------------------
  Seeded generation
-------------------------------------------------------------------------------}

-- | Case @i@ of a batch: @unGen gen (mkQCGen seed) size@, the way the
-- storage-traces exporter draws from Haskell's own generators.
genAt :: Gen a -> Int -> Int -> a
genAt gen seed size = unGen gen (mkQCGen seed) size

-- | The size of case @i@ of @count@ when the largest size is @maxSize@: the
-- sizes rise evenly from 0 to @maxSize@, as a QuickCheck run of @count@
-- tests reaches its maximum size at its last test.
sizeAt :: Int -> Int -> Int -> Int
sizeAt maxSize count i
  | count <= 1 = maxSize
  | otherwise = (i * maxSize) `div` (count - 1)

{-------------------------------------------------------------------------------
  Numbers and time
-------------------------------------------------------------------------------}

-- | A 'Rational' as @[numerator, denominator]@ (Haskell's normal form).
ratJ :: Rational -> A.Value
ratJ r = A.toJSON (numerator r, denominator r)

picos :: DiffTime -> Integer
picos = diffTimeToPicoseconds

picosJ :: DiffTime -> A.Value
picosJ = A.toJSON . picos

-- | A monotonic 'Time' as integer picoseconds since the simulation start.
timeJ :: Time -> A.Value
timeJ (Time d) = picosJ d

nominalPicos :: NominalDiffTime -> Integer
nominalPicos n = let MkFixed p = nominalDiffTimeToSeconds n in p

{-------------------------------------------------------------------------------
  TestBlock (Test.Util.TestBlock, unstable-consensus-testlib)
-------------------------------------------------------------------------------}

-- | A 'TestHash' as its path, oldest fork number first ('testHashFromList'
-- order); the block number is the path's length (TestBlock.hs:348).
hashPath :: TestHash -> [Word64]
hashPath = reverse . NE.toList . unTestHash

blockJ :: TestBlock -> A.Value
blockJ b =
  A.object
    [ "hash" .= hashPath (blockHash b)
    , "slot" .= unSlotNo (blockSlot b)
    , "valid" .= (tbValid b == Valid)
    ]

headerJ :: Header TestBlock -> A.Value
headerJ = blockJ . testHeader

pointJ :: (HeaderHash b ~ TestHash) => Point b -> A.Value
pointJ p = case (pointSlot p, pointHash p) of
  (At s, BlockHash h) -> A.object ["slot" .= unSlotNo s, "hash" .= hashPath h]
  _ -> A.String "origin"

anchorJ :: (HeaderHash b ~ TestHash) => AF.Anchor b -> A.Value
anchorJ = \case
  AF.AnchorGenesis -> A.String "genesis"
  AF.Anchor s h n -> A.object ["slot" .= unSlotNo s, "hash" .= hashPath h, "block_no" .= unBlockNo n]

-- | A fragment as @{"anchor", "blocks"}@, oldest first.
fragJ :: (HasHeader b, HeaderHash b ~ TestHash) => (b -> A.Value) -> AnchoredFragment b -> A.Value
fragJ f frag = A.object ["anchor" .= anchorJ (AF.anchor frag), "blocks" .= map f (AF.toOldestFirst frag)]

-- | @{"hash": [...], "slot": n, "valid": bool (default true)}@.
parseBlock :: A.Value -> A.Parser TestBlock
parseBlock = A.withObject "block" $ \o -> do
  path <- o .: "hash"
  slot <- o .: "slot"
  valid <- fromMaybe True <$> o .:? "valid"
  case path of
    [] -> fail "a TestBlock hash path is never empty"
    _ ->
      pure $
        unsafeTestBlockWithPayload
          (testHashFromList path)
          (SlotNo slot)
          (if valid then Valid else Invalid)
          ()

parseAnchor :: (HeaderHash b ~ TestHash) => A.Value -> A.Parser (AF.Anchor b)
parseAnchor = \case
  A.String "genesis" -> pure AF.AnchorGenesis
  v ->
    A.withObject
      "anchor"
      ( \o ->
          AF.Anchor
            <$> (SlotNo <$> o .: "slot")
            <*> (testHashFromList <$> o .: "hash")
            <*> (BlockNo <$> o .: "block_no")
      )
      v

parseBlockFragment :: A.Value -> A.Parser (AnchoredFragment TestBlock)
parseBlockFragment = A.withObject "fragment" $ \o -> do
  anchor <- o .: "anchor" >>= parseAnchor
  blocks <- o .: "blocks" >>= mapM parseBlock
  pure (AF.fromOldestFirst anchor blocks)

parseHeaderFragment :: A.Value -> A.Parser (AnchoredFragment (Header TestBlock))
parseHeaderFragment v = AF.mapAnchoredFragment getHeader <$> parseBlockFragment v

{-------------------------------------------------------------------------------
  I/O
-------------------------------------------------------------------------------}

-- | Parse every non-empty stdin line with the given parser and write the
-- function's answer as one JSON line; a line that does not parse stops the
-- run with exit code 1.
forEachInputLine :: (A.Value -> A.Parser a) -> (a -> IO A.Value) -> IO ()
forEachInputLine parser run = do
  input <- BS.getContents
  let ls = filter (not . BS.null) (BS8.lines input)
  mapM_ one ls
 where
  one l = case A.eitherDecodeStrict l >>= A.parseEither parser of
    Left err -> hPutStrLn stderr ("bad input: " <> err) >> exitWith (ExitFailure 1)
    Right x -> run x >>= putJsonLine

putJsonLine :: A.Value -> IO ()
putJsonLine = BSL8.putStrLn . A.encode

showT :: Show a => a -> A.Value
showT = A.toJSON . show

