{-# LANGUAGE CPP #-}
{-# LANGUAGE DataKinds #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | consensus-traces: exports what Haskell's Praos chain order answers, as
-- JSONL vectors.
--
-- See ../README.md ("Consensus traces"). The generators and the functions
-- under test are Haskell's, linked or compiled from the ouroboros-consensus
-- 5.5.0.0 release that cardano-node 11.2.4 links:
--
-- * the 'Arbitrary' instances of @SelectView (Praos StandardCrypto)@ and
--   'VRFTiebreakerFlavor' come from protocol-test's
--   @ouroboros-consensus-protocol/test/protocol-test/Test/Consensus/Protocol/Praos/SelectView.hs@,
--   compiled unchanged (the Dockerfile checks its SHA-256), which is also
--   where the @tasty@ command's tests come from;
-- * the 'Ord' and 'ChainOrder' instances of 'PraosTiebreakerView' (both
--   'comparePraos', which the module does not export) are the library's
--   @Ouroboros.Consensus.Protocol.Praos.Common@, and the 'Ord' and
--   'ChainOrder' instances of 'SelectView' are
--   @Ouroboros.Consensus.Protocol.Abstract@'s;
-- * 'mkShelleyBlockConfig' / 'shelleyVRFTiebreakerFlavor' (the per-era
--   flavor) are @Ouroboros.Consensus.Shelley.Ledger.Config@'s.
--
-- This file only picks which pairs to ask about (Haskell's generator, some
-- of them filtered to equal block numbers or equal slots, plus a fixed list
-- of named cases built from constructors) and writes JSON. Every generated
-- case is @unGen gen (mkQCGen seed) size@, so a (seed, size) pair gives the
-- same case on every run.
module Main (main) where

import Cardano.Binary.FixedSizeCodec (FixedSizeCodec (..))
import Cardano.Crypto.DSIGN (deriveVerKeyDSIGN, genKeyDSIGN)
import Cardano.Crypto.Seed (mkSeedFromBytes)
import Cardano.Crypto.VRF (OutputVRF, getOutputVRFBytes, mkTestOutputVRF)
import Cardano.Ledger.Allegra (AllegraEra)
import Cardano.Ledger.Alonzo (AlonzoEra)
import Cardano.Ledger.Babbage (BabbageEra)
import qualified Cardano.Ledger.BaseTypes as SL
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Dijkstra (DijkstraEra)
import qualified Cardano.Ledger.Keys as SL
import Cardano.Ledger.Mary (MaryEra)
import Cardano.Ledger.Shelley (ShelleyEra)
import Cardano.Ledger.Shelley.Genesis (ShelleyGenesis)
import Cardano.Protocol.Crypto (StandardCrypto, VRF)
import Cardano.Slotting.Block (BlockNo (..))
import Cardano.Slotting.Slot (SlotNo (..), WithOrigin (..))
import Control.Monad (forM_)
import qualified Data.Aeson as A
import qualified Data.Aeson.Key as K
import Data.Aeson ((.=))
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.Text.Encoding as TE
import Data.Version (showVersion)
import Ouroboros.Consensus.Protocol.Abstract
  ( ChainOrder (..)
  , Comparing (..)
  , SelectView (..)
  , SelectViewReasonForSwitch (..)
  , ShouldSwitch (..)
  )
import Ouroboros.Consensus.Protocol.Praos (Praos)
import Ouroboros.Consensus.Protocol.Praos.Common
  ( PraosReasonForSwitch (..)
  , PraosTiebreakerView (..)
  , VRFTiebreakerFlavor (..)
  )
import Ouroboros.Consensus.Protocol.TPraos (TPraos)
import Ouroboros.Consensus.Shelley.Ledger.Block (ShelleyBlock)
import Ouroboros.Consensus.Shelley.Ledger.Config
  ( BlockConfig (..)
  , mkShelleyBlockConfig
  )
import System.Environment (getArgs, withArgs)
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdin, stdout)
import System.Info (compilerName, fullCompilerVersion)
import qualified Test.Consensus.Protocol.Praos.SelectView as SelectViewTest
import Test.QuickCheck
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Random (mkQCGen)
import Test.Util.TestEnv (defaultMainWithTestEnv, defaultTestEnvConfig)

type SV = SelectView (Praos StandardCrypto)

type TV = PraosTiebreakerView StandardCrypto

{-------------------------------------------------------------------------------
  Versions
-------------------------------------------------------------------------------}

-- | Every package whose code decides a case, as cabal linked it.
linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("cardano-crypto-class", VERSION_cardano_crypto_class)
  , ("cardano-ledger-core", VERSION_cardano_ledger_core)
  , ("cardano-ledger-shelley", VERSION_cardano_ledger_shelley)
  , ("cardano-protocol", VERSION_cardano_protocol)
  , ("cardano-slotting", VERSION_cardano_slotting)
  , ("QuickCheck", VERSION_QuickCheck)
  , ("splitmix", VERSION_splitmix)
  , ("serialise", VERSION_serialise)
  , ("aeson", VERSION_aeson)
  , ("tasty", VERSION_tasty)
  , ("tasty-quickcheck", VERSION_tasty_quickcheck)
  , ("base", VERSION_base)
  ]

