package main

// The lock state machine.
//
// State directory layout (root 0700):
//
//	config.json         server-side config (labels, mountpoints, paths)
//	state.json          settings for the next session; migration flag
//	events.jsonl        times and kinds only
//	vaults/<L>/         gocryptfs cipher directories (no config inside)
//	gens/<id>/          one generation: <L>.conf for every vault, key.tlock, meta.json,
//	                    each twice (<name> and <name>.2; meta.json holds their SHA-256)
//	current -> gens/<id>  the one generation that matches the vaults' password
//	setup.key(.2)       only while setting up (before the first lock)
//
// Crash safety: a new generation is written completely (configs re-keyed from
// copies, sealed key, meta, all fsynced) beside the current one, then `current`
// is flipped with one atomic rename, and only then is anything mounted. A kill
// at any point leaves either the old generation current (its round is already
// published, so it opens again) or the new one (sealed for the next period).
// The old configs are never modified, and every generation holds the configs of
// both vaults, so the two vaults can never disagree. On start-up every
// generation that is not `current` is destroyed and everything comes up locked.

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/drand/tlock"
	"golang.org/x/sys/unix"
)

type Phase string

const (
	PhaseNotSetUp  Phase = "not_set_up"
	PhaseSettingUp Phase = "setting_up"
	PhaseLocked    Phase = "locked"
	PhaseOpen      Phase = "open"
	PhaseBroken    Phase = "needs_attention"
)

type Meta struct {
	ID          string    `json:"id"`
	Created     time.Time `json:"created"`
	Setup       bool      `json:"setup,omitempty"`
	UnlockRound uint64    `json:"unlock_round,omitempty"`
	Labels      []string  `json:"labels"`
	// SHA-256 of every other file of the generation (each exists twice: <name> and <name>.2)
	Sums map[string]string `json:"sums"`
}

type Engine struct {
	dir         string
	drand       *Drand
	events      *EventLog
	test        bool
	clockOffset time.Duration // test mode only: shifts the host clock as this process sees it

	mu          sync.Mutex
	cfg         *Config
	phase       Phase
	brokenWhy   string
	busy        string
	mounts      []*Mount
	sessionEnd  time.Time // monotonic
	sessionEndW time.Time // wall, for display
	endTimer    *time.Timer
	relockFails int
	lastRelock  time.Time
	stepHook    func(string) // tests: called at each named step of a sequence
	mig         *migration
	// shuttingDown: SIGTERM arrived. A vault mount lost now (a reboot or a pod
	// stop can end gocryptfs at the same moment) is not a halt: the run resumes.
	shuttingDown atomic.Bool
}

var ErrTooEarly = errors.New("too early")
var ErrBusy = errors.New("busy")
var ErrWrongPhase = errors.New("not possible in this state")

func NewEngine(dir string) (*Engine, error) {
	cfg, err := LoadConfig(dir)
	if err != nil {
		return nil, err
	}
	d, err := NewDrand(cfg.DrandEndpoints)
	if err != nil {
		return nil, err
	}
	e := &Engine{dir: dir, drand: d, cfg: cfg, test: cfg.TestMode,
		events: &EventLog{path: filepath.Join(dir, "events.jsonl")}}
	if cfg.TestMode {
		// test mode: log each step of a start, so kill tests can tell where they hit
		pause := time.Duration(0)
		if v, err := strconv.Atoi(os.Getenv("TIMELOCK_TEST_STEP_PAUSE_MS")); err == nil && v > 0 {
			pause = time.Duration(v) * time.Millisecond // widens each step so kill tests can land inside it
		}
		only := os.Getenv("TIMELOCK_TEST_STEP_PAUSE_ONLY") // e.g. "s-": pause only at those steps
		e.stepHook = func(s string) {
			logf("step %s", s)
			if strings.HasPrefix(s, only) {
				time.Sleep(pause)
			}
		}
		// throwaway runs beside a real instance: their own staging folder and a fake sysfs
		if v := os.Getenv("TIMELOCK_TEST_STAGING_ROOT"); v != "" {
			stagingRoot = v
		}
		if v := os.Getenv("TIMELOCK_TEST_SYSFS_ROOT"); v != "" {
			sysfsRoot = v
		}
		if v := os.Getenv("TIMELOCK_TEST_CLOCK_OFFSET"); v != "" {
			if off, err := time.ParseDuration(v); err == nil {
				e.clockOffset = off
			}
		}
	}
	return e, nil
}

