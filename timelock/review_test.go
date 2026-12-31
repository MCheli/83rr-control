package main

import (
	"bytes"
	"crypto/rand"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func corrupt(t *testing.T, path string) {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	b[len(b)/2] ^= 0x40
	_ = os.Chmod(path, 0o600)
	if err := os.WriteFile(path, b, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestTwinFallsBackToCopy2(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "key.tlock")
	data := []byte("age-encryption.org/v1\n-> tlock 1 x\nbody")
	if err := writeTwin(p, data, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := verifyTwin(p, data); err != nil {
		t.Fatal(err)
	}
	used := ""
	usedCopy2 = func(n string) { used = n }
	got, path, err := readTwin(p, sumIs(sumHex(data)))
	if err != nil || path != p || used != "" || !bytes.Equal(got, data) {
		t.Fatalf("healthy read: %v %s %q", err, path, used)
	}
	corrupt(t, p)
	if err := verifyTwin(p, data); err == nil {
		t.Fatal("verify did not notice a damaged copy 1")
	}
	got, path, err = readTwin(p, sumIs(sumHex(data)))
	if err != nil || path != p+twinSuffix || used != "key.tlock" || !bytes.Equal(got, data) {
		t.Fatalf("damaged copy 1 not replaced by copy 2: %v %s", err, path)
	}
	os.Remove(p)
	if _, path, err = readTwin(p, sumIs(sumHex(data))); err != nil || path != p+twinSuffix {
		t.Fatalf("missing copy 1: %v", err)
	}
	corrupt(t, p+twinSuffix)
	if _, _, err = readTwin(p, sumIs(sumHex(data))); err == nil {
		t.Fatal("both copies bad but no error")
	}
}

// A damaged first copy of a vault config: the generation still opens the vault
// with copy 2 (needs the gocryptfs binary, TIMELOCK_GOCRYPTFS).
func TestCorruptConfCopy1StillOpens(t *testing.T) {
	bin := os.Getenv("TIMELOCK_GOCRYPTFS")
	if bin == "" {
		t.Skip("TIMELOCK_GOCRYPTFS not set")
	}
	gocryptfsBin = bin
	dir := t.TempDir()
	cipher := filepath.Join(dir, "v")
	gdir := filepath.Join(dir, "g")
	os.Mkdir(cipher, 0o700)
	os.Mkdir(gdir, 0o700)
	k, _ := NewRandomKey()
	conf := filepath.Join(gdir, "A.conf")
	if err := InitVault(cipher, conf, k); err != nil {
		t.Fatal(err)
	}
	data, _ := os.ReadFile(conf)
	if err := writeFileDurable(conf+twinSuffix, data, 0o400); err != nil {
		t.Fatal(err)
	}
	m := &Meta{ID: "x", Labels: []string{"A"}, Sums: map[string]string{"A.conf": sumHex(data)}}
	e := &Engine{dir: dir}
	md, err := e.writeMeta(gdir, m)
	if err != nil || verifyTwin(filepath.Join(gdir, "meta.json"), md) != nil {
		t.Fatal("meta")
	}
	corrupt(t, conf)
	corrupt(t, filepath.Join(gdir, "meta.json"))
	m2, err := readMeta(gdir)
	if err != nil || m2.Sums["A.conf"] != sumHex(data) {
		t.Fatalf("meta copy 2 not used: %v", err)
	}
	p, _, err := genFile(gdir, m2, "A.conf")
	if err != nil || p != conf+twinSuffix {
		t.Fatalf("conf copy 2 not chosen: %v %s", err, p)
	}
	if err := CheckPassword(cipher, p, k); err != nil {
		t.Fatalf("copy 2 does not open the vault: %v", err)
	}
	if err := CheckPassword(cipher, conf, k); err == nil {
		t.Fatal("the damaged copy 1 still opened (corruption not effective)")
	}
}

func newMover() (*mover, *migration) {
	m := &migration{stop: make(chan struct{}), done: make(chan struct{}), dir: os.TempDir()}
	return &mover{m: m, minAge: 0, minFree: 0, stateDir: os.TempDir()}, m
}

func writeRandom(t *testing.T, p string, n int) []byte {
	t.Helper()
	b := make([]byte, n)
	rand.Read(b)
	if err := os.WriteFile(p, b, 0o640); err != nil {
		t.Fatal(err)
	}
	return b
}

func TestMigrateCopyConflictResume(t *testing.T) {
	src, dst := t.TempDir(), t.TempDir()
	mv, m := newMover()
	m.dir = t.TempDir()

	// a fresh file: copied, verified, source removed, mode and mtime kept
	b := writeRandom(t, filepath.Join(src, "f1"), 3<<20)
	old := time.Date(2024, 1, 2, 3, 4, 5, 0, time.UTC)
	os.Chtimes(filepath.Join(src, "f1"), old, old)
	// same name, different content already at the destination: never overwritten
	writeRandom(t, filepath.Join(src, "f2"), 4096)
	theirs := writeRandom(t, filepath.Join(dst, "f2"), 4096)
	// same name, same content (a copy finished before a kill): only the source goes
	same := writeRandom(t, filepath.Join(src, "f3"), 8192)
	os.WriteFile(filepath.Join(dst, "f3"), same, 0o640)
	// a leftover partial copy is cleared
	os.WriteFile(filepath.Join(dst, partialPrefix+"old"), []byte("x"), 0o600)

	if r := mv.tree(src, dst, src); r != "" {
		t.Fatalf("stopped: %s", r)
	}
	p := m.progress()
	if p.FilesDone != 2 || p.Conflicts != 1 || p.Failed != 0 {
		t.Fatalf("progress %+v", p)
	}
	if got, _ := os.ReadFile(filepath.Join(dst, "f1")); !bytes.Equal(got, b) {
		t.Fatal("f1 content")
	}
	st, _ := os.Stat(filepath.Join(dst, "f1"))
	if !st.ModTime().Equal(old) || st.Mode().Perm() != 0o640 {
		t.Fatalf("f1 attributes %v %v", st.ModTime(), st.Mode())
	}
	if _, err := os.Stat(filepath.Join(src, "f1")); !os.IsNotExist(err) {
		t.Fatal("f1 source not removed")
	}
	if got, _ := os.ReadFile(filepath.Join(dst, "f2")); !bytes.Equal(got, theirs) {
		t.Fatal("conflicting destination file was overwritten")
	}
	if _, err := os.Stat(filepath.Join(src, "f2")); err != nil {
		t.Fatal("conflicting source file was removed")
	}
	if _, err := os.Stat(filepath.Join(src, "f3")); !os.IsNotExist(err) {
		t.Fatal("f3 source (already copied) not removed")
	}
	if left, _ := filepath.Glob(filepath.Join(dst, partialPrefix+"*")); len(left) != 0 {
		t.Fatal("partial copy left")
	}
}

func TestRenameNoReplace(t *testing.T) {
	d := t.TempDir()
	a, b := filepath.Join(d, "a"), filepath.Join(d, "b")
	os.WriteFile(a, []byte("1"), 0o600)
	os.WriteFile(b, []byte("2"), 0o600)
	if err := renameNoReplace(a, b); !os.IsExist(err) {
		t.Fatalf("existing name replaced: %v", err)
	}
	if got, _ := os.ReadFile(b); string(got) != "2" {
		t.Fatal("b changed")
	}
}

func TestRecoveryBlockRoundTripAndTypos(t *testing.T) {
	keys := map[string]string{
		"A": "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff",
		"B": "ffeeddccbbaa99887766554433221100ffeeddccbbaa99887766554433221100",
	}
	block := formatRecovery(keys)
	got, err := parseRecovery(block)
	if err != nil || got["A"] != keys["A"] || got["B"] != keys["B"] {
		t.Fatalf("round trip: %v", err)
	}
	// typed by hand: other case, dashes instead of spaces
	typed := strings.ToUpper(strings.ReplaceAll(block, " ", "-"))
	typed = strings.Replace(typed, "A:-", "A: ", 1)
	if _, err := parseRecovery(strings.ReplaceAll(typed, "B:-", "B: ")); err != nil {
		t.Fatalf("hand-typed variant refused: %v", err)
	}
	// one wrong character: the CHECK line catches it
	bad := strings.Replace(block, "00112233", "00112234", 1)
	if _, err := parseRecovery(bad); err == nil {
		t.Fatal("typo not caught")
	}
}
