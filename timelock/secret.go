package main

// Process hardening and key buffers. The vault password exists in plain only in
// this process's locked memory (and briefly in gocryptfs's, which reads it from
// a pipe). Nothing here ever prints a key.

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/unix"
)

const keyBytes = 32

// Harden runs first in every command that handles a key:
//   - mlockall (current and future pages, on fault): no page of this process is swapped
//   - not dumpable, core size 0 (inherited by gocryptfs, which also gets RLIMIT_CORE 0)
//   - this cgroup's swap limit set to 0, which covers the gocryptfs children too; if swap
//     can't be turned off for the cgroup and the host has swap, refuse to run.
func Harden(requireNoSwap bool) error {
	if err := unix.Setrlimit(unix.RLIMIT_CORE, &unix.Rlimit{Cur: 0, Max: 0}); err != nil {
		return fmt.Errorf("rlimit core: %w", err)
	}
	if err := unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0); err != nil {
		return fmt.Errorf("prctl dumpable: %w", err)
	}
	if err := unix.Mlockall(unix.MCL_CURRENT | unix.MCL_FUTURE | unix.MCL_ONFAULT); err != nil {
		return fmt.Errorf("mlockall: %w", err)
	}
	if !requireNoSwap {
		return nil
	}
	if err := disableCgroupSwap(); err != nil {
		if hostSwapTotal() > 0 {
			return fmt.Errorf("swap is on and could not be disabled for this cgroup: %w", err)
		}
	}
	return nil
}

func ownCgroupDir() (string, error) {
	data, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		return "", err
	}
	for _, line := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		if strings.HasPrefix(line, "0::") {
			return filepath.Join("/sys/fs/cgroup", strings.TrimPrefix(line, "0::")), nil
		}
	}
	return "", errors.New("no cgroup v2 entry")
}

func disableCgroupSwap() error {
	dir, err := ownCgroupDir()
	if err != nil {
		return err
	}
	f := filepath.Join(dir, "memory.swap.max")
	if err := os.WriteFile(f, []byte("0"), 0); err != nil {
		// A container may not change its own limit; fine if the runtime already set it to 0.
		if got, rerr := os.ReadFile(f); rerr == nil && strings.TrimSpace(string(got)) == "0" {
			return nil
		}
		return err
	}
	got, err := os.ReadFile(f)
	if err != nil {
		return err
	}
	if strings.TrimSpace(string(got)) != "0" {
		return fmt.Errorf("memory.swap.max is %q", strings.TrimSpace(string(got)))
	}
	return nil
}

// SwapStatus reports the cgroup swap limit for /healthz-style checks.
func SwapStatus() string {
	dir, err := ownCgroupDir()
	if err != nil {
		return "unknown"
	}
	got, err := os.ReadFile(filepath.Join(dir, "memory.swap.max"))
	if err != nil {
		return "unknown"
	}
	return strings.TrimSpace(string(got))
}

func hostSwapTotal() int64 {
	data, err := os.ReadFile("/proc/meminfo")
	if err != nil {
		return 1
	}
	for _, line := range strings.Split(string(data), "\n") {
		if strings.HasPrefix(line, "SwapTotal:") {
			var kb int64
			fmt.Sscan(strings.TrimSpace(strings.TrimSuffix(strings.TrimPrefix(line, "SwapTotal:"), "kB")), &kb)
			return kb
		}
	}
	return 1
}

// Key is a vault password: 32 random bytes as 64 hex characters, in a buffer
// that is wiped on Destroy. The process is mlockall'ed, so it is never swapped.
type Key struct{ b []byte }

func NewRandomKey() (*Key, error) {
	raw := make([]byte, keyBytes)
	defer wipe(raw)
	if _, err := rand.Read(raw); err != nil {
		return nil, err
	}
	k := &Key{b: make([]byte, hex.EncodedLen(keyBytes))}
	hex.Encode(k.b, raw)
	return k, nil
}

func KeyFromBytes(b []byte) (*Key, error) {
	if len(b) != hex.EncodedLen(keyBytes) {
		return nil, errors.New("key has the wrong length")
	}
	for _, c := range b {
		if !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f') {
			return nil, errors.New("key is not lowercase hex")
		}
	}
	k := &Key{b: make([]byte, len(b))}
	copy(k.b, b)
	return k, nil
}

func (k *Key) Bytes() []byte { return k.b }

func (k *Key) Destroy() {
	if k != nil {
		wipe(k.b)
		k.b = nil
	}
}

func wipe(b []byte) {
	for i := range b {
		b[i] = 0
	}
}