func (e *Engine) now() time.Time { return time.Now().Add(e.clockOffset) }

func (e *Engine) step(name string) {
	if e.stepHook != nil {
		e.stepHook(name)
	}
}

func (e *Engine) p(parts ...string) string {
	return filepath.Join(append([]string{e.dir}, parts...)...)
}

func (e *Engine) readCurrent() (string, *Meta, error) {
	target, err := os.Readlink(e.p("current"))
	if err != nil {
		return "", nil, err
	}
	gdir := e.p(target)
	m, err := readMeta(gdir)
	if err != nil {
		return "", nil, err
	}
	return gdir, m, nil
}

func newID() string {
	b := make([]byte, 8)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

// flip points `current` at gens/<id> with one atomic rename.
func (e *Engine) flip(id string) error {
	tmp := e.p(".current-" + newID())
	if err := os.Symlink(filepath.Join("gens", id), tmp); err != nil {
		return err
	}
	if err := os.Rename(tmp, e.p("current")); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return fsyncDir(e.dir)
}

func (e *Engine) writeMeta(gdir string, m *Meta) ([]byte, error) {
	data, _ := json.MarshalIndent(m, "", "  ")
	return data, writeTwin(filepath.Join(gdir, "meta.json"), data, 0o400)
}

// cleanupGens destroys every generation and leftover that is not `current`.
func (e *Engine) cleanupGens() error {
	cur, _ := os.Readlink(e.p("current"))
	curID := filepath.Base(cur)
	entries, err := os.ReadDir(e.p("gens"))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	for _, g := range entries {
		if cur != "" && g.Name() == curID {
			// scratch copies from a password check that was cut short
			if extra, _ := filepath.Glob(e.p("gens", curID, "*.check")); len(extra) > 0 {
				for _, x := range extra {
					_ = secureDelete(x)
				}
			}
			continue
		}
		if err := secureDeleteTree(e.p("gens", g.Name())); err != nil {
			return err
		}
	}
	tmps, _ := filepath.Glob(e.p(".current-*"))
	for _, t := range tmps {
		_ = os.Remove(t)
	}
	return nil
}

// ---- boot ------------------------------------------------------------------

// Boot brings the service up: always locked (or setting up, before the first
// lock), with stale mounts cleared and the mountpoints empty and immutable.
func (e *Engine) Boot() {
	e.mu.Lock()
	defer e.mu.Unlock()
	for _, d := range []string{e.dir, e.p("gens"), e.p("vaults")} {
		_ = os.MkdirAll(d, 0o700)
	}
	_ = os.Chmod(e.dir, 0o700)
	if len(e.cfg.Entries) == 0 {
		e.phase = PhaseNotSetUp
		e.events.Add("boot", "not_set_up")
		return
	}
	st0 := loadState(e.dir)
	for _, en := range e.cfg.Entries {
		_ = detachAll(filepath.Join(stagingRoot, en.Label))
		if st0.Switch[en.Label] == SwitchSwitching {
			// a crash during an in-place folder's switch
			if err := e.resolveSwitchLocked(en); err != nil {
				logf("switch %s: %s", en.Label, safeErr(err))
				e.haltMigration(HaltSwitch)
				continue
			}
		}
		// an in-place folder before its turn is the user's folder: never touched
		if !e.entryReady(en, loadState(e.dir)) {
			continue
		}
		if err := prepareMountpoint(en.Mountpoint); err != nil {
			e.broken("mountpoint " + en.Label + ": " + safeErr(err))
			return
		}
	}
	if err := e.cleanupGens(); err != nil {
		e.broken("cleanup: " + safeErr(err))
		return
	}
	_, meta, err := e.readCurrent()
	_, keyErr := os.Stat(e.p("setup.key"))
	if keyErr != nil {
		_, keyErr = os.Stat(e.p("setup.key") + twinSuffix)
	}
	switch {
	case err != nil && keyErr == nil:
		e.phase = PhaseSettingUp
		e.brokenWhy = "setup was interrupted; run setup again"
		e.events.Add("boot", "setup_incomplete")
	case err != nil && e.vaultsHoldData():
		e.broken("vaults hold data but there is no current generation")
	case err != nil:
		e.phase = PhaseNotSetUp
		e.brokenWhy = "configured, not set up yet: run timelock ctl setup"
		e.events.Add("boot", "not_set_up")
	case meta.Setup:
		if keyErr != nil {
			e.broken("setup generation without its key")
			return
		}
		if err := e.mountWithSetupKey(); err != nil {
			e.broken("setup mount: " + safeErr(err))
			return
		}
		e.phase = PhaseSettingUp
		e.events.Add("boot", "setting_up")
		// resume by itself after a restart, crash or power cut, unless paused or halted
		st := loadState(e.dir)
		if st.Migrating != "" && e.cfg.Approved && !st.Paused && st.Halted == "" {
			e.startMigrationLocked(st.Migrating)
		}
	default:
		if keyErr == nil {
			e.destroySetupKey() // left over from the first lock
		}
		e.phase = PhaseLocked
		e.events.Add("boot", "locked")
	}
}

// vaultsHoldData: any vault with more than gocryptfs's own files.
func (e *Engine) vaultsHoldData() bool {
	for _, en := range e.cfg.Entries {
		names, _ := os.ReadDir(e.p("vaults", en.Label))
		for _, n := range names {
			if n.Name() != "gocryptfs.diriv" && n.Name() != "gocryptfs.conf" {
				return true
			}
		}
	}
	return false
}

func (e *Engine) broken(why string) {
	e.phase = PhaseBroken
	e.brokenWhy = why
	e.events.Add("needs_attention", "")
	logf("needs attention: %s", why)
}

func (e *Engine) readSetupKey() (*Key, error) {
	data, _, err := readTwin(e.p("setup.key"), func(b []byte) error {
		_, err := KeyFromBytes([]byte(strings.TrimSpace(string(b))))
		return err
	})
	if err != nil {
		return nil, err
	}
	defer wipe(data)
	return KeyFromBytes([]byte(strings.TrimSpace(string(data))))
}

func (e *Engine) destroySetupKey() {
	for _, p := range []string{e.p("setup.key"), e.p("setup.key") + twinSuffix} {
		if err := secureDelete(p); err != nil {
			logf("setup key not removed: %s", safeErr(err))
		}
	}
}

func (e *Engine) mountWithSetupKey() error {
	gdir, meta, err := e.readCurrent()
	if err != nil {
		return err
	}
	k, err := e.readSetupKey()
	if err != nil {
		return err
	}
	defer k.Destroy()
	return e.mountAll(gdir, meta, k)
}

// mountAll mounts every ready entry's vault (an in-place folder before its turn
// is left alone; switch.go mounts it at its turn).
func (e *Engine) mountAll(gdir string, meta *Meta, k *Key) error {
	var ms []*Mount
	for _, en := range e.readyEntries() {
		m, err := e.mountOne(gdir, meta, k, en)
		if err != nil {
			for _, x := range ms {
				_ = x.Kill()
			}
			return err
		}
		ms = append(ms, m)
	}
	e.mounts = ms
	for _, m := range ms {
		go e.watch(m)
	}
	return nil
}

func (e *Engine) mountOne(gdir string, meta *Meta, k *Key, en Entry) (*Mount, error) {
	conf, _, err := genFile(gdir, meta, en.Label+".conf")
	if err != nil {
		return nil, fmt.Errorf("vault %s: %w", en.Label, err)
	}
	var m *Mount
	for try := 0; try < 3; try++ {
		if err = prepareMountpoint(en.Mountpoint); err != nil {
			continue
		}
		m, err = MountVault(en.Label, e.p("vaults", en.Label), conf, en.Mountpoint, k)
		if err == nil {
			return m, nil
		}
		time.Sleep(time.Second)
	}
	return nil, fmt.Errorf("vault %s: %w", en.Label, err)
}

// mountEntryLocked mounts one vault while setting up (its folder's turn came).
func (e *Engine) mountEntryLocked(en Entry) error {
	gdir, meta, err := e.readCurrent()
	if err != nil {
		return err
	}
	k, err := e.readSetupKey()
	if err != nil {
		return err
	}
	defer k.Destroy()
	m, err := e.mountOne(gdir, meta, k, en)
	if err != nil {
		return err
	}
	e.mounts = append(e.mounts, m)
	go e.watch(m)
	return nil
}

// vaultSide: where a mounted vault's ciphertext is, and its control socket.
func (e *Engine) vaultSide(label string) *vaultSide {
	e.mu.Lock()
	defer e.mu.Unlock()
	for _, m := range e.mounts {
		if m.Label == label && m.ctlSock != "" {
			return &vaultSide{cipherDir: e.p("vaults", label), sock: m.ctlSock}
		}
	}
	return nil
}

// testCorrupt (test mode only): if <state>/test-corrupt-once exists, it is removed
// and one byte of this ciphertext file is flipped on the disk, between the copy's
// fsync and its read-back.
func (e *Engine) testCorrupt(cipher *os.File) {
	if !e.test {
		return
	}
	if info, err := cipher.Stat(); err != nil || info.Size() == 0 {
		return // nothing to flip in an empty file: the next copy
	}
	if err := os.Remove(e.p("test-corrupt-once")); err != nil {
		return
	}
	f, err := os.OpenFile(cipher.Name(), os.O_RDWR, 0)
	if err != nil {
		return
	}
	defer f.Close()
	info, _ := f.Stat()
	off := info.Size() / 2
	b := []byte{0}
	if _, err := f.ReadAt(b, off); err == nil {
		b[0] ^= 0x01
		_, _ = f.WriteAt(b, off)
		_ = f.Sync()
		logf("test: one ciphertext byte flipped on the disk")
	}
}

// watch ends the session (or flags the setup) if a gocryptfs dies on its own.
func (e *Engine) watch(m *Mount) {
	<-m.Exited()
	e.mu.Lock()
	defer e.mu.Unlock()
	for _, x := range e.mounts {
		if x == m {
			logf("vault %s: gocryptfs exited", m.Label)
			if e.shuttingDown.Load() {
				return
			}
			if e.phase == PhaseOpen {
				e.endLocked("gocryptfs_exited")
			} else if e.phase == PhaseSettingUp {
				e.killMountsLocked()
				e.broken("gocryptfs exited during setup; restart the service to remount")
			}
			return
		}
	}
}

func (e *Engine) killMountsLocked() error {
	var first error
	for _, m := range e.mounts {
		if err := m.Kill(); err != nil && first == nil {
			first = err
		}
	}
	e.mounts = nil
	for _, en := range e.readyEntries() {
		if err := detachAll(en.Mountpoint); err != nil && first == nil {
			first = err
		}
		if err := prepareMountpoint(en.Mountpoint); err != nil && first == nil {
			first = err
		}
	}
	return first
}

// ---- rekey: the heart of start and of the first lock ----------------------

// rekey writes a new generation whose configs open with a fresh key sealed to
// unlockRound, flips `current` to it and destroys the old one. It returns the
// new key (caller destroys it).
func (e *Engine) rekey(oldGen string, oldMeta *Meta, oldK *Key, latest, unlockRound uint64) (*Key, string, *Meta, error) {
	e.step("canary")
	if err := e.drand.Canary(latest); err != nil {
		return nil, "", nil, err
	}
	newK, err := NewRandomKey()
	if err != nil {
		return nil, "", nil, err
	}
	fail := func(err error) (*Key, string, *Meta, error) { newK.Destroy(); return nil, "", nil, err }
	sums := map[string]string{}
	written := map[string][]byte{}
	id := newID()
	gdir := e.p("gens", id)
	if err := os.Mkdir(gdir, 0o700); err != nil {
		return fail(err)
	}
	for _, en := range e.cfg.Entries {
		e.step("passwd-" + en.Label)
		cipher := e.p("vaults", en.Label)
		oldConf, _, err := genFile(oldGen, oldMeta, en.Label+".conf")
		if err != nil {
			return fail(fmt.Errorf("vault %s: %w", en.Label, err))
		}
		name := en.Label + ".conf"
		newConf := filepath.Join(gdir, name)
		if err := ChangePassword(cipher, oldConf, newConf, oldK, newK); err != nil {
			return fail(fmt.Errorf("vault %s: %w", en.Label, err))
		}
		e.step("check-" + en.Label)
		if err := CheckPassword(cipher, newConf, newK); err != nil {
			return fail(fmt.Errorf("vault %s check: %w", en.Label, err))
		}
		data, err := readBack(newConf)
		if err != nil {
			return fail(err)
		}
		if err := writeFileDurable(newConf+twinSuffix, data, 0o400); err != nil {
			return fail(err)
		}
		sums[name], written[name] = sumHex(data), data
	}
	e.step("seal")
	sealed, err := e.drand.Seal(newK.Bytes(), unlockRound)
	if err != nil {
		return fail(err)
	}
	if r, err := SealedRound(sealed); err != nil || r != unlockRound {
		return fail(errors.New("sealed blob has the wrong round"))
	}
	if err := writeTwin(filepath.Join(gdir, "key.tlock"), sealed, 0o400); err != nil {
		return fail(err)
	}
	sums["key.tlock"], written["key.tlock"] = sumHex(sealed), sealed
	labels := []string{}
	for _, en := range e.cfg.Entries {
		labels = append(labels, en.Label)
	}
	e.step("meta")
	meta := &Meta{ID: id, Created: time.Now().UTC(), UnlockRound: unlockRound, Labels: labels, Sums: sums}
	metaData, err := e.writeMeta(gdir, meta)
	if err != nil {
		return fail(err)
	}
	written["meta.json"] = metaData
	e.step("verify")
	for name, data := range written {
		if err := verifyTwin(filepath.Join(gdir, name), data); err != nil {
			return fail(err)
		}
	}
	if _, err := readMeta(gdir); err != nil {
		return fail(err)
	}
	if err := fsyncDir(gdir); err != nil {
		return fail(err)
	}
	if err := fsyncDir(e.p("gens")); err != nil {
		return fail(err)
	}
	e.step("flip")
	if err := e.flip(id); err != nil {
		return fail(err)
	}
	e.events.Add("sealed", "until "+RoundTime(unlockRound).Format(time.RFC3339))
	e.step("destroy-old")
	if err := e.cleanupGens(); err != nil {
		logf("old generation not fully destroyed: %s", safeErr(err))
	}
	return newK, gdir, meta, nil
}

// ---- start / end -----------------------------------------------------------

type StartResult struct {
	EndsAt      time.Time `json:"ends_at"`
	LockedUntil time.Time `json:"locked_until"`
}

func (e *Engine) Start(ctx context.Context) (*StartResult, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.busy != "" {
		return nil, ErrBusy
	}
	if e.phase != PhaseLocked {
		return nil, ErrWrongPhase
	}
	e.busy = "starting"
	defer func() { e.busy = "" }()
	st := loadState(e.dir)
	if err := st.Settings.Validate(e.test); err != nil {
		return nil, err
	}
	gdir, meta, err := e.readCurrent()
	if err != nil {
		return nil, err
	}
	e.step("latest")
	latest, err := e.drand.Latest(ctx)
	if err != nil {
		e.events.Add("start_refused", "drand_unreachable")
		return nil, err
	}
	skipPre := e.test && os.Getenv("TIMELOCK_TEST_SKIP_PRECHECK") == "1"
	if latest < meta.UnlockRound && !skipPre {
		e.events.Add("start_refused", "too_early")
		return nil, fmt.Errorf("%w: opens %s", ErrTooEarly, RoundTime(meta.UnlockRound).Format(time.RFC3339))
	}
	e.step("open-old")
	_, sealed, err := genFile(gdir, meta, "key.tlock")
	if err != nil {
		return nil, err
	}
	buf := make([]byte, 128)
	n, err := e.drand.Open(sealed, buf)
	if err != nil {
		wipe(buf)
		if errors.Is(err, tlock.ErrTooEarly) || errors.Is(err, ErrNotYetPublished) {
			e.events.Add("start_refused", "too_early_crypto")
			return nil, fmt.Errorf("%w: the drand round is not published, so the key can't be opened", ErrTooEarly)
		}
		e.events.Add("start_refused", "open_failed")
		return nil, err
	}
	oldK, err := KeyFromBytes(buf[:n])
	wipe(buf)
	if err != nil {
		return nil, err
	}
	defer oldK.Destroy()

	startT := RoundTime(latest)
	unlock := RoundAfter(startT.Add(time.Duration(st.Settings.PeriodSeconds) * time.Second))
	newK, newGen, newMeta, err := e.rekey(gdir, meta, oldK, latest, unlock)
	if err != nil {
		e.events.Add("start_failed", "rekey")
		return nil, err
	}
	defer newK.Destroy()
	e.step("mount")
	if err := e.mountAll(newGen, newMeta, newK); err != nil {
		e.relockFails++
		e.events.Add("start_failed", "mount")
		e.killMountsLocked()
		return nil, err
	}
	e.step("open")
	dur := time.Duration(st.Settings.SessionSeconds) * time.Second
	e.phase = PhaseOpen
	e.sessionEnd = time.Now().Add(dur) // carries the monotonic reading
	e.sessionEndW = e.now().Add(dur)
	e.endTimer = time.AfterFunc(dur, func() {
		e.mu.Lock()
		defer e.mu.Unlock()
		if e.phase == PhaseOpen {
			e.endLocked("timer")
		}
	})
	e.events.Add("opened", "")
	return &StartResult{EndsAt: e.sessionEndW, LockedUntil: RoundTime(unlock)}, nil
}

func (e *Engine) End(reason string) error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.phase != PhaseOpen {
		return ErrWrongPhase
	}
	return e.endLocked(reason)
}

