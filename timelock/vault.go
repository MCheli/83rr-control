package main

// gocryptfs as a child process. The password goes over a pipe on stdin, never
// argv or env. gocryptfs's own output is never logged (it can contain paths):
// it is read, classified by exit code into a fixed message and dropped.

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

var gocryptfsBin = "/usr/local/bin/gocryptfs"

// gocryptfs exit codes (gocryptfs/internal/exitcodes).
var exitText = map[int]string{
	1:  "usage",
	6:  "cipher directory problem",
	7:  "init failed",
	8:  "could not load the config file",
	9:  "could not read the password",
	10: "mountpoint problem",
	11: "other error",
	12: "password incorrect",
	14: "master key problem",
	19: "FUSE server could not start",
	22: "password empty",
	23: "could not open the config file",
	24: "could not write the config file",
}

func classify(err error) error {
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		if t, ok := exitText[ee.ExitCode()]; ok {
			return fmt.Errorf("gocryptfs: %s (exit %d)", t, ee.ExitCode())
		}
		return fmt.Errorf("gocryptfs: exit %d", ee.ExitCode())
	}
	if err != nil {
		return errors.New("gocryptfs: could not run")
	}
	return nil
}

// ---- a spawner thread, so PR_SET_PDEATHSIG stays meaningful ----------------
// Pdeathsig fires when the *thread* that forked a child exits. All children are
// started from one goroutine locked to an OS thread that never exits, so they
// get SIGKILL exactly when this process dies (kill -9 included).

type spawnReq struct {
	cmd  *exec.Cmd
	done chan error
}

var spawnCh = make(chan spawnReq)
var spawnOnce sync.Once

func startSpawner() {
	spawnOnce.Do(func() {
		go func() {
			runtime.LockOSThread()
			for r := range spawnCh {
				r.done <- r.cmd.Start()
			}
		}()
	})
}

func spawn(cmd *exec.Cmd) error {
	startSpawner()
	if cmd.SysProcAttr == nil {
		cmd.SysProcAttr = &syscall.SysProcAttr{}
	}
	cmd.SysProcAttr.Pdeathsig = syscall.SIGKILL
	cmd.SysProcAttr.Setpgid = true
	cmd.Env = []string{"PATH=/usr/local/bin:/usr/bin:/bin"}
	done := make(chan error, 1)
	spawnCh <- spawnReq{cmd, done}
	return <-done
}

// runWithSecret runs gocryptfs with args, writes stdin (secret lines) to a pipe,
// discards its output and returns a classified error.
func runWithSecret(args []string, lines ...[]byte) error {
	cmd := exec.Command(gocryptfsBin, args...)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	cmd.Stdout = io.Discard
	cmd.Stderr = io.Discard
	if err := spawn(cmd); err != nil {
		stdin.Close()
		return classify(err)
	}
	for _, l := range lines {
		// the password, written to gocryptfs's stdin pipe (no shell; never user input)
		if _, err := stdin.Write(l); err != nil { // nosemgrep: dangerous-command-write
			break
		}
		if _, err := stdin.Write([]byte{'\n'}); err != nil { // nosemgrep: dangerous-command-write
			break
		}
	}
	stdin.Close()
	return classify(cmd.Wait())
}

// InitVault creates an empty gocryptfs vault in cipherDir with its config at
// confPath. -q keeps gocryptfs from printing the master key.
func InitVault(cipherDir, confPath string, k *Key) error {
	tmpConf := cipherDir + "/gocryptfs.conf"
	if err := runWithSecret([]string{"-init", "-q", "-nosyslog", cipherDir}, k.Bytes()); err != nil {
		return err
	}
	data, err := os.ReadFile(tmpConf)
	if err != nil {
		return err
	}
	if err := writeFileDurable(confPath, data, 0o400); err != nil {
		return err
	}
	// The config never stays inside the cipher directory: only the generation
	// directories hold one, so a copy of the vault alone can't be opened.
	return secureDelete(tmpConf)
}

