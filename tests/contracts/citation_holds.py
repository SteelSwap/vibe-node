"""Held contract citations: verified modules' citations the tightened audit fails.

M7.0.0 tightened the contract citation audit (``vibe.tools.conformance.citations``):
a line range passes only when it holds the declaration or instance head of a
symbol the text names, as a whole name. Some verified contract modules
flipped under the earlier name-occurrence check and carry citations that now
fail. Each is listed here under its module, as ``"<file>: <citation>"`` (the
file under ``packages/vibe-cardano/src/vibe/cardano``, else under the
repository root) with the audit's finding. The module's owner fixes the
citation and deletes the entry; ``test_contract_citations.py`` fails on an
entry whose citation now passes, and on any failing citation of a verified
module that is not listed. Holds are for verified modules only: an unverified
contract module fixes its citations before it flips.
"""

from __future__ import annotations

HOLDS: dict[str, dict[str, str]] = {
    "m7.5.0": {
        "ledger/core/plutus/language.py: Language.hs:526-527": (
            "lines 526-527 of Language.hs declare none of PlutusV1, PlutusV3, PlutusV4, deserialiseScript (declared: PlutusV1 at 274; PlutusV3 at 276; PlutusV4 at 277; deserialiseScript nowhere in the file)"
        ),
        "ledger/core/plutus/cost_models.py: CostModels.hs:557-564": (
            "lines 557-564 of CostModels.hs declare none of toJSON, CostModels (declared: toJSON at 552, 555; CostModels at 15, 204, 447, 540, ...)"
        ),
        "ledger/core/plutus/evaluate.py: Alonzo/Scripts.hs:289": (
            "lines 289 of Alonzo/Scripts.hs declare none of AsItem (declared: AsItem at 287, 318, 321, 359, ...); line 289 is AsItem's deriving newtype clause, so the text must name the derived EncCBOR, or cite the newtype AsItem head at 287 (M7.0.0 review: the sentence names AsItem, which the file declares, so another docstring name no longer rescues the range)"
        ),
        "ledger/core/plutus/evaluate.py: Language.hs:528-529": (
            "lines 528-529 of Language.hs declare none of PlutusV1, PlutusV3, PlutusV4, evaluateScriptRestricting (declared: PlutusV1 at 274; PlutusV3 at 276; PlutusV4 at 277; evaluateScriptRestricting nowhere in the file)"
        ),
    },
}
