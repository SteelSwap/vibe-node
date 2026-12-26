"""Resident memory of a synthetic mainnet-scale Conway ledger state, component by component.

The state is shaped like mainnet's (late 2026): about 1.3 million registered stake
credentials (one in ten a script), 3,000 pools, 1,000 DReps; 95 % of the accounts
delegate to a pool and 60 % to a DRep (one in fifty of those to ``AlwaysAbstain``);
12 of 13 credentials carry instant stake. Credentials are shared objects, as the
decoder's ``Interns`` makes them. Each component is built in a fresh process through
the node's own record classes and measured as the growth of the process footprint
(Linux ``VmRSS``; macOS ``phys_footprint``, which counts compressed pages too):

* ``credentials``: the stake credentials themselves (the facade's ``Credential``,
  held in a list); every other component shares one prebuilt set and leaves them out;
* ``tx_ins``: ``N_UTXO`` facade ``TxIn`` keys (in a list), without their outputs;
* ``accounts``: ``ConwayAccounts`` (``StateMap`` of ``ConwayAccountState``);
* ``instant_stake``: ``ConwayInstantStake`` (``StateMap`` of ``CompactCoin``);
* ``dreps``: ``VState``'s ``vs_dreps`` (``StateMap`` of ``DRepState`` with delegator sets);
* ``pool_delegators``: the ``sps_delegators`` sets of the pools (``PState``);
* ``utxo_in_nes``: the UTxO held inside the in-memory ``NewEpochState``. Since
  decision A2 it is ``EMPTY_UTXO`` (the UTxO is the LedgerDB table, S6's Arrow
  store), so this measures 0;
* ``utxo_tables_in_memory``: the same UTxO in ``InMemoryUTxOTables`` (the test
  implementation, a ``dict``), for reference only.

Run directly for the numbers in docs/development/subsystems/ledger.md::

    .venv/bin/python tests/benchmark/test_bench_ledger_state_rss.py [N_ACCOUNTS] [N_UTXO]

The pytest entry point runs a reduced size so the benchmark suite stays quick.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import json
import os
import random
import struct
import subprocess
import sys
from array import array

COMPONENTS = (
    "credentials",
    "tx_ins",
    "accounts",
    "instant_stake",
    "dreps",
    "pool_delegators",
    "utxo_in_nes",
    "utxo_tables_in_memory",
)
N_POOLS, N_DREPS = 3000, 1000
_NONE = 0xFFFF


def footprint() -> int:
    """Bytes of memory the process holds (after a full collection)."""
    gc.collect()
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        buf = ctypes.create_string_buffer(512)
        if libc.proc_pid_rusage(os.getpid(), 2, buf) != 0:  # RUSAGE_INFO_V2
            raise OSError("proc_pid_rusage failed")
        return struct.unpack_from("<8Q", buf.raw, 16)[7]  # ri_phys_footprint
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    raise OSError("no VmRSS")


def measure(component: str, n_accounts: int, n_utxo: int) -> dict[str, float | int | str]:
    """Build one component in this process; return its footprint growth in MiB."""
    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, unstow_ledger_tables
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import (
        cred_ord,
        credential_hash,
        is_key_hash_obj,
        key_hash_obj,
        script_hash_obj,
    )
    from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_out import mk_tx_out
    from vibe.cardano.ledger.eras.conway.state import (
        ConwayAccounts,
        ConwayAccountState,
        ConwayInstantStake,
    )
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepKeyHash

    rng = random.Random(1300)
    creds = [
        script_hash_obj(rng.randbytes(28)) if i % 10 == 0 else key_hash_obj(rng.randbytes(28))
        for i in range(n_accounts)
    ]
    pools = [rng.randbytes(28) for _ in range(N_POOLS)]
    dreps = [DRepKeyHash(rng.randbytes(28)) for _ in range(N_DREPS)]
    abstain = DRepAlwaysAbstain()
    pool_ix = array("H", (rng.randrange(N_POOLS) if i % 20 else _NONE for i in range(n_accounts)))
    drep_ix = array(
        "H",
        (
            (rng.randrange(N_DREPS) if i % 50 else N_DREPS) if i % 5 < 3 else _NONE
            for i in range(n_accounts)
        ),
    )
    deposit = CompactCoin(2_000_000)
    base = footprint()
    entries: int

    if component == "credentials":
        x: object = [
            script_hash_obj(rng.randbytes(28)) if i % 10 == 0 else key_hash_obj(rng.randbytes(28))
            for i in range(n_accounts)
        ]
        entries = len(x)  # type: ignore[arg-type]
    elif component == "tx_ins":
        x = [TxIn(rng.randbytes(32), rng.randrange(4)) for _ in range(n_utxo)]  # type: ignore[arg-type]
        entries = len(x)  # type: ignore[arg-type]
    elif component == "accounts":

        def account(i: int) -> ConwayAccountState:
            p, d = pool_ix[i], drep_ix[i]
            return ConwayAccountState(
                CompactCoin(rng.randrange(10**9)),
                deposit,
                None if p == _NONE else pools[p],
                None if d == _NONE else (abstain if d == N_DREPS else dreps[d]),
            )

        x = ConwayAccounts(
            InMemoryStateMap(cred_ord, ((c, account(i)) for i, c in enumerate(creds)))
        )
        entries = len(x.ca_states)  # type: ignore[attr-defined]
    elif component == "instant_stake":
        x = ConwayInstantStake(
            InMemoryStateMap(
                cred_ord,
                (
                    (c, CompactCoin(rng.randrange(1, 10**12)))
                    for i, c in enumerate(creds)
                    if i % 13
                ),
            )
        )
        entries = len(x.cis_credential_stake)  # type: ignore[attr-defined]
    elif component == "dreps":
        sets: list[list[object]] = [[] for _ in range(N_DREPS)]
        for i, c in enumerate(creds):
            if drep_ix[i] < N_DREPS:
                sets[drep_ix[i]].append(c)
        x = InMemoryStateMap(
            cred_ord,
            (
                (
                    key_hash_obj(d.key_hash),
                    DRepState(500, None, CompactCoin(500_000_000), frozenset(s)),
                )
                for d, s in zip(dreps, sets, strict=True)
            ),
        )
        del sets
        entries = len(x)  # type: ignore[arg-type]
    elif component == "pool_delegators":
        psets: list[list[object]] = [[] for _ in range(N_POOLS)]
        for i, c in enumerate(creds):
            if pool_ix[i] != _NONE:
                psets[pool_ix[i]].append(c)
        x = {p: frozenset(s) for p, s in zip(pools, psets, strict=True)}
        del psets
        entries = len(x)  # type: ignore[arg-type]
    elif component in ("utxo_in_nes", "utxo_tables_in_memory"):

        def addr() -> bytes:
            c = creds[rng.randrange(n_accounts)]
            if is_key_hash_obj(c):
                return b"\x00" + rng.randbytes(28) + credential_hash(c)
            return b"\x20" + rng.randbytes(28) + credential_hash(c)

        utxo = {
            TxIn(rng.randbytes(32), rng.randrange(4)): mk_tx_out(  # type: ignore[arg-type]
                addr(), rng.randrange(10**6, 10**10)
            )
            for _ in range(n_utxo)
        }
        if component == "utxo_in_nes":
            # What the in-memory NewEpochState keeps of it: unstow_ledger_tables leaves
            # EMPTY_UTXO; the table goes to the LedgerDB (dropped here).
            nes_utxo = _unstowed_utxo(unstow_ledger_tables, UTxO(utxo))
            del utxo
            gc.collect()
            base = footprint()  # the generated entries are gone again
            x = nes_utxo
            entries = len(nes_utxo.un_utxo)
        else:
            tables = InMemoryUTxOTables(utxo)
            del utxo
            x = tables
            entries = tables.tables_size
    else:
        raise ValueError(component)
    grown = footprint() - base
    del x
    return {"component": component, "entries": entries, "mib": round(grown / 2**20, 1)}


def _unstowed_utxo(unstow, utxo):  # type: ignore[no-untyped-def]
    """The ``utxos_utxo`` of a minimal state after ``unstow_ledger_tables``."""
    from vibe.cardano.ledger.eras.shelley.ledger_state import (
        EpochState,
        LedgerState,
        NewEpochState,
        UTxOState,
    )

    us = UTxOState(utxo, None, None, None, None, None)  # type: ignore[arg-type]
    ls = LedgerState(us, None)  # type: ignore[arg-type]
    es = EpochState(None, ls, None, None)  # type: ignore[arg-type]
    nes = NewEpochState(0, None, None, es, None, None, None)  # type: ignore[arg-type]
    unstowed, _tables = unstow(nes)
    return unstowed.nes_es.es_l_state.ls_utxo_state.utxos_utxo


def run(n_accounts: int, n_utxo: int) -> list[dict[str, float | int | str]]:
    """Every component, each in a fresh interpreter."""
    out = []
    for component in COMPONENTS:
        res = subprocess.run(
            [sys.executable, __file__, "--one", component, str(n_accounts), str(n_utxo)],
            check=True,
            capture_output=True,
            text=True,
        )
        out.append(json.loads(res.stdout))
    return out


def test_ledger_state_rss_small() -> None:
    rows = {r["component"]: r for r in run(n_accounts=20_000, n_utxo=20_000)}
    assert rows["utxo_in_nes"]["entries"] == 0
    assert rows["accounts"]["entries"] == 20_000
    assert rows["utxo_tables_in_memory"]["entries"] == 20_000


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        print(json.dumps(measure(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))))
    else:
        n_acc = int(sys.argv[1]) if len(sys.argv) > 1 else 1_300_000
        n_utxo = int(sys.argv[2]) if len(sys.argv) > 2 else 2_000_000
        for row in run(n_acc, n_utxo):
            print(f"{row['component']:24} {row['entries']:>10} entries {row['mib']:>9.1f} MiB")
