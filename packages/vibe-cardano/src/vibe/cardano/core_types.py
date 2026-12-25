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
  ``show()`` is the text the ledger's ``PlutusFailure`` quotes.
* ``PlutusLedgerLanguage`` is plutus-ledger-api's enum. The ledger's
  ``Cardano.Ledger.Plutus.Language`` is a different Haskell type, owned by
  :mod:`vibe.cardano.ledger.core.plutus.language`; the two have the same
  constructors in the same order, so their values convert by ``int``. uplc's
  ``Language`` alias of ``PlutusLedgerLanguage`` is deliberately not
  re-exported, so the two never share a name here.

Nothing here imports a vibe module, so contracts may import this facade under
``TYPE_CHECKING`` without creating a cycle (``tests/contracts/test_api_layering.py``).
"""

from __future__ import annotations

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
    "Budget",
    "CostModelApplyError",
    "CostModelApplyWarn",
    "DATA_TYPES",
    "DataDecodeError",
    "EvaluationContext",
    "EvaluationError",
    "INT64_MAX_BOUND",
    "INT_MAX_BOUND",
    "KNOWN_PVS",
    "MajorProtocolVersion",
    "MaxBounds",
    "PlcVersion",
    "PlutusByteString",
    "PlutusConstr",
    "PlutusData",
    "PlutusInteger",
    "PlutusLedgerLanguage",
    "PlutusList",
    "PlutusMap",
    "ScriptDecodeError",
    "ScriptForEvaluation",
    "VerboseMode",
    "allegra_pv",
    "alonzo_pv",
    "builtins_available_in",
    "builtins_introduced_in",
    "chang_pv",
    "data_eq",
    "data_hash",
    "decode_data",
    "decode_data_at",
    "deserialise_script",
    "dijkstra_pv",
    "encode_data",
    "evaluate_script_counting",
    "evaluate_script_restricting",
    "future_pv",
    "ledger_language_introduced_in",
    "ledger_languages_available_in",
    "mary_pv",
    "max_bounds_by_pv",
    "memory_usage",
    "mk_evaluation_context",
    "newest_pv",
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
