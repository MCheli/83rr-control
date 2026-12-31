package main

// The migration: moving the plain folders into their vaults (or back out), one
// file at a time, folder by folder in config order. See mover.go for one file,
// switch.go for an in-place folder's switch, progress.go for speed and ETA.
//
// It halts at the first problem (a fixed reason in state.json; a restart does
// not resume, `ctl migrate-in` does). A plain restart, crash or power cut
// without a halt resumes by itself. Totals are counted once when a run first
// starts and kept in run.json (no names, counts and bytes only).

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"sync"
	"time"

	"golang.org/x/sys/unix"
)

// Halt reasons (fixed vocabulary; the page shows plain words for each).
const (
	HaltChecksum      = "checksum_mismatch"
	HaltCopyRead      = "copy_read_error"
	HaltCopyWrite     = "copy_write_error"
	HaltSourceRead    = "source_read_error"
	HaltSourceUnlink  = "source_unlink_error"
	HaltConflict      = "name_conflict"
	HaltLowSpace      = "low_free_space"
	HaltDegraded      = "array_degraded"
	HaltArrayUnknown  = "array_unreadable"
	HaltNotMounted    = "vault_not_mounted"
	HaltNotEvicted    = "cache_not_evicted"
	HaltUnsupported   = "unsupported_file"
	HaltSwitch        = "switch_inconsistent"
	HaltFinalCheck    = "final_check_failed"
	HaltFirstLock     = "first_lock_failed"
	HaltStateWrite    = "state_write_error"
	stopPaused        = "paused" // not a halt: paused (by a person, or a session ended)
	retryEvery        = 10 * time.Minute
	guardEvery        = 30 * time.Second
	arrayPollEvery    = 30 * time.Second
	firstLockAttempts = 60
)

var HaltReasons = []string{HaltChecksum, HaltCopyRead, HaltCopyWrite, HaltSourceRead, HaltSourceUnlink,
	HaltConflict, HaltLowSpace, HaltDegraded, HaltArrayUnknown, HaltNotMounted, HaltNotEvicted,
	HaltUnsupported, HaltSwitch, HaltFinalCheck, HaltFirstLock, HaltStateWrite}

// ---- persisted run (run.json) ------------------------------------------------

type FolderRun struct {
	Label      string `json:"label"`
	FilesTotal int64  `json:"files_total"`
	BytesTotal int64  `json:"bytes_total"`
	FilesDone  int64  `json:"files_done"`
	BytesDone  int64  `json:"bytes_done"`
	Done       bool   `json:"done"`
}

// Pending: the last file counted as done before its source was unlinked, so a
// restart between the two doesn't count it twice.
type Pending struct {
	Dev    uint64 `json:"dev"`
	Ino    uint64 `json:"ino"`
	Size   int64  `json:"size"`
	Mtime  int64  `json:"mtime_ns"`
	Hidden string `json:"hidden,omitempty"` // its name for the instant before the unlink
}

type RunState struct {
	Direction    string      `json:"direction"`
	Started      time.Time   `json:"started"`
	Folders      []FolderRun `json:"folders"`
	ChecksFailed int64       `json:"checks_failed"`
	LastSuccess  *time.Time  `json:"last_success,omitempty"`
	LastProgress *time.Time  `json:"last_progress,omitempty"`
	Pending      *Pending    `json:"pending,omitempty"`
	Active       float64     `json:"active_s"`
	Work         float64     `json:"work"`
	Samples      []Sample    `json:"samples,omitempty"`
	Done         bool        `json:"done"`
	Locked       bool        `json:"locked,omitempty"` // lock_when_done did the first lock
	// PercentShown: the highest overall percentage shown so far. A restart drops
	// the partial copy of the file in progress; the overall bar does not go back.
	PercentShown float64 `json:"percent_shown,omitempty"`
}

func runPath(dir string) string { return filepath.Join(dir, "run.json") }

