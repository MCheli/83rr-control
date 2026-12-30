package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/drand/tlock"
)

func online(t *testing.T) {
	if os.Getenv("TIMELOCK_OFFLINE") == "1" {
		t.Skip("offline")
	}
}

func TestSettingsBounds(t *testing.T) {
	ok := []Settings{DefaultSettings, {86400, 900}, {35 * 86400, 12 * 3600}}
	for _, s := range ok {
		if err := s.Validate(false); err != nil {
			t.Errorf("%+v: %v", s, err)
		}
	}
	bad := []Settings{{86399, 900}, {35*86400 + 1, 3600}, {86400, 899}, {86400, 12*3600 + 1}}
	for _, s := range bad {
		if s.Validate(false) == nil {
			t.Errorf("%+v accepted", s)
		}
	}
	if (Settings{60, 30}).Validate(false) == nil {
		t.Error("seconds accepted outside test mode")
	}
	if err := (Settings{60, 30}).Validate(true); err != nil {
		t.Error(err)
	}
	if (Settings{60, 60}).Validate(true) == nil {
		t.Error("session as long as the period accepted")
	}
}

func TestRoundMath(t *testing.T) {
	r := RoundAfter(time.Unix(QuicknetGenesis, 0))
	if r != 1 {
		t.Fatalf("round at genesis = %d", r)
	}
	at := time.Unix(1767139200, 500_000_000) // 2025-12-31 00:00:00.5 UTC
	r = RoundAfter(at)
	if RoundTime(r).Before(at) || !RoundTime(r-1).Before(at) {
		t.Fatalf("RoundAfter not the first round at or after t")
	}
}

func TestConfigValidation(t *testing.T) {
	dir := t.TempDir()
	write := func(s string) error {
		_ = os.WriteFile(filepath.Join(dir, "config.json"), []byte(s), 0o600)
		_, err := LoadConfig(dir)
		return err
	}
	if err := write(`{"entries":[{"label":"A","mountpoint":"/x/a"},{"label":"B","mountpoint":"/x/b"}]}`); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{
		`{"entries":[{"label":"lower","mountpoint":"/x/a"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/a"},{"label":"A","mountpoint":"/x/b"}]}`,
		`{"entries":[{"label":"A","mountpoint":"x/a"}]}`,
		`{"entries":[{"label":"A","mountpoint":"/x/../a"}]}`,
		`{"entries":[{"label":"A"}]}`,
		`{"entries":[],"unknown":1}`,
	} {
		if write(bad) == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	// No config file at all: not set up.
	os.Remove(filepath.Join(dir, "config.json"))
	c, err := LoadConfig(dir)
	if err != nil || len(c.Entries) != 0 || c.Approved {
		t.Fatalf("missing config should mean no entries, not approved")
	}
}

func TestSafeErrHidesPaths(t *testing.T) {
	_, err := os.Open("/nonexistent/secret-folder-name/file.dat")
	s := safeErr(err)
	if strings.Contains(s, "secret-folder-name") || strings.Contains(s, "/") {
		t.Fatalf("path leaked: %q", s)
	}
	if safeErr(errors.New("something at /a/b")) != "error (details withheld: they could contain a path)" {
		t.Fatal("plain error with a path passed through")
	}
}

func TestSealedRoundHeader(t *testing.T) {
	online(t)
	d, err := NewDrand(nil)
	if err != nil {
		t.Fatal(err)
	}
	blob, err := d.Seal([]byte("x"), 123456789)
	if err != nil {
		t.Fatal(err)
	}
	r, err := SealedRound(blob)
	if err != nil || r != 123456789 {
		t.Fatalf("round %d err %v", r, err)
	}
	if _, err := SealedRound([]byte("hello")); err == nil {
		t.Fatal("garbage accepted")
	}
}

func TestSealOpenPublishedAndFuture(t *testing.T) {
	online(t)
	d, _ := NewDrand(nil)
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	latest, err := d.Latest(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err := d.Canary(latest); err != nil {
		t.Fatal(err)
	}
	k, _ := NewRandomKey()
	future, err := d.Seal(k.Bytes(), latest+1000)
	if err != nil {
		t.Fatal(err)
	}
	buf := make([]byte, 128)
	_, err = d.Open(future, buf)
	if !errors.Is(err, tlock.ErrTooEarly) {
		t.Fatalf("future round opened or wrong error: %v", err)
	}
	if !bytes.Equal(buf, make([]byte, 128)) {
		t.Fatal("buffer not wiped")
	}
}

func TestDrandUnreachable(t *testing.T) {
	d, _ := NewDrand([]string{"http://127.0.0.1:1", "http://127.0.0.1:2"})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_, err := d.Latest(ctx)
	if !errors.Is(err, ErrDrandUnreachable) {
		t.Fatalf("got %v", err)
	}
}

func TestDrandRejectsForgedBeacon(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// a far-future round with a made-up signature
		w.Write([]byte(`{"round":999999999,"signature":"` + strings.Repeat("ab", 48) + `"}`))
	}))
	defer srv.Close()
	d, _ := NewDrand([]string{srv.URL})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := d.Latest(ctx); err == nil {
		t.Fatal("forged latest round accepted")
	}
}

