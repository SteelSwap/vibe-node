"""The frozen gen-header vectors: Haskell's Praos header verdicts, offline (m7.0.10c).

``tests/conformance/vectors/consensus/gen-header/`` holds what the pinned
ledger-oracle image ``11.2.4-m7010c`` printed: ``gen-header-seeded`` (ours; it
runs Haskell's ``genSample`` from a recorded QuickCheck seed) drew the
samples, Haskell's unchanged ``gen-header validate`` judged them
(``Cardano/Tools/Headers.hs:80-112`` at ouroboros-consensus 88ae3dbc), and
``python -m vibe.tools.oracle.genheader_vectors --run`` froze exactly
Haskell's bytes (infra/ledger-oracle/README.md, "Header generator
(gen-header, m7.0.10c)"). These tests need no Docker and no Haskell:

* every file matches its meta (SHA-256 and size of the content, and of the
  ``.gz`` bytes, which are :func:`gzip_bytes` of the content);
* the metas record the m7.0.10c pin, the seeds of every batch, the batch
  size, and our seeded exporter's source as it is in the repository;
* every row parses strictly, the coverage is recomputed from the rows, and
  every frozen verdict is Haskell's ``Valid`` with ``expectedError``'s
  constructor (``Praos/Header.hs:240-260``);
* vibe's side: the pool keys vibe derives from each context equal what
  Haskell printed, vibe's header decoder (m7.1.5) reads every header Haskell
  read, and vibe's Praos header checks (m7.3.9a: ``doValidateKESSignature``,
  ``doValidateVRFSignature``, ``updateChainDepState``) give every sample the
  verdict Haskell gave it, read through the product ``validate_view``
  (m7.3.5: ``validateView`` / ``protocolHeaderView``, Praos.hs:123-133).
* Haskell's errors with their fields (``gen-header-crafted/``,
  :mod:`vibe.tools.oracle.genheader_crafted`): 24,000 edits of the frozen
  samples, every one labelled ``NoMutation``, so Haskell's ``validate``
  printed ``show`` of each rejection. vibe raises the same error, field for
  field, on every one.

The checks are called directly; nothing here touches the live path.

``--check`` (Docker) regenerates the files from the seeds and re-runs
Haskell's ``validate``; these tests only read what was frozen.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterator
from fractions import Fraction
from types import MappingProxyType
from typing import Any, NamedTuple

import pytest

from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.praos import (
    CounterOverIncrementedOCERT,
    CounterTooSmallOCERT,
    HeaderView,
    InvalidKesSignatureOCERT,
    InvalidSignatureOCERT,
    KESAfterEndOCERT,
    KESBeforeStartOCERT,
    NoCounterForKeyHashOCERT,
    PraosValidationErr,
    VRFKeyBadProof,
    VRFKeyUnknown,
    VRFKeyWrongVRFKey,
    VRFLeaderValueTooBig,
    do_validate_kes_signature,
    do_validate_vrf_signature,
)
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley.block import mk_shelley_header, validate_view
from vibe.cardano.core_types import KeyHash
from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk
from vibe.cardano.crypto.vrf import hash_vrf_vkey, vrf_keypair_from_seed
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    NonZero,
    PositiveUnitInterval,
    ProtVer,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.keys import VKey, hash_key
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.protocol.praos.header import (
    Header,
    decode_header,
    header_size,
    signable_representation,
)
from vibe.tools.oracle import genheader_crafted, ledger
from vibe.tools.oracle.genheader import (
    CONSENSUS_COMMIT,
    EXPECTED_ERROR,
    HASKELL_SOURCES,
    MUTATION_WEIGHTS,
    MUTATIONS,
    SEEDED_ENTRYPOINT,
    GeneratorContext,
    Sample,
    decode_haskell_string,
)
from vibe.tools.oracle.genheader_vectors import (
    BASE_SEED,
    BATCH,
    FIELDS,
    FILENAMES,
    FILES,
    GZIP_LEVEL,
    OUT_DIR,
    PER_MUTATION,
    SEEDED_MAIN,
    coverage,
    gzip_bytes,
    parse_seeds,
    read_files,
    samples_from_files,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

#: The build that froze these files: ``vibe-node/ledger-oracle:11.2.4-m7010c``
#: (and ``-m7010c-b``, rebuilt with the ``build``, ``gen-header-deps``,
#: ``gen-header-build`` and ``runtime`` stages uncached: the same ID).
M7010C_PIN = ledger.ImagePin(
    arch="arm64",
    manifest_digest="sha256:df7a7c36640bea8bfbce62bd99dfcbe5a438bc6d17900999382a878e7672db20",
    config_digest="sha256:e5118f0f8faa6f4a578aad0fd3071d90696e30e324c7b43a7f23dda516b3a47c",
)

#: SHA-256 of each file's content as the m7.0.10c build froze it (re-collected
#: byte for byte from a third build with the same ID). The metas carry the same
#: digests; pinning them here as well means data and meta cannot be rewritten
#: together without this test changing too.
FROZEN_SHA256 = {
    "contexts": "d32120dfe9d07d1cb9f8eb97512fe90ea9c1544c70087a3989febf8c97139c76",
    "samples": "f52c0a9d3f8d69518ddfcab81d9a1bbbe38be022019044736440da650906165f",
    "invalid": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
}


class Frozen(NamedTuple):
    """The frozen gen-header and gen-header-crafted files, read once per module.

    They are read by the module-scoped :func:`frozen` fixture, not at import:
    every xdist worker collects every module, and read at import they held
    about 80 MB (tracemalloc) per worker from collection to the end of the
    session. Now they live from this module's first test to its teardown,
    which also clears :func:`_crafted`. A missing or unreadable file still
    fails: every test that reads it errors at fixture setup, instead of the
    module failing collection.
    """

    content: dict[str, bytes]
    on_disk: dict[str, bytes]
    metas: dict[str, dict[str, Any]]
    samples: list[Sample]
    rows: list[dict[str, Any]]
    crafted_content: bytes
    crafted_on_disk: bytes
    crafted_rows: list[dict[str, Any]]
    crafted_meta: dict[str, Any]


@pytest.fixture(scope="module")
def frozen() -> Iterator[Frozen]:
    content, on_disk = read_files(OUT_DIR)
    metas: dict[str, dict[str, Any]] = {
        n: json.loads((OUT_DIR / f"{n}.meta.json").read_text()) for n in FILES
    }
    crafted_content, crafted_on_disk, crafted_rows = genheader_crafted.read_rows()
    crafted_meta: dict[str, Any] = json.loads(
        (genheader_crafted.OUT_DIR / "verdicts.meta.json").read_text()
    )
    yield Frozen(
        content=content,
        on_disk=on_disk,
        metas=metas,
        samples=samples_from_files(content, "samples"),
        rows=[json.loads(line) for line in content["samples"].splitlines()],
        crafted_content=crafted_content,
        crafted_on_disk=crafted_on_disk,
        crafted_rows=crafted_rows,
        crafted_meta=crafted_meta,
    )
    # The rebuilt crafted samples are kept for the module's cases (one fill),
    # then released with the files.
    _crafted.cache_clear()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------
# The files and their metas
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", FILES)
def test_file_matches_its_meta(name: str, frozen: Frozen) -> None:
    meta = frozen.metas[name]
    assert meta["file"] == FILENAMES[name]
    assert _sha(frozen.content[name]) == FROZEN_SHA256[name]
    assert meta["sha256"] == _sha(frozen.content[name])
    assert meta["bytes"] == len(frozen.content[name])
    assert meta["fields"] == FIELDS[name]
    if FILENAMES[name].endswith(".gz"):
        assert meta["gzip"] == {
            "level": GZIP_LEVEL,
            "mtime": 0,
            "filename": None,
            "sha256": _sha(frozen.on_disk[name]),
            "bytes": len(frozen.on_disk[name]),
        }
        # The .gz is exactly gzip_bytes of the content: the same bytes on rewrite.
        assert frozen.on_disk[name] == gzip_bytes(frozen.content[name])
    else:
        assert "gzip" not in meta
        assert frozen.on_disk[name] == frozen.content[name]


def test_samples_gzip_header_is_the_reproducible_one(frozen: Frozen) -> None:
    """``1f8b 08 00 00000000 02 ff``: deflate, no FNAME, MTIME 0, level 9, OS 255."""
    assert frozen.on_disk["samples"][:10] == bytes.fromhex("1f8b08000000000002ff")


@pytest.mark.parametrize("name", FILES)
def test_meta_records_the_m7010c_pin(name: str, frozen: Frozen) -> None:
    exporter = frozen.metas[name]["exporter"]
    assert exporter["image_id"] == M7010C_PIN.manifest_digest
    assert M7010C_PIN in ledger.PINNED_IMAGES
    assert ledger.is_pinned(exporter["image_id"])
    assert exporter["pinned"] is True
    assert exporter["image"] == "vibe-node/ledger-oracle:11.2.4-m7010c"
    assert exporter["entrypoint"] == {"generate": SEEDED_ENTRYPOINT, "validate": "gen-header"}
    assert exporter["seeded_main"]["path"] == "infra/ledger-oracle/gen-header/seeded/Main.hs"
    assert exporter["seeded_main"]["sha256"] == _sha(SEEDED_MAIN.read_bytes())
    assert exporter["compiler"] == "ghc-9.6.7"
    haskell = frozen.metas[name]["haskell"]
    assert haskell["target"] == "cardano-node 11.2.4"
    assert haskell["package"] == "ouroboros-consensus-5.5.0.0"
    assert haskell["ouroboros_consensus_commit"] == CONSENSUS_COMMIT
    assert haskell["sources"] == dict(HASKELL_SOURCES)


def test_generation_is_the_recorded_seeds(frozen: Frozen) -> None:
    """One batch per seed ``0, 1, ...``, ``BATCH`` headers each, the same in every meta."""
    generation = frozen.metas["samples"]["generation"]
    assert all(frozen.metas[n]["generation"] == generation for n in FILES)
    per_mutation, batch, base_seed, seeds = parse_seeds(generation)
    assert (per_mutation, batch, base_seed) == (PER_MUTATION, BATCH, BASE_SEED)
    assert len(frozen.content["contexts"].splitlines()) == len(seeds) == generation["batches"]
    assert sum(generation["generated"].values()) == len(seeds) * batch
    assert generation["weights"] == dict(MUTATION_WEIGHTS)
    # Generation stopped at the first batch that gave every mutation enough.
    assert min(generation["generated"].values()) >= PER_MUTATION


# --------------------------------------------------------------------------
# Haskell's verdicts
# --------------------------------------------------------------------------


def test_rows_are_haskells_valid_verdicts(frozen: Frozen) -> None:
    """``Valid``: NoMutation accepted, every mutation rejected with expectedError's constructor."""
    assert len(frozen.samples) == len(frozen.rows) == PER_MUTATION * len(MUTATIONS)
    assert [r["i"] for r in frozen.rows] == sorted({r["i"] for r in frozen.rows})
    for row, sample in zip(frozen.rows, frozen.samples, strict=True):
        assert row["verdict"] == "Valid"
        assert row["expected_error"] == EXPECTED_ERROR[sample.mutation]
    assert Counter(s.mutation for s in frozen.samples) == dict.fromkeys(MUTATIONS, PER_MUTATION)
    assert frozen.metas["samples"]["coverage"] == coverage(frozen.rows)


