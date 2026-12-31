package main

// Optional recovery key. If drand ever stopped for good while the folders are
// locked, the sealed key could never be opened. While setting up (and only
// then), the page can show both vaults' gocryptfs master keys once, as one
// printable block, until "I wrote it down" is pressed; after the first lock it
// can't be shown again (the setup key that reveals it is destroyed). The block
// is never logged, stored or put in an event. `timelock ctl recover` opens the
// vaults with a typed block, without drand.
//
// Trade-off: the master keys never change, so a written-down block opens the
// folders at any time. That is the point of a recovery key; it is optional and
// the first lock works without it.

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"
)

const recoveryHeader = "TIMELOCK RECOVERY KEY v1"

func groupHex(h string) string {
	var parts []string
	for i := 0; i < len(h); i += 8 {
		parts = append(parts, h[i:min(i+8, len(h))])
	}
	return strings.Join(parts, " ")
}

func recoveryCheck(keys map[string]string) string {
	labels := make([]string, 0, len(keys))
	for l := range keys {
		labels = append(labels, l)
	}
	sort.Strings(labels)
	h := sha256.New()
	for _, l := range labels {
		h.Write([]byte(l + ":" + keys[l] + "\n"))
	}
	return hex.EncodeToString(h.Sum(nil))[:8]
}

// formatRecovery builds the printable block.
func formatRecovery(keys map[string]string) string {
	labels := make([]string, 0, len(keys))
	for l := range keys {
		labels = append(labels, l)
	}
	sort.Strings(labels)
	var b strings.Builder
	b.WriteString(recoveryHeader + "\n")
	for _, l := range labels {
		fmt.Fprintf(&b, "%s: %s\n", l, groupHex(keys[l]))
	}
	fmt.Fprintf(&b, "CHECK: %s\n", recoveryCheck(keys))
	return b.String()
}

// parseRecovery reads a typed block: spaces, dashes and case don't matter; the
// CHECK line catches typos.
func parseRecovery(text string) (map[string]string, error) {
	keys := map[string]string{}
	check := ""
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		norm := strings.NewReplacer(" ", "", "-", "").Replace(strings.ToUpper(line))
		if line == "" || norm == strings.ToUpper(strings.ReplaceAll(recoveryHeader, " ", "")) {
			continue
		}
		k, v, ok := strings.Cut(line, ":")
		if !ok {
			return nil, errors.New("a line is not \"LABEL: key\"")
		}
		k = strings.ToUpper(strings.TrimSpace(k))
		v = strings.ToLower(strings.NewReplacer(" ", "", "-", "", "\t", "").Replace(v))
		if k == "CHECK" {
			check = v
			continue
		}
		if !labelRe.MatchString(k) || len(v) != 64 {
			return nil, errors.New("each key line needs a one-letter label and 64 hex characters")
		}
		if _, err := hex.DecodeString(v); err != nil {
			return nil, errors.New("a key is not hex")
		}
		keys[k] = v
	}
	if len(keys) == 0 {
		return nil, errors.New("no key lines")
	}
	if check != recoveryCheck(keys) {
		return nil, errors.New("CHECK does not match: a key was typed wrong")
	}
	return keys, nil
}

// RevealRecovery returns the block (setting up only, until confirmed).
func (e *Engine) RevealRecovery() (string, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.phase != PhaseSettingUp {
		return "", errors.New("the recovery key can only be shown while setting up, before the first lock")
	}
	st := loadState(e.dir)
	if st.RecoveryConfirmed {
		return "", errors.New("the recovery key was already shown and confirmed; it can't be shown again")
	}
	gdir, meta, err := e.readCurrent()
	if err != nil || !meta.Setup {
		return "", errors.New("not in setup")
	}
	k, err := e.readSetupKey()
	if err != nil {
		return "", err
	}
	defer k.Destroy()
	keys := map[string]string{}
	defer func() {
		for l := range keys {
			keys[l] = ""
		}
	}()
	for _, en := range e.cfg.Entries {
		conf, _, err := genFile(gdir, meta, en.Label+".conf")
		if err != nil {
			return "", err
		}
		mk, err := DumpMasterKey(conf, k)
		if err != nil {
			return "", fmt.Errorf("vault %s: %w", en.Label, err)
		}
		keys[en.Label] = string(mk)
		wipe(mk)
	}
	e.events.Add("recovery_key_shown", "")
	return formatRecovery(keys), nil
}

func (e *Engine) ConfirmRecovery() error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.phase != PhaseSettingUp {
		return ErrWrongPhase
	}
	st := loadState(e.dir)
	st.RecoveryConfirmed = true
	if err := saveState(e.dir, st); err != nil {
		return err
	}
	e.events.Add("recovery_key_confirmed", "")
	return nil
}

// Recover opens the vaults with a recovery block, no drand needed, for one
// session of the configured length (the sealed key and its lock stay as they are).
func (e *Engine) Recover(block string) (*StartResult, error) {
	keys, err := parseRecovery(block)
	if err != nil {
		return nil, err
	}
	defer func() {
		for l := range keys {
			keys[l] = ""
		}
	}()
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.phase != PhaseLocked && e.phase != PhaseBroken {
		return nil, ErrWrongPhase
	}
	gdir, meta, err := e.readCurrent()
	if err != nil {
		return nil, err
	}
	var ms []*Mount
	for _, en := range e.cfg.Entries {
		mk, ok := keys[en.Label]
		if !ok {
			err = fmt.Errorf("no key for vault %s", en.Label)
		}
		var conf string
		if err == nil {
			conf, _, err = genFile(gdir, meta, en.Label+".conf")
		}
		var m *Mount
		if err == nil {
			if err = prepareMountpoint(en.Mountpoint); err == nil {
				m, err = MountWithMasterKey(en.Label, e.p("vaults", en.Label), conf, en.Mountpoint, []byte(mk))
			}
		}
		if err != nil {
			for _, x := range ms {
				_ = x.Kill()
			}
			e.events.Add("recovery_failed", "")
			return nil, fmt.Errorf("vault %s: %w", en.Label, err)
		}
		ms = append(ms, m)
	}
	e.mounts = ms
	for _, m := range ms {
		go e.watch(m)
	}
	st := loadState(e.dir)
	dur := time.Duration(st.Settings.SessionSeconds) * time.Second
	e.phase = PhaseOpen
	e.sessionEnd = time.Now().Add(dur)
	e.sessionEndW = e.now().Add(dur)
	e.endTimer = time.AfterFunc(dur, func() {
		e.mu.Lock()
		defer e.mu.Unlock()
		if e.phase == PhaseOpen {
			e.endLocked("timer")
		}
	})
	e.events.Add("opened", "recovery_key")
	res := &StartResult{EndsAt: e.sessionEndW}
	if meta.UnlockRound > 0 {
		res.LockedUntil = RoundTime(meta.UnlockRound)
	}
	return res, nil
}
