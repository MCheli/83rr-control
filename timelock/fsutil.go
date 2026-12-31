package main

import (
	"bufio"
	"bytes"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"

	"golang.org/x/sys/unix"
)

// logf writes one line to stderr. Callers pass only fixed text, labels, counts,
// times and error classes: never a file name, a path or a key.
func logf(format string, args ...any) { log.Printf(format, args...) }

func bytesReader(b []byte) io.Reader { return bytes.NewReader(b) }

func splitLines(b []byte) [][]byte {
	var out [][]byte
	sc := bufio.NewScanner(bytes.NewReader(b))
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	for sc.Scan() {
		line := append([]byte(nil), sc.Bytes()...)
		if len(line) > 0 {
			out = append(out, line)
		}
	}
	return out
}

func fsyncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

// writeFileDurable writes via a temp file in the same directory, fsyncs it,
// renames it into place and fsyncs the directory.
func writeFileDurable(path string, data []byte, mode os.FileMode) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return err
	}
	name := tmp.Name()
	ok := false
	defer func() {
		if !ok {
			_ = os.Remove(name)
		}
	}()
	if err := tmp.Chmod(mode); err != nil {
		tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(name, path); err != nil {
		return err
	}
	ok = true
	return fsyncDir(dir)
}

func fsyncFile(path string) error {
	f, err := os.OpenFile(path, os.O_RDONLY, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	return f.Sync()
}

// secureDelete overwrites a file with random bytes, fsyncs, unlinks it and fsyncs
// the directory. (ext4 journalling and the RAID can still hold old blocks; see the
// README's weak spots.)
func secureDelete(path string) error {
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err == nil {
		if st, err2 := f.Stat(); err2 == nil && st.Mode().IsRegular() {
			buf := make([]byte, 64*1024)
			left := st.Size()
			for left > 0 {
				n := int64(len(buf))
				if left < n {
					n = left
				}
				_, _ = rand.Read(buf[:n])
				if _, err := f.Write(buf[:n]); err != nil {
					break
				}
				left -= n
			}
			_ = f.Sync()
		}
		f.Close()
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return fsyncDir(filepath.Dir(path))
}

func secureDeleteTree(dir string) error {
	entries, err := os.ReadDir(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	for _, e := range entries {
		p := filepath.Join(dir, e.Name())
		if e.IsDir() {
			if err := secureDeleteTree(p); err != nil {
				return err
			}
			continue
		}
		if err := secureDelete(p); err != nil {
			return err
		}
	}
	if err := os.Remove(dir); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return fsyncDir(filepath.Dir(dir))
}

// ---- immutable flag (chattr +i) -------------------------------------------

const fsImmutableFL = 0x00000010

func getFlags(path string) (int, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NONBLOCK|unix.O_DIRECTORY, 0)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	var flags int
	_, _, e := unix.Syscall(unix.SYS_IOCTL, f.Fd(), unix.FS_IOC_GETFLAGS, uintptr(unsafe.Pointer(&flags)))
	if e != 0 {
		return 0, e
	}
	return flags, nil
}

func setImmutable(path string, on bool) error {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NONBLOCK|unix.O_DIRECTORY, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	var flags int
	if _, _, e := unix.Syscall(unix.SYS_IOCTL, f.Fd(), unix.FS_IOC_GETFLAGS, uintptr(unsafe.Pointer(&flags))); e != 0 {
		return e
	}
	if on {
		flags |= fsImmutableFL
	} else {
		flags &^= fsImmutableFL
	}
	if _, _, e := unix.Syscall(unix.SYS_IOCTL, f.Fd(), unix.FS_IOC_SETFLAGS, uintptr(unsafe.Pointer(&flags))); e != 0 {
		return e
	}
	return nil
}

// ---- mounts ----------------------------------------------------------------

type mountInfo struct {
	mountpoint string
	fstype     string
}

func unescapeMount(s string) string {
	// /proc/self/mountinfo escapes space, tab, newline and backslash as \ooo.
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) {
			var v int
			if _, err := fmt.Sscanf(s[i+1:i+4], "%03o", &v); err == nil {
				b.WriteByte(byte(v))
				i += 3
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

func mounts() ([]mountInfo, error) {
	data, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil {
		return nil, err
	}
	var out []mountInfo
	for _, line := range strings.Split(string(data), "\n") {
		f := strings.Fields(line)
		if len(f) < 10 {
			continue
		}
		sep := -1
		for i, x := range f {
			if x == "-" {
				sep = i
				break
			}
		}
		if sep < 0 || sep+1 >= len(f) {
			continue
		}
		out = append(out, mountInfo{mountpoint: unescapeMount(f[4]), fstype: f[sep+1]})
	}
	return out, nil
}

// mountedAt counts mounts stacked on path.
func mountedAt(path string) int {
	ms, err := mounts()
	if err != nil {
		return 0
	}
	n := 0
	for _, m := range ms {
		if m.mountpoint == path {
			n++
		}
	}
	return n
}

func isGocryptfsMount(path string) bool {
	ms, _ := mounts()
	for _, m := range ms {
		if m.mountpoint == path && m.fstype == "fuse.gocryptfs" {
			return true
		}
	}
	return false
}

// detachAll lazily unmounts everything stacked on path (stale "transport endpoint
// is not connected" mounts included).
func detachAll(path string) error {
	for i := 0; i < 16 && mountedAt(path) > 0; i++ {
		if err := unix.Unmount(path, unix.MNT_DETACH); err != nil && !errors.Is(err, unix.EINVAL) {
			return err
		}
	}
	if mountedAt(path) > 0 {
		return errors.New("still mounted after lazy unmount")
	}
	return nil
}

// dropCache asks the kernel to drop a (synced) file from the page cache.
func dropCache(path string) {
	f, err := os.Open(path)
	if err != nil {
		return
	}
	defer f.Close()
	_ = unix.Fadvise(int(f.Fd()), 0, 0, unix.FADV_DONTNEED)
}