def test_haskell_called_no_sample_invalid(frozen: Frozen) -> None:
    assert frozen.content["invalid"] == b""
    assert samples_from_files(frozen.content, "invalid") == []
    assert frozen.metas["invalid"]["coverage"] == coverage([])
    assert frozen.metas["contexts"]["coverage"] == {
        "rows": len(frozen.content["contexts"].splitlines())
    }


# --------------------------------------------------------------------------
# vibe's side
# --------------------------------------------------------------------------


def _cold_key_hash(ctx: GeneratorContext) -> KeyHash:
    """``hashKey $ VKey $ deriveVerKeyDSIGN coldSignKey`` (Headers.hs:107)."""
    return hash_key(VKey(ed25519_derive_vk(SignKeyDSIGN(ctx.cold_sign_key))))


def _vrf_vkey(ctx: GeneratorContext) -> bytes:
    """``deriveVerKeyVRF vrfSignKey``: a PraosVRF sign key is ``seed || vk``.

    cardano-base ``cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:433-441``
    (``keypairFromSeed``).
    """
    vk, sk = vrf_keypair_from_seed(ctx.vrf_sign_key[:32])
    assert sk == ctx.vrf_sign_key
    return vk


def _validate_view(header: Header) -> HeaderView:
    """``validateView @ConwayBlock undefined (mkShelleyHeader header)`` (Headers.hs:109)."""
    return validate_view(mk_shelley_header(header))


