package main

// Two copies of every file of a generation. A generation's configs hold the
// only wrapped copy of each vault's master key, so one bad block in one file
// must not lose a vault. Every file <name> is written twice, as <name> and
// <name>.2, in the same directory (the same secrecy; destroyed together). Both
// are read back from disk (page cache dropped) and compared before the flip.
// meta.json records the SHA-256 of every other file; reads take copy 1 when it
// reads and matches, else copy 2.

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

const twinSuffix = ".2"

func sumHex(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

// writeTwin writes data durably to path and path.2.
func writeTwin(path string, data []byte, mode os.FileMode) error {
	if err := writeFileDurable(path, data, mode); err != nil {
		return err
	}
	return writeFileDurable(path+twinSuffix, data, mode)
}

// readBack reads a file from disk, not from the page cache.
func readBack(path string) ([]byte, error) {
	dropCache(path)
	return os.ReadFile(path)
}

// verifyTwin proves both copies on disk hold exactly want.
func verifyTwin(path string, want []byte) error {
	for _, p := range []string{path, path + twinSuffix} {
		got, err := readBack(p)
		if err != nil {
			return fmt.Errorf("read-back of %s: %w", filepath.Base(p), err)
		}
		if sumHex(got) != sumHex(want) {
			return fmt.Errorf("read-back of %s differs from what was written", filepath.Base(p))
		}
	}
	return nil
}

// usedCopy2 is called when copy 1 of a file was unreadable or damaged.
var usedCopy2 = func(name string) { logf("copy 1 of %s unreadable or damaged; using copy 2", name) }

// readTwin returns the first copy that reads and passes valid, and its path.
func readTwin(path string, valid func([]byte) error) ([]byte, string, error) {
	var firstErr error
	for i, p := range []string{path, path + twinSuffix} {
		data, err := os.ReadFile(p)
		if err == nil {
			err = valid(data)
		}
		if err == nil {
			if i == 1 {
				usedCopy2(filepath.Base(path))
			}
			return data, p, nil
		}
		if firstErr == nil {
			firstErr = err
		}
	}
	return nil, "", fmt.Errorf("both copies of %s unreadable or damaged: %s", filepath.Base(path), safeErr(firstErr))
}

func sumIs(want string) func([]byte) error {
	return func(b []byte) error {
		if want == "" {
			return errors.New("no checksum recorded")
		}
		if sumHex(b) != want {
			return errors.New("checksum mismatch")
		}
		return nil
	}
}

// readMeta reads a generation's meta.json: a copy that parses and whose
// checksums match a readable copy of every file it lists.
func readMeta(gdir string) (*Meta, error) {
	check := func(b []byte) error {
		var m Meta
		if err := json.Unmarshal(b, &m); err != nil {
			return err
		}
		if m.ID == "" || len(m.Labels) == 0 {
			return errors.New("incomplete meta")
		}
		for name, s := range m.Sums {
			ok := false
			for _, p := range []string{filepath.Join(gdir, name), filepath.Join(gdir, name) + twinSuffix} {
				if d, err := os.ReadFile(p); err == nil && sumHex(d) == s {
					ok = true
					break
				}
			}
			if !ok {
				return fmt.Errorf("no good copy of %s", name)
			}
		}
		return nil
	}
	data, _, err := readTwin(filepath.Join(gdir, "meta.json"), check)
	if err != nil {
		return nil, err
	}
	var m Meta
	_ = json.Unmarshal(data, &m)
	return &m, nil
}

// genFile returns the path of a good copy of a generation file (as listed in meta).
func genFile(gdir string, m *Meta, name string) (string, []byte, error) {
	data, p, err := readTwin(filepath.Join(gdir, name), sumIs(m.Sums[name]))
	return p, data, err
}