func loadRun(dir string) (*RunState, bool) {
	data, err := os.ReadFile(runPath(dir))
	if err != nil {
		return nil, false
	}
	var r RunState
	if json.Unmarshal(data, &r) != nil {
		return nil, false
	}
	return &r, true
}

// ---- live state ----------------------------------------------------------------

type currentFile struct {
	folder  int
	size    int64
	stage   string // copying | checking
	copied  int64
	checked int64
	both    bool // re-checking a copy from before a restart: the source and the copy are read
}

type migration struct {
	mu      sync.Mutex
	run     RunState
	stop    chan struct{}
	once    sync.Once
	done    chan struct{}
	dir     string
	waiting string // "", "array", "retry", "finishing"
	waitN   int64  // files waiting (in use or recently changed) in this pass
	retryAt time.Time
	folder  int
	cur     *currentFile
	tick    time.Time
	saveErr error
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
func (m *migration) stopped() bool {
	select {
	case <-m.stop:
		return true
	default:
		return false
	}
}

// sleep waits d or until stopped; false when stopped.
func (m *migration) sleep(d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-m.stop:
		return false
	case <-t.C:
		return true
	}
}

// accrue adds the running time since the last tick (only while not waiting).
func (m *migration) accrueLocked() {
	now := time.Now()
	if !m.tick.IsZero() && m.waiting == "" {
		m.run.Active += now.Sub(m.tick).Seconds()
	}
	m.tick = now
}

func (m *migration) setWaiting(w string) {
	m.mu.Lock()
	m.accrueLocked()
	m.waiting = w
	m.mu.Unlock()
}

func (m *migration) setStage(stage string) {
	m.mu.Lock()
	if m.cur != nil {
		m.cur.stage = stage
	}
	m.mu.Unlock()
}

func (m *migration) addWork(stage string, n int64) {
	m.mu.Lock()
	m.accrueLocked()
	m.run.Work += float64(n) / 2
	if m.cur != nil {
		m.cur.stage = stage
		if stage == "copying" {
			m.cur.copied += n
		} else {
			m.cur.checked += n
		}
	}
	t := time.Now().UTC().Truncate(time.Second)
	m.run.LastProgress = &t
	m.mu.Unlock()
}

func (m *migration) setCurrent(c *currentFile) {
	m.mu.Lock()
	m.cur = c
	m.mu.Unlock()
}

// save writes run.json (durably). Errors are kept: a failed save of a done count halts.
func (m *migration) save() error {
	m.mu.Lock()
	m.accrueLocked()
	data, _ := json.Marshal(m.run)
	m.mu.Unlock()
	err := writeFileDurable(runPath(m.dir), data, 0o600)
	m.mu.Lock()
	m.saveErr = err
	m.mu.Unlock()
	return err
}

func (m *migration) sample() {
	m.mu.Lock()
	m.accrueLocked()
	m.run.Samples = addSample(m.run.Samples, Sample{Active: m.run.Active, Work: m.run.Work})
	m.mu.Unlock()
	_ = m.save()
}

// countDone records a finished file before its source is unlinked.
func (m *migration) countDone(folder int, size int64, p *Pending) error {
	m.mu.Lock()
	fr := &m.run.Folders[folder]
	fr.FilesDone++
	fr.BytesDone += size
	m.run.Pending = p
	m.cur = nil // now in the done counts (the page must not count it twice)
	m.mu.Unlock()
	return m.save()
}

// uncount takes a count back (the source turned out to be in use after all).
func (m *migration) uncount(folder int, size int64) error {
	m.mu.Lock()
	fr := &m.run.Folders[folder]
	fr.FilesDone--
	fr.BytesDone -= size
	m.run.Pending = nil
	m.mu.Unlock()
	return m.save()
}

func (m *migration) setPending(p *Pending) {
	m.mu.Lock()
	m.run.Pending = p
	m.mu.Unlock()
}

func (m *migration) success() {
	m.mu.Lock()
	t := time.Now().UTC().Truncate(time.Second)
	m.run.LastSuccess = &t
	m.cur = nil
	m.mu.Unlock()
}

