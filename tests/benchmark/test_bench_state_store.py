"""VNODE-18 store at mainnet scale: memory, epoch-boundary scan, per-block cost, disk size.

A synthetic Conway state shaped like mainnet's (as ``test_bench_ledger_state_rss.py``):
1.3 million registered credentials (one in ten a script), 3,000 pools, 1,000 DReps;
95 % of accounts delegate to a pool, 60 % to a DRep; 12 of 13 hold instant stake. Its
four large components (``ConwayAccounts``, ``ConwayInstantStake``, ``VState`` with the
DRep delegator sets, ``PState`` with the pool delegator sets) are encoded once with the
node's encoders, then each phase runs in a fresh interpreter:

* ``load``: decode the components from a read-only ``mmap`` of the file, in memory
  (``dict``/``frozenset``) or streamed into the store as a fresh (staged) load, the
  file's pages dropped behind the decoder (``load.release_behind``); peak and final
  footprint growth, wall time, disk size, the largest WAL/staging/journal files, the
  snapshot file's peak page-cache residency and the page faults taken;
* ``scan``: open what ``load`` left (store) or decode it again (memory), then
  ``resolve_instant_stake`` (the epoch-boundary active stake); idle footprint, peak
  footprint during the scan, wall time;
* ``blocks``: 3,160 blocks of changes on the store (10 account and 100 instant-stake
  writes each, one version per block), flushing the version k = 2160 blocks back every
  100 blocks, as LedgerDB V1 did; time per block, time per flush, footprint with k
  versions of diffs resident.

Footprint: macOS ``phys_footprint`` (counts compressed pages), Linux ``VmRSS``, sampled
every 5 ms for the peak. On Linux every row also carries the split the soak measures:
``/proc/self/status`` ``RssAnon``/``RssFile``/``VmSwap`` and the cgroup v2
``memory.current`` and ``memory.stat`` ``anon``/``file``/``active_file``/``inactive_file``
(absolute MiB, with the 1-minute load average); the peaks track ``RssAnon``,
``RssFile`` and the cgroup's ``current``/``anon``/``file`` as well.

``scan`` and ``blocks`` take a case: ``cold`` copies the store file without leaving
it in the page cache (``posix_fadvise(DONTNEED)``) and opens the copy; ``warm`` copies
it and reads it through first; ``none`` (the default) opens the file ``load`` wrote.
``blocks`` takes the ``synchronous`` mode too (``FULL``, the store's; ``NORMAL``; or
``ALTERNATE``, which switches between the two flush by flush on one connection, so both
see the same file and cache), and measures the memory around its last flush (kept out
of the flush timings).

Run directly for the numbers in the PR and in docs/development/subsystems/ledger.md::

    .venv/bin/python tests/benchmark/test_bench_state_store.py [N_ACCOUNTS]

``benchmarks/state_store/linux/run_linux.py`` runs the phases in a Linux container
(6 GB cgroup limit, one fresh container per phase and case). The pytest entry point
runs a reduced size.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import json
import os
import random
import resource
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

N_POOLS, N_DREPS = 3000, 1000
REPO = Path(__file__).resolve().parents[2]
V2_STATE = REPO / "tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser/state"


def footprint() -> int:
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        buf = ctypes.create_string_buffer(512)
        if libc.proc_pid_rusage(os.getpid(), 2, buf) != 0:
            raise OSError("proc_pid_rusage failed")
        return struct.unpack_from("<8Q", buf.raw, 16)[7]
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    raise OSError("no VmRSS")


_LINUX = sys.platform.startswith("linux")
_CGROUP = Path("/sys/fs/cgroup")
_PROC_KEYS = ("RssAnon", "RssFile", "RssShmem", "VmSwap", "VmHWM")
_CG_KEYS = ("anon", "file", "active_file", "inactive_file")


def linux_mem() -> dict[str, float]:
    """The Linux split in MiB (absolute): ``proc.*`` and ``cgroup.*``; empty elsewhere."""
    if not _LINUX:
        return {}
    out: dict[str, float] = {}
    with open("/proc/self/status") as f:
        for line in f:
            k, _, rest = line.partition(":")
            if k in _PROC_KEYS:
                out[f"proc.{k}"] = round(int(rest.split()[0]) / 1024, 1)
    try:
        out["cgroup.current"] = _mib(int((_CGROUP / "memory.current").read_text()))
        with open(_CGROUP / "memory.stat") as f:
            for line in f:
                k, _, v = line.partition(" ")
                if k in _CG_KEYS:
                    out[f"cgroup.{k}"] = _mib(int(v))
    except OSError:
        pass
    return out


def cgroup_limits() -> dict[str, object]:
    """The cgroup v2 ``memory.max``/``memory.swap.max`` this process runs under.

    MiB, or ``"max"``: the evidence that the container's limit was applied. Empty
    elsewhere.
    """
    out: dict[str, object] = {}
    if not _LINUX:
        return out
    for f in ("memory.max", "memory.swap.max"):
        try:
            v = (_CGROUP / f).read_text().strip()
        except OSError:
            continue
        out[f"cgroup.{f}"] = v if v == "max" else _mib(int(v))
    return out


def drop_page_cache(d: Path) -> None:
    """Drop the store file's clean pages from the page cache (Linux; no-op elsewhere)."""
    from vibe.cardano.ledger.state_store import FILE_NAME

    fd = os.open(d / FILE_NAME, os.O_RDONLY)
    try:
        _fadvise_dontneed(fd)
    finally:
        os.close(fd)