// ChangePassword writes, at newConf, a config for the same master key under a
// new password; oldConf is copied first and never modified.
func ChangePassword(cipherDir, oldConf, newConf string, oldK, newK *Key) error {
	data, err := os.ReadFile(oldConf)
	if err != nil {
		return err
	}
	if err := writeFileDurable(newConf, data, 0o600); err != nil {
		return err
	}
	if err := runWithSecret([]string{"-passwd", "-q", "-nosyslog", "-config", newConf, cipherDir},
		oldK.Bytes(), newK.Bytes()); err != nil {
		return err
	}
	if err := os.Chmod(newConf, 0o400); err != nil {
		return err
	}
	if err := fsyncFile(newConf); err != nil {
		return err
	}
	return nil
}

// CheckPassword proves k unlocks conf without mounting (a -passwd to the same
// password on a scratch copy, which is then destroyed).
func CheckPassword(cipherDir, conf string, k *Key) error {
	scratch := conf + ".check"
	defer secureDelete(scratch)
	return ChangePassword(cipherDir, conf, scratch, k, k)
}

// Mount is one running gocryptfs.
type Mount struct {
	Label      string
	Mountpoint string
	staging    string
	cmd        *exec.Cmd
	exited     chan struct{}
	connID     uint32 // /sys/fs/fuse/connections/<id>
}

// stagingDir is where gocryptfs itself mounts: a neutral path, so `ps` and
// /proc/<pid>/cmdline never show the real folder. The mount is then bound onto
// the real mountpoint (which propagates to the host and to other pods).
var stagingRoot = "/run/timelock"

// MountVault starts gocryptfs in the foreground and waits until the mount is visible.
func MountVault(label, cipherDir, conf, mountpoint string, k *Key) (*Mount, error) {
	return mountVault(label, cipherDir, conf, mountpoint, nil, k.Bytes())
}

// MountWithMasterKey mounts with a recovery key (the vault's master key, hex) read
// by gocryptfs from stdin: no password and no drand round needed.
func MountWithMasterKey(label, cipherDir, conf, mountpoint string, masterHex []byte) (*Mount, error) {
	return mountVault(label, cipherDir, conf, mountpoint, []string{"-masterkey=stdin"}, masterHex)
}

func mountVault(label, cipherDir, conf, mountpoint string, extra []string, secret []byte) (*Mount, error) {
	if isGocryptfsMount(mountpoint) || mountedAt(mountpoint) > 0 {
		return nil, errors.New("mountpoint already has a mount")
	}
	staging := filepath.Join(stagingRoot, label)
	if err := os.MkdirAll(staging, 0o700); err != nil {
		return nil, err
	}
	if err := detachAll(staging); err != nil {
		return nil, err
	}
	args := append([]string{"-fg", "-q", "-nosyslog", "-allow_other",
		"-fsname", "timelock-" + label, "-config", conf}, extra...)
	cmd := exec.Command(gocryptfsBin, append(args, cipherDir, staging)...)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	cmd.Stdout = io.Discard
	cmd.Stderr = io.Discard
	if err := spawn(cmd); err != nil {
		stdin.Close()
		return nil, classify(err)
	}
	_, _ = stdin.Write(secret)       // nosemgrep: dangerous-command-write -- the password or master key on gocryptfs's stdin, no shell
	_, _ = stdin.Write([]byte{'\n'}) // nosemgrep: dangerous-command-write
	stdin.Close()
	m := &Mount{Label: label, Mountpoint: mountpoint, staging: staging, cmd: cmd, exited: make(chan struct{})}
	var waitErr error
	go func() { waitErr = cmd.Wait(); close(m.exited) }()
	deadline := time.Now().Add(30 * time.Second)
	for time.Now().Before(deadline) {
		if isGocryptfsMount(staging) {
			var st unix.Stat_t
			if unix.Stat(staging, &st) == nil {
				m.connID = unix.Minor(st.Dev)
			}
			if err := unix.Mount(staging, mountpoint, "", unix.MS_BIND, ""); err != nil {
				m.Kill()
				return nil, fmt.Errorf("bind onto the mountpoint: %w", err)
			}
			// Only the bind stays; the staging mount is detached again.
			_ = detachAll(staging)
			return m, nil
		}
		select {
		case <-m.exited:
			return nil, classify(waitErr)
		case <-time.After(50 * time.Millisecond):
		}
	}
	m.Kill()
	return nil, errors.New("gocryptfs: mount did not appear in time")
}