compilerVersion :: String
compilerVersion = compilerName <> " " <> showVersion fullCompilerVersion

{-------------------------------------------------------------------------------
  JSON form (README.md, "Consensus traces"; the .meta.json files repeat it)
-------------------------------------------------------------------------------}

hexJ :: BS.ByteString -> A.Value
hexJ = A.String . TE.decodeUtf8 . B16.encode

vrfJ :: OutputVRF (VRF StandardCrypto) -> A.Value
vrfJ = hexJ . getOutputVRFBytes

issuerJ :: SL.VKey SL.BlockIssuer -> A.Value
issuerJ (SL.VKey vk) = hexJ (rawEncodeFixedSized vk)

orderingJ :: Ordering -> A.Value
orderingJ LT = A.toJSON (-1 :: Int)
orderingJ EQ = A.toJSON (0 :: Int)
orderingJ GT = A.toJSON (1 :: Int)

flavorJ :: VRFTiebreakerFlavor -> A.Value
flavorJ UnrestrictedVRFTiebreaker = A.object ["tag" .= ("UnrestrictedVRFTiebreaker" :: String)]
flavorJ (RestrictedVRFTiebreaker (SlotNo d)) =
  A.object ["tag" .= ("RestrictedVRFTiebreaker" :: String), "max_dist" .= d]

tvJ :: TV -> A.Value
tvJ tv =
  A.object
    [ "slot" .= unSlotNo (ptvSlotNo tv)
    , "issuer" .= issuerJ (ptvIssuer tv)
    , "issue_no" .= ptvIssueNo tv
    , "vrf" .= vrfJ (ptvTieBreakVRF tv)
    ]

svJ :: SV -> A.Value
svJ v =
  A.object
    [ "block_no" .= unBlockNo (svBlockNo v)
    , "tiebreaker" .= tvJ (svTiebreakerView v)
    ]

praosReasonJ :: PraosReasonForSwitch StandardCrypto -> A.Value
praosReasonJ (HigherOCert (Comparing ours cand)) =
  A.object ["tag" .= ("HigherOCert" :: String), "ours" .= ours, "cand" .= cand]
praosReasonJ (VRFTiebreak (Comparing ours cand)) =
  A.object ["tag" .= ("VRFTiebreak" :: String), "ours" .= vrfJ ours, "cand" .= vrfJ cand]

withOriginJ :: WithOrigin BlockNo -> A.Value
withOriginJ Origin = A.String "origin"
withOriginJ (At b) = A.toJSON (unBlockNo b)

svReasonJ :: SelectViewReasonForSwitch (Praos StandardCrypto) -> A.Value
svReasonJ (Longer (Comparing ours cand)) =
  A.object ["tag" .= ("Longer" :: String), "ours" .= withOriginJ ours, "cand" .= withOriginJ cand]
svReasonJ (SelectViewTiebreak r) =
  A.object ["tag" .= ("SelectViewTiebreak" :: String), "reason" .= praosReasonJ r]

switchJ :: (r -> A.Value) -> ShouldSwitch r -> A.Value
switchJ _ (ShouldNotSwitch o) = A.object ["switch" .= False, "ordering" .= orderingJ o]
switchJ f (ShouldSwitch r) = A.object ["switch" .= True, "reason" .= f r]