func (m *migration) checkFailed() {
	m.mu.Lock()
	m.run.ChecksFailed++
	m.mu.Unlock()
	_ = m.save()
}

// ---- engine glue -------------------------------------------------------------------

// StartMigration is `ctl migrate-in|out`: a person (or a session) after looking.
// It clears a halt and a pause and starts (or resumes) the run.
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
	if arrayHealth(e.cfg.MDDevice) == arrayUnknown {
		return errors.New("md_device is set but its state can't be read: refusing to start")
	}
	if r, ok := loadRun(e.dir); ok && r.Done && r.Direction == "in" && dir == "in" {
		return errors.New("the move into the vaults already finished (and its old folders were removed)")
	}
	var was string
	if err := updateState(e.dir, func(st *StateFile) {
		was = st.Halted
		st.Migrating, st.Paused, st.Halted, st.HaltedAt = dir, false, "", nil
	}); err != nil {
		return err
	}
	if was != "" {
		e.events.Add("migration_halt_cleared", was)
	}
	e.startMigrationLocked(dir)
	return nil
}

// PauseMigration stops the run within seconds (a partial copy is dropped, the
// source kept). A restart does not resume it; ResumeMigration does.
func (e *Engine) PauseMigration() error {
	e.mu.Lock()
	st := loadState(e.dir)
	if st.Migrating == "" {
		e.mu.Unlock()
		return errors.New("no migration to pause")
	}
	if err := updateState(e.dir, func(st *StateFile) { st.Paused = true }); err != nil {
		e.mu.Unlock()
		return err
	}
	m := e.mig
	e.mu.Unlock()
	if m != nil {
		m.cancel()
		<-m.done
	}
	e.events.Add("migration_paused", "")
	return nil
}

// ResumeMigration undoes a pause. A halt needs `ctl migrate-in` (after a person looked).
func (e *Engine) ResumeMigration() error {
	e.mu.Lock()
	defer e.mu.Unlock()
	st := loadState(e.dir)
	if st.Halted != "" {
		return errors.New("stopped at a problem: a person needs to look first, then run timelock ctl migrate-in")
	}
	if st.Migrating == "" {
		return errors.New("no migration to resume")
	}
	if e.mig != nil && e.mig.running() {
		return nil
	}
	if e.phase != PhaseSettingUp && e.phase != PhaseOpen {
		return ErrWrongPhase
	}
	if !e.cfg.Approved {
		return errors.New("migration is disabled: config.json has no \"approved\": true")
	}
	if err := updateState(e.dir, func(st *StateFile) { st.Paused = false }); err != nil {
		return err
	}
	e.events.Add("migration_resumed", "")
	e.startMigrationLocked(st.Migrating)
	return nil
}

func (e *Engine) StopMigration() { _ = e.PauseMigration() }

func (e *Engine) startMigrationLocked(dir string) {
	m := &migration{stop: make(chan struct{}), done: make(chan struct{}), dir: e.dir}
	if r, ok := loadRun(e.dir); ok && !r.Done && r.Direction == dir && len(r.Folders) == len(e.cfg.Entries) {
		m.run = *r
	} else {
		m.run = RunState{Direction: dir, Started: time.Now().UTC().Truncate(time.Second)}
	}
	e.mig = m
	go e.runMigration(m)
}