def page_cache_mib(path: Path) -> float | None:
    """MiB of ``path`` in the page cache (Linux ``mincore``; touches no page), else None."""
    if not _LINUX or not path.exists() or path.stat().st_size == 0:
        return None
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int]
    libc.mmap.argtypes += [ctypes.c_int, ctypes.c_long]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
    size = path.stat().st_size
    fd = os.open(path, os.O_RDONLY)
    try:
        addr = libc.mmap(None, size, 1, 1, fd, 0)  # PROT_READ, MAP_SHARED
        if addr in (None, ctypes.c_void_p(-1).value):
            return None
        try:
            pg = os.sysconf("SC_PAGE_SIZE")
            vec = ctypes.create_string_buffer((size + pg - 1) // pg)
            if libc.mincore(ctypes.c_void_p(addr), size, vec) != 0:
                return None
            return _mib((len(vec.raw) - vec.raw.count(0)) * pg)  # bit 0: resident
        finally:
            libc.munmap(ctypes.c_void_p(addr), size)
    finally:
        os.close(fd)


def sample(label: str, base: int, db: Path | None = None) -> dict[str, object]:
    """One measurement point: footprint growth over ``base`` plus the Linux split.

    ``db``: a store directory; its database file's page-cache residency is added.
    """
    row: dict[str, object] = {"at": label, "footprint_mib": _mib(footprint() - base)}
    row.update(linux_mem())
    if _LINUX:
        row["loadavg_1m"] = round(os.getloadavg()[0], 2)
        if db is not None:
            from vibe.cardano.ledger.state_store import FILE_NAME

            row["db_page_cache_mib"] = page_cache_mib(db / FILE_NAME)
    return row


class Peak:
    """Samples the footprint in a thread; ``peak`` is the highest value seen.

    On Linux ``peaks`` also holds the highest ``RssAnon``, ``RssFile`` and cgroup
    ``current``/``anon``/``file`` seen (MiB, absolute).
    """

    _TRACK = ("proc.RssAnon", "proc.RssFile", "cgroup.current", "cgroup.anon", "cgroup.file")

    def __init__(
        self, watch: dict[str, Path] | None = None, cached: dict[str, Path] | None = None
    ) -> None:
        self.peak = footprint()
        self.peaks: dict[str, float] = {}
        self._watch = watch or {}  # files whose largest size is recorded (the WALs)
        self._cached = cached or {}  # files whose largest page-cache residency is recorded
        self._ticks = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._take()

    def _take(self) -> None:
        self.peak = max(self.peak, footprint())
        for name, f in self._watch.items():
            try:
                size = _mib(f.stat().st_size)
            except OSError:
                size = 0.0
            self.peaks[name] = max(self.peaks.get(name, 0.0), size)
        self._ticks += 1
        if self._ticks % 20 == 1:  # mincore of a large file: every 100 ms, not every 5
            for name, f in self._cached.items():
                mib = page_cache_mib(f)
                if mib is not None:
                    self.peaks[name] = max(self.peaks.get(name, 0.0), mib)
        if _LINUX:
            m = linux_mem()
            for k in self._TRACK:
                if k in m:
                    self.peaks[k] = max(self.peaks.get(k, 0.0), m[k])

    def _run(self) -> None:
        while not self._stop.wait(0.005):
            self._take()

    def __enter__(self) -> Peak:
        self._t.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._t.join()
        self._take()

    def row(self, base: int) -> dict[str, float]:
        return {"footprint_mib": _mib(self.peak - base), **self.peaks}


def _mib(b: float) -> float:
    return round(b / 2**20, 1)


def _fadvise_dontneed(fd: int) -> None:
    if hasattr(os, "posix_fadvise"):  # Linux; not on macOS
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)


