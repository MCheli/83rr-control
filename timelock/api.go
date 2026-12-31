package main

// HTTP API for the lock page's backend (HMAC-signed, like control-actions), a
// Prometheus /metrics and /healthz, and a root-only unix socket for the CLI.
//
// Signature: hex HMAC-SHA256(secret, "83rr-timelock-v1\n<ts>\n<nonce>\n<METHOD>\n<path>\n<user>\n<sha256 hex of body>")
// in X-Timelock-Signature, with X-Timelock-User / -Timestamp / -Nonce. 60 s skew,
// nonces single use, the user must be on the allowlist.

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

const sigVersion = "83rr-timelock-v1"
const maxSkew = 60

type API struct {
	e       *Engine
	secret  []byte
	allowed map[string]bool
	mu      sync.Mutex
	nonces  map[string]time.Time
}

func canonical(ts, nonce, method, path, user string, body []byte) []byte {
	h := sha256.Sum256(body)
	return []byte(strings.Join([]string{sigVersion, ts, nonce, strings.ToUpper(method), path, user, hex.EncodeToString(h[:])}, "\n"))
}

func (a *API) verify(r *http.Request, body []byte) (string, error) {
	if len(a.secret) < 32 {
		return "", errors.New("no signing secret configured")
	}
	user := r.Header.Get("X-Timelock-User")
	ts := r.Header.Get("X-Timelock-Timestamp")
	nonce := r.Header.Get("X-Timelock-Nonce")
	sig := r.Header.Get("X-Timelock-Signature")
	if user == "" || ts == "" || nonce == "" || sig == "" {
		return "", errors.New("unsigned request")
	}
	if len(nonce) < 16 || len(nonce) > 64 {
		return "", errors.New("bad nonce")
	}
	tv, err := strconv.ParseInt(ts, 10, 64)
	if err != nil {
		return "", errors.New("bad timestamp")
	}
	if d := time.Now().Unix() - tv; d > maxSkew || d < -maxSkew {
		return "", errors.New("timestamp outside the replay window")
	}
	mac := hmac.New(sha256.New, a.secret)
	mac.Write(canonical(ts, nonce, r.Method, r.URL.Path, user, body))
	want := hex.EncodeToString(mac.Sum(nil))
	if !hmac.Equal([]byte(want), []byte(sig)) {
		return "", errors.New("bad signature")
	}
	if !a.allowed[strings.ToLower(user)] {
		return "", errors.New("user not allowed")
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	now := time.Now()
	for n, t := range a.nonces {
		if now.Sub(t) > 2*maxSkew*time.Second {
			delete(a.nonces, n)
		}
	}
	if _, seen := a.nonces[nonce]; seen {
		return "", errors.New("replayed nonce")
	}
	a.nonces[nonce] = now
	return strings.ToLower(user), nil
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func errJSON(w http.ResponseWriter, code int, msg string) {
	writeJSON(w, code, map[string]string{"error": msg})
}

func (a *API) signed(h func(w http.ResponseWriter, r *http.Request, user string, body []byte)) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(io.LimitReader(r.Body, 16*1024))
		if err != nil {
			errJSON(w, 400, "bad body")
			return
		}
		user, err := a.verify(r, body)
		if err != nil {
			errJSON(w, 401, err.Error())
			return
		}
		h(w, r, user, body)
	}
}

func startErrCode(err error) int {
	switch {
	case errors.Is(err, ErrTooEarly):
		return 409
	case errors.Is(err, ErrBusy), errors.Is(err, ErrWrongPhase):
		return 409
	case errors.Is(err, ErrDrandUnreachable):
		return 503
	}
	return 500
}

func userMessage(err error) string {
	switch {
	case errors.Is(err, ErrDrandUnreachable):
		return "The drand time beacon can't be reached right now, so the lock can't be checked. Nothing changed; try again later."
	case errors.Is(err, ErrTooEarly):
		return "Still locked: " + safeErr(err)
	case errors.Is(err, ErrBusy):
		return "Busy with another step; try again in a moment."
	case errors.Is(err, ErrWrongPhase):
		return "Not possible in the current state."
	}
	return safeErr(err)
}