func (e *Engine) runMigration(m *migration) {
	defer close(m.done)
	e.mu.Lock()
	entries := append([]Entry(nil), e.cfg.Entries...)
	ioPriority := e.cfg.IOPriority
	e.mu.Unlock()
	// All of this goroutine's IO happens on one OS thread at the configured IO
	// priority; gocryptfs's process groups are lowered while it runs.
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	prio := ioprioIdle()
	if ioPriority == "best-effort" {
		prio = ioprioBestEffortLow()
	}
	_ = ioprioSet(ioprioWhoProcess, 0, prio)
	lowered := e.gocryptfsPgids()
	for _, pg := range lowered {
		_ = ioprioSet(ioprioWhoPgrp, pg, prio)
	}
	defer func() {
		for _, pg := range e.gocryptfsPgids() {
			_ = ioprioSet(ioprioWhoPgrp, pg, ioprioBestEffort())
		}
	}()
	// samples for the speed, and the running time
	tickDone := make(chan struct{})
	defer close(tickDone)
	go func() {
		t := time.NewTicker(sampleEvery)
		defer t.Stop()
		for {
			select {
			case <-tickDone:
				return
			case <-t.C:
				m.sample()
			}
		}
	}()
	m.mu.Lock()
	m.tick = time.Now()
	m.mu.Unlock()
	m.sample() // a first sample, so the speed shows after a few seconds
	e.events.Add("migration_started", m.run.Direction)
	reason := e.migrate(m, entries, prio)
	m.setWaiting("stopped")
	m.setCurrent(nil)
	switch reason {
	case "":
		m.mu.Lock()
		m.run.Done = true
		m.mu.Unlock()
		_ = m.save()
		_ = updateState(e.dir, func(st *StateFile) { st.Migrating = "" })
		e.events.Add("migration_ended", m.run.Direction+" done")
	case stopPaused:
		_ = m.save()
		e.events.Add("migration_ended", m.run.Direction+" paused")
	default:
		_ = m.save()
		e.haltMigration(reason)
	}
}

func (e *Engine) haltMigration(reason string) {
	if reason != HaltChecksum {
		// The service may be being stopped (a reboot or a pod stop can end gocryptfs
		// at the same moment): a problem seen then is not a halt; the move resumes
		// after the restart and meets it again if it is real. A checksum mismatch
		// is never explained by a shutdown.
		for i := 0; i < 30 && !e.shuttingDown.Load(); i++ {
			time.Sleep(100 * time.Millisecond)
		}
		if e.shuttingDown.Load() {
			logf("stopped during shutdown (%s): not a halt, the move resumes after the restart", reason)
			e.events.Add("migration_ended", "shutdown")
			return
		}
	}
	now := time.Now().UTC().Truncate(time.Second)
	var err error
	for try := 0; try < 10; try++ {
		if err = updateState(e.dir, func(st *StateFile) { st.Halted, st.HaltedAt = reason, &now }); err == nil {
			break
		}
		time.Sleep(time.Second)
	}
	if err != nil {
		logf("halt reason not saved: %s", safeErr(err))
	}
	e.events.Add("migration_halted", reason)
}

func (e *Engine) gocryptfsPgids() []int {
	e.mu.Lock()
	defer e.mu.Unlock()
	var out []int
	for _, mt := range e.mounts {
		if mt.cmd != nil && mt.cmd.Process != nil {
			out = append(out, mt.cmd.Process.Pid)
		}
	}
	return out
}

func (e *Engine) testDur(normal, test time.Duration) time.Duration {
	if e.test {
		return test
	}
	return normal
}

// sourceRoot: where an entry's files come from (for "in": the aside folder once
// an in-place entry is switched, its real path before).
func (e *Engine) sourceRoot(en Entry, dir string, st StateFile) string {
	if dir == "out" {
		return en.Mountpoint
	}
	if en.InPlace() {
		if s := st.Switch[en.Label]; s == SwitchAside || s == SwitchRemoved || s == SwitchSwitching {
			return asidePath(en)
		}
	}
	return en.MigrateFrom
}

