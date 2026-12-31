package main

// Moving files into a vault (and back out), one file at a time:
//
//	skip files that are open (a write lease can't be taken) or changed in the last N minutes
//	copy at idle IO priority to a hidden partial name, fsync, keep mode/owner/times, rename, fsync dir
//	drop both from the page cache, read the copy back (through the mount when moving in) and compare SHA-256
//	check the source didn't change meanwhile and still isn't open, then unlink it
//
// A kill at any point leaves the source in place until its copy was verified;
// a restart resumes (partials are removed, verified copies are reused). The
// progress is counts and bytes only. Nothing here logs a name or a path.

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

const partialPrefix = ".tl-partial-"

type Progress struct {
	Direction    string    `json:"direction"` // "in" (into the vaults) or "out" (back to plain folders)
	Running      bool      `json:"running"`
	Finished     bool      `json:"finished"`
	Stopped      string    `json:"stopped,omitempty"` // fixed vocabulary
	FilesTotal   int64     `json:"files_total"`
	BytesTotal   int64     `json:"bytes_total"`
	FilesDone    int64     `json:"files_done"`
	BytesDone    int64     `json:"bytes_done"`
	SkippedOpen  int64     `json:"skipped_open"`
	SkippedYoung int64     `json:"skipped_young"`
	SkippedOther int64     `json:"skipped_other"`
	Failed       int64     `json:"failed"`
	Conflicts    int64     `json:"conflicts"` // same name, different content at the destination: left alone
	Updated      time.Time `json:"updated"`
}

type migration struct {
	mu   sync.Mutex
	p    Progress
	stop chan struct{}
	once sync.Once
	done chan struct{}
	dir  string
}

func (m *migration) cancel() { m.once.Do(func() { close(m.stop) }) }
func (m *migration) running() bool {
	select {
	case <-m.done:
		return false
	default:
		return true
	}
}
func (m *migration) progress() Progress {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.p
}
func (m *migration) update(f func(*Progress)) {
	m.mu.Lock()
	f(&m.p)
	m.p.Updated = time.Now().UTC().Truncate(time.Second)
	data, _ := json.Marshal(m.p)
	m.mu.Unlock()
	_ = os.WriteFile(filepath.Join(m.dir, "migrate.json"), data, 0o600)
}
func (m *migration) stopped() bool {
	select {
	case <-m.stop:
		return true
	default:
		return false
	}
}

func readProgress(dir string) (Progress, bool) {
	data, err := os.ReadFile(filepath.Join(dir, "migrate.json"))
	if err != nil {
		return Progress{}, false
	}
	var p Progress
	if json.Unmarshal(data, &p) != nil {
		return Progress{}, false
	}
	p.Running = false
	return p, true
}

// StartMigration starts moving files in ("in") or out ("out") in the background.
func (e *Engine) StartMigration(dir string) error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if !e.cfg.Approved {
		return errors.New("migration is disabled: config.json has no \"approved\": true")
	}
	if dir != "in" && dir != "out" {
		return errors.New("direction must be in or out")
	}
	if e.phase != PhaseSettingUp && e.phase != PhaseOpen {
		return ErrWrongPhase
	}
	if e.mig != nil && e.mig.running() {
		return ErrBusy
	}
	for _, en := range e.cfg.Entries {
		if (dir == "in" && en.MigrateFrom == "") || (dir == "out" && en.RestoreTo == "") {
			return fmt.Errorf("entry %s has no folder for this direction", en.Label)
		}
	}
	e.startMigrationLocked(dir)
	return nil
}

func (e *Engine) StopMigration() {
	e.mu.Lock()
	m := e.mig
	e.mu.Unlock()
	if m != nil {
		m.cancel()
		<-m.done
	}
}

