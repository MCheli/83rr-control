package main

// One pass over a folder, one file at a time. Every name is opened relative to
// its parent directory's fd with O_NOFOLLOW, one component at a time, and a
// directory on another filesystem is refused: nothing outside the configured
// folder (or the vault) is ever followed.
//
// For each regular file:
//
//	skip it (retried later) if changed in the last N minutes or open elsewhere
//	copy it at the configured IO priority to a hidden partial name in the vault,
//	  hashing the source while it is read (one read); fsync; owner and mode
//	the source must not have changed while it was copied
//	find the ciphertext behind the partial (gocryptfs -ctlsock; same inode, exact
//	  size), fdatasync it, drop it and the FUSE file from the page cache and prove
//	  with mincore that no page is left: the read-back then comes from the disk
//	read the copy back through the mount and compare SHA-256; a mismatch or a read
//	  error sets the copy aside under a hidden name and halts
//	set times, move it into place without ever replacing a name, fsync the
//	  directory on both levels (FUSE and the ciphertext directory)
//	re-check the source (size, mtime, inode) and that it is not open (a write
//	  lease held over the unlink), count it, unlink it, fsync its directory
//
// Every problem halts the run (see migrate.go); only "in use" and "recently
// changed" are waited for. Nothing here logs a name or a path.

import (
	"crypto/sha256"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"

	"golang.org/x/sys/unix"
)

const (
	partialPrefix = ".tl-partial-"
	badPrefix     = ".tl-bad-"
	movingPrefix  = ".tl-moving-" // an original renamed aside for the instant before its unlink
	copyBuf       = 4 << 20
)

// The migration's own names: a prefix and exactly the 16 hex digits of newID(),
// so a user's file that merely starts like one is a normal file.
var internalRe = regexp.MustCompile(`^\.tl-(partial|bad|moving)-[0-9a-f]{16}$`)

func isInternal(name string) bool { return internalRe.MatchString(name) }
func isPartial(name string) bool  { return isInternal(name) && strings.HasPrefix(name, partialPrefix) }
func isMoving(name string) bool   { return isInternal(name) && strings.HasPrefix(name, movingPrefix) }

type dirRef struct {
	f   *os.File
	rel string
	dev uint64
	mnt uint64 // mount ID: a bind mount of the same filesystem is refused too
}

func mountID(fd int) (uint64, error) {
	var stx unix.Statx_t
	if err := unix.Statx(fd, "", unix.AT_EMPTY_PATH, unix.STATX_MNT_ID, &stx); err != nil {
		return 0, err
	}
	if stx.Mask&unix.STATX_MNT_ID == 0 {
		return 0, errors.New("no mount ID")
	}
	return stx.Mnt_id, nil
}

func (d *dirRef) fd() int { return int(d.f.Fd()) }
func (d *dirRef) close()  { d.f.Close() }

func openRoot(path string) (*dirRef, error) {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		unix.Close(fd)
		return nil, err
	}
	mnt, err := mountID(fd)
	if err != nil {
		unix.Close(fd)
		return nil, err
	}
	return &dirRef{f: os.NewFile(uintptr(fd), "dir"), rel: ".", dev: st.Dev, mnt: mnt}, nil
}

var errOtherFS = errors.New("a folder on another filesystem")

func (d *dirRef) sub(name string) (*dirRef, error) {
	fd, err := unix.Openat(d.fd(), name, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		unix.Close(fd)
		return nil, err
	}
	mnt, err := mountID(fd)
	if err != nil || st.Dev != d.dev || mnt != d.mnt {
		unix.Close(fd)
		return nil, errOtherFS
	}
	return &dirRef{f: os.NewFile(uintptr(fd), "dir"), rel: filepath.Join(d.rel, name), dev: st.Dev, mnt: mnt}, nil
}