def vibe_check(
    sample: Sample, view_of: Callable[[Header], HeaderView] = _validate_view
) -> PraosValidationErr | None:
    """What vibe answers to ``Cardano.Tools.Headers.validate`` (Headers.hs:80-112).

    The same pool distribution (the cold key owns all the stake), the same
    counters and the same order: ``doValidateKESSignature`` then
    ``doValidateVRFSignature`` over the header's view (``view_of``). Returns
    the ``PraosValidationErr`` raised, or ``None`` when the header is accepted.
    """
    ctx = sample.context
    pool_distr = {
        _cold_key_hash(ctx): IndividualPoolStake(
            individual_pool_stake=Fraction(1),
            individual_total_pool_stake=CompactCoin(1),
            individual_pool_stake_vrf=hash_vrf_vkey(_vrf_vkey(ctx)),
            individual_pool_stake_bls=None,
        )
    }
    counters = {k: v for k, v in ctx.ocert_counters}
    # decodeFullAnnotator testVersion "Header" decCBOR (Header.hs:303-307, testVersion :131-132).
    header = decode_full_decoder(MAX_VERSION, "Header", decode_header, sample.header)
    view = view_of(header)
    asc = PositiveUnitInterval.bound_rational(ctx.active_slot_coeff)
    assert asc is not None, ctx.active_slot_coeff
    f = mk_active_slot_coeff(asc)
    try:
        do_validate_kes_signature(
            ctx.praos_max_kes_evo, ctx.praos_slots_per_kes_period, pool_distr, counters, view
        )
        do_validate_vrf_signature(Nonce(ctx.nonce), pool_distr, f, view)
    except PraosValidationErr as e:
        return e
    return None


