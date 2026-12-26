# SPDX-License-Identifier: GPL-3.0-only
"""Integration tests for the C11 stable-engine offline simulator."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from osu_rep_convert.mod_policy import EZ, HD, NF, SD, SO, V2
from osu_rep_convert.osr import DEFAULT_STABLE_VERSION, Replay, encode_stable_bytes, lzma_compress_for_osu
from osu_rep_convert.stable_engine import convert_to_stable, simulate


def _make_osu(
    hit_objects: list[str],
    *,
    fmt_version: int = 14,
    hp: float = 5.0,
    cs: float = 4.0,
    od: float = 5.0,
    ar: float = 5.0,
    slider_mult: float = 1.4,
    slider_tick_rate: float = 1.0,
    beat_length: float = 500.0,
    stack_leniency: float = 0.7,
) -> bytes:
    lines = [
        f'osu file format v{fmt_version}',
        '',
        '[General]',
        'AudioFilename: audio.mp3',
        f'StackLeniency: {stack_leniency}',
        'Mode: 0',
        '',
        '[Difficulty]',
        f'HPDrainRate:{hp}',
        f'CircleSize:{cs}',
        f'OverallDifficulty:{od}',
        f'ApproachRate:{ar}',
        f'SliderMultiplier:{slider_mult}',
        f'SliderTickRate:{slider_tick_rate}',
        '',
        '[TimingPoints]',
        f'0,{beat_length},4,1,0,100,1,0',
        '',
        '[HitObjects]',
        *hit_objects,
        '',
    ]
    return '\n'.join(lines).encode('utf-8')


def _encode_frames(points: list[tuple[int, float, float, int]]) -> bytes:
    """Encode absolute (time_ms, x, y, keys) tuples into osu! delta replay text."""
    parts: list[str] = []
    prev_t = 0
    for t, x, y, keys in points:
        parts.append(f'{t - prev_t}|{x:.2f}|{y:.2f}|{keys}')
        prev_t = t
    parts.append('-12345|0|0|0')
    return ','.join(parts).encode('ascii')


def _replay_for_frames(md5_hex: str, frames_raw: bytes, mods: int = 0, version: int = DEFAULT_STABLE_VERSION) -> Replay:
    raw = encode_stable_bytes(
        mode=0,
        version=version,
        beatmap_hash=md5_hex,
        username='Tester',
        stats=(0, 0, 0, 0, 0, 0, 0, 0, 0),
        mods=mods,
        hp='',
        timestamp=638700000000000000,
        frames=lzma_compress_for_osu(frames_raw),
    )
    return Replay.from_bytes(raw)


def _spin_frames(start_t: int, end_t: int, step_ms: int = 16, angle_step: float = 1.2) -> list[tuple[int, float, float, int]]:
    pts: list[tuple[int, float, float, int]] = [(0, 256.0, 192.0, 0)]
    cx, cy, r = 256.0, 192.0, 80.0
    t = start_t
    ang = 0.0
    while t <= end_t:
        pts.append((t, cx + r * math.cos(ang), cy + r * math.sin(ang), 4))
        t += step_ms
        ang += angle_step
    pts.append((end_t + 100, cx, cy, 0))
    return pts


class TestStableEngine(unittest.TestCase):
    def _run_sim(
        self,
        osu_bytes: bytes,
        points: list[tuple[int, float, float, int]],
        mods: int = 0,
        version: int = DEFAULT_STABLE_VERSION,
    ):
        md5 = hashlib.md5(osu_bytes).hexdigest()
        rep = _replay_for_frames(md5, _encode_frames(points), mods=mods, version=version)
        with TemporaryDirectory() as tmp:
            map_path = Path(tmp) / 'test.osu'
            map_path.write_bytes(osu_bytes)
            return simulate(rep, map_path, mods, version)

    def test_circles_judgements_geki_katu_and_notelock(self) -> None:
        # OD 5: hw300 = 49, hw100 = 99, hw50 = 149
        osu = _make_osu(
            [
                '256,192,1000,5,0,0:0:0:0:',  # new combo, hit 300
                '256,192,1500,1,0,0:0:0:0:',  # hit 100 (+70ms)
                '256,192,2000,5,0,0:0:0:0:',  # new combo, hit 50 (+120ms)
                '256,192,2500,1,0,0:0:0:0:',  # missed
            ],
            od=5.0,
            hp=2.0,
        )
        frames = [
            (0, 256, 192, 0),
            (1000, 256, 192, 4),
            (1020, 256, 192, 0),
            (1570, 256, 192, 4),
            (1590, 256, 192, 0),
            (2120, 256, 192, 4),
            (2140, 256, 192, 0),
            (2800, 256, 192, 0),
        ]
        res = self._run_sim(osu, frames, mods=0)
        n300, n100, n50, geki, katu, miss, score, combo, perfect = res.stats
        self.assertFalse(res.failed)
        self.assertEqual((n300, n100, n50, miss), (1, 1, 1, 1))
        self.assertEqual((geki, katu), (0, 1))  # combo 1 had 300 + 100 -> katu
        self.assertEqual(combo, 3)
        self.assertEqual(perfect, 0)
        self.assertGreater(score, 0)

        # Note-lock: clicking circle 2 while circle 1 is unhit and earlier than circle 2
        lock_osu = _make_osu(
            [
                '100,192,1000,5,0,0:0:0:0:',
                '400,192,1200,1,0,0:0:0:0:',
            ],
            od=0.0,
            hp=0.0,
        )
        lock_frames = [
            (0, 400, 192, 0),
            (1100, 400, 192, 4),  # blocked by unhit circle 1 (end_time+3 < 1200)
            (1120, 400, 192, 0),
            (1600, 400, 192, 0),
        ]
        lock_res = self._run_sim(lock_osu, lock_frames, mods=NF)
        self.assertEqual(lock_res.stats[5], 2)  # both missed due to note-lock

    def test_stacking_v14_vs_v5(self) -> None:
        # CS 4 -> radius = 36.48, stack_offset = 3.648.
        # For a 2-repeat slider L|240:100 starting at (100,100), end_pos == (100,100)
        # while far-end pos2 == (240,100). A circle at (240,100) is left unstacked on v14
        # (checks end_pos) but stacked down-right (+3.648, +3.648) on v5 (checks pos2).
        objs = [
            '100,100,1000,6,0,L|240:100,2,140',
            '240,100,2050,1,0,0:0:0:0:',
        ]
        osu_v14 = _make_osu(objs, fmt_version=14, cs=4.0, hp=0.0)
        osu_v5 = _make_osu(objs, fmt_version=5, cs=4.0, hp=0.0)
        # Click at (240 - 35.0, 100) = (205.0, 100):
        # dist to unstacked (240, 100) = 35.0 <= 36.48 (HIT on v14),
        # dist to v5-shifted (243.648, 103.648) = 38.82 > 36.48 (MISS on v5).
        frames: list[tuple[int, float, float, int]] = [(0, 100, 100, 0)]
        frames.extend((t, 100, 100, 0) for t in range(100, 2040, 25))
        frames.extend([(2050, 205.0, 100.0, 4), (2070, 205.0, 100.0, 0), (2400, 205.0, 100.0, 0)])
        r14 = self._run_sim(osu_v14, frames, mods=NF)
        r5 = self._run_sim(osu_v5, frames, mods=NF)
        self.assertEqual(r14.stats[0], 1)  # circle hit on v14
        self.assertEqual(r5.stats[0], 0)   # circle missed on v5

    def test_sliders_all_curve_types_and_tail_leniency(self) -> None:
        # Linear with 2 repeats (end_time = 2000), Bezier multi-segment, Perfect arc, Catmull
        osu = _make_osu(
            [
                '100,100,1000,6,0,L|240:100,2,140',
                '100,200,2500,6,0,B|170:150|170:150|240:200,1,140',
                '100,280,3500,6,0,P|170:240|240:280,1,140',
                '100,340,4500,6,0,C|170:320|240:340,1,140',
            ],
            od=5.0,
            hp=0.0,
        )
        frames: list[tuple[int, float, float, int]] = [(0, 100, 100, 0)]
        frames.extend((t, 100, 100, 0) for t in range(50, 1000, 25))
        # Follow linear slider out and back (release 30ms before end -> tests -36ms tail leniency!)
        frames.extend((t, 100.0 + 140.0 * (t - 1000) / 500.0, 100, 4) for t in range(1000, 1500, 16))
        frames.extend((t, 240.0 - 140.0 * (t - 1500) / 500.0, 100, 4) for t in range(1500, 1970, 16))
        frames.append((1975, 100, 100, 0))  # within -36ms tail window
        frames.extend((t, 100, 200, 0) for t in range(2000, 2500, 25))

        # Bezier slider head + hold at 16ms cadence
        frames.extend((t, 100.0 + 140.0 * (t - 2500) / 500.0, 185, 4) for t in range(2500, 3001, 16))
        frames.append((3016, 240, 200, 0))
        frames.extend((t, 100, 280, 0) for t in range(3040, 3500, 25))
        # Perfect arc slider head + hold at 16ms cadence
        frames.extend((t, 100.0 + 140.0 * (t - 3500) / 500.0, 260, 4) for t in range(3500, 4001, 16))
        frames.append((4016, 240, 280, 0))
        frames.extend((t, 100, 340, 0) for t in range(4040, 4500, 25))
        # Catmull slider head + hold at 16ms cadence
        frames.extend((t, 100.0 + 140.0 * (t - 4500) / 500.0, 330, 4) for t in range(4500, 5001, 16))
        frames.append((5016, 240, 340, 0))
        frames.extend((t, 240, 340, 0) for t in range(5040, 5400, 25))

        res = self._run_sim(osu, frames, mods=NF)
        self.assertFalse(res.failed)
        self.assertEqual(res.objects, 4)
        self.assertEqual(res.stats[0], 4)  # all 4 sliders 300
        self.assertEqual(res.stats[5], 0)

    def test_spinners_versions_and_spunout(self) -> None:
        osu = _make_osu(['256,192,1000,12,0,3000'], od=5.0, hp=0.0)
        frames = _spin_frames(1000, 3000, step_ms=16, angle_step=1.1)

        r_new = self._run_sim(osu, frames, mods=0, version=20260101)
        r_old = self._run_sim(osu, frames, mods=0, version=20190509)
        self.assertFalse(r_new.failed)
        self.assertEqual(r_new.stats[0], 1)
        self.assertEqual(r_old.stats[0], 1)
        self.assertGreater(r_new.stats[6], 0)
        self.assertGreater(r_old.stats[6], 0)

        # SO completes spinner automatically even without spinning
        idle = [(t, 256, 192, 0) for t in range(0, 3200, 16)]
        r_so = self._run_sim(osu, idle, mods=SO)
        self.assertFalse(r_so.failed)
        self.assertEqual(r_so.stats[0], 1)

    def test_score_v2_nf_multiplier_is_one(self) -> None:
        osu = _make_osu(
            [
                '256,192,1000,5,0,0:0:0:0:',
                '256,192,1500,1,0,0:0:0:0:',
                '256,192,2000,1,0,0:0:0:0:',
            ],
            od=5.0,
            hp=2.0,
        )
        frames = [
            (0, 256, 192, 0),
            (1000, 256, 192, 4),
            (1020, 256, 192, 0),
            (1500, 256, 192, 4),
            (1520, 256, 192, 0),
            (2000, 256, 192, 4),
            (2020, 256, 192, 0),
            (2300, 256, 192, 0),
        ]
        v2_nm = self._run_sim(osu, frames, mods=V2)
        v2_nf = self._run_sim(osu, frames, mods=V2 | NF)
        self.assertEqual(v2_nm.stats[6], v2_nf.stats[6])
        self.assertEqual(v2_nm.stats[6], 1_000_000)

        v1_nm = self._run_sim(osu, frames, mods=0)
        v1_nf = self._run_sim(osu, frames, mods=NF)
        self.assertLess(v1_nf.stats[6], v1_nm.stats[6])

    def test_hp_drain_nf_sd_and_ez_recovery(self) -> None:
        # High HP map with misses -> fails normally, survives with NF, fails immediately with SD
        objs = [f'256,192,{1000 + i * 400},1,0,0:0:0:0:' for i in range(12)]
        osu = _make_osu(objs, hp=9.0, od=5.0)
        idle = [(t, 0, 0, 0) for t in range(0, 7000, 50)]
        self.assertTrue(self._run_sim(osu, idle, mods=0).failed)
        self.assertFalse(self._run_sim(osu, idle, mods=NF).failed)
        self.assertTrue(self._run_sim(osu, idle, mods=SD).failed)

        # EZ gives 2 extra lives: enough misses to kill once should recover instead of failing
        ez_objs = [f'256,192,{1000 + i * 350},1,0,0:0:0:0:' for i in range(8)]
        ez_osu = _make_osu(ez_objs, hp=10.0, od=2.0)
        ez_frames = [(t, 0, 0, 0) for t in range(0, 4500, 50)]
        ez_no_mod = self._run_sim(ez_osu, ez_frames, mods=0)
        ez_with_mod = self._run_sim(ez_osu, ez_frames, mods=EZ)
        self.assertTrue(ez_no_mod.failed)
        self.assertFalse(ez_with_mod.failed)

    def test_v1_score_overflow(self) -> None:
        # stack_leniency=0 keeps all 8000 circles at (256, 192).
        # With HP/OD/CS=10, peppy_stars=6 -> ~72 pts/combo -> sum ~2.3e9 > INT32_MAX.
        objs = [f'256,192,{1000 + i * 200},1,0,0:0:0:0:' for i in range(8000)]
        osu = _make_osu(objs, hp=10.0, cs=10.0, od=10.0, ar=10.0, stack_leniency=0.0)
        frames: list[tuple[int, float, float, int]] = [(0, 256, 192, 0)]
        for i in range(8000):
            t = 1000 + i * 200
            frames.append((t, 256, 192, 4))
            frames.append((t + 20, 256, 192, 0))
        frames.append((1000 + 8000 * 200 + 200, 256, 192, 0))
        with self.assertRaises(OverflowError):
            self._run_sim(osu, frames, mods=0)

    def test_convert_to_stable_v2_hd_toggle(self) -> None:
        osu = _make_osu(['256,192,1000,5,0,0:0:0:0:'], od=5.0, hp=2.0)
        md5 = hashlib.md5(osu).hexdigest()
        raw_frames = _encode_frames([
            (0, 256, 192, 0),
            (1000, 256, 192, 4),
            (1020, 256, 192, 0),
            (1300, 256, 192, 0),
        ])
        comp_frames = lzma_compress_for_osu(raw_frames)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            map_path = root / 'single.osu'
            map_path.write_bytes(osu)
            out_dir = root / 'out'
            out_dir.mkdir()

            nm_rep = Replay.from_bytes(
                encode_stable_bytes(
                    mode=0,
                    version=DEFAULT_STABLE_VERSION,
                    beatmap_hash=md5,
                    username='Tester',
                    stats=(1, 0, 0, 1, 0, 0, 1_000_000, 1, 1),
                    mods=V2,
                    hp='',
                    timestamp=638700000000000000,
                    frames=comp_frames,
                ),
                path=root / 'nm.osr',
            )
            hd_res = convert_to_stable(nm_rep, out_dir, 'V2', hd=True, beatmap_path=map_path)
            self.assertEqual(hd_res.stats[6], 1_060_000)
            self.assertTrue(hd_res.mods & HD)

            hd_rep = Replay.open(hd_res.output_path)
            back_res = convert_to_stable(hd_rep, out_dir, 'V2', hd=False, beatmap_path=map_path)
            self.assertEqual(back_res.stats[6], 1_000_000)
            self.assertFalse(back_res.mods & HD)

            nf_res = convert_to_stable(nm_rep, out_dir, 'V2', append_nf=True, beatmap_path=map_path)
            self.assertEqual(nf_res.stats[6], 1_000_000)
            self.assertTrue(nf_res.mods & NF)

    def test_unicode_beatmap_path(self) -> None:
        osu = _make_osu(['256,192,1000,5,0,0:0:0:0:'], od=5.0, hp=2.0)
        md5 = hashlib.md5(osu).hexdigest()
        points = [
            (0, 256, 192, 0),
            (1000, 256, 192, 4),
            (1020, 256, 192, 0),
            (1300, 256, 192, 0),
        ]
        rep = _replay_for_frames(md5, _encode_frames(points), mods=V2)
        with TemporaryDirectory() as tmp:
            map_path = Path(tmp) / 'map_🎵_中文.osu'
            map_path.write_bytes(osu)
            res = simulate(rep, map_path, V2, DEFAULT_STABLE_VERSION)
            self.assertFalse(res.failed)
            self.assertEqual(res.stats[6], 1_000_000)


if __name__ == '__main__':
    unittest.main()