func (a *API) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) {
		s := a.e.Status()
		writeJSON(w, 200, map[string]any{"ok": s.Phase != PhaseBroken, "phase": s.Phase})
	})
	mux.HandleFunc("GET /metrics", a.metrics)
	mux.HandleFunc("GET /v1/status", a.signed(func(w http.ResponseWriter, r *http.Request, _ string, _ []byte) {
		writeJSON(w, 200, a.e.Status())
	}))
	mux.HandleFunc("GET /v1/events", a.signed(func(w http.ResponseWriter, r *http.Request, _ string, _ []byte) {
		writeJSON(w, 200, map[string]any{"events": a.e.events.Last(200)})
	}))
	mux.HandleFunc("POST /v1/session/start", a.signed(func(w http.ResponseWriter, r *http.Request, user string, body []byte) {
		var req struct {
			Confirm bool `json:"confirm"`
		}
		if json.Unmarshal(body, &req) != nil || !req.Confirm {
			errJSON(w, 400, "confirm must be true")
			return
		}
		logf("session start requested")
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Minute)
		defer cancel()
		res, err := a.e.Start(ctx)
		if err != nil {
			logf("session start refused or failed: %s", safeErr(err))
			errJSON(w, startErrCode(err), userMessage(err))
			return
		}
		writeJSON(w, 200, res)
	}))
	mux.HandleFunc("POST /v1/session/end", a.signed(func(w http.ResponseWriter, r *http.Request, user string, _ []byte) {
		if err := a.e.End("end_now"); err != nil {
			errJSON(w, startErrCode(err), userMessage(err))
			return
		}
		writeJSON(w, 200, map[string]bool{"locked": true})
	}))
	mux.HandleFunc("POST /v1/migration/pause", a.signed(func(w http.ResponseWriter, r *http.Request, _ string, _ []byte) {
		logf("migration pause requested")
		if err := a.e.PauseMigration(); err != nil {
			errJSON(w, 409, userMessage(err))
			return
		}
		writeJSON(w, 200, a.e.Status())
	}))
	mux.HandleFunc("POST /v1/migration/resume", a.signed(func(w http.ResponseWriter, r *http.Request, _ string, _ []byte) {
		logf("migration resume requested")
		if err := a.e.ResumeMigration(); err != nil {
			errJSON(w, 409, userMessage(err))
			return
		}
		writeJSON(w, 200, a.e.Status())
	}))
	mux.HandleFunc("PUT /v1/settings", a.signed(func(w http.ResponseWriter, r *http.Request, user string, body []byte) {
		var s Settings
		dec := json.NewDecoder(strings.NewReader(string(body)))
		dec.DisallowUnknownFields()
		if dec.Decode(&s) != nil {
			errJSON(w, 400, "bad settings")
			return
		}
		if err := a.e.SetSettings(s); err != nil {
			errJSON(w, 400, safeErr(err))
			return
		}
		writeJSON(w, 200, a.e.Status())
	}))
	return mux
}

func (a *API) metrics(w http.ResponseWriter, r *http.Request) {
	s := a.e.Status()
	var b strings.Builder
	fmt.Fprintln(&b, "# HELP timelock_up The time-lock service is running.")
	fmt.Fprintln(&b, "# TYPE timelock_up gauge")
	fmt.Fprintln(&b, "timelock_up 1")
	fmt.Fprintln(&b, "# HELP timelock_phase Current phase (1 for the active one).")
	fmt.Fprintln(&b, "# TYPE timelock_phase gauge")
	for _, p := range []Phase{PhaseNotSetUp, PhaseSettingUp, PhaseLocked, PhaseOpen, PhaseBroken} {
		v := 0
		if s.Phase == p {
			v = 1
		}
		fmt.Fprintf(&b, "timelock_phase{phase=%q} %d\n", p, v)
	}
	fmt.Fprintln(&b, "# HELP timelock_relock_failures_total Relocks or session starts that failed since the service started.")
	fmt.Fprintln(&b, "# TYPE timelock_relock_failures_total counter")
	fmt.Fprintf(&b, "timelock_relock_failures_total %d\n", s.RelockFailures)
	fmt.Fprintln(&b, "# HELP timelock_needs_attention 1 when the service needs a person (see the page).")
	fmt.Fprintln(&b, "# TYPE timelock_needs_attention gauge")
	na := 0
	if s.Phase == PhaseBroken {
		na = 1
	}
	fmt.Fprintf(&b, "timelock_needs_attention %d\n", na)
	fmt.Fprintln(&b, "# HELP timelock_drand_ok 1 when the last drand check succeeded.")
	fmt.Fprintln(&b, "# TYPE timelock_drand_ok gauge")
	ok := 0
	if s.Drand.OK && s.Drand.LatestRound > 0 {
		ok = 1
	}
	fmt.Fprintf(&b, "timelock_drand_ok %d\n", ok)
	fmt.Fprintln(&b, "# HELP timelock_swap_disabled 1 when this cgroup's swap limit is 0.")
	fmt.Fprintln(&b, "# TYPE timelock_swap_disabled gauge")
	sw := 0
	if s.SwapLimit == "0" {
		sw = 1
	}
	fmt.Fprintf(&b, "timelock_swap_disabled %d\n", sw)
	writeMigrationMetrics(&b, s.Migration)
	if s.OpensAt != nil {
		fmt.Fprintln(&b, "# HELP timelock_opens_at_seconds When the current lock opens (unix seconds).")
		fmt.Fprintln(&b, "# TYPE timelock_opens_at_seconds gauge")
		fmt.Fprintf(&b, "timelock_opens_at_seconds %d\n", s.OpensAt.Unix())
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	_, _ = io.WriteString(w, b.String())
}

// ---- unix socket for the CLI (root only, in the state directory) -----------

func (a *API) serveCtl(path string) error {
	_ = os.Remove(path)
	l, err := net.Listen("unix", path)
	if err != nil {
		return err
	}
	_ = os.Chmod(path, 0o600)
	mux := http.NewServeMux()
	ctx := context.Background()
	reply := func(w http.ResponseWriter, v any, err error) {
		if err != nil {
			errJSON(w, 400, userMessage(err))
			return
		}
		writeJSON(w, 200, v)
	}
	mux.HandleFunc("GET /status", func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, a.e.Status()) })
	mux.HandleFunc("GET /events", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]any{"events": a.e.events.Last(200)})
	})
	after := func(w http.ResponseWriter, err error) { reply(w, a.e.Status(), err) }
	mux.HandleFunc("POST /setup", func(w http.ResponseWriter, r *http.Request) { after(w, a.e.Setup()) })
	mux.HandleFunc("POST /finish-setup", func(w http.ResponseWriter, r *http.Request) {
		t, err := a.e.FinishSetup(ctx)
		reply(w, map[string]any{"locked_until": t}, err)
	})
	mux.HandleFunc("POST /migrate/{dir}", func(w http.ResponseWriter, r *http.Request) {
		after(w, a.e.StartMigration(r.PathValue("dir")))
	})
	mux.HandleFunc("POST /migrate-stop", func(w http.ResponseWriter, r *http.Request) { after(w, a.e.PauseMigration()) })
	mux.HandleFunc("POST /migrate-pause", func(w http.ResponseWriter, r *http.Request) { after(w, a.e.PauseMigration()) })
	mux.HandleFunc("POST /migrate-resume", func(w http.ResponseWriter, r *http.Request) { after(w, a.e.ResumeMigration()) })
	mux.HandleFunc("POST /start", func(w http.ResponseWriter, r *http.Request) {
		res, err := a.e.Start(ctx)
		reply(w, res, err)
	})
	mux.HandleFunc("POST /end", func(w http.ResponseWriter, r *http.Request) { after(w, a.e.End("end_now")) })
	mux.HandleFunc("POST /settings", func(w http.ResponseWriter, r *http.Request) {
		var s Settings
		if err := json.NewDecoder(r.Body).Decode(&s); err != nil {
			errJSON(w, 400, "bad settings")
			return
		}
		after(w, a.e.SetSettings(s))
	})
	go func() { _ = http.Serve(l, mux) }()
	return nil
}

