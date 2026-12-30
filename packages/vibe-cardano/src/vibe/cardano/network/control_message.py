"""A connection's control message variable, which an asyncio client can wait on.

Haskell: ``Ouroboros.Network.ControlMessage`` (ouroboros-network f4bf3dd0,
``ouroboros-network/api/lib/Ouroboros/Network/ControlMessage.hs``):
``ControlMessage`` (:10-22, :class:`~vibe.cardano.network.chainsync_client.ControlMessage`
here), ``ControlMessageSTM m = STM m ControlMessage`` (:27) and
``timeoutWithControlMessage`` (:43-55). The variables are the connection
handler's ``controlMessageBundle``: one ``newTVarIO Continue`` per protocol
temperature (``ConnectionHandler.hs:364-368``), which the peer state actions
write (``PeerStateActions.hs:968-969, 998-999, 1058-1060``), and each
initiator reads through ``eicControlMessage = readTVar (getControlVar tok
appHandles)`` (``mkInitiatorContext``, ``PeerStateActions.hs:452-470``).

Why a class and not a bare ``TVar``. The node's STM is thread based: a
transaction that ``retry`` s blocks its thread, and an initiator app runs its
protocol on an asyncio loop, which must not block. Haskell's block-fetch
client waits in one ``atomically`` on its request or on ``Terminate``; here
it awaits an ``asyncio.Event`` that both the request variable and this
variable set when they are written (:meth:`ControlMessageVar.watch`). So no
client polls the control message (m7.7.12b polled it every 50 ms). What a
client reads is the ``TVar``'s value, as in Haskell; only how it is woken
differs.

The watcher list's lock is a
:class:`~vibe.core.resource_registry.MaskedLock` (M7.7.12f row 7). It was a
bare lock, which a cancel landing right after the acquire in :meth:`_notify`
(on the connection's thread) left held: the peer's apps then hung in a masked
:meth:`watch`, their registry entries were never removed, and the next
connection to that peer blocked. The waits themselves are the STM ``retry``
of the Haskell transaction (decision D3 (b)): a client runs the transaction
that reads the ``TVar`` and, where it would ``retry``, awaits the wake-up
:meth:`watch` registers. So there is no ``Condition`` here to make masked,
only the list.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable, Iterator

from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.core.resource_registry import MaskedLock
from vibe.core.stm import Transaction, TVar, atomically

__all__ = ["ControlMessageVar", "write_control_messages"]


class ControlMessageVar:
    """``StrictTVar m ControlMessage`` with wake-ups for asyncio waiters.

    Calling it is ``atomically controlMessageSTM`` (the current message), so
    it is a drop-in for the ``Callable[[], ControlMessage]`` the clients
    take. :meth:`read` is ``readTVar`` inside a transaction. :meth:`write`
    commits the new message and then wakes every watcher, from any thread.

    Args:
        initial: the first message (``newTVarIO Continue``).
    """

    __slots__ = ("_lock", "_watchers", "tvar")

    def __init__(self, initial: ControlMessage = ControlMessage.CONTINUE) -> None:
        self.tvar = TVar(initial)
        self._lock = MaskedLock()  # withMVar: no throw can leave it held (M7.7.12f row 7)
        self._watchers: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def __call__(self) -> ControlMessage:
        """``atomically controlMessageSTM``."""
        return self.tvar.value  # type: ignore[no-any-return]

    def read(self, tx: Transaction) -> ControlMessage:
        """``readTVar var`` in ``tx``."""
        return tx.read(self.tvar)  # type: ignore[no-any-return]

    def write(self, msg: ControlMessage) -> None:
        """``atomically (writeTVar var msg)``, then wake every watcher."""
        write_control_messages([(self, msg)])

    def _notify(self) -> None:
        with self._lock:
            watchers = list(self._watchers)
        for loop, event in watchers:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # the watcher's loop has closed: nothing waits there
                pass

    @contextlib.contextmanager
    def watch(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> Iterator[None]:
        """Set ``event`` on ``loop`` at every :meth:`write` while the block runs.

        Register *before* reading the message, so that a write in between
        still sets the event.
        """
        entry = (loop, event)
        with self._lock:
            self._watchers.append(entry)
        try:
            yield
        finally:
            with self._lock:
                self._watchers.remove(entry)

    async def wait_for(self, msg: ControlMessage) -> None:
        """Return once the variable reads ``msg`` (``atomically (check . (== msg) =<< readTVar var)``)."""
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        with self.watch(loop, event):
            while self() is not msg:
                await event.wait()
                event.clear()


def write_control_messages(writes: Iterable[tuple[ControlMessageVar, ControlMessage]]) -> None:
    """Write several control messages in one transaction, then wake their watchers.

    Haskell: one ``atomically`` of ``writeTVar`` s, as ``closePeerConnection``
    writes ``Terminate`` to the warm, established and hot variables together
    (``PeerStateActions.hs:1057-1060``).
    """
    pairs = list(writes)

    def stm(tx: Transaction) -> None:
        for var, msg in pairs:
            tx.write(var.tvar, msg)

    atomically(stm)
    for var, _msg in pairs:
        var._notify()