type mover struct {
	m         *migration
	e         *Engine
	label     string
	folder    int
	minAge    time.Duration
	minFree   int64
	stateDir  string
	md        string
	vaultPath string     // the vault's mountpoint (destination "in", source "out")
	vault     *vaultSide // nil when the destination is a plain folder ("out")
	step      func(string)
	mounted   func() bool // tests; nil: the vault's mountpoint is a gocryptfs mount
	lastGuard time.Time
	buf       []byte
	// this pass
	waiting int64 // files skipped because in use or recently changed (retried)
	moved   int64
}

func (mv *mover) hook(name string) {
	if mv.step != nil {
		mv.step(name)
	}
}

// run makes one pass; returns a halt reason (or stopPaused) and how many
// non-directory entries are left in the source afterwards.
func (mv *mover) run(src, dst string) (string, int64) {
	mv.waiting, mv.moved = 0, 0
	if mv.buf == nil {
		mv.buf = make([]byte, copyBuf)
	}
	sd, err := openRoot(src)
	if err != nil {
		return HaltSourceRead, 0
	}
	defer sd.close()
	dd, err := openRoot(dst)
	if err != nil {
		return mv.vaultErr(HaltCopyWrite), 0
	}
	defer dd.close()
	// the folder itself keeps its owner and mode (a vault's root starts as root 0700)
	var st unix.Stat_t
	if err := unix.Fstat(sd.fd(), &st); err != nil {
		return HaltSourceRead, 0
	}
	if r := mv.copyDirAttrs(dd, &st); r != "" {
		return r, 0
	}
	if r := mv.tree(sd, dd); r != "" {
		return r, 0
	}
	left, _ := countTree(src)
	return "", left
}

// isMounted: the vault's mount is there and its gocryptfs still runs (a dead
// gocryptfs leaves its mount listed, "transport endpoint is not connected").
func (mv *mover) isMounted() bool {
	if mv.mounted != nil {
		return mv.mounted()
	}
	return isGocryptfsMount(mv.vaultPath) && mv.e.vaultAlive(mv.label)
}

func (mv *mover) vaultErr(def string) string {
	if !mv.isMounted() {
		return HaltNotMounted
	}
	return def
}

func errno(err error) error {
	var pe *os.PathError
	if errors.As(err, &pe) {
		return pe.Err
	}
	return err
}

func (mv *mover) tree(sd, dd *dirRef) string {
	if mv.m.stopped() {
		return stopPaused
	}
	// partial copies from an interrupted run (set-aside copies stay for a person)
	if names, err := dd.f.Readdirnames(-1); err == nil {
		for _, n := range names {
			if isPartial(n) {
				_ = unix.Unlinkat(dd.fd(), n, 0)
			}
		}
		_, _ = dd.f.Seek(0, 0)
	} else {
		return mv.vaultErr(HaltCopyRead)
	}
	names, err := sd.f.Readdirnames(-1)
	_, _ = sd.f.Seek(0, 0)
	if err != nil {
		return HaltSourceRead
	}
	sort.Strings(names)
	for _, name := range names {
		if mv.m.stopped() {
			return stopPaused
		}
		if isMoving(name) {
			if r := mv.finishMoving(sd, name); r != "" {
				return r
			}
			continue
		}
		if isInternal(name) {
			continue
		}
		var st unix.Stat_t
		if err := unix.Fstatat(sd.fd(), name, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
			if errors.Is(err, unix.ENOENT) {
				continue // gone meanwhile
			}
			return HaltSourceRead
		}
		var r string
		switch st.Mode & unix.S_IFMT {
		case unix.S_IFDIR:
			r = mv.dir(sd, dd, name, &st)
		case unix.S_IFLNK:
			r = mv.symlink(sd, dd, name, &st)
		case unix.S_IFREG:
			r = mv.file(sd, dd, name, &st)
		default:
			r = HaltUnsupported
		}
		if r != "" {
			return r
		}
	}
	return ""
}

