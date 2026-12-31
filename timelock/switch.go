package main

// The per-folder switch of an in-place entry (migrate_from == mountpoint).
//
// Until its turn such a folder stays fully usable at its own path: the service
// doesn't touch it, mounts nothing there and doesn't make its path a mountpoint.
// At its turn:
//
//	1. state: switch=switching           (durable, before anything is done)
//	2. rename(path, hidden sibling)      (same filesystem: instant, no data copied)
//	3. state: switch=aside               (durable)
//	4. an empty, root-owned, mode 000, immutable mountpoint at the path
//	5. its vault mounted there
//	6. the files are moved from the hidden sibling into the vault, one by one
//
// From step 5 on, files already moved are readable (and new files writable) at
// the normal path; files not moved yet are only in the hidden sibling (readable
// there by the same users as before) until their turn comes, a few minutes to a
// few hours later. There is no union view of both (no overlay over a changing
// folder: too fragile).
//
// A crash at any point is recovered: "switching" is resolved by looking at which
// of the two names exists (see resolveSwitch), "aside" remounts at boot.

import (
	"errors"
	"io"
	"os"
	"path/filepath"
)

const (
	SwitchSwitching = "switching"
	SwitchAside     = "aside"
	SwitchRemoved   = "removed" // the empty hidden sibling was removed at the end
	asidePrefix     = ".tl-aside-"
)

func asidePath(en Entry) string {
	return filepath.Join(filepath.Dir(en.Mountpoint), asidePrefix+en.Label)
}

func setSwitch(st *StateFile, label, stage string) {
	if st.Switch == nil {
		st.Switch = map[string]string{}
	}
	if stage == "" {
		delete(st.Switch, label)
	} else {
		st.Switch[label] = stage
	}
}

// entryReady: the entry's mountpoint belongs to the service (an in-place entry
// only once it was switched; after the first lock, always).
func (e *Engine) entryReady(en Entry, st StateFile) bool {
	if !en.InPlace() {
		return true
	}
	s := st.Switch[en.Label]
	return s == SwitchAside || s == SwitchRemoved
}

func (e *Engine) readyEntries() []Entry {
	st := loadState(e.dir)
	var out []Entry
	for _, en := range e.cfg.Entries {
		if e.entryReady(en, st) {
			out = append(out, en)
		}
	}
	return out
}

type pathState struct {
	exists, isDir, empty, mounted bool
}

func lookPath(p string) (pathState, error) {
	var s pathState
	fi, err := os.Lstat(p)
	if errors.Is(err, os.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return s, err
	}
	s.exists, s.isDir = true, fi.IsDir()
	s.mounted = mountedAt(p) > 0
	if s.isDir && !s.mounted {
		f, err := os.Open(p)
		if err != nil {
			return s, err
		}
		names, err := f.Readdirnames(1)
		f.Close()
		if err != nil && !errors.Is(err, io.EOF) {
			return s, err
		}
		s.empty = len(names) == 0
	}
	return s, nil
}

// resolveSwitch decides, after a crash during "switching", whether the rename
// happened. "" (not renamed: start over), SwitchAside (renamed), or an error.
func resolveSwitch(path, aside pathState) (string, error) {
	switch {
	case !aside.exists && path.exists && path.isDir:
		return "", nil
	case aside.exists && aside.isDir && !path.exists:
		return SwitchAside, nil
	case aside.exists && aside.isDir && path.exists && path.isDir && path.empty && !path.mounted:
		// renamed, and something re-created the empty folder since: it becomes the mountpoint
		return SwitchAside, nil
	}
	return "", errors.New("switch state does not match the folders")
}

// resolveSwitchLocked settles a "switching" left by a crash (e.mu held).
func (e *Engine) resolveSwitchLocked(en Entry) error {
	ps, err1 := lookPath(en.Mountpoint)
	as, err2 := lookPath(asidePath(en))
	if err1 != nil || err2 != nil {
		return errors.New("switch: folders can't be read")
	}
	stage, err := resolveSwitch(ps, as)
	if err != nil {
		return err
	}
	if stage == SwitchAside {
		_ = fsyncDir(filepath.Dir(en.Mountpoint))
	}
	return updateState(e.dir, func(st *StateFile) { setSwitch(st, en.Label, stage) })
}

// switchFolder: at an in-place entry's turn (see the top of this file). Returns
// a halt reason or "".
func (e *Engine) switchFolder(en Entry) string {
	e.mu.Lock()
	defer e.mu.Unlock()
	st := loadState(e.dir)
	stage := st.Switch[en.Label]
	if stage == SwitchSwitching {
		if err := e.resolveSwitchLocked(en); err != nil {
			logf("switch %s: %s", en.Label, safeErr(err))
			return HaltSwitch
		}
		stage = loadState(e.dir).Switch[en.Label]
	}
	if stage == "" {
		ps, err1 := lookPath(en.Mountpoint)
		as, err2 := lookPath(asidePath(en))
		if err1 != nil || err2 != nil || !ps.exists || !ps.isDir || ps.mounted || as.exists {
			logf("switch %s: the folder is missing, is a mount, or the hidden name is taken", en.Label)
			return HaltSwitch
		}
		if err := updateState(e.dir, func(st *StateFile) { setSwitch(st, en.Label, SwitchSwitching) }); err != nil {
			return HaltStateWrite
		}
		e.step("s-intent")
		if err := os.Rename(en.Mountpoint, asidePath(en)); err != nil {
			logf("switch %s: rename failed: %s", en.Label, safeErr(err))
			_ = updateState(e.dir, func(st *StateFile) { setSwitch(st, en.Label, "") })
			return HaltSwitch
		}
		if err := fsyncDir(filepath.Dir(en.Mountpoint)); err != nil {
			return HaltSwitch
		}
		e.step("s-renamed")
		if err := updateState(e.dir, func(st *StateFile) { setSwitch(st, en.Label, SwitchAside) }); err != nil {
			return HaltStateWrite
		}
		e.step("s-recorded")
		e.events.Add("folder_switched", en.Label)
	}
	if e.mountedLocked(en.Label) {
		return ""
	}
	if err := prepareMountpoint(en.Mountpoint); err != nil {
		logf("switch %s: mountpoint: %s", en.Label, safeErr(err))
		return HaltSwitch
	}
	e.step("s-mountpoint")
	if err := e.mountEntryLocked(en); err != nil {
		logf("switch %s: mount: %s", en.Label, safeErr(err))
		return HaltNotMounted
	}
	e.step("s-mounted")
	return ""
}

func (e *Engine) vaultAlive(label string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.mountedLocked(label)
}

func (e *Engine) mountedLocked(label string) bool {
	for _, m := range e.mounts {
		if m.Label == label {
			select {
			case <-m.exited:
				return false
			default:
				return true
			}
		}
	}
	return false
}