func (e *Engine) endLocked(reason string) error {
	if e.endTimer != nil {
		e.endTimer.Stop()
		e.endTimer = nil
	}
	if e.mig != nil {
		e.mig.cancel()
	}
	err := e.killMountsLocked()
	e.lastRelock = time.Now()
	if err != nil {
		e.relockFails++
		e.events.Add("relock_failed", reason)
		e.broken("relock: " + safeErr(err))
		return err
	}
	e.phase = PhaseLocked
	e.events.Add("locked", reason)
	return nil
}

// ---- settings --------------------------------------------------------------

func (e *Engine) SetSettings(s Settings) error {
	if err := s.Validate(e.test); err != nil {
		return err
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	if err := updateState(e.dir, func(st *StateFile) { st.Settings = s }); err != nil {
		return err
	}
	e.events.Add("settings_changed", fmt.Sprintf("period %s, session %s (from the next session)", human(s.PeriodSeconds), human(s.SessionSeconds)))
	return nil
}

// ---- setup and the first lock ----------------------------------------------

// Setup creates both vaults with a key kept in setup.key (root 0600) until the
// first lock, and mounts them, so files can be moved in and survive a reboot.
func (e *Engine) Setup() error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if len(e.cfg.Entries) == 0 {
		return errors.New("config.json has no entries")
	}
	if _, _, err := e.readCurrent(); err == nil {
		return errors.New("already set up")
	}
	if e.busy != "" {
		return ErrBusy
	}
	// A setup cut short before `current` existed: no file can have been moved yet
	// (migration needs a mounted setup), so its fresh vaults are only removed when
	// they hold nothing but gocryptfs's own files.
	for _, en := range e.cfg.Entries {
		v := e.p("vaults", en.Label)
		names, _ := os.ReadDir(v)
		for _, n := range names {
			if n.Name() != "gocryptfs.diriv" && n.Name() != "gocryptfs.conf" {
				return fmt.Errorf("vault %s is not empty; refusing to re-initialise it", en.Label)
			}
		}
		_ = secureDeleteTree(v)
	}
	_ = e.cleanupGens()
	k, err := NewRandomKey()
	if err != nil {
		return err
	}
	defer k.Destroy()
	if err := writeTwin(e.p("setup.key"), k.Bytes(), 0o600); err != nil {
		return err
	}
	if err := verifyTwin(e.p("setup.key"), k.Bytes()); err != nil {
		return err
	}
	id := newID()
	gdir := e.p("gens", id)
	if err := os.MkdirAll(gdir, 0o700); err != nil {
		return err
	}
	labels := []string{}
	sums := map[string]string{}
	written := map[string][]byte{}
	for _, en := range e.cfg.Entries {
		v := e.p("vaults", en.Label)
		if err := os.MkdirAll(v, 0o700); err != nil {
			return err
		}
		name := en.Label + ".conf"
		conf := filepath.Join(gdir, name)
		if err := InitVault(v, conf, k); err != nil {
			return fmt.Errorf("vault %s: %w", en.Label, err)
		}
		data, err := readBack(conf)
		if err != nil {
			return err
		}
		if err := writeFileDurable(conf+twinSuffix, data, 0o400); err != nil {
			return err
		}
		sums[name], written[name] = sumHex(data), data
		labels = append(labels, en.Label)
	}
	meta := &Meta{ID: id, Created: time.Now().UTC(), Setup: true, Labels: labels, Sums: sums}
	metaData, err := e.writeMeta(gdir, meta)
	if err != nil {
		return err
	}
	written["meta.json"] = metaData
	for name, data := range written {
		if err := verifyTwin(filepath.Join(gdir, name), data); err != nil {
			return err
		}
	}
	if err := fsyncDir(e.p("gens")); err != nil {
		return err
	}
	if err := e.flip(id); err != nil {
		return err
	}
	if err := e.mountAll(gdir, meta, k); err != nil {
		e.broken("setup mount: " + safeErr(err))
		return err
	}
	e.phase = PhaseSettingUp
	e.brokenWhy = ""
	e.events.Add("setup_started", "")
	return nil
}