def _vibe_verdict(
    sample: Sample, view_of: Callable[[Header], HeaderView] = _validate_view
) -> str | None:
    """The ``PraosValidationErr`` constructor vibe rejects ``sample`` with, or ``None``."""
    err = vibe_check(sample, view_of)
    return None if err is None else type(err).__name__


def test_vibe_derives_the_pool_keys_like_haskell(frozen: Frozen) -> None:
    """Each context's VRF key hash, as vibe derives it, is the one Haskell printed.

    Haskell: ``vrfVKeyHash`` of ``ToJSON GeneratorContext`` (Header.hs:357-361).
    """
    for s in frozen.samples:
        ctx = s.context
        assert hash_vrf_vkey(_vrf_vkey(ctx)) == ctx.vrf_vkey_hash
        # genContext keys the counter map by the pool's cold key hash (Header.hs:417-418);
        # the counter mutations only change its value (Header.hs:202-214).
        assert [k for k, _ in ctx.ocert_counters] == [_cold_key_hash(ctx)]


def test_vibe_decodes_every_header_like_haskell(frozen: Frozen) -> None:
    """The m7.1.5 Praos header decoder reads all 7,000 headers Haskell's ``validate`` read.

    Haskell decodes each with ``decodeFullAnnotator testVersion "Header" decCBOR``
    (Header.hs:303-307) before it judges it, and judged every one, so each must
    decode in vibe too, memoizing exactly the bytes it was read from
    (``Mem`` ``DecCBOR (Annotator (Header c))``, BlockHeader.hs:253-258). No
    mutation changes ``hbVk`` or ``hbVrfVk`` (Header.hs:163-214), so the issuer
    key hashes to the context's pool id and the VRF key to its ``vrfVKeyHash``.
    The KES message is the canonical re-encoding of the body
    (``getSignableRepresentation``, BlockHeader.hs:118-122); Haskell's
    ``serialize'`` wrote the body canonically, so it is the body's own bytes.
    """
    wrong = []
    for row, s in zip(frozen.rows, frozen.samples, strict=True):
        h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
        ok = (
            h.memo.original_bytes == s.header
            and header_size(h) == len(s.header)
            and hash_key(h.body.issuer_vk) == _cold_key_hash(s.context)
            and hash_vrf_vkey(h.body.vrf_vk) == s.context.vrf_vkey_hash
            and s.header.startswith(b"\x82" + signable_representation(h.body))
        )
        if not ok:
            wrong.append((row["i"], s.mutation))
    assert not wrong, f"{len(wrong)} of {len(frozen.rows)} headers, first: {wrong[:5]}"


