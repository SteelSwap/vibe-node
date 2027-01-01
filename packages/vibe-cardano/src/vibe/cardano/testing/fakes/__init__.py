"""Fakes for consumer unit tests (M7 rework plan §2.1, §2.2).

Each contract owner ships a fake next to its contract, one file per owner in
this package. A fake lets another system unit-test against the contract
before the real implementation lands.

**A test that uses a fake never counts as verified against Haskell.** Fakes
exist for consumer unit tests only; "done" still means golden bytes, Haskell
vectors or the live 11.2.4 oracle (plan rule 6).

Planned fakes (owner contract PR → file):

========================================  ====================================  =====================================
Fake                                      Owner (contract PR)                   File
========================================  ====================================  =====================================
``FakeImmutableDB``, ``FakeVolatileDB``   m7.2.0-contracts                      ``storage.py``
``SimHasFS`` (port of ``simHasFS``)       m7.2.0-contracts                      ``fs.py``
``FakeChainDB`` (``AnchoredFragment``)    m7.6.1-chaindb-ledgerdb-contracts     ``chain_db.py``
``FakeLedgerDB`` (golden ExtLedgerState)  m7.6.1-chaindb-ledgerdb-contracts     ``ledger_db.py``
``FakeMempool`` (allow-list)              m7.8.0b-contracts-mempool-forge       ``mempool.py``
``FakePlutusEvaluator`` (golden verdicts) m7.5.0-contracts-oracle-sidecar       ``plutus.py``
``fixed_epoch_info`` (real impl.)         m7.3.0b-contracts-hfc                 ``hardfork.py``
``FakeHeaderValidator`` (golden headers)  m7.3.0a-contracts-praos               ``header_validation.py``
``FakeLedgerOracle`` (recorded answers)   m7.0.2-haskell-oracle-toolbox         ``oracle.py``
``FakeQueryAnswerer`` (recorded answers)  m7.8.0a-contracts-n2c                 ``n2c.py``
``FakeClock``                             m7.3.0b-contracts-hfc                 ``clock.py``
``EnvelopeOnlyEraLedger`` (no rules)      m7.4.25-shelley-ledger-glue           ``era_ledger.py``
``FixedTipLedger``, stand-in instances   m7.8.9-mempool-cutover                ``mempool_ledger.py``
``UnvalidatedHeaderChecks`` (no checks)   m7.7.13-chainsync-client-validation   ``chainsync_header_checks.py``
========================================  ====================================  =====================================

Fakes import only contract modules (and the stdlib), so a consumer's unit
test never pulls in another system's implementation. One exception:
``era_ledger.py`` builds the Shelley ledger state values it returns, so it
imports their types from ``vibe.cardano.consensus.shelley.ledger``. Likewise
``mempool_ledger.py`` builds a real ``MempoolImpl``, so it imports the
mempool's ``LedgerInterface`` and the Cardano ``HasTxId``, and
``chainsync_header_checks.py`` returns the ChainSync client's
intersection-state values, so it imports them from
``vibe.cardano.network.chainsync_client``.
"""