func (e *Engine) migrate(m *migration, entries []Entry, prio int) string {
	dir := m.run.Direction
	// Totals: counted once, when the run first starts.
	if len(m.run.Folders) != len(entries) {
		st := loadState(e.dir)
		var folders []FolderRun
		for _, en := range entries {
			f, b := countTree(e.sourceRoot(en, dir, st))
			folders = append(folders, FolderRun{Label: en.Label, FilesTotal: f, BytesTotal: b})
		}
		m.mu.Lock()
		m.run.Folders = folders
		m.mu.Unlock()
		if err := m.save(); err != nil {
			return HaltStateWrite
		}
	}
	minAge := time.Duration(e.cfg.SkipYoungerMinutes) * time.Minute
	if e.test {
		if v, err := strconv.Atoi(os.Getenv("TIMELOCK_TEST_MIN_AGE_S")); err == nil {
			minAge = time.Duration(v) * time.Second
		}
	}
	for i, en := range entries {
		if m.run.Folders[i].Done {
			continue
		}
		m.mu.Lock()
		m.folder = i
		m.mu.Unlock()
		if r := e.waitArray(m); r != "" {
			return r
		}
		if dir == "in" && en.InPlace() {
			if r := e.switchFolder(en); r != "" {
				return r
			}
		}
		// a vault mounted at its turn runs at the migration's priority too
		for _, pg := range e.gocryptfsPgids() {
			_ = ioprioSet(ioprioWhoPgrp, pg, prio)
		}
		st := loadState(e.dir)
		srcPath, dstPath := e.sourceRoot(en, dir, st), en.Mountpoint
		vaultPath := en.Mountpoint
		if dir == "out" {
			dstPath = en.RestoreTo
		}
		if !isGocryptfsMount(vaultPath) || !e.vaultAlive(en.Label) {
			return HaltNotMounted
		}
		mv := &mover{m: m, e: e, label: en.Label, folder: i, minAge: minAge, minFree: e.cfg.MinFreeBytes, stateDir: e.dir,
			md: e.cfg.MDDevice, vaultPath: vaultPath, step: e.stepHook}
		if dir == "in" {
			mv.vault = e.vaultSide(en.Label)
			if mv.vault == nil {
				return HaltNotMounted
			}
		} else if err := os.MkdirAll(dstPath, 0o755); err != nil {
			return HaltCopyWrite
		}
		idle := 0
		for pass := 0; ; pass++ {
			r, left := mv.run(srcPath, dstPath)
			if r != "" {
				return r
			}
			if mv.waiting == 0 && left == 0 {
				break
			}
			if mv.waiting == 0 && mv.moved == 0 {
				// something is left that is neither moved nor waiting (a file that
				// appeared behind the pass gets one more pass first)
				if idle++; idle >= 2 {
					return HaltUnsupported
				}
				continue
			}
			idle = 0
			if mv.waiting > 0 {
				m.mu.Lock()
				m.waitN = mv.waiting
				m.retryAt = time.Now().Add(e.testDur(retryEvery, 3*time.Second)).UTC()
				m.mu.Unlock()
				m.setWaiting("retry")
				ok := m.sleep(e.testDur(retryEvery, 3*time.Second))
				m.setWaiting("")
				if !ok {
					return stopPaused
				}
			}
		}
		m.mu.Lock()
		m.run.Folders[i].Done = true
		m.waitN = 0
		m.mu.Unlock()
		if err := m.save(); err != nil {
			return HaltStateWrite
		}
		e.events.Add("migration_folder_done", en.Label)
	}
	if dir != "in" {
		return ""
	}
	m.setWaiting("finishing")
	if r := e.finalCheck(m, entries); r != "" {
		return r
	}
	if !e.cfg.LockWhenDone {
		return ""
	}
	return e.autoFirstLock(m)
}

// waitArray: halts on a degraded or unreadable array, waits while a check runs.
func (e *Engine) waitArray(m *migration) string {
	for {
		switch arrayHealth(e.cfg.MDDevice) {
		case arrayOK:
			m.setWaiting("")
			return ""
		case arrayDegraded:
			return HaltDegraded
		case arrayUnknown:
			return HaltArrayUnknown
		}
		m.setWaiting("array")
		if !m.sleep(e.testDur(arrayPollEvery, time.Second)) {
			return stopPaused
		}
	}
}

