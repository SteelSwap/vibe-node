"""The one place vibe imports a type that another toolbox also defines.

Elder Millenial's rule (2026-12-22): a type has exactly one owner. When a
type exists in one of the libraries vibe builds on (the uplc, pycardano and
cbor2 forks) and vibe needs it, this facade re-exports the single chosen
source, and every vibe module imports it from here. Moving a type to another
source later (the long-term shared core-types package, Plane VNODE-599)
changes only this file.

Tests enforce it (``tests/contracts/test_core_types_facade.py``): no vibe
module imports a facade name from anywhere else, and no vibe module defines
a class, function or alias with a facade name.

Plutus ``Data`` and its codec come from the uplc fork, as in Haskell, where
``Data`` lives in plutus-core (``PlutusCore.Data``), not in the ledger:

| Facade name | Haskell (plutus 1.71.0.0, cardano-node 11.2.4) | Source |
|---|---|---|
| `PlutusData` | `data Data` (PlutusCore/Data.hs) | `uplc.ast` |
| `PlutusConstr` | `Constr Integer [Data]` | `uplc.ast` |
| `PlutusMap` | `Map [(Data, Data)]` (order and duplicate keys kept) | `uplc.ast` |
| `PlutusList` | `List [Data]` | `uplc.ast` |
| `PlutusInteger` | `I Integer` | `uplc.ast` |
| `PlutusByteString` | `B ByteString` | `uplc.ast` |
| `data_eq` / `data_hash` | derived `Eq` / `Hashable Data`, iterative | `uplc.data_codec` |
| `encode_data` | `encodeData` | `uplc.data_codec` |
| `serialise_data` | the `serialiseData` builtin | `uplc.data_codec` |
| `decode_data` | `decodeData` under `decodeFull'` (no trailing bytes) | `uplc.data_codec` |
| `decode_data_at` | `decodeData` inside a larger CBOR stream | `uplc.data_codec` |
| `DataDecodeError` | the `DecoderError` `decodeData` fails with | `uplc.data_codec` |
| `memory_usage` | `instance ExMemoryUsage Data` (`sizeData`) | `uplc.data_codec` |

Ledger code compares and hashes ``Data`` with :func:`data_eq` and
:func:`data_hash` (Haskell's derived instances, without recursion), never
with dataclass-generated equality on the fields.

From plutus-ledger-api 1.71 (``PlutusLedgerApi.Common.{ProtocolVersions,
Versions,ParamName}``) and plutus-core's ``CostModelInterface``, through
``uplc.ledger_api``:

* ``PlutusLedgerLanguage``, ``PlcVersion``, ``MajorProtocolVersion``,
  ``MaxBounds`` and ``CostModelApplyWarn``, with the availability tables
  (which ledger languages, Plutus Core versions and builtins exist at each
  protocol version, ``maxBoundsByPV``) and the ``ParamName`` tables.
* ``deserialiseScript`` (``PlutusLedgerApi.Common.SerialisedScript``):
  ``deserialise_script(ll, pv, bytes)`` from ``uplc.ledger_api.serialised_script``,
  returning a ``ScriptForEvaluation`` or raising its ``ScriptDecodeError``
  (``kind`` is the Haskell constructor, ``show()`` its derived ``Show``).
* ``mkEvaluationContext`` of ``PlutusLedgerApi.V{1,2,3,4}.EvaluationContext``:
  ``mk_evaluation_context(ll, params)`` from
  ``uplc.ledger_api.evaluation_context``, returning the ``EvaluationContext``
  and the ``CostModelApplyWarn`` list, or raising plutus-core's
  ``CostModelApplyError`` (``uplc.cost_model``).
* ``evaluateScriptRestricting`` / ``evaluateScriptCounting``
  (``PlutusLedgerApi.Common.Eval``): ``evaluate_script_restricting`` /
  ``evaluate_script_counting`` from ``uplc.ledger_api.eval``, with
  ``VerboseMode``; they return ``(logs, result)``, ``result`` the spent
  ``Budget`` (plutus-core's ``ExBudget``) or the ``EvaluationError``, whose
  ``show()`` is the text the ledger's ``PlutusFailure`` quotes. ``PlutusCodecError``
  is its ``CodecError`` constructor (``P.CodecError``; renamed here because the
  network layer has its own ``CodecError``), which the ledger builds itself for a
  script that did not deserialise (``withRunnablePlutusWithContext``).
* ``PlutusLedgerLanguage`` is plutus-ledger-api's enum. The ledger's
  ``Cardano.Ledger.Plutus.Language`` is a different Haskell type, owned by
  :mod:`vibe.cardano.ledger.core.plutus.language`; the two have the same
  constructors in the same order, so their values convert by ``int``. uplc's
  ``Language`` alias of ``PlutusLedgerLanguage`` is deliberately not
  re-exported, so the two never share a name here.

The script-context types of plutus-ledger-api 1.71.0.0 (``PlutusLedgerApi.V1``,
``PlutusLedgerApi.V2`` and ``PlutusLedgerApi.V3``, plutus 261766ad
``plutus-ledger-api/src/PlutusLedgerApi/V{1,2,3}``) come from the uplc fork's
``uplc.ledger_api.v1``, ``v2`` and ``v3``, re-exported as three namespaces named after
the Haskell modules, as Haskell code imports them
(``import qualified PlutusLedgerApi.V1 as PV1``): ``ledger_api_v1.TxInfo`` is
``PV1.TxInfo``. Every type has ``to_data()`` (``toBuiltinData``) and ``from_data(d)``
(``fromBuiltinData``, ``None`` for ``Nothing``). V2 defines only what changed and
re-exports the rest of V1, as ``PlutusLedgerApi.V2`` does, so
``ledger_api_v2.Address is ledger_api_v1.Address``; V3 likewise re-exports V2's
``TxOut`` and the V1 types, and redefines ``TxId``/``TxOutRef``, ``TxInInfo``,
``TxInfo``, ``ScriptPurpose`` and ``ScriptContext``:

| Facade name | Haskell (plutus-ledger-api 1.71.0.0) | Source |
|---|---|---|
| `ledger_api_v1` | `PlutusLedgerApi.V1`: `PubKeyHash` (`V1.Crypto`), `ScriptHash`/`DatumHash`/`RedeemerHash`/`Datum`/`Redeemer` (`V1.Scripts`), `Credential`/`StakingCredential` (`V1.Credential`), `Address` (`V1.Address`), `CurrencySymbol`/`TokenName`/`Value` (`V1.Value`), `Interval`/`LowerBound`/`UpperBound`/`Extended` (`V1.Interval`), `POSIXTime` (`V1.Time`), `TxId`/`TxOutRef`/`TxOut` (`V1.Tx`), `DCert` (`V1.DCert`), `TxInInfo`/`ScriptPurpose`/`TxInfo`/`ScriptContext` (`V1.Contexts`), `Map` (`PlutusTx.AssocMap`) | `uplc.ledger_api.v1` |
| `ledger_api_v2` | `PlutusLedgerApi.V2`: `OutputDatum` and the V2 `TxOut` (`V2.Tx`), the V2 `TxInInfo`/`TxInfo`/`ScriptContext` (`V2.Contexts`), the rest re-exported from V1 | `uplc.ledger_api.v2` |
| `ledger_api_v3` | `PlutusLedgerApi.V3`: the V3 `TxId`/`TxOutRef` (`V3.Tx`), `MintValue` (`V3.MintValue`), `TxCert`, the CIP-1694 governance types, `ScriptPurpose`/`ScriptInfo`/`TxInInfo`/`TxInfo`/`ScriptContext` (`V3.Contexts`), `Rational` (`PlutusTx.Ratio`), the rest re-exported from V2 | `uplc.ledger_api.v3` |

The ledger's shared wire and state types come from the pycardano fork (Elder
Millenial's decision 1, 2026-12-23): pycardano is imported nowhere else. The fork's
lean types (theeldermillenial/pycardano#15) are what make them usable in ledger
state: a hash is a ``bytes`` subclass with no per-instance state, and credentials and
transaction inputs are immutable, slotted and keep their hash as exact ``bytes``.
Each is re-exported under its Haskell name (cardano-ledger 8af7a3a9, ``LC`` =
libs/cardano-ledger-core/src/Cardano/Ledger):

| Facade name | Haskell | Source |
|---|---|---|
| `KeyHash` | `newtype KeyHash (r :: KeyRole)` over `Hash ADDRHASH` (LC/Keys/Internal.hs:135-137) | `pycardano.hash.VerificationKeyHash` |
| `ScriptHash` | `newtype ScriptHash` over `Hash ADDRHASH` (LC/Hashes.hs:175-177) | `pycardano.hash.ScriptHash` |
| `TxId` | `newtype TxId = TxId (SafeHash EraIndependentTxBody)` (LC/TxIn.hs:65-67) | `pycardano.hash.TransactionId` |
| `DataHash` | `type DataHash = SafeHash EraIndependentData` (LC/Hashes.hs:150) | `pycardano.hash.DatumHash` |
| `TxAuxDataHash` | `newtype TxAuxDataHash` (LC/Hashes.hs:228-231) | `pycardano.hash.AuxiliaryDataHash` |
| `ScriptIntegrityHash` | `type ScriptIntegrityHash = SafeHash EraIndependentScriptIntegrity` (Alonzo/TxBody.hs:129) | `pycardano.hash.ScriptDataHash` |
| `VRFVerKeyHash` | `newtype VRFVerKeyHash (r :: KeyRoleVRF)` (LC/Hashes.hs:202) | `pycardano.hash.VrfKeyHash` |
| `Credential` | `data Credential (kr :: KeyRole)`: `ScriptHashObj !ScriptHash` or `KeyHashObj !(KeyHash kr)` (LC/Credential.hs:98-101) | `pycardano.certificate.StakeCredential` |
| `TxIn` | `data TxIn = TxIn !TxId !TxIx` (LC/TxIn.hs:70-71) | `pycardano.transaction.TransactionInput` |
| `Address` | the wire form of `Addr` and its strict parser: `decodeAddrStateLenientT` (libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs:655-675) with the `fromCborBothAddr` version gates (:459-476); vibe keeps its own `Addr` records and the compact bytes | `pycardano.address.Address` |
| `Tx` | `newtype Tx l ConwayEra = MkConwayTx (AlonzoTx l ConwayEra)` (eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs:64-67); `Tx.from_cbor(raw, protocol_version=...)` is the decoder (decision 2) | `pycardano.transaction.Transaction` |
| `TxBody` | `data TxBody l ConwayEra = MkConwayTxBody (MemoBytes (ConwayTxBodyRaw l ConwayEra))` (eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:322); its outputs are `Sized (TxOut era)` (`ctbrOutputs`, `ctbrCollateralReturn`, :129-130) | `pycardano.transaction.TransactionBody` |
| `TxOut` | `data BabbageTxOut era` (eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:134-160), `TxOut ConwayEra = BabbageTxOut ConwayEra`; decoded by `decodeBabbageTxOut` (:555-616) and, before version 7, the legacy array of `ShelleyTxOut`/`AlonzoTxOut`; keeps its original bytes | `pycardano.transaction.TransactionOutput` |
| `Value` | `data MaryValue = MaryValue !Coin !MultiAsset` (eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs:193), `decodeMaryValue` (:299-322) | `pycardano.transaction.Value` |
| `MultiAsset` | `newtype MultiAsset = MultiAsset (Map PolicyID (Map AssetName Integer))` (Mary/Value.hs:163), `decodeMultiAsset` (:331-352) | `pycardano.transaction.MultiAsset` |
| `TxWits` | `newtype AlonzoTxWits era = MkAlonzoTxWits (MemoBytes (AlonzoTxWitsRaw era))` (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs:271), `TxWits ConwayEra = AlonzoTxWits ConwayEra` | `pycardano.witness.TransactionWitnessSet` |
| `TxAuxData` | `newtype AlonzoTxAuxData era = MkAlonzoTxAuxData (MemoBytes (AlonzoTxAuxDataRaw era))` (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxAuxData.hs:329), `TxAuxData ConwayEra = AlonzoTxAuxData ConwayEra` | `pycardano.metadata.AuxiliaryData` |
| `original_cbor` | the bytes a `MemoBytes` value was decoded from (`originalBytes`, LC/MemoBytes/Internal.hs:200), or `None` for a value built in Python | `pycardano.serialization.original_cbor` |
| `WitVKey` | `data WitVKey kr` (LC/Keys/WitVKey.hs:54-61, codec :100-108) | `pycardano.witness.VerificationKeyWitness` |
| `BootstrapWitness` | `data BootstrapWitness` (LC/Keys/Bootstrap.hs:87-92, codec :100-113) | `pycardano.witness.BootstrapWitness` |
| `decode_context` | the decoder's protocol version (`decodeFull'` at a `Version`) | `pycardano._strict.decode_context` |

How the Python values reproduce Haskell's instances wherever they meet (dict keys,
sorted maps, canonical CBOR order):

* A hash equals, hashes and orders as its raw bytes (Haskell's derived ``Eq``/``Ord``
  on the bytes), so a ledger state may hold a hash as exact ``bytes`` (the cheaper
  form, no garbage-collector header) and still find it with a typed hash, and the
  other way round. Different hash types with the same bytes compare equal; Haskell
  never compares them, and vibe keeps key hashes and script hashes in separate maps
  and sets, as Haskell's types do.
* ``Credential``'s ``Eq``/``Ord`` are the derived ones: constructor first (every
  ``ScriptHashObj`` before every ``KeyHashObj``), then the hash bytes. A key-hash
  credential never equals a script-hash credential with the same bytes. The key role
  is a phantom in Haskell (``coerceKeyRole``, LC/Keys/Internal.hs:84-96), so the
  fork's role classes (DRep, committee) compare by value with ``Credential``.
* ``TxIn`` orders by transaction id bytes, then index (``TxIx`` is a ``Word16``).

Constructors, predicates and the exact-bytes views live with the Haskell-named
contracts (``vibe.cardano.ledger.core.{credential,keys,tx_in}``).

Nothing here imports a vibe module, so contracts may import this facade under
``TYPE_CHECKING`` without creating a cycle (``tests/contracts/test_api_layering.py``).
"""