func (e *Engine) startMigrationLocked(dir string) {
	st := loadState(e.dir)
	st.Migrating = dir
	_ = saveState(e.dir, st)
	m := &migration{stop: make(chan struct{}), done: make(chan struct{}), dir: e.dir,
		p: Progress{Direction: dir, Running: true}}
	e.mig = m
	entries := append([]Entry(nil), e.cfg.Entries...)
	minAge := time.Duration(e.cfg.SkipYoungerMinutes) * time.Minute
	minFree := e.cfg.MinFreeBytes
	ioPriority := e.cfg.IOPriority
	var gocryptfsPgids []int
	for _, mt := range e.mounts {
		if mt.cmd != nil && mt.cmd.Process != nil {
			gocryptfsPgids = append(gocryptfsPgids, mt.cmd.Process.Pid)
		}
	}
	go func() {
		defer close(m.done)
		// All of this goroutine's IO happens on one OS thread at idle IO priority;
		// gocryptfs's process groups are lowered too while it runs.
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()
		prio := ioprioIdle()
		if ioPriority == "best-effort" {
			prio = ioprioBestEffortLow()
		}
		_ = ioprioSet(ioprioWhoProcess, 0, prio)
		for _, pg := range gocryptfsPgids {
			_ = ioprioSet(ioprioWhoPgrp, pg, prio)
		}
		defer func() {
			for _, pg := range gocryptfsPgids {
				_ = ioprioSet(ioprioWhoPgrp, pg, ioprioBestEffort())
			}
		}()
		e.events.Add("migration_started", dir)
		mv := &mover{m: m, minAge: minAge, minFree: minFree, stateDir: e.dir, step: e.stepHook}
		// totals first
		for _, en := range entries {
			src, _ := pair(en, dir)
			mv.count(src)
		}
		reason := ""
		for _, en := range entries {
			src, dst := pair(en, dir)
			mounted := en.Mountpoint
			if !isGocryptfsMount(mounted) {
				reason = "vault_not_mounted"
				break
			}
			if err := os.MkdirAll(dst, 0o755); err != nil {
				reason = "destination_unavailable"
				break
			}
			// the folder itself keeps its owner and mode (the vault's root starts as root 0700)
			if info, err := os.Stat(src); err == nil {
				_ = mkdirLike(dst, info)
			}
			if r := mv.tree(src, dst, src); r != "" {
				reason = r
				break
			}
		}
		pr := m.progress()
		finished := reason == "" && pr.SkippedOpen == 0 && pr.SkippedYoung == 0 && pr.Failed == 0 && pr.SkippedOther == 0 && pr.Conflicts == 0
		m.update(func(p *Progress) {
			p.Running = false
			p.Finished = finished
			p.Stopped = reason
		})
		if reason == "" {
			st := loadState(e.dir)
			if finished {
				st.Migrating = ""
			}
			_ = saveState(e.dir, st)
		}
		e.events.Add("migration_ended", fmt.Sprintf("%s files=%d bytes=%d skipped=%d conflicts=%d failed=%d %s",
			dir, pr.FilesDone, pr.BytesDone, pr.SkippedOpen+pr.SkippedYoung+pr.SkippedOther, pr.Conflicts, pr.Failed, reason))
	}()
}

func pair(en Entry, dir string) (string, string) {
	if dir == "in" {
		return en.MigrateFrom, en.Mountpoint
	}
	return en.Mountpoint, en.RestoreTo
}

type mover struct {
	step     func(string) // test mode: named points of a move (see file())
	m        *migration
	minAge   time.Duration
	minFree  int64
	stateDir string
}

func (mv *mover) count(root string) {
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if d.Type().IsRegular() && !strings.HasPrefix(d.Name(), partialPrefix) {
			if info, err := d.Info(); err == nil {
				mv.m.update(func(pr *Progress) { pr.FilesTotal++; pr.BytesTotal += info.Size() })
			}
		}
		return nil
	})
}

// tree moves the contents of src into dst; returns a stop reason or "".
func (mv *mover) tree(src, dst, root string) string {
	if mv.m.stopped() {
		return "stopped"
	}
	// partial copies from an interrupted run
	if olds, _ := filepath.Glob(filepath.Join(dst, partialPrefix+"*")); len(olds) > 0 {
		for _, o := range olds {
			_ = os.Remove(o)
		}
	}
	ents, err := os.ReadDir(src)
	if err != nil {
		mv.m.update(func(p *Progress) { p.Failed++ })
		return ""
	}
	for _, d := range ents {
		if mv.m.stopped() {
			return "stopped"
		}
		if strings.HasPrefix(d.Name(), partialPrefix) {
			continue
		}
		s, t := filepath.Join(src, d.Name()), filepath.Join(dst, d.Name())
		info, err := os.Lstat(s)
		if err != nil {
			mv.m.update(func(p *Progress) { p.Failed++ })
			continue
		}
		switch {
		case info.IsDir():
			if err := mkdirLike(t, info); err != nil {
				mv.m.update(func(p *Progress) { p.Failed++ })
				continue
			}
			if r := mv.tree(s, t, root); r != "" {
				return r
			}
			setTimes(t, info)
			_ = os.Remove(s) // only succeeds once it is empty
		case info.Mode()&os.ModeSymlink != 0:
			if err := moveSymlink(s, t, info); err != nil {
				mv.m.update(func(p *Progress) { p.Failed++ })
			} else {
				mv.m.update(func(p *Progress) { p.FilesDone++ })
			}
		case info.Mode().IsRegular():
			if r := mv.file(s, t, info); r != "" {
				return r
			}
		default:
			mv.m.update(func(p *Progress) { p.SkippedOther++ })
		}
	}
	return ""
}