func (mv *mover) dir(sd, dd *dirRef, name string, st *unix.Stat_t) string {
	sub, err := sd.sub(name)
	if err != nil {
		if errors.Is(err, errOtherFS) {
			return HaltUnsupported
		}
		if errors.Is(err, unix.ENOENT) || errors.Is(err, unix.ELOOP) || errors.Is(err, unix.ENOTDIR) {
			mv.waiting++ // changed meanwhile: next pass
			return ""
		}
		return HaltSourceRead
	}
	defer sub.close()
	created := false
	if err := unix.Mkdirat(dd.fd(), name, 0o700); err == nil {
		created = true
	} else if !errors.Is(err, unix.EEXIST) {
		return mv.vaultErr(HaltCopyWrite)
	}
	dsub, err := dd.sub(name)
	if err != nil {
		if errors.Is(err, unix.ELOOP) || errors.Is(err, unix.ENOTDIR) || errors.Is(err, errOtherFS) {
			return HaltConflict
		}
		return mv.vaultErr(HaltCopyWrite)
	}
	defer dsub.close()
	if r := mv.copyDirAttrs(dsub, st); r != "" {
		return r
	}
	if created {
		if r := mv.syncDir(dd); r != "" {
			return r
		}
	}
	if r := mv.tree(sub, dsub); r != "" {
		return r
	}
	setTimesAt(dd.fd(), name, st)
	if err := unix.Unlinkat(sd.fd(), name, unix.AT_REMOVEDIR); err == nil {
		_ = sd.f.Sync()
	} else if !errors.Is(err, unix.ENOTEMPTY) && !errors.Is(err, unix.EEXIST) && !errors.Is(err, unix.ENOENT) {
		return HaltSourceUnlink
	}
	return ""
}

func (mv *mover) copyDirAttrs(d *dirRef, st *unix.Stat_t) string {
	if err := unix.Fchown(d.fd(), int(st.Uid), int(st.Gid)); err != nil {
		return mv.vaultErr(HaltCopyWrite)
	}
	if err := unix.Fchmod(d.fd(), st.Mode&0o7777); err != nil {
		return mv.vaultErr(HaltCopyWrite)
	}
	return ""
}

// syncDir fsyncs a destination directory, and in a vault its ciphertext directory too.
func (mv *mover) syncDir(d *dirRef) string {
	if err := d.f.Sync(); err != nil && !errors.Is(errno(err), unix.ENOSYS) {
		return mv.vaultErr(HaltCopyWrite)
	}
	if mv.vault != nil {
		cd, err := mv.vault.cipherDirFile(d.rel)
		if err != nil {
			return mv.vaultErr(HaltNotEvicted)
		}
		err = cd.Sync()
		cd.Close()
		if err != nil {
			return HaltCopyWrite
		}
	}
	return ""
}

func (mv *mover) symlink(sd, dd *dirRef, name string, st *unix.Stat_t) string {
	target, err := readlinkat(sd.fd(), name)
	if err != nil {
		if errors.Is(err, unix.ENOENT) || errors.Is(err, unix.EINVAL) {
			mv.waiting++
			return ""
		}
		return HaltSourceRead
	}
	counted := false
	if cur, err := readlinkat(dd.fd(), name); err == nil {
		if cur != target {
			return HaltConflict
		}
		counted = mv.pendingIs(st)
	} else if errors.Is(err, unix.EINVAL) {
		return HaltConflict // the name exists and is not a link
	} else if errors.Is(err, unix.ENOENT) {
		if err := unix.Symlinkat(target, dd.fd(), name); err != nil {
			if errors.Is(err, unix.EEXIST) {
				return HaltConflict
			}
			return mv.vaultErr(HaltCopyWrite)
		}
		_ = unix.Fchownat(dd.fd(), name, int(st.Uid), int(st.Gid), unix.AT_SYMLINK_NOFOLLOW)
	} else {
		return mv.vaultErr(HaltCopyRead)
	}
	if r := mv.syncDir(dd); r != "" {
		return r
	}
	return mv.countAndUnlink(sd, -1, name, st, 0, counted)
}

func readlinkat(dirfd int, name string) (string, error) {
	buf := make([]byte, 4096)
	n, err := unix.Readlinkat(dirfd, name, buf)
	if err != nil {
		return "", err
	}
	return string(buf[:n]), nil
}

