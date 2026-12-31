package main

// Server-side configuration (config.json in the state directory, root 0600)
// and the small state files. Paths live only here, never in logs or the API.

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

type Entry struct {
	Label       string `json:"label"`        // neutral: "A", "B"
	Mountpoint  string `json:"mountpoint"`   // where the open folder appears
	MigrateFrom string `json:"migrate_from"` // plain folder the migration empties into the vault
	RestoreTo   string `json:"restore_to"`   // plain folder the reverse tool fills
	// Display name shown on the signed-in page only (never in logs, metrics or the repo).
	Display string `json:"display,omitempty"`
}

// InPlace: the plain folder is the mountpoint itself. It stays usable where it is
// until its turn; then it is renamed aside (same filesystem) and the vault is
// mounted at its path (see switch.go).
func (e Entry) InPlace() bool { return e.MigrateFrom != "" && e.MigrateFrom == e.Mountpoint }

// DisplayName: the configured display name or "Folder <label>".
func (e Entry) DisplayName() string {
	if e.Display != "" {
		return e.Display
	}
	return "Folder " + e.Label
}

type Config struct {
	Entries []Entry `json:"entries"`
	// Migration (and its reverse) refuse to run unless this is true.
	Approved bool `json:"approved"`
	// Test mode: periods and sessions in seconds, a fake host-clock offset is honoured.
	TestMode bool `json:"test_mode"`
	// Skip files modified less than this many minutes ago (default 10).
	SkipYoungerMinutes int `json:"skip_younger_than_minutes"`
	// Stop the migration when free space would fall below this (default 50 GiB).
	MinFreeBytes int64 `json:"min_free_bytes"`
	// IO priority of the migration: "idle" (default: only uses the disk when nothing
	// else wants it) or "best-effort" (normal priority, lowest level).
	IOPriority string `json:"io_priority"`
	// Override the drand endpoints (tests only, e.g. to prove behaviour when blocked).
	DrandEndpoints []string `json:"drand_endpoints"`
	// The md RAID device under the state directory (e.g. "md0"): the migration halts
	// when a member is failed or missing and waits while a check/resync runs.
	MDDevice string `json:"md_device"`
	// After the migration finished cleanly and a final check passed: do the first
	// lock by itself (as `ctl finish-setup`).
	LockWhenDone bool `json:"lock_when_done"`
}

var labelRe = regexp.MustCompile(`^[A-Z]$`)
var mdRe = regexp.MustCompile(`^md[0-9]{1,3}$`)

func LoadConfig(stateDir string) (*Config, error) {
	data, err := os.ReadFile(filepath.Join(stateDir, "config.json"))
	if errors.Is(err, os.ErrNotExist) {
		return &Config{}, nil
	}
	if err != nil {
		return nil, err
	}
	var c Config
	dec := json.NewDecoder(bytesReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&c); err != nil {
		return nil, fmt.Errorf("config.json: %w", err)
	}
	if c.SkipYoungerMinutes == 0 {
		c.SkipYoungerMinutes = 10
	}
	switch c.IOPriority {
	case "":
		c.IOPriority = "idle"
	case "idle", "best-effort":
	default:
		return nil, errors.New("config.json: io_priority must be idle or best-effort")
	}
	if c.MinFreeBytes == 0 {
		c.MinFreeBytes = 50 << 30
	}
	if c.MDDevice != "" && !mdRe.MatchString(c.MDDevice) {
		return nil, errors.New("config.json: md_device must look like md0")
	}
	seen := map[string]bool{}
	for _, e := range c.Entries {
		if len(e.Display) > 40 || strings.ContainsFunc(e.Display, func(r rune) bool { return r < 0x20 || r == 0x7f }) {
			return nil, fmt.Errorf("config.json: entry %s has a display name that is too long or has control characters", e.Label)
		}
		if !labelRe.MatchString(e.Label) || seen[e.Label] {
			return nil, errors.New("config.json: each entry needs a unique one-letter label")
		}
		seen[e.Label] = true
		for _, p := range []string{e.Mountpoint, e.MigrateFrom, e.RestoreTo} {
			if p != "" && (!filepath.IsAbs(p) || filepath.Clean(p) != p) {
				return nil, fmt.Errorf("config.json: entry %s has a path that is not clean and absolute", e.Label)
			}
		}
		if e.Mountpoint == "" {
			return nil, fmt.Errorf("config.json: entry %s has no mountpoint", e.Label)
		}
	}
	if err := checkNoOverlap(stateDir, c.Entries); err != nil {
		return nil, err
	}
	return &c, nil
}