// countTree: regular files and symlinks below root (and their bytes), never
// following a link; the migration's own hidden files don't count.
func countTree(root string) (int64, int64) {
	var files, bytes int64
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if p != root && isInternal(d.Name()) {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if d.Type().IsRegular() || d.Type()&fs.ModeSymlink != 0 {
			files++
			if d.Type().IsRegular() {
				if info, err := d.Info(); err == nil {
					bytes += info.Size()
				}
			}
		}
		return nil
	})
	return files, bytes
}

// ---- the end: final check, removal of the empty old folders, first lock ----

// finalCheck: every old folder is empty, every vault holds at least what was
// moved into it (files added through the mount meanwhile count on top), nothing
// counted at the start went missing, no partial or quarantined copy is left, and
// every vault file can be opened and its last block read. Then the empty old
// folders are removed (rmdir only: never anything with content).
func (e *Engine) finalCheck(m *migration, entries []Entry) string {
	st := loadState(e.dir)
	fail := func(what string) string {
		logf("final check: %s", what)
		return HaltFinalCheck
	}
	for i, en := range entries {
		fr := m.run.Folders[i]
		src := e.sourceRoot(en, "in", st)
		if left, _ := countTree(src); left != 0 {
			return fail("an old folder still holds files (" + en.Label + ")")
		}
		if hasNonDir(src) {
			return fail("an old folder still holds something (" + en.Label + ")")
		}
		if fr.FilesDone < fr.FilesTotal || fr.BytesDone < fr.BytesTotal {
			return fail("fewer files or bytes moved than counted at the start (" + en.Label + ")")
		}
		files, bytes, bad := vaultCensus(en.Mountpoint)
		if bad != "" {
			return fail(bad + " (" + en.Label + ")")
		}
		if files < fr.FilesDone || bytes < fr.BytesDone {
			return fail("the vault holds fewer files or bytes than were moved into it (" + en.Label + ")")
		}
		logf("final check %s: %d files, %d bytes in the vault; %d files, %d bytes moved; %d counted at the start",
			en.Label, files, bytes, fr.FilesDone, fr.BytesDone, fr.FilesTotal)
	}
	for _, en := range entries {
		src := e.sourceRoot(en, "in", st)
		if err := removeEmptyTree(src); err != nil {
			return fail("an empty old folder could not be removed (" + en.Label + ")")
		}
		if en.InPlace() {
			if err := updateState(e.dir, func(s *StateFile) { setSwitch(s, en.Label, SwitchRemoved) }); err != nil {
				return HaltStateWrite
			}
		}
	}
	e.events.Add("migration_final_check", "passed")
	return ""
}

func hasNonDir(root string) bool {
	found := false
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			if !errors.Is(err, fs.ErrNotExist) {
				found = true
			}
			return nil
		}
		if !d.IsDir() {
			found = true
			return filepath.SkipAll
		}
		return nil
	})
	return found
}

// vaultCensus counts what a vault holds (through its mount) and reads the last
// block of every file.
func vaultCensus(mount string) (int64, int64, string) {
	var files, bytes int64
	bad := ""
	buf := make([]byte, 4096)
	err := filepath.WalkDir(mount, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			bad = "a vault folder can't be read"
			return filepath.SkipAll
		}
		if p == mount {
			return nil
		}
		if isInternal(d.Name()) {
			bad = "a partial or set-aside copy is still in the vault"
			return filepath.SkipAll
		}
		switch {
		case d.Type()&fs.ModeSymlink != 0:
			files++
		case d.Type().IsRegular():
			f, err := os.OpenFile(p, os.O_RDONLY|unix.O_NOFOLLOW, 0)
			if err != nil {
				bad = "a vault file can't be opened"
				return filepath.SkipAll
			}
			info, err := f.Stat()
			if err == nil && info.Size() > 0 {
				off := info.Size() - int64(len(buf))
				if off < 0 {
					off = 0
				}
				_, err = f.ReadAt(buf[:info.Size()-off], off)
			}
			f.Close()
			if err != nil {
				bad = "a vault file can't be read"
				return filepath.SkipAll
			}
			files++
			bytes += info.Size()
		}
		return nil
	})
	if err != nil && bad == "" {
		bad = "the vault can't be walked"
	}
	return files, bytes, bad
}

