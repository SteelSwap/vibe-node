# The live KESAfterEndOCERT case: Haskell's answer, and vibe before M7.7.13 (M7.3.9d)

`kes_period_past_max` (M7.3.9d, VNODE-683) is the injector's case for
`KESAfterEndOCERT`, the one `PraosValidationErr` of M7.3.9's crafted set that
had no live case. The re-signing chain cannot carry it, because every slot
there is in KES period 0. So the step forges its own chain when it starts
(`infra/devnet/README.md`, "The KES-end case (M7.3.9d)"). The chain has 20
slots a KES period, 4 evolutions, f = 0.5 and 80 slots, so db-synthesizer
forges only in KES periods 0-3. The case copies the chain's last header into
slot 80, the first slot of KES period 4. It fixes the block number and
previous hash, keeps the body and leaves the signatures stale.

The run was on the devnet host on 2026-12-31, under the devnet lock
(`devnet-run`, long slot, no image build). It ran the step's command alone
(`battery_steps/injector.sh` with the step's environment), not through
`battery.sh`: a long-slot battery builds `devnet-init` and `vibe-node` first,
and this run used only the images already on the host. Both victims are fresh,
with the injector as their only peer.

The vibe image is a scratch build, not a main commit: revision `8be551d1`
contains the C2 train head `0b492999` and later work, most of it since merged
to main (M7.2.8b/c's DB marker among it). The only commits in it that are not
on main are M7.0.6c's devnet tooling (`killcheck.py`, `chaos.py` in
vibe-tools) and scratch battery files, none of them node code. It does not
hold M7.7.13. The results commit's message calls `8be551d1` "the C2 train
head": it contains that head and is not it.

| Directory | Injector commit | vibe victim | Judged | Result |
|---|---|---|---|---|
| `kes-after-end` | `54603ece` | `vibe-devnet-vibe-node:local`, revision `8be551d1` (contains the C2 train head `0b492999`; `sha256:2c725fb70675`) | `--after-c2` | 1 expected-pending |

`runs.json` also lists an earlier attempt that was void. It forged at the
profile's f = 0.05, and its 80 slots held a few blocks, all still in the
VolatileDB (k = 5), so `block_chain.py`, which keeps only the ImmutableDB,
listed none ("db-analyser listed no blocks"). The genesis with
`slotsPerKESPeriod` 20 and `maxKESEvolutions` 4 was accepted there and again
here. `create-env`, `init_env.py`, db-synthesizer and both victims all ran on
it.

## What each side said

| | Haskell 11.2.4 | vibe (C2 train, before M7.7.13) |
|---|---|---|
| Rejection | `KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4` in `ChainSync.Client.Exception`, a `HeaderError (HeaderProtocolError (HardForkValidationErrFromEra ...))` for the header at slot 80 | `KESAfterEndOCERT(current_period=4, ocert_start_period=0, max_kes_evolutions=4)` in ChainDB's `InvalidBlock` (`ExtValidationErrorHeader HeaderProtocolError HardForkValidationErrFromEra CONWAY`) |
| Where | the ChainSync client, on the header, before any fetch (`invalid_block_fetched` false) | ChainDB, after block-fetch fetched the block (`invalid_block_fetched` true) |
| Connection | dropped after the crafted header (`Net.Mux.Remote.ExceptionExit`, then `ConnectionHandler.Error` `ShutdownPeer`) | kept |
| Tip | block 35, slot 68 (`a6f03ca3...`), the crafted block's parent | the same block |

The field order is the constructor's at the ouroboros-consensus pin 88ae3dbc:
current period, opcert start period, maximum evolutions (Praos.hs:360-363,
raised at Praos.hs:637). The two victims agree on the verdict, the class and
the tip. They differ on the connection: Haskell's ChainSync client validates
the header and drops the peer, and this run's vibe had no ChainSync header
validation: M7.7.13 (VNODE-574) merged after it, in #360. The judge records that difference as
expected-pending. Re-judged here with `--landed M7.7.13`, the same records
fail on the connection alone. M7.3.9g re-judges this case on M7.7.13's
acceptance run.

The case waited for its `not_before` (a second after slot 80's onset): the
Haskell run started 21 s before it. The chain's `systemStart` (21:21:10Z) came
12 s after the Haskell case started (21:20:58Z), after create-env,
db-synthesizer and `live-cases` had run. Without the wait the victim would
have started before the chain's `systemStart`, and every header, the honest
prefix first, would have reached it far more than the 2 s `defaultClockSkew`
ahead of the wall clock (InFutureCheck.hs:206-207). That is the ChainSync
client's in-future check (`FarFutureHeaderException`), not the KES window.
This is what the code says would happen; it was not run.

Files: `summary.json` and `marks.json` are the step's judge. Re-judged with
this commit's judge, they are the same. `cases/<victim>/kes_period_past_max.json`
is each victim's `result.json`. `live/chain.json` is the forged chain's
listing: 36 immutable blocks, slots 4-68. `live/devnet.json` is its
environment summary (the KES knobs and f). `live/kes_period_past_max.json`
is the case row with the crafted block. `haskell-kes-after-end.log` and
`vibe-kes-after-end.log` are the victims' log lines that name the
constructor; the container ID is replaced by `<container>`.

## Reproduce

```
infra/devnet/devnet-run --purpose "M7.3.9d injector" --duration 1h --exclusive \
    -- env COMPOSE_PROFILES=vibe infra/devnet/scripts/battery.sh infra/devnet/batteries/injector-live.toml
```

Or, as here, the step alone, with the images already on the host:

```
infra/devnet/devnet-run --purpose "M7.3.9d injector" --duration 30m -- bash -c '
  export COMPOSE_FILE=infra/devnet/docker-compose.yml:infra/devnet/injector/docker-compose.injector.yml
  export INJECTOR_LIVE=1 INJECTOR_LIVE_SLOTS=80 INJECTOR_CASES=kes_period_past_max
  export INJECTOR_LIVE_CHAIN_ARGS="--slots-per-kes-period 20 --max-kes-evolutions 4 --active-slots-coeff 0.5"
  export INJECTOR_TIMEOUT=300 INJECTOR_AFTER_C2=1
  DEVNET_LOG_DIR=$DEVNET_LOG_DIR/$PROJECT.injector-kes infra/devnet/scripts/battery_steps/injector.sh'
```