// writeMigrationMetrics: counts, bytes, speed and state only (never a name).
func writeMigrationMetrics(b *strings.Builder, m *MigrationStatus) {
	gauge := func(name, help string, v any) {
		fmt.Fprintf(b, "# HELP %s %s\n# TYPE %s gauge\n%s %v\n", name, help, name, name, v)
	}
	state := "none"
	var files, filesT, bytes, bytesT, checks, last int64
	var speed float64
	halted := ""
	if m != nil {
		state = m.State
		if m.State == "paused" && m.PausedBy == "array_check" {
			state = "waiting_array"
		}
		files, filesT, bytes, bytesT, checks = m.FilesDone, m.FilesTotal, m.BytesDone, m.BytesTotal, m.ChecksFailed
		speed = m.SpeedNow
		halted = m.Halted
		if m.LastProgress != nil {
			last = m.LastProgress.Unix()
		}
	}
	fmt.Fprintln(b, "# HELP timelock_migration_state The migration's state (1 for the current one).")
	fmt.Fprintln(b, "# TYPE timelock_migration_state gauge")
	for _, s := range []string{"none", "running", "paused", "waiting_array", "stopped", "done"} {
		v := 0
		if s == state {
			v = 1
		}
		fmt.Fprintf(b, "timelock_migration_state{state=%q} %d\n", s, v)
	}
	fmt.Fprintln(b, "# HELP timelock_migration_halted 1 for the reason the migration stopped at a problem.")
	fmt.Fprintln(b, "# TYPE timelock_migration_halted gauge")
	for _, r := range HaltReasons {
		v := 0
		if r == halted {
			v = 1
		}
		fmt.Fprintf(b, "timelock_migration_halted{reason=%q} %d\n", r, v)
	}
	gauge("timelock_migration_files_done", "Files moved so far.", files)
	gauge("timelock_migration_files_total", "Files counted when the run started (or moved, if more).", filesT)
	gauge("timelock_migration_bytes_done", "Bytes moved so far.", bytes)
	gauge("timelock_migration_bytes_total", "Bytes counted when the run started (or moved, if more).", bytesT)
	gauge("timelock_migration_speed_bytes_per_second", "End-to-end speed (copy and check) over the last 2 minutes.", int64(speed))
	gauge("timelock_migration_checks_failed", "Copies that failed their read-back check.", checks)
	gauge("timelock_migration_last_progress_seconds", "When the migration last made progress (unix seconds, 0 if never).", last)
}
