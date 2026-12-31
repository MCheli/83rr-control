package main

// Checks that make the migration's read-back mean "what is on the disk":
//
//   - cipherPath asks gocryptfs (its -ctlsock, EncryptPath) which ciphertext file
//     sits behind a plaintext path, and proves it is the right one (same inode,
//     the exact ciphertext size for that plaintext size).
//   - evict fdatasyncs a file, drops it from the page cache and then proves with
//     mincore(2) that no page of it is resident any more. It is used on both the
//     FUSE file and the ciphertext file on ext4, so the read-back has to go to
//     the disk (through md) for every byte.
//   - arrayHealth reads the md RAID's sysfs (degraded members halt; a running
//     check/resync waits).
//
// Nothing here logs a name or a path.

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// ---- gocryptfs control socket --------------------------------------------

// encryptPath asks gocryptfs for the ciphertext path (relative to the cipher
// directory) of a plaintext path relative to the mount root.
func encryptPath(sock, rel string) (string, error) {
	if rel == "." || rel == "" {
		return "", nil
	}
	c, err := net.DialTimeout("unix", sock, 5*time.Second)
	if err != nil {
		return "", errors.New("gocryptfs control socket not reachable")
	}
	defer c.Close()
	_ = c.SetDeadline(time.Now().Add(10 * time.Second))
	req, _ := json.Marshal(map[string]string{"EncryptPath": rel})
	if _, err := c.Write(req); err != nil {
		return "", errors.New("gocryptfs control socket: write failed")
	}
	var resp struct {
		Result string
		ErrNo  int32
	}
	if err := json.NewDecoder(c).Decode(&resp); err != nil {
		return "", errors.New("gocryptfs control socket: bad answer")
	}
	if resp.ErrNo != 0 || resp.Result == "" {
		return "", fmt.Errorf("gocryptfs control socket: error %d", resp.ErrNo)
	}
	if filepath.IsAbs(resp.Result) || strings.Contains("/"+resp.Result+"/", "/../") {
		return "", errors.New("gocryptfs control socket: unexpected path")
	}
	return resp.Result, nil
}

// cipherSize is the size gocryptfs (v2, AES-GCM, 4 KiB blocks) gives the
// ciphertext of a plaintext of n bytes: an 18-byte header and 32 bytes (nonce
// and tag) per block. Checked on the R630 against v2.7.0.
func cipherSize(n int64) int64 {
	if n == 0 {
		return 0
	}
	return 18 + n + 32*((n+4095)/4096)
}

// vaultSide locates the ciphertext behind a vault's plaintext paths.
type vaultSide struct {
	cipherDir string
	sock      string
}

// cipherFile opens the ciphertext of the plaintext file plainFd (rel to the mount
// root) and proves it is the same file: same inode number (gocryptfs passes
// them through) and the exact ciphertext size.
func (v *vaultSide) cipherFile(rel string, plainFd int) (*os.File, error) {
	var pst unix.Stat_t
	if err := unix.Fstat(plainFd, &pst); err != nil {
		return nil, err
	}
	crel, err := encryptPath(v.sock, rel)
	if err != nil {
		return nil, err
	}
	f, err := os.OpenFile(filepath.Join(v.cipherDir, crel), os.O_RDONLY|unix.O_NOFOLLOW, 0)
	if err != nil {
		return nil, errors.New("ciphertext file not found")
	}
	var cst unix.Stat_t
	if err := unix.Fstat(int(f.Fd()), &cst); err != nil || cst.Mode&unix.S_IFMT != unix.S_IFREG {
		f.Close()
		return nil, errors.New("ciphertext is not a regular file")
	}
	if cst.Ino != pst.Ino || cst.Size != cipherSize(pst.Size) {
		f.Close()
		return nil, errors.New("ciphertext file does not match the copy")
	}
	return f, nil
}

// cipherDirFile opens the ciphertext directory behind a plaintext directory.
func (v *vaultSide) cipherDirFile(rel string) (*os.File, error) {
	crel, err := encryptPath(v.sock, rel)
	if err != nil {
		return nil, err
	}
	return os.OpenFile(filepath.Join(v.cipherDir, crel), os.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW, 0)
}

// ---- page cache -------------------------------------------------------------

var errNotEvicted = errors.New("pages still in memory after eviction")

