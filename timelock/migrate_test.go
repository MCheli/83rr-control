package main

import (
	"bytes"
	"crypto/rand"
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func writeRandom(t *testing.T, p string, n int) []byte {
	t.Helper()
	b := make([]byte, n)
	rand.Read(b)
	if err := os.WriteFile(p, b, 0o640); err != nil {
		t.Fatal(err)
	}
	return b
}

// diskDir: a temporary folder on a filesystem whose page cache can be dropped
// (not tmpfs, where FADV_DONTNEED keeps the pages and the mover rightly halts):
// the test temp dir, else one beside the checkout.
func diskDir(t *testing.T) string {
	t.Helper()
	for _, base := range []string{"", "."} {
		var d string
		if base == "" {
			d = t.TempDir()
		} else {
			var err error
			if d, err = os.MkdirTemp(base, ".test-disk-"); err != nil {
				continue
			}
			t.Cleanup(func() { os.RemoveAll(d) })
		}
		p := filepath.Join(d, ".probe")
		if os.WriteFile(p, make([]byte, 1<<20), 0o600) != nil {
			continue
		}
		f, err := os.Open(p)
		if err != nil {
			continue
		}
		err = evict(int(f.Fd()), 1<<20)
		f.Close()
		os.Remove(p)
		if err == nil {
			return d
		}
	}
	t.Skip("no folder here whose page cache can be dropped")
	return ""
}

// testMover: a mover over two plain folders (no vault: the destination itself is
// synced, evicted and read back).
func testMover(t *testing.T) (*mover, *migration, string, string) {
	t.Helper()
	state := t.TempDir()
	e := &Engine{dir: state, cfg: &Config{}, test: true, events: &EventLog{path: filepath.Join(state, "events.jsonl")}}
	m := &migration{stop: make(chan struct{}), done: make(chan struct{}), dir: state}
	m.run.Folders = []FolderRun{{Label: "A"}}
	mv := &mover{m: m, e: e, stateDir: state, mounted: func() bool { return true }}
	base := diskDir(t)
	src, dst := filepath.Join(base, "src"), filepath.Join(base, "dst")
	os.Mkdir(src, 0o755)
	os.Mkdir(dst, 0o755)
	return mv, m, src, dst
}

func TestEvictProvesPagesAreGone(t *testing.T) {
	p := filepath.Join(diskDir(t), "f")
	writeRandom(t, p, 3<<20)
	f, _ := os.Open(p)
	defer f.Close()
	b := make([]byte, 1<<20)
	f.Read(b) // in the page cache now
	n, err := residentPages(int(f.Fd()), 3<<20)
	if err != nil || n == 0 {
		t.Fatalf("expected resident pages after a read: %d %v", n, err)
	}
	if err := evict(int(f.Fd()), 3<<20); err != nil {
		t.Fatal(err)
	}
	if n, _ := residentPages(int(f.Fd()), 3<<20); n != 0 {
		t.Fatalf("%d pages still resident", n)
	}
}

func TestCipherSize(t *testing.T) {
	// measured with gocryptfs v2.7.0
	for n, want := range map[int64]int64{0: 0, 1: 51, 4096: 4146, 10000: 10114} {
		if got := cipherSize(n); got != want {
			t.Errorf("cipherSize(%d) = %d, want %d", n, got, want)
		}
	}
}

func TestMoveCopiesVerifiesAndRemoves(t *testing.T) {
	mv, m, src, dst := testMover(t)
	os.MkdirAll(filepath.Join(src, "sub", "deeper"), 0o750)
	b := writeRandom(t, filepath.Join(src, "sub", "deeper", "f1"), 5<<20+17)
	old := time.Date(2024, 1, 2, 3, 4, 5, 0, time.UTC)
	os.Chtimes(filepath.Join(src, "sub", "deeper", "f1"), old, old)
	os.Symlink("deeper/f1", filepath.Join(src, "sub", "link"))
	writeRandom(t, filepath.Join(src, "empty"), 0)
	// a copy finished before a restart: only the source is left to remove
	same := writeRandom(t, filepath.Join(src, "f3"), 8192)
	os.WriteFile(filepath.Join(dst, "f3"), same, 0o640)
	// leftover partial copy: cleared
	os.WriteFile(filepath.Join(dst, partialPrefix+"0123456789abcdef"), []byte("x"), 0o600)

	r, left := mv.run(src, dst)
	if r != "" || left != 0 || mv.waiting != 0 {
		t.Fatalf("run: %q left %d waiting %d", r, left, mv.waiting)
	}
	if got, _ := os.ReadFile(filepath.Join(dst, "sub", "deeper", "f1")); !bytes.Equal(got, b) {
		t.Fatal("f1 content")
	}
	st, _ := os.Stat(filepath.Join(dst, "sub", "deeper", "f1"))
	if !st.ModTime().Equal(old) || st.Mode().Perm() != 0o640 {
		t.Fatalf("attributes %v %v", st.ModTime(), st.Mode())
	}
	if d, _ := os.Stat(filepath.Join(dst, "sub")); d.Mode().Perm() != 0o750 {
		t.Fatalf("dir mode %v", d.Mode())
	}
	if l, _ := os.Readlink(filepath.Join(dst, "sub", "link")); l != "deeper/f1" {
		t.Fatal("symlink")
	}
	if ents, _ := os.ReadDir(src); len(ents) != 0 {
		t.Fatalf("source not emptied: %d left", len(ents))
	}
	if left, _ := filepath.Glob(filepath.Join(dst, ".tl-*")); len(left) != 0 {
		t.Fatal("partial copy left")
	}
	fr := m.run.Folders[0]
	if fr.FilesDone != 4 || fr.BytesDone != 5<<20+17+8192 {
		t.Fatalf("counts %+v", fr)
	}
	if run, ok := loadRun(m.dir); !ok || run.Folders[0].FilesDone != 4 {
		t.Fatal("done counts not saved")
	}
}

func TestConflictHaltsAndKeepsBoth(t *testing.T) {
	mv, _, src, dst := testMover(t)
	mine := writeRandom(t, filepath.Join(src, "f2"), 4096)
	theirs := writeRandom(t, filepath.Join(dst, "f2"), 4096)
	if r, _ := mv.run(src, dst); r != HaltConflict {
		t.Fatalf("got %q", r)
	}
	if got, _ := os.ReadFile(filepath.Join(dst, "f2")); !bytes.Equal(got, theirs) {
		t.Fatal("destination overwritten")
	}
	if got, _ := os.ReadFile(filepath.Join(src, "f2")); !bytes.Equal(got, mine) {
		t.Fatal("source removed")
	}
}

// A copy that changes between its fsync and its read-back: the check catches it,
// the copy is set aside, the source kept.
func TestMismatchQuarantinesAndKeepsSource(t *testing.T) {
	mv, m, src, dst := testMover(t)
	b := writeRandom(t, filepath.Join(src, "f"), 2<<20)
	mv.step = func(s string) {
		if s != "m-fsynced" {
			return
		}
		ps, _ := filepath.Glob(filepath.Join(dst, partialPrefix+"*"))
		f, _ := os.OpenFile(ps[0], os.O_RDWR, 0)
		f.WriteAt([]byte{0xff, 0xee}, 1000)
		f.Close()
	}
	if r, _ := mv.run(src, dst); r != HaltChecksum {
		t.Fatalf("got %q", r)
	}
	if got, _ := os.ReadFile(filepath.Join(src, "f")); !bytes.Equal(got, b) {
		t.Fatal("source not kept")
	}
	if bad, _ := filepath.Glob(filepath.Join(dst, badPrefix+"*")); len(bad) != 1 {
		t.Fatal("bad copy not set aside")
	}
	if _, err := os.Stat(filepath.Join(dst, "f")); !os.IsNotExist(err) {
		t.Fatal("bad copy got the real name")
	}
	if m.run.ChecksFailed != 1 || m.run.Folders[0].FilesDone != 0 {
		t.Fatalf("run %+v", m.run)
	}
	// a set-aside copy is left alone by the next pass and not counted
	if f, _ := countTree(dst); f != 0 {
		t.Fatalf("set-aside copy counted: %d", f)
	}
}

func TestPauseMidFileDropsPartial(t *testing.T) {
	mv, m, src, dst := testMover(t)
	writeRandom(t, filepath.Join(src, "big"), 20<<20)
	mv.step = func(s string) {
		if s == "m-copy" {
			m.cancel()
		}
	}
	if r, _ := mv.run(src, dst); r != stopPaused {
		t.Fatalf("got %q", r)
	}
	if _, err := os.Stat(filepath.Join(src, "big")); err != nil {
		t.Fatal("source gone")
	}
	if left, _ := filepath.Glob(filepath.Join(dst, ".tl-*")); len(left) != 0 {
		t.Fatal("partial left")
	}
}

func TestYoungFilesWaitAndLowSpaceHalts(t *testing.T) {
	mv, _, src, dst := testMover(t)
	writeRandom(t, filepath.Join(src, "new"), 100)
	mv.minAge = time.Hour
	r, left := mv.run(src, dst)
	if r != "" || mv.waiting != 1 || left != 1 {
		t.Fatalf("young file: %q waiting %d left %d", r, mv.waiting, left)
	}
	mv.minAge = 0
	mv.minFree = 1 << 62
	if r, _ := mv.run(src, dst); r != HaltLowSpace {
		t.Fatalf("low space: %q", r)
	}
	mv.minFree = 0
	mv.mounted = func() bool { return false }
	if r, _ := mv.run(src, dst); r != HaltNotMounted {
		t.Fatalf("not mounted: %q", r)
	}
}

func TestSpecialFileHalts(t *testing.T) {
	mv, _, src, dst := testMover(t)
	if err := unix.Mkfifo(filepath.Join(src, "fifo"), 0o600); err != nil {
		t.Skip("no fifo")
	}
	if r, _ := mv.run(src, dst); r != HaltUnsupported {
		t.Fatalf("got %q", r)
	}
}

// The destination folder replaced by a symlink pointing outside: never followed.
func TestNeverFollowsALinkInTheDestination(t *testing.T) {
	mv, _, src, dst := testMover(t)
	outside := t.TempDir()
	os.Mkdir(filepath.Join(src, "d"), 0o755)
	writeRandom(t, filepath.Join(src, "d", "f"), 100)
	os.Symlink(outside, filepath.Join(dst, "d"))
	if r, _ := mv.run(src, dst); r != HaltConflict {
		t.Fatalf("got %q", r)
	}
	if ents, _ := os.ReadDir(outside); len(ents) != 0 {
		t.Fatal("wrote through a symlink")
	}
}

func fakeMD(t *testing.T, degraded, sync, state string, members ...string) {
	t.Helper()
	root := t.TempDir()
	d := filepath.Join(root, "block", "md0", "md")
	os.MkdirAll(d, 0o755)
	w := func(name, v string) { os.WriteFile(filepath.Join(d, name), []byte(v+"\n"), 0o644) }
	w("degraded", degraded)
	w("raid_disks", "3")
	w("sync_action", sync)
	w("array_state", state)
	for i, s := range members {
		os.MkdirAll(filepath.Join(d, "dev-sd"+string(rune('a'+i))), 0o755)
		os.WriteFile(filepath.Join(d, "dev-sd"+string(rune('a'+i)), "state"), []byte(s+"\n"), 0o644)
	}
	sysfsRoot = root
	t.Cleanup(func() { sysfsRoot = "/sys" })
}

func TestArrayHealth(t *testing.T) {
	cases := []struct {
		deg, sync, state string
		members          []string
		want             arrayState
	}{
		{"0", "idle", "clean", []string{"in_sync", "in_sync", "in_sync"}, arrayOK},
		{"0", "check", "active", []string{"in_sync", "in_sync", "in_sync"}, arrayBusy},
		{"0", "resync", "active", []string{"in_sync", "in_sync", "in_sync"}, arrayBusy},
		{"1", "idle", "clean", []string{"in_sync", "in_sync"}, arrayDegraded},
		{"1", "recover", "active", []string{"in_sync", "in_sync", "spare"}, arrayDegraded},
		{"0", "idle", "clean", []string{"in_sync", "faulty", "in_sync"}, arrayDegraded},
		{"0", "idle", "clean", []string{"in_sync", "in_sync"}, arrayDegraded}, // a member missing
		{"0", "idle", "inactive", []string{"in_sync", "in_sync", "in_sync"}, arrayDegraded},
	}
	for i, c := range cases {
		fakeMD(t, c.deg, c.sync, c.state, c.members...)
		if got := arrayHealth("md0"); got != c.want {
			t.Errorf("case %d: got %d want %d", i, got, c.want)
		}
	}
	if arrayHealth("") != arrayOK {
		t.Error("no md_device should mean no check")
	}
	if arrayHealth("md9") != arrayUnknown {
		t.Error("unreadable md should be unknown")
	}
}

func TestResolveSwitch(t *testing.T) {
	dir := pathState{exists: true, isDir: true}
	empty := pathState{exists: true, isDir: true, empty: true}
	none := pathState{}
	for i, c := range []struct {
		path, aside pathState
		want        string
		err         bool
	}{
		{dir, none, "", false},           // not renamed yet: start over
		{none, dir, SwitchAside, false},  // renamed
		{empty, dir, SwitchAside, false}, // renamed, empty folder re-created since
		{dir, dir, "", true},             // both with content: a person looks
		{none, none, "", true},
	} {
		got, err := resolveSwitch(c.path, c.aside)
		if got != c.want || (err != nil) != c.err {
			t.Errorf("case %d: %q %v", i, got, err)
		}
	}
}

func TestEstimate(t *testing.T) {
	wall := time.Date(2027, 1, 1, 12, 0, 0, 0, time.UTC)
	var ss []Sample
	// 10 MB/s for 2 hours
	for a := 0.0; a <= 7200; a += 30 {
		ss = addSample(ss, Sample{Active: a, Work: a * 10e6})
	}
	now := ss[len(ss)-1]
	e := estimate(ss[:len(ss)-1], now, 10e6*86400, wall)
	if e.Estimating || e.LowSeconds < 86000 || e.HighSeconds > 87000 || e.FinishAt == nil {
		t.Fatalf("steady: %+v", e)
	}
	if int(e.SpeedNow/1e6+0.5) != 10 || int(e.Speed1h/1e6+0.5) != 10 {
		t.Fatalf("speeds %+v", e)
	}
	// the first 30 minutes: estimating
	if e := estimate(ss[:40], ss[40], 1e12, wall); !e.Estimating {
		t.Fatal("estimate in the first 20 minutes")
	}
	// unsteady: 1 MB/s then 20 MB/s
	ss = nil
	w := 0.0
	for a := 0.0; a <= 7200; a += 30 {
		if int(a/600)%2 == 0 {
			w += 30 * 1e6
		} else {
			w += 30 * 20e6
		}
		ss = addSample(ss, Sample{Active: a, Work: w})
	}
	if e := estimate(ss[:len(ss)-1], ss[len(ss)-1], 1e12, wall); !e.Estimating {
		t.Fatalf("unsteady speeds gave a time: %+v", e)
	}
	// samples are capped
	ss = nil
	for a := 0.0; a <= 20*3600; a += 30 {
		ss = addSample(ss, Sample{Active: a, Work: a})
	}
	if ss[len(ss)-1].Active-ss[0].Active > keepActive {
		t.Fatal("samples not capped")
	}
}

func TestConfigNewFields(t *testing.T) {
	dir := t.TempDir()
	write := func(s string) (*Config, error) {
		_ = os.WriteFile(filepath.Join(dir, "config.json"), []byte(s), 0o600)
		return LoadConfig(dir)
	}
	c, err := write(`{"entries":[{"label":"A","mountpoint":"/x/a","migrate_from":"/x/a","display":"Shown name"}],"md_device":"md0","lock_when_done":true}`)
	if err != nil || !c.Entries[0].InPlace() || c.Entries[0].DisplayName() != "Shown name" || !c.LockWhenDone || c.MDDevice != "md0" {
		t.Fatalf("%+v %v", c, err)
	}
	if (Entry{Label: "B"}).DisplayName() != "Folder B" {
		t.Fatal("default display name")
	}
	for _, bad := range []string{
		`{"entries":[],"md_device":"../sda"}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a","display":"a\nb"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a","display":"` + strings.Repeat("x", 41) + `"}]}`,
	} {
		if _, err := write(bad); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

// A halted run: shown as stopped with its reason, in the API and the metrics; a
// display name is in the signed status only, never in the metrics.
func TestHaltedStatusAndMetrics(t *testing.T) {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "config.json"), []byte(`{"entries":[{"label":"A","mountpoint":"/x/a","display":"Secret display"}]}`), 0o600)
	e, err := NewEngine(dir)
	if err != nil {
		t.Fatal(err)
	}
	e.phase = PhaseSettingUp
	run := RunState{Direction: "in", Folders: []FolderRun{{Label: "A", FilesTotal: 10, BytesTotal: 1000, FilesDone: 4, BytesDone: 400}}}
	data, _ := json.Marshal(run)
	os.WriteFile(runPath(dir), data, 0o600)
	updateState(dir, func(st *StateFile) { st.Migrating, st.Halted = "in", HaltChecksum })
	s := e.Status()
	m := s.Migration
	if m == nil || m.State != "stopped" || m.Halted != HaltChecksum || m.Percent != 40 || m.Folders[0].Display != "Secret display" {
		t.Fatalf("%+v", m)
	}
	a := &API{e: e, nonces: map[string]time.Time{}}
	rec := httptest.NewRecorder()
	a.metrics(rec, httptest.NewRequest("GET", "/metrics", nil))
	out := rec.Body.String()
	if strings.Contains(out, "Secret") || !strings.Contains(out, `timelock_migration_halted{reason="checksum_mismatch"} 1`) ||
		!strings.Contains(out, `timelock_migration_state{state="stopped"} 1`) || !strings.Contains(out, "timelock_migration_files_done 4") {
		t.Fatalf("metrics:\n%s", out)
	}
	// a halted run is not resumed by a pause/resume
	if err := e.ResumeMigration(); err == nil {
		t.Fatal("resume cleared a halt")
	}
}

// An in-place folder before its turn is the user's folder: a start-up neither
// empties, chmods, nor makes it a mountpoint (even when it is empty).
func TestBootLeavesInPlaceFolderAlone(t *testing.T) {
	dir, data := t.TempDir(), t.TempDir()
	full, empty := filepath.Join(data, "full"), filepath.Join(data, "empty")
	os.Mkdir(full, 0o755)
	os.Mkdir(empty, 0o755)
	os.WriteFile(filepath.Join(full, "f"), []byte("x"), 0o644)
	cfg := `{"entries":[{"label":"A","mountpoint":"` + full + `","migrate_from":"` + full + `"},` +
		`{"label":"B","mountpoint":"` + empty + `","migrate_from":"` + empty + `"}]}`
	os.WriteFile(filepath.Join(dir, "config.json"), []byte(cfg), 0o600)
	e, err := NewEngine(dir)
	if err != nil {
		t.Fatal(err)
	}
	stagingRoot = t.TempDir()
	e.Boot()
	if e.phase == PhaseBroken {
		t.Fatalf("broken: %s", e.brokenWhy)
	}
	for _, p := range []string{full, empty} {
		st, err := os.Stat(p)
		if err != nil || st.Mode().Perm() != 0o755 {
			t.Fatalf("folder changed: %v %v", st.Mode(), err)
		}
	}
	if b, _ := os.ReadFile(filepath.Join(full, "f")); string(b) != "x" {
		t.Fatal("file touched")
	}
}

func TestConfigRefusesOverlappingFolders(t *testing.T) {
	dir := t.TempDir()
	for _, bad := range []string{
		`{"entries":[{"label":"A","mountpoint":"/x/a","migrate_from":"/x/a/inner"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a"},{"label":"B","mountpoint":"/x/a/b"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a","migrate_from":"` + filepath.Dir(dir) + `"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a","restore_to":"/x/a/back"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a","migrate_from":"/x/a"},{"label":"B","mountpoint":"/x/.tl-aside-A"}]}`,
	} {
		os.WriteFile(filepath.Join(dir, "config.json"), []byte(bad), 0o600)
		if _, err := LoadConfig(dir); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	os.WriteFile(filepath.Join(dir, "config.json"), []byte(`{"entries":[{"label":"A","mountpoint":"/x/a","migrate_from":"/x/a"},{"label":"B","mountpoint":"/x/ab","migrate_from":"/x/ab"}]}`), 0o600)
	if _, err := LoadConfig(dir); err != nil {
		t.Fatal(err)
	}
}

// The name is renamed onto by another file between the check and the unlink:
// that file is never removed.
func TestUnlinkOnlyTheCheckedInode(t *testing.T) {
	mv, m, src, dst := testMover(t)
	writeRandom(t, filepath.Join(src, "f"), 3<<20)
	other := writeRandom(t, filepath.Join(t.TempDir(), "x"), 10)
	_ = other
	swapped := false
	mv.step = func(s string) {
		if s == "m-dirsynced" && !swapped {
			swapped = true
			// another file takes the name (a user's rename), same size and times as... anything
			p := filepath.Join(src, "g")
			os.WriteFile(p, []byte("someone else's file"), 0o644)
			os.Rename(p, filepath.Join(src, "f"))
		}
	}
	r, _ := mv.run(src, dst)
	if b, err := os.ReadFile(filepath.Join(src, "f")); err != nil || string(b) != "someone else's file" {
		t.Fatalf("the other file was removed (%q): %v", r, err)
	}
	if m.run.Folders[0].FilesDone != 0 {
		t.Fatalf("counted: %+v", m.run.Folders[0])
	}
}

// A user's file whose name only starts like the service's partial copies is a
// normal file: moved, never deleted as a leftover.
func TestLookalikeNamesAreUserFiles(t *testing.T) {
	mv, _, src, dst := testMover(t)
	b := writeRandom(t, filepath.Join(src, ".tl-partial-mine"), 100)
	os.WriteFile(filepath.Join(dst, ".tl-partial-theirs"), []byte("keep"), 0o644)
	if r, left := mv.run(src, dst); r != "" || left != 0 {
		t.Fatalf("%q %d", r, left)
	}
	if got, _ := os.ReadFile(filepath.Join(dst, ".tl-partial-mine")); !bytes.Equal(got, b) {
		t.Fatal("lookalike not moved")
	}
	if got, _ := os.ReadFile(filepath.Join(dst, ".tl-partial-theirs")); string(got) != "keep" {
		t.Fatal("a user's file in the vault was deleted as a partial copy")
	}
}

// A crash between the rename to the hidden name and the unlink: the next pass
// finishes the unlink (the file was counted and its copy verified).
func TestCrashBetweenHideAndUnlink(t *testing.T) {
	mv, m, src, dst := testMover(t)
	b := writeRandom(t, filepath.Join(src, "f"), 2<<20)
	mv.step = func(s string) {
		if s == "m-before-unlink" {
			panic("crash")
		}
	}
	func() {
		defer func() { recover() }()
		mv.run(src, dst)
	}()
	mv.step = nil
	if hidden, _ := filepath.Glob(filepath.Join(src, movingPrefix+"*")); len(hidden) != 1 {
		t.Fatal("no hidden original after the crash")
	}
	if r, left := mv.run(src, dst); r != "" || left != 0 {
		t.Fatalf("%q %d", r, left)
	}
	if got, _ := os.ReadFile(filepath.Join(dst, "f")); !bytes.Equal(got, b) {
		t.Fatal("copy")
	}
	if m.run.Folders[0].FilesDone != 1 {
		t.Fatalf("counted %d times", m.run.Folders[0].FilesDone)
	}
}