def test_vibe_validates_the_headers_like_haskell(frozen: Frozen) -> None:
    """Every frozen header gets Haskell's verdict from vibe's Praos header checks."""
    wrong = []
    for row, sample in zip(frozen.rows, frozen.samples, strict=True):
        ours = _vibe_verdict(sample)
        if ours != EXPECTED_ERROR[sample.mutation]:
            wrong.append((row["i"], sample.mutation, EXPECTED_ERROR[sample.mutation], ours))
    assert not wrong, f"{len(wrong)} of {len(frozen.rows)} disagree, first: {wrong[:5]}"


@pytest.mark.parametrize("mutation", MUTATIONS)
def test_praos_checks_give_haskells_verdicts(mutation: str, frozen: Frozen) -> None:
    """The Praos KES and VRF checks (m7.3.9a) give the 1,000 headers of each mutation Haskell's verdict.

    The same comparison as :func:`test_vibe_validates_the_headers_like_haskell`,
    split by mutation: every ``NoMutation`` header passes both checks
    (the VRF proof, the registered VRF key and the leader value included), and
    each mutation is rejected with ``expectedError``'s constructor.
    """
    wrong = []
    n = 0
    for row, sample in zip(frozen.rows, frozen.samples, strict=True):
        if sample.mutation != mutation:
            continue
        n += 1
        ours = _vibe_verdict(sample, _validate_view)
        if ours != EXPECTED_ERROR[sample.mutation]:
            wrong.append((row["i"], sample.mutation, EXPECTED_ERROR[sample.mutation], ours))
    assert n == PER_MUTATION
    assert not wrong, f"{len(wrong)} of {n} disagree, first: {wrong[:5]}"


# --------------------------------------------------------------------------
# Haskell's errors with their fields (m7.3.9a, gen-header-crafted)
# --------------------------------------------------------------------------

_ASCII_TAB = (
    "NUL SOH STX ETX EOT ENQ ACK BEL BS HT LF VT FF CR SO SI DLE DC1 DC2 DC3 "
    "DC4 NAK SYN ETB CAN EM SUB ESC FS GS RS US"
).split()
_SHOW_SINGLE = {7: "\\a", 8: "\\b", 12: "\\f", 10: "\\n", 13: "\\r", 9: "\\t", 11: "\\v"}


def _show_bytes(data: bytes) -> str:
    """``show`` of a ``ByteString`` (``Char8``): GHC's ``showLitString``.

    ``showLitChar`` (GHC.Show): ``\\DEL``; above it ``\\`` and the decimal code,
    then ``\\&`` before a digit (``protectEsc isDigit``); ``\\\\``, ``\\"``;
    printable ASCII as itself; ``\\a``..``\\v``; ``\\SO`` then ``\\&`` before an
    ``H``; the other controls by their ``asciiTab`` name.
    """
    out = []
    for i, c in enumerate(data):
        nxt = chr(data[i + 1]) if i + 1 < len(data) else ""
        if c > 0x7F:
            out.append(f"\\{c}" + ("\\&" if nxt != "" and nxt in "0123456789" else ""))
        elif c == 0x7F:
            out.append("\\DEL")
        elif c == 0x5C:
            out.append("\\\\")
        elif c == 0x22:
            out.append('\\"')
        elif c >= 0x20:
            out.append(chr(c))
        elif c in _SHOW_SINGLE:
            out.append(_SHOW_SINGLE[c])
        elif c == 0x0E:
            out.append("\\SO" + ("\\&" if nxt == "H" else ""))
        else:
            out.append("\\" + _ASCII_TAB[c])
    return '"' + "".join(out) + '"'


