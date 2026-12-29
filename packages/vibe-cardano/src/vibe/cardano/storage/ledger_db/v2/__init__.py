"""The V2 LedgerDB: ``LedgerSeq`` of state references, forkers, table backends.

Mirrors ``Ouroboros.Consensus.Storage.LedgerDB.V2`` and its submodules
(ouroboros-consensus 5.5.0.0, cardano-node 11.2.4):

========================================  =============================================
Haskell                                   Python
========================================  =============================================
``LedgerDB.V2.LedgerSeq``                 :mod:`.ledger_seq`
``LedgerDB.V2.Forker``                    :mod:`.forker`
``LedgerDB.V2.InMemory``                  :mod:`.in_memory` (the reference backend)
``LedgerDB.V2.Backend``                   :mod:`.backend` (the backend seam)
(no counterpart: the store seam)          :mod:`.reference_store` (store, registry)
``LedgerDB.V2.LSM`` (the on-disk table)   :mod:`.sqlite_backend` (the sqlite UTxO group)
``LedgerDB.V2.LSM`` (handle, resources)   :mod:`.sqlite_handle` (layers over a pinned version)
``V2.InMemory.loadSnapshot`` into it      :mod:`.sqlite_snapshot` (restore, write back)
``LedgerDB.V2`` (env, ``mkInitDb``)       :mod:`.impl`
``RAWLock`` / ``TVar`` (no module)        :mod:`.locks`, :mod:`.publish`
========================================  =============================================

The sqlite UTxO backend of the single ledger store (:mod:`.sqlite_backend`)
implements :class:`.backend.TableBase`, :class:`.backend.PinnedBase` and
:class:`.backend.TableBackend` on PR #200's ``StateStore``, with the
reference :class:`.backend.PinRegistry` until VNODE-597's shared one
exists, and passes the seam's conformance kit
(:mod:`vibe.cardano.testing.table_backend_kit`) over the ledger table group.
Nothing is re-exported, so importing a submodule imports only what it needs.
"""
