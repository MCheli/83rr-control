package main

// Speed and time remaining for the migration page.
//
// "Work" counts file bytes moved end to end: a file of size s adds s/2 while it
// is copied and s/2 while its copy is read back and checked, so work per second
// is the real end-to-end speed (copy and check). Only running time counts
// ("active" seconds): pauses, array checks and waits for files in use don't.
// Samples (active seconds, work) are kept for a bit more than 6 active hours.

import (
	"math"
	"sort"
	"time"
)

type Sample struct {
	Active float64 `json:"a"` // active seconds since the run started
	Work   float64 `json:"w"` // work done (bytes) since the run started
}

const sampleEvery = 30 * time.Second
const keepActive = 6*3600 + 1800

// addSample appends one sample and drops those older than keepActive.
func addSample(ss []Sample, s Sample) []Sample {
	if n := len(ss); n > 0 && s.Active-ss[n-1].Active < 1 {
		ss[n-1] = s
		return ss
	}
	ss = append(ss, s)
	cut := 0
	for cut < len(ss)-1 && s.Active-ss[cut].Active > keepActive {
		cut++
	}
	return append([]Sample(nil), ss[cut:]...)
}

// workAt interpolates the work done at active time a.
func workAt(ss []Sample, a float64) (float64, bool) {
	if len(ss) == 0 || a < ss[0].Active {
		return 0, false
	}
	i := sort.Search(len(ss), func(i int) bool { return ss[i].Active >= a })
	if i == len(ss) {
		return ss[len(ss)-1].Work, true
	}
	if i == 0 || ss[i].Active == a {
		return ss[i].Work, true
	}
	p, q := ss[i-1], ss[i]
	f := (a - p.Active) / (q.Active - p.Active)
	return p.Work + f*(q.Work-p.Work), true
}

// speedOver: work per active second over the last `window` active seconds
// (or over what is there if at least minSpan seconds). 0, false if too little.
func speedOver(ss []Sample, now Sample, window, minSpan float64) (float64, bool) {
	all := append(append([]Sample(nil), ss...), now)
	if len(all) < 2 {
		return 0, false
	}
	from := now.Active - window
	if from < all[0].Active {
		from = all[0].Active
	}
	span := now.Active - from
	if span < minSpan {
		return 0, false
	}
	w, ok := workAt(all, from)
	if !ok {
		return 0, false
	}
	return (now.Work - w) / span, true
}

type Estimate struct {
	SpeedNow    float64    `json:"speed_now_bps"`
	Speed1h     float64    `json:"speed_1h_bps"`
	Speed6h     float64    `json:"speed_6h_bps"`
	Estimating  bool       `json:"estimating"` // too early or too unsteady for a time remaining
	LowSeconds  int64      `json:"eta_low_s,omitempty"`
	HighSeconds int64      `json:"eta_high_s,omitempty"`
	FinishAt    *time.Time `json:"finish_at,omitempty"`
}

// estimate: speeds and a time-remaining range for `remaining` bytes of work.
// The range comes from the spread of recent bucket speeds (1-hour buckets once
// 3 active hours exist, 10-minute buckets before; the last 6 of them); it is
// "estimating" for the first 30 active minutes or when the fastest bucket is
// more than 4 times the slowest.
func estimate(ss []Sample, now Sample, remaining float64, wall time.Time) Estimate {
	var e Estimate
	e.SpeedNow, _ = speedOver(ss, now, 120, 20)
	e.Speed1h, _ = speedOver(ss, now, 3600, 60)
	e.Speed6h, _ = speedOver(ss, now, 6*3600, 60)
	e.Estimating = true
	if remaining <= 0 {
		e.Estimating = false
		return e
	}
	all := append(append([]Sample(nil), ss...), now)
	if len(all) < 2 || now.Active-all[0].Active < 1800 {
		return e
	}
	bucket := 600.0
	if now.Active-all[0].Active >= 3*3600 {
		bucket = 3600
	}
	var speeds []float64
	for end := now.Active; end-bucket >= all[0].Active && len(speeds) < 6; end -= bucket {
		w1, ok1 := workAt(all, end-bucket)
		w2, ok2 := workAt(all, end)
		if !ok1 || !ok2 {
			break
		}
		speeds = append(speeds, (w2-w1)/bucket)
	}
	if len(speeds) < 3 {
		return e
	}
	sort.Float64s(speeds)
	lo, hi := speeds[0], speeds[len(speeds)-1]
	if lo <= 0 || hi/lo > 4 {
		return e
	}
	mid, ok := speedOver(ss, now, bucket*float64(len(speeds)), 60)
	if !ok || mid <= 0 {
		return e
	}
	e.Estimating = false
	e.LowSeconds = int64(math.Ceil(remaining / hi))
	e.HighSeconds = int64(math.Ceil(remaining / lo))
	t := wall.Add(time.Duration(remaining/mid) * time.Second).UTC().Truncate(time.Minute)
	e.FinishAt = &t
	return e
}