// checkNoOverlap: the state directory and every folder the service moves from,
// mounts on or restores to are separate trees (none inside another), so a move
// can never pick up the service's own files or another entry's folder.
func checkNoOverlap(stateDir string, entries []Entry) error {
	type tree struct{ path, what string }
	trees := []tree{{filepath.Clean(stateDir), "the state directory"}}
	for _, e := range entries {
		trees = append(trees, tree{e.Mountpoint, "entry " + e.Label + " mountpoint"})
		if e.InPlace() {
			trees = append(trees, tree{filepath.Join(filepath.Dir(e.Mountpoint), ".tl-aside-"+e.Label), "entry " + e.Label + " hidden folder"})
		} else if e.MigrateFrom != "" {
			trees = append(trees, tree{e.MigrateFrom, "entry " + e.Label + " migrate_from"})
		}
		if e.RestoreTo != "" {
			trees = append(trees, tree{e.RestoreTo, "entry " + e.Label + " restore_to"})
		}
	}
	within := func(a, b string) bool { return a == b || strings.HasPrefix(a, strings.TrimSuffix(b, "/")+"/") }
	for i := range trees {
		for j := range trees {
			if i != j && within(trees[i].path, trees[j].path) {
				return fmt.Errorf("config.json: %s is inside (or the same as) %s", trees[i].what, trees[j].what)
			}
		}
	}
	return nil
}

// Settings take effect at the next session start (the current lock is already sealed).
type Settings struct {
	PeriodSeconds  int64 `json:"period_s"`
	SessionSeconds int64 `json:"session_s"`
}

var DefaultSettings = Settings{PeriodSeconds: 7 * 86400, SessionSeconds: 3 * 3600}

func (s Settings) Validate(test bool) error {
	minP, maxP := int64(86400), int64(35*86400)
	minS, maxS := int64(15*60), int64(12*3600)
	if test {
		minP, minS = 6, 3
	}
	if s.PeriodSeconds < minP || s.PeriodSeconds > maxP {
		return fmt.Errorf("period must be between %s and %s", human(minP), human(maxP))
	}
	if s.SessionSeconds < minS || s.SessionSeconds > maxS {
		return fmt.Errorf("session must be between %s and %s", human(minS), human(maxS))
	}
	if s.SessionSeconds >= s.PeriodSeconds {
		return errors.New("session must be shorter than the period")
	}
	return nil
}

func human(sec int64) string {
	d := time.Duration(sec) * time.Second
	switch {
	case sec%86400 == 0:
		return plural(sec/86400, "day")
	case sec%3600 == 0:
		return plural(sec/3600, "hour")
	case sec%60 == 0:
		return plural(sec/60, "minute")
	}
	return d.String()
}

type StateFile struct {
	Settings Settings `json:"settings"`
	// Migrating: a migration (or its reverse) was running; resume it after a restart.
	Migrating string `json:"migrating,omitempty"` // "", "in", "out"
	// Paused by a person (ctl or the page): a restart does not resume.
	Paused bool `json:"paused,omitempty"`
	// Halted: the migration stopped at a problem (fixed vocabulary, see haltText).
	// A restart does not resume; `ctl migrate-in` does, after a person looked.
	Halted   string     `json:"halted,omitempty"`
	HaltedAt *time.Time `json:"halted_at,omitempty"`
	// Switch: per label, how far an in-place folder's switch got ("switching",
	// "aside", "removed"); see switch.go. Written before each step it covers.
	Switch map[string]string `json:"switch,omitempty"`
}

func loadState(stateDir string) StateFile {
	st := StateFile{Settings: DefaultSettings}
	data, err := os.ReadFile(filepath.Join(stateDir, "state.json"))
	if err == nil {
		_ = json.Unmarshal(data, &st)
	}
	if st.Settings.PeriodSeconds == 0 {
		st.Settings = DefaultSettings
	}
	return st
}

var stateMu sync.Mutex

// updateState changes state.json under one lock (read, change, durable write).
func updateState(stateDir string, f func(*StateFile)) error {
	stateMu.Lock()
	defer stateMu.Unlock()
	st := loadState(stateDir)
	f(&st)
	data, _ := json.MarshalIndent(st, "", "  ")
	return writeFileDurable(filepath.Join(stateDir, "state.json"), data, 0o600)
}

// ---- events: times and kinds only, never a name or a path ----

type Event struct {
	Time   time.Time `json:"t"`
	Kind   string    `json:"kind"`
	Detail string    `json:"detail,omitempty"` // fixed vocabulary, see the README
}

type EventLog struct {
	mu   sync.Mutex
	path string
}

func (l *EventLog) Add(kind, detail string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	ev := Event{Time: time.Now().UTC().Truncate(time.Second), Kind: kind, Detail: detail}
	data, _ := json.Marshal(ev)
	f, err := os.OpenFile(l.path, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		logf("event log not writable")
		return
	}
	_, _ = f.Write(append(data, '\n'))
	_ = f.Sync()
	_ = f.Close()
	logf("event %s %s", kind, detail)
}

func (l *EventLog) Last(n int) []Event {
	l.mu.Lock()
	defer l.mu.Unlock()
	data, err := os.ReadFile(l.path)
	if err != nil {
		return []Event{}
	}
	var out []Event
	for _, line := range splitLines(data) {
		var ev Event
		if json.Unmarshal(line, &ev) == nil {
			out = append(out, ev)
		}
	}
	if len(out) > n {
		out = out[len(out)-n:]
	}
	// newest first
	for i, j := 0, len(out)-1; i < j; i, j = i+1, j-1 {
		out[i], out[j] = out[j], out[i]
	}
	if out == nil {
		out = []Event{}
	}
	return out
}

func plural(n int64, unit string) string {
	if n == 1 {
		return "1 " + unit
	}
	return fmt.Sprintf("%d %ss", n, unit)
}