// FinishSetup is the first lock: unmount, seal a fresh key for now + period,
// destroy the setup generation and setup.key.
func (e *Engine) FinishSetup(ctx context.Context) (time.Time, error) {
	return e.finishSetup(ctx, false)
}

// finishSetup; fromMigration: called by the migration itself (lock_when_done).
func (e *Engine) finishSetup(ctx context.Context, fromMigration bool) (time.Time, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.phase != PhaseSettingUp || e.busy != "" {
		return time.Time{}, ErrWrongPhase
	}
	if !fromMigration && e.mig != nil && e.mig.running() {
		return time.Time{}, errors.New("a migration is running; wait for it or pause it first")
	}
	if len(e.readyEntries()) != len(e.cfg.Entries) {
		return time.Time{}, errors.New("a folder has not been switched into its vault yet")
	}
	gdir, meta, err := e.readCurrent()
	if err != nil || !meta.Setup {
		return time.Time{}, errors.New("not in setup")
	}
	st := loadState(e.dir)
	if err := st.Settings.Validate(e.test); err != nil {
		return time.Time{}, err
	}
	latest, err := e.drand.Latest(ctx)
	if err != nil {
		return time.Time{}, err
	}
	k, err := e.readSetupKey()
	if err != nil {
		return time.Time{}, err
	}
	defer k.Destroy()
	if err := e.killMountsLocked(); err != nil {
		return time.Time{}, err
	}
	unlock := RoundAfter(RoundTime(latest).Add(time.Duration(st.Settings.PeriodSeconds) * time.Second))
	newK, _, _, err := e.rekey(gdir, meta, k, latest, unlock)
	if err != nil {
		_ = e.mountAll(gdir, meta, k)
		return time.Time{}, err
	}
	newK.Destroy()
	e.destroySetupKey()
	_ = updateState(e.dir, func(s *StateFile) { s.Migrating, s.Paused = "", false })
	e.phase = PhaseLocked
	e.events.Add("setup_finished", "")
	e.events.Add("locked", "first_lock")
	return RoundTime(unlock), nil
}