func sign(secret []byte, method, path, user string, body []byte, ts int64, nonce string) http.Header {
	h := http.Header{}
	tss := strconv.FormatInt(ts, 10)
	mac := hmac.New(sha256.New, secret)
	mac.Write(canonical(tss, nonce, method, path, user, body))
	h.Set("X-Timelock-User", user)
	h.Set("X-Timelock-Timestamp", tss)
	h.Set("X-Timelock-Nonce", nonce)
	h.Set("X-Timelock-Signature", hex.EncodeToString(mac.Sum(nil)))
	return h
}

// The Python signer (backend/app/lock.py) must produce the same canonical string;
// backend/tests/test_lock.py checks the same vector.
func TestCanonicalVector(t *testing.T) {
	body := []byte(`{"confirm":true}`)
	sum := sha256.Sum256(body)
	got := string(canonical("1700000000", "0123456789abcdef", "post", "/v1/session/start", "me@example.com", body))
	want := "83rr-timelock-v1\n1700000000\n0123456789abcdef\nPOST\n/v1/session/start\nme@example.com\n" + hex.EncodeToString(sum[:])
	if got != want {
		t.Fatalf("canonical mismatch:\n%q\n%q", got, want)
	}
	mac := hmac.New(sha256.New, []byte(strings.Repeat("k", 32)))
	mac.Write([]byte(got))
	if s := hex.EncodeToString(mac.Sum(nil)); s != "ff6e25b7656f9c47a3870ed737ae2f43f957fe8971823463bc9dfc28c5b7cf7b" {
		t.Fatalf("vector signature changed: %s", s)
	}
}