-- | Every answer Haskell gives about one (flavor, ours, cand) triple.
answersJ :: VRFTiebreakerFlavor -> SV -> SV -> [(A.Key, A.Value)]
answersJ cfg ours cand =
  [ "flavor" .= flavorJ cfg
  , "ours" .= svJ ours
  , "cand" .= svJ cand
  , "prefer_candidate" .= switchJ svReasonJ (preferCandidate cfg ours cand)
  , -- preferCandidate on the tiebreaker views is comparePraos
    -- (Praos/Common.hs:267-270); comparePraos itself is not exported.
    "compare_praos" .= switchJ praosReasonJ (preferCandidate cfg (svTiebreakerView ours) (svTiebreakerView cand))
  , "compare" .= orderingJ (compare ours cand)
  , "compare_tiebreaker" .= orderingJ (compare (svTiebreakerView ours) (svTiebreakerView cand))
  ]

putLine :: A.Value -> IO ()
putLine = BSL8.putStrLn . A.encode

{-------------------------------------------------------------------------------
  Generated cases: Haskell's Arbitrary instances (SelectView.hs)
-------------------------------------------------------------------------------}

-- | How the candidate is drawn. Ours and the flavor are always plain
-- 'arbitrary'; the candidate is 'arbitrary' too, redrawn at the same size
-- until it passes the mode's filter (so it is still a value Haskell's
-- generator makes), to reach the tiebreaker branches more often. QuickCheck's
-- 'suchThat' is not used: it grows the size after failures, which makes
-- equal slots rarer and the search slow.
data Mode = Any | EqualBlockNo | EqualSlot | EqualIssuerAndSlot
  deriving (Eq, Show)

modeName :: Mode -> String
modeName Any = "any"
modeName EqualBlockNo = "equal-block-no"
modeName EqualSlot = "equal-slot"
modeName EqualIssuerAndSlot = "equal-issuer-and-slot"

parseMode :: String -> Maybe Mode
parseMode s = lookup s [(modeName m, m) | m <- [Any, EqualBlockNo, EqualSlot, EqualIssuerAndSlot]]

genCase :: Mode -> Gen (VRFTiebreakerFlavor, SV, SV)
genCase mode = do
  cfg <- arbitrary
  ours <- arbitrary
  let tv = svTiebreakerView
      sameBn c = svBlockNo c == svBlockNo ours
      sameSlot c = ptvSlotNo (tv c) == ptvSlotNo (tv ours)
      sameIssuer c = ptvIssuer (tv c) == ptvIssuer (tv ours)
      redrawUntil p = do
        c <- arbitrary
        if p c then pure c else redrawUntil p
  cand <- case mode of
    Any -> arbitrary
    EqualBlockNo -> redrawUntil sameBn
    EqualSlot -> redrawUntil (\c -> sameBn c && sameSlot c)
    EqualIssuerAndSlot -> redrawUntil (\c -> sameBn c && sameSlot c && sameIssuer c)
  pure (cfg, ours, cand)

-- | Case i (line i, from 0): seed = seed0 + i, size = 1 + i mod sizes.
-- Size 0 is skipped: SelectView.hs draws block and slot numbers with
-- @choose (1, size)@.
exportGenerated :: Mode -> Int -> Int -> Int -> IO ()
exportGenerated mode seed0 count sizes =
  forM_ [0 .. count - 1] $ \i -> do
    let seed = seed0 + i
        size = 1 + i `mod` sizes
        (cfg, ours, cand) = unGen (genCase mode) (mkQCGen seed) size
    putLine $
      A.object $
        ["seed" .= seed, "size" .= size, "mode" .= modeName mode] <> answersJ cfg ours cand

{-------------------------------------------------------------------------------
  Named cases (README.md, "Consensus traces")
-------------------------------------------------------------------------------}

-- | A fixed issuer: the Ed25519 key of seed @replicate 32 i@.
issuer :: Int -> SL.VKey SL.BlockIssuer
issuer i =
  SL.VKey (deriveVerKeyDSIGN (genKeyDSIGN (mkSeedFromBytes (BS.replicate 32 (fromIntegral i)))))

-- | @sv blockNo slot issuer issueNo vrf@; the VRF output is
-- @mkTestOutputVRF vrf@ (a big-endian natural), as SelectView.hs makes them.
sv :: Word -> Word -> Int -> Word -> Integer -> SV
sv bn slot iss n vrf =
  SelectView
    { svBlockNo = BlockNo (fromIntegral bn)
    , svTiebreakerView =
        PraosTiebreakerView
          { ptvSlotNo = SlotNo (fromIntegral slot)
          , ptvIssuer = issuer iss
          , ptvIssueNo = fromIntegral n
          , ptvTieBreakVRF = mkTestOutputVRF (fromInteger vrf)
          }
    }

