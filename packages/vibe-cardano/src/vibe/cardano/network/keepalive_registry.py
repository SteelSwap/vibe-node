"""The keep-alive registry: per-peer ``PeerGSV`` estimates, and the keep-alive side of the
start-up and shut-down handshake with the peer's block-fetch client.

Haskell: ``Ouroboros.Network.KeepAlive.Registry`` (ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs``, R below), and
the sample update of ``keepAliveClient``
(``ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:79-91``).

=========================  ==========================================
Haskell                    here
=========================  ==========================================
``KeepAliveRegistry``      :class:`KeepAliveRegistry` (R:28-35)
``newKeepAliveRegistry``   :func:`new_keep_alive_registry` (R:37-41)
``bracketKeepAliveClient`` :func:`bracket_keep_alive_client` (R:43-96)
``readPeerGSVs``           :func:`read_peer_gsvs` (R:101-109)
the ``dqCtx`` update       :func:`add_sample` (KeepAlive.hs:79-91)
``ThreadId m``, ``myThreadId``, ``throwTo``   :class:`ThreadHandle`, :func:`my_thread_id`
=========================  ==========================================

The three maps are :class:`vibe.core.stm.TVar` s holding immutable values
(a ``dict`` that is never changed in place, a ``frozenset``), so the
block-fetch decision loop reads them inside its own transactions, as
Haskell's ``readPeerGSVs`` is an ``STM`` action. Every client runs in its own
OS thread, as each Haskell mini-protocol does; the brackets are synchronous.

``throwTo tid AsyncCancelled`` is ``vibe.core.resource_registry.ThreadId.throw_to``
on the thread the handle pins (M7.7.12f core-A; a finished thread gets nothing):
delivered at the target's next bytecode, at once when it waits in an STM
``retry``, but only once a blocking C call returns (see
``docs/specs/gaps/networking.md``, "the fetch-client registry's ``throwTo``
is delayed by a blocking C call in the target thread").

``unregister`` runs under ``uninterruptibleMask_`` in Haskell: its wait for
the fetch client to finish cannot be interrupted. vibe's ``mask`` makes an
STM ``retry`` interruptible (GHC's ``mask``), so the wait is
:func:`_Uninterruptible.atomically`, which holds a throw that arrives. Once
the cleanup is done, :meth:`_Uninterruptible.hand_back` gives it back to the
enclosing mask (the bracket's release), as GHC keeps it pending when
``uninterruptibleMask`` ends inside ``mask`` (m7.8.16c): the bracket raises
it after a successful release, and holds it while the exception that ended
the client propagates (``vibe.core.resource_registry.general_bracket``).

The ``assert`` calls of R are compiled out of the node's build
(``ouroboros-network -asserts``); they are checked here only when
``vibe.cardano.network.blockfetch_client_state.ASSERTIONS`` is on.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network import blockfetch_client_state as _client_state
from vibe.cardano.network.peer_gsv import DEFAULT_GSV, PeerGSV, from_sample
from vibe.core.resource_registry import (
    AsyncCancelled,
    ThreadId,
    _hand_back_to_mask,
    general_bracket,
)
from vibe.core.resource_registry import my_thread_id as _my_thread_id
from vibe.core.stm import BLOCKING, TMVar, Transaction, TVar, atomically, check, read_tmvar

__all__ = [
    "KeepAliveRegistry",
    "ThreadHandle",
    "add_sample",
    "bracket_keep_alive_client",
    "my_thread_id",
    "new_keep_alive_registry",
    "read_peer_gsvs",
]

#: ``payloadSize = 2`` in ``keepAliveClient`` (KeepAlive.hs:61).
_KEEP_ALIVE_PAYLOAD_SIZE = 2


def _assert(cond: bool, what: str) -> None:
    if _client_state.ASSERTIONS and not cond:
        raise AssertionError(what)


# ---------------------------------------------------------------------------
# Threads: ThreadId, myThreadId, throwTo
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ThreadHandle:
    """``ThreadId m``: a registry thread that :meth:`throw` can raise an exception in.

    It carries ``vibe.core.resource_registry.ThreadId``, which pins the
    thread itself, not its OS ident (M7.7.12f core-A, survey row 24): the
    registries read the handle in one transaction and throw after the
    commit, and the target may end in between. CPython would hand its ident
    to a new thread at once; GHC never reuses a ``ThreadId`` and its
    ``throwTo`` to a finished thread does nothing, which is what
    :meth:`throw` does now.

    Haskell: ``ThreadId`` with ``throwTo`` (io-classes ``MonadFork``).
    Tests that must observe a throw put an object with the same ``throw``
    method in a registry instead.
    """

    thread: ThreadId

    @property
    def ident(self) -> int | None:
        """The OS ident while the thread runs (for logs and tests)."""
        return self.thread.ident

    def throw(self, exc: BaseException) -> None:
        """``throwTo tid exc``: a no-op once the thread's body is over. Each throw needs its own instance."""
        self.thread.throw_to(exc)