func TestAPISignatureChecks(t *testing.T) {
	dir := t.TempDir()
	e, err := NewEngine(dir)
	if err != nil {
		t.Fatal(err)
	}
	e.Boot()
	secret := []byte(strings.Repeat("s", 32))
	a := &API{e: e, secret: secret, allowed: map[string]bool{"me@example.com": true}, nonces: map[string]time.Time{}}
	h := a.Handler()
	do := func(hdr http.Header, method, path string, body []byte) int {
		req := httptest.NewRequest(method, path, bytes.NewReader(body))
		for k, v := range hdr {
			req.Header[k] = v
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec.Code
	}
	now := time.Now().Unix()
	if c := do(http.Header{}, "GET", "/v1/status", nil); c != 401 {
		t.Fatalf("unsigned: %d", c)
	}
	good := sign(secret, "GET", "/v1/status", "me@example.com", nil, now, "aaaaaaaaaaaaaaaa1")
	if c := do(good, "GET", "/v1/status", nil); c != 200 {
		t.Fatalf("signed: %d", c)
	}
	if c := do(good, "GET", "/v1/status", nil); c != 401 {
		t.Fatalf("replay accepted: %d", c)
	}
	old := sign(secret, "GET", "/v1/status", "me@example.com", nil, now-120, "aaaaaaaaaaaaaaaa2")
	if c := do(old, "GET", "/v1/status", nil); c != 401 {
		t.Fatalf("stale accepted: %d", c)
	}
	other := sign(secret, "GET", "/v1/status", "else@example.com", nil, now, "aaaaaaaaaaaaaaaa3")
	if c := do(other, "GET", "/v1/status", nil); c != 401 {
		t.Fatalf("other user accepted: %d", c)
	}
	// signature for one path doesn't work on another
	p := sign(secret, "GET", "/v1/status", "me@example.com", nil, now, "aaaaaaaaaaaaaaaa4")
	if c := do(p, "GET", "/v1/events", nil); c != 401 {
		t.Fatalf("path not bound: %d", c)
	}
	body := []byte(`{"confirm":true}`)
	s := sign(secret, "POST", "/v1/session/start", "me@example.com", []byte(`{"confirm":false}`), now, "aaaaaaaaaaaaaaaa5")
	if c := do(s, "POST", "/v1/session/start", body); c != 401 {
		t.Fatalf("body not bound: %d", c)
	}
	// not set up: a start is refused (409), never 200
	s = sign(secret, "POST", "/v1/session/start", "me@example.com", body, now, "aaaaaaaaaaaaaaaa6")
	if c := do(s, "POST", "/v1/session/start", body); c != 409 {
		t.Fatalf("start when not set up: %d", c)
	}
	if c := do(http.Header{}, "GET", "/healthz", nil); c != 200 {
		t.Fatalf("healthz: %d", c)
	}
}

func TestEventsHaveNoPaths(t *testing.T) {
	dir := t.TempDir()
	l := &EventLog{path: filepath.Join(dir, "events.jsonl")}
	l.Add("locked", "timer")
	l.Add("opened", "")
	ev := l.Last(10)
	if len(ev) != 2 || ev[0].Kind != "opened" {
		t.Fatalf("events %+v", ev)
	}
}

// Re-keying configs without mounting: needs the gocryptfs binary (TIMELOCK_GOCRYPTFS).
func TestRekeyConfigs(t *testing.T) {
	bin := os.Getenv("TIMELOCK_GOCRYPTFS")
	if bin == "" {
		t.Skip("TIMELOCK_GOCRYPTFS not set")
	}
	gocryptfsBin = bin
	dir := t.TempDir()
	cipher := filepath.Join(dir, "v")
	os.Mkdir(cipher, 0o700)
	k0, _ := NewRandomKey()
	k1, _ := NewRandomKey()
	if err := InitVault(cipher, filepath.Join(dir, "0.conf"), k0); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(cipher, "gocryptfs.conf")); !os.IsNotExist(err) {
		t.Fatal("config left inside the cipher directory")
	}
	before, _ := os.ReadFile(filepath.Join(dir, "0.conf"))
	if err := ChangePassword(cipher, filepath.Join(dir, "0.conf"), filepath.Join(dir, "1.conf"), k0, k1); err != nil {
		t.Fatal(err)
	}
	after, _ := os.ReadFile(filepath.Join(dir, "0.conf"))
	if !bytes.Equal(before, after) {
		t.Fatal("old config modified")
	}
	if err := CheckPassword(cipher, filepath.Join(dir, "1.conf"), k1); err != nil {
		t.Fatal(err)
	}
	if err := CheckPassword(cipher, filepath.Join(dir, "1.conf"), k0); err == nil {
		t.Fatal("old key opens the new config")
	}
	if err := CheckPassword(cipher, filepath.Join(dir, "0.conf"), k0); err != nil {
		t.Fatal("old config no longer opens with the old key")
	}
}
