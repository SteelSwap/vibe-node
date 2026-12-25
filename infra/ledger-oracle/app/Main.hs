-- | ledger-oracle: see ../README.md.
module Main (main) where

import qualified Data.Aeson as A
import qualified Data.ByteString.Lazy.Char8 as BSL8
import LedgerOracle.Rpc (serve, versionJson)
import LedgerOracle.Version (compilerVersionString, linkedVersions, oracleTarget)
import System.Environment (getArgs)
import System.Exit (exitWith, ExitCode (..))
import System.IO (hPutStrLn, stderr)

main :: IO ()
main =
  getArgs >>= \args -> case args of
    ["--version"] -> do
      putStrLn ("ledger-oracle for " <> oracleTarget <> " (" <> compilerVersionString <> ")")
      mapM_ (\(p, v) -> putStrLn (p <> " " <> v)) linkedVersions
    ["version", "--json"] -> BSL8.putStrLn (A.encode versionJson)
    ["serve"] -> serve
    [] -> serve
    ("gen-header" : _) -> do
      hPutStrLn stderr "gen-header is its own executable in this image: docker run --entrypoint gen-header (README.md, \"Header generator (gen-header)\")"
      exitWith (ExitFailure 2)
    _ -> do
      hPutStrLn stderr "usage: ledger-oracle [serve | --version | version --json]"
      exitWith (ExitFailure 64)
