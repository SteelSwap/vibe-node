# M7.0.6b live check: the long and the short devnet slot side by side

Plane VNODE-642. Run on the devnet host on 2026-12-24 (UTC), through
`infra/devnet/devnet-run` only, from commit `0cb0d7c3548a` of branch
`m7.0.6b-devnet-short-slot`. Both locks were free when the check started.
Every run was keyless (two Haskell 11.2.4 block producers, no vibe-node). The
files here are excerpts of each run's console output: the lock lines, the
checks and the timestamps. The compose progress output is left out, and the
lock directory is written as `$VIBE_DEVNET_DIR`.

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 02:50:52 to about 02:55:30 | smoke, then held until the marker of run 4 | long | `run-long.log` | smoke ok; 2 containers up after the smoke (02:52:11) and still 2 after the short runs (02:55:26); exit 0 |
| 2 | 02:52:06 to 02:53:14 | `smoke.sh` with `TIMEOUT=420`, `--duration 10m` | short | `run-smoke.log` | smoke ok, all five checks; exit 0 |
| 3 | 02:53:33 to 02:54:44 | overrun: two Haskell nodes, then a loop that ignores TERM; `VIBE_DEVNET_SHORT_MAX=60`, `VIBE_DEVNET_SHORT_GRACE=10` | short | `run-overrun.log` | stopped at the limit: TERM at 60 s, KILL 10 s later (exit 137), then the normal teardown |
| 4 | 02:55:02 to 02:56:55 | two Haskell nodes; sets a marker that ends run 1, then counts its own containers every 5 s for 90 s | short | `run-s3.log` | 2 containers before, during and after run 1's teardown (from about 02:55:26); exit 0 |

What it shows:

1. **Two devnets at once.** The long run held `LOCK` and the short runs held
   `short/LOCK` at the same time. Each `HOLDER` line names its own run, and
   the short one also says `slot=short`. Both smoke checks passed on their own
   devnets: tips agreed, both pools forged, the era was Conway and the
   header protocol version was 11.6.
2. **The short slot's sweeps leave the long devnet alone.** Three short runs
   each swept at start and at teardown while the long devnet was up. The long
   run counted its containers after its smoke and again after all three: 2
   and 2. Its node still answered `query tip` (block 86, epoch 4).
3. **The long slot's teardown leaves a short devnet alone.** Run 1 ended
   while run 4's devnet was up. Its teardown ran `compose down` and the long
   sweep (every `^vibe-devnet-` name). Run 4 counted 2 containers at every
   5-second sample through that teardown and at its end.
4. **The limit is enforced.** The overrun run's command ignored TERM, so the
   KILL after the grace stopped it 70 s after it started. The teardown then
   removed its devnet and freed the short slot (`short/HOLDER` empty), while
   the long run went on.
5. **No builds in the short slot.** Every short run used the images already on
   the host, and the log names each one with its image ID:
   `vibe-devnet-init:11.2.4` = `sha256:538ec180…` and the pinned
   `vibe-node/haskell-oracle:11.2.4` = `sha256:9ae7695c…`.

**Leftovers.** At 02:57:08 the host had no container, volume or network
named `vibe-devnet-*` or `vibe-devshort-*`. Both `HOLDER` and both `QUEUE`
files were empty, no run directory of these runs was left in `runs/` or
`short/runs/`, and the marker file was gone.

The same properties, plus the m7.0.6 `host-run.sh` that older branches ship,
the `--exclusive` ordering and the preflight hook, are covered without Docker
by `tests/conformance/devnet_lock/`. `--exclusive` and `VIBE_DEVNET_PREFLIGHT`
were not run live in this check.

## Re-check after the adversarial review

The review (commit `a0537dd0c367`) changed the short-slot docker wrapper, the
queue wait, which descriptors a command inherits and the preflight's output.
One more short-slot run checked the wrapper against the real compose file and
`smoke.sh` on the devnet host, on 2026-12-24 (UTC), with both locks free at
the start (`run-review-recheck.log`; image creation times are left out of
the excerpt):

| Time (UTC) | Run | Slot | Result |
|---|---|---|---|
| 04:42:55 to 04:44:17 | a command that checks it holds no lock descriptor, starts a detached `docker run -d` container without a name, tries `docker compose -p vibe-devnet-recheck`, then runs `smoke.sh` with `TIMEOUT=420` | short | no lock descriptor in the command; the container was named `<project>-run-...`; the other project was refused; smoke ok, all five checks; exit 0 |

