"""The hash goldens of the corpus and what they are the hash of (m7.0.4).

``check_codec_case`` compares a hash golden with the hash vibe takes from the
original bytes of a paired case (:func:`vibe.tools.conformance.golden.hash_source`).
That is only a check if the Haskell example really is that hash. These tests
settle it from the golden bytes alone, with a minimal CBOR slicer and
Blake2b-256 (no vibe codec), so the pairing table cannot drift from Haskell:

* a hash golden whose bytes are one of the Haskell test suites' dummy hashes
  must stay unpaired (no implementation can reproduce it from the paired
  value): ``mkDummyHash 0`` for every Shelley-based ``HeaderHash``
  (cardano-ledger ``libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Random.hs:49-50``,
  ``libs/cardano-protocol-tpraos/testlib/Test/Cardano/Protocol/TPraos/Examples.hs:117-118``)
  and ``serializeCborHash "golden"`` for the Byron ``GenTxId``
  (``exampleGenTxId = ByronTxId CC.exampleTxId``, ouroboros-consensus-cardano
  ``src/unstable-byron-testlib/Test/Consensus/Byron/Examples.hs:265-266``;
  ``exampleTxId = exampleHashTx = coerce (serializeCborHash "golden")``,
  cardano-ledger ``eras/byron/ledger/impl/testlib/Test/Cardano/Chain/UTxO/Example.hs:78-79,147-148``);
* every other hash golden must be paired, and the Haskell hash of the paired
  file's original bytes must equal it: ``txId`` (Blake2b-256 of the body) for
  the Shelley-based ``GenTxId_*``; Byron ``blockHash exampleBlock``
  (Byron/Examples.hs:259-260), the hash of the header bytes behind
  ``wrapHeaderBytes`` = ``"\\130\\SOH"`` (cardano-ledger
  ``eras/byron/ledger/impl/src/Cardano/Chain/Block/Header.hs:489-500``), for
  ``HeaderHash`` (Byron); and ``hashTx`` (Dijkstra/Tx.hs:444-470) for
  ``hashtx.hex``.

The last test checks the adapter side of ``hashtx.hex``: the hash vibe
compares with it must be ``hashTx``, not ``txId``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pytest
from golden_support import MANIFEST, REPO, require_file

from vibe.tools.conformance import golden
from vibe.tools.oracle import types

pytestmark = pytest.mark.golden


def _b2b(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


DUMMY_HASHES = {
    _b2b(b"\x00"): "mkDummyHash 0",
    _b2b(b"\x66golden"): 'serializeCborHash "golden"',
}
"""The dummy hashes the Haskell examples use (CBOR ``0`` and CBOR text ``"golden"``)."""


def _end(b: bytes, i: int) -> int:
    """The offset just past the CBOR data item starting at ``b[i]``."""
    major, info = b[i] >> 5, b[i] & 0x1F
    i += 1
    if info == 31:  # indefinite length
        while b[i] != 0xFF:
            i = _end(b, i)
        return i + 1
    if info < 24:
        arg = info
    else:
        n = 1 << (info - 24)
        arg, i = int.from_bytes(b[i : i + n], "big"), i + n
    if major in (0, 1, 7):
        return i
    if major in (2, 3):
        return i + arg
    if major in (4, 5):
        for _ in range(arg * (2 if major == 5 else 1)):
            i = _end(b, i)
        return i
    return _end(b, i)  # tag


def _items(b: bytes, i: int) -> list[bytes]:
    """The items of the definite-length array at ``b[i]``."""
    assert b[i] >> 5 == 4 and b[i] & 0x1F < 24, "expected a short definite array"
    out, i = [], i + 1
    for _ in range(b[i - 1] & 0x1F):
        j = _end(b, i)
        out.append(b[i:j])
        i = j
    return out


def _unwrap_cbor_in_cbor(b: bytes) -> bytes:
    """The payload of ``tag 24 (bytes .cbor x)``."""
    assert b[:2] == b"\xd8\x18", "expected CBOR-in-CBOR"
    i = 2
    info = b[i] & 0x1F
    i += 1
    n = info if info < 24 else int.from_bytes(b[i : i + (1 << (info - 24))], "big")
    i += 0 if info < 24 else 1 << (info - 24)
    return b[i : i + n]


def _haskell_hash(source_id: str, data: bytes) -> bytes:
    """The Haskell hash of the paired value, from the original bytes of ``source_id``."""
    name = source_id.rsplit("/", 1)[1]
    if name.startswith("GenTx"):
        # Cardano: [era_index, tag24 tx]; Shelley driver: tag24 tx. txId = hash of the body.
        wrapped = _items(data, 0)[1] if source_id.startswith("cardano/") else data
        tx = _unwrap_cbor_in_cbor(wrapped)
        return _b2b(_items(tx, 0)[0])
    if name in ("Block_regular", "Block_Byron_regular"):
        tag, block = _items(data, 0)
        assert tag == b"\x01", "Byron main block disk tag"
        return _b2b(b"\x82\x01" + _items(block, 0)[0])
    if name == "tx.cbor":
        body, wits, aux = _items(data, 0)  # mempool format: the flag is omitted (valid)
        aux_hash = b"" if aux == b"\xf6" else _b2b(aux)
        return _b2b(_b2b(body) + _b2b(wits) + aux_hash + b"\xf5")
    raise AssertionError(f"no Haskell hash rule for {source_id}")


def _golden_hash(case_id: str, data: bytes) -> bytes:
    if case_id.endswith("hashtx.hex"):
        return bytes.fromhex(data.decode("ascii"))
    assert data[-34:-32] == b"\x58\x20", "hash goldens end in a 32-byte byte string"
    return data[-32:]


HASH_GOLDENS = [
    c
    for c in MANIFEST
    if c.split("/", 1)[0] in ("cardano", "shelley", "byron", "ledger")
    and c.rsplit("/", 1)[1].split("_", 1)[0] in ("GenTxId", "HeaderHash", "hashtx.hex")
]
"""The hash goldens of the consensus and era-ledger corpora. The Byron ledger
``cbor/block/HeaderHash`` (m7.0.4b) is a ``goldenTestCBOR`` round-trip of a
hash value (Chain/Block/CBOR.hs:213), not a pairing check, so it is not here."""


def test_hash_goldens_found() -> None:
    # 10 HeaderHash, 20 GenTxId (8 eras x N2N/N2C for cardano, 2 shelley, 2 byron), 1 hashtx.hex.
    assert len(HASH_GOLDENS) == 31


@pytest.mark.parametrize("case_id", HASH_GOLDENS, ids=HASH_GOLDENS)
def test_hash_pairing_matches_haskell(case_id: str) -> None:
    want = _golden_hash(case_id, require_file(case_id).read_bytes())
    source = golden.hash_source(case_id)
    if want in DUMMY_HASHES:
        assert source is None, (
            f"{case_id} is {DUMMY_HASHES[want]}, not the hash of {source}: it must stay unpaired"
        )
        return
    assert source is not None, f"{case_id} is a real hash but has no paired case"
    assert source in MANIFEST
    assert _haskell_hash(source, require_file(source).read_bytes()) == want


@dataclass(frozen=True)
class _FakeTx:
    """A decoded Dijkstra tx whose two hashes are given."""

    tx_id_bytes: bytes
    hash_tx_bytes: bytes

    def tx_id(self) -> bytes:
        return self.tx_id_bytes

    def hash_tx(self) -> bytes:
        return self.hash_tx_bytes


HASHTX = "ledger/dijkstra/impl/golden/hashtx.hex"


def _with_decoded(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    """Make the ``ledger/tx`` adapter decode to ``value``, keeping its real ``hash``."""
    real = types.codec_for("ledger/tx")
    assert real is not None

    class _Patched:
        kinds = real.kinds

        def decode(self, case: types.GoldenCase) -> object:
            return value

        def encode(self, value: object, case: types.GoldenCase) -> bytes:
            return case.data

        def hash(self, value: object) -> bytes | None:
            return real.hash(value)

    monkeypatch.setitem(types._CODECS, "ledger/tx", _Patched())


def test_hashtx_is_checked_against_hash_tx_not_tx_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """``hashtx.hex`` is ``hashTx`` (Dijkstra/Tx.hs:444-470), not ``txIdTx``."""
    require_file(HASHTX)
    want = bytes.fromhex((REPO / golden.describe(HASHTX).path).read_text())
    other = bytes(32)

    _with_decoded(monkeypatch, _FakeTx(tx_id_bytes=other, hash_tx_bytes=want))
    golden.check_codec_case(HASHTX, REPO)

    _with_decoded(monkeypatch, _FakeTx(tx_id_bytes=want, hash_tx_bytes=other))
    with pytest.raises(golden.GoldenCheckError):
        golden.check_codec_case(HASHTX, REPO)