def prepare_store(work: Path, case: str, tag: str) -> Path:
    """The store directory a ``scan``/``blocks`` run opens, per ``case``.

    ``none``: the one ``load`` wrote. ``cold``: a copy whose pages (and the source's)
    are dropped from the page cache, so the run starts with none of the file cached.
    ``warm``: a copy read through once, so the run starts with all of it cached.
    """
    from vibe.cardano.ledger.state_store import FILE_NAME

    src = work / "store"
    if case == "none":
        return src
    dst = work / f"run-{tag}"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir()
    for f in src.iterdir():  # the database (the WAL is empty after load's checkpoint)
        with open(f, "rb", buffering=0) as fi, open(dst / f.name, "wb", buffering=0) as fo:
            while b := fi.read(64 * 2**20):
                fo.write(b)
            os.fsync(fo.fileno())
            if case == "cold":
                _fadvise_dontneed(fo.fileno())
                _fadvise_dontneed(fi.fileno())
    if case == "warm":
        with open(dst / FILE_NAME, "rb", buffering=0) as f:
            while f.read(16 * 2**20):
                pass
    elif case != "cold":
        raise ValueError(f"case {case!r}")
    return dst


def fsync_probe(d: Path, n: int = 100) -> float:
    """Median ms of a 4 KiB append plus ``fsync`` in ``d`` (the filesystem's sync cost)."""
    f = d / "fsync-probe"
    times = []
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        for _ in range(n):
            t0 = time.perf_counter()
            os.write(fd, b"\0" * 4096)
            os.fsync(fd)
            times.append(time.perf_counter() - t0)
    finally:
        os.close(fd)
        f.unlink()
    return round(statistics.median(times) * 1e3, 3)


def _page_cache_settings(store) -> dict[str, object]:  # type: ignore[no-untyped-def]
    """The store's own page caches (SQLite ``cache_size``) and its ``mmap_size``."""
    from vibe.cardano.ledger.state_store import store as st

    return {
        "sqlite_writer_cache_mib": st._PAGE_CACHE_KIB / 1024,
        "sqlite_reader_cache_mib": st._READER_CACHE_KIB / 1024,
        "sqlite_mmap_size": store._db.execute("PRAGMA mmap_size").fetchone()[0],
    }


def _pool_set_flush_ms(store) -> float:  # type: ignore[no-untyped-def]
    """Median ms a flush spends on the pools' delegator sets when none changed.

    ``flush_ledger_state`` hands every pool's ``spsDelegators`` to ``flush`` (with
    ``complete_sets``), so each flush visits every owner even when no set changed; the
    timed flushes above pass only the account and instant-stake maps. Here: unchanged
    anchor views (the cheapest case), ``synchronous=FULL``.
    """
    from vibe.cardano.ledger.state_store.rows import POOL_DELEGATORS

    store._db.execute("PRAGMA synchronous=FULL")
    owners = sorted(store._disk_owners(POOL_DELEGATORS))
    times = []
    for _ in range(7):
        views = {o: store.anchor_set(POOL_DELEGATORS, o) for o in owners}
        t0 = time.perf_counter()
        store.flush([], {POOL_DELEGATORS: views})
        times.append((time.perf_counter() - t0) * 1e3)
    return round(statistics.median(times), 1)