func (mv *mover) file(src, dst string, info os.FileInfo) string {
	st := info.Sys().(*syscall.Stat_t)
	changed := time.Unix(st.Ctim.Sec, st.Ctim.Nsec)
	if info.ModTime().After(changed) {
		changed = info.ModTime()
	}
	if time.Since(changed) < mv.minAge {
		mv.m.update(func(p *Progress) { p.SkippedYoung++ })
		return ""
	}
	if isOpenElsewhere(src) {
		mv.m.update(func(p *Progress) { p.SkippedOpen++ })
		return ""
	}
	var srcSum [32]byte
	if d, err := os.Lstat(dst); err == nil {
		// The destination already has this name. Copies are only ever renamed into
		// place complete, so this is a finished copy from an interrupted run (same
		// content: only the source is left to remove) or a different file: never
		// overwritten, counted as a conflict and left for a person to sort out.
		if !d.Mode().IsRegular() || d.Size() != info.Size() {
			mv.m.update(func(p *Progress) { p.Conflicts++ })
			return ""
		}
		var err1, err2 error
		srcSum, err1 = sha256File(src)
		dropCache(dst)
		dstSum, err2 := sha256File(dst)
		if err1 != nil || err2 != nil {
			mv.m.update(func(p *Progress) { p.Failed++ })
			return ""
		}
		if dstSum != srcSum {
			mv.m.update(func(p *Progress) { p.Conflicts++ })
			return ""
		}
	} else {
		var sfs unix.Statfs_t
		if err := unix.Statfs(mv.stateDir, &sfs); err == nil {
			free := int64(sfs.Bavail) * int64(sfs.Bsize)
			if free-info.Size() < mv.minFree {
				return "low_free_space"
			}
		}
		// One read of the source: hashed while it is copied.
		sum, err := copyDurable(src, dst, info, mv.hook)
		if errors.Is(err, os.ErrExist) {
			mv.m.update(func(p *Progress) { p.Conflicts++ })
			return ""
		}
		if err != nil {
			mv.m.update(func(p *Progress) { p.Failed++ })
			return ""
		}
		srcSum = sum
		// One read of the copy, from the disk (through the mount when moving in).
		mv.hook("m-readback")
		dropCache(dst)
		got, err := sha256File(dst)
		if err != nil || got != srcSum {
			mv.m.update(func(p *Progress) { p.Failed++ })
			return ""
		}
	}
	dropCache(src)
	// The source must be exactly what was copied and still not open.
	now, err := os.Lstat(src)
	if err != nil || now.Size() != info.Size() || !now.ModTime().Equal(info.ModTime()) ||
		now.Sys().(*syscall.Stat_t).Ino != st.Ino || isOpenElsewhere(src) {
		mv.m.update(func(p *Progress) { p.SkippedOpen++ })
		return ""
	}
	mv.hook("m-before-unlink")
	if err := os.Remove(src); err != nil {
		mv.m.update(func(p *Progress) { p.Failed++ })
		return ""
	}
	_ = fsyncDir(filepath.Dir(src))
	mv.hook("m-after-unlink")
	mv.m.update(func(p *Progress) { p.FilesDone++; p.BytesDone += info.Size() })
	return ""
}

// copyDurable copies src to a hidden partial file next to dst while hashing what
// it read, fsyncs it, sets owner, mode and times, and moves it to dst without
// ever replacing an existing file (os.ErrExist then). Returns the source's SHA-256.
func (mv *mover) hook(name string) {
	if mv.step != nil {
		mv.step(name)
	}
}

