"""The block-fetch client registry: the decision loop's view of every peer's fetch client,
and the start-up and shut-down handshake between each peer's chain-sync and block-fetch clients.

Haskell: ``Ouroboros.Network.BlockFetch.ClientRegistry`` (ouroboros-network
f4bf3dd0, ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientRegistry.hs``,
CR below).

==============================  ==============================================
Haskell                         here
==============================  ==============================================
``FetchClientRegistry``         :class:`FetchClientRegistry` (CR:49-60)
``newFetchClientRegistry``      :func:`new_fetch_client_registry` (CR:63-67)
``bracketFetchClient``          :func:`bracket_fetch_client` (CR:75-207)
``bracketSyncWithFetchClient``  :func:`bracket_sync_with_fetch_client` (CR:217-257)
``setFetchClientContext``       :func:`set_fetch_client_context` (CR:259-267)
``readFetchClientsStatus``      :func:`read_fetch_clients_status` (CR:272-276)
``readFetchClientsStateVars``   :func:`read_fetch_clients_state_vars` (CR:281-284)
``deactivateTimeout``           :data:`DEACTIVATE_TIMEOUT` (ouroboros-network
                                ``ouroboros-network/lib/Ouroboros/Network/
                                Diffusion/Policies.hs:31-32``)
==============================  ==============================================

The order the handshake guarantees: a peer's fetch client is registered (and
so visible to the decision loop) before its chain-sync client runs, and the
chain-sync client stops before the fetch client is unregistered, however
either ends. A peer whose candidate chain the decision sees therefore always
has a fetch client status.

Every bracket runs synchronously in its client's own OS thread (each Haskell
mini-protocol is a thread; VNODE-701): ``myThreadId`` and ``throwTo`` are
:func:`vibe.cardano.network.keepalive_registry.my_thread_id` and
:class:`~vibe.cardano.network.keepalive_registry.ThreadHandle`. The waits are
blocking transactions (:data:`vibe.core.stm.BLOCKING`); the brackets are
:func:`vibe.core.resource_registry.general_bracket` (``generalBracket``,
``bracket_``), so register and unregister run masked, their waits are
interruptible as in GHC, and the ``uninterruptibleMask`` sections of
``unregister`` hold a throw until their cleanup is done, then hand it back to
the release's mask (m7.8.16c): a fetch client that failed with ``e`` and is
cancelled while it cleans up still ends with ``e``, as network-mux expects of
``bracketFetchClient`` (``network-mux/src/Network/Mux.hs:1036-1047``).

The two timeouts are parameters with Haskell's values as defaults, so tests
can scale time: ``deactivateTimeout`` (300 s) after a normal exit, the local
``onExceptionTimeout`` (1 s, CR:89-90) after an exception.

The ``assert`` calls of CR are compiled out of the node's build; they are
checked here only when ``blockfetch_client_state.ASSERTIONS`` is on.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network import blockfetch_client_state as _client_state
from vibe.cardano.network.blockfetch_client_state import (
    PEER_FETCH_STATUS_SHUTDOWN,
    FetchClientContext,
    FetchClientPolicy,
    FetchClientStateVars,
    IsIdle,
    PeerFetchStatus,
    PeerFetchStatusReady,
    TraceLabelPeer,
    new_fetch_client_state_vars,
)
from vibe.cardano.network.keepalive_registry import (
    KeepAliveRegistry,
    _Uninterruptible,
    _without,
    my_thread_id,
)
from vibe.core.resource_registry import AsyncCancelled, ExitCaseSuccess, general_bracket
from vibe.core.stm import (
    BLOCKING,
    RetryTransaction,
    TMVar,
    Transaction,
    TVar,
    atomically,
    check,
    is_empty_tmvar,
    put_tmvar,
    read_tmvar,
)
from vibe.core.timer import timeout

__all__ = [
    "DEACTIVATE_TIMEOUT",
    "ON_EXCEPTION_TIMEOUT",
    "FetchClientRegistry",
    "bracket_fetch_client",
    "bracket_sync_with_fetch_client",
    "new_fetch_client_registry",
    "read_fetch_clients_state_vars",
    "read_fetch_clients_status",
    "set_fetch_client_context",
]

#: ``deactivateTimeout = 300`` seconds (Diffusion/Policies.hs:31-32): how long a
#: fetch client that ended normally waits for its chain-sync client to stop.
DEACTIVATE_TIMEOUT: float = 300.0

#: ``onExceptionTimeout = 1`` second (CR:89-90): the same wait after an exception.
ON_EXCEPTION_TIMEOUT: float = 1.0


def _assert(cond: bool, what: str) -> None:
    if _client_state.ASSERTIONS and not cond:
        raise AssertionError(what)


@dataclass(frozen=True, slots=True)
class FetchClientRegistry:
    """``data FetchClientRegistry peer header block matchedBlock m`` (CR:49-60).

    Attributes:
        ctx_var: ``ctxVar``: a ``TMVar`` of ``(tracer, mk_policy)``, filled
            once by :func:`set_fetch_client_context`. The tracer takes
            :class:`~vibe.cardano.network.blockfetch_client_state.TraceLabelPeer`
            events; ``mk_policy(tx)`` is an STM action returning a
            :class:`~vibe.cardano.network.blockfetch_client_state.FetchClientPolicy`.
        fetch_registry: ``fetchRegistry``: ``TVar`` of ``dict[peer,
            FetchClientStateVars]``.
        sync_registry: ``syncRegistry``: ``TVar`` of ``dict[peer,
            (ThreadHandle, done TMVar, start TMVar)]``.
    """

    ctx_var: TMVar
    fetch_registry: TVar
    sync_registry: TVar


def new_fetch_client_registry() -> FetchClientRegistry:
    """``newFetchClientRegistry`` (CR:63-67): an empty ``TMVar`` and two empty maps."""
    return FetchClientRegistry(ctx_var=TMVar(), fetch_registry=TVar({}), sync_registry=TVar({}))


def _labelled(tracer: Callable[[Any], None], peer: Hashable) -> Callable[[Any], None]:
    """``contramap (TraceLabelPeer peer) tracer``."""

    def trace(event: Any) -> None:
        tracer(TraceLabelPeer(peer, event))

    return trace


def bracket_fetch_client[A](
    registry: FetchClientRegistry,
    keep_alive_registry: KeepAliveRegistry,
    version: object,
    peer: Hashable,
    action: Callable[[FetchClientContext[Any, Any, Any]], A],
    *,
    deactivate_timeout: float = DEACTIVATE_TIMEOUT,
    on_exception_timeout: float = ON_EXCEPTION_TIMEOUT,
) -> A:
    """Run a block-fetch client for ``peer``: register it, wait for its chain-sync client, run.

    ``register``, in one blocking transaction and in Haskell's order: wait
    until no older fetch client of the peer is registered, until the peer is
    not dying, until :func:`set_fetch_client_context` has run, and until the
    peer's keep-alive client is registered; then add this thread to the
    keep-alive registry, build the policy (``mk_policy``), and register fresh
    state variables. A second transaction waits for the peer's chain-sync
    client (:func:`bracket_sync_with_fetch_client`), starts it, and sets the
    status ``Ready <empty> IsIdle``; if that wait is interrupted, the
    registration is undone. ``action`` then runs with the context (the
    tracer labelled with the peer).

    ``unregister``, masked, whatever ends ``action``: set the status
    ``Shutdown``. If the keep-alive client is stopping the peer (dying), kill
    the chain-sync client at once. Otherwise wait up to
    ``deactivate_timeout`` (normal exit) or ``on_exception_timeout``
    (exception) for it to stop; kill it on timeout, or when the wait is
    interrupted. Once it has stopped, unregister and tell the keep-alive
    client (``ksVar``). ``version`` is unused, as in Haskell.

    Haskell: ``bracketFetchClient`` (CR:75-207), a ``generalBracket``.
    """
    del version
    ctx_var = registry.ctx_var
    fetch_registry = registry.fetch_registry
    sync_registry = registry.sync_registry
    keep_registry = keep_alive_registry.keep_registry
    dq_registry = keep_alive_registry.dq_registry
    dying_registry = keep_alive_registry.dying_registry
    ks_var = TMVar()

    def register() -> tuple[FetchClientContext[Any, Any, Any], tuple[Any, TMVar]]:
        tid = my_thread_id()

        def register_stm(tx: Transaction) -> FetchClientContext[Any, Any, Any]:
            # Wait for any older fetch client of this peer to finish its cleanup.
            fr = tx.read(fetch_registry)
            check(peer not in fr)
            # Do not start while the keep-alive client is dying.
            check(peer not in tx.read(dying_registry))
            # Blocks until setFetchClientContext is called.
            tracer, mk_policy = read_tmvar(tx, ctx_var)
            # Wait for, then register with, the keep-alive client.
            check(peer in tx.read(dq_registry))
            kr = tx.read(keep_registry)
            _assert(peer not in kr, "bracketFetchClient: peer in keepRegistry")
            tx.write(keep_registry, {**kr, peer: (tid, ks_var)})
            # The policy for this peer's negotiated version.
            policy: FetchClientPolicy[Any, Any, Any] = mk_policy(tx)
            state_vars = new_fetch_client_state_vars()
            _assert(peer not in fr, "bracketFetchClient: peer in fetchRegistry")
            tx.write(fetch_registry, {**fr, peer: state_vars})
            return FetchClientContext(
                policy=policy, state_vars=state_vars, tracer=_labelled(tracer, peer)
            )

        ctx = atomically(register_stm, max_retries=BLOCKING)

        # Now wait for the sync client to start up.
        def start_sync_stm(
            tx: Transaction,
        ) -> tuple[FetchClientContext[Any, Any, Any], tuple[Any, TMVar]]:
            entry = tx.read(sync_registry).get(peer)
            if entry is None:
                raise RetryTransaction
            c_tid, done_var, start_var = entry
            put_tmvar(tx, start_var, ())
            tx.write(ctx.state_vars.status_var, PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE))
            return ctx, (c_tid, done_var)

        def killed_before_sync_stm(tx: Transaction) -> None:
            # We were killed before the sync client started: clean up.
            tx.write(ctx.state_vars.status_var, PEER_FETCH_STATUS_SHUTDOWN)
            put_tmvar(tx, ks_var, ())
            kr = tx.read(keep_registry)
            _assert(peer in kr, "bracketFetchClient: peer not in keepRegistry")
            tx.write(keep_registry, _without(kr, peer))
            fr = tx.read(fetch_registry)
            _assert(peer in fr, "bracketFetchClient: peer not in fetchRegistry")
            tx.write(fetch_registry, _without(fr, peer))

        try:
            return atomically(start_sync_stm, max_retries=BLOCKING)
        except BaseException:
            atomically(killed_before_sync_stm, max_retries=BLOCKING)
            raise

    def cleanup(tx: Transaction) -> None:
        fr = tx.read(fetch_registry)
        _assert(peer in fr, "bracketFetchClient: peer not in fetchRegistry")
        tx.write(fetch_registry, _without(fr, peer))
        # Signal to keep-alive that we are going away.
        put_tmvar(tx, ks_var, ())
        kr = tx.read(keep_registry)
        _assert(peer in kr, "bracketFetchClient: peer not in keepRegistry")
        tx.write(keep_registry, _without(kr, peer))

    def unregister(
        resource: tuple[FetchClientContext[Any, Any, Any], tuple[Any, TMVar]],
        exit_case: object,
    ) -> None:
        # uninterruptibleMask (CR:161): general_bracket's release is masked,
        # and the waits marked uninterruptible below hold a throw.
        ctx, (tid, done_var) = resource
        state_vars = ctx.state_vars
        timeout_limit = (
            deactivate_timeout if isinstance(exit_case, ExitCaseSuccess) else on_exception_timeout
        )
        waits = _Uninterruptible()

        def wait_done_then_cleanup(tx: Transaction) -> None:
            read_tmvar(tx, done_var)
            cleanup(tx)

        def signal_shutdown(tx: Transaction) -> bool:
            tx.write(state_vars.status_var, PEER_FETCH_STATUS_SHUTDOWN)
            return peer in tx.read(dying_registry)

        # Signal we are shutting down.
        die_fast = atomically(signal_shutdown, max_retries=BLOCKING)
        if die_fast:
            # keep-alive is dying: no need to let chain-sync exit cleanly.
            tid.throw(AsyncCancelled())
            waits.atomically(wait_done_then_cleanup)
            waits.hand_back()
            return

        def read_done(tx: Transaction) -> bool:
            read_tmvar(tx, done_var)
            return True

        # Give the sync client a chance to exit cleanly before killing it.
        # ``unmask $ timeout ...``: this wait is interruptible.
        try:
            res = timeout(timeout_limit, read_done)
        except BaseException:
            # No time to wait, die die die! (uninterruptibleMask_)
            tid.throw(AsyncCancelled())
            waits.atomically(wait_done_then_cleanup)
            # ``onException`` rethrows what interrupted the wait (CR:186-191);
            # a throw held meanwhile stays pending under the outer mask.
            waits.hand_back()
            raise
        if res is None:
            tid.throw(AsyncCancelled())
            waits.atomically(wait_done_then_cleanup)
        else:
            atomically(cleanup, max_retries=BLOCKING)
        waits.hand_back()

    result, _ = general_bracket(register, unregister, lambda r: action(r[0]))
    return result


def bracket_sync_with_fetch_client[A](
    registry: FetchClientRegistry, peer: Hashable, action: Callable[[], A]
) -> A:
    """Run ``peer``'s chain-sync client inside the handshake with its fetch client.

    ``register``: wait until no older chain-sync client of the peer is
    registered, register this thread with fresh ``done``/``start``
    ``TMVar`` s, then wait until the fetch client starts us (``start``); if
    that wait is interrupted, unregister. ``unregister``, however ``action``
    ends: fill ``done`` and leave the registry.

    Use it outside the chain-sync client's own registration. Haskell:
    ``bracketSyncWithFetchClient`` (CR:217-257), a ``bracket_``.
    """
    sync_registry = registry.sync_registry
    done_var = TMVar()
    start_var = TMVar()

    def unregister_stm(tx: Transaction) -> None:
        put_tmvar(tx, done_var, ())
        m = tx.read(sync_registry)
        _assert(peer in m, "bracketSyncWithFetchClient: peer not in syncRegistry")
        tx.write(sync_registry, _without(m, peer))

    def unregister() -> None:
        atomically(unregister_stm, max_retries=BLOCKING)

    def register() -> None:
        tid = my_thread_id()

        def register_stm(tx: Transaction) -> None:
            # Wait for any older chain-sync client of this peer to finish cleanup.
            sr = tx.read(sync_registry)
            check(peer not in sr)
            tx.write(sync_registry, {**sr, peer: (tid, done_var, start_var)})

        atomically(register_stm, max_retries=BLOCKING)
        # Then wait for fetch to notice us.
        try:
            atomically(lambda tx: read_tmvar(tx, start_var), max_retries=BLOCKING)
        except BaseException:
            unregister()
            raise

    result, _ = general_bracket(register, lambda _r, _e: unregister(), lambda _r: action())
    return result


def set_fetch_client_context(
    registry: FetchClientRegistry,
    tracer: Callable[[TraceLabelPeer[Any, Any]], None],
    mk_policy: Callable[[Transaction], FetchClientPolicy[Any, Any, Any]],
) -> None:
    """Hand the registry the client tracer and the policy factory; every fetch client waits for it.

    Haskell: ``setFetchClientContext`` (CR:259-267), ``tryPutTMVar``.

    Raises:
        RuntimeError: on a second call (Haskell's ``error``).
    """

    def stm(tx: Transaction) -> bool:
        # tryPutTMVar
        if is_empty_tmvar(tx, registry.ctx_var):
            put_tmvar(tx, registry.ctx_var, (tracer, mk_policy))
            return True
        return False

    if not atomically(stm, max_retries=BLOCKING):
        raise RuntimeError("setFetchClientContext: called more than once")


def read_fetch_clients_status(
    tx: Transaction, registry: FetchClientRegistry
) -> dict[Any, PeerFetchStatus]:
    """``readFetchClientsStatus`` (CR:272-276): every registered client's status."""
    return {p: tx.read(v.status_var) for p, v in tx.read(registry.fetch_registry).items()}


def read_fetch_clients_state_vars(
    tx: Transaction, registry: FetchClientRegistry
) -> dict[Any, FetchClientStateVars]:
    """``readFetchClientsStateVars`` (CR:281-284): every registered client's state variables."""
    return tx.read(registry.fetch_registry)  # type: ignore[no-any-return]
