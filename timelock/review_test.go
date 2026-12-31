package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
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

func TestRenameNoReplace(t *testing.T) {
	d := t.TempDir()
	a, b := filepath.Join(d, "a"), filepath.Join(d, "b")
	_ = a
	os.WriteFile(a, []byte("1"), 0o600)
	os.WriteFile(b, []byte("2"), 0o600)
	df, _ := os.Open(d)
	defer df.Close()
	if err := renameNoReplaceAt(int(df.Fd()), "a", "b"); !os.IsExist(err) {
		t.Fatalf("existing name replaced: %v", err)
	}
	if got, _ := os.ReadFile(b); string(got) != "2" {
		t.Fatal("b changed")
	}
}
