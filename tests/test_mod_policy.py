# SPDX-License-Identifier: GPL-3.0-only
"""Unit tests for osu_rep_convert.mod_policy."""

from __future__ import annotations

import io
import json
import struct
import unittest

from osu_rep_convert.mod_policy import (
    DT,
    EZ,
    FL,
    HD,
    HR,
    HT,
    NC,
    NF,
    PF,
    SD,
    SO,
    V2,
    format_mod_names,
    format_replay_mods,
    resolve_stable_target_mods,
)
from osu_rep_convert.osr import (
    DEFAULT_STABLE_VERSION,
    LAZER_WITH_METADATA,
    STAT_FMT,
    Replay,
    encode_stable_bytes,
    lzma_compress_for_osu,
    write_blob,
    write_string,
)


def _stable_replay(mods: int = 0, *, mode: int = 0, version: int = DEFAULT_STABLE_VERSION) -> Replay:
    raw = encode_stable_bytes(
        mode=mode,
        version=version,
        beatmap_hash='a' * 32,
        username='Tester',
        stats=(10, 0, 0, 2, 0, 0, 1000, 10, 1),
        mods=mods,
        hp='',
        timestamp=638700000000000000,
        frames=lzma_compress_for_osu(b'0|256|192|0,-12345|0|0|0'),
    )
    return Replay.from_bytes(raw)


def _lazer_replay(
    legacy_mods: int,
    meta_mods: list[dict],
    *,
    mode: int = 0,
    rank: str = 'S',
    passed: bool | None = True,
) -> Replay:
    meta: dict = {'online_id': 1, 'user_id': 1, 'rank': rank, 'mods': meta_mods, 'statistics': {}}
    if passed is not None:
        meta['passed'] = passed
    out = io.BytesIO()
    out.write(struct.pack('<Bi', mode, LAZER_WITH_METADATA))
    write_string(out, 'a' * 32)
    write_string(out, 'Tester')
    write_string(out, '0' * 32)
    out.write(struct.pack(STAT_FMT, 10, 0, 0, 2, 0, 0, 1000000, 10, 1))
    out.write(struct.pack('<I', legacy_mods))
    write_string(out, '')
    out.write(struct.pack('<q', 638700000000000000))
    write_blob(out, lzma_compress_for_osu(b'0|256|192|0,-12345|0|0|0'))
    out.write(struct.pack('<q', 1))
    write_blob(out, lzma_compress_for_osu(json.dumps(meta).encode('utf-8')))
    return Replay.from_bytes(out.getvalue())


class TestModPolicy(unittest.TestCase):
    def test_format_mod_names_and_replay_mods(self) -> None:
        self.assertEqual(format_mod_names(0), 'NM')
        self.assertEqual(format_mod_names(HD | NC | DT | PF | SD), 'HD + NC + PF')
        self.assertEqual(format_replay_mods(_stable_replay(HD | V2)), 'HD + SV2')
        self.assertEqual(format_replay_mods(_stable_replay(1 << 7)), 'RX')
        self.assertEqual(format_replay_mods(_stable_replay(HD | (1 << 7))), 'HD + RX')
        lr = _lazer_replay(HD | V2, [{'acronym': 'HD'}, {'acronym': 'V2'}])
        self.assertEqual(format_replay_mods(lr), 'HD + V2')

    def test_valid_stable_and_lazer_conversions(self) -> None:
        sr = _stable_replay(HD | HR)
        self.assertEqual(resolve_stable_target_mods(sr, 'V2'), HD | HR | V2)
        self.assertEqual(resolve_stable_target_mods(sr, 'V1', append_nf=True, hd=False), HR | NF)

        sr_dt = _stable_replay(DT)
        self.assertEqual(resolve_stable_target_mods(sr_dt, 'V2', rate_mod='NC'), DT | NC | V2)
        sr_nf = _stable_replay(HD | NF)
        self.assertEqual(resolve_stable_target_mods(sr_nf, 'V1', nf=False), HD)
        self.assertEqual(resolve_stable_target_mods(_stable_replay(HD), 'V2', nf=True), HD | NF | V2)

        lr = _lazer_replay(
            EZ | HT | FL | SO | V2,
            [
                {'acronym': 'EZ', 'settings': {'retries': 2}},
                {'acronym': 'HT', 'settings': {'speed_change': 0.75, 'adjust_pitch': False}},
                {'acronym': 'FL', 'settings': {'follow_delay': 120, 'size_multiplier': 1, 'combo_based_size': True}},
                {'acronym': 'SO'},
                {'acronym': 'V2'},
            ],
        )
        self.assertEqual(resolve_stable_target_mods(lr, 'V2'), EZ | HT | FL | SO | V2)
        self.assertEqual(resolve_stable_target_mods(lr, 'V1', append_nf=True), EZ | HT | FL | SO | NF)

        lr_pf = _lazer_replay(PF | SD | V2, [{'acronym': 'PF', 'settings': {'restart': True}}])
        self.assertEqual(resolve_stable_target_mods(lr_pf, 'V2'), PF | SD | V2)

    def test_rejections(self) -> None:
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(0, mode=1), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(0, version=20140720), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(1 << 7), 'V2')  # RX
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(NC), 'V2')  # missing DT companion
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(PF), 'V2')  # missing SD companion
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(EZ | HR), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(HT | DT), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(SD), 'V2', append_nf=True)
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(PF | SD), 'V2', append_nf=True)
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_stable_replay(0), 'V2', rate_mod='NC')

        # Lazer failures & mismatches
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_lazer_replay(0, [], rank='F', passed=False), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_lazer_replay(0, [], rank='', passed=None), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(
                _lazer_replay(DT, [{'acronym': 'DT', 'settings': {'speed_change': 1.25}}]),
                'V2',
            )
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(
                _lazer_replay(HD, [{'acronym': 'HD', 'settings': {'only_fade_approach_circles': True}}]),
                'V2',
            )
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_lazer_replay(0, [{'acronym': 'CL'}]), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_lazer_replay(0, [{'acronym': 'DA'}]), 'V2')
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(_lazer_replay(HD, []), 'V2')  # header/meta mismatch
        with self.assertRaises(ValueError):
            resolve_stable_target_mods(
                _lazer_replay(DT | NC, [{'acronym': 'DT'}, {'acronym': 'NC'}]),
                'V2',
            )


if __name__ == '__main__':
    unittest.main()