def _devnet_templates():  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    state = V2_STATE.read_bytes()
    d = VersionedDecoder(state, 2)
    d.decode_list_len()
    d.decode_word()
    off = d.offset()
    # locate the NewEpochState inside the ExtLedgerState as the golden tests do
    sys.path.insert(0, str(REPO / "packages/vibe-cardano/tests/ledger"))
    from test_ledger_state_golden import _nes_in_ext  # type: ignore[import-not-found]

    s, e = _nes_in_ext(state[off:])
    nes = nes_codec.decode_new_epoch_state(state[off + s : off + e], nes_codec.CONWAY)
    cs = nes.nes_es.es_l_state.ls_cert_state
    return cs.pstate, cs.vstate


def generate(path: Path, n_accounts: int) -> dict[str, int]:
    """Encode the four components to ``path`` (CBOR list of 4, version 9)."""
    import dataclasses

    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import (
        credential_hash,
        key_hash_obj,
        script_hash_obj,
    )
    from vibe.cardano.ledger.core.state_codec import enc_pstate
    from vibe.cardano.ledger.eras.conway.state import (
        ConwayAccounts,
        ConwayAccountState,
        ConwayInstantStake,
    )
    from vibe.cardano.ledger.eras.conway.state.account import enc_conway_accounts
    from vibe.cardano.ledger.eras.conway.state.stake import enc_conway_instant_stake
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, enc_vstate
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepKeyHash

    rng = random.Random(1300)
    creds = [
        script_hash_obj(rng.randbytes(28)) if i % 10 == 0 else key_hash_obj(rng.randbytes(28))
        for i in range(n_accounts)
    ]
    pools = [rng.randbytes(28) for _ in range(N_POOLS)]
    drep_creds = [key_hash_obj(rng.randbytes(28)) for _ in range(N_DREPS)]
    abstain = DRepAlwaysAbstain()
    deposit = CompactCoin(2_000_000)
    accounts = {}
    psets: list[list[object]] = [[] for _ in range(N_POOLS)]
    dsets: list[list[object]] = [[] for _ in range(N_DREPS)]
    for i, c in enumerate(creds):
        p = rng.randrange(N_POOLS) if i % 20 else None
        d = (rng.randrange(N_DREPS) if i % 50 else N_DREPS) if i % 5 < 3 else None
        if p is not None:
            psets[p].append(c)
        if d is not None and d < N_DREPS:
            dsets[d].append(c)
        accounts[c] = ConwayAccountState(
            CompactCoin(rng.randrange(10**9)),
            deposit,
            None if p is None else pools[p],
            None
            if d is None
            else (abstain if d == N_DREPS else DRepKeyHash(credential_hash(drep_creds[d]))),
        )
    stake = {c: CompactCoin(rng.randrange(1, 10**12)) for i, c in enumerate(creds) if i % 13}
    ps0, vs0 = _devnet_templates()
    tpl = next(iter(ps0.ps_stake_pools.values()))
    pstate = dataclasses.replace(
        ps0,
        ps_stake_pools={
            p: dataclasses.replace(tpl, sps_delegators=frozenset(s))
            for p, s in zip(pools, psets, strict=True)
        },
    )
    vstate = dataclasses.replace(
        vs0,
        vs_dreps={
            c: DRepState(500, None, CompactCoin(500_000_000), frozenset(s))
            for c, s in zip(drep_creds, dsets, strict=True)
        },
    )
    e = Encoder(Version(9))
    e.encode_list_len(4)
    enc_conway_accounts(e, ConwayAccounts(accounts))
    enc_conway_instant_stake(e, ConwayInstantStake(stake))
    enc_vstate(e, vstate)
    enc_pstate(e, pstate)
    path.write_bytes(e.result())
    return {
        "accounts": len(accounts),
        "instant_stake": len(stake),
        "pool_delegators": sum(map(len, psets)),
        "drep_delegators": sum(map(len, dsets)),
        "bytes": path.stat().st_size,
    }


