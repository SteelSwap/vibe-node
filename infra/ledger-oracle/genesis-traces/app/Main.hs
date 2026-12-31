{-# LANGUAGE CPP #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE OverloadedStrings #-}

-- | genesis-traces (M7.0.16, VNODE-801): runs the Genesis code of the
-- cardano-node 11.2.4 build plan and Haskell's own Genesis tests, and writes
-- what they answer as JSON lines. A test oracle for vibe-node, not node
-- code. The subcommands, their inputs and their outputs are documented in
-- tests/conformance/vectors/genesis/README.md; ../README.md ("Genesis
-- traces") says how the image is built and the vectors frozen.
module Main (main) where

import qualified Data.Aeson as A
import Data.Aeson ((.=))
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.Map.Strict as Map
import Data.Version (showVersion)
import GenesisTraces.Config (runConfig)
import GenesisTraces.Csj (runCsjGovernor)
import GenesisTraces.FetchGenesis (runFetchGenesis)
import GenesisTraces.Gdd (runGddRun, runGddStatic)
import GenesisTraces.Gsm (runGsmGen, runGsmRun)
import GenesisTraces.LeakyBucket (runLeakyBucketGen, runLeakyBucketRun)
import GenesisTraces.Outbound (runOutbound)
import GenesisTraces.PeerSim (runPeerSim, runPeerSimList)
import System.Environment (getArgs, withArgs)
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, hSetBinaryMode, stderr, stdin, stdout)
import System.Info (compilerName, fullCompilerVersion)
import Test.Tasty (testGroup)
import qualified Test.Consensus.GSM as GSM
import qualified Test.Consensus.Genesis.Tests as Genesis
import qualified Test.Ouroboros.Consensus.Util.LeakyBucket.Tests as LeakyBucket
import Test.Util.TestEnv (defaultMainWithTestEnv, defaultTestEnvConfig)
import Text.Read (readMaybe)

-- | Every package whose code decides a vector, as cabal linked it.
linkedVersions :: [(String, String)]
linkedVersions =
  [ ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("ouroboros-network", VERSION_ouroboros_network)
  , ("cardano-diffusion", VERSION_cardano_diffusion)
  , ("io-sim", VERSION_io_sim)
  , ("io-classes", VERSION_io_classes)
  , ("QuickCheck", VERSION_QuickCheck)
  , ("quickcheck-dynamic", VERSION_quickcheck_dynamic)
  , ("random", VERSION_random)
  , ("cardano-ledger-core", VERSION_cardano_ledger_core)
  , ("aeson", VERSION_aeson)
  , ("tasty", VERSION_tasty)
  , ("base", VERSION_base)
  ]

usage :: IO a
usage = do
  mapM_
    (hPutStrLn stderr)
    [ "usage: genesis-traces --version"
    , "       genesis-traces config                         (stdin)"
    , "       genesis-traces leaky-bucket gen SEED0 COUNT MAXSIZE"
    , "       genesis-traces leaky-bucket run               (stdin)"
    , "       genesis-traces gsm gen SEED0 COUNT MAXSIZE"
    , "       genesis-traces gsm run                        (stdin)"
    , "       genesis-traces gdd static SEED0 COUNT MAXSIZE"
    , "       genesis-traces gdd run                        (stdin)"
    , "       genesis-traces outbound-state                 (stdin)"
    , "       genesis-traces fetch-genesis                  (stdin)"
    , "       genesis-traces peer-sim list"
    , "       genesis-traces peer-sim run KEY SEED0 COUNT"
    , "       genesis-traces csj-governor                   (stdin)"
    , "       genesis-traces tasty [TASTY-ARGS]   -- Haskell's own Genesis, GSM and leaky bucket trees"
    ]
  exitWith (ExitFailure 2)

ints :: [String] -> IO [Int]
ints = maybe usage pure . mapM readMaybe

main :: IO ()
main = do
  hSetBinaryMode stdin True
  hSetBinaryMode stdout True
  getArgs >>= \case
    ["--version"] ->
      BSL8.putStrLn . A.encode $
        A.object
          [ "exporter" .= ("genesis-traces" :: String)
          , "compiler" .= (compilerName <> " " <> showVersion fullCompilerVersion)
          , "linked" .= Map.fromList linkedVersions
          ]
    ["config"] -> runConfig
    ["leaky-bucket", "gen", a, b, c] -> ints [a, b, c] >>= \[s, n, m] -> runLeakyBucketGen s n m
    ["leaky-bucket", "run"] -> runLeakyBucketRun
    ["gsm", "gen", a, b, c] -> ints [a, b, c] >>= \[s, n, m] -> runGsmGen s n m
    ["gsm", "run"] -> runGsmRun
    ["gdd", "static", a, b, c] -> ints [a, b, c] >>= \[s, n, m] -> runGddStatic s n m
    ["gdd", "run"] -> runGddRun
    ["outbound-state"] -> runOutbound
    ["fetch-genesis"] -> runFetchGenesis
    ["peer-sim", "list"] -> runPeerSimList
    ["peer-sim", "run", a, b, c] -> ints [a, b, c] >>= \[k, s, n] -> runPeerSim k s n
    ["csj-governor"] -> runCsjGovernor
    ("tasty" : rest) ->
      -- The trees consensus-diffusion-test's Main.hs:21-40 and
      -- consensus-infra-test's Main.hs run, for these three subjects.
      withArgs rest $
        defaultMainWithTestEnv defaultTestEnvConfig $
          testGroup
            "genesis-traces upstream"
            [ Genesis.tests
            , testGroup "GSM" GSM.tests
            , LeakyBucket.tests
            ]
    _ -> usage
