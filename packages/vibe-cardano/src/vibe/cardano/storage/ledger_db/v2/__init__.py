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
``LedgerDB.V2`` (env, ``mkInitDb``)       :mod:`.impl`
``RAWLock`` / ``TVar`` (no module)        :mod:`.locks`, :mod:`.publish`
========================================  =============================================

The sqlite UTxO backend of the single ledger store is a follow-up that
implements :class:`.backend.TableBase`, :class:`.backend.PinnedBase` and
:class:`.backend.TableBackend` over f6's shared
:class:`.backend.PinRegistry` (VNODE-597), and must pass the seam's
conformance kit (:mod:`vibe.cardano.testing.table_backend_kit`).
Nothing is re-exported, so importing a submodule imports only what it needs.
"""
