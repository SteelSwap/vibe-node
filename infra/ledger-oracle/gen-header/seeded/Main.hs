{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}

-- | gen-header-seeded: Haskell's Praos header generator, run from a seed.
--
-- This Main is ours (vibe-node m7.0.10c), not Haskell's. It exists because
-- Haskell's gen-header cannot be seeded. Its @generate --count n@
-- (Cardano.Tools.Headers.run, Cardano/Tools/Headers.hs:65-69) prints
-- @generateSamples n@, and
--
-- > generateSamples n = generate (resize n genSample)
--
-- (Test/Ouroboros/Consensus/Protocol/Praos/Header.hs:127-128; paths under
-- vendor/ouroboros-consensus at 88ae3dbc). QuickCheck 2.18.0.0's
--
-- > generate (MkGen g) = do r <- newQCGen; return (g r 30)
--
-- (QuickCheck-2.18.0.0 src/Test/QuickCheck/Gen.hs:236-239) takes a fresh
-- seed from the system on every call (newQCGen, src/Test/QuickCheck/Random.hs:79-84),
-- so two runs never print the same bytes.
--
-- This Main runs the same generator, @resize n genSample@, through
-- QuickCheck's own runner with a fixed seed instead: @unGen@ (the field of
-- @newtype Gen@, Gen.hs:66-69) applied to @mkQCGen seed@ (Random.hs:86-91:
-- a splitmix @mkSMGen@ seed; QCGen wraps splitmix's SMGen on GHC,
-- Random.hs:18-22) and to 'generateSize', the size 30 that @generate@ passes.
-- @resize n@ replaces that size with @n@ (Gen.hs:144-146), as it does in
-- @generateSamples@. It then prints the 'Sample' exactly as @run@ does
-- (@LBS.putStr $ Json.encode sample <> "\n"@, Headers.hs:67-69), with
-- Haskell's own ToJSON instances (Header.hs:137-138, :287-294, :340-364).
--
-- Every value in a sample (the context, the mutation, the header and its
-- signatures) is drawn by 'genSample' (Header.hs:144-148), compiled from the
-- ouroboros-consensus 5.5.0.0 library this program links. Nothing here
-- generates, mutates or encodes anything itself: the only code of ours is
-- the option parser and the seed. The output is what @generate@ would print
-- if @newQCGen@ had returned @mkQCGen seed@, so Haskell's unchanged
-- @gen-header validate@ reads and judges it.
--
-- The same seed and count give the same bytes on every run and every build
-- of the same plan: the generator is a pure 'Gen', and the seed-to-sample
-- mapping is fixed by the versions in ../cabal.project.freeze (QuickCheck
-- 2.18.0.0, splitmix 0.1.3.2, random 1.3.1 and the crypto libraries).
-- See ../README.md, "Header generator (gen-header)".
module Main (main) where

import Cardano.Crypto.Init (cryptoInit)
import qualified Data.Aeson as Json
import qualified Data.ByteString.Lazy as LBS
import Main.Utf8 (withUtf8)
import Options.Applicative
  ( Parser
  , ParserInfo
  , auto
  , execParser
  , help
  , helper
  , info
  , long
  , metavar
  , option
  , progDesc
  , (<**>)
  )
import Test.Ouroboros.Consensus.Protocol.Praos.Header (genSample)
import Test.QuickCheck (resize)
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Random (mkQCGen)

data Options = Options
  { seed :: !Int
  , count :: !Int
  }

-- | The size QuickCheck's @generate@ runs a generator at
-- (QuickCheck-2.18.0.0 src/Test/QuickCheck/Gen.hs:233-239: "The size passed
-- to the generator is always 30"). @resize count@ overrides it, so it does
-- not change the output; it is passed so that the call is @generate@'s with
-- only the seed replaced.
generateSize :: Int
generateSize = 30

main :: IO ()
main = withUtf8 $ do
  -- As gen-header's Main (ouroboros-consensus-cardano/app/gen-header.hs:9-12).
  cryptoInit
  Options{seed, count} <- execParser argsParser
  let sample = unGen (resize count genSample) (mkQCGen seed) generateSize
  LBS.putStr $ Json.encode sample <> "\n"

argsParser :: ParserInfo Options
argsParser =
  info
    (optionsParser <**> helper)
    ( progDesc
        "gen-header-seeded - Haskell's gen-header generate (generateSamples), run with a fixed QuickCheck seed"
    )

optionsParser :: Parser Options
optionsParser =
  Options
    <$> option
      auto
      (long "seed" <> metavar "INT" <> help "QuickCheck seed (mkQCGen)")
    <*> option
      auto
      (long "count" <> metavar "INT" <> help "Number of headers to generate, as gen-header generate --count")