// Kill ends the mount at once: SIGKILL to gocryptfs (every open file on it fails
// from that instant with "transport endpoint is not connected"), abort the FUSE
// connection for good measure, then detach the mount.
func (m *Mount) Kill() error {
	if m.cmd != nil && m.cmd.Process != nil {
		_ = syscall.Kill(-m.cmd.Process.Pid, syscall.SIGKILL)
		_ = m.cmd.Process.Kill()
	}
	if m.connID != 0 {
		_ = os.WriteFile(fmt.Sprintf("/sys/fs/fuse/connections/%d/abort", m.connID), []byte("1"), 0)
	}
	select {
	case <-m.exited:
	case <-time.After(5 * time.Second):
	}
	_ = detachAll(m.staging)
	return detachAll(m.Mountpoint)
}

func (m *Mount) Exited() <-chan struct{} { return m.exited }

// prepareMountpoint makes the underlying directory of a mountpoint safe while
// locked: it exists, is empty, mode 000, owned by root and immutable, so nothing
// can drop plain files there and non-root readers get "permission denied".
func prepareMountpoint(path string) error {
	if mountedAt(path) > 0 {
		if err := detachAll(path); err != nil {
			return err
		}
	}
	st, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		if err := os.MkdirAll(path, 0o000); err != nil {
			return err
		}
		st, err = os.Lstat(path)
	}
	if err != nil {
		return err
	}
	if !st.IsDir() {
		return errors.New("mountpoint is not a directory")
	}
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	names, err := f.Readdirnames(1)
	f.Close()
	if err != nil && !errors.Is(err, io.EOF) {
		return err
	}
	if len(names) > 0 {
		return errors.New("mountpoint is not empty underneath")
	}
	flags, err := getFlags(path)
	if err != nil {
		return err
	}
	if flags&fsImmutableFL != 0 {
		// already immutable: mode and owner can't have changed since it was set
		return nil
	}
	if err := os.Chown(path, 0, 0); err != nil {
		return err
	}
	if err := os.Chmod(path, 0o000); err != nil {
		return err
	}
	return setImmutable(path, true)
}

// releaseMountpoint takes the immutable flag off (only for tearing a setup down).
func releaseMountpoint(path string) error {
	if err := setImmutable(path, false); err != nil {
		return err
	}
	return os.Chmod(path, 0o755)
}

func safeErr(err error) string {
	if err == nil {
		return ""
	}
	s := err.Error()
	// Defence in depth: never pass on anything that looks like a path.
	if strings.Contains(s, "/") {
		var pe *os.PathError
		if errors.As(err, &pe) {
			return pe.Op + ": " + pe.Err.Error()
		}
		var le *os.LinkError
		if errors.As(err, &le) {
			return le.Op + ": " + le.Err.Error()
		}
		return "error (details withheld: they could contain a path)"
	}
	return s
}

var xrayBin = "/usr/local/bin/gocryptfs-xray"

// DumpMasterKey returns a vault's master key (64 hex characters) using its
// password, through gocryptfs-xray (password on stdin, output kept in memory).
func DumpMasterKey(conf string, k *Key) ([]byte, error) {
	cmd := exec.Command(xrayBin, "-dumpmasterkey", conf)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	var out limitedBuffer
	cmd.Stdout = &out
	cmd.Stderr = io.Discard
	if err := spawn(cmd); err != nil {
		stdin.Close()
		return nil, classify(err)
	}
	_, _ = stdin.Write(k.Bytes())    // nosemgrep: dangerous-command-write -- the password on gocryptfs-xray's stdin, no shell
	_, _ = stdin.Write([]byte{'\n'}) // nosemgrep: dangerous-command-write
	stdin.Close()
	if err := cmd.Wait(); err != nil {
		out.wipe()
		return nil, classify(err)
	}
	mk := []byte(strings.TrimSpace(string(out.b)))
	out.wipe()
	if len(mk) != 64 {
		wipe(mk)
		return nil, errors.New("unexpected master key format")
	}
	return mk, nil
}

type limitedBuffer struct{ b []byte }

func (l *limitedBuffer) Write(p []byte) (int, error) {
	if len(l.b)+len(p) > 4096 {
		return 0, errors.New("too much output")
	}
	l.b = append(l.b, p...)
	return len(p), nil
}

func (l *limitedBuffer) wipe() { wipe(l.b) }
