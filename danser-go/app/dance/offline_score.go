// SPDX-License-Identifier: GPL-3.0-only
package dance

import (
	"fmt"
	"github.com/wieku/danser-go/app/beatmap"
	"github.com/wieku/danser-go/app/beatmap/difficulty"
	"github.com/wieku/danser-go/app/graphics"
	"github.com/wieku/danser-go/app/rulesets/osu"
	"github.com/wieku/danser-go/framework/math/vector"
	"github.com/wieku/rplpa"
	"math"
	"os"
)

type OfflineResult struct {
	Score              osu.Score
	Failed             bool
	Objects, Spinners  int
	EndMisses          uint
	SpinnerBonusEvents int
	TailProbes         []osu.TailProbe
}

// Only the compressed input block reaches this process. The original score header is unavailable.
func OfflineScore(m *beatmap.BeatMap, compressed []byte, mods difficulty.Modifier, version int32) (out OfflineResult, err error) {
	const allowed = difficulty.ScoreV2 | difficulty.NoFail | difficulty.Easy | difficulty.Hidden | difficulty.HardRock | difficulty.SuddenDeath | difficulty.DoubleTime | difficulty.HalfTime | difficulty.Nightcore | difficulty.Flashlight | difficulty.SpunOut | difficulty.Perfect
	if mods & ^allowed != 0 ||
		(mods.Active(difficulty.Nightcore) && !mods.Active(difficulty.DoubleTime)) ||
		(mods.Active(difficulty.Perfect) && !mods.Active(difficulty.SuddenDeath)) ||
		(mods.Active(difficulty.Easy) && mods.Active(difficulty.HardRock)) ||
		(mods.Active(difficulty.HalfTime) && mods.Active(difficulty.DoubleTime)) ||
		(mods.Active(difficulty.NoFail) && mods.Active(difficulty.SuddenDeath)) {
		return out, fmt.Errorf("unsupported or incompatible Stable mods: %#x", mods)
	}
	if m.Mode != 0 || version < 20190510 || version >= 30000000 {
		return out, fmt.Errorf("unsupported mode or target version")
	}
	frames, err := rplpa.ParseCompressed(compressed)
	if err != nil || len(frames) < 4 {
		return out, fmt.Errorf("invalid replay frames: %v", err)
	}
	for _, f := range frames {
		if math.IsNaN(f.Time) || math.IsInf(f.Time, 0) || math.IsNaN(f.MouseX) || math.IsInf(f.MouseX, 0) || math.IsNaN(f.MouseY) || math.IsInf(f.MouseY, 0) {
			return out, fmt.Errorf("non-finite replay frame")
		}
	}
	m.Diff.SetMods(mods)
	m.Diff.ScoreVersion = version
	beatmap.ParseObjects(m, false, false)
	if len(m.HitObjects) == 0 {
		return out, fmt.Errorf("empty map")
	}
	endTime := float64(0)
	for _, o := range m.HitObjects {
		endTime = max(endTime, o.GetEndTime())
	}
	if endTime > 3600000 {
		return out, fmt.Errorf("map exceeds prototype time limit")
	}
	m.Timings.Reset()
	c := &subControl{diff: m.Diff.Clone(), newHandling: true}
	loadFrames(c, frames)
	if len(c.frames) < 2 {
		return out, fmt.Errorf("insufficient input frames")
	}
	// loadFrames has removed the seed. Times are deltas on the beatmap clock,
	// including for speed mods. Never rescale the recorded input.
	lastInput := 0.0
	for _, frame := range c.frames {
		lastInput += frame.Time
	}
	// IsReplayFrame is set by processStable. Leaving IsReplay false enables the normal HP failure callback.
	cursor := &graphics.Cursor{OfflineScoring: true, Name: "offline"}
	first := c.frames[0]
	cursor.SetPos(vector.NewVec2d(first.MouseX, first.MouseY).Copy32())
	c.replayTime = first.Time
	c.frames = c.frames[1:]
	ctr := &ReplayController{bMap: m, cursors: []*graphics.Cursor{cursor}, controllers: []*subControl{c}, replays: []RpData{{ModsV: mods}}}
	ctr.ruleset = osu.NewOsuRuleset(m, ctr.cursors, []*difficulty.Difficulty{c.diff})
	ctr.ruleset.SetFailListener(func(*graphics.Cursor) { out.Failed = true })
	v1 := !mods.Active(difficulty.ScoreV2)
	probe := !v1 && os.Getenv("SV2_PROBE_MISSED_TAIL") == "1"
	var events []osu.JudgementResult
	resolvedOnInput := 0
	var replayClock int64
	ctr.ruleset.SetListener(func(_ *graphics.Cursor, j osu.JudgementResult, _ osu.Score) {
		if j.HitResult&osu.BaseHitsM != 0 && float64(replayClock) <= lastInput && float64(j.Time) <= lastInput {
			resolvedOnInput++
		}
		if probe {
			events = append(events, j)
		}
		if j.HitResult&osu.SpinnerBonus != 0 {
			out.SpinnerBonusEvents++
		}
	})
	start := min(int64(-200), int64(m.HitObjects[0].GetStartTime()-m.Diff.Preempt)-2)
	for t := start; t <= int64(endTime)+1000; t++ {
		replayClock = t
		m.Timings.Update(float64(t))
		ctr.processStable(0, c, float64(t))
		ctr.ruleset.Update(t)
		if v1 {
			score := ctr.ruleset.GetScore(cursor).Score
			if score > math.MaxInt32 {
				return out, fmt.Errorf("V1_SCORE_OVERFLOW")
			}
			if score < 0 {
				return out, fmt.Errorf("invalid negative or non-finite V1 score component")
			}
		}
	}
	if probe {
		out.TailProbes = ctr.ruleset.OfflineTailProbes(cursor, events)
	}
	out.Score = ctr.ruleset.GetScore(cursor)
	out.Objects = len(m.HitObjects)
	out.Spinners = m.Spinners
	out.EndMisses = out.Score.MaxSliderEnd - out.Score.SliderEnd
	total := out.Score.Count300 + out.Score.Count100 + out.Score.Count50 + out.Score.CountMiss
	if lastInput < math.Floor(endTime) && resolvedOnInput != out.Objects {
		return out, fmt.Errorf("input ended at %.0f ms before the map was settled (%d/%d objects)", lastInput, resolvedOnInput, out.Objects)
	}
	if int(total) != out.Objects {
		return out, fmt.Errorf("incomplete replay: %d of %d judgements", total, out.Objects)
	}
	return out, nil
}