def _decode(raw: bytes, store):  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.state_codec import Interns, dec_pstate
    from vibe.cardano.ledger.eras.conway.state.account import dec_conway_accounts
    from vibe.cardano.ledger.eras.conway.state.stake import dec_conway_instant_stake
    from vibe.cardano.ledger.eras.conway.state.vstate import dec_vstate

    d = VersionedDecoder(raw, 9)
    ix = Interns(store)
    assert d.decode_list_len() == 4
    return (
        dec_conway_accounts(d, ix),
        dec_conway_instant_stake(d, ix),
        dec_vstate(d, ix),
        dec_pstate(d, ix),
    )


def phase_load(
    work: Path, mode: str, case: str = "none", variant: str = "default"
) -> dict[str, object]:
    """Decode the components file: mapped (``state_store.load.mapped``), not read.

    The store load is a fresh load (staging file, chunked commits, atomic rename), the
    snapshot's pages dropped behind the decoder (``load.release_behind``).
    ``variant``: ``default`` (both drops); ``nodrop`` (the staging file's written pages
    are not dropped from the page cache); ``input-off``, ``input-fadvise``,
    ``input-madvise`` (the snapshot's pages: not dropped, or with one call only).
    """
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store import store as store_mod
    from vibe.cardano.ledger.state_store.load import mapped, release_behind

    release = "both"
    if variant == "nodrop":
        store_mod._drop_cached = lambda _path: None
    elif variant.startswith("input-"):
        release = variant.removeprefix("input-")
    elif variant != "default":
        raise ValueError(f"variant {variant!r}")
    src = work / "components.cbor"
    if case != "none":  # the snapshot file starts uncached (cold) or cached (warm)
        fd = os.open(src, os.O_RDONLY)
        try:
            if case == "cold":
                _fadvise_dontneed(fd)
            else:
                while os.read(fd, 16 * 2**20):
                    pass
        finally:
            os.close(fd)
    gc.collect()
    base = footprint()
    samples = [sample("before load (snapshot file mapped, not read)", base)]
    store = None
    watch: dict[str, Path] = {}
    if mode == "store":
        db = work / "store"
        if db.exists():
            for f in db.iterdir():
                f.unlink()
        store = StateStore.open(db)
        p, stage = store.path, store._staging_path
        watch = {
            "wal_file_mib": Path(f"{p}-wal"),
            "staging_file_mib": stage,
            "staging_wal_mib": Path(f"{stage}-wal"),
            "staging_journal_mib": Path(f"{stage}-journal"),
        }
    ru0 = resource.getrusage(resource.RUSAGE_SELF)
    t0 = time.perf_counter()
    with (
        Peak(watch, {"snapshot_page_cache_mib": src}) as pk,
        mapped(src) as raw,
        release_behind(src, raw, mode=release) as rel,
    ):
        if store is not None:

            def load():
                nonlocal parts
                parts = _decode(raw, store)

            parts = None
            store.loading(load, fresh=True, consumed=rel.advance)
            store.flush([], label=b"loaded")
        else:
            parts = _decode(raw, None)
    dt = time.perf_counter() - t0
    ru1 = resource.getrusage(resource.RUSAGE_SELF)
    gc.collect()
    samples.append(sample("after load", base, work / "store" if mode == "store" else None))
    if _LINUX:
        samples[-1]["snapshot_page_cache_mib"] = page_cache_mib(src)
    out: dict[str, object] = {
        "phase": f"load_{mode}",
        "case": case,
        "variant": variant,
        "input_release": release,
        "seconds": round(dt, 1),
        "major_faults": ru1.ru_majflt - ru0.ru_majflt,
        "minor_faults": ru1.ru_minflt - ru0.ru_minflt,
        "peak_mib": _mib(pk.peak - base),
        "after_mib": _mib(footprint() - base),
        "peak": pk.row(base),
        "samples": samples,
    }
    if store is not None:
        out["disk_mib"] = _mib(store.disk_bytes())
        out.update(_page_cache_settings(store))
        store.close()
    del parts
    return out