// removeEmptyTree removes root and its (empty) subfolders, bottom up, with rmdir
// only: anything with content makes it fail.
func removeEmptyTree(root string) error {
	if _, err := os.Lstat(root); errors.Is(err, os.ErrNotExist) {
		return nil
	}
	var dirs []string
	err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.IsDir() {
			return errors.New("not empty")
		}
		dirs = append(dirs, p)
		return nil
	})
	if err != nil {
		return err
	}
	for i := len(dirs) - 1; i >= 0; i-- {
		if err := unix.Rmdir(dirs[i]); err != nil {
			return err
		}
	}
	return fsyncDir(filepath.Dir(root))
}

// autoFirstLock: lock_when_done. drand can be briefly unreachable: retried for
// about an hour, then a halt.
func (e *Engine) autoFirstLock(m *migration) string {
	for try := 0; try < firstLockAttempts; try++ {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		_, err := e.finishSetup(ctx, true)
		cancel()
		if err == nil {
			m.mu.Lock()
			m.run.Locked = true
			m.mu.Unlock()
			return ""
		}
		logf("first lock after the migration failed (try %d): %s", try+1, safeErr(err))
		if !m.sleep(e.testDur(time.Minute, 2*time.Second)) {
			return stopPaused
		}
	}
	return HaltFirstLock
}

// ---- status ------------------------------------------------------------------

type FolderStatus struct {
	Label      string `json:"label"`
	Display    string `json:"display"`
	State      string `json:"state"` // waiting | moving | done
	FilesTotal int64  `json:"files_total"`
	FilesDone  int64  `json:"files_done"`
	BytesTotal int64  `json:"bytes_total"`
	BytesDone  int64  `json:"bytes_done"`
}

type CurrentStatus struct {
	Label   string  `json:"label"`
	Display string  `json:"display"`
	Index   int64   `json:"index"` // file <index> of <of> in this folder
	Of      int64   `json:"of"`
	Size    int64   `json:"size"`
	Stage   string  `json:"stage"` // copying | checking
	Percent float64 `json:"percent"`
}

type MigrationStatus struct {
	Direction string `json:"direction"`
	// running | paused | stopped | done
	State    string     `json:"state"`
	PausedBy string     `json:"paused_by,omitempty"` // you | array_check | not_running
	Halted   string     `json:"halted,omitempty"`    // reason code when stopped at a problem
	HaltedAt *time.Time `json:"halted_at,omitempty"`
	// waiting for files in use or recently changed (retried every 10 minutes)
	WaitingFiles int64          `json:"waiting_files,omitempty"`
	NextRetryAt  *time.Time     `json:"next_retry_at,omitempty"`
	Finishing    bool           `json:"finishing,omitempty"`
	Locked       bool           `json:"locked,omitempty"`
	FilesTotal   int64          `json:"files_total"`
	FilesDone    int64          `json:"files_done"`
	BytesTotal   int64          `json:"bytes_total"`
	BytesDone    int64          `json:"bytes_done"`
	Percent      float64        `json:"percent"`
	Folders      []FolderStatus `json:"folders"`
	Current      *CurrentStatus `json:"current,omitempty"`
	Estimate
	ChecksFailed  int64      `json:"checks_failed"`
	LastSuccess   *time.Time `json:"last_success,omitempty"`
	LastProgress  *time.Time `json:"last_progress,omitempty"`
	Started       time.Time  `json:"started"`
	LockWhenDone  bool       `json:"lock_when_done"`
	ActiveSeconds int64      `json:"active_s"`
}

