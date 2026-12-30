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
  4. flip the `current` symlink to the new generation (one atomic rename);
  5. destroy the old generation (overwrite, unlink);
  6. only then mount both vaults (`allow_other`), bound onto the real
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
  state.json                 settings for the next session; migration flag
  events.jsonl               times and kinds only (shown on the page)
  vaults/<A|B>/              gocryptfs cipher directories (no config inside)
  gens/<id>/                 <A|B>.conf, key.tlock (sealed), meta.json
  current -> gens/<id>
  setup.key                  ONLY while setting up, before the first lock
  ctl.sock                   root-only control socket for the CLI
```

`config.json` (never committed):

```json
{
  "entries": [
    {"label": "A", "mountpoint": "/abs/folder-a", "migrate_from": "/abs/folder-a.plain", "restore_to": "/abs/folder-a.restored"},
    {"label": "B", "mountpoint": "/abs/folder-b", "migrate_from": "/abs/folder-b.plain", "restore_to": "/abs/folder-b.restored"}
  ],
  "approved": false,
  "skip_younger_than_minutes": 10,
  "min_free_bytes": 53687091200
}
```

Labels are one capital letter. `approved` must be `true` before the
migration tools run. `test_mode` (seconds instead of days, a fake host-clock
offset honoured) is for throwaway folders only.

## CLI (inside the pod)

```
kubectl -n timelock exec deploy/timelock -- timelock ctl status
  ... ctl setup          create both vaults, mount them (setting up, not locked yet)
  ... ctl migrate-in     move migrate_from into the vaults (needs approved)
  ... ctl migrate-out    move everything back out to restore_to (needs approved; during a session or setup)
  ... ctl migrate-stop   stop after the current file
  ... ctl finish-setup   the first lock: setup.key destroyed, sealed for now + period
  ... ctl start | end    same checks as the page
  ... ctl events
```

## Migration (one time) and undo

`migrate-in` moves one file at a time: skip files that are open (a write lease
can't be taken) or changed in the last N minutes; copy at idle IO priority to a
hidden partial name; fsync; keep mode, owner, times, subfolders and symlinks;
rename; drop both from the page cache; read the copy back through the mount
and compare SHA-256; check the source didn't change and still isn't open; only
then unlink it. A kill at any point leaves the source until its copy is
verified; a restart resumes on its own (setting up remounts with `setup.key`).
It stops when free space would fall below `min_free_bytes`. Progress (counts
and bytes only) is on the page.

Until the first lock the key must survive a reboot, or moved files would be
lost, so it sits in `setup.key` (root 0600) and the page says "Setting up, not
locked yet". `finish-setup` destroys it.

**Undo**: during a session (or setup), `migrate-out` moves everything back to
the `restore_to` folders with the same checks. Then remove the entries from
`config.json` and restart; the empty vaults and `gens/` can be deleted.

## Go-live on the real folders (needs Mark's yes; not done)

1. Stop apps that scan the folders and check free space
   (peak extra space = the largest file).
2. For each folder: `mv <folder> <folder>.plain` (same filesystem, instant),
   `mkdir <folder>` (empty).
3. In homelab-k8s `apps/timelock/deployment.yaml` point the `folders` volume
   (hostPath and mountPath, the same path) at the folders' parent;
   write `config.json` (root 0600) with both entries and `"approved": true`.
4. `ctl setup`, `ctl migrate-in`, wait until the page shows it finished with 0
   skipped and 0 failed, check counts, `ctl finish-setup`.
5. Every pod that reads the folders needs `mountPropagation: HostToContainer`
   on that volume (otherwise it never sees the mounts), and its library app the
   settings in the private runbook (MCheli/homelab-k8s `docs/runbook.md`,
   "timelock"), so nothing is dropped while the folders are locked.
6. If a folder sits inside a tree a backup copies, exclude its mountpoint there
   first (a backup during a session would copy plain files), and know that
   older backup snapshots keep plain copies until they expire.

## Weak spots

- **The gocryptfs master key never changes** (a password change only re-wraps
  it). Anyone who keeps an old config plus its key (an old blob is openable by
  anyone once its round is out) can open the vaults for good. The service
  destroys the old generation at every start, but ext4 journalling, the RAID
  and any copy made of the state directory can keep old blocks. During a
  session, root can read the master key from gocryptfs's memory.
- **Root can stop the service and read files during a session**, or run the
  migration's reverse; the lock protects the time between sessions.
- **drand quicknet must still exist when the round comes**. If it were shut
  down for good, the sealed key could not be opened (the data would be lost).
  Softening it without defeating the lock: keep `migrate-out` as the habit
  before any long period; watch drand's announcements.
- While a migration runs, `/proc/<pid>/fd` of the service shows the file being
  copied (root only).
- The host's `/proc/mounts` lists the real mountpoints while open (that is
  what a mount is). node-exporter excludes `fuse.gocryptfs` so they never reach
  metrics.

## Tests

`go test ./...` (drand checks run online; `TIMELOCK_OFFLINE=1` skips them;
`TIMELOCK_GOCRYPTFS=/path/to/gocryptfs` runs the re-key tests). The end-to-end
proofs (kill loops, streaming, library-app behaviour) were run on throwaway folders on the R630
on 2026-12-30; see the PR that added this folder.

Versions (checked at the source 2026-12-30): Go 1.27.5, gocryptfs v2.7.0
(release asset sha256 `3e2e2a52…8dcf`), tlock v1.2.0, drand v2.1.10, base
images pinned by digest in the `Dockerfile`.