-- | (name, ours, cand). Each is answered under every flavor in 'namedFlavors'.
namedCases :: [(String, SV, SV)]
namedCases =
  [ -- The non-transitivity example of Praos/Common.hs:213-228 (maxDist 5):
    -- a = slot 0 VRF 3, b = slot 3 VRF 2, c = slot 6 VRF 1, pairwise
    -- different issuers. preferCandidate a b and b c, but not a c.
    ("transitivity-a-b", sv 10 0 1 1 3, sv 10 3 2 1 2)
  , ("transitivity-b-c", sv 10 3 2 1 2, sv 10 6 3 1 1)
  , ("transitivity-a-c", sv 10 0 1 1 3, sv 10 6 3 1 1)
  , ("transitivity-b-a", sv 10 3 2 1 2, sv 10 0 1 1 3)
  , ("transitivity-c-b", sv 10 6 3 1 1, sv 10 3 2 1 2)
  , ("transitivity-c-a", sv 10 6 3 1 1, sv 10 0 1 1 3)
  , -- The devnet fork scenarios (brief module 5): tips 2 and 10 slots
    -- apart, and the same slot with a re-issued opcert.
    ("forks-2-slots-cand-lower-vrf", sv 50 100 1 1 900, sv 50 102 2 1 400)
  , ("forks-2-slots-cand-higher-vrf", sv 50 100 1 1 400, sv 50 102 2 1 900)
  , ("forks-2-slots-cand-earlier-lower-vrf", sv 50 102 1 1 900, sv 50 100 2 1 400)
  , ("forks-10-slots-cand-lower-vrf", sv 50 100 1 1 900, sv 50 110 2 1 400)
  , ("forks-10-slots-cand-higher-vrf", sv 50 100 1 1 400, sv 50 110 2 1 900)
  , ("forks-10-slots-cand-earlier-lower-vrf", sv 50 110 1 1 900, sv 50 100 2 1 400)
  , ("same-slot-issue-no-plus-1", sv 50 100 1 3 700, sv 50 100 1 4 700)
  , ("same-slot-issue-no-minus-1", sv 50 100 1 4 700, sv 50 100 1 3 700)
  , ("same-slot-issue-no-equal", sv 50 100 1 3 700, sv 50 100 1 3 700)
  , ("same-slot-issue-no-plus-1-cand-higher-vrf", sv 50 100 1 3 100, sv 50 100 1 4 900)
  , ("same-slot-issue-no-equal-cand-lower-vrf", sv 50 100 1 3 900, sv 50 100 1 3 100)
  , ("same-slot-issue-no-equal-cand-higher-vrf", sv 50 100 1 3 100, sv 50 100 1 3 900)
  , -- The restricted window's edge, and the cases issueNo does not arm.
    ("slot-distance-5-cand-lower-vrf", sv 50 100 1 1 900, sv 50 105 2 1 400)
  , ("slot-distance-6-cand-lower-vrf", sv 50 100 1 1 900, sv 50 106 2 1 400)
  , ("slot-distance-5-backwards-cand-lower-vrf", sv 50 105 1 1 900, sv 50 100 2 1 400)
  , ("slot-distance-6-backwards-cand-lower-vrf", sv 50 106 1 1 900, sv 50 100 2 1 400)
  , ("same-slot-other-issuer-cand-lower-vrf", sv 50 100 1 1 900, sv 50 100 2 1 400)
  , ("same-slot-other-issuer-higher-issue-no-cand-higher-vrf", sv 50 100 1 1 400, sv 50 100 2 9 900)
  , ("same-slot-other-issuer-equal-vrf", sv 50 100 1 1 400, sv 50 100 2 1 400)
  , ("same-issuer-other-slot-higher-issue-no-cand-higher-vrf", sv 50 100 1 1 400, sv 50 101 1 2 900)
  , ("same-issuer-other-slot-higher-issue-no-cand-lower-vrf", sv 50 100 1 1 900, sv 50 101 1 2 400)
  , ("same-issuer-other-slot-cand-lower-vrf", sv 50 100 1 1 900, sv 50 103 1 1 400)
  , ("equal-vrf-other-slot", sv 50 100 1 1 400, sv 50 102 2 1 400)
  , ("cand-longer", sv 50 100 1 1 100, sv 51 200 2 1 900)
  , ("cand-shorter", sv 51 100 1 1 900, sv 50 101 2 1 100)
  , ("cand-shorter-same-slot-higher-issue-no", sv 51 100 1 1 900, sv 50 100 1 2 100)
  , ("cand-longer-from-block-0", sv 0 0 1 1 100, sv 1 1 2 1 900)
  , ("identical", sv 50 100 1 1 400, sv 50 100 1 1 400)
  , -- VRF outputs compare as bytes (Ord OutputVRF), i.e. as 64-byte
    -- big-endian numbers: a top-byte difference against a low-byte one.
    ("vrf-high-byte-vs-low-byte", sv 50 100 1 1 (2 ^ (504 :: Int)), sv 50 101 2 1 255)
  , ("vrf-max-vs-zero", sv 50 100 1 1 (2 ^ (512 :: Int) - 1), sv 50 101 2 1 0)
  ]