// migrationStatus (e.mu held).
func (e *Engine) migrationStatusLocked(st StateFile) *MigrationStatus {
	var run RunState
	live := e.mig != nil && e.mig.running()
	var m *migration
	if live {
		m = e.mig
		m.mu.Lock()
		m.accrueLocked()
		run = m.run
		run.Folders = append([]FolderRun(nil), m.run.Folders...)
		run.Samples = append([]Sample(nil), m.run.Samples...)
	} else if r, ok := loadRun(e.dir); ok {
		run = *r
	} else if e.mig != nil {
		run = e.mig.run
	} else {
		return nil
	}
	s := &MigrationStatus{Direction: run.Direction, ChecksFailed: run.ChecksFailed, LastSuccess: run.LastSuccess,
		LastProgress: run.LastProgress, Started: run.Started, LockWhenDone: e.cfg.LockWhenDone, Locked: run.Locked,
		ActiveSeconds: int64(run.Active)}
	var cur *currentFile
	folder, waiting := -1, ""
	if live {
		if m.cur != nil {
			c := *m.cur
			cur = &c
		}
		folder, waiting = m.folder, m.waiting
		if waiting == "retry" {
			s.WaitingFiles = m.waitN
			t := m.retryAt
			s.NextRetryAt = &t
		}
		m.mu.Unlock()
	}
	for i, fr := range run.Folders {
		fs := FolderStatus{Label: fr.Label, Display: "Folder " + fr.Label, FilesTotal: max(fr.FilesTotal, fr.FilesDone),
			FilesDone: fr.FilesDone, BytesTotal: max(fr.BytesTotal, fr.BytesDone), BytesDone: fr.BytesDone, State: "waiting"}
		if i < len(e.cfg.Entries) {
			fs.Display = e.cfg.Entries[i].DisplayName()
		}
		switch {
		case fr.Done:
			fs.State = "done"
		case i == folder:
			fs.State = "moving"
		}
		s.Folders = append(s.Folders, fs)
		s.FilesTotal += fs.FilesTotal
		s.FilesDone += fs.FilesDone
		s.BytesTotal += fs.BytesTotal
		s.BytesDone += fs.BytesDone
	}
	inFlight := 0.0
	if cur != nil && cur.folder < len(s.Folders) {
		f := s.Folders[cur.folder]
		c := &CurrentStatus{Label: f.Label, Display: f.Display, Index: f.FilesDone + 1, Of: max(f.FilesTotal, f.FilesDone+1),
			Size: cur.size, Stage: cur.stage}
		if cur.size > 0 {
			done := float64(cur.copied)
			if cur.stage == "checking" {
				done = float64(cur.checked)
				if cur.both {
					done /= 2
				}
			}
			c.Percent = min(100, round1(100*done/float64(cur.size)))
			inFlight = float64(cur.copied+cur.checked) / 2
		}
		s.Current = c
	}
	if s.BytesTotal > 0 {
		s.Percent = min(100, round1(100*(float64(s.BytesDone)+inFlight)/float64(s.BytesTotal)))
	} else if run.Done {
		s.Percent = 100
	}
	if s.Percent < run.PercentShown {
		s.Percent = run.PercentShown
	} else if live {
		m.mu.Lock()
		m.run.PercentShown = s.Percent
		m.mu.Unlock()
	}
	remaining := float64(s.BytesTotal-s.BytesDone) - inFlight
	s.Estimate = estimate(run.Samples, Sample{Active: run.Active, Work: run.Work}, remaining, e.now())
	switch {
	case live && waiting == "array":
		s.State, s.PausedBy = "paused", "array_check"
	case live:
		s.State = "running"
		s.Finishing = waiting == "finishing"
	case st.Halted != "":
		s.State, s.Halted, s.HaltedAt = "stopped", st.Halted, st.HaltedAt
	case st.Paused:
		s.State, s.PausedBy = "paused", "you"
	case run.Done:
		s.State = "done"
	default: // e.g. a session ended during a move out, or not approved
		s.State, s.PausedBy = "paused", "not_running"
	}
	if s.State != "running" {
		s.SpeedNow = 0
	}
	return s
}

func round1(f float64) float64 { return float64(int64(f*10+0.5)) / 10 }