def _show_ratio(r: Fraction) -> str:
    return f"{r.numerator} % {r.denominator}"


def show_praos_validation_err(e: PraosValidationErr) -> str:
    """Haskell's derived ``show`` of ``PraosValidationErr`` (Praos.hs:345-389), from vibe's error.

    Arguments at precedence 11: ``KeyHash``, ``KESPeriod``, ``SlotNo``,
    ``Nonce``, ``Ratio`` and the records in parentheses; ``Word`` and
    ``Natural`` bare; a ``Hash`` is its hex as a string; ``ActiveSlotCoeff`` is a
    record (fields at precedence 0).
    """

    def kh(h: bytes) -> str:
        return f'(KeyHash {{unKeyHash = "{bytes(h).hex()}"}})'

    def kp(p: int) -> str:
        return f"(KESPeriod {p})"

    def s(msg: str) -> str:
        return _show_bytes(msg.encode())

    match e:
        case VRFKeyUnknown():
            return f"VRFKeyUnknown {kh(e.pool)}"
        case VRFKeyWrongVRFKey():
            return (
                f'VRFKeyWrongVRFKey {kh(e.pool)} "{e.registered_vrf_key_hash.hex()}" '
                f'"{e.header_vrf_key_hash.hex()}"'
            )
        case VRFKeyBadProof():
            nonce = (
                "NeutralNonce"
                if e.epoch_nonce.hash is None
                else f'(Nonce "{e.epoch_nonce.hash.hex()}")'
            )
            out = ", ".join(f"0x{b:02x}" for b in e.vrf_res.output)
            cert = (
                f"(CertifiedVRF {{certifiedOutput = OutputVRF {{getOutputVRFByteArray = [{out}]}}, "
                f"certifiedProof = CertPraosVRF {_show_bytes(e.vrf_res.proof)}}})"
            )
            return f"VRFKeyBadProof (SlotNo {e.slot}) {nonce} {cert}"
        case VRFLeaderValueTooBig():
            f = e.active_slot_coeff
            asc = (
                f"(ActiveSlotCoeff {{unActiveSlotVal = {_show_ratio(f.val.unbound_rational())}, "
                f"unActiveSlotLog = {f.log}}})"
            )
            return f"VRFLeaderValueTooBig {e.leader_value} ({_show_ratio(e.sigma)}) {asc}"
        case KESBeforeStartOCERT():
            return f"KESBeforeStartOCERT {kp(e.ocert_start_period)} {kp(e.current_period)}"
        case KESAfterEndOCERT():
            return (
                f"KESAfterEndOCERT {kp(e.current_period)} {kp(e.ocert_start_period)} "
                f"{e.max_kes_evolutions}"
            )
        case CounterTooSmallOCERT():
            return f"CounterTooSmallOCERT {e.last_counter} {e.current_counter}"
        case CounterOverIncrementedOCERT():
            return f"CounterOverIncrementedOCERT {e.last_counter} {e.current_counter}"
        case InvalidSignatureOCERT():
            return (
                f"InvalidSignatureOCERT {e.ocert_counter} {kp(e.ocert_kes_period)} {s(e.message)}"
            )
        case InvalidKesSignatureOCERT():
            return (
                f"InvalidKesSignatureOCERT {e.current_period} {e.start_period} "
                f"{e.expected_evolutions} {e.max_kes_evolutions} {s(e.message)}"
            )
        case NoCounterForKeyHashOCERT():
            return f"NoCounterForKeyHashOCERT {kh(e.issuer)}"
    raise AssertionError(f"not a PraosValidationErr constructor: {e!r}")


def test_show_bytes_is_haskells_show() -> None:
    """:func:`_show_bytes` reads back, through the client's Haskell-literal decoder, as its bytes."""
    data = bytes(range(256)) + b'\x0eH\xdb0\x80\xb3\x7f1\\"'
    assert decode_haskell_string(_show_bytes(data)) == data.decode("latin-1")