def phase_scan(work: Path, mode: str, case: str = "none") -> dict[str, object]:
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayInstantStake
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, INSTANT_STAKE

    d = prepare_store(work, case, f"scan-{case}") if mode == "store" else None
    gc.collect()
    base = footprint()
    samples = [sample("before open", base, d)]
    if d is not None:
        store = StateStore.open(d)
        acc = ConwayAccounts(store.anchor_map(ACCOUNTS))
        ist = ConwayInstantStake(store.anchor_map(INSTANT_STAKE))
        n = len(acc.ca_states)
    else:
        raw = (work / "components.cbor").read_bytes()
        acc, ist, _v, _p = _decode(raw, None)
        del raw, _v, _p
        n = len(acc.ca_states)
    gc.collect()
    idle = footprint() - base
    samples.append(sample("idle", base, d))
    if d is not None and case == "cold":
        # opening counted the accounts (a scan of that table): drop it again, so the
        # timed scan starts with none of the store file cached
        drop_page_cache(d)
        samples.append(sample("cold: before the scan, cache dropped", base, d))
    t0 = time.perf_counter()
    with Peak() as pk:
        active = ist.resolve_instant_stake(acc)
    dt = time.perf_counter() - t0
    samples.append(sample("after scan, result held", base, d))
    out = {
        "phase": f"scan_{mode}",
        "case": case,
        "accounts": n,
        "active": len(active.un_active_stake),
        "idle_mib": _mib(idle),
        "scan_peak_mib": _mib(pk.peak - base),
        "seconds": round(dt, 2),
        "peak": pk.row(base),
    }
    del active
    gc.collect()
    out["after_scan_mib"] = _mib(footprint() - base)
    samples.append(sample("after scan, result freed", base, d))
    out["samples"] = samples
    if d is not None:
        out.update(_page_cache_settings(store))
        store.close()
        if d != work / "store":
            shutil.rmtree(d)
    return out


def phase_blocks(
    work: Path, n_blocks: int, k: int, flush_every: int, case: str = "none", sync: str = "FULL"
) -> dict[str, object]:
    import dataclasses

    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayInstantStake
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, INSTANT_STAKE, key_cred

    d = prepare_store(work, case, f"blocks-{case}-{sync}")
    store = StateStore.open(d)
    modes = ("FULL", "NORMAL") if sync == "ALTERNATE" else (sync,)
    by_mode: dict[str, list[float]] = {m: [] for m in modes}
    acc = ConwayAccounts(store.anchor_map(ACCOUNTS))
    ist = ConwayInstantStake(store.anchor_map(INSTANT_STAKE))
    rng = random.Random(7)
    keys = [key_cred(r[0]) for r in store._db.execute(f"SELECT key FROM {ACCOUNTS.name}")]
    gc.collect()
    base = footprint()
    samples = [sample("opened (account keys listed)", base, d)]
    if case == "cold":  # listing the keys read the account table: start the blocks cold
        drop_page_cache(d)
        samples.append(sample("cold: before the first block, cache dropped", base, d))
    chain = [(acc, ist)]
    t_block = 0.0
    flush_ms: list[float] = []
    flush_peak: dict[str, float] = {}
    zero = CompactCoin(0)
    for b in range(n_blocks):
        # one block's inputs, drawn outside the timed region
        withdrawals = [rng.choice(keys) for _ in range(10)]
        stake_delta = {rng.choice(keys): CompactCoin(rng.randrange(1, 10**12)) for _ in range(100)}
        t0 = time.perf_counter()
        a, s = chain[-1]
        ad = {}
        for c in withdrawals:  # reward withdrawals: read the account, zero its balance
            st = a.ca_states.get(c)
            if st is not None:
                ad[c] = dataclasses.replace(st, balance=zero)
        a = a.with_delta(ad)
        m = s.cis_credential_stake.copy()
        m.apply_delta(stake_delta)
        chain.append((a, ConwayInstantStake(m)))
        t_block += time.perf_counter() - t0
        if len(chain) > k + flush_every:
            j = len(chain) - 1 - k
            fa, fs = chain[j]
            label = f"b{b}".encode()
            if b >= n_blocks - flush_every:  # the last flush: memory around it, untimed
                gc.collect()
                samples.append(
                    sample(f"k = {k} versions of diffs, before the last flush", base, d)
                )
                with Peak() as pk:
                    store.flush([fa.ca_states, fs.cis_credential_stake], label=label)
                flush_peak = pk.row(base)
                del chain[:j]
                gc.collect()
                samples.append(sample("after the last flush", base, d))
                continue
            mode = modes[len(flush_ms) % len(modes)]  # ALTERNATE: FULL, NORMAL, FULL, ...
            store._db.execute(f"PRAGMA synchronous={mode}")
            t0 = time.perf_counter()
            store.flush([fa.ca_states, fs.cis_credential_stake], label=label)
            flush_ms.append((time.perf_counter() - t0) * 1e3)
            by_mode[mode].append(flush_ms[-1])
            del chain[:j]
    gc.collect()
    grown = footprint() - base
    samples.append(sample("end: k versions of diffs resident", base, d))
    pool_sets_ms = _pool_set_flush_ms(store)
    disk = store.disk_bytes()
    settings = _page_cache_settings(store)
    store.close()
    if d != work / "store":
        shutil.rmtree(d)
    t_flush = sum(flush_ms) / 1e3
    probe = fsync_probe(work)
    return {
        "phase": "blocks",
        "fsync_4k_ms_median": probe,
        "case": case,
        "synchronous": sync,
        "blocks": n_blocks,
        "k": k,
        "flushes_timed": len(flush_ms),
        "us_per_block_apply": round(t_block / n_blocks * 1e6, 1),
        "ms_per_flush": round(statistics.mean(flush_ms), 1) if flush_ms else None,
        "ms_per_flush_median": round(statistics.median(flush_ms), 1) if flush_ms else None,
        "ms_per_flush_max": round(max(flush_ms), 1) if flush_ms else None,
        "us_per_block_amortised_flush": round(
            t_flush / max(len(flush_ms) * flush_every, 1) * 1e6, 1
        ),
        "ms_per_flush_median_by_sync": {
            m: round(statistics.median(v), 1) for m, v in by_mode.items() if v
        },
        "flushes_by_sync": {m: len(v) for m, v in by_mode.items()},
        "diffs_resident_mib": _mib(grown),
        "ms_per_flush_pool_sets_unchanged": pool_sets_ms,
        "last_flush_peak": flush_peak,
        "disk_mib": _mib(disk),
        "samples": samples,
        **settings,
    }


