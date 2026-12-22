"""Shared paths, mutations and generation overrides for the CDDL lane (m7.0.5).

Golden sources, read in place (cardano-node 11.2.4 pins, vendor/pins.toml):

* ``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/``
  ``CardanoNodeToNodeVersion2/{Block,Header,GenTx,GenTxId}_*`` (the files
  ``goldenTest_SerialiseNodeToNode`` checks against CDDL,
  ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs:311-349)
  and ``disk/*`` (``goldenTest_SerialiseDisk``, Golden.hs:278-306, which has no
  CDDL check in Haskell);
* ``vendor/cardano-ledger/eras/<era>/impl/golden/tx.cbor``;
* the Haskell-written preview ImmutableDB chunks in
  ``packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import cbor2pure as cbor2

REPO = Path(__file__).resolve().parents[3]
VENDOR = REPO / "vendor"
CONSENSUS_GOLDEN = VENDOR / "ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
N2N_GOLDEN = CONSENSUS_GOLDEN / "CardanoNodeToNodeVersion2"
DISK_GOLDEN = CONSENSUS_GOLDEN / "disk"
LEDGER_ERAS = VENDOR / "cardano-ledger/eras"
IMM_FIXTURES = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"

#: HFC era index of each golden suffix (CardanoEras,
#: ouroboros-consensus-cardano/.../Ouroboros/Consensus/Cardano/Block.hs:245-258).
ERA_INDEX = {
    "Byron_EBB": 0,
    "Byron_regular": 0,
    "Byron": 0,
    "Shelley": 1,
    "Allegra": 2,
    "Mary": 3,
    "Alonzo": 4,
    "Babbage": 5,
    "Conway": 6,
    "Dijkstra": 7,
}

#: N2N golden kind -> (spec, rule): Test.Consensus.Cardano.Golden
#: (ouroboros-consensus-cardano/test/cardano-test/Test/Consensus/Cardano/Golden.hs:28-34).
#: SerialisedBlock/SerialisedHeader get no CDDL check in Haskell (Golden.hs:336-337).
N2N_SPECS = {
    "Block": ("consensus/ntn-block", "serialisedCardanoBlock"),
    "Header": ("consensus/ntn-header", "header"),
    "GenTx": ("consensus/ntn-tx", "tx"),
    "GenTxId": ("consensus/ntn-txid", "txId"),
}

#: Disk golden kind -> (spec, rule) in ouroboros-consensus-cardano/cddl/disk.
DISK_SPECS = {
    "Block": ("consensus/disk-chunk", "block.cardanoBlock"),
    "LedgerState": ("consensus/disk-ledger-state", "ledgerState"),
    "ExtLedgerState": ("consensus/disk-state-file", "extLedgerState"),
    "ChainDepState": ("consensus/disk-header-state", "headerStateChainDep"),
    "AnnTip": ("consensus/disk-header-state", "headerStateTip"),
    "HeaderHash": ("consensus/disk-header-state", "hash"),
}

#: The released eras. Dijkstra is not: its ``tx.cbor`` golden does not satisfy
#: dijkstra.cddl (a ``pool_registration_cert``; cardano-ledger has no CDDL
#: check of the golden), recorded in docs/specs/gap-analysis.md.
LEDGER_TX_ERAS = ("shelley", "allegra", "mary", "alonzo", "babbage", "conway")


def goldens(directory: Path, kinds: dict[str, tuple[str, str]]) -> Iterator[tuple[str, Path]]:
    """``(kind, path)`` for every golden file in ``directory`` whose kind is in ``kinds``."""
    if not directory.is_dir():
        return
    for path in sorted(directory.iterdir()):
        kind = path.name.split("_", 1)[0]
        if kind in kinds:
            yield kind, path


def has_chunked_bytes(data: bytes) -> bool:
    """Whether a CBOR item contains an indefinite-length (chunked) byte string.

    Plutus ``bounded_bytes`` longer than 64 bytes are written as 64-byte
    chunks, which the CDDL cannot express: conway.cddl:350-360 types them as
    ``bytes .size (0 .. 64)`` and says so in a comment. cuddle therefore
    rejects real blocks carrying such data; the controls expect exactly that.
    """
    return _walk_chunked(data, 0)[1]


def _head(b: bytes, i: int) -> tuple[int, int | None, int]:
    ib = b[i]
    mt, ai = ib >> 5, ib & 31
    i += 1
    if ai < 24:
        return mt, ai, i
    if ai == 31:
        return mt, None, i
    n = {24: 1, 25: 2, 26: 4, 27: 8}[ai]
    return mt, int.from_bytes(b[i : i + n], "big"), i + n


def _walk_chunked(b: bytes, i: int) -> tuple[int, bool]:
    mt, v, i = _head(b, i)
    found = False
    if mt in (2, 3):
        if v is None:
            while b[i] != 0xFF:
                i, _ = _walk_chunked(b, i)
            return i + 1, mt == 2
        return i + v, False
    if mt in (4, 5):
        if v is None:
            while b[i] != 0xFF:
                i, f = _walk_chunked(b, i)
                found |= f
            return i + 1, found
        for _ in range(v * (2 if mt == 5 else 1)):
            i, f = _walk_chunked(b, i)
            found |= f
        return i, found
    if mt == 6:
        if v == 24:
            m2, n, j = _head(b, i)
            if m2 == 2 and n is not None:
                try:
                    found = _walk_chunked(b[j : j + n], 0)[1]
                except IndexError, KeyError:
                    pass
        i, f = _walk_chunked(b, i)
        return i, found or f
    return i, False


def ledger_tx_goldens() -> Iterator[tuple[str, Path]]:
    """``(era, tx.cbor)`` for each era with a ledger tx golden."""
    for era in LEDGER_TX_ERAS:
        path = LEDGER_ERAS / era / "impl/golden/tx.cbor"
        if path.is_file():
            yield era, path


# ---------------------------------------------------------------------------
# Known-bad mutation (control 2)
# ---------------------------------------------------------------------------

_MUTANT = "vibe-cddl-mutation"


def _mutate(term: object) -> tuple[object, bool]:
    """Replace the first integer (pre-order, entering tag-24 payloads) with a text string."""
    if isinstance(term, bool) or term is None:
        return term, False
    if isinstance(term, int):
        return _MUTANT, True
    if isinstance(term, list | tuple):
        items = list(term)
        for i, item in enumerate(items):
            new, done = _mutate(item)
            if done:
                items[i] = new
                return items, True
        return term, False
    if isinstance(term, cbor2.CBORTag):
        if term.tag == 24 and isinstance(term.value, bytes):
            inner, done = _mutate(cbor2.loads(term.value))
            return (cbor2.CBORTag(24, cbor2.dumps(inner)), True) if done else (term, False)
        new, done = _mutate(term.value)
        return (cbor2.CBORTag(term.tag, new), True) if done else (term, False)
    if isinstance(term, dict):
        for k, v in term.items():
            new, done = _mutate(v)
            if done:
                out = dict(term)
                out[k] = new
                return out, True
        return term, False
    return term, False


def _truncate_first_bytes(term: object) -> tuple[object, bool]:
    if isinstance(term, bytes) and term:
        return term[:-1], True
    if isinstance(term, list | tuple):
        items = list(term)
        for i, item in enumerate(items):
            new, done = _truncate_first_bytes(item)
            if done:
                items[i] = new
                return items, True
    return term, False


def mutate(data: bytes) -> bytes:
    """A known-bad variant of one CBOR item.

    The first integer in pre-order (an era or message tag, a slot, a bound,
    entering CBOR-in-CBOR payloads) becomes a text string, which no integer
    rule accepts. A value with no integer (a bare hash) loses its last byte
    instead, breaking its ``.size``.
    """
    term = cbor2.loads(data)
    new, done = _mutate(term)
    if not done:
        new, done = _truncate_first_bytes(term)
    if not done:
        raise ValueError("nothing to mutate")
    out = cbor2.dumps(new)
    assert out != data
    return out


def cbor_items(data: bytes) -> list[bytes]:
    """Split a CBOR sequence (an ImmutableDB chunk file) into its items."""
    import io

    buf = io.BytesIO(data)
    out = []
    while buf.tell() < len(data):
        start = buf.tell()
        cbor2.CBORDecoder(buf).decode()
        out.append(data[start : buf.tell()])
    return out


def as_bstr(data: bytes) -> bytes:
    """``data`` as one CBOR byte string (the ``bytes .cborseq`` shape of a chunk file)."""
    return cbor2.dumps(data)


# ---------------------------------------------------------------------------
# Cardano instantiation of the network specs
# ---------------------------------------------------------------------------

#: network.base.cddl types ``point`` and ``tip`` as ``any`` (the codecs are
#: polymorphic); vibe's are Cardano's: ``encodePoint`` and ``encodeTip``
#: (ouroboros-network ouroboros-network/api/lib/Ouroboros/Network/Block.hs:302-327, 408-427)
#: with 32-byte header hashes; slots and block numbers are Word64
#: (``uint .size 8``, spelled out because cddlc drops unused imports). ``{p}``
#: is the prefix cddlc gives the import (``base.``).
CARDANO_POINT_TIP = {
    "point": "[] / [uint .size 8, bstr .size 32]",
    "tip": "[{p}point, uint .size 8]",
}


def cardano_overrides(text: str) -> dict[str, str]:
    """The ``point``/``tip`` overrides for one resolved network spec."""
    out = {}
    for name, definition in CARDANO_POINT_TIP.items():
        m = re.search(rf"^((?:[A-Za-z0-9_-]+\.)?){name}\s*=", text, re.MULTILINE)
        if m:
            out[m.group(1) + name] = definition.format(p=m.group(1))
    return out
