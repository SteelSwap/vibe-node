{-# LANGUAGE DataKinds #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE ScopedTypeVariables #-}
{-# LANGUAGE TypeApplications #-}

-- | The @scripts_needed@ endpoint: Haskell's 'getScriptsNeeded' of a Conway
-- transaction body over a given UTxO (VNODE-713, for M7.4.7's direct
-- comparison of vibe's @get_conway_scripts_needed@). First in the e7 image.
--
-- At the cardano-ledger pin (8af7a3a9), paths under @cardano-ledger/@:
--
-- * the class method is 'getScriptsNeeded' of 'EraUTxO'
--   (@libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:275@), which
--   needs only the UTxO and the body, no ledger state;
-- * Conway's instance is 'getConwayScriptsNeeded'
--   (@eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:62-105,128@):
--   spending, withdrawing, certifying, minting, voting, then proposing, each
--   part indexed over its own whole collection ('zipAsIxItem',
--   @eras/alonzo/impl/src/Cardano/Ledger/Alonzo/UTxO.hs:364-368@; the
--   spending, withdrawing and minting parts @:370-411@);
-- * @ScriptsNeeded ConwayEra@ is 'AlonzoScriptsNeeded'
--   (@Alonzo/UTxO.hs:102-103@), the list
--   @[(PlutusPurpose AsIxItem era, ScriptHash)]@, and @PlutusPurpose f
--   ConwayEra@ is 'ConwayPlutusPurpose'
--   (@eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:96,202-209@) over
--   'AsIxItem' (@eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs:301-305@);
-- * @script_hashes@ is 'getScriptsHashesNeeded' of the same answer
--   ('getAlonzoScriptsHashesNeeded', @Alonzo/UTxO.hs:241-242@), the set the
--   UTXOW rule compares with the scripts provided.
--
-- The transaction is decoded as @apply_tx@ decodes one
-- ('LedgerOracle.Ledger.decodeEraTx': 'decodeFullAnnotator' at Conway's
-- 'eraProtVerLow', what the node's 'GenTx' codec runs). The UTxO is the
-- CBOR of @UTxO ConwayEra@, decoded with its own 'DecCBOR' instance
-- (@State/UTxO.hs:114-128@: 'decodeMap' of 'TxIn' to 'TxOut', the bytes
-- @serialize' eraProtVerLow utxo@ writes, which is also what @digests@'
-- @utxo_sha256@ hashes). Every item is written with its 'EncCBOR' at
-- Conway's 'eraProtVerLow': a 'TxIn', a 'PolicyID', a 'TxCert', an
-- 'AccountAddress', a 'Voter' or a 'ProposalProcedure'.
module LedgerOracle.ScriptsNeeded (
  scriptsNeededOp,
) where

import qualified Cardano.Crypto.Hash as Hash
import Cardano.Ledger.Alonzo.Scripts (AsIxItem (..))
import Cardano.Ledger.Alonzo.UTxO (AlonzoScriptsNeeded (..))
import Cardano.Ledger.Binary (DecoderError, EncCBOR, decodeFull', serialize')
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Conway.Scripts (ConwayPlutusPurpose (..))
import Cardano.Ledger.Core (EraTx (bodyTxL), eraProtVerLow)
import Cardano.Ledger.Hashes (ScriptHash (..))
import Cardano.Ledger.State (EraUTxO (getScriptsHashesNeeded, getScriptsNeeded), UTxO)
import Data.Aeson ((.:), (.=))
import qualified Data.Aeson as A
import qualified Data.Aeson.Types as A
import qualified Data.ByteString as BS
import qualified Data.ByteString.Base16 as B16
import qualified Data.Set as Set
import Data.Text (Text)
import qualified Data.Text as T
import qualified Data.Text.Encoding as TE
import Data.Word (Word32)
import Lens.Micro ((^.))
import LedgerOracle.Ledger (decodeEraTx)

-- | @{"tx": hex (Conway Tx), "utxo": hex (UTxO ConwayEra)}@ →
-- @{"ok": true, "era": "conway", "scripts_needed": [{"purpose": name, "tag":
-- n, "index": W32, "item": hex, "script_hash": hex}, ...], "script_hashes":
-- [hex, ...]}@, the list in Haskell's order and the set ascending. A
-- transaction or a UTxO that does not decode (or bytes left after either) is
-- an error object.
scriptsNeededOp :: A.Value -> Either Text A.Value
scriptsNeededOp v = do
  (txBytes, utxoBytes) <- either (Left . T.pack) Right (A.parseEither request v)
  tx <- either (Left . ("tx: " <>)) Right (decodeEraTx @ConwayEra txBytes)
  utxo <-
    either
      (\e -> Left ("utxo: " <> T.pack (show e)))
      Right
      (decodeFull' (eraProtVerLow @ConwayEra) utxoBytes :: Either DecoderError (UTxO ConwayEra))
  let needed = getScriptsNeeded utxo (tx ^. bodyTxL)
      AlonzoScriptsNeeded entries = needed
  Right $
    A.object
      [ "ok" .= True
      , "era" .= ("conway" :: Text)
      , "scripts_needed" .= map entry entries
      , "script_hashes" .= map scriptHashHex (Set.toAscList (getScriptsHashesNeeded needed))
      ]
 where
  request = A.withObject "scripts_needed" $ \o -> do
    txHex <- o .: "tx" :: A.Parser Text
    utxoHex <- o .: "utxo" :: A.Parser Text
    txB <- either (fail . ("tx is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip txHex)))
    utxoB <- either (fail . ("utxo is not hex: " <>)) pure (B16.decode (TE.encodeUtf8 (T.strip utxoHex)))
    pure (txB, utxoB)

-- | One needed script: the purpose's name and redeemer tag (the
-- @ConwayPlutusPurpose AsIx@ tags, Conway/Scripts.hs:202-209 constructor
-- order), the index, the item and the script hash.
entry :: (ConwayPlutusPurpose AsIxItem ConwayEra, ScriptHash) -> A.Value
entry (purpose, sh) = case purpose of
  ConwaySpending (AsIxItem ix it) -> row "spending" 0 ix it
  ConwayMinting (AsIxItem ix it) -> row "minting" 1 ix it
  ConwayCertifying (AsIxItem ix it) -> row "certifying" 2 ix it
  ConwayWithdrawing (AsIxItem ix it) -> row "withdrawing" 3 ix it
  ConwayVoting (AsIxItem ix it) -> row "voting" 4 ix it
  ConwayProposing (AsIxItem ix it) -> row "proposing" 5 ix it
 where
  row :: EncCBOR a => Text -> Int -> Word32 -> a -> A.Value
  row name tag ix it =
    A.object
      [ "purpose" .= name
      , "tag" .= tag
      , "index" .= ix
      , "item" .= hex (serialize' (eraProtVerLow @ConwayEra) it)
      , "script_hash" .= scriptHashHex sh
      ]

scriptHashHex :: ScriptHash -> Text
scriptHashHex (ScriptHash h) = hex (Hash.hashToBytes h)

hex :: BS.ByteString -> Text
hex = TE.decodeUtf8 . B16.encode