def _child(*args: str) -> dict[str, object]:
    res = subprocess.run(
        [sys.executable, __file__, "--one", *args], check=True, capture_output=True, text=True
    )
    return json.loads(res.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def run(n_accounts: int, work: Path, k: int = 2160, extra: int = 1000) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [_child("gen", str(work), str(n_accounts))]
    for mode in ("memory", "store"):
        rows.append(_child("load", str(work), mode))
    for mode in ("memory", "store"):
        rows.append(_child("scan", str(work), mode))
    rows.append(_child("blocks", str(work), str(k + extra), str(k)))
    return rows


def test_state_store_bench_small(tmp_path: Path) -> None:
    rows = {r.get("phase", "gen"): r for r in run(20_000, tmp_path, k=50, extra=250)}
    assert rows["scan_store"]["active"] == rows["scan_memory"]["active"]
    assert rows["blocks"]["flushes_timed"] > 0


def _main(argv: list[str]) -> None:
    """``--one PHASE WORK ...``: one phase in this process, its row as JSON on stdout.

    gen WORK N | load WORK MODE [CASE] | scan WORK MODE [CASE] |
    blocks WORK N_BLOCKS K [CASE [SYNC]]
    """
    phase, work, rest = argv[0], Path(argv[1]), argv[2:]
    if phase == "gen":
        work.mkdir(parents=True, exist_ok=True)
        row: dict[str, object] = generate(work / "components.cbor", int(rest[0]))
    elif phase == "load":
        row = phase_load(work, *rest)
    elif phase == "scan":
        row = phase_scan(work, *rest)
    elif phase == "blocks":
        row = phase_blocks(work, int(rest[0]), int(rest[1]), 100, *rest[2:])
    else:
        raise SystemExit(f"unknown phase {phase}")
    row.update(cgroup_limits())
    print(json.dumps(row))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        _main(sys.argv[2:])
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_300_000
        with tempfile.TemporaryDirectory() as td:
            for row in run(n, Path(td)):
                print(json.dumps(row))
