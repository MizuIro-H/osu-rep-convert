package osu

import (
	"github.com/wieku/danser-go/app/beatmap"
	"github.com/wieku/danser-go/framework/math/mutils"
	"math"
)

type scoreV1Processor struct {
	limitReplayScore bool
	score            int64
	combo            int64
	modMultiplier    float64
	scoreMultiplier  float64

	rawScore int64
	maxHits  int64

	accuracy float64
}

func newScoreV1Processor() *scoreV1Processor {
	return &scoreV1Processor{}
}

func (s *scoreV1Processor) Init(beatMap *beatmap.BeatMap, player *difficultyPlayer) {
	s.limitReplayScore = player.cursor.OfflineScoring
	s.rawScore = 0
	s.maxHits = 0
	s.accuracy = 1

	s.modMultiplier = player.diff.GetScoreMultiplier()

	pauses := int64(0)
	for _, p := range beatMap.Pauses {
		pauses += int64(p.GetEndTime() - p.GetStartTime())
	}

	drainTime := float32((int64(beatMap.HitObjects[len(beatMap.HitObjects)-1].GetEndTime()) - int64(beatMap.HitObjects[0].GetStartTime()) - pauses) / 1000)

	// HACK: we need to cast to float32 then to float64 to lose some precision but calculate them again as float64s to have matching results with osu!stable
	s.scoreMultiplier = math.RoundToEven((float64(float32(beatMap.Diff.GetHP())) + float64(float32(beatMap.Diff.GetOD())) + float64(float32(beatMap.Diff.GetCS())) + float64(mutils.Clamp(float32(len(beatMap.HitObjects))/drainTime*8, 0, 16))) / 38 * 5)
}

func (s *scoreV1Processor) AddResult(result JudgementResult) {
	combo := max(s.combo-1, 0)

	if result.HitResult != SliderMiss && result.HitResult != Miss {
		increase := result.HitResult.ScoreValue()

		bonus := 0.0
		if result.HitResult&RawHits == 0 {
			// Keep Stable's per-event multiplier precision and truncation.
			bonus = float64(increase) * float64(combo) * s.scoreMultiplier * s.modMultiplier / 25.0
		}
		if s.limitReplayScore {
			s.addReplayPoints(increase, bonus)
		} else {
			s.score += increase + int64(bonus)
		}
	}

	if result.ComboResult == Reset || result.HitResult == Miss {
		s.combo = 0
	} else if result.ComboResult == Increase {
		s.combo++
	}

	if r := result.HitResult & BaseHitsM; r > 0 {
		s.rawScore += r.ScoreValue()
		s.maxHits++
	}

	acc := 1.0
	if s.maxHits > 0 {
		acc = float64(s.rawScore) / float64(s.maxHits*300)
	}

	s.accuracy = acc
}

func (s *scoreV1Processor) ModifyResult(result HitResult, _ HitObject) HitResult {
	return result
}

func (s *scoreV1Processor) GetScore() int64 {
	return s.score
}

func (s *scoreV1Processor) GetCombo() int64 {
	return s.combo
}

func (s *scoreV1Processor) GetAccuracy() float64 {
	return s.accuracy
}

// A Stable .osr stores the score in a signed 32-bit field. Work in int64,
// including the remaining capacity. All bounds converted to double here are
// integers at most 2^31 and are exactly representable. Compare before casting
// the fractional event bonus, then accumulate only in integers. An exceeded
// limit is sticky even if more judgements arrive in the same simulation tick.
func (s *scoreV1Processor) addReplayPoints(base int64, bonus float64) {
	if s.score < 0 || s.score > math.MaxInt32 {
		return
	}
	if base < 0 || math.IsNaN(bonus) || bonus < 0 {
		s.score = -1 // invalid scoring inputs, never serialised
		return
	}
	space := int64(math.MaxInt32) - s.score
	if base > space || bonus >= float64(space-base+1) {
		s.score = int64(math.MaxInt32) + 1 // unrepresentable, never serialised
		return
	}
	s.score += base + int64(bonus)
}
