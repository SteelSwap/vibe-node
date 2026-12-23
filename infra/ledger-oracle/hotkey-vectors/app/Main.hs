{-# LANGUAGE DataKinds #-}
{-# LANGUAGE LambdaCase #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | hotkey-vectors: see ../../README.md, "HotKey vectors".
--
-- Runs Haskell's own HotKey (ouroboros-consensus 5.5.0.0,
-- Ouroboros.Consensus.Protocol.Ledger.HotKey), praosCheckCanForge and
-- forgePraosFields (Ouroboros.Consensus.Protocol.Praos) on the cardano-cli
-- KES fixtures and prints every call's result as one JSON document. Nothing
-- here re-implements HotKey: each step calls the library function and
-- records what it returned (or the 'error' it raised).
--
-- Usage: hotkey-vectors KES_SKEY OPCERT OPCERT2 COLD_VKEY
-- (the cardano-cli text envelopes in
-- packages/vibe-cardano/tests/crypto/fixtures/cardano-cli).
module Main (main) where

import qualified Cardano.Crypto.DSIGN as DSIGN
import qualified Cardano.Crypto.KES as KES
import Cardano.Crypto.Libsodium (sodiumInit)
import Cardano.Crypto.Seed (mkSeedFromBytes)
import qualified Cardano.Crypto.VRF as VRF
import Cardano.Ledger.BaseTypes
  ( BoundedRational (boundRational)
  , mkActiveSlotCoeff
  , mkNonceFromNumber
  )
import Cardano.Ledger.BaseTypes.NonZero (knownNonZeroBounded)
import Cardano.Ledger.Binary (decodeFull', natVersion)
import Cardano.Ledger.Keys (KeyRole (..), VKey (..))
import Cardano.Protocol.Crypto (Crypto (..), StandardCrypto)
import Cardano.Protocol.Praos.VRF (mkInputVRF)
import Cardano.Protocol.TPraos.OCert (KESPeriod (..), OCert (..))
import Cardano.Slotting.EpochInfo (fixedEpochInfo)
import Cardano.Slotting.Slot (EpochSize (..), SlotNo (..))
import Cardano.Slotting.Time (mkSlotLength)
import Control.Exception (ErrorCall (..), evaluate, try)
import Control.Monad (foldM)
import Control.Tracer (nullTracer)
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import Data.ByteString.Builder (toLazyByteString, word64BE)
import qualified Data.ByteString.Char8 as BS8
import qualified Data.ByteString.Lazy as BSL
import qualified Data.ByteString.Lazy.Char8 as BSL8
import qualified Data.Text as T
import qualified Data.Text.Encoding as T
import Data.Word (Word64)
import Ouroboros.Consensus.Block.Forging (UpdateInfo (..))
import Ouroboros.Consensus.Config.SecurityParam (SecurityParam (..))
import Ouroboros.Consensus.Protocol.Ledger.HotKey (HotKey, KESEvolutionError (..), KESInfo (..), KESStatus (..))
import qualified Ouroboros.Consensus.Protocol.Ledger.HotKey as HotKey
import Ouroboros.Consensus.Protocol.Praos
  ( ConsensusConfig (..)
  , Praos
  , PraosCannotForge (..)
  , PraosFields (..)
  , PraosIsLeader (..)
  , PraosParams (..)
  , PraosToSign (..)
  , forgePraosFields
  , praosCheckCanForge
  )
import Ouroboros.Consensus.Protocol.Praos.Common
  ( MaxMajorProtVer (..)
  , PraosCanBeLeader (..)
  , PraosCredentialsSource (..)
  , instantiatePraosCredentials
  )
import System.Environment (getArgs)
import System.Exit (die)

type C = StandardCrypto

hex :: BS.ByteString -> T.Text
hex = T.decodeUtf8 . B16.encode

unhex :: T.Text -> BS.ByteString
unhex t = either error id (B16.decode (T.encodeUtf8 t))

{-------------------------------------------------------------------------------
  Fixtures (cardano-cli text envelopes)
-------------------------------------------------------------------------------}

envelopeCbor :: FilePath -> IO BS.ByteString
envelopeCbor path = do
  raw <- BS.readFile path
  case A.eitherDecodeStrict raw >>= A.parseEither (A.withObject "envelope" (.: "cborHex")) of
    Left e -> die (path <> ": " <> e)
    Right h -> pure (unhex h)

readUnsoundKey :: FilePath -> IO (KES.UnsoundPureSignKeyKES (KES C))
readUnsoundKey path = do
  cbor <- envelopeCbor path
  raw <- either (die . show) pure (decodeFull' @BS.ByteString (natVersion @2) cbor)
  maybe (die "rawDeserialiseUnsoundPureSignKeyKES failed") pure (KES.rawDeserialiseUnsoundPureSignKeyKES raw)

readOCert :: FilePath -> IO (OCert C)
readOCert path = do
  cbor <- envelopeCbor path
  (ocert, _cold :: VKey BlockIssuer) <-
    either (die . show) pure (decodeFull' @(OCert C, VKey BlockIssuer) (natVersion @2) cbor)
  pure ocert

readColdVKey :: FilePath -> IO (VKey BlockIssuer)
readColdVKey path = do
  cbor <- envelopeCbor path
  raw <- either (die . show) pure (decodeFull' @BS.ByteString (natVersion @2) cbor)
  maybe (die "rawDeserialiseVerKeyDSIGN failed") (pure . VKey) (DSIGN.rawDeserialiseVerKeyDSIGN raw)

{-------------------------------------------------------------------------------
  JSON forms
-------------------------------------------------------------------------------}

periodJ :: KESPeriod -> A.Value
periodJ = A.toJSON . unKESPeriod

infoJ :: KESInfo -> A.Value
infoJ KESInfo{kesStartPeriod, kesEndPeriod, kesEvolution} =
  A.object
    [ "start_period" .= periodJ kesStartPeriod
    , "end_period" .= periodJ kesEndPeriod
    , "evolution" .= kesEvolution
    ]

evoErrJ :: KESEvolutionError -> A.Value
evoErrJ = \case
  KESCouldNotEvolve i p ->
    A.object ["tag" .= ("KESCouldNotEvolve" :: T.Text), "info" .= infoJ i, "target_period" .= periodJ p]
  KESKeyAlreadyPoisoned i p ->
    A.object ["tag" .= ("KESKeyAlreadyPoisoned" :: T.Text), "info" .= infoJ i, "target_period" .= periodJ p]

updJ :: UpdateInfo KESInfo KESEvolutionError -> A.Value
updJ = \case
  Updated i -> A.object ["tag" .= ("Updated" :: T.Text), "info" .= infoJ i]
  UpdateFailed e -> A.object ["tag" .= ("UpdateFailed" :: T.Text), "error" .= evoErrJ e]

statusJ :: KESStatus -> A.Value
statusJ = \case
  BeforeKESStart g s ->
    A.object ["tag" .= ("BeforeKESStart" :: T.Text), "given_period" .= periodJ g, "start_period" .= periodJ s]
  InKESRange e -> A.object ["tag" .= ("InKESRange" :: T.Text), "evolution" .= e]
  AfterKESEnd g e ->
    A.object ["tag" .= ("AfterKESEnd" :: T.Text), "given_period" .= periodJ g, "end_period" .= periodJ e]

ocertBytes :: OCert C -> [BS.ByteString]
ocertBytes OCert{ocertVkHot, ocertN, ocertKESPeriod = KESPeriod p, ocertSigma = DSIGN.SignedDSIGN sig} =
  [ KES.rawSerialiseVerKeyKES ocertVkHot
  , w64 ocertN
  , w64 (fromIntegral p)
  , DSIGN.rawSerialiseSigDSIGN sig
  ]

ocertJ :: OCert C -> A.Value
ocertJ ocert@OCert{ocertN, ocertKESPeriod} =
  A.object
    [ "vk_hot" .= hex (head (ocertBytes ocert))
    , "n" .= ocertN
    , "kes_period" .= periodJ ocertKESPeriod
    , "sigma" .= hex (ocertBytes ocert !! 3)
    ]

w64 :: Word64 -> BS.ByteString
w64 = BSL.toStrict . toLazyByteString . word64BE

{-------------------------------------------------------------------------------
  Steps
-------------------------------------------------------------------------------}

-- | What a step asks the hot key (or the protocol functions around it).
data Op
  = Evolve Word
  | Sign BS.ByteString
  | GetOCert
  | Status Word
  | CheckCanForge Word64 Word64 -- ^ slot, slotsPerKESPeriod
  | ForgeFields
  | Finalize

opJ :: Op -> A.Value
opJ = \case
  Evolve p -> A.object ["op" .= ("evolve" :: T.Text), "period" .= p]
  Sign m -> A.object ["op" .= ("sign" :: T.Text), "message" .= hex m]
  GetOCert -> A.object ["op" .= ("get_ocert" :: T.Text)]
  Status p -> A.object ["op" .= ("kes_status" :: T.Text), "period" .= p]
  CheckCanForge s k -> A.object ["op" .= ("check_can_forge" :: T.Text), "slot" .= s, "slots_per_kes_period" .= k]
  ForgeFields -> A.object ["op" .= ("forge_praos_fields" :: T.Text)]
  Finalize -> A.object ["op" .= ("finalize" :: T.Text)]

-- | A Praos config in which only 'praosSlotsPerKESPeriod' matters:
-- 'praosCheckCanForge' (Praos.hs:697-717) reads nothing else. The other
-- fields are the mainnet values, for completeness.
praosConfig :: Word64 -> ConsensusConfig (Praos C)
praosConfig slotsPerKESPeriod =
  PraosConfig
    { praosParams =
        PraosParams
          { praosSlotsPerKESPeriod = slotsPerKESPeriod
          , praosLeaderF = mkActiveSlotCoeff (maybe (error "f") id (boundRational 0.05))
          , praosSecurityParam = SecurityParam (knownNonZeroBounded @2160)
          , praosMaxKESEvo = 62
          , praosMaxMajorPV = MaxMajorProtVer (natVersion @10)
          , praosRandomnessStabilisationWindow = 172800
          }
    , praosEpochInfo = fixedEpochInfo (EpochSize 432000) (mkSlotLength 1)
    }

data Ctx = Ctx
  { ctxCanBeLeader :: PraosCanBeLeader C
  , ctxIsLeader :: PraosIsLeader C
  }

-- | The bytes the forged fields sign in the 'ForgeFields' step: every
-- 'PraosToSign' field, raw, in order (a ByteString is 'Signable' for
-- Sum6KES through SignableRepresentation). Real headers sign a HeaderBody;
-- this keeps the check independent of the header codec.
mkToSign :: PraosToSign C -> BS.ByteString
mkToSign
  PraosToSign
    { praosToSignIssuerVK = VKey vk
    , praosToSignVrfVK
    , praosToSignVrfRes
    , praosToSignOCert
    } =
    BS.concat $
      [ DSIGN.rawSerialiseVerKeyDSIGN vk
      , VRF.rawSerialiseVerKeyVRF praosToSignVrfVK
      , VRF.getOutputVRFBytes (VRF.certifiedOutput praosToSignVrfRes)
      , VRF.rawSerialiseCertVRF (VRF.certifiedProof praosToSignVrfRes)
      ]
        <> ocertBytes praosToSignOCert

snapshot :: HotKey C IO -> IO A.Value
snapshot hk = do
  info <- HotKey.getInfo hk
  poisoned <- HotKey.isPoisoned hk
  ocert <- HotKey.getOCertMaybe hk
  pure $
    A.object
      [ "info" .= infoJ info
      , "absolute_period" .= periodJ (HotKey.kesAbsolutePeriod info)
      , "is_poisoned" .= poisoned
      , "ocert" .= maybe A.Null ocertJ ocert
      ]

runOp :: Ctx -> HotKey C IO -> Op -> IO A.Value
runOp ctx hk = \case
  Evolve p -> updJ <$> HotKey.evolve hk (KESPeriod p)
  Sign m -> do
    KES.SignedKES sig <- HotKey.sign hk m
    let b = KES.rawSerialiseSigKES sig
    _ <- evaluate (BS.length b)
    pure (A.object ["signature" .= hex b])
  GetOCert -> do
    ocert <- HotKey.getOCert hk
    pure (A.object ["ocert" .= ocertJ ocert])
  Status p -> do
    info <- HotKey.getInfo hk
    pure (statusJ (HotKey.kesStatus info (KESPeriod p)))
  CheckCanForge slot k -> do
    info <- HotKey.getInfo hk
    pure $ case praosCheckCanForge (praosConfig k) (SlotNo slot) info of
      Right () -> A.object ["tag" .= ("CanForge" :: T.Text)]
      Left (PraosCannotForgeKeyNotUsableYet cur start) ->
        A.object
          [ "tag" .= ("PraosCannotForgeKeyNotUsableYet" :: T.Text)
          , "current_kes_period" .= periodJ cur
          , "start_kes_period" .= periodJ start
          ]
  ForgeFields -> do
    PraosFields{praosSignature = KES.SignedKES sig, praosToSign} <-
      forgePraosFields hk (ctxCanBeLeader ctx) (ctxIsLeader ctx) mkToSign
    let b = KES.rawSerialiseSigKES sig
    _ <- evaluate (BS.length b)
    pure (A.object ["to_sign" .= hex praosToSign, "signature" .= hex b])
  Finalize -> A.Null <$ HotKey.finalize hk

-- | Run the steps in order. An 'error' is recorded as the step's outcome; an
-- 'error' out of 'evolve' (\"Could not update KES key\") ends the scenario,
-- because Haskell leaves the state with an erased key then (HotKey.hs:429-438).
runSteps :: Ctx -> HotKey C IO -> [Op] -> IO [A.Value]
runSteps _ _ [] = pure []
runSteps ctx hk (op : ops) = do
  r <- try @ErrorCall (runOp ctx hk op)
  case r of
    Left (ErrorCall err) -> do
      let base = ["call" .= opJ op, "error" .= err]
      case op of
        Evolve _ -> pure [A.object (base <> ["after" .= A.Null])]
        _ -> do
          after <- snapshot hk
          rest <- runSteps ctx hk ops
          pure (A.object (base <> ["after" .= after]) : rest)
    Right v -> do
      after <- snapshot hk
      rest <- runSteps ctx hk ops
      pure (A.object ["call" .= opJ op, "result" .= v, "after" .= after] : rest)

{-------------------------------------------------------------------------------
  Scenarios
-------------------------------------------------------------------------------}

-- | How the scenario's hot key is made.
data Make
  = -- | 'instantiatePraosCredentials' with 'PraosCredentialsUnsound': the node's
    -- own path for key files (Praos/Common.hs:310-326), i.e. 'mkHotKey' at the
    -- opcert's start period.
    FromCredentials String Word64
  | -- | 'mkHotKeyAtEvolution' with a key already evolved that many times.
    AtEvolution String Word Word64
  | -- | 'mkEmptyHotKey'.
    Empty Word64

makeJ :: Make -> A.Value
makeJ = \case
  FromCredentials oc m ->
    A.object ["kind" .= ("instantiatePraosCredentials" :: T.Text), "opcert" .= oc, "max_kes_evolutions" .= m]
  AtEvolution oc e m ->
    A.object ["kind" .= ("mkHotKeyAtEvolution" :: T.Text), "opcert" .= oc, "evolution" .= e, "max_kes_evolutions" .= m]
  Empty m -> A.object ["kind" .= ("mkEmptyHotKey" :: T.Text), "max_kes_evolutions" .= m]

data Fixtures = Fixtures
  { fxKey :: KES.UnsoundPureSignKeyKES (KES C)
  , fxOCerts :: [(String, OCert C)]
  }

ocertNamed :: Fixtures -> String -> OCert C
ocertNamed fx n = maybe (error ("no opcert " <> n)) id (lookup n (fxOCerts fx))

make :: Fixtures -> Make -> IO (HotKey C IO)
make fx = \case
  FromCredentials oc m ->
    instantiatePraosCredentials m nullTracer (PraosCredentialsUnsound (ocertNamed fx oc) (fxKey fx))
  AtEvolution oc e m -> do
    sk0 <- KES.unsoundPureSignKeyKESToSoundSignKeyKES (fxKey fx)
    sk <-
      foldM
        ( \k t ->
            KES.updateKES () k t >>= \case
              Nothing -> die "updateKES failed while preparing the key"
              Just k' -> k' <$ KES.forgetSignKeyKES k
        )
        sk0
        [0 .. e - 1]
    let ocert = ocertNamed fx oc
    HotKey.mkHotKeyAtEvolution e ocert sk (ocertKESPeriod ocert) m
  Empty m -> HotKey.mkEmptyHotKey m

msg :: String -> Int -> Op
msg name i = Sign (BS8.pack ("vibe hotkey vector " <> name <> " " <> show i))

mainnetKES :: Word64
mainnetKES = 129600

-- | Scenario name, maker, steps. The opcert fixture starts at KES period 7
-- (throwaway.opcert) or 9 (throwaway2.opcert); mainnet maxKESEvolutions = 62.
scenarios :: [(String, Make, [Op])]
scenarios =
  [ let n = "lifecycle_max62"
     in ( n
        , FromCredentials "throwaway.opcert" 62
        , [ Status 0, Status 6, Status 7, Status 68, Status 69, Status 100
          , CheckCanForge (7 * mainnetKES - 1) mainnetKES
          , CheckCanForge (7 * mainnetKES) mainnetKES
          , GetOCert
          , msg n 0
          , Evolve 0
          , Evolve 6
          , msg n 1
          , Evolve 7
          , msg n 2
          , Evolve 8
          , msg n 3
          , Evolve 8
          , Evolve 5
          , Evolve 7
          , msg n 4
          , Evolve 22
          , msg n 5
          , Evolve 23
          , msg n 6
          , Evolve 38
          , msg n 7
          , Evolve 39
          , msg n 8
          , Evolve 40
          , msg n 9
          , Evolve 55
          , msg n 10
          , Evolve 68
          , msg n 11
          , Status 68
          , CheckCanForge (68 * mainnetKES) mainnetKES
          , GetOCert
          , Evolve 69
          , GetOCert
          , msg n 12
          , Evolve 70
          , Evolve 7
          , CheckCanForge (70 * mainnetKES) mainnetKES
          , CheckCanForge (6 * mainnetKES) mainnetKES
          , ForgeFields
          , Finalize
          ]
        )
  , let n = "jump_past_end_max62"
     in (n, FromCredentials "throwaway.opcert" 62, [msg n 0, Evolve 69, msg n 1, Evolve 69])
  , let n = "jump_far_past_end_max62"
     in (n, FromCredentials "throwaway.opcert" 62, [Evolve 1000, Status 1000])
  , let n = "jump_to_last_max62"
     in (n, FromCredentials "throwaway.opcert" 62, [Evolve 68, msg n 0, Evolve 69])
  , let n = "full_tree_max64"
     in (n, FromCredentials "throwaway.opcert" 64, [Evolve 70, msg n 0, Status 71, Evolve 71])
  , let n = "beyond_sum6_max65"
     in (n, FromCredentials "throwaway.opcert" 65, [Evolve 70, msg n 0, Evolve 71])
  , let n = "beyond_sum6_one_jump_max65"
     in (n, FromCredentials "throwaway.opcert" 65, [Evolve 71])
  , let n = "small_max_evolutions_max2"
     in (n, FromCredentials "throwaway.opcert" 2, [Evolve 8, msg n 0, Evolve 9, msg n 1])
  , let n = "zero_max_evolutions_max0"
     in (n, FromCredentials "throwaway.opcert" 0, [Status 7, msg n 0, Evolve 6, Evolve 7, msg n 1])
  , let n = "at_evolution_5"
     in ( n
        , AtEvolution "throwaway.opcert" 5 62
        , [msg n 0, Evolve 9, Evolve 12, msg n 1, Evolve 13, msg n 2, Evolve 69, Evolve 70]
        )
  , let n = "empty_max62"
     in ( n
        , Empty 62
        , [GetOCert, msg n 0, Status 0, CheckCanForge 0 mainnetKES, Evolve 0, Evolve 10, ForgeFields, Finalize]
        )
  , let n = "finalize_then_use"
     in (n, FromCredentials "throwaway.opcert" 62, [Finalize, msg n 0, Evolve 8, msg n 1, Finalize])
  , let n = "opcert2_start9_spkp100"
     in ( n
        , FromCredentials "throwaway2.opcert" 62
        , [ CheckCanForge 899 100, CheckCanForge 900 100, CheckCanForge 0 100
          , Evolve 8, msg n 0, Evolve 9, Evolve 10, msg n 1, GetOCert
          , Evolve 70, msg n 2, Evolve 71
          ]
        )
  , let n = "forge_fields"
     in ( n
        , FromCredentials "throwaway.opcert" 62
        , [ForgeFields, Evolve 10, ForgeFields, Evolve 69, ForgeFields]
        )
  ]

{-------------------------------------------------------------------------------
  Main
-------------------------------------------------------------------------------}

-- | VRF inputs of the 'ForgeFields' steps: a fixed seed, and the certified VRF
-- result of 'mkInputVRF' for a fixed slot and nonce.
vrfSeed :: BS.ByteString
vrfSeed = BS8.pack "vibe-node hotkey-vectors vrf 001"

vrfSlot :: Word64
vrfSlot = 9072000

vrfNonce :: Word64
vrfNonce = 7

main :: IO ()
main =
  getArgs >>= \case
    [skeyPath, ocertPath, ocert2Path, coldPath] -> do
      -- As cardano-node does before any KES key is touched (mlocked memory).
      sodiumInit
      usk <- readUnsoundKey skeyPath
      ocert <- readOCert ocertPath
      ocert2 <- readOCert ocert2Path
      cold <- readColdVKey coldPath
      let vrfSk :: VRF.SignKeyVRF (VRF C)
          vrfSk = VRF.genKeyVRF (mkSeedFromBytes vrfSeed)
          certified = VRF.evalCertified () (mkInputVRF (SlotNo vrfSlot) (mkNonceFromNumber vrfNonce)) vrfSk
          ctx =
            Ctx
              { ctxCanBeLeader =
                  PraosCanBeLeader
                    { praosCanBeLeaderColdVerKey = cold
                    , praosCanBeLeaderSignKeyVRF = vrfSk
                    , praosCanBeLeaderCredentialsSource = PraosCredentialsUnsound ocert usk
                    }
              , ctxIsLeader = PraosIsLeader certified
              }
          fx = Fixtures usk [("throwaway.opcert", ocert), ("throwaway2.opcert", ocert2)]
          VKey coldRaw = cold
      out <- mapM
        ( \(name, mk, ops) -> do
            hk <- make fx mk
            steps <- runSteps ctx hk ops
            pure (A.object ["name" .= name, "make" .= makeJ mk, "steps" .= steps])
        )
        scenarios
      BSL8.putStrLn $
        A.encode $
          A.object
            [ "generator" .= ("hotkey-vectors" :: T.Text)
            , "haskell" .= ("ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4): Ouroboros.Consensus.Protocol.Ledger.HotKey, Ouroboros.Consensus.Protocol.Praos" :: T.Text)
            , "cold_vk" .= hex (DSIGN.rawSerialiseVerKeyDSIGN coldRaw)
            , "opcerts" .= A.object ["throwaway.opcert" .= ocertJ ocert, "throwaway2.opcert" .= ocertJ ocert2]
            , "vrf"
                .= A.object
                  [ "seed" .= hex vrfSeed
                  , "sign_key" .= hex (VRF.rawSerialiseSignKeyVRF vrfSk)
                  , "ver_key" .= hex (VRF.rawSerialiseVerKeyVRF (VRF.deriveVerKeyVRF vrfSk))
                  , "input_slot" .= vrfSlot
                  , "input_nonce_number" .= vrfNonce
                  , "output" .= hex (VRF.getOutputVRFBytes (VRF.certifiedOutput certified))
                  , "proof" .= hex (VRF.rawSerialiseCertVRF (VRF.certifiedProof certified))
                  ]
            , "scenarios" .= out
            ]
    _ -> die "usage: hotkey-vectors KES_SKEY OPCERT OPCERT2 COLD_VKEY"