**Leftovers.** At 04:44:39 the host had no container, volume or network
named `vibe-devnet-*` or `vibe-devshort-*` (the detached container was
removed by the teardown's sweep), both `HOLDER` and `QUEUE` files were empty
and both run directories were empty.

## Follow-ups: per-commit image tags and `--require-image-commit`

Plane VNODE-642 (follow-ups on branch `m7.0.6b-short-slot-followups`). Run on
the devnet host on 2026-12-24 (UTC), through `infra/devnet/devnet-run` only,
with both locks free at the start of each run. Every run was keyless and
started no node: the long runs only built the two repo-built images, the
short run only resolved and checked them and ran `pytest --version` in the
test image. In the excerpts the session label is written `<session>`, the
lock directory `$VIBE_DEVNET_DIR`, and image creation times are left out.

| # | Time (UTC) | Run | Slot | Commit | File | Result |
|---|---|---|---|---|---|---|
| 1 | 06:05:11 to about 06:06:20 | `docker compose ... build vibe-node devnet-tests` | long | `66354fcc3add` | `run-tags-long-first.log` | both images built, labelled and tagged `:66354fcc3add`; two faults found (below); exit 0 |
| 2 | 06:08:37 to 06:08:46 | the same build | long | `d08258f36fd4` (fix 1) | `run-tags-long.log` | tagged `:d08258f36fd4`; unlabelled images now print as such; retention ran (2 tags, nothing to remove); exit 0 |
| 3 | 06:11:25 to 06:11:34 | the same build | long | `b25f11f9a7bc` (fix 2) | `run-tags-long.log` | tagged `:b25f11f9a7bc`; exit 0 |
| 4 | 06:11:43 to 06:11:50 | `--require-image-commit`: `config --images`, `build` (checks only), `run --rm -T devnet-tests --version` | short | `b25f11f9a7bc` | `run-require-pass.log` | compose resolved `:b25f11f9a7bc` for both images, each carried that revision; `pytest 9.0.2`; exit 0 |
| 5 | 06:11:51 to 06:11:56 | the same, `--ref 5779f54b` (the branch's first commit, never built) | short | `5779f54b087d` | `run-require-refuse.log` | refused before the lock, 6 s after the call including the ship: neither `:5779f54b087d` image is on the host; exit 2 |

What it shows:

1. **A long build labels and tags.** Each build left `<repo>:local` and
   `<repo>:<commit12>` on the same image ID, labelled
   `org.opencontainers.image.revision=<full commit>` (read back with `docker
   image inspect`).
2. **A short run can require its commit's images.** Run 4 used
   `vibe-devnet-vibe-node:b25f11f9a7bc` and `vibe-devnet-tests:b25f11f9a7bc`
   (not `:local`); its `HOLDER` line named `image=b25f11f9a7bc`, which
   retention spares. Run 5, for a commit no long run had built, refused at
   once, without queueing or taking the short lock.
3. **Two faults the stub docker had hidden, found by run 1 and fixed:**
   docker prints a missing label read with a bare `{{index}}` as `<no
   value>` (now read inside `{{with}}`: "unlabelled"; the check could not
   pass on it either way), and docker printed `.Created` with the host's UTC
   offset, which the first `sortable()` refused, so retention skipped both
   repositories (it failed safe: nothing removed). Run 2 then showed a third:
   its `vibe-devnet-vibe-node` image came wholly from the build cache (only
   the label differed) and kept run 1's creation time, so creation time
   cannot tell which tag is newest. Retention now orders by docker's last
   tag time. The stub docker reproduces all three, and each fix has a test
   that failed before it.

**Left on the host** at 06:12:06: for each of the two repositories, `:local`
(the image of `b25f11f9a7bc`) and the per-commit tags `66354fcc3add`,
`d08258f36fd4` and `b25f11f9a7bc`, each on an image labelled with that
commit. No tag was removed (3 per repository, under the 5 kept). The two
images `:local` named before run 1 lost that tag to run 1's build, as every
long build's images do. The other image entries on the host did not change
in number from the end of run 1 to the end of run 5 (94, 29 of them
tagged; counted, not compared by ID). No
container, volume or network named `vibe-devnet-*` or `vibe-devshort-*`,
both `HOLDER` and `QUEUE` files empty, and no run directory left.

Retention's removals (7 tags to the 5 newest, in-use tags spared, no other
repository, no `--force`, no prune), the exclusive run's descriptors and
the wrapper's label check are covered without Docker by
`tests/conformance/devnet_lock/`; none of them was exercised live here.

### Review re-check (read-only)

The adversarial review of the follow-ups (commit `ddb76602e411`, which also
makes the short-slot docker refuse `tag`, `load`, `import` and `commit`) ran
one more short run on 2026-12-24 at 07:17:58 to 07:18:05 UTC, with both
locks free at the start (`run-review-readonly.log`). It built, pulled and
started nothing, and changed no tag:

- **Last tag times are recorded per image on the host.** Each per-commit
  image had a last tag time of its own, in the order the three long runs
  tagged them, while all three `vibe-devnet-vibe-node` images had the same
  creation time. This is what retention's ordering relies on. (The times
  carry the host's offset and are left out of the log.) The time belongs to
  the image, not the tag: `:local` and `:b25f11f9a7bc` name one image and
  show one time.
- **Labels are read back intact.** Every per-commit tag's image carried the
  full commit it is named after.
- **The short slot cannot tag.** `docker tag vibe-devnet-tests:local
  vibe-devnet-tests:reviewprobe` was refused by the wrapper (exit 3), and no
  such tag was on the host afterwards.
- **Compose names the repo-built images plainly** (`vibe-devnet-tests:local`,
  not `docker.io/library/...`). The wrapper's new name normalisation is a
  safeguard for other spellings and changes nothing here.

The image list matched the one left after run 5 (above). The run created
no container, volume or network, and its teardown swept the short slot's.
