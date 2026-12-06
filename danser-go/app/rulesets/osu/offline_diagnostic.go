// SPDX-License-Identifier: GPL-3.0-only
package osu

import "github.com/wieku/danser-go/app/graphics"

type TailProbe struct {
	ObjectOneBased, Time, Score, MaxCombo, NominalTailMS int64
}

// Diagnostic only: calculate the score effect of recovering one missed tail on
// an otherwise fully followed slider with a 300 head. Never modify the real score.
func (set *OsuRuleSet) OfflineTailProbes(cursor *graphics.Cursor, events []JudgementResult) []TailProbe {
	player := set.cursors[cursor].player
	var probes []TailProbe
	for _, e := range events {
		if e.HitResult&SliderMiss == 0 || e.MaxResult != SliderEnd {
			continue
		}
		slider, ok := e.object.(*Slider)
		if !ok || slider.GetStartResult(player) != Hit300 {
			continue
		}
		if slider.state[player].missed != 1 {
			continue
		}
		proc := newScoreV2Processor()
		proc.Init(set.beatMap, player)
		var peak int64
		for _, j := range events {
			if j.HitResult == PositionalMiss || j.HitResult == Ignore {
				continue
			}
			j.HitResult &^= Additions
			if j.Number == e.Number {
				if j.MaxResult == SliderEnd && j.HitResult == SliderMiss {
					j.HitResult = SliderEnd
					j.ComboResult = Increase
				} else if j.HitResult == Hit100 || j.HitResult == Hit50 {
					j.HitResult = Hit300
				}
			}
			proc.AddResult(j)
			peak = max(peak, proc.GetCombo())
		}
		probes = append(probes, TailProbe{e.Number + 1, e.Time, proc.GetScore(), peak, slider.state[player].points[len(slider.state[player].points)-1].time})
	}
	return probes
}