// sameFile: the same inode, unchanged (size, mtime and ctime: a rewrite that
// keeps the size and puts the mtime back still changes the ctime).
func sameFile(a, b *unix.Stat_t) bool {
	return sameInode(a, b) && a.Ctim == b.Ctim
}

func sameInode(a, b *unix.Stat_t) bool {
	return a.Dev == b.Dev && a.Ino == b.Ino && a.Size == b.Size && a.Mtim == b.Mtim
}

func pendingFor(st *unix.Stat_t, hidden string) *Pending {
	return &Pending{Dev: uint64(st.Dev), Ino: st.Ino, Size: st.Size, Mtime: st.Mtim.Nano(), Hidden: hidden}
}

func (mv *mover) pendingIs(st *unix.Stat_t) bool {
	mv.m.mu.Lock()
	defer mv.m.mu.Unlock()
	p := mv.m.run.Pending
	return p != nil && p.Dev == uint64(st.Dev) && p.Ino == st.Ino && p.Size == st.Size && p.Mtime == st.Mtim.Nano()
}

// finishMoving: an original left under its hidden "moving" name by a crash in
// the instant between its rename and its unlink. It was counted, and its copy
// verified, before the rename: then it is unlinked. Anything else under such a
// name is kept and halts for a person.
func (mv *mover) finishMoving(sd *dirRef, name string) string {
	var st unix.Stat_t
	if err := unix.Fstatat(sd.fd(), name, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return HaltSourceRead
	}
	mv.m.mu.Lock()
	p := mv.m.run.Pending
	mv.m.mu.Unlock()
	if p == nil || p.Hidden != name || p.Dev != uint64(st.Dev) || p.Ino != st.Ino || p.Size != st.Size {
		logf("an original under a hidden name that is not the last counted file: kept for a person")
		return HaltSourceUnlink
	}
	if err := unix.Unlinkat(sd.fd(), name, 0); err != nil {
		return HaltSourceUnlink
	}
	_ = sd.f.Sync()
	return ""
}