// residentPages counts the pages of fd that are in the page cache (mincore on a
// read-only shared mapping, 1 GiB at a time; the mapping is never touched, so
// nothing is faulted in, and mlockall uses MCL_ONFAULT).
func residentPages(fd int, size int64) (int64, error) {
	if size == 0 {
		return 0, nil
	}
	page := int64(os.Getpagesize())
	const window = 1 << 30
	var n int64
	vec := make([]byte, window/page)
	for off := int64(0); off < size; off += window {
		l := size - off
		if l > window {
			l = window
		}
		mem, err := unix.Mmap(fd, off, int(l), unix.PROT_READ, unix.MAP_SHARED)
		if err != nil {
			return 0, err
		}
		pages := (l + page - 1) / page
		_, _, e := unix.Syscall(unix.SYS_MINCORE, uintptr(unsafe.Pointer(&mem[0])), uintptr(len(mem)), uintptr(unsafe.Pointer(&vec[0])))
		_ = unix.Munmap(mem)
		if e != 0 {
			return 0, e
		}
		for _, b := range vec[:pages] {
			if b&1 != 0 {
				n++
			}
		}
	}
	return n, nil
}

// evict writes fd's data to the disk, drops it from the page cache and proves
// that no page is left. A few tries (writeback can still hold a page for a
// moment); then errNotEvicted.
func evict(fd int, size int64) error {
	if err := unix.Fdatasync(fd); err != nil {
		return err
	}
	for try := 0; try < 5; try++ {
		if err := unix.Fadvise(fd, 0, 0, unix.FADV_DONTNEED); err != nil {
			return err
		}
		n, err := residentPages(fd, size)
		if err != nil {
			return err
		}
		if n == 0 {
			return nil
		}
		time.Sleep(time.Duration(50*(try+1)) * time.Millisecond)
		_ = unix.Fdatasync(fd)
	}
	return errNotEvicted
}

// ---- free space --------------------------------------------------------------

func freeBytes(path string) (int64, error) {
	var s unix.Statfs_t
	if err := unix.Statfs(path, &s); err != nil {
		return 0, err
	}
	return int64(s.Bavail) * int64(s.Bsize), nil
}

// ---- md RAID -----------------------------------------------------------------

type arrayState int

const (
	arrayOK       arrayState = iota
	arrayBusy                // a check, resync, recovery or reshape is running: wait
	arrayDegraded            // a member failed or is missing: halt
	arrayUnknown             // sysfs could not be read: halt (refuse to start)
)

// sysfsRoot is "/sys"; test mode may point it at a fake tree.
var sysfsRoot = "/sys"

func readSys(p string) (string, error) {
	b, err := os.ReadFile(p)
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(b)), nil
}

// arrayHealth reads /sys/block/<md>/md. Empty md: no check (arrayOK).
func arrayHealth(md string) arrayState {
	if md == "" {
		return arrayOK
	}
	dir := filepath.Join(sysfsRoot, "block", md, "md")
	degraded, err1 := readSys(filepath.Join(dir, "degraded"))
	raidDisks, err2 := readSys(filepath.Join(dir, "raid_disks"))
	arrayStateS, err3 := readSys(filepath.Join(dir, "array_state"))
	syncAction, err4 := readSys(filepath.Join(dir, "sync_action"))
	if err1 != nil || err2 != nil || err3 != nil || err4 != nil {
		return arrayUnknown
	}
	nd, err1 := strconv.Atoi(degraded)
	nr, err2 := strconv.Atoi(raidDisks)
	if err1 != nil || err2 != nil || nr < 1 {
		return arrayUnknown
	}
	if nd != 0 {
		return arrayDegraded
	}
	switch arrayStateS {
	case "clean", "active", "active-idle", "write-pending", "read-auto":
	default: // inactive, readonly, broken, clear, suspended, ...
		return arrayDegraded
	}
	members, _ := filepath.Glob(filepath.Join(dir, "dev-*"))
	inSync := 0
	for _, m := range members {
		st, err := readSys(filepath.Join(m, "state"))
		if err != nil {
			return arrayUnknown
		}
		flags := strings.Split(st, ",")
		for _, f := range flags {
			if f == "faulty" || f == "blocked" || f == "want_replacement" {
				return arrayDegraded
			}
		}
		for _, f := range flags {
			if f == "in_sync" {
				inSync++
				break
			}
		}
	}
	if inSync < nr {
		return arrayDegraded
	}
	if syncAction != "idle" {
		return arrayBusy
	}
	return arrayOK
}
