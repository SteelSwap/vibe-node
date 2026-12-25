"""Shared by the chain-sync and block-fetch server replays (m7.7.7b, m7.7.7c).

The vectors (``tests/conformance/vectors/network/n2n-servers/``) are what
Haskell's servers sent, script by script, when ``immdb-server`` served the
committed fixture ImmutableDB (``immutable/``), recorded by
``tests/conformance/network_oracle/capture_n2n_servers.py`` in the
``n2n-server-traces`` image (infra/ledger-oracle/README.md, "N2N server
traces"). ``traces.meta.json`` pins the image, the linked package versions,
the Haskell sources (SHA-256, checked here against ``vendor/``), the
configuration and the fixture.

vibe replays each script over the same fixture: the M7.2 ImmutableDB opened
on a copy, an empty VolatileDB, and the ChainDB's follower and iterator
environments (``ChainDB.Impl.Follower``, ``ChainDB.Impl.Iterator``) with the
current chain empty and anchored at the ImmutableDB tip, which is what a
ChainDB holding only immutable blocks has (``getCurrentChain``, ChainDB
API.hs:207-240). ``immdb-server`` runs the same server functions
(``chainSyncServerForFollower``, ``blockFetchServer'``) over an ImmutableDB
follower and ``ImmutableDB.stream``; on this chain both answer every script
the same, because the scripts stop before the tip (where the ImmutableDB
follower throws ``ReachedImmutableTip`` and a ChainDB follower waits).

Each connection's end is one of ``running`` (the server waits for the next
message), ``ended`` (the server returned) and ``failed`` (it threw).
``immdb-server`` stops the whole mux when any mini-protocol ends
(``simpleMuxCallback``, ouroboros-network framework ``Socket.hs:558-561``) and
never closes the socket (``Server/Simple.hs:129-155``); the capture told the
three apart with a keep-alive probe and the server's
``ConnectionHandlerException`` trace.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv, new_follower
from vibe.cardano.storage.chain_db.iterator_impl import IteratorEnv, new_iterator
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import get_tip_anchor
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS

ROOT = Path(__file__).resolve().parents[3]
VECTORS = ROOT / "tests/conformance/vectors/network/n2n-servers"
FIXTURE = VECTORS / "immutable"
TRACES = VECTORS / "traces.json"
META = VECTORS / "traces.meta.json"
CONFIG = (
    ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/test/tools-test/disk/config"
)

#: ``k`` of the tools-test configuration (byron-genesis.json ``protocolConsts.k``).
K = 2160


def load() -> dict[str, Any]:
    if not TRACES.exists():
        pytest.skip("no recorded Haskell server vectors: run n2n-server-traces/capture.sh")
    return json.loads(TRACES.read_text())


def meta() -> dict[str, Any]:
    return json.loads(META.read_text())


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def results(protocol: int) -> list[dict[str, Any]]:
    return [r for r in load()["results"] if r["protocol"] == protocol]


class _NoUnnest:
    def __call__(self, hdr: object) -> tuple[object, bytes]:
        raise AssertionError("the fixture's current chain holds no headers")


class FixtureChainDb:
    """The ChainDB a node with only the fixture's blocks has: everything immutable.

    ``empty=True`` is a ChainDB on an empty directory (``immdb-server`` over
    an empty database).
    """

    def __init__(self, directory: Path, *, empty: bool = False) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        if not empty:
            for f in FIXTURE.iterdir():
                shutil.copy(f, directory / f.name)
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=io_has_fs(MountPoint(str(directory))),
                chunk_info=cardano_chunk_info(K),
                codec_config=CardanoImmutableCodec(),
                check_integrity=lambda _b: True,
                spawn=None,
            )
        )
        self.vol = open_volatile_db(
            VolatileDbArgs(
                check_integrity=lambda _b: True,
                codec=CardanoVolatileCodec(),
                has_fs=SimHasFS(),
                max_blocks_per_file=mk_blocks_per_file(1000),
            )
        )
        self.env: FollowerEnv[Any, Any] = FollowerEnv(
            self.imm,
            self.vol,
            unnest=_NoUnnest(),
            chain=AnchoredFragment.empty(get_tip_anchor(self.imm)),
        )
        self.it_env: IteratorEnv[Any] = IteratorEnv(self.imm, self.vol)

    def get_current_chain(self) -> AnchoredFragment[Any]:
        return self.env.chain

    async def new_follower(self, registry: Any, chain_type: Any, component: Any) -> Any:
        return await new_follower(self.env, lambda: self.env, registry, chain_type, component)

    async def stream(self, registry: Any, component: Any, from_: Any, to: Any) -> Any:
        return await new_iterator(self.it_env, lambda: self.it_env, registry, component, from_, to)


class ScriptChannel:
    """A mini-protocol channel that delivers a script's client messages one by one.

    ``sent[i]`` collects what the server sent after the ``i``-th client
    message. After the last one, ``recv`` waits for ever and sets ``waiting``.
    """

    def __init__(self, messages: list[bytes]) -> None:
        self._messages = list(messages)
        self.sent: list[list[bytes]] = []
        self.waiting = asyncio.Event()

    async def send(self, data: bytes) -> None:
        self.sent[-1].append(bytes(data))

    async def recv(self) -> bytes | None:
        if not self._messages:
            self.waiting.set()
            await asyncio.Event().wait()
        self.sent.append([])
        return self._messages.pop(0)


@dataclass
class Replay:
    """What vibe's server did with one script."""

    outcome: str  # running | ended | failed
    sent: list[list[bytes]]
    error: BaseException | None


async def replay(
    serve: Callable[[ScriptChannel], Awaitable[None]], messages: list[bytes]
) -> Replay:
    """Run ``serve`` on a channel fed ``messages``; classify how it ended."""
    ch = ScriptChannel(messages)
    task = asyncio.ensure_future(serve(ch))
    waiter = asyncio.ensure_future(ch.waiting.wait())
    done, _ = await asyncio.wait({task, waiter}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    if task in done:
        waiter.cancel()
        exc = task.exception()
        return Replay("failed" if exc else "ended", ch.sent, exc)
    assert waiter in done, "the server neither finished nor waited for input"
    await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return Replay("running", ch.sent, None)