namedFlavors :: [VRFTiebreakerFlavor]
namedFlavors =
  [ UnrestrictedVRFTiebreaker
  , RestrictedVRFTiebreaker (SlotNo 5)
  , RestrictedVRFTiebreaker (SlotNo 0)
  ]

exportNamed :: IO ()
exportNamed =
  forM_ namedCases $ \(name, ours, cand) ->
    forM_ namedFlavors $ \cfg ->
      putLine $ A.object $ ("name" .= name) : answersJ cfg ours cand

{-------------------------------------------------------------------------------
  The per-era flavor (Shelley/Ledger/Config.hs)
-------------------------------------------------------------------------------}

-- | @shelleyVRFTiebreakerFlavor@ of @mkShelleyBlockConfig@ for every
-- Shelley-based era of @CardanoEras@ (with the protocol each era runs
-- there, Cardano/Block.hs), for the Shelley genesis read from stdin (only
-- its system start and network magic are read by mkShelleyBlockConfig).
exportEraFlavors :: IO ()
exportEraFlavors = do
  input <- BS.getContents
  genesis <- case A.eitherDecodeStrict input of
    Left err -> hPutStrLn stderr ("bad Shelley genesis: " <> err) >> exitWith (ExitFailure 2)
    Right (g :: ShelleyGenesis) -> pure g
  let pv = SL.ProtVer (SL.natVersion @10) 0
      row :: String -> VRFTiebreakerFlavor -> IO ()
      row era f = putLine (A.object ["era" .= era, "flavor" .= flavorJ f])
  row "Shelley" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (TPraos StandardCrypto) ShelleyEra))
  row "Allegra" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (TPraos StandardCrypto) AllegraEra))
  row "Mary" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (TPraos StandardCrypto) MaryEra))
  row "Alonzo" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (TPraos StandardCrypto) AlonzoEra))
  row "Babbage" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (Praos StandardCrypto) BabbageEra))
  row "Conway" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (Praos StandardCrypto) ConwayEra))
  row "Dijkstra" $ shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig pv genesis [] :: BlockConfig (ShelleyBlock (Praos StandardCrypto) DijkstraEra))

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

usage :: IO a
usage = do
  hPutStrLn stderr $
    unlines
      [ "usage: consensus-traces --version"
      , "       consensus-traces version --json"
      , "       consensus-traces chain-order MODE SEED0 COUNT SIZES"
      , "         MODE: any | equal-block-no | equal-slot | equal-issuer-and-slot"
      , "       consensus-traces chain-order-named"
      , "       consensus-traces era-flavors < shelley-genesis.json"
      , "       consensus-traces tasty [TASTY OPTIONS]   (Haskell's own SelectView tests)"
      ]
  exitWith (ExitFailure 2)

main :: IO ()
main = do
  hSetBinaryMode stdout True
  hSetBinaryMode stdin True
  args <- getArgs
  case args of
    ["--version"] -> do
      putStrLn ("consensus-traces for cardano-node 11.2.4 (" <> compilerVersion <> ")")
      mapM_ (\(p, v) -> putStrLn (p <> " " <> v)) linkedVersions
    ["version", "--json"] ->
      putLine $
        A.object
          [ "compiler" .= compilerVersion
          , "packages" .= A.object [(K.fromString p, A.toJSON v) | (p, v) <- linkedVersions]
          ]
    ["chain-order", m, s, c, z]
      | Just mode <- parseMode m
      , [(seed0, "")] <- reads s
      , [(count, "")] <- reads c
      , [(sizes, "")] <- reads z
      , sizes > 0 ->
          exportGenerated mode seed0 count sizes
    ["chain-order-named"] -> exportNamed
    ["era-flavors"] -> exportEraFlavors
    ("tasty" : rest) -> withArgs rest (defaultMainWithTestEnv defaultTestEnvConfig SelectViewTest.tests)
    _ -> usage
