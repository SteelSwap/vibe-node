"""Haskell's ``Show`` of the ImmutableDB validation trace, for comparing vibe's
``open_db`` events with ``db-analyser --verbose``'s ``TraceImmutableDBEvent``
lines (shared by the preprod Byron replay, ``test_byron_chunks.py``, and the
M7.0.11c devnet live-chain replay, ``test_conway_live_chunks.py``).

Haskell: ``Show (TraceEvent blk)``, ImmutableDB/Impl/Types.hs:112-142, and
``Show (Tip blk)``, ImmutableDB/API.hs:276-281.
"""

from __future__ import annotations

import re

from vibe.cardano.network.block import BlockHash, ChainHash
from vibe.cardano.storage.immutable_db import types as t
from vibe.cardano.storage.immutable_db.api import Tip


def _show_hash(h: ChainHash) -> str:
    """``Show (ChainHash blk)`` with a hex ``HeaderHash``."""
    return f"(BlockHash {h.hash.hex()})" if isinstance(h, BlockHash) else "GenesisHash"


def _show_chunk_error(err: object) -> str:
    """``Show ChunkFileError``; a read error's payload is left out."""
    if isinstance(err, t.ChunkErrRead):
        return "(ChunkErrRead _)"
    if isinstance(err, t.ChunkErrHashMismatch):
        return f"(ChunkErrHashMismatch {err.prev_block_hash.hex()} {_show_hash(err.prev_hash)})"
    raise AssertionError(f"db-analyser's const True never gives {err!r}")


def _show_tip(tip: Tip) -> str:
    """``Show (Tip blk)`` (ImmutableDB/API.hs:276-281)."""
    ebb = "IsEBB" if tip.is_ebb else "IsNotEBB"
    return (
        f"(Tip {{tipSlotNo = SlotNo {tip.slot_no}, tipIsEBB = {ebb}, "
        f"tipBlockNo = BlockNo {tip.block_no}, tipHash = {tip.hash.hex()}}})"
    )


def show_event(ev: object) -> str | None:
    """Haskell's ``Show (TraceEvent blk)`` (ImmutableDB/Impl/Types.hs:112-142)
    for the validation events; ``None`` for the cache's.
    """
    match ev:
        case t.ChunkValidationEvent(event=inner):
            match inner:
                case t.StartedValidatingChunk(chunk=c, validate_to=to):
                    body = f"StartedValidatingChunk {c} {to}"
                case t.ValidatedChunk(chunk=c, validate_to=to):
                    body = f"ValidatedChunk {c} {to}"
                case t.InvalidChunkFile(chunk=c, error=err):
                    body = f"InvalidChunkFile {c} {_show_chunk_error(err)}"
                case _:
                    body = f"{type(inner).__name__} {inner.chunk}"  # type: ignore[attr-defined]
            return f"(ChunkValidationEvent ({body}))"
        case t.ChunkFileDoesntFit(expected=e, actual=a):
            return f"(ChunkFileDoesntFit {_show_hash(e)} {_show_hash(a)})"
        case t.NoValidLastLocation():
            return "NoValidLastLocation"
        case t.ValidatedLastLocation(chunk=c, tip=tip):
            assert isinstance(tip, Tip)
            return f"(ValidatedLastLocation {c} {_show_tip(tip)})"
    return None


_READ_PAYLOAD = re.compile(r"\(ChunkErrRead \(ReadFailed .*\)\)\)\)$")


def haskell_validation_events(events: list[str]) -> list[str]:
    """db-analyser's events up to the last location (dropping ``DBClosed``
    and later), with a read error's payload left out as in :func:`show_event`.
    """
    out: list[str] = []
    for e in events:
        out.append(_READ_PAYLOAD.sub("(ChunkErrRead _)))", e))
        if e == "NoValidLastLocation" or e.startswith("(ValidatedLastLocation "):
            break
    return out
