{-# LANGUAGE CPP #-}

-- | Stand-in for the @Paths_ouroboros_consensus@ module that cabal generates
-- when gen-header is built inside the ouroboros-consensus package
-- (ouroboros-consensus.cabal:2229-2232). Haskell's GenHeader.Parsers imports
-- only 'version' from it, for the @--help@ text. Here the wrapper package is
-- @gen-header@, so cabal generates @Paths_gen_header@ instead; this module
-- gives the same 'version', read from cabal's @VERSION_ouroboros_consensus@
-- macro, i.e. the ouroboros-consensus version gen-header actually links
-- (5.5.0.0, pinned by cabal.project and the freeze file).
module Paths_ouroboros_consensus (version) where

import Data.Version (Version, parseVersion)
import Text.ParserCombinators.ReadP (readP_to_S)

version :: Version
version = case [v | (v, "") <- readP_to_S parseVersion VERSION_ouroboros_consensus] of
  [v] -> v
  _ -> error ("unparseable ouroboros-consensus version " <> VERSION_ouroboros_consensus)