// file moves one regular file (see the top of this file).
func (mv *mover) file(sd, dd *dirRef, name string, st *unix.Stat_t) string {
	changed := time.Unix(st.Ctim.Sec, st.Ctim.Nsec)
	if m := time.Unix(st.Mtim.Sec, st.Mtim.Nsec); m.After(changed) {
		changed = m
	}
	if time.Since(changed) < mv.minAge {
		mv.waiting++
		return ""
	}
	fd, err := unix.Openat(sd.fd(), name, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC|unix.O_NOATIME, 0)
	if errors.Is(err, unix.EPERM) {
		fd, err = unix.Openat(sd.fd(), name, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	}
	if err != nil {
		if errors.Is(err, unix.ENOENT) || errors.Is(err, unix.ELOOP) {
			mv.waiting++
			return ""
		}
		return HaltSourceRead
	}
	defer unix.Close(fd)
	var fst unix.Stat_t
	if err := unix.Fstat(fd, &fst); err != nil {
		return HaltSourceRead
	}
	if !sameFile(&fst, st) || fst.Mode&unix.S_IFMT != unix.S_IFREG {
		mv.waiting++
		return ""
	}
	if openElsewhere(fd) {
		mv.waiting++
		return ""
	}
	mv.m.setCurrent(&currentFile{folder: mv.folder, size: st.Size, stage: "copying"})
	defer mv.m.setCurrent(nil)
	counted := false
	var dst unix.Stat_t
	err = unix.Fstatat(dd.fd(), name, &dst, unix.AT_SYMLINK_NOFOLLOW)
	switch {
	case err == nil:
		// The name is already in the vault. Copies only get their name once
		// verified, so this is a copy finished before a restart (same content: only
		// the source is left to remove) or a different file: never overwritten, a halt.
		if dst.Mode&unix.S_IFMT != unix.S_IFREG || dst.Size != st.Size {
			return HaltConflict
		}
		if counted = mv.pendingIs(st); counted {
			mv.m.setCurrent(nil) // already in the done counts
		} else {
			mv.m.setCurrent(&currentFile{folder: mv.folder, size: st.Size, stage: "checking", both: true})
		}
		if r := mv.verifyExisting(fd, dd, name, st.Size); r != "" {
			return r
		}
	case errors.Is(err, unix.ENOENT):
		r := mv.copyVerify(fd, dd, name, st)
		if r == "skip" {
			mv.waiting++
			return ""
		}
		if r != "" {
			return r
		}
	default:
		return mv.vaultErr(HaltCopyRead)
	}
	if r := mv.syncDir(dd); r != "" {
		return r
	}
	mv.hook("m-dirsynced")
	return mv.countAndUnlink(sd, fd, name, st, st.Size, counted)
}

// countAndUnlink: the source must be exactly what was copied and not open.
// It is counted (durably) first; then, back to back: a write lease on the open
// file, a rename of its name to a hidden one (never replacing), a check that the
// hidden name is this very inode and the lease unbroken, and the unlink. So a
// file renamed onto the name meanwhile, or opened meanwhile, is never removed.
func (mv *mover) countAndUnlink(sd *dirRef, fd int, name string, st *unix.Stat_t, size int64, counted bool) string {
	var now unix.Stat_t
	if err := unix.Fstatat(sd.fd(), name, &now, unix.AT_SYMLINK_NOFOLLOW); err != nil || !sameFile(&now, st) {
		// changed after the copy: left alone; the next pass sees a different file
		// under a name the vault already has, and halts for a person.
		mv.waiting++
		return ""
	}
	hidden := movingPrefix + newID()
	if !counted {
		if err := mv.m.countDone(mv.folder, size, pendingFor(st, hidden)); err != nil {
			return HaltStateWrite
		}
	} else {
		mv.m.setPending(pendingFor(st, hidden))
		if err := mv.m.save(); err != nil {
			return HaltStateWrite
		}
	}
	// not now after all: the count is taken back (the copy stays; a later pass
	// finds it under its name and removes only the source)
	later := func() string {
		if err := mv.m.uncount(mv.folder, size); err != nil {
			return HaltStateWrite
		}
		mv.waiting++
		return ""
	}
	leased := false
	if fd >= 0 {
		_, err := unix.FcntlInt(uintptr(fd), unix.F_SETLEASE, unix.F_WRLCK)
		switch {
		case err == nil:
			leased = true
		case errors.Is(err, unix.EINVAL): // no leases on this filesystem (FUSE)
		default:
			return later()
		}
	}
	release := func() {
		if leased {
			_, _ = unix.FcntlInt(uintptr(fd), unix.F_SETLEASE, unix.F_UNLCK)
		}
	}
	if err := renameNoReplaceAt(sd.fd(), name, hidden); err != nil {
		release()
		if errors.Is(err, unix.ENOENT) {
			return later()
		}
		return HaltSourceUnlink
	}
	var hst unix.Stat_t
	ok := unix.Fstatat(sd.fd(), hidden, &hst, unix.AT_SYMLINK_NOFOLLOW) == nil && sameInode(&hst, st)
	if ok && leased {
		t, err := unix.FcntlInt(uintptr(fd), unix.F_GETLEASE, 0)
		ok = err == nil && t == unix.F_WRLCK
	}
	if !ok {
		// another file took the name, or someone opened it: put the name back
		release()
		if err := renameNoReplaceAt(sd.fd(), hidden, name); err != nil {
			logf("an original could not get its name back (the name was taken): kept under a hidden name")
			return HaltConflict
		}
		return later()
	}
	mv.hook("m-before-unlink")
	err := unix.Unlinkat(sd.fd(), hidden, 0)
	release()
	if err != nil {
		return HaltSourceUnlink
	}
	if err := sd.f.Sync(); err != nil {
		logf("source folder fsync failed after an unlink")
	}
	mv.hook("m-after-unlink")
	mv.moved++
	mv.m.success()
	return ""
}

// openElsewhere: a write lease can only be taken when no other process has the
// file open (any mode, mmap included). Filesystems without leases (FUSE) answer
// EINVAL; there, the file counts as not open.
func openElsewhere(fd int) bool {
	_, err := unix.FcntlInt(uintptr(fd), unix.F_SETLEASE, unix.F_WRLCK)
	if err == nil {
		_, _ = unix.FcntlInt(uintptr(fd), unix.F_SETLEASE, unix.F_UNLCK)
		return false
	}
	return !errors.Is(err, unix.EINVAL)
}

// guard: vault still mounted, enough free space for `need` more bytes, array
// healthy (waits while a check runs). Run before each file and every ~30 s.
func (mv *mover) guard(need int64) string {
	mv.lastGuard = time.Now()
	if !mv.isMounted() {
		return HaltNotMounted
	}
	free, err := freeBytes(mv.stateDir)
	if err != nil {
		return HaltLowSpace
	}
	if free-need-need/50-(1<<20) < mv.minFree {
		return HaltLowSpace
	}
	return mv.e.waitArray(mv.m)
}

func (mv *mover) guardDue() bool {
	return time.Since(mv.lastGuard) >= mv.e.testDur(guardEvery, time.Second)
}

func setTimesAt(dirfd int, name string, st *unix.Stat_t) {
	ts := []unix.Timespec{{Sec: st.Atim.Sec, Nsec: st.Atim.Nsec}, {Sec: st.Mtim.Sec, Nsec: st.Mtim.Nsec}}
	_ = unix.UtimesNanoAt(dirfd, name, ts, unix.AT_SYMLINK_NOFOLLOW)
}

// copyVerify: copy to a partial, verify it from the disk, move it into place.
// "" (in place), "skip" (the source changed: retried later), stopPaused, or a halt.
func (mv *mover) copyVerify(src int, dd *dirRef, name string, st *unix.Stat_t) string {
	if r := mv.guard(st.Size); r != "" {
		return r
	}
	pname := partialPrefix + newID()
	out, err := unix.Openat(dd.fd(), pname, unix.O_RDWR|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return mv.vaultErr(HaltCopyWrite)
	}
	outOpen := true
	drop := func() {
		if outOpen {
			unix.Close(out)
			outOpen = false
		}
		_ = unix.Unlinkat(dd.fd(), pname, 0)
	}
	_ = unix.Fadvise(src, 0, 0, unix.FADV_SEQUENTIAL)
	h := sha256.New()
	var copied int64
	firstMiB := false
	for {
		n, err := unix.Read(src, mv.buf)
		if err != nil {
			if errors.Is(err, unix.EINTR) {
				continue
			}
			drop()
			return HaltSourceRead
		}
		if n == 0 {
			break
		}
		h.Write(mv.buf[:n])
		if err := writeAll(out, mv.buf[:n]); err != nil {
			drop()
			if errors.Is(err, unix.ENOSPC) {
				return HaltLowSpace
			}
			return mv.vaultErr(HaltCopyWrite)
		}
		copied += int64(n)
		mv.m.addWork("copying", int64(n))
		if !firstMiB && copied >= 1<<20 {
			firstMiB = true
			mv.hook("m-copy") // part of the file is written, the rest not yet
		}
		if mv.m.stopped() {
			drop()
			return stopPaused
		}
		if mv.guardDue() {
			if r := mv.guard(st.Size - copied); r != "" {
				drop()
				return r
			}
		}
	}
	if copied != st.Size {
		drop()
		return "skip"
	}
	mv.m.setStage("checking") // fsync, eviction and the read-back
	if err := unix.Fsync(out); err != nil {
		drop()
		return mv.vaultErr(HaltCopyWrite)
	}
	if unix.Fchown(out, int(st.Uid), int(st.Gid)) != nil || unix.Fchmod(out, st.Mode&0o7777) != nil {
		drop()
		return mv.vaultErr(HaltCopyWrite)
	}
	mv.hook("m-fsynced")
	var now unix.Stat_t
	if unix.Fstat(src, &now) != nil || !sameFile(&now, st) {
		drop()
		return "skip"
	}
	_ = unix.Fadvise(src, 0, 0, unix.FADV_DONTNEED)
	var sum [32]byte
	copy(sum[:], h.Sum(nil))

	// What is on the disk: the ciphertext file behind the copy, synced and evicted
	// together with the FUSE file; mincore must show no page of either.
	rel := filepath.Join(dd.rel, pname)
	var cipher *os.File
	if mv.vault != nil {
		cipher, err = mv.vault.cipherFile(rel, out)
		if err != nil {
			logf("read-back check: %s", safeErr(err))
			drop()
			return mv.vaultErr(HaltNotEvicted)
		}
		defer cipher.Close()
		if err := unix.Fdatasync(int(cipher.Fd())); err != nil {
			drop()
			return HaltCopyWrite
		}
		mv.e.testCorrupt(cipher)
	}
	if err := evict(out, st.Size); err != nil {
		logf("read-back check: copy not evicted: %s", safeErr(err))
		drop()
		return mv.vaultErr(HaltNotEvicted)
	}
	if cipher != nil {
		if err := evict(int(cipher.Fd()), cipherSize(st.Size)); err != nil {
			logf("read-back check: ciphertext not evicted: %s", safeErr(err))
			drop()
			return HaltNotEvicted
		}
	}
	unix.Close(out)
	outOpen = false
	mv.hook("m-evicted")

	// One read of the copy, from the disk.
	got, r := mv.readBack(dd, pname, st.Size)
	if r == stopPaused || r == HaltNotMounted {
		drop()
		return r
	}
	if r == "" && got != sum {
		r = HaltChecksum
	}
	if r == HaltCopyRead {
		// a read error while the service (and gocryptfs with it) is being stopped
		// is not a bad copy
		for i := 0; i < 20 && !mv.e.shuttingDown.Load() && mv.isMounted(); i++ {
			time.Sleep(100 * time.Millisecond)
		}
		if mv.e.shuttingDown.Load() || !mv.isMounted() {
			drop()
			return HaltNotMounted
		}
	}
	if r != "" {
		if r == HaltChecksum || r == HaltCopyRead {
			mv.quarantine(dd, pname)
			mv.m.checkFailed()
			logf("read-back check failed: the copy was set aside, the original kept")
		} else {
			drop()
		}
		return r
	}
	if cipher != nil {
		_ = unix.Fadvise(int(cipher.Fd()), 0, 0, unix.FADV_DONTNEED)
	}
	mv.hook("m-verified")
	setTimesAt(dd.fd(), pname, st)
	if err := renameNoReplaceAt(dd.fd(), pname, name); err != nil {
		_ = unix.Unlinkat(dd.fd(), pname, 0)
		if errors.Is(err, os.ErrExist) {
			return HaltConflict
		}
		return mv.vaultErr(HaltCopyWrite)
	}
	mv.hook("m-renamed")
	return ""
}

// readBack hashes a file of the destination; stopPaused, a guard's halt, or
// HaltCopyRead on any error (or a short file).
func (mv *mover) readBack(dd *dirRef, name string, size int64) ([32]byte, string) {
	var sum [32]byte
	fd, err := unix.Openat(dd.fd(), name, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return sum, mv.vaultErr(HaltCopyRead)
	}
	defer unix.Close(fd)
	_ = unix.Fadvise(fd, 0, 0, unix.FADV_SEQUENTIAL)
	h := sha256.New()
	var n64 int64
	for {
		n, err := unix.Read(fd, mv.buf)
		if err != nil {
			if errors.Is(err, unix.EINTR) {
				continue
			}
			return sum, mv.vaultErr(HaltCopyRead)
		}
		if n == 0 {
			break
		}
		h.Write(mv.buf[:n])
		n64 += int64(n)
		mv.m.addWork("checking", int64(n))
		if mv.m.stopped() {
			return sum, stopPaused
		}
		if mv.guardDue() {
			if r := mv.guard(0); r != "" {
				return sum, r
			}
		}
	}
	_ = unix.Fadvise(fd, 0, 0, unix.FADV_DONTNEED)
	if n64 != size {
		return sum, HaltCopyRead
	}
	copy(sum[:], h.Sum(nil))
	return sum, ""
}

// verifyExisting: a copy already under the final name (from before a restart)
// is compared, from the disk, with the source; different content is a conflict.
func (mv *mover) verifyExisting(src int, dd *dirRef, name string, size int64) string {
	if r := mv.guard(0); r != "" {
		return r
	}
	dfd, err := unix.Openat(dd.fd(), name, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return mv.vaultErr(HaltCopyRead)
	}
	if mv.vault != nil {
		cipher, err := mv.vault.cipherFile(filepath.Join(dd.rel, name), dfd)
		if err == nil {
			err = evict(int(cipher.Fd()), cipherSize(size))
			cipher.Close()
		}
		if err != nil {
			unix.Close(dfd)
			return mv.vaultErr(HaltNotEvicted)
		}
	}
	err = evict(dfd, size)
	unix.Close(dfd)
	if err != nil {
		return mv.vaultErr(HaltNotEvicted)
	}
	got, r := mv.readBack(dd, name, size)
	if r != "" {
		return r
	}
	if _, err := unix.Seek(src, 0, 0); err != nil {
		return HaltSourceRead
	}
	h := sha256.New()
	for {
		n, err := unix.Read(src, mv.buf)
		if err != nil {
			if errors.Is(err, unix.EINTR) {
				continue
			}
			return HaltSourceRead
		}
		if n == 0 {
			break
		}
		h.Write(mv.buf[:n])
		mv.m.addWork("checking", int64(n))
		if mv.m.stopped() {
			return stopPaused
		}
	}
	var want [32]byte
	copy(want[:], h.Sum(nil))
	if got != want {
		return HaltConflict
	}
	return ""
}

// quarantine keeps a copy that failed its check under a hidden name, for a person.
func (mv *mover) quarantine(dd *dirRef, pname string) {
	if err := renameNoReplaceAt(dd.fd(), pname, badPrefix+newID()); err != nil {
		logf("the failed copy could not be set aside; it stays as a partial copy")
	}
}

func writeAll(fd int, b []byte) error {
	for len(b) > 0 {
		n, err := unix.Write(fd, b)
		if err != nil {
			if errors.Is(err, unix.EINTR) {
				continue
			}
			return err
		}
		b = b[n:]
	}
	return nil
}

// renameNoReplaceAt moves a name within one directory only if the new name does
// not exist (os.ErrExist otherwise).
func renameNoReplaceAt(dirfd int, from, to string) error {
	err := unix.Renameat2(dirfd, from, dirfd, to, unix.RENAME_NOREPLACE)
	if err == nil {
		return nil
	}
	if errors.Is(err, unix.EEXIST) {
		return os.ErrExist
	}
	if !errors.Is(err, unix.EINVAL) && !errors.Is(err, unix.ENOSYS) {
		return err
	}
	// No RENAME_NOREPLACE on this filesystem: a hard link also refuses an existing name.
	if err := unix.Linkat(dirfd, from, dirfd, to, 0); err != nil {
		if errors.Is(err, unix.EEXIST) {
			return os.ErrExist
		}
		return err
	}
	return unix.Unlinkat(dirfd, from, 0)
}

// ---- ioprio ----

const (
	ioprioWhoProcess = 1
	ioprioWhoPgrp    = 2
	ioprioClassShift = 13
)

func ioprioIdle() int          { return 3 << ioprioClassShift }
func ioprioBestEffortLow() int { return 2<<ioprioClassShift | 7 }
func ioprioBestEffort() int    { return 2<<ioprioClassShift | 4 }

func ioprioSet(which, who, prio int) error {
	_, _, e := unix.Syscall(unix.SYS_IOPRIO_SET, uintptr(which), uintptr(who), uintptr(prio))
	if e != 0 {
		return e
	}
	return nil
}
