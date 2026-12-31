// timelock keeps folders time-locked: gocryptfs vaults whose password is sealed
// with drand timelock encryption to a future round, opened for one session per
// period. See README.md.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

var version = "dev"

func usage() {
	fmt.Fprintln(os.Stderr, `usage:
  timelock serve                 run the service (state dir from TIMELOCK_STATE_DIR, default /storage/.timelock)
  timelock ctl status|events     ask the running service (root, inside the pod)
  timelock ctl setup             create the vaults from config.json and mount them (setting up, not locked yet)
  timelock ctl migrate-in        move the plain folders into the vaults (needs "approved": true);
                                 also resumes after a stop at a problem, once a person looked
  timelock ctl migrate-out       move everything back out to the restore folders (needs "approved": true)
  timelock ctl migrate-pause     pause the move within seconds (a partial copy is dropped)
  timelock ctl migrate-resume    resume after a pause (a stop at a problem needs migrate-in)
  timelock ctl migrate-stop      the same as migrate-pause
  timelock ctl finish-setup      the first lock: destroy the setup key, seal for now + period
  timelock ctl start|end         start or end a session (same checks as the page)
  timelock version`)
	os.Exit(2)
}

func stateDir() string {
	if v := os.Getenv("TIMELOCK_STATE_DIR"); v != "" {
		return v
	}
	return "/storage/.timelock"
}

func main() {
	log.SetFlags(log.LstdFlags | log.LUTC)
	if len(os.Args) < 2 {
		usage()
	}
	switch os.Args[1] {
	case "serve":
		serve()
	case "ctl":
		if len(os.Args) < 3 {
			usage()
		}
		os.Exit(ctl(os.Args[2]))
	case "version":
		fmt.Println(version)
	default:
		usage()
	}
}

func serve() {
	if err := Harden(true); err != nil {
		log.Fatalf("hardening failed, refusing to run: %v", err)
	}
	dir := stateDir()
	if err := os.MkdirAll(dir, 0o700); err != nil {
		log.Fatalf("state directory: %s", safeErr(err))
	}
	lock, err := os.OpenFile(filepath.Join(dir, ".lock"), os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		log.Fatalf("lock file: %s", safeErr(err))
	}
	if err := unix.Flock(int(lock.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		log.Fatalf("another timelock instance holds the state directory")
	}
	if v := os.Getenv("TIMELOCK_GOCRYPTFS"); v != "" {
		gocryptfsBin = v
	}
	e, err := NewEngine(dir)
	if err != nil {
		log.Fatalf("config: %s", safeErr(err))
	}
	secret := readSecret()
	allowed := map[string]bool{}
	for _, a := range strings.Split(os.Getenv("TIMELOCK_ALLOWED_EMAILS"), ",") {
		if a = strings.ToLower(strings.TrimSpace(a)); a != "" {
			allowed[a] = true
		}
	}
	log.Printf("timelock %s starting (swap limit %s, %d vault(s), test mode %v)", version, SwapStatus(), len(e.cfg.Entries), e.test)
	e.Boot()
	log.Printf("phase %s", e.Status().Phase)
	api := &API{e: e, secret: secret, allowed: allowed, nonces: map[string]time.Time{}}
	if err := api.serveCtl(filepath.Join(dir, "ctl.sock")); err != nil {
		log.Fatalf("ctl socket: %s", safeErr(err))
	}
	go func() {
		for {
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			e.RefreshDrand(ctx)
			cancel()
			time.Sleep(60 * time.Second)
		}
	}()
	addr := os.Getenv("TIMELOCK_LISTEN")
	if addr == "" {
		addr = ":8080"
	}
	srv := &http.Server{Addr: addr, Handler: api.Handler(), ReadHeaderTimeout: 10 * time.Second}
	go func() {
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatalf("listen: %v", err)
		}
	}()
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGTERM, syscall.SIGINT)
	<-sig
	// A drain or pod delete: lock before going.
	e.shuttingDown.Store(true)
	log.Printf("stopping: locking first")
	// A running migration stops first (its partial copy dropped, the source kept,
	// no halt), so the next start resumes it by itself.
	e.mu.Lock()
	m := e.mig
	e.mu.Unlock()
	if m != nil {
		m.cancel()
		select {
		case <-m.done:
		case <-time.After(20 * time.Second):
			log.Printf("migration did not stop in time")
		}
	}
	e.mu.Lock()
	if e.phase == PhaseOpen {
		_ = e.endLocked("shutdown")
	} else {
		_ = e.killMountsLocked()
	}
	e.mu.Unlock()
	_ = srv.Close()
}

func readSecret() []byte {
	f := os.Getenv("TIMELOCK_SIGNING_SECRET_FILE")
	if f == "" {
		return nil
	}
	data, err := os.ReadFile(f)
	if err != nil {
		log.Printf("signing secret not readable; the API will refuse every request")
		return nil
	}
	return bytes.TrimSpace(data)
}

func ctl(cmd string) int {
	sock := filepath.Join(stateDir(), "ctl.sock")
	client := &http.Client{
		Timeout: 5 * time.Minute,
		Transport: &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, "unix", sock)
		}},
	}
	method, path := "POST", ""
	var body io.Reader
	switch cmd {
	case "status", "events":
		method, path = "GET", "/"+cmd
	case "setup", "finish-setup", "start", "end", "migrate-stop", "migrate-pause", "migrate-resume":
		path = "/" + cmd
	case "migrate-in":
		path = "/migrate/in"
	case "migrate-out":
		path = "/migrate/out"
	case "settings":
		if len(os.Args) < 5 {
			fmt.Fprintln(os.Stderr, "usage: timelock ctl settings <period seconds> <session seconds>")
			return 2
		}
		b, _ := json.Marshal(map[string]any{"period_s": atoi(os.Args[3]), "session_s": atoi(os.Args[4])})
		path, body = "/settings", bytes.NewReader(b)
	default:
		usage()
	}
	req, _ := http.NewRequest(method, "http://timelock"+path, body)
	resp, err := client.Do(req)
	if err != nil {
		fmt.Fprintln(os.Stderr, "service not reachable on its socket")
		return 1
	}
	defer resp.Body.Close()
	out, _ := io.ReadAll(resp.Body)
	var pretty bytes.Buffer
	if json.Indent(&pretty, out, "", "  ") == nil {
		out = pretty.Bytes()
	}
	fmt.Println(string(out))
	if resp.StatusCode != 200 {
		return 1
	}
	return 0
}

func atoi(s string) int64 {
	var v int64
	fmt.Sscan(s, &v)
	return v
}