from __future__ import annotations

from pycardano._strict import decode_context
from pycardano.address import Address
from pycardano.certificate import StakeCredential as Credential
from pycardano.hash import AuxiliaryDataHash as TxAuxDataHash
from pycardano.hash import DatumHash as DataHash
from pycardano.hash import ScriptDataHash as ScriptIntegrityHash
from pycardano.hash import ScriptHash
from pycardano.hash import TransactionId as TxId
from pycardano.hash import VerificationKeyHash as KeyHash
from pycardano.hash import VrfKeyHash as VRFVerKeyHash
from pycardano.metadata import AuxiliaryData as TxAuxData
from pycardano.serialization import original_cbor
from pycardano.transaction import MultiAsset, Value
from pycardano.transaction import Transaction as Tx
from pycardano.transaction import TransactionBody as TxBody
from pycardano.transaction import TransactionInput as TxIn
from pycardano.transaction import TransactionOutput as TxOut
from pycardano.witness import BootstrapWitness
from pycardano.witness import TransactionWitnessSet as TxWits
from pycardano.witness import VerificationKeyWitness as WitVKey
from uplc.ast import (
    PlutusByteString,
    PlutusConstr,
    PlutusData,
    PlutusInteger,
    PlutusList,
    PlutusMap,
)
from uplc.cost_model import Budget, CostModelApplyError
from uplc.data_codec import (
    DataDecodeError,
    data_eq,
    data_hash,
    decode_data,
    decode_data_at,
    encode_data,
    memory_usage,
    serialise_data,
)
from uplc.ledger_api import v1 as ledger_api_v1
from uplc.ledger_api import v2 as ledger_api_v2
from uplc.ledger_api import v3 as ledger_api_v3
from uplc.ledger_api.eval import CodecError as PlutusCodecError
from uplc.ledger_api.eval import (
    EvaluationError,
    VerboseMode,
    evaluate_script_counting,
    evaluate_script_restricting,
)
from uplc.ledger_api.evaluation_context import EvaluationContext, mk_evaluation_context
from uplc.ledger_api.param_name import (
    INT64_MAX_BOUND,
    CostModelApplyWarn,
    param_names,
    read_param_name,
    show_param_name,
    tag_with_param_names,
    to_cost_model_params,
)
from uplc.ledger_api.protocol_versions import (
    INT_MAX_BOUND,
    KNOWN_PVS,
    MajorProtocolVersion,
    allegra_pv,
    alonzo_pv,
    chang_pv,
    dijkstra_pv,
    future_pv,
    mary_pv,
    newest_pv,
    plomin_pv,
    shelley_pv,
    valentine_pv,
    van_rossem_pv,
    vasil_pv,
)
from uplc.ledger_api.serialised_script import (
    ScriptDecodeError,
    ScriptForEvaluation,
    deserialise_script,
)
from uplc.ledger_api.versions import (
    MaxBounds,
    PlcVersion,
    PlutusLedgerLanguage,
    builtins_available_in,
    builtins_introduced_in,
    ledger_language_introduced_in,
    ledger_languages_available_in,
    max_bounds_by_pv,
    plc_versions_available_in,
    plc_versions_introduced_in,
)

