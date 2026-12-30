package main

// drand quicknet access: pinned chain, several endpoints with fallback, every
// beacon verified against the pinned public key before it is used for anything
// (the "latest round" that dates a session start too, so a lying endpoint or a
// changed host clock can't shorten a lock).

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"

	chain "github.com/drand/drand/v2/common"
	"github.com/drand/drand/v2/crypto"
	"github.com/drand/kyber"
	"github.com/drand/tlock"
)

// Pinned quicknet parameters, checked on 2026-12-30 against api.drand.sh,
// api2.drand.sh, api3.drand.sh and drand.cloudflare.com (/<hash>/info, identical).
const (
	QuicknetChainHash = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
	QuicknetPublicKey = "83cf0f2896adee7eb8b5f01fcad3912212c437e0073e911fb90022d3e760183c8c4b450b6a0a6c3ac6a5776a2d1064510d1fec758c921cc22b0e17e63aaf4bcb5ed66304de9cf809bd274ca73bab4af5a6e9c76a4bc09e76eae8991ef5ece45a"
	QuicknetScheme    = "bls-unchained-g1-rfc9380"
	QuicknetGenesis   = int64(1692803367)
	QuicknetPeriod    = 3 * time.Second
)

// DefaultEndpoints: two independent operators (the League of Entropy's drand.sh
// relays and Cloudflare's).
var DefaultEndpoints = []string{
	"https://api.drand.sh",
	"https://api2.drand.sh",
	"https://api3.drand.sh",
	"https://drand.cloudflare.com",
}

var ErrDrandUnreachable = errors.New("no drand endpoint answered with a valid beacon")
var ErrNotYetPublished = errors.New("round not published yet")

// Drand implements tlock.Network with a pinned key and verified fetches.
type Drand struct {
	endpoints []string
	client    *http.Client
	scheme    crypto.Scheme
	pub       kyber.Point

	mu         sync.Mutex
	latest     uint64 // highest verified round seen
	latestAt   time.Time
	lastErr    string
	lastOKTime time.Time
}

func NewDrand(endpoints []string) (*Drand, error) {
	sch, err := crypto.SchemeFromName(QuicknetScheme)
	if err != nil {
		return nil, err
	}
	raw, err := hex.DecodeString(QuicknetPublicKey)
	if err != nil {
		return nil, err
	}
	pub := sch.KeyGroup.Point()
	if err := pub.UnmarshalBinary(raw); err != nil {
		return nil, fmt.Errorf("pinned public key: %w", err)
	}
	if len(endpoints) == 0 {
		endpoints = DefaultEndpoints
	}
	return &Drand{
		endpoints: endpoints,
		client:    &http.Client{Timeout: 6 * time.Second},
		scheme:    *sch,
		pub:       pub,
	}, nil
}

// RoundTime is the publication time of a round (genesis + (round-1)*period).
func RoundTime(round uint64) time.Time {
	return time.Unix(chain.TimeOfRound(QuicknetPeriod, QuicknetGenesis, round), 0).UTC()
}

// RoundAfter is the first round published at or after t.
func RoundAfter(t time.Time) uint64 {
	r := chain.CurrentRound(t.Unix(), QuicknetPeriod, QuicknetGenesis)
	for RoundTime(r).Before(t) {
		r++
	}
	return r
}

type beaconJSON struct {
	Round     uint64 `json:"round"`
	Signature string `json:"signature"`
}

func (d *Drand) fetch(ctx context.Context, base, what string) (uint64, []byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet,
		strings.TrimRight(base, "/")+"/"+QuicknetChainHash+"/public/"+what, nil)
	if err != nil {
		return 0, nil, err
	}
	resp, err := d.client.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 4096))
	if err != nil {
		return 0, nil, err
	}
	if resp.StatusCode != http.StatusOK {
		return 0, nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	var b beaconJSON
	if err := json.Unmarshal(body, &b); err != nil {
		return 0, nil, err
	}
	sig, err := hex.DecodeString(b.Signature)
	if err != nil {
		return 0, nil, err
	}
	if err := d.scheme.VerifyBeacon(&chain.Beacon{Round: b.Round, Signature: sig}, d.pub); err != nil {
		return 0, nil, fmt.Errorf("beacon failed verification: %w", err)
	}
	return b.Round, sig, nil
}

func (d *Drand) note(round uint64, err error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if err != nil {
		d.lastErr = err.Error()
		return
	}
	if round > d.latest {
		d.latest = round
		d.latestAt = time.Now()
	}
	d.lastErr = ""
	d.lastOKTime = time.Now()
}

