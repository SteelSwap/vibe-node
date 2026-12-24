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
  read, and vibe's Praos header checks must give every sample the verdict
  Haskell gave it. The header envelope, view and checks are stubs today, so
  that last test is a strict xfail registered in ``tests/conformance/divergences/consensus.toml``
  (CPH-1, owner ``m7.3.9-praos-header-checks``). It calls the checks
  directly; nothing here touches the live path.

``--check`` (Docker) regenerates the files from the seeds and re-runs
Haskell's ``validate``; these tests only read what was frozen.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
from vibe.cardano.consensus.protocol.praos import (
    PraosValidationErr,
    do_validate_kes_signature,
    do_validate_vrf_signature,
)
from vibe.cardano.consensus.shelley.block import mk_shelley_header, validate_view
from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk
from vibe.cardano.crypto.vrf import hash_vrf_vkey, vrf_keypair_from_seed
from vibe.cardano.ledger.core.base_types import (
    Nonce,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.keys import KeyHash, VKey, VRFVerKeyHash, hash_key
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake
from vibe.cardano.protocol.praos.header import (
    decode_header,
    header_size,
    signable_representation,
)
from vibe.tools.oracle import ledger
from vibe.tools.oracle.genheader import (
    CONSENSUS_COMMIT,
    EXPECTED_ERROR,
    HASKELL_SOURCES,
    MUTATION_WEIGHTS,
    MUTATIONS,
    SEEDED_ENTRYPOINT,
    GeneratorContext,
    Sample,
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

CONTENT, ON_DISK = read_files(OUT_DIR)
METAS: dict[str, dict[str, Any]] = {
    n: json.loads((OUT_DIR / f"{n}.meta.json").read_text()) for n in FILES
}
SAMPLES = samples_from_files(CONTENT, "samples")
ROWS = [json.loads(line) for line in CONTENT["samples"].splitlines()]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------
# The files and their metas
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", FILES)
def test_file_matches_its_meta(name: str) -> None:
    meta = METAS[name]
    assert meta["file"] == FILENAMES[name]
    assert _sha(CONTENT[name]) == FROZEN_SHA256[name]
    assert meta["sha256"] == _sha(CONTENT[name])
    assert meta["bytes"] == len(CONTENT[name])
    assert meta["fields"] == FIELDS[name]
    if FILENAMES[name].endswith(".gz"):
        assert meta["gzip"] == {
            "level": GZIP_LEVEL,
            "mtime": 0,
            "filename": None,
            "sha256": _sha(ON_DISK[name]),
            "bytes": len(ON_DISK[name]),
        }
        # The .gz is exactly gzip_bytes of the content: the same bytes on rewrite.
        assert ON_DISK[name] == gzip_bytes(CONTENT[name])
    else:
        assert "gzip" not in meta
        assert ON_DISK[name] == CONTENT[name]


def test_samples_gzip_header_is_the_reproducible_one() -> None:
    """``1f8b 08 00 00000000 02 ff``: deflate, no FNAME, MTIME 0, level 9, OS 255."""
    assert ON_DISK["samples"][:10] == bytes.fromhex("1f8b08000000000002ff")


@pytest.mark.parametrize("name", FILES)
def test_meta_records_the_m7010c_pin(name: str) -> None:
    exporter = METAS[name]["exporter"]
    assert exporter["image_id"] == M7010C_PIN.manifest_digest
    assert M7010C_PIN in ledger.PINNED_IMAGES
    assert ledger.is_pinned(exporter["image_id"])
    assert exporter["pinned"] is True
    assert exporter["image"] == "vibe-node/ledger-oracle:11.2.4-m7010c"
    assert exporter["entrypoint"] == {"generate": SEEDED_ENTRYPOINT, "validate": "gen-header"}
    assert exporter["seeded_main"]["path"] == "infra/ledger-oracle/gen-header/seeded/Main.hs"
    assert exporter["seeded_main"]["sha256"] == _sha(SEEDED_MAIN.read_bytes())
    assert exporter["compiler"] == "ghc-9.6.7"
    haskell = METAS[name]["haskell"]
    assert haskell["target"] == "cardano-node 11.2.4"
    assert haskell["package"] == "ouroboros-consensus-5.5.0.0"
    assert haskell["ouroboros_consensus_commit"] == CONSENSUS_COMMIT
    assert haskell["sources"] == dict(HASKELL_SOURCES)


def test_generation_is_the_recorded_seeds() -> None:
    """One batch per seed ``0, 1, ...``, ``BATCH`` headers each, the same in every meta."""
    generation = METAS["samples"]["generation"]
    assert all(METAS[n]["generation"] == generation for n in FILES)
    per_mutation, batch, base_seed, seeds = parse_seeds(generation)
    assert (per_mutation, batch, base_seed) == (PER_MUTATION, BATCH, BASE_SEED)
    assert len(CONTENT["contexts"].splitlines()) == len(seeds) == generation["batches"]
    assert sum(generation["generated"].values()) == len(seeds) * batch
    assert generation["weights"] == dict(MUTATION_WEIGHTS)
    # Generation stopped at the first batch that gave every mutation enough.
    assert min(generation["generated"].values()) >= PER_MUTATION


# --------------------------------------------------------------------------
# Haskell's verdicts
# --------------------------------------------------------------------------


def test_rows_are_haskells_valid_verdicts() -> None:
    """``Valid``: NoMutation accepted, every mutation rejected with expectedError's constructor."""
    assert len(SAMPLES) == len(ROWS) == PER_MUTATION * len(MUTATIONS)
    assert [r["i"] for r in ROWS] == sorted({r["i"] for r in ROWS})
    for row, sample in zip(ROWS, SAMPLES, strict=True):
        assert row["verdict"] == "Valid"
        assert row["expected_error"] == EXPECTED_ERROR[sample.mutation]
    assert Counter(s.mutation for s in SAMPLES) == dict.fromkeys(MUTATIONS, PER_MUTATION)
    assert METAS["samples"]["coverage"] == coverage(ROWS)


def test_haskell_called_no_sample_invalid() -> None:
    assert CONTENT["invalid"] == b""
    assert samples_from_files(CONTENT, "invalid") == []
    assert METAS["invalid"]["coverage"] == coverage([])
    assert METAS["contexts"]["coverage"] == {"rows": len(CONTENT["contexts"].splitlines())}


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


def _vibe_verdict(sample: Sample) -> str | None:
    """The answer vibe gives to ``Cardano.Tools.Headers.validate`` (Headers.hs:80-112).

    The same pool distribution (the cold key owns all the stake), the same
    counters and the same order: ``doValidateKESSignature`` then
    ``doValidateVRFSignature`` over ``validateView @ConwayBlock
    (mkShelleyHeader header)``. Returns the ``PraosValidationErr``
    constructor's name, or ``None`` when the header is accepted.
    """
    ctx = sample.context
    pool_distr = {
        _cold_key_hash(ctx): IndividualPoolStake(
            individual_pool_stake=Fraction(1),
            individual_total_pool_stake=CompactCoin(1),
            individual_pool_stake_vrf=VRFVerKeyHash(hash_vrf_vkey(_vrf_vkey(ctx))),
            individual_pool_stake_bls=None,
        )
    }
    counters = {KeyHash(k): v for k, v in ctx.ocert_counters}
    # decodeFullAnnotator testVersion "Header" decCBOR (Header.hs:303-307, testVersion :131-132).
    header = decode_full_decoder(MAX_VERSION, "Header", decode_header, sample.header)
    view = validate_view(mk_shelley_header(header))
    asc = PositiveUnitInterval.bound_rational(ctx.active_slot_coeff)
    assert asc is not None, ctx.active_slot_coeff
    f = mk_active_slot_coeff(asc)
    try:
        do_validate_kes_signature(
            ctx.praos_max_kes_evo, ctx.praos_slots_per_kes_period, pool_distr, counters, view
        )
        do_validate_vrf_signature(Nonce(ctx.nonce), pool_distr, f, view)
    except PraosValidationErr as e:
        return type(e).__name__
    return None


def test_vibe_derives_the_pool_keys_like_haskell() -> None:
    """Each context's VRF key hash, as vibe derives it, is the one Haskell printed.

    Haskell: ``vrfVKeyHash`` of ``ToJSON GeneratorContext`` (Header.hs:357-361).
    """
    for s in SAMPLES:
        ctx = s.context
        assert hash_vrf_vkey(_vrf_vkey(ctx)) == ctx.vrf_vkey_hash
        # genContext keys the counter map by the pool's cold key hash (Header.hs:417-418);
        # the counter mutations only change its value (Header.hs:202-214).
        assert [k for k, _ in ctx.ocert_counters] == [_cold_key_hash(ctx)]


def test_vibe_decodes_every_header_like_haskell() -> None:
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
    for row, s in zip(ROWS, SAMPLES, strict=True):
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
    assert not wrong, f"{len(wrong)} of {len(ROWS)} headers, first: {wrong[:5]}"


def test_vibe_validates_the_headers_like_haskell() -> None:
    """Every frozen header gets Haskell's verdict from vibe's Praos header checks."""
    wrong = []
    for row, sample in zip(ROWS, SAMPLES, strict=True):
        ours = _vibe_verdict(sample)
        if ours != EXPECTED_ERROR[sample.mutation]:
            wrong.append((row["i"], sample.mutation, EXPECTED_ERROR[sample.mutation], ours))
    assert not wrong, f"{len(wrong)} of {len(ROWS)} disagree, first: {wrong[:5]}"
