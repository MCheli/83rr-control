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
  state.json                 settings for the next session; migration flag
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
    {"label": "A", "mountpoint": "/abs/folder-a", "migrate_from": "/abs/folder-a.plain", "restore_to": "/abs/folder-a.restored"},
    {"label": "B", "mountpoint": "/abs/folder-b", "migrate_from": "/abs/folder-b.plain", "restore_to": "/abs/folder-b.restored"}
  ],
  "approved": false,
  "skip_younger_than_minutes": 10,
  "io_priority": "idle",
  "min_free_bytes": 53687091200
}
```

Labels are one capital letter. `io_priority` is the migration's disk
priority: `idle` (default; only uses the disk when nothing else wants it) or
`best-effort` (normal, lowest level). `approved` must be `true` before the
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
  ... ctl recovery-reveal | recovery-confirm   the optional recovery key (setting up only)
  ... ctl recover < block                      open with the recovery key, no drand needed
```

## Migration (one time) and undo

`migrate-in` moves one file at a time: skip files that are open (a write lease
can't be taken) or changed in the last N minutes; copy at the configured IO
priority to a hidden partial name, hashing the source while it is read (one
read); fsync; keep mode, owner, times, subfolders and symlinks; move it into
place without ever replacing an existing name; drop it from the page cache and
read the copy back once through the mount, comparing SHA-256; check the source
didn't change and still isn't open; only then unlink it. If the destination
already holds a complete file with the same name: same content (a copy
finished before a crash) means only the source is removed; different content
is a **conflict**: never overwritten, both kept, counted on the page. A kill at any point leaves the source until its copy is
verified; a restart resumes on its own (setting up remounts with `setup.key`).
It stops when free space would fall below `min_free_bytes`. Progress (counts
and bytes only) is on the page.

Until the first lock the key must survive a reboot, or moved files would be
lost, so it sits in `setup.key` (root 0600) and the page says "Setting up, not
locked yet". `finish-setup` destroys it.

**Undo**: during a session (or setup), `migrate-out` moves everything back to
the `restore_to` folders with the same checks. Then remove the entries from
`config.json` and restart; the empty vaults and `gens/` can be deleted.

## Recovery key (optional)

If drand quicknet ever shut down for good while the folders are locked, the
sealed key could never be opened and the files would be lost. While setting up
(and only then) the page offers **Show the recovery key**: both vaults'
gocryptfs master keys as one printable block (with a CHECK line that catches
typos), shown until **I wrote it down** is pressed. It is never logged, stored
or put in an event, and after the first lock it can't be shown again (the
setup key that reveals it is destroyed). `timelock ctl recover` reads a typed
block from stdin and opens both vaults for one session, without drand. The
first lock works without it. Trade-off: the master keys never change, so the
paper opens the folders at any time; keep it away from the server.

## Speed

Measured on the R630 (RAID 5, 3 × 3 GB files, end to end including fsyncs and
the read-back check): moving **in** 18.5 MB/s at `idle` and 13 MB/s at
`best-effort` while other work loaded the disk (pressure 4 % → 36 %); moving
**out** (no encryption on write) 55 MB/s at `best-effort`. Moving in is bound by
gocryptfs's encrypting write path through FUSE (one file at a time) and by
whatever else uses the disk, more than by the idle priority. Plan about 1 TB
per 15-20 hours in; a quiet night is the best time.

## Go-live on the real folders (needs Mark's yes; not done)

1. Stop apps that scan the folders and check free space
   (peak extra space = the largest file).
2. The original folder is the same path as the mountpoint, so for each folder:
   `mv <folder> <folder>.plain` (a rename on the same filesystem: instant, no
   data copied) and `mkdir <folder>` (empty). From this moment readers of
   `<folder>` see an empty folder; after `ctl setup` they see the vault, which
   fills file by file at the same relative paths as the move goes on (partial
   copies are hidden dot-files). Library apps that scan meanwhile see files
   missing and then back, at the same paths: their settings must keep missing
   items (runbook). Network-share clients see the same.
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
- **Outside the lock**: apps that read the folders keep their own data
  elsewhere (a library app's database, thumbnails, previews and their
  backups); those are not locked and say what the folders hold.
- **Root can stop the service and read files during a session**, or run the
  migration's reverse; the lock protects the time between sessions.
- **drand quicknet must still exist when the round comes**. If it were shut
  down for good, the sealed key could not be opened and, without a written-down
  recovery key, the data would be lost.
- While a migration runs, `/proc/<pid>/fd` of the service shows the file being
  copied (root only).
- The host's `/proc/mounts` lists the real mountpoints while open (that is
  what a mount is). node-exporter excludes `fuse.gocryptfs` so they never reach
  metrics.

## Tests

Image: `./build-dist.sh` builds `dist/` (static binary + the checksummed
gocryptfs release), then `docker build timelock` (distroless static only).

`go test ./...` (drand checks run online; `TIMELOCK_OFFLINE=1` skips them;
`TIMELOCK_GOCRYPTFS=/path/to/gocryptfs` runs the re-key tests). The end-to-end
proofs (kill loops, streaming, library-app behaviour) were run on throwaway folders on the R630
on 2026-12-30; see the PR that added this folder.

Versions (checked at the source 2026-12-30): Go 1.27.5 (go.mod), gocryptfs
v2.7.0 (release asset sha256 `3e2e2a52…8dcf`, in `build-dist.sh`), tlock v1.2.0,
drand v2.1.10, distroless static-debian13 pinned by digest in the `Dockerfile`.
