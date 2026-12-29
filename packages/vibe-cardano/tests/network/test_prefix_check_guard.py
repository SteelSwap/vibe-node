"""Every mini-protocol peer decodes head by head, as Haskell's driver does (M7.8.11c).

Haskell's drivers feed each chunk to the codec's incremental ``cborg`` decoder
until it is done or fails (``runDecoderWithLimit``, ouroboros-network
``framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331``;
``runDecoderWithChannel``, ``Driver/Simple.hs:322-336``). A wrong token fails
at once; a decode that reads past an item's end (``decodeListLen`` then
``decodeWord`` after ``80``, cborg ``Codec/CBOR/Decoding.hs:701``) waits for
more. vibe gets the same answers only where the peer's
:class:`~vibe.core.protocols.runner.ChannelReader` runs the codec's
``prefix_check``. Without one, the reader frames a whole CBOR item first and
answers both cases the other way round: the N1 battery found the LocalTxMonitor
peer doing exactly that against cardano-node 11.2.4 (the replay in
``node_to_client/test_n2c_bad_prefix_replay.py``).

So this guard holds every peer to it:

* every ``ChannelReader(...)`` in the packages' sources passes ``prefix_check=``
  (``ProtocolRunner`` builds its reader with ``getattr(codec, "prefix_check")``);
* every message codec of ``vibe.cardano.network`` (a ``*Codec`` class with a
  ``decode``) has a ``prefix_check``, so the runner finds one; the one exception
  is recorded below with why, and must stay unused by the node.

The handshake is not a ``ChannelReader`` peer: it runs its own token decoder over
everything received (``decode_handshake_message``) and answers ``end of input``
with ``NeedMoreInput``, so it fails on a wrong token and waits past an item's end
by construction.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
SOURCES = sorted(ROOT.glob("packages/*/src"))
NETWORK = ROOT / "packages/vibe-cardano/src/vibe/cardano/network"
CARDANO_SRC = ROOT / "packages/vibe-cardano/src"

#: Message codecs with no ``prefix_check``, each with why it may not have one.
NO_PREFIX_CHECK = {
    "vibe.cardano.network.local_chainsync_protocol.LocalChainSyncCodec": (
        "the pre-M7 local chain-sync, with no node user since M7.6.9d serves "
        "mini-protocol 5 with codec_chain_sync's ChainSyncCodec (which has the "
        "check); m7.8.14c deletes the module"
    ),
}


def reader_calls_without_prefix_check(source: str) -> list[int]:
    """The lines of ``ChannelReader(...)`` calls in ``source`` with no ``prefix_check=``."""
    out = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if name != "ChannelReader":
            continue
        kw = {k.arg: k.value for k in node.keywords}
        check = kw.get("prefix_check")
        if check is None or (isinstance(check, ast.Constant) and check.value is None):
            out.append(node.lineno)
    return out


def message_codecs() -> list[tuple[str, type]]:
    """Every ``*Codec`` class defined in ``vibe.cardano.network`` that has a ``decode``."""
    out = []
    for path in sorted(NETWORK.rglob("*.py")):
        tree = ast.parse(path.read_text())
        mod = ".".join(path.relative_to(CARDANO_SRC).with_suffix("").parts)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name.endswith("Codec"):
                cls = getattr(importlib.import_module(mod), node.name)
                if callable(getattr(cls, "decode", None)):
                    out.append((f"{mod}.{node.name}", cls))
    return out


def test_the_scanner_flags_a_reader_without_the_check() -> None:
    """Control: the LocalTxMonitor peer's old line is flagged, the fixed one is not."""
    assert reader_calls_without_prefix_check("r = ChannelReader(channel)\n") == [1]
    assert reader_calls_without_prefix_check("r = rn.ChannelReader(c, prefix_check=None)\n") == [1]
    assert reader_calls_without_prefix_check("r = ChannelReader(c, size_limits=s)\n") == [1]
    fixed = "r = ChannelReader(channel, prefix_check=codec.prefix_check)\n"
    assert reader_calls_without_prefix_check(fixed) == []


def test_every_channel_reader_runs_the_codec_s_prefix_check() -> None:
    missing = [
        f"{path.relative_to(ROOT)}:{line}"
        for src in SOURCES
        for path in sorted(src.rglob("*.py"))
        for line in reader_calls_without_prefix_check(path.read_text())
    ]
    assert not missing, f"ChannelReader without prefix_check: {missing}"


def test_every_message_codec_has_a_prefix_check() -> None:
    codecs = message_codecs()
    assert len(codecs) >= 12, [n for n, _ in codecs]  # the scan found the network codecs
    missing = [n for n, cls in codecs if not callable(getattr(cls, "prefix_check", None))]
    assert sorted(missing) == sorted(NO_PREFIX_CHECK), (
        "a message codec with no prefix_check: add the check, or record why in "
        f"NO_PREFIX_CHECK: {sorted(set(missing) - set(NO_PREFIX_CHECK))}; stale entries: "
        f"{sorted(set(NO_PREFIX_CHECK) - set(missing))}"
    )


@pytest.mark.parametrize("qualname", sorted(NO_PREFIX_CHECK))
def test_a_codec_without_the_check_has_no_user_in_the_sources(qualname: str) -> None:
    """An excepted codec's module is imported by no source module, so no running peer uses it."""
    module = qualname.rsplit(".", 1)[0]
    users = [
        str(path.relative_to(ROOT))
        for src in SOURCES
        for path in sorted(src.rglob("*.py"))
        if module in path.read_text()
        and path.relative_to(src).with_suffix("").parts != tuple(module.split("."))
    ]
    assert not users, f"{module} is used by {users}: it needs a prefix_check"
