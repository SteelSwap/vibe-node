"""Haskell's Praos header verdicts, with fields, on edited gen-header samples (m7.3.9a).

The frozen gen-header vectors (:mod:`vibe.tools.oracle.genheader_vectors`)
record, for each mutated header, only the ``PraosValidationErr`` constructor
Haskell rejected it with (``Valid m``), and no mutation reaches the VRF
checks. This module asks the same Haskell for the rest, with the same pinned
image and the same unchanged ``gen-header validate``
(``Cardano.Tools.Headers.validate``, Headers.hs:80-112 at ouroboros-consensus
88ae3dbc): every sample it sends is labelled ``NoMutation``, so a rejection
comes back as ``Invalid NoMutation "<show err>"`` (Headers.hs:85), Haskell's
``show`` of the error with every field.

The samples are built from the frozen ones, deterministically (:data:`EDITS`):

* every one of the 6,000 mutated samples, relabelled ``NoMutation``
  (``relabel``): the fields of each mutation's error;
* each of the 1,000 ``NoMutation`` samples with one change to its context or
  its header bytes: the paths the mutations do not reach (an issuer with no
  counter and no stake, an issuer with a counter but no stake, a pool in the
  stake distribution without a counter, another VRF key, another nonce, other
  active slot coefficients, other KES parameters including a ``Word`` wrap
  and an evolution far from 0, flipped bytes in the KES signature and the
  opcert signature, the header re-issued with opcert counter ``2^64 - 1``
  for the ``Word64`` wrap of ``m + 1`` in the counter rule, and a last counter
  seen of ``n + 1``, the smallest the counter rule rejects).

File (``tests/conformance/vectors/consensus/gen-header-crafted/``):
``verdicts.jsonl.gz`` (gzipped as :func:`genheader_vectors.gzip_bytes` does)
and ``verdicts.meta.json``. Each row names its source row ``i`` in
``gen-header/samples.jsonl.gz``, the ``edit``, the SHA-256 of the exact JSON
sent to ``validate`` (``encode_samples`` of the one sample), and Haskell's
verdict and message. A reader rebuilds the sample with :func:`craft` and must
get the same SHA-256, so it judges exactly what Haskell judged.

Usage::

    python -m vibe.tools.oracle.genheader_crafted --run     # pinned image only
    python -m vibe.tools.oracle.genheader_crafted --check   # rebuild, re-validate, compare
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.tools.oracle import genheader, genheader_vectors, ledger
from vibe.tools.oracle.genheader import (
    CONSENSUS_COMMIT,
    HASKELL_SOURCES,
    GenHeader,
    GenHeaderError,
    Sample,
    ValidationResult,
)

__all__ = [
    "EDITS",
    "FIELDS",
    "FILENAME",
    "OUT_DIR",
    "Crafted",
    "craft",
    "crafted_samples",
    "main",
    "read_rows",
    "sample_sha256",
]

OUT_DIR = genheader_vectors.REPO / "tests/conformance/vectors/consensus/gen-header-crafted"
FILENAME = "verdicts.jsonl.gz"
_WORD64_MAX = 2**64 - 1
#: The Praos KES signature is the last field of a header, 448 bytes
#: (``Sum6KES``: the 64-byte leaf signature, then six ``(vk_0, vk_1)`` pairs).
_KES_SIG_SIZE = 448

FIELDS: dict[str, str] = {
    "i": "int: the source row's i in gen-header/samples.jsonl.gz",
    "edit": "str: the EDITS entry applied (vibe.tools.oracle.genheader_crafted)",
    "sample_sha256": "hex: SHA-256 of encode_samples([crafted sample]), the JSON validate read",
    "verdict": "str: 'Valid' (accepted as NoMutation) or 'Invalid'",
    "message": "str or null: Haskell's show of the PraosValidationErr (Headers.hs:85)",
}


def _cold_key_hash(cold_sign_key: bytes) -> bytes:
    """``hashKey $ VKey $ deriveVerKeyDSIGN coldSignKey`` (Headers.hs:107)."""
    from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk
    from vibe.cardano.ledger.core.keys import VKey, hash_key

    return bytes(hash_key(VKey(ed25519_derive_vk(SignKeyDSIGN(cold_sign_key)))))


def _other_seed(key: bytes) -> bytes:
    """A 32-byte seed derived from ``key``: Blake2b-256 of it."""
    return hashlib.blake2b(key, digest_size=32).digest()


def _ctx(s: Sample, **changes: Any) -> Sample:
    return Sample(dataclasses.replace(s.context, **changes), s.header, "NoMutation")


def _hdr(s: Sample, header: bytes) -> Sample:
    return Sample(s.context, header, "NoMutation")


def _flip(data: bytes, at: int) -> bytes:
    return data[:at] + bytes([data[at] ^ 0x01]) + data[at + 1 :]


def _other_cold(s: Sample, counters_follow: bool) -> Sample:
    cold = _other_seed(s.context.cold_sign_key)
    counters = s.context.ocert_counters
    if counters_follow:
        counters = tuple((_cold_key_hash(cold), n) for _, n in counters)
    return _ctx(s, cold_sign_key=cold, ocert_counters=counters)


def _other_vrf(s: Sample) -> Sample:
    from vibe.cardano.crypto.vrf import hash_vrf_vkey, vrf_keypair_from_seed

    vk, sk = vrf_keypair_from_seed(_other_seed(s.context.vrf_sign_key))
    return _ctx(s, vrf_sign_key=sk, vrf_vkey_hash=hash_vrf_vkey(vk))


def _ocert_sigma_flip(s: Sample) -> Sample:
    from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
    from vibe.cardano.protocol.praos.header import decode_header

    h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
    sigma = h.body.ocert.sigma
    at = s.header.find(sigma)
    if at < 0 or s.header.find(sigma, at + 1) >= 0:
        raise GenHeaderError("the opcert signature is not found exactly once in the header")
    return _hdr(s, _flip(s.header, at))


def _max_kes_evo_wrap(s: Sample) -> Sample:
    """``maxKESEvo = 2^64 - c0``: ``c0 + maxKESEvo`` wraps to 0 as a ``Word`` (Praos.hs:637)."""
    from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
    from vibe.cardano.protocol.praos.header import decode_header

    h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
    c0 = h.body.ocert.kes_period
    return _ctx(s, praos_max_kes_evo=2**64 - c0 if c0 > 0 else _WORD64_MAX)


def _kes_evolution_far(s: Sample) -> Sample:
    """One slot fewer per KES period, and ``c0 + maxKESEvo = 2^64 - 1``: a large evolution.

    The current period moves far past ``c0`` but stays in the window, so the
    KES check walks to the right half at the root, where the signature
    (made for evolution 0, the left spine) carries the wrong keys.
    """
    from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
    from vibe.cardano.protocol.praos.header import decode_header

    h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
    c0 = h.body.ocert.kes_period
    return _ctx(
        s,
        praos_slots_per_kes_period=s.context.praos_slots_per_kes_period - 1,
        praos_max_kes_evo=_WORD64_MAX - c0,
    )


def _counter_resigned(s: Sample, m: int, n: int) -> Sample:
    """The header re-issued under a new opcert with counter ``n``, and ``m`` the last counter seen.

    A fresh KES key (Sum6KES, from a seed derived from the context's KES key)
    gets an opcert ``OCert vk_hot n c0`` signed by the context's cold key; the
    header body carries it, and the new KES key signs the body at evolution
    ``kp - c0``. Slot, VRF fields and the rest are unchanged, so the KES window,
    both signatures and the VRF checks pass and only the counter rule
    (Praos.hs:650-653) decides. ``validate`` does not read ``kesSignKey``
    (Headers.hs:88-112).
    """
    from vibe.cardano.binary.decoding import MAX_VERSION, Version, decode_full_decoder
    from vibe.cardano.binary.encoder import serialize
    from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_sign
    from vibe.cardano.crypto.kes import (
        CARDANO_KES_DEPTH,
        kes_derive_vk,
        kes_keygen_from_seed,
        kes_sign,
    )
    from vibe.cardano.protocol.praos.header import (
        HeaderRaw,
        OCert,
        decode_header,
        ocert_signable,
        signable_representation,
    )

    ctx = s.context
    h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
    c0 = h.body.ocert.kes_period
    t = h.body.slot_no // ctx.praos_slots_per_kes_period - c0
    kes_sk = kes_keygen_from_seed(_other_seed(ctx.kes_sign_key), CARDANO_KES_DEPTH)
    vk_hot = kes_derive_vk(kes_sk)
    sigma = bytes(ed25519_sign(SignKeyDSIGN(ctx.cold_sign_key), ocert_signable(vk_hot, n, c0)))
    body = dataclasses.replace(h.body, ocert=OCert(vk_hot=vk_hot, n=n, kes_period=c0, sigma=sigma))
    sig = kes_sign(kes_sk, t, signable_representation(body))
    header = serialize(Version(body.prot_ver.major), HeaderRaw(body, sig))
    counters = ((_cold_key_hash(ctx.cold_sign_key), m),)
    return Sample(dataclasses.replace(ctx, ocert_counters=counters), header, "NoMutation")


def _counter_last_seen_n_plus_1(s: Sample) -> Sample:
    """The last counter seen is the header's opcert counter plus one: ``m = n + 1``.

    The rule is ``m <= n ?! CounterTooSmallOCERT m n`` (Praos.hs:648-652), so
    this is the smallest ``m`` it rejects. Every frozen ``NoMutation`` sample
    has ``m = n``, and Haskell's ``MutateCounterUnder`` draws its counter with
    ``suchThat (> oldCounter)``, so no frozen sample sits on the boundary. The
    header is unchanged: the KES window and both signatures pass, and only the
    counter rule decides.
    """
    from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
    from vibe.cardano.protocol.praos.header import decode_header

    h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
    n = h.body.ocert.n
    if n >= _WORD64_MAX:
        raise GenHeaderError("the opcert counter has no Word64 successor")
    return _ctx(s, ocert_counters=((_cold_key_hash(s.context.cold_sign_key), n + 1),))


#: ``edit -> (sources, function)``; ``sources`` is ``"mutated"`` (the 6,000
#: mutated samples) or ``"accepted"`` (the 1,000 ``NoMutation`` ones).
EDITS: dict[str, tuple[str, Callable[[Sample], Sample]]] = {
    "relabel": ("mutated", lambda s: Sample(s.context, s.header, "NoMutation")),
    "cold_key_other_counter_other": ("accepted", lambda s: _other_cold(s, True)),
    "cold_key_other_counter_kept": ("accepted", lambda s: _other_cold(s, False)),
    "counters_empty": ("accepted", lambda s: _ctx(s, ocert_counters=())),
    "vrf_key_other": ("accepted", _other_vrf),
    "nonce_other": ("accepted", lambda s: _ctx(s, nonce=_flip(s.context.nonce, 0))),
    "active_slot_coeff_1_100": ("accepted", lambda s: _ctx(s, active_slot_coeff=Fraction(1, 100))),
    "active_slot_coeff_1": ("accepted", lambda s: _ctx(s, active_slot_coeff=Fraction(1))),
    "max_kes_evo_0": ("accepted", lambda s: _ctx(s, praos_max_kes_evo=0)),
    "max_kes_evo_wrap": ("accepted", _max_kes_evo_wrap),
    "slots_per_kes_period_1": ("accepted", lambda s: _ctx(s, praos_slots_per_kes_period=1)),
    "slots_per_kes_period_max": (
        "accepted",
        lambda s: _ctx(s, praos_slots_per_kes_period=_WORD64_MAX),
    ),
    "kes_evolution_far": ("accepted", _kes_evolution_far),
    "kes_sig_leaf_flip": (
        "accepted",
        lambda s: _hdr(s, _flip(s.header, len(s.header) - _KES_SIG_SIZE)),
    ),
    "kes_sig_root_flip": ("accepted", lambda s: _hdr(s, _flip(s.header, len(s.header) - 1))),
    "ocert_sigma_flip": ("accepted", _ocert_sigma_flip),
    # ``n <= m + 1`` is a Word64 sum: m = 2^64 - 1 wraps it to 0 (Praos.hs:653).
    "counter_word_max": (
        "accepted",
        lambda s: _counter_resigned(s, _WORD64_MAX, _WORD64_MAX),
    ),
    "counter_word_max_minus_1": (
        "accepted",
        lambda s: _counter_resigned(s, _WORD64_MAX - 1, _WORD64_MAX),
    ),
    # ``m <= n`` at its boundary: m = n + 1 is CounterTooSmallOCERT (Praos.hs:652).
    "counter_last_seen_n_plus_1": ("accepted", _counter_last_seen_n_plus_1),
}


@dataclasses.dataclass(frozen=True, slots=True)
class Crafted:
    """One edited sample with its source row."""

    i: int
    edit: str
    sample: Sample


def sample_sha256(sample: Sample) -> str:
    """SHA-256 of the JSON ``validate`` reads for this one sample."""
    return hashlib.sha256(genheader.encode_samples([sample])).hexdigest()


def craft(edit: str, source: Sample) -> Sample:
    """Apply ``EDITS[edit]`` to a frozen sample (raises if it is the wrong kind)."""
    kind, fn = EDITS[edit]
    if (source.mutation == "NoMutation") != (kind == "accepted"):
        raise GenHeaderError(f"edit {edit} takes {kind} samples, got {source.mutation}")
    return fn(source)


def _sources() -> tuple[list[dict[str, Any]], list[Sample]]:
    content, _ = genheader_vectors.read_files(genheader_vectors.OUT_DIR)
    rows = [json.loads(line) for line in content["samples"].splitlines()]
    return rows, genheader_vectors.samples_from_files(content, "samples")


def crafted_samples() -> Iterator[Crafted]:
    """Every crafted sample, edit by edit in :data:`EDITS` order, sources in row order."""
    rows, samples = _sources()
    for edit, (kind, _fn) in EDITS.items():
        for row, s in zip(rows, samples, strict=True):
            if (s.mutation == "NoMutation") == (kind == "accepted"):
                yield Crafted(row["i"], edit, craft(edit, s))


def _row(c: Crafted, r: ValidationResult) -> dict[str, Any]:
    return {
        "i": c.i,
        "edit": c.edit,
        "sample_sha256": sample_sha256(c.sample),
        "verdict": "Valid" if r.valid else "Invalid",
        "message": r.message,
    }


def _validate(
    client: GenHeader, crafted: Sequence[Crafted], log: Any = None
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    by_edit: dict[str, list[Crafted]] = {}
    for c in crafted:
        by_edit.setdefault(c.edit, []).append(c)
    for edit, cs in by_edit.items():
        results = client.validate([c.sample for c in cs])
        out.extend(_row(c, r) for c, r in zip(cs, results, strict=True))
        if log is not None:
            n = Counter(r.valid for r in results)
            print(f"{edit}: {len(cs)} samples, valid {n[True]}, invalid {n[False]}", file=log)
    return out


def _render(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return b"".join(genheader.dumps(r).encode() + b"\n" for r in rows)


def read_rows(out_dir: Path = OUT_DIR) -> tuple[bytes, bytes, list[dict[str, Any]]]:
    """``(content, on_disk, rows)`` of the frozen file."""
    on_disk = (out_dir / FILENAME).read_bytes()
    content = genheader_vectors.gunzip_bytes(on_disk, FILENAME)
    rows = [json.loads(line) for line in content.splitlines()]
    return content, on_disk, rows


def _coverage(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by: dict[str, Counter[str]] = {e: Counter() for e in EDITS}
    for r in rows:
        msg = r["message"]
        by[r["edit"]][msg.split(" ", 1)[0] if r["verdict"] == "Invalid" else "Valid"] += 1
    return {"rows": len(rows), "by_edit": {e: dict(sorted(c.items())) for e, c in by.items()}}


def _meta(
    content: bytes,
    on_disk: bytes,
    rows: Sequence[Mapping[str, Any]],
    client: GenHeader,
    version: dict[str, Any],
    image: str,
) -> dict[str, Any]:
    src = json.loads((genheader_vectors.OUT_DIR / "samples.meta.json").read_text())
    return {
        "exporter": {
            "image": image,
            "image_id": client.image_id,
            "pinned": client.pinned,
            "entrypoint": {"validate": "gen-header"},
            "compiler": version["compiler"],
            "packages": version["packages"],
            "crafter": "packages/vibe-tools/src/vibe/tools/oracle/genheader_crafted.py (EDITS)",
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "validate": (
                "Cardano.Tools.Headers.validate (Headers.hs:80-112): doValidateKESSignature then "
                "doValidateVRFSignature (Praos.hs:576-671); every sample is labelled NoMutation, "
                "so a rejection prints Invalid NoMutation (show err) (Headers.hs:85)"
            ),
            "sources": dict(HASKELL_SOURCES),
        },
        "source": {
            "file": "tests/conformance/vectors/consensus/gen-header/samples.jsonl.gz",
            "sha256": src["sha256"],
        },
        "file": FILENAME,
        "sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
        "gzip": {
            "level": genheader_vectors.GZIP_LEVEL,
            "mtime": 0,
            "filename": None,
            "sha256": hashlib.sha256(on_disk).hexdigest(),
            "bytes": len(on_disk),
        },
        "fields": FIELDS,
        "coverage": _coverage(rows),
        "regenerate": "python -m vibe.tools.oracle.genheader_crafted --run",
        "check": "python -m vibe.tools.oracle.genheader_crafted --check",
    }


def main(argv: list[str] | None = None) -> int:
    """Command line: ``--run`` or ``--check``."""
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true", help="validate and freeze (pinned image)")
    mode.add_argument("--check", action="store_true", help="rebuild, re-validate, compare")
    p.add_argument("--image", default=ledger.DEFAULT_IMAGE)
    p.add_argument("--out", type=Path, default=OUT_DIR, help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    if args.run:
        try:
            ledger.require_freezable(ledger.image_id(args.image))
        except ledger.LedgerOracleError as e:
            print(f"{e}; nothing is generated", file=sys.stderr)
            return 2
    try:
        client = GenHeader(args.image)
    except ledger.LedgerOracleError as e:
        print(str(e), file=sys.stderr)
        return 2
    crafted = list(crafted_samples())
    fresh = _validate(client, crafted, log=sys.stderr)
    content = _render(fresh)
    if args.check:
        frozen, on_disk, _rows = read_rows(args.out)
        same = frozen == content and on_disk == genheader_vectors.gzip_bytes(content)
        print(
            f"{len(fresh)} crafted samples re-validated; " + ("identical" if same else "DIFFERENT")
        )
        return 0 if same else 1
    ledger.require_freezable(client.image_id)  # the ID that answered
    on_disk = genheader_vectors.gzip_bytes(content)
    meta = _meta(content, on_disk, fresh, client, client.version(), args.image)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / FILENAME).write_bytes(on_disk)
    (args.out / "verdicts.meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(fresh)} verdicts written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