// ---- status ----------------------------------------------------------------

type Status struct {
	Phase          Phase            `json:"phase"`
	Note           string           `json:"note,omitempty"`
	Busy           string           `json:"busy,omitempty"`
	Vaults         int              `json:"vaults"`
	OpensAt        *time.Time       `json:"opens_at,omitempty"`
	CanStart       bool             `json:"can_start"`
	SessionEndsAt  *time.Time       `json:"session_ends_at,omitempty"`
	SecondsLeft    int64            `json:"seconds_left,omitempty"`
	Settings       Settings         `json:"settings"`
	NextLockUntil  *time.Time       `json:"next_lock_until,omitempty"` // if a session started now
	Drand          DrandInfo        `json:"drand"`
	Migration      *MigrationStatus `json:"migration,omitempty"`
	TestMode       bool             `json:"test_mode,omitempty"`
	ServerTime     time.Time        `json:"server_time"`
	SwapLimit      string           `json:"swap_limit"`
	RelockFailures int              `json:"relock_failures"`
}

type DrandInfo struct {
	OK          bool       `json:"ok"`
	LatestRound uint64     `json:"latest_round,omitempty"`
	LatestTime  *time.Time `json:"latest_time,omitempty"`
	Error       string     `json:"error,omitempty"`
}

func (e *Engine) Status() Status {
	e.mu.Lock()
	defer e.mu.Unlock()
	st := loadState(e.dir)
	s := Status{Phase: e.phase, Busy: e.busy, Vaults: len(e.cfg.Entries), Settings: st.Settings,
		TestMode: e.test, ServerTime: e.now().UTC(), SwapLimit: SwapStatus(), RelockFailures: e.relockFails}
	if e.phase == PhaseBroken || e.phase == PhaseSettingUp || e.phase == PhaseNotSetUp {
		s.Note = e.brokenWhy
	}
	latest, at, derr, _ := e.drand.CachedLatest()
	s.Drand = DrandInfo{OK: derr == "", LatestRound: latest}
	if derr != "" {
		s.Drand.Error = "drand unreachable"
	}
	if latest > 0 {
		t := RoundTime(latest)
		s.Drand.LatestTime = &t
		_ = at
	}
	if _, meta, err := e.readCurrent(); err == nil && !meta.Setup && meta.UnlockRound > 0 {
		t := RoundTime(meta.UnlockRound)
		s.OpensAt = &t
		// Display only (host clock); the start itself is decided by drand.
		s.CanStart = e.phase == PhaseLocked && !e.now().Before(t)
	}
	if e.phase == PhaseOpen {
		end := e.sessionEndW.UTC()
		s.SessionEndsAt = &end
		s.SecondsLeft = int64(time.Until(e.sessionEnd).Round(time.Second) / time.Second)
	}
	nl := e.now().Add(time.Duration(st.Settings.PeriodSeconds) * time.Second).UTC()
	s.NextLockUntil = &nl
	s.Migration = e.migrationStatusLocked(st)
	return s
}

// RefreshDrand keeps the cached latest round fresh for the page.
func (e *Engine) RefreshDrand(ctx context.Context) {
	_, _ = e.drand.Latest(ctx)
}

func parseUint(s string) uint64 { v, _ := strconv.ParseUint(s, 10, 64); return v }

var _ = unix.Getpid