func copyDurable(src, dst string, info os.FileInfo, hook func(string)) ([32]byte, error) {
	if hook == nil {
		hook = func(string) {}
	}
	var sum [32]byte
	in, err := os.Open(src)
	if err != nil {
		return sum, err
	}
	defer in.Close()
	tmp := filepath.Join(filepath.Dir(dst), partialPrefix+newID())
	out, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return sum, err
	}
	ok := false
	defer func() {
		if !ok {
			out.Close()
			_ = os.Remove(tmp)
		}
	}()
	h := sha256.New()
	tee := io.TeeReader(in, h)
	buf := make([]byte, 1<<20)
	if _, err := io.CopyBuffer(out, io.LimitReader(tee, 1<<20), buf); err != nil {
		return sum, err
	}
	hook("m-copy") // the first MiB is written, the rest not yet
	if _, err := io.CopyBuffer(out, tee, buf); err != nil {
		return sum, err
	}
	copy(sum[:], h.Sum(nil))
	if err := out.Sync(); err != nil {
		return sum, err
	}
	hook("m-fsynced")
	st := info.Sys().(*syscall.Stat_t)
	if err := out.Chown(int(st.Uid), int(st.Gid)); err != nil {
		return sum, err
	}
	if err := out.Chmod(info.Mode().Perm() | (info.Mode() & (os.ModeSetuid | os.ModeSetgid | os.ModeSticky))); err != nil {
		return sum, err
	}
	if err := out.Close(); err != nil {
		return sum, err
	}
	ok = true
	setTimes(tmp, info)
	if err := renameNoReplace(tmp, dst); err != nil {
		_ = os.Remove(tmp)
		return sum, err
	}
	hook("m-renamed")
	return sum, fsyncDir(filepath.Dir(dst))
}

// renameNoReplace moves tmp to dst only if dst does not exist (os.ErrExist otherwise).
func renameNoReplace(tmp, dst string) error {
	err := unix.Renameat2(unix.AT_FDCWD, tmp, unix.AT_FDCWD, dst, unix.RENAME_NOREPLACE)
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
	if err := os.Link(tmp, dst); err != nil {
		if errors.Is(err, os.ErrExist) {
			return os.ErrExist
		}
		return err
	}
	return os.Remove(tmp)
}

func mkdirLike(path string, info os.FileInfo) error {
	if err := os.Mkdir(path, info.Mode().Perm()); err != nil && !errors.Is(err, os.ErrExist) {
		return err
	}
	st := info.Sys().(*syscall.Stat_t)
	_ = os.Lchown(path, int(st.Uid), int(st.Gid))
	return os.Chmod(path, info.Mode().Perm())
}

func moveSymlink(src, dst string, info os.FileInfo) error {
	target, err := os.Readlink(src)
	if err != nil {
		return err
	}
	if cur, err := os.Readlink(dst); err != nil || cur != target {
		_ = os.Remove(dst)
		if err := os.Symlink(target, dst); err != nil {
			return err
		}
	}
	st := info.Sys().(*syscall.Stat_t)
	_ = os.Lchown(dst, int(st.Uid), int(st.Gid))
	_ = fsyncDir(filepath.Dir(dst))
	if err := os.Remove(src); err != nil {
		return err
	}
	return fsyncDir(filepath.Dir(src))
}

func setTimes(path string, info os.FileInfo) {
	st := info.Sys().(*syscall.Stat_t)
	ts := []unix.Timespec{
		{Sec: st.Atim.Sec, Nsec: st.Atim.Nsec},
		{Sec: st.Mtim.Sec, Nsec: st.Mtim.Nsec},
	}
	_ = unix.UtimesNanoAt(unix.AT_FDCWD, path, ts, unix.AT_SYMLINK_NOFOLLOW)
}

func sha256File(path string) ([32]byte, error) {
	var sum [32]byte
	f, err := os.Open(path)
	if err != nil {
		return sum, err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return sum, err
	}
	copy(sum[:], h.Sum(nil))
	return sum, nil
}

func dropCache(path string) {
	f, err := os.Open(path)
	if err != nil {
		return
	}
	defer f.Close()
	_ = unix.Fadvise(int(f.Fd()), 0, 0, unix.FADV_DONTNEED)
}

// isOpenElsewhere: a write lease can only be taken when no other process has
// the file open (any mode, mmap included). Filesystems without lease support
// (FUSE) answer EINVAL; there, the file counts as not open.
func isOpenElsewhere(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return true
	}
	defer f.Close()
	fd := int(f.Fd())
	_, err = unix.FcntlInt(uintptr(fd), unix.F_SETLEASE, unix.F_WRLCK)
	if err == nil {
		_, _ = unix.FcntlInt(uintptr(fd), unix.F_SETLEASE, unix.F_UNLCK)
		return false
	}
	return !errors.Is(err, unix.EINVAL)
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