def my_thread_id() -> ThreadHandle:
    """``myThreadId``: the calling thread, which must be a registry thread.

    Raises ``AssertionError`` in any other thread
    (``vibe.core.resource_registry.my_thread_id``, D2 of M7.7.12f): the
    block-fetch, chain-sync and keep-alive apps that call it run in the
    connection's registry threads (``InitiatorConnection._fork``).
    """
    return ThreadHandle(_my_thread_id())


class _Uninterruptible:
    """``uninterruptibleMask``: blocking transactions a throw does not end.

    Used only inside a masked section (a :func:`general_bracket` release).
    There a throw is deferred and raised by the next STM ``retry``, as GHC's
    ``mask`` allows; :meth:`atomically` catches it, keeps the first one and
    waits again. :meth:`hand_back` ends the section when its work is done:
    it gives the throw back to the enclosing mask, which delivers it at the
    mask's end or holds it while an exception propagates out of the release
    (``vibe.core.resource_registry._hand_back_to_mask``). GHC base: a throw
    held by ``uninterruptibleMask`` stays pending when the section ends inside
    ``mask``; it is not raised inside the release (m7.8.16c: raising it there
    replaced the exception that ended the client, so the mux saw a cancel
    instead of the client's failure, network-mux ``Network/Mux.hs:1036-1047``).
    Outside any mask, ``hand_back`` raises it, the section's end being an
    unmasked point. vibe's asynchronous exceptions are ``SystemExit``
    subclasses (``vibe.core.resource_registry``), so that is what is held;
    the transactions passed in raise nothing else.
    """

    __slots__ = ("held",)

    def __init__(self) -> None:
        self.held: BaseException | None = None

    def atomically[A](self, stm: Callable[[Transaction], A]) -> A:
        while True:
            try:
                return atomically(stm, max_retries=BLOCKING)
            except SystemExit as exc:
                if self.held is None:
                    self.held = exc

    def hand_back(self) -> None:
        """End the section: the held throw goes back to the enclosing mask (or is raised unmasked)."""
        exc = self.held
        if exc is not None:
            self.held = None
            try:
                _hand_back_to_mask(exc)
            finally:
                exc = None  # no frame cycle (see vibe.core.resource_registry._take_deferred)


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeepAliveRegistry:
    """``data KeepAliveRegistry peer m`` (R:28-35).

    Attributes:
        dq_registry: ``dqRegistry``: ``TVar`` of ``dict[peer, PeerGSV]``, one
            entry per peer with a running keep-alive client.
        keep_registry: ``keepRegistry``: ``TVar`` of ``dict[peer,
            (ThreadHandle, TMVar)]``, one entry per peer with a running
            block-fetch client: its thread and the ``TMVar`` it fills when it
            has gone.
        dying_registry: ``dyingRegistry``: ``TVar`` of ``frozenset[peer]``,
            the peers whose keep-alive client is stopping their fetch client.
    """

    dq_registry: TVar
    keep_registry: TVar
    dying_registry: TVar


def new_keep_alive_registry() -> KeepAliveRegistry:
    """``newKeepAliveRegistry`` (R:37-41): three empty variables."""
    return KeepAliveRegistry(
        dq_registry=TVar({}), keep_registry=TVar({}), dying_registry=TVar(frozenset())
    )


def _without(m: dict[Any, Any], peer: Hashable) -> dict[Any, Any]:
    """``Map.delete peer m`` (a no-op for a missing peer)."""
    return {p: v for p, v in m.items() if p != peer}


