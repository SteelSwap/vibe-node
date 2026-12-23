"""Cut the preview ``PraosState`` fixtures out of a Haskell ChainDB (plan module m7.3.3).

The fixtures in ``packages/vibe-cardano/tests/fixtures/praos/preview`` (see
the README there) come from a preview Haskell node DB and from
``db-analyser --store-ledger`` runs of cardano-node 11.2.4 over its
ImmutableDB. Usage::

    python -m vibe.tools.oracle.praos_preview_fixtures state <ledger-snapshot-state-file> <out.cbor>
    python -m vibe.tools.oracle.praos_preview_fixtures headers <lo-slot-exclusive> <hi-slot-inclusive> <out.cbor> <chunk>...

``state`` copies the ``PraosState`` bytes out of a LedgerDB snapshot ``state``
file exactly as Haskell wrote them (the current era of the ``HeaderState``'s
chain-dependent-state telescope) and prints the snapshot's ``AnnTip``.
``headers`` copies the original header bytes of every block in the slot range
out of ImmutableDB chunk files (each block is the disk encoding
``[era_tag, [header, ...]]``), as a CBOR sequence.

Only byte slicing happens here; nothing is decoded into vibe types and
nothing is re-encoded.
"""

from __future__ import annotations

import sys
from pathlib import Path

from vibe.cardano.binary.reader import CborReader


def _skip(r: CborReader, n: int) -> None:
    for _ in range(n):
        r.skip_term()


def praos_state_span(data: bytes) -> tuple[int, int, int, int]:
    """``(state_start, state_end, tip_start, tip_end)`` in a snapshot ``state`` file.

    Layout (the 10.x and 11.x nodes): ``encodeVersion 1`` around
    ``ExtLedgerState`` = ``[ledger telescope, HeaderState]`` (10.x) or
    ``[ledger telescope, HeaderState, ...]`` (11.x); ``HeaderState`` =
    ``[WithOrigin AnnTip, chain-dep telescope]``; the telescope's last
    element is ``[bound, WrapChainDepState]``.
    """
    r = CborReader(data)
    if r.decode_list_len() != 2 or r.decode_word() != 1:
        raise ValueError("not a version-1 snapshot state file")
    r.decode_list_len()
    r.skip_term()  # ledger state telescope
    if r.decode_list_len() != 2:
        raise ValueError("HeaderState is not a 2-list")
    t0 = r.offset()
    r.skip_term()
    t1 = r.offset()
    eras = r.decode_list_len()
    _skip(r, eras - 1)
    if r.decode_list_len() != 2:
        raise ValueError("current era is not [bound, state]")
    r.skip_term()  # bound
    s0 = r.offset()
    r.skip_term()
    return s0, r.offset(), t0, t1


def praos_state_slice(data: bytes) -> tuple[bytes, bytes]:
    """``(PraosState bytes, AnnTip bytes)`` of a snapshot ``state`` file."""
    s0, s1, t0, t1 = praos_state_span(data)
    return data[s0:s1], data[t0:t1]


def headers_in_range(chunks: list[Path], lo: int, hi: int) -> list[bytes]:
    out: list[bytes] = []
    for chunk in chunks:
        data = chunk.read_bytes()
        r = CborReader(data)
        while not r.at_end():
            r.decode_list_len()
            r.decode_word()  # era tag
            fields = r.decode_list_len()
            h0 = r.offset()
            r.skip_term()
            header = data[h0 : r.offset()]
            _skip(r, fields - 1)
            hr = CborReader(header)
            hr.decode_list_len()
            hr.decode_list_len()
            hr.decode_word()  # block number
            slot = hr.decode_word()
            if lo < slot <= hi:
                out.append(header)
    return out


def main(argv: list[str]) -> None:
    if argv[0] == "state":
        state, tip = praos_state_slice(Path(argv[1]).read_bytes())
        Path(argv[2]).write_bytes(state)
        print("tip", tip.hex())
    elif argv[0] == "headers":
        hs = headers_in_range([Path(p) for p in argv[4:]], int(argv[1]), int(argv[2]))
        Path(argv[3]).write_bytes(b"".join(hs))
        print(len(hs), "headers")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
