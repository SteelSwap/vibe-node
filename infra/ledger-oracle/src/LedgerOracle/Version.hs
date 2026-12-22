{-# LANGUAGE CPP #-}

-- | The library versions this binary was linked against.
--
-- cabal defines a @VERSION_<package>@ macro for every package in the
-- library's build-depends, so these strings are the versions the solver
-- actually picked, not what we hoped for. Compare them with the "Package
-- changelogs" table of the cardano-node 11.2.4 release notes.
module LedgerOracle.Version (
  oracleTarget,
  linkedVersions,
  compilerVersionString,
) where

import Data.Version (showVersion)
import System.Info (compilerName, fullCompilerVersion)

-- | The node release whose library set this oracle reproduces.
oracleTarget :: String
oracleTarget = "cardano-node 11.2.4"

compilerVersionString :: String
compilerVersionString = compilerName <> "-" <> showVersion fullCompilerVersion

linkedVersions :: [(String, String)]
linkedVersions =
  [ ("cardano-ledger-allegra", VERSION_cardano_ledger_allegra)
  , ("cardano-ledger-alonzo", VERSION_cardano_ledger_alonzo)
  , ("cardano-ledger-api", VERSION_cardano_ledger_api)
  , ("cardano-ledger-babbage", VERSION_cardano_ledger_babbage)
  , ("cardano-ledger-binary", VERSION_cardano_ledger_binary)
  , ("cardano-ledger-byron", VERSION_cardano_ledger_byron)
  , ("cardano-ledger-conway", VERSION_cardano_ledger_conway)
  , ("cardano-ledger-core", VERSION_cardano_ledger_core)
  , ("cardano-ledger-dijkstra", VERSION_cardano_ledger_dijkstra)
  , ("cardano-ledger-mary", VERSION_cardano_ledger_mary)
  , ("cardano-ledger-shelley", VERSION_cardano_ledger_shelley)
  , ("cardano-protocol", VERSION_cardano_protocol)
  , ("cardano-protocol-tpraos", VERSION_cardano_protocol_tpraos)
  , ("ouroboros-consensus", VERSION_ouroboros_consensus)
  , ("ouroboros-network", VERSION_ouroboros_network)
  , ("cardano-diffusion", VERSION_cardano_diffusion)
  , ("cardano-binary", VERSION_cardano_binary)
  , ("cardano-crypto-class", VERSION_cardano_crypto_class)
  , ("cardano-crypto-praos", VERSION_cardano_crypto_praos)
  , ("cardano-slotting", VERSION_cardano_slotting)
  , ("cardano-strict-containers", VERSION_cardano_strict_containers)
  , ("plutus-core", VERSION_plutus_core)
  , ("plutus-ledger-api", VERSION_plutus_ledger_api)
  , ("cborg", VERSION_cborg)
  ]