def bracket_keep_alive_client[A](
    registry: KeepAliveRegistry,
    peer: Hashable,
    action: Callable[[TVar], A],
) -> A:
    """Run a keep-alive client for ``peer``: register its ``PeerGSV``, run, unregister.

    ``register`` waits until the peer has no entry (the previous client's
    cleanup), then inserts ``defaultGSV``. ``action`` gets ``dqRegistry``, the
    ``TVar`` the client updates with :func:`add_sample`. ``unregister`` runs
    whatever ends ``action``, masked: with no fetch client for the peer it
    deletes the entry; otherwise it marks the peer dying (so no new fetch
    client starts), throws ``AsyncCancelled`` to the fetch client, waits for
    it to finish (uninterruptibly), then deletes the entry and the dying mark.

    Haskell: ``bracketKeepAliveClient`` (R:43-96), a ``bracket_``.
    """
    dq_registry = registry.dq_registry
    keep_registry = registry.keep_registry
    dying_registry = registry.dying_registry

    def register_stm(tx: Transaction) -> None:
        dr = tx.read(dq_registry)
        check(peer not in dr)
        _assert(peer not in dr, "bracketKeepAliveClient: peer registered")
        tx.write(dq_registry, {**dr, peer: DEFAULT_GSV})

    def register() -> None:
        atomically(register_stm, max_retries=BLOCKING)

    def lookup_stm(tx: Transaction) -> tuple[Any, TMVar] | None:
        rc = tx.read(keep_registry).get(peer)
        if rc is None:
            # The fetch client is already gone: remove the PeerGSV directly.
            m = tx.read(dq_registry)
            _assert(peer in m, "bracketKeepAliveClient: peer not registered")
            tx.write(dq_registry, _without(m, peer))
            return None
        # Keep a new fetch client from starting while the old one is killed.
        s = tx.read(dying_registry)
        _assert(peer not in s, "bracketKeepAliveClient: peer already dying")
        tx.write(dying_registry, s | {peer})
        return rc  # type: ignore[no-any-return]

    def unregister(_resource: None, _exit_case: object) -> None:
        # uninterruptibleMask_ (R:67): general_bracket's release is masked.
        rc = atomically(lookup_stm, max_retries=BLOCKING)
        if rc is None:
            return
        tid, done_var = rc
        tid.throw(AsyncCancelled())  # cancel the fetch client

        def finish(tx: Transaction) -> None:
            read_tmvar(tx, done_var)  # wait for the fetch client to exit
            m = tx.read(dq_registry)
            _assert(peer in m, "bracketKeepAliveClient: peer not registered")
            tx.write(dq_registry, _without(m, peer))
            s = tx.read(dying_registry)
            _assert(peer in s, "bracketKeepAliveClient: peer not dying")
            tx.write(dying_registry, s - {peer})

        waits = _Uninterruptible()
        waits.atomically(finish)
        waits.hand_back()

    result, _ = general_bracket(register, unregister, lambda _r: action(dq_registry))
    return result


def read_peer_gsvs(tx: Transaction, registry: KeepAliveRegistry) -> dict[Any, PeerGSV]:
    """``readPeerGSVs`` (R:101-109): the GSVs of the peers that have a fetch client.

    ``Map.intersection dqRegistry keepRegistry``: only the currently hot peers.
    """
    dr = tx.read(registry.dq_registry)
    kr = tx.read(registry.keep_registry)
    return {p: g for p, g in dr.items() if p in kr}


def add_sample(
    tx: Transaction, dq_registry: TVar, peer: Hashable, start: int, end: int
) -> PeerGSV:
    """Fold one keep-alive round trip into the peer's entry; return the new entry.

    ``start``/``end`` are monotonic times in picoseconds. An entry whose
    sample time is ``Time 0`` (``defaultGSV``, and also a first sample that
    started at time 0) is replaced; otherwise the result is ``sample <> old``.

    Haskell: the ``atomically`` block of ``keepAliveClient``'s ``go``
    (KeepAlive.hs:79-91), ``M.updateLookupWithKey`` then ``fromJust``.

    Raises:
        KeyError: the peer is not registered (Haskell's ``assert`` is compiled
            out and ``fromJust Nothing`` fails).
    """
    m = tx.read(dq_registry)
    old = m[peer]
    sample = from_sample(start, end, _KEEP_ALIVE_PAYLOAD_SIZE)
    new = sample if old.sample_time == 0 else sample.combine(old)
    tx.write(dq_registry, {**m, peer: new})
    return new