def test_crafted_file_matches_its_meta(frozen: Frozen) -> None:
    meta = frozen.crafted_meta
    assert meta["file"] == genheader_crafted.FILENAME
    assert meta["sha256"] == _sha(frozen.crafted_content)
    assert meta["bytes"] == len(frozen.crafted_content)
    assert meta["gzip"]["sha256"] == _sha(frozen.crafted_on_disk)
    assert frozen.crafted_on_disk == gzip_bytes(frozen.crafted_content)
    assert meta["fields"] == genheader_crafted.FIELDS
    assert meta["exporter"]["image_id"] == M7010C_PIN.manifest_digest
    assert meta["exporter"]["pinned"] is True
    assert meta["haskell"]["ouroboros_consensus_commit"] == CONSENSUS_COMMIT
    # The source is the frozen gen-header samples file, as it is on disk.
    assert meta["source"]["sha256"] == FROZEN_SHA256["samples"]


def test_crafted_rows_are_the_edits_of_the_frozen_samples(frozen: Frozen) -> None:
    """Each row is one edit of one frozen sample, in ``crafted_samples`` order.

    Its SHA-256 is the JSON Haskell's ``validate`` read; the coverage is recomputed.
    """
    crafted = list(genheader_crafted.crafted_samples())
    assert len(crafted) == len(frozen.crafted_rows) == 6 * PER_MUTATION + 18 * PER_MUTATION
    for c, row in zip(crafted, frozen.crafted_rows, strict=True):
        assert list(row) == list(genheader_crafted.FIELDS)
        assert (row["i"], row["edit"]) == (c.i, c.edit)
        assert row["sample_sha256"] == genheader_crafted.sample_sha256(c.sample)
        assert c.sample.mutation == "NoMutation"
        assert (row["verdict"] == "Valid") == (row["message"] is None)
    assert frozen.crafted_meta["coverage"] == genheader_crafted._coverage(frozen.crafted_rows)


@functools.cache
def _crafted() -> tuple[genheader_crafted.Crafted, ...]:
    return tuple(genheader_crafted.crafted_samples())


#: One case per edit; ``relabel`` (6,000 rows) one per source mutation.
_CRAFTED_CASES = [("relabel", m) for m in MUTATIONS if m != "NoMutation"] + [
    (e, "NoMutation") for e in genheader_crafted.EDITS if e != "relabel"
]


@pytest.mark.parametrize(("edit", "source"), _CRAFTED_CASES, ids=lambda x: str(x))
def test_praos_checks_give_haskells_errors_field_for_field(
    edit: str, source: str, frozen: Frozen
) -> None:
    """The Praos checks (m7.3.9a) raise exactly the error Haskell showed, field for field.

    The 6,000 mutated headers relabelled ``NoMutation`` give each mutation's
    error with its fields (the KES message ``"Reject"`` or ``"Verification
    failed"`` included); the edited ``NoMutation`` samples reach the counter
    lookup (an issuer neither counted nor staked: ``NoCounterForKeyHashOCERT``;
    a pool in the distribution with no counter starts at 0), all four VRF
    errors, ``f = 1`` (always a leader), the ``Word`` wrap of ``c0 +
    maxKESEvo``, a KES evolution far from 0, the ``Word64`` wrap of
    ``m + 1`` in the counter rule, and that rule's lower bound at ``m = n + 1``.
    The per-edit tally is the meta's coverage.
    """
    by_i = dict(zip((r["i"] for r in frozen.rows), frozen.samples, strict=True))
    wrong = []
    by: Counter[str] = Counter()
    for c, row in zip(_crafted(), frozen.crafted_rows, strict=True):
        if c.edit != edit or by_i[c.i].mutation != source:
            continue
        err = vibe_check(c.sample, _validate_view)
        ours = None if err is None else show_praos_validation_err(err)
        by["Valid" if err is None else type(err).__name__] += 1
        if ours != row["message"]:
            wrong.append((row["i"], c.edit, row["message"], ours))
    assert by.total() == PER_MUTATION
    assert not wrong, f"{len(wrong)} of {by.total()} disagree, first: {wrong[:3]}"
    if edit != "relabel":
        assert dict(by) == frozen.crafted_meta["coverage"]["by_edit"][edit]
    else:
        # Relabelled, each mutation shows exactly the constructor expectedError requires.
        assert dict(by) == {EXPECTED_ERROR[source]: PER_MUTATION}