#: The concrete ``Data`` constructors, for ``isinstance`` checks.
DATA_TYPES: tuple[type[PlutusData], ...] = (
    PlutusConstr,
    PlutusMap,
    PlutusList,
    PlutusInteger,
    PlutusByteString,
)

__all__ = [
    "Address",
    "BootstrapWitness",
    "Budget",
    "CostModelApplyError",
    "CostModelApplyWarn",
    "Credential",
    "DATA_TYPES",
    "DataDecodeError",
    "DataHash",
    "EvaluationContext",
    "EvaluationError",
    "INT64_MAX_BOUND",
    "INT_MAX_BOUND",
    "KNOWN_PVS",
    "KeyHash",
    "MajorProtocolVersion",
    "MaxBounds",
    "MultiAsset",
    "PlcVersion",
    "PlutusByteString",
    "PlutusCodecError",
    "PlutusConstr",
    "PlutusData",
    "PlutusInteger",
    "PlutusLedgerLanguage",
    "PlutusList",
    "PlutusMap",
    "ScriptDecodeError",
    "ScriptForEvaluation",
    "ScriptHash",
    "ScriptIntegrityHash",
    "Tx",
    "TxAuxData",
    "TxAuxDataHash",
    "TxBody",
    "TxId",
    "TxIn",
    "TxOut",
    "TxWits",
    "VRFVerKeyHash",
    "Value",
    "VerboseMode",
    "WitVKey",
    "allegra_pv",
    "alonzo_pv",
    "builtins_available_in",
    "builtins_introduced_in",
    "chang_pv",
    "data_eq",
    "data_hash",
    "decode_context",
    "decode_data",
    "decode_data_at",
    "deserialise_script",
    "dijkstra_pv",
    "encode_data",
    "evaluate_script_counting",
    "evaluate_script_restricting",
    "future_pv",
    "ledger_api_v1",
    "ledger_api_v2",
    "ledger_api_v3",
    "ledger_language_introduced_in",
    "ledger_languages_available_in",
    "mary_pv",
    "max_bounds_by_pv",
    "memory_usage",
    "mk_evaluation_context",
    "newest_pv",
    "original_cbor",
    "param_names",
    "plc_versions_available_in",
    "plc_versions_introduced_in",
    "plomin_pv",
    "read_param_name",
    "serialise_data",
    "shelley_pv",
    "show_param_name",
    "tag_with_param_names",
    "to_cost_model_params",
    "valentine_pv",
    "van_rossem_pv",
    "vasil_pv",
]