// Latest asks every endpoint for its latest beacon, verifies each and returns
// the highest verified round. One good answer is enough.
func (d *Drand) Latest(ctx context.Context) (uint64, error) {
	type res struct {
		round uint64
		err   error
	}
	ch := make(chan res, len(d.endpoints))
	for _, ep := range d.endpoints {
		go func(ep string) {
			r, _, err := d.fetch(ctx, ep, "latest")
			ch <- res{r, err}
		}(ep)
	}
	var best uint64
	var errs []string
	for range d.endpoints {
		r := <-ch
		if r.err != nil {
			errs = append(errs, r.err.Error())
			continue
		}
		if r.round > best {
			best = r.round
		}
	}
	if best == 0 {
		err := fmt.Errorf("%w (tried %d endpoints)", ErrDrandUnreachable, len(d.endpoints))
		d.note(0, err)
		return 0, err
	}
	d.note(best, nil)
	return best, nil
}

// CachedLatest is the highest verified round seen and when (for display only).
func (d *Drand) CachedLatest() (uint64, time.Time, string, time.Time) {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.latest, d.latestAt, d.lastErr, d.lastOKTime
}

// ---- tlock.Network -------------------------------------------------------

func (d *Drand) ChainHash() string { return QuicknetChainHash }

func (d *Drand) Current(t time.Time) uint64 {
	return chain.CurrentRound(t.Unix(), QuicknetPeriod, QuicknetGenesis)
}

func (d *Drand) PublicKey() kyber.Point { return d.pub }

func (d *Drand) Scheme() crypto.Scheme { return d.scheme }

func (d *Drand) SwitchChainHash(string) error {
	return errors.New("chain hash is pinned")
}

// Signature fetches a round's verified signature, endpoint by endpoint.
func (d *Drand) Signature(round uint64) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	var last error = ErrDrandUnreachable
	notYet := 0
	for _, ep := range d.endpoints {
		r, sig, err := d.fetch(ctx, ep, fmt.Sprint(round))
		if err != nil {
			if strings.Contains(err.Error(), "HTTP 425") || strings.Contains(err.Error(), "HTTP 404") {
				notYet++
			}
			last = err
			continue
		}
		if r != round {
			last = errors.New("endpoint answered a different round")
			continue
		}
		d.note(r, nil)
		return sig, nil
	}
	if notYet > 0 {
		return nil, ErrNotYetPublished
	}
	d.note(0, last)
	return nil, fmt.Errorf("%w: %v", ErrDrandUnreachable, last)
}

// ---- sealing ---------------------------------------------------------------

// Seal time-locks plain to a round. The result is an age file with one tlock stanza.
func (d *Drand) Seal(plain []byte, round uint64) ([]byte, error) {
	var out bytes.Buffer
	if err := tlock.New(d).Strict().Encrypt(&out, bytes.NewReader(plain), round); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

// Open decrypts a sealed blob into dst (a locked buffer); returns the length.
func (d *Drand) Open(sealed []byte, dst []byte) (int, error) {
	w := &fixedWriter{buf: dst}
	if err := tlock.New(d).Strict().Decrypt(w, bytes.NewReader(sealed)); err != nil {
		w.wipe()
		if errors.Is(err, tlock.ErrTooEarly) {
			return 0, tlock.ErrTooEarly
		}
		return 0, err
	}
	return w.n, nil
}

// SealedRound reads the round a blob is sealed to (from its tlock stanza).
func SealedRound(sealed []byte) (uint64, error) {
	// age header: "age-encryption.org/v1\n-> tlock <round> <chainhash>\n..."
	lines := strings.SplitN(string(sealed[:min(len(sealed), 512)]), "\n", 3)
	if len(lines) < 2 || lines[0] != "age-encryption.org/v1" {
		return 0, errors.New("not a sealed blob")
	}
	f := strings.Fields(lines[1])
	if len(f) != 4 || f[0] != "->" || f[1] != "tlock" || f[3] != QuicknetChainHash {
		return 0, errors.New("blob is not sealed to the pinned chain")
	}
	var r uint64
	if _, err := fmt.Sscan(f[2], &r); err != nil {
		return 0, err
	}
	return r, nil
}

// Canary proves the seal/open path end to end with a throwaway random value,
// sealed to a round that is already published, before a real key depends on it.
func (d *Drand) Canary(latest uint64) error {
	val := make([]byte, 32)
	if _, err := rand.Read(val); err != nil {
		return err
	}
	blob, err := d.Seal(val, latest)
	if err != nil {
		return fmt.Errorf("canary seal: %w", err)
	}
	if r, err := SealedRound(blob); err != nil || r != latest {
		return fmt.Errorf("canary blob header wrong: %v", err)
	}
	got := make([]byte, 64)
	n, err := d.Open(blob, got)
	if err != nil {
		return fmt.Errorf("canary open: %w", err)
	}
	if subtle.ConstantTimeCompare(got[:n], val) != 1 {
		return errors.New("canary opened to a different value")
	}
	return nil
}

type fixedWriter struct {
	buf []byte
	n   int
}

func (w *fixedWriter) Write(p []byte) (int, error) {
	if w.n+len(p) > len(w.buf) {
		return 0, errors.New("sealed value too large")
	}
	copy(w.buf[w.n:], p)
	w.n += len(p)
	return len(p), nil
}

func (w *fixedWriter) wipe() { wipe(w.buf); w.n = 0 }