# --------------------------------------------------------------------------
# updateChainDepState (m7.3.9a)
# --------------------------------------------------------------------------


def _praos_setup(ctx: GeneratorContext) -> tuple[P.PraosConfig, P.TickedPraosState]:
    """A ``PraosConfig`` and ticked state for ``update_chain_dep_state``.

    They hold the inputs ``Cardano.Tools.Headers.validate`` gives the two
    checks: the context's KES parameters, counters, epoch nonce and ``f``, and
    the pool owning all stake.
    """
    asc = PositiveUnitInterval.bound_rational(ctx.active_slot_coeff)
    assert asc is not None
    params = P.PraosParams(
        praos_slots_per_kes_period=ctx.praos_slots_per_kes_period,
        praos_leader_f=mk_active_slot_coeff(asc),
        praos_security_param=SecurityParam(2160),
        praos_max_kes_evo=ctx.praos_max_kes_evo,
        praos_max_major_pv=MaxMajorProtVer(11),
        praos_randomness_stabilisation_window=172800,
    )
    cfg = P.PraosConfig(params, fixed_epoch_info(432000, slot_length_from_sec(1)))
    pool = IndividualPoolStake(
        individual_pool_stake=Fraction(1),
        individual_total_pool_stake=CompactCoin(1),
        individual_pool_stake_vrf=hash_vrf_vkey(_vrf_vkey(ctx)),
        individual_pool_stake_bls=None,
    )
    lv = P.PraosLedgerView(
        plv_pool_distr=PoolDistr({_cold_key_hash(ctx): pool}, NonZero(Coin(1))),
        plv_max_header_size=1100,
        plv_max_body_size=90112,
        plv_protocol_version=ProtVer(10, 0),
    )
    nonce = Nonce(ctx.nonce)
    state = P.PraosState(
        praos_state_last_slot=ORIGIN,
        praos_state_ocert_counters=MappingProxyType({k: v for k, v in ctx.ocert_counters}),
        praos_state_evolving_nonce=nonce,
        praos_state_candidate_nonce=nonce,
        praos_state_epoch_nonce=nonce,
        praos_state_previous_epoch_nonce=nonce,
        praos_state_lab_nonce=NEUTRAL_NONCE,
        praos_state_last_epoch_block_nonce=NEUTRAL_NONCE,
    )
    return cfg, P.TickedPraosState(state, lv)


def test_update_chain_dep_state_gives_haskells_verdicts(frozen: Frozen) -> None:
    """``updateChainDepState`` = the KES check (on the state's counters and the ledger
    view's pool distribution), then the VRF check (on the ticked epoch nonce and
    ``praosLeaderF``), then ``reupdateChainDepState`` (Praos.hs:470-497).

    On the 7,000 frozen headers it rejects each mutation with
    ``expectedError``'s constructor and, for every accepted header, returns
    exactly what ``reupdate_chain_dep_state`` returns.
    """
    wrong = []
    for row, sample in zip(frozen.rows, frozen.samples, strict=True):
        cfg, ticked = _praos_setup(sample.context)
        header = decode_full_decoder(MAX_VERSION, "Header", decode_header, sample.header)
        view = _validate_view(header)
        slot = view.hv_slot_no
        try:
            got = P.update_chain_dep_state(cfg, view, slot, ticked)
        except PraosValidationErr as e:
            ours: str | None = type(e).__name__
        else:
            ours = None
            if got != P.reupdate_chain_dep_state(cfg, view, slot, ticked):
                wrong.append((row["i"], sample.mutation, "state differs from reupdate"))
        if ours != EXPECTED_ERROR[sample.mutation]:
            wrong.append((row["i"], sample.mutation, EXPECTED_ERROR[sample.mutation], ours))
    assert not wrong, f"{len(wrong)} of {len(frozen.rows)} disagree, first: {wrong[:5]}"
