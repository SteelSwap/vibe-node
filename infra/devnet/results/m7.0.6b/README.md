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

## Follow-ups part 2: no lock descriptor in any child, the init image's tag, no removals

Plane VNODE-642 (follow-ups part 2 on branch `m7.0.6b-short-slot-followups`).
Run on the devnet host on 2026-12-24 (UTC), through `infra/devnet/devnet-run`
only, from commit `f239fa482d57`, with both locks free at the start of each
run. Every run was keyless and started no node. In the excerpts the session
label is written `<session>`, the lock directory `$VIBE_DEVNET_DIR`, the
container, volume and network counts `<n>`, and run 2's own `host-run.sh`
command line is cut to its program.

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 15:34:15 to 15:36:02 | the normal build path (`compose build devnet-init`, `devnet-tests`, `vibe-node`), then `sleep 120` left in a session of its own | long | `run-fu2-long.log`, attempt 1 | all three built and labelled `f239fa48…`, tagged `:f239fa482d57` by the teardown; the command had fds 7, 8 and 9 closed; exit 0 |
| 2 | 15:36:02 to 15:36:11 | `--no-wait`, started as run 1 exited | long | `run-fu2-long.log`, attempt 1 | took the long lock at once (15:36:10); `lsof` named only its own `host-run.sh` as holder; the probe for the sleep (pgrep) found none, so this pair does not show the sleep alive |
| 3 | 15:36:35 to 15:36:46 | run 1 again, the sleep renamed (`exec -a vibe-devnet-leftover`) so `ps` can find it | long | `run-fu2-long.log`, attempt 2 | builds from the cache, labelled and tagged as before; exit 0 |
| 4 | 15:36:46 to 15:36:54 | run 2 again | long | `run-fu2-long.log`, attempt 2 | took the long lock 7 s after run 3 exited (15:36:53, the ship included) while the sleep was still running in its own session, with no lock file among its descriptors; `lsof` named one holder, a `bash` (run 4's `host-run.sh`; in run 2 its full command line showed that); exit 0 |
| 5 | 15:37:28 to 15:37:37 | the wrapper: `docker rmi`, `docker --context default rmi`, `docker image prune`, `docker compose up --scale haskell-node-1=2` | short | `run-fu2-short.log` | each refused with exit 3, naming the subcommand; the image-ID digest and the container, volume and network counts were the same before and after; `compose config --images` still answered; exit 0 |

Two earlier calls (15:33:52 and 15:34:00) exited 127 at once: their command
named a script that was not in the shipped tree. They built nothing and
held each lock for about a second.

What it shows:

1. **A process a long command leaves behind no longer keeps the long slot.**
   The left-behind `sleep 120` got every descriptor the command had, and the
   command had none of fds 7, 8 and 9. The next long run took the lock
   without waiting (`--no-wait` would have given up otherwise) about 110 s
   before the sleep ended, and the sleep held no lock file. During the next
   run only that run's own `host-run.sh` held `LOCK`.
2. **The init image is labelled and tagged.** `vibe-devnet-init:11.2.4` now
   carries `org.opencontainers.image.revision=<full commit>`, and the
   teardown tagged the same image `vibe-devnet-init:f239fa482d57`.
   `vibe-devnet-init:11.2.4` stayed in place for every caller (compose
   resolved `devnet-init` to it in run 5). The other two images were tagged
   as before.
3. **The short slot cannot remove, prune or scale.** Each attempt was refused
   by the wrapper before docker saw it, with the global option too, and the
   host's images, containers, volumes and networks did not change. The
   targets were an absent image, a prune filter that matches nothing and the
   run's own project, so nothing would have changed even past the wrapper.
4. **A rebuild of the same commit moves the tags.** Run 3 rebuilt all three
   images from the cache, and each came out with a new image ID (the init
   image `3ea1101c…` in run 1, `3efa1f7c…` in run 3). The teardown moved
   `:<commit12>` to the new image, so run 1's three images were left
   without a tag on the host. No retention or prune removes such images:
   the long slot never prunes. Run 1's build also took `:local` and
   `vibe-devnet-init:11.2.4` from the images that held them before, as every
   build does.

**Tags left on the host** at 15:37:37 (run 5's listing):
`vibe-devnet-init`: `11.2.4` and `f239fa482d57` (one image);
`vibe-devnet-tests` and `vibe-devnet-vibe-node`: `local` and `f239fa482d57`
(one image each), and `66354fcc3add`, `b25f11f9a7bc` and `d08258f36fd4`, each
on an image labelled with that commit. Retention removed nothing (4
per-commit tags or fewer per repository, under the 5 kept). No container,
volume or network named `vibe-devnet-*` or `vibe-devshort-*` was left by
these runs (the teardowns swept both prefixes).

Retention's removals in the init repository, the descriptors of every other
program `host-run.sh` starts (`sed`, `grep`, `flock`, ...), and the other
refused forms (`image rm`, every other prune, `compose scale`, `create
--scale`, `down --rmi`) are covered without Docker by
`tests/conformance/devnet_lock/`.

### Part 2 review (no live run)

The adversarial review of part 2 found two spellings the wrapper let
through, both checked against the docker CLI's own help and parser on the
local machine and fixed with failing tests first:

* `docker image rmi`: docker's third alias of `image rm` (its help lists
  `docker image rm, docker image remove, docker rmi`) removed an image.
  It is refused with the other removals.
* compose's hidden, deprecated `--workdir DIR` (an alias of
  `--project-directory`) takes a value, and the wrapper read `DIR` as the
  subcommand. `compose --workdir . up --scale x=2`, `scale` and `down --rmi`
  went through, and so did `up --build`, `watch` and a `-p` naming another
  project (the last three since the short slot's first version). Both of the
  wrapper's lists of compose options that take a value now name it.

No live behaviour was in doubt (both fixes only refuse more), so the review
made no run on the devnet host.

## Follow-ups part 3: only the run's own project, an option allowlist, the dangling count

Plane VNODE-642 (follow-ups part 3 on branch `m7.0.6b-short-slot-followups`).
Run on the devnet host on 2026-12-24 (UTC), through `infra/devnet/devnet-run`
only, from commit `cf61405673c4`, with both locks free and no `vibe-dev*`
container, volume or network on the host at the start. Both runs were
keyless and started no node; the only containers were `sleep`s on the init
image. In the excerpts the session label is written `<session>` and the lock
directory `$VIBE_DEVNET_DIR`; each run's script is summarised on its first
line.

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 18:07:36 to 18:08:06 | `compose run -d` of the `probe` service, so its project has a container, a volume (`_env`) and a network (`_default`), all three labelled with the project; then it waits until a short run's container has come and gone | long | `run-fu3-long.log` | its container stayed `running` from 18:07:45 with 0 restarts, and its volume and network stayed, through run 2; the teardown printed `79 untagged vibe-devnet-* images on the host (not pruned): vibe-devnet-vibe-node 12, vibe-devnet-tests 23, vibe-devnet-init 44`; exit 0 |
| 2 | 18:07:52 to 18:08:05 | while run 1 held its objects: `rm -f`, `stop`, `kill`, `-D container kill <ID prefix>`, `--log-level=info container rm -f <8-digit ID prefix>`, `volume rm`, `network rm` and `network disconnect` of run 1's objects, `stop` of a missing container, `--context default ps`, `compose --env-file /dev/null ps`; then `stop`, `rm`, `kill`, `container rm -f <ID prefix>`, `volume rm` and `network rm` of its own objects | short | `run-fu3-short.log` | each of the first eleven refused with exit 3, naming the object and its project (or that it does not exist), or the option; the digest of every container (ID and state), volume and network not of the short project was `2a10d25e6dfe73fc` before and after; each of its own six passed (exit 0) and left none of its objects; exit 0 |

What it shows:

1. **A short run cannot touch another run's objects.** Every removal or
   control of the long run's container, volume and network was refused by
   the wrapper before docker saw it, by name and by ID prefix, with docker's
   allowlisted options in front. The wrapper read the owner from docker's
   own label (`com.docker.compose.project`) through `inspect`, which is why
   the ID prefixes resolved to the long run's project. The long run saw its
   container still running, unrestarted, with its volume and network in
   place; nothing outside the short project changed (the digest).
2. **The run's own objects still go.** The container from `compose run`
   (labelled by compose), the container from a plain `docker run` (named
   and now labelled by the wrapper), the project's volume and its network
   were stopped, killed and removed, by name and by ID prefix.
3. **Options off the allowlist are refused**, docker's (`--context`) and
   compose's (`--env-file`), naming the option.
4. **The dangling count is read-only.** 80 untagged images were on the host
   before and after the runs. 79 are counted: they carry a `vibe-devnet-*`
   compose project and one of the five services that build the three
   repositories. The 80th has no compose labels, only a revision label with
   the cardano-node commit (the one the toolbox image carries), so nothing
   on it says it was one of the tree's builds, and it is not counted. Nothing was
   pruned or removed. Before the runs a read-only listing had shown the
   same split (12, 23 and 44 per repository), and that the revision label
   alone cannot tell the tree's builds apart: the init images inherit the
   toolbox image's.
5. **Nothing was left behind.** After both runs no `vibe-dev*` container,
   volume or network was on the host, and both `HOLDER` files were empty.

The other restricted commands (`restart`, `pause`, `unpause`, `start`,
`update`, `rename`, `exec`, `attach`, `cp`, `network connect`), unlabelled
objects, every allowlisted option form, every docker call of the documented
short-run examples, and the absence of the count in a short teardown are
covered without Docker by
`tests/conformance/devnet_lock/test_short_slot_own_project.py`. So is the
one rule added after these runs, in the self-review: a `rename` of the run's
own container must keep the `<project>-` prefix, or the container would
leave the teardown's sweep (which goes by name). It only refuses more, so it
made no new live run.

## Follow-ups part 3, adversarial review: compose down -v, exec option clusters, contexts

The review of part 3 (Plane VNODE-642, same branch) found four holes and
closed them in `9f2ed21f464d` (README, "Only the run's own project"), each
with a failing Docker-free test first. One live re-check followed, on the
devnet host on 2026-12-24 (UTC), through `infra/devnet/devnet-run` only, from
that commit, with both locks free, no `vibe-dev*` container, volume or
network on the host, and docker's current context `default`. Both runs were
keyless and started no node. Excerpts as above (`<session>`,
`$VIBE_DEVNET_DIR`).

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 19:12:38 to 19:13:42 | `compose run -d` of the `probe` service (container, `_env` volume, `_default` network, all labelled with its project); waits until a short run's container has come and gone | long | `run-fu3-review-long.log` | its container stayed `running` with 0 restarts and its volume and network stayed through run 2; the teardown printed the same `79 untagged vibe-devnet-* images ... (not pruned)` split as part 3's run; exit 0 |
| 2 | 19:13:18 to 19:13:30 | while run 1 held its objects: writes `other-volume.yml`, whose one volume says `name: <run 1's _env volume>`; the real docker's `compose --dry-run ... down -v` of it; through the wrapper `compose down -v` and `down --volumes --remove-orphans` of it, `exec -ie <own container> <run 1's container> true`, the same with `-de` and `--future-opt`, `context use default`; then `context ls`, `exec -ie A=1 <own container> true`, `compose down` of that file and `compose down -v` of its own project | short | `run-fu3-review-short.log` | the real docker's dry run printed `Volume <run 1's _env> Removing ... Removed` (compose 2.35.1 there removes it by name: the hole); through the wrapper each of the six was refused with exit 3, naming the volume and its project, the container and its project, the unknown option, or the context; the digest of everything not of the short project was `e0c51c0f2584c7b5` before and after, and run 1's volume was still present; the four allowed commands passed (exit 0); exit 0 |

What it shows:

1. **The compose-file hole was real on the devnet host's compose too.**
   compose 2.35.1 would remove another run's volume when a short run's own
   `compose down -v` names it in a compose file (the dry run, which removes
   nothing, printed the removal). The wrapper now refuses it, naming the
   volume and its project. Its own `compose down -v` still passes the
   wrapper: compose left the `compose run` container and its volume and
   network ("still in use", compose's own behaviour for a one-off
   container), and the teardown's sweep removed them.
2. **exec finds its container as docker does.** With the run's own
   container given as `-e`'s value in a cluster (`-ie`, `-de`), docker's
   container is the long run's; the wrapper names that one and refuses. An
   option it does not know is refused, naming it. `exec -ie A=1 <own>`,
   which the part-3 parser had refused, passes.
3. **Contexts stay as they are.** `context use` is refused; `context ls`
   passes, and the current context was `default` afterwards.
4. **Nothing was left behind**: no `vibe-dev*` container, volume or network
   after both runs, both `HOLDER` files empty, and 80 untagged images on
   the host afterwards, as before part 3's runs (none pruned).

## Follow-ups part 4: what a short run creates, its own project variable, the docker client settings

Plane VNODE-642 (Elder's decisions 1 and 4 of 2026-12-24, same branch; README,
"What a short run creates" and "The run's project and the docker client
settings"). Run on the devnet host on 2026-12-24 (UTC), through
`infra/devnet/devnet-run` only, from commit `ea93ec4f387d`, with both locks
free, both queues empty and no `vibe-dev*` container, volume or network on
the host at the start, and docker's current context `default`. Both runs
were keyless and started no node; the only containers were `sleep`s on the
init image. Excerpts as above (`<session>`, `$VIBE_DEVNET_DIR`).

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 19:59:07 to 20:01:47 | a container (`docker run -d` of a `sleep`), a volume and a network, each named `<project>-...`; their state, then 150 s while run 2 goes, then their state again | long | `run-fu4-long.log` | the container stayed `running` from 19:59:16 with 0 restarts, and the volume and the network stayed, through run 2; the teardown printed the same `79 untagged vibe-devnet-* images ... (not pruned)` split as part 3's runs; exit 0 |
| 2 | 20:00:01 to 20:00:10 | through the wrapper: `volume create` of `<project>-vol-a` and `<project>_vol-b`, an unnamed `volume create`, `network create` of `<project>-net-a` and `<project>_net-b`, `docker run -d` with a new `-v <project>-runvol:/x` and a new `--mount type=volume,source=<project>_mountvol`, `network rm` of its own `_net-b`; then `volume create` and `network create` of unprefixed names, `volume create` with another project's label, `docker run` with a new unprefixed `-v` and `--mount` volume, `DOCKER_CONTEXT=default` and `DOCKER_CONTEXT=elsewhere`, and `PROJECT`/`COMPOSE_PROJECT_NAME` set to another project | short | `run-fu4-short.log` | the seven allowed commands passed (exit 0), the unnamed volume was named `<project>-vol-<pid>-<n>`, and the created volume and network carried `com.docker.compose.project=<project>`; the eight others were refused with exit 3, naming the name, the label, the volume or the variable (never its value), and none of the refused objects was on the host afterwards; the digest of every container, volume and network not of the short project was `d6d49c40377cd743` before and after; exit 0 |

What it shows:

1. **Creation stays inside the sweep.** Every volume and network the short
   run could create carried the run's prefix: by name, by the wrapper's
   generated name for an unnamed volume, and for the two volumes `docker
   run` made from `-v` and `--mount`. Before the teardown the run had five
   volumes and one network of its own (the sixth object, `_net-b`, it had
   removed itself, by the label the wrapper stamped); after it, the host had
   no `vibe-dev*` container, volume or network.
2. **Unprefixed names are refused before docker sees them**, for `volume
   create`, `network create` and the named volumes of `docker run` (`-v`
   and `--mount`), so nothing outside the run's prefix was created (checked
   by name afterwards). A label that names another project is refused.
3. **A changed `PROJECT` redirects nothing.** With `PROJECT` and
   `COMPOSE_PROJECT_NAME` set to another project, `volume create` of that
   project's name was still refused against the run's own project, which
   the wrapper read from `VIBE_SHORT_SLOT_PROJECT` (it matched the run's
   project).
4. **The docker client settings are held.** `DOCKER_CONTEXT` was unset when
   the slot started (recorded `unset`); `DOCKER_CONTEXT=default`, the very
   context in use, was refused all the same (set where it was unset), as
   was `DOCKER_CONTEXT=elsewhere`, each message naming the variable only.
   The current context was still `default` afterwards.
5. **Nothing outside the short project changed** (the digest), and the long
   run's container, volume and network were untouched.
6. **Nothing was left behind**: no `vibe-dev*` container, volume or network
   and no `free-*` volume or network on the host afterwards, all four
   `HOLDER` and `QUEUE` files empty, and no run directory left in
   `short/runs/`.

A changed or unset `DOCKER_HOST` or `DOCKER_CONFIG`, an empty value, a
missing record, the sub-project of `tipmon-check.sh`'s `TIPMON_SUFFIX`, the
options `volume create` and `network create` know, bind mounts, anonymous
volumes, existing volumes, short option clusters (`-itv NAME:PATH`) and a
short teardown that leaves nothing of what a run created are covered
without Docker by `tests/conformance/devnet_lock/test_short_slot_creation.py`.

## Follow-ups part 4: adversarial review

Plane VNODE-642, same branch (infra/devnet/README.md, "What a short run
creates"). The review looked for ways to make a short run leave an object
the teardown misses, to redirect the own-project checks, to get past the
`DOCKER_*` check, and for a refusal that prints a host or a path. It found
five holes and closed each with a Docker-free failing test first
(`tests/conformance/devnet_lock/test_short_slot_creation.py`, "adversarial
review of part 4"; 28 cases failed before the fixes):

| # | Hole | Fix |
|---|---|---|
| 1 | A new volume or network name passed the prefix check with any characters. docker 28 accepts a network called `<project>-sp <project>-sq` (run 2 below), and the sweep split `network ls` into words: a network called `<prefix>a b` made it remove a network `b`, anyone's | new names use only `[A-Za-z0-9_.-]`; the sweep reads one name per line and passes it whole |
| 2 | `--mount` was split on every comma, but docker reads it as one CSV record: in `src=X,"dst=/x,type=bind"` the quoted field keeps its comma, docker makes the volume `X` (run 2), and the wrapper took it for a bind mount | the wrapper reads the record as Go's `encoding/csv` does; a stray quote is refused |
| 3 | `compose run --name X` named a one-off container outside the sweep, and under a sub-project outside the teardown's `compose down` too | the name must start with `<project>-`, as `docker run --name`'s must |
| 4 | an anonymous volume (`-v /data`, a `--mount` with no source, an image's `VOLUME`) has a random name, so it outlived its container: the sweep's `rm -f` and the run's own `docker rm` left it | the wrapper passes `docker rm` (and `container rm`/`remove`) of the run's own container on with `-v`, and the sweep removes containers with `rm -f -v` |
| 5 | a refused short option with an attached value (`-Hssh://...`, `-cNAME`) printed the value | the message names the option only |

The project variable and the `DOCKER_*` check held: `PROJECT`,
`COMPOSE_PROJECT_NAME`, compose's `.env` and `name:` (compose's `-p` wins
over both, and with neither `-p` nor `COMPOSE_PROJECT_NAME` the wrapper
refuses), `env -u` (a missing record or variable is refused), a subshell,
and a script that sets `VIBE_SHORT_SLOT_PROJECT` to another short project
(only one short run at a time, and the pattern keeps it in
`vibe-devshort-`) redirect nothing to another slot. An empty value of a
`DOCKER_*` variable counts as set, so it is refused where the slot had it
unset, and no `DOCKER_*` refusal prints a value. What the review left as
limits or questions is in the README's list of limits (`HOME`, `PATH`
tricks, compose's own anonymous volumes).

Run on the devnet host on 2026-12-24 (UTC), through `infra/devnet/devnet-run`
only, from commit `02e856d0e29f`, with both locks free, both queues empty
and no `vibe-dev*` container, volume or network on the host at the start.
Both runs were keyless and started no node. Excerpts as above
(`<session>`, `$VIBE_DEVNET_DIR`, `$VIBE_DEVNET_REAL_DOCKER`).

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 21:33:27 to 21:33:59 | waits until run 2 has written its list of objects and released the short lock, then checks each of them and counts the `vibe-devshort-*` objects | long | `run-fu4r-long.log` | both anonymous volumes, the volume made through docker's CSV reading, the network with a space in its name and the detached container were gone after run 2's teardown; no `vibe-devshort-*` container, volume or network; the short `HOLDER` and `QUEUE` empty; exit 0 |
| 2 | 21:33:44 to 21:33:54 | through the wrapper: `network create` and `volume create` of names with a space, `docker run --mount src=<unprefixed>,"dst=/x,type=bind"`, `compose run --name <unprefixed>`, `docker -H<value> ps` (each refused); `compose run --name <project>-cr`, a detached `docker run -v /data`, and `docker create -v /data` then `docker rm` (each allowed); then, through the real docker and with names that carry the run's prefix, left for the teardown: `network create` of a name with a space and `docker run --rm --mount src=<project>-csv,"dst=/x,type=bind"` | short | `run-fu4r-short.log` | the five refusals exited 3, the `-H` one naming only `-H`; the three allowed commands exited 0, and `docker rm` took the created container's anonymous volume with it; docker 28.1.1 created the network with a space and the volume `<project>-csv`, so holes 1 and 2 were real; no refused object was on the host; exit 0 |

What it shows:

1. **The holes were real on docker 28.1.1**: a network name with a space
   is accepted, and `--mount` is read as CSV, so a quoted `type=bind`
   does not make a bind mount.
2. **The fixed wrapper refuses them** before docker sees them, and
   `compose run --name` outside the prefix too; `-H`'s value is not
   printed.
3. **The fixed teardown removes what the probes left**: the network with
   a space (one name, not two words), the volume from the CSV mount, the
   detached container and its anonymous volume (`rm -f -v`); the other
   anonymous volume went with the run's own `docker rm`.
4. **Nothing outside the short project changed**: the digest of every
   container, volume and network whose name is not a short project's was
   `d29f31f220aef7f3` before the run and again after both teardowns (read
   on the host afterwards, read-only). Inside the run the digest differed
   while the run's anonymous volume (a 64-hex name) was on the host.

## Follow-ups part 4: the sweep by compose project label

Plane VNODE-642, the last item of part 4 (Elder's decisions of 2026-12-24:
the label sweep, `<project>-<suffix>` sub-projects as the run's own, the
sweep's changes in both slots, and the documented limits; README, "The
sweep by compose project label" and "What the wrapper keeps, and its
limits"). The Docker-free tests came first
(`tests/conformance/devnet_lock/test_label_sweep.py`: 11 of its 12 teardown
cases failed against the previous `host-run.sh`, and the 4 refusal cases of
`compose run -v` against the previous wrapper).

Run on the devnet host on 2026-12-25 (UTC), through `infra/devnet/devnet-run`
only, from commit `28730dec3c90`, with both locks free, all four `HOLDER`
and `QUEUE` files empty and no `vibe-dev*` container, volume or network on
the host at the start (docker 28.1.1, compose 2.35.1 there). All three runs
were keyless and started no node; the only containers were `sleep`s on the
init image. Excerpts as above (`<session>`, `$VIBE_DEVNET_DIR`,
`$VIBE_DEVNET_REAL_DOCKER`; `<project>` and `<tag>` are the run's project and
the script's `free-ls-<pid>` or `free-ll-<pid>`, names without the run's
prefix).

| # | Time (UTC) | Run | Slot | File | Result |
|---|---|---|---|---|---|
| 1 | 03:03:23 to 03:04:27 | a container `<project>-keep`, a volume `<tag>-v` labelled with the run's project and a network `<tag>-n` labelled with its sub-project `<project>-p`; their digest, then the same after run 2 | long | `run-fu4l-long.log` | the digest of its three objects was `5195e51ca0fc819b` before and after run 2, the container `running` with 0 restarts; after run 2 no `free-ls-*` object, no object labelled `vibe-devshort-*` and no `vibe-devshort-*` name; its own teardown printed `removed by the run's compose project label: 2 object(s)` (the volume and the sub-project's network; the container went by name) and the same `79 untagged vibe-devnet-* images ... (not pruned)` split as part 3's runs; exit 0 |
| 2 | 03:04:05 to 03:04:27 | through the wrapper: `compose up` of a compose file with `container_name:`, a volume `name:` and a network `name:` (all `<tag>-...`), as the run's project and as the sub-project `<project>-sub`, and a `compose run -d` one-off of the sub-project; through the real docker: a volume labelled with the run's project and a network labelled with the sub-project; the label of compose's anonymous volume | short | `run-fu4l-short.log` | every command exited 0; before the teardown the run had 1 container, 3 volumes and 3 networks without its prefix; the teardown printed `removed by the run's compose project label: 7 object(s)`, exactly those; compose's anonymous volume carried no project label (so the script removed its container with `-v`); exit 0 |
| 3 | 03:05:05 to 03:05:14 | read-only: the same outside digest as run 2's, and counts | short | `run-fu4l-check.log` | no `free-ll-*` or `free-ls-*` object, no `vibe-dev*` name other than its own run's and no object labelled `vibe-dev*` on the host; the digest of everything outside the runs `b74079a16e0601a5`, as before run 2; exit 0 |

What it shows:

1. **The label sweep removes what the name sweep missed**: a compose
   file's `container_name:` and volume and network `name:`, under the run's
   project and under a sub-project, and objects stamped with the label
   through the real docker (7 objects in the short run, 2 in the long one),
   and the long slot's sweep works the same way on its own project. docker
   28.1.1 renders `{{json (.Label "com.docker.compose.project")}}` in `ps`,
   `volume ls` and `network ls` and filters on the label's presence.
2. **It touches nothing else.** The long run's labelled objects, with free
   names, stayed through the short teardown (the digest), and the short
   run's were gone before the long teardown. The digest of every container,
   volume and network outside the runs was the same before run 2 and after
   both teardowns. Inside run 2 it differed (`93b8f74f1948a465`) while the
   sub-project's two anonymous volumes (64-hex names, unlabelled) were on
   the host; the teardown removed them with their containers (`rm -f -v`).
3. **Compose's anonymous volumes carry no project label** (compose 2.35.1),
   so `compose rm` or `compose down` without `-v` by the run itself would
   still leave one that neither sweep finds: the `compose rm -v` limit stays
   (Elder, 2026-12-24).
4. **Nothing was left behind**: no `vibe-dev*` container, volume or network
   and no `free-*` object after the three runs, and both slots' `HOLDER`
   and `QUEUE` files empty.

## Follow-ups part 4, last item: adversarial review

The review tried to make the label sweep remove another run's object and
to make it miss one of the run's own. The sweep held: docker's label filter
matches the key exactly, the value is compared whole as JSON, containers and
networks go by full ID, and no run's project is `<other project>-<suffix>`
(a project ends in `-<YYYYMMDD>t<HHMMSS>-<4 hex>`, and a session name is at
most 16 characters, so no session and run ID can spell another project's
run ID and a dash). It found three holes in the wrapper's `compose run`
checks, each closed with Docker-free tests that failed first
(`tests/conformance/devnet_lock/test_label_sweep.py`, 8 of the new cases
against the previous wrapper), and no live run was needed (the label
sweep's own live check is above):

1. `compose run -Tv NAME:PATH`: `-T` (`--no-TTY`) takes no value, but the
   wrapper read it as taking the rest of the cluster, so a new unprefixed
   volume passed. `T` now takes no value in a cluster.
2. `compose run -l com.docker.compose.project=OTHER`: compose's `-l` adds or
   overrides a label of the one-off, and the wrapper did not check it, so a
   one-off could be another project's to that project's label sweep. It is
   now held to the run's own project, as `docker run --label` is.
3. `compose run -v KEY:PATH` with a compose file's volume key: refused as a
   new volume called `KEY`, with no hint. The refusal now says to give the
   full name, `<project>_<key>`.
