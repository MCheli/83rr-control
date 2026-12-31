# timelock: time-locked folders

A lock box for two folders on the R630 ("folder A" and "folder B"): they stay
unreadable for a period (default 7 days), then one session (default 3 hours)
can be started from **https://lock.ops.markcheli.com/lock**, and they lock again
by themselves for the next period. Not even root on the server, an agent, or a
person with a changed clock can open them early: the key is sealed with
[drand timelock encryption](https://github.com/drand/tlock), and the round it
is sealed to has not been published yet.

This folder is the service (Go). The page is part of the control page
(`frontend/app/pages/lock.vue`, `backend/app/lock.py`); the manifests are in
MCheli/homelab-k8s `apps/timelock`.

Real folder paths exist only in the server-side `config.json`. Nothing here,
in the logs, the metrics or the page names a folder or a file.

## How it works

- Each folder is a [gocryptfs](https://github.com/rfjakob/gocryptfs) vault
  (encrypted directory) in the state directory `/storage/.timelock` (root
  0700, in no backup). While locked, nothing is mounted: the mountpoint is an
  empty, root-owned, mode 000, immutable (`chattr +i`) directory, so readers get
  "permission denied" (root sees an empty folder) and nothing can be dropped
  into it.
- The vaults' password is 32 random bytes. It is sealed with tlock to a drand
  **quicknet** round (chain hash and public key pinned in `drand.go`; four
  endpoints from two operators: `api.drand.sh`, `api2`, `api3` and
  `drand.cloudflare.com`; every beacon is verified against the pinned key).
- **Start** (page button, server-side check): the service asks drand for the
  latest *verified* round. If the lock's round is not out yet it refuses. Then:
  1. open the sealed key (needs that round's signature);
  2. prove the seal path with a canary (seal and open a random value to the
     current round with the same code);
  3. make a new random password, write *copies* of both vaults' configs
     re-keyed to it (gocryptfs `-passwd`, no re-encryption) into a new
     generation directory, check the new password opens them, seal it for
     `start + period` (start = the drand round time, not the host clock),
     write meta, fsync everything;
  4. every file of the generation exists twice (`<name>` and `<name>.2`, same
     directory, same secrecy, destroyed together; `meta.json` holds their
     SHA-256): both copies are read back from disk with the page cache dropped
     and compared before the flip, and reads fall back to copy 2 when copy 1 is
     unreadable or damaged (the configs hold the only wrapped copy of each
     vault's master key, so one bad block must not lose a vault);
  5. flip the `current` symlink to the new generation (one atomic rename);
  6. destroy the old generation (overwrite, unlink);
  7. only then mount both vaults (`allow_other`), bound onto the real
     mountpoints, which propagate to the host and to other pods.

  A `kill -9` at any point leaves either the old generation current (its round
  is already out: it opens again) or the new one (locked for the next period).
  Old configs are never modified; both vaults' configs live in one generation,
  so the two can never disagree.
- **End** (timer on the monotonic clock, or "End now", or SIGTERM on a
  drain/pod delete): SIGKILL gocryptfs, abort the FUSE connection, lazy-unmount.
  Files being played fail at once ("Transport endpoint is not connected").
  If gocryptfs dies on its own, the session ends too.
- **Start-up** (any restart, crash or reboot): always locked. Stale mounts are
  detached, the mountpoints are checked empty and immutable, and every
  generation that isn't `current` is destroyed.
- **The key in memory only**: the process is `mlockall`ed, its cgroup's swap
  limit is set to 0 (the host's swap is unencrypted; this covers gocryptfs
  too), it is not dumpable and has core size 0 (gocryptfs inherits core 0).
  The password goes to gocryptfs on stdin, never argv or env. gocryptfs's
  output is never logged; errors become fixed messages by exit code.
  gocryptfs itself mounts at a neutral path (`/run/timelock/<label>`) that is
  then bound onto the real mountpoint, so `ps` never shows a real path.
- **Settings** (period 1 to 35 days, session 15 minutes to 12 hours) take
  effect from the next session on: the current lock was sealed when its
  session started and can't be shortened.

## State directory

```
/storage/.timelock/          root 0700
  config.json                server-side only (see below)
  state.json                 settings for the next session; the move's flag, pause, halt reason, switch stages
  run.json                   the move's totals, done counts, speed samples (counts and bytes only)
  events.jsonl               times and kinds only (shown on the page)
  vaults/<A|B>/              gocryptfs cipher directories (no config inside)
  gens/<id>/                 <A|B>.conf, key.tlock (sealed), meta.json, each also as <name>.2
  current -> gens/<id>
  setup.key, setup.key.2     ONLY while setting up, before the first lock
  ctl.sock                   root-only control socket for the CLI
```

`config.json` (never committed):

```json
{
  "entries": [
    {"label": "A", "mountpoint": "/abs/folder-a", "migrate_from": "/abs/folder-a", "display": "<name on the page>"},
    {"label": "B", "mountpoint": "/abs/folder-b", "migrate_from": "/abs/folder-b", "display": "<name on the page>"}
  ],
  "approved": false,
  "md_device": "md0",
  "lock_when_done": false,
  "skip_younger_than_minutes": 10,
  "io_priority": "idle",
  "min_free_bytes": 53687091200
}
```

Labels are one capital letter. `display` (optional, at most 40 characters) is
shown on the signed-in page only (never in logs, metrics or this repo);
default "Folder A/B". An entry whose `migrate_from` equals its `mountpoint`
is moved **in place** (see below); a different `migrate_from` is an existing
plain folder elsewhere. `restore_to` (optional) is where `migrate-out` puts the
files back. `md_device`: the md RAID under the state directory (see "Halts");
if it is set and can't be read, the move refuses to start. `lock_when_done`:
see "The end". `io_priority`: `idle` (default; only uses the disk when nothing
else wants it) or `best-effort` (normal, lowest level). `approved` must be
`true` before the move runs. `test_mode` (seconds instead of days, a fake
host-clock offset, the `TIMELOCK_TEST_*` hooks) is for throwaway folders only.

## CLI (inside the pod)

```
kubectl -n timelock exec deploy/timelock -- timelock ctl status
  ... ctl setup          create both vaults (setting up, not locked yet)
  ... ctl migrate-in     move the folders into the vaults (needs approved); also continues after a halt, once a person looked
  ... ctl migrate-pause  pause within seconds (the file being copied starts again later); stays paused after a restart
  ... ctl migrate-resume undo a pause (not a halt)
  ... ctl migrate-out    move everything back out to restore_to (needs approved; during a session or setup)
  ... ctl finish-setup   the first lock by hand: setup.key destroyed, sealed for now + period
  ... ctl start | end    same checks as the page
  ... ctl settings <period s> <session s>
  ... ctl events
```

## The move (one time)

Folders are done strictly in config order, one file at a time
(`mover.go`, `switch.go`, `migrate.go`):

- **In place**: an entry whose `migrate_from` is its `mountpoint` stays fully
  usable at its own path until its turn (nothing is mounted there, its path is
  not touched). At its turn the service records "switching" in `state.json`,
  renames the folder to a hidden sibling (`.tl-aside-<label>`, same
  filesystem: instant, no data copied), records "aside", makes the empty
  root-owned, mode 000, immutable mountpoint and mounts the vault there. A kill
  at any point is recovered from which of the two names exists. From then on,
  files already moved are readable (and new files writable) at the normal path;
  **files not moved yet are only in the hidden sibling** (readable there by the
  same users as before) until their turn, minutes to hours later. There is no
  union of the two (an overlay over a folder that changes underneath is too
  fragile). Apps that open files by path see them appear one by one; an app
  that held the folder open keeps seeing the hidden sibling through its open
  handle.
- **One file**: skip it if changed in the last N minutes or open elsewhere (no
  write lease); copy it at the configured IO priority to a hidden partial name,
  hashing the source while it is read (one read); fsync; owner and mode; check
  the source didn't change meanwhile. Then make sure the check reads **the
  disk**: gocryptfs's `-ctlsock` (EncryptPath) names the ciphertext file behind
  the copy, which must have the copy's inode number and exactly the ciphertext
  size for its plaintext size (18 + n + 32 per 4 KiB block); it is fdatasynced
  and dropped from the page cache together with the FUSE file, and mincore must
  show **no page** of either left (else a halt). Only then is the copy read back
  through the mount and its SHA-256 compared. It gets its real name without ever
  replacing one, the directory is fsynced on both levels (FUSE and the
  ciphertext directory), the source is re-checked (size, mtime, inode, not open:
  a write lease is held over the unlink) and counted durably; then its name is
  renamed to a hidden one, which must still be the same inode with the lease
  unbroken, and only that is unlinked (a file renamed onto the name, or opened,
  meanwhile is never removed).
- Names are opened one component at a time relative to their directory, with
  `O_NOFOLLOW`, and a directory on another filesystem or mount (bind mounts
  included: the mount ID is compared) is refused: nothing outside the configured
  folder (or the vault) is ever followed. Symlinks are moved as symlinks.
  `config.json` is refused if any of the folders (and the state directory) lies
  inside another. The service's own names are `.tl-partial-`, `.tl-bad-` and
  `.tl-moving-` followed by exactly 16 hex digits; anything else is a user file.
- **Waiting**: files in use or changed recently are retried every 10 minutes
  until none are left, by themselves.
- **Halts** (the first problem stops everything): a checksum mismatch or a read
  error of the copy (the copy is kept under a hidden `.tl-bad-*` name for a
  look, once, not retried), any read or write error of a source or a copy, a
  name the vault already has with other content, free space below
  `min_free_bytes`, a failed or missing RAID member (`/sys/block/<md>/md`:
  `degraded`, members' `state`, `raid_disks`, read before every file and every
  ~30 s), the vault's mount or gocryptfs gone, pages that can't be evicted, a
  special file. A halt keeps every source, saves its reason (a fixed code) in
  `state.json`, shows it on the page in plain words and in the metrics, and is
  **not** resumed by a restart: `ctl migrate-in` continues after a person looked
  (a `.tl-bad-*` copy must be removed by that person first; the final check
  refuses while one is there). A running RAID check or resync
  (`sync_action` not idle, no member missing) only pauses; it goes on by itself
  afterwards. A recovery after a failed disk halts (a member is missing).
- A plain restart, crash, reboot or power cut (no halt) during setting up
  **resumes by itself** (a move *out*, which runs during a session, has to be
  started again):
  partial copies are removed, a copy that already has its name is compared with
  its source (from the disk) and only the source is removed. On SIGTERM the move
  stops first, and a problem seen while the service stops (a mount ending with
  it) is not a halt, except a checksum mismatch.
- **Progress**: totals (files, bytes, per folder) are counted once when the run
  first starts and kept in `run.json` across restarts; files that appear later
  count on top. Speed counts copy and check ("work" = half a file's size for
  each), over running time only; the time remaining is a range from the spread
  of recent 1-hour (first: 10-minute) speeds, "Estimating" for the first 30
  minutes or when the fastest is more than 4 times the slowest.

**The end**: when every folder is done, a final pass checks that every old
folder holds no file, that nothing counted at the start went missing, that
every vault holds at least the files and bytes moved into it (files added
through the mount meanwhile count on top), that no partial or set-aside copy is
left and that every vault file opens and its last block reads. Then it removes
the empty old folders (rmdir only). With `lock_when_done: true` it then does the
first lock by itself (as `finish-setup`, retried for about an hour if drand is
unreachable); if anything is off it halts instead (`final_check_failed`).

Until the first lock the key must survive a reboot, or moved files would be
lost, so it sits in `setup.key` (root 0600) and the page says "Setting up, not
locked yet". The first lock destroys it.

**Undo**: during a session (or setup), `migrate-out` moves everything back to
the `restore_to` folders with the same checks (the plain destination is synced,
evicted and read back). The source is then the FUSE mount, which has no leases:
a file kept open by an app is not noticed, so stop the apps first. Then remove the entries from `config.json` and restart;
the empty vaults and `gens/` can be deleted.

## Speed

SPEED_PLACEHOLDER

## Go-live on the real folders

1. Stop apps that scan the folders and check free space (peak extra space =
   the largest file, plus `min_free_bytes`).
2. In MCheli/homelab-k8s `apps/timelock/deployment.yaml`, point the `folders`
   volume (hostPath and mountPath, the same path) at the folders' parent, and
   make sure `/sys` is visible (it is in a privileged pod). Write `config.json`
   (root 0600) as above: both entries in place (`migrate_from` = `mountpoint`),
   `"approved": true`, `"md_device": "md0"`, and `"lock_when_done"` as decided.
3. `ctl setup`, then `ctl migrate-in`. Watch the page. Folder A switches at
   once, folder B stays where it is until A is done.
4. Without `lock_when_done`: when the page says Done, `ctl finish-setup`.
5. Every pod that reads the folders needs `mountPropagation: HostToContainer`
   on that volume (otherwise it never sees the mounts), and its library app the
   settings in the private runbook (MCheli/homelab-k8s `docs/runbook.md`,
   "timelock"), so nothing is dropped while the folders are locked.
6. If a folder sits inside a tree a backup copies, exclude its mountpoint and
   the hidden `.tl-aside-*` sibling there first (a backup during a session would
   copy plain files), and know that older backup snapshots keep plain copies
   until they expire.

## Weak spots

- **The gocryptfs master key never changes** (a password change only re-wraps
  it). Anyone who keeps an old config plus its key (an old blob is openable by
  anyone once its round is out) can open the vaults for good. The service
  destroys the old generation at every start, but ext4 journalling, the RAID
  and any copy made of the state directory can keep old blocks. During a
  session, root can read the master key from gocryptfs's memory.
- **Outside the lock**: apps that read the folders keep their own data
  elsewhere (a library app's database, thumbnails, previews and their
  backups); those are not locked and say what the folders hold.
- **Root can stop the service and read files during a session**, or run the
  migration's reverse; the lock protects the time between sessions.
- **drand quicknet must still exist when the round comes**. If it were shut
  down for good, the sealed key could not be opened and the data would be lost.
- While a migration runs, `/proc/<pid>/fd` of the service shows the file being
  copied (root only).
- The read-back check bypasses the page cache, not the md RAID's stripe cache
  (a few MB of recent writes) or the disks' own write caches.
- The host's `/proc/mounts` lists the real mountpoints while open (that is
  what a mount is). node-exporter excludes `fuse.gocryptfs` so they never reach
  metrics.

## Tests

Image: `./build-dist.sh` builds `dist/` (static binary + the checksummed
gocryptfs release), then `docker build timelock` (distroless static only).

`go test ./...` (drand checks run online; `TIMELOCK_OFFLINE=1` skips them;
`TIMELOCK_GOCRYPTFS=/path/to/gocryptfs` runs the re-key tests). The end-to-end
proofs (kill loops, streaming, library-app behaviour) were run on throwaway folders on the R630
on 2026-12-30; see the PR that added this folder. The move's proofs (kill -9 at
every named step of a file's move and of the folder switch, a corrupted
ciphertext, a simulated degraded array, the free-space floor, restarts mid-file,
`lock_when_done`) were run there on 2026-12-31; see that PR.

Test mode only (`"test_mode": true`): `TIMELOCK_TEST_STEP_PAUSE_MS` (and
`_ONLY=<prefix>`) pauses at each named step and logs it, for kill tests;
`TIMELOCK_TEST_STAGING_ROOT` and `TIMELOCK_TEST_SYSFS_ROOT` point gocryptfs's
staging folder and the md sysfs at throwaway places; `TIMELOCK_TEST_MIN_AGE_S`
replaces the "recently changed" minutes; a file `test-corrupt-once` in the
state directory flips one ciphertext byte on the disk of the next copy, between
its fsync and its read-back.

Versions (checked at the source 2026-12-30): Go 1.27.5 (go.mod), gocryptfs
v2.7.0 (release asset sha256 `3e2e2a52…8dcf`, in `build-dist.sh`), tlock v1.2.0,
drand v2.1.10, distroless static-debian13 pinned by digest in the `Dockerfile`.
