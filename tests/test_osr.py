# SPDX-License-Identifier: GPL-3.0-only
"""Unit tests for osu_rep_convert.osr binary codec and metadata editing."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import io
import json
import struct
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from osu_rep_convert.osr import (
    DEFAULT_STABLE_VERSION,
    DOTNET_EPOCH,
    DT_LEGACY_BIT,
    HD_LEGACY_BIT,
    LAZER_MULTIPLIER_V2_VERSION,
    LAZER_WITH_METADATA,
    NC_LEGACY_BIT,
    NO_FAIL_LEGACY_BIT,
    SCORE_V2_LEGACY_BIT,
    STAT_FMT,
    V1_SCORE_LIMIT,
    Replay,
    compute_mod_score_ratio,
    encode_stable_bytes,
    infer_lazer_hash,
    lazer_hash,
    lzma_compress_for_osu,
    lzma_decompress_bounded,
    patch_timestamp_bytes,
    read_uleb128_string,
    write_blob,
    write_string,
)

SD_LEGACY_BIT = 1 << 5
PF_LEGACY_BIT = 1 << 14


def _dotnet_ticks(dt: datetime) -> int:
    delta = dt - DOTNET_EPOCH
    return (delta.days * 86_400 + delta.seconds) * 10_000_000 + delta.microseconds * 10


def _sample_frames() -> bytes:
    return lzma_compress_for_osu(b'0|256|192|0,100|256|192|1,100|256|192|0,-12345|0|0|0')


def _make_lazer_osr(
    *,
    mode: int = 0,
    version: int = LAZER_WITH_METADATA,
    username: str = 'Alice',
    offset_minutes: int = 8 * 60,
    use_local_in_hash: bool = True,
    legacy_mods: int = SCORE_V2_LEGACY_BIT | HD_LEGACY_BIT,
    info_mods: list[dict] | None = None,
    stats: tuple[int, ...] = (10, 2, 1, 5, 1, 0, 543210, 25, 1),
    timestamp_dt: datetime = datetime(2025, 6, 15, 12, 34, 56),
) -> bytes:
    ticks = _dotnet_ticks(timestamp_dt)
    hash_dt = timestamp_dt + timedelta(minutes=offset_minutes) if use_local_in_hash else timestamp_dt
    rhash = lazer_hash(username, hash_dt, offset_minutes)
    frames = _sample_frames()
    meta = {
        'online_id': 987654,
        'user_id': 42,
        'rank': 'S',
        'passed': True,
        'mods': info_mods if info_mods is not None else [{'acronym': 'HD'}],
        'statistics': {'great': stats[0], 'ok': stats[1], 'meh': stats[2]},
    }
    meta_bytes = json.dumps(meta, indent=2, ensure_ascii=False).encode('utf-8')
    out = io.BytesIO()
    out.write(struct.pack('<Bi', mode, version))
    write_string(out, 'a' * 32)
    write_string(out, username)
    write_string(out, rhash)
    out.write(struct.pack(STAT_FMT, *stats))
    out.write(struct.pack('<I', legacy_mods))
    write_string(out, '0|1.0,100|1.0')
    out.write(struct.pack('<q', ticks))
    write_blob(out, frames)
    out.write(struct.pack('<q', 987654))
    write_blob(out, lzma_compress_for_osu(meta_bytes))
    return out.getvalue()


class TestOsrCodec(unittest.TestCase):
    def test_lzma_header_and_bounded_decompress(self) -> None:
        payload = b'osu replay payload ' * 64
        blob = lzma_compress_for_osu(payload)
        self.assertGreaterEqual(len(blob), 13)
        self.assertEqual(struct.unpack('<Q', blob[5:13])[0], len(payload))
        self.assertEqual(lzma_decompress_bounded(blob, len(payload)), payload)
        with self.assertRaises(ValueError):
            lzma_decompress_bounded(blob, len(payload) - 1)
        with self.assertRaises(ValueError):
            lzma_decompress_bounded(b'short', 100)

    def test_read_uleb128_string(self) -> None:
        self.assertEqual(read_uleb128_string(b'\x00', 0), '')
        long_text = 'Artist - Title [Insane ☆] ' * 10
        buf = io.BytesIO()
        write_string(buf, long_text)
        raw = buf.getvalue()
        self.assertEqual(read_uleb128_string(raw, 0), long_text)
        with self.assertRaises(ValueError):
            read_uleb128_string(b'\x0c\x01a', 0)

    def test_stable_round_trip_and_v1_overflow(self) -> None:
        frames = _sample_frames()
        stats = (100, 5, 1, 20, 2, 0, 1234567, 150, 1)
        ticks = _dotnet_ticks(datetime(2025, 1, 2, 3, 4, 5))
        raw = encode_stable_bytes(
            mode=0,
            version=DEFAULT_STABLE_VERSION,
            beatmap_hash='0123456789abcdef' * 2,
            username='PlayerOne',
            stats=stats,
            mods=HD_LEGACY_BIT,
            hp='0|1.0',
            timestamp=ticks,
            frames=frames,
        )
        rep = Replay.from_bytes(raw)
        self.assertTrue(rep.is_stable)
        self.assertEqual(rep.mode, 0)
        self.assertEqual(rep.version, DEFAULT_STABLE_VERSION)
        self.assertEqual(rep.username, 'PlayerOne')
        self.assertEqual(rep.stats, stats)
        self.assertEqual(rep.legacy_mods, HD_LEGACY_BIT)
        self.assertEqual(rep.timestamp, ticks)
        self.assertEqual(rep.frames, frames)

        overflow_stats = (100, 0, 0, 20, 0, 0, V1_SCORE_LIMIT + 1, 100, 1)
        with self.assertRaises(ValueError):
            encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='0123456789abcdef' * 2,
                username='PlayerOne',
                stats=overflow_stats,
                mods=0,
                hp='',
                timestamp=ticks,
                frames=frames,
            )
        # ScoreV2 path also rejects > int32 in struct.pack('<i') but passes the V1 guard
        with self.assertRaises(struct.error):
            encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='0123456789abcdef' * 2,
                username='PlayerOne',
                stats=overflow_stats,
                mods=SCORE_V2_LEGACY_BIT,
                hp='',
                timestamp=ticks,
                frames=frames,
            )

    def test_lazer_round_trip_and_infer_hash_timezones(self) -> None:
        dt = datetime(2025, 8, 20, 14, 15, 16)
        ticks = _dotnet_ticks(dt)
        for offset in (8 * 60, -5 * 60, 5 * 60 + 45, 0):
            for use_local in (True, False):
                raw = _make_lazer_osr(
                    username='OldUser',
                    offset_minutes=offset,
                    use_local_in_hash=use_local,
                    timestamp_dt=dt,
                )
                rep = Replay.from_bytes(raw)
                self.assertFalse(rep.is_stable)
                new_hash = infer_lazer_hash('NewUser', ticks, rep.replay_hash, 'OldUser')
                expected_dt = dt + timedelta(minutes=offset) if use_local else dt
                self.assertEqual(new_hash, lazer_hash('NewUser', expected_dt, offset))

    def test_save_edited_lazer_and_stable_convert_header(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Lazer rename + HD off (Lazer V1 calc: / 1.06) + DT -> NC (strip adjust_pitch)
            lazer_raw = _make_lazer_osr(
                username='OldName',
                legacy_mods=SCORE_V2_LEGACY_BIT | HD_LEGACY_BIT | DT_LEGACY_BIT,
                info_mods=[
                    {'acronym': 'HD'},
                    {'acronym': 'DT', 'settings': {'speed_change': 1.5, 'adjust_pitch': False}},
                ],
                stats=(10, 0, 0, 5, 0, 0, 1060, 10, 1),
            )
            src = root / 'src_lazer.osr'
            src.write_bytes(lazer_raw)
            rep = Replay.open(src)
            with self.assertRaises(ValueError):
                rep.check_destination(src)

            dst = root / 'edited.osr'
            saved = rep.save_edited(
                dst,
                username='NewName',
                hd=False,
                cl=False,
                rate_mod='NC',
            )
            out = Replay.open(saved)
            self.assertEqual(out.username, 'NewName')
            self.assertFalse(out.hd)
            self.assertEqual(out.stats[6], 1000)
            self.assertEqual(out.legacy_mods, SCORE_V2_LEGACY_BIT | DT_LEGACY_BIT | NC_LEGACY_BIT)
            nc_mod = next(m for m in out.old_mods if m['acronym'] == 'NC')
            self.assertNotIn('adjust_pitch', nc_mod.get('settings', {}))
            self.assertEqual(out.online_id, -1)
            self.assertEqual(out.info['user_id'], -1)
            self.assertEqual(out.info['online_id'], -1)

            # Unique output collision suffix _2
            dup = rep.save_edited(
                dst,
                username='NewName2',
                hd=False,
                cl=False,
                rate_mod='NC',
                unique=True,
            )
            self.assertEqual(dup.name, 'edited_2.osr')

            # Stable -> Lazer metadata container conversion (strip V2, map NF, keep companion bits)
            frames = _sample_frames()
            ticks = _dotnet_ticks(datetime(2025, 3, 1, 8, 0, 0))
            stable_raw = encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='b' * 32,
                username='StableUser',
                stats=(50, 4, 1, 10, 2, 1, 999999, 40, 0),
                mods=SCORE_V2_LEGACY_BIT | NO_FAIL_LEGACY_BIT | NC_LEGACY_BIT,
                hp='0|1.0',
                timestamp=ticks,
                frames=frames,
            )
            s_src = root / 'src_stable.osr'
            s_src.write_bytes(stable_raw)
            s_rep = Replay.open(s_src)
            conv = s_rep.save_edited(
                root / 'meta_lazer.osr',
                username='StableUser',
                hd=False,
                cl=True,
                convert_to_lazer=True,
            )
            c_rep = Replay.open(conv)
            self.assertFalse(c_rep.is_stable)
            self.assertEqual(c_rep.version, LAZER_WITH_METADATA)
            self.assertEqual(c_rep.timestamp, ticks)
            self.assertEqual(c_rep.legacy_mods, NO_FAIL_LEGACY_BIT | NC_LEGACY_BIT | DT_LEGACY_BIT)
            acrs = {m['acronym'] for m in c_rep.old_mods}
            self.assertEqual(acrs, {'CL', 'NF', 'NC'})
            self.assertEqual(c_rep.info['statistics'], {'great': 50, 'ok': 4, 'meh': 1, 'miss': 1})

            # Removing NF on a PF replay succeeds; adding NF conflicts with SD/PF
            pf_raw = encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='b' * 32,
                username='StableUser',
                stats=(50, 0, 0, 10, 0, 0, 999999, 50, 1),
                mods=PF_LEGACY_BIT | SD_LEGACY_BIT,
                hp='0|1.0',
                timestamp=ticks,
                frames=frames,
            )
            pf_rep = Replay.from_bytes(pf_raw, path=root / 'pf.osr')
            with self.assertRaises(ValueError):
                pf_rep.save_edited(root / 'pf_nf.osr', username='StableUser', hd=False, cl=True, nf=True)

            patched = patch_timestamp_bytes(c_rep.data, c_rep.timestamp_at, ticks + 10_000_000)
            self.assertEqual(Replay.from_bytes(patched).timestamp, ticks + 10_000_000)

            # Verify save_stable writes exact bytes and checks hash
            stable_out = s_rep.save_stable(
                root / 'saved_stable.osr',
                (50, 4, 1, 10, 2, 1, 999999, 40, 0),
                HD_LEGACY_BIT | SCORE_V2_LEGACY_BIT,
                username='RenamedStable',
                unique=False,
            )
            sr2 = Replay.open(stable_out)
            self.assertEqual(sr2.username, 'RenamedStable')
            self.assertEqual(sr2.legacy_mods, HD_LEGACY_BIT | SCORE_V2_LEGACY_BIT)
            self.assertEqual(hashlib.md5(sr2.frames).digest(), hashlib.md5(frames).digest())

    def test_auto_score_multipliers_all_rulesets(self) -> None:
        frames = _sample_frames()
        ticks = _dotnet_ticks(datetime(2025, 5, 1, 12, 0, 0))

        # Stable ScoreV1 (std): HD 1.06, NF 0.5
        s_v1 = Replay.from_bytes(encode_stable_bytes(
            mode=0, version=DEFAULT_STABLE_VERSION, beatmap_hash='c' * 32, username='U',
            stats=(10, 0, 0, 2, 0, 0, 1000, 10, 1), mods=0, hp='', timestamp=ticks, frames=frames,
        ))
        self.assertEqual(compute_mod_score_ratio(s_v1, hd=True, nf=False, cl=True), (Decimal('1.06'), Decimal('1')))
        self.assertEqual(compute_mod_score_ratio(s_v1, hd=False, nf=True, cl=True), (Decimal('0.5'), Decimal('1')))
        with TemporaryDirectory() as tmp:
            p = s_v1.save_edited(Path(tmp) / 'v1.osr', username='U', hd=True, cl=True, nf=True)
            r = Replay.open(p)
            self.assertEqual(r.stats[6], 530)  # 1000 * 1.06 * 0.5
            self.assertTrue(r.hd and r.nf)
            # Revert back -> exact 1000
            p2 = r.save_edited(Path(tmp) / 'v1_back.osr', username='U', hd=False, cl=True, nf=False)
            self.assertEqual(Replay.open(p2).stats[6], 1000)

        # Stable ScoreV2 (std): HD 1.06, NF 1.0
        s_v2 = Replay.from_bytes(encode_stable_bytes(
            mode=0, version=DEFAULT_STABLE_VERSION, beatmap_hash='c' * 32, username='U',
            stats=(10, 0, 0, 2, 0, 0, 1_000_000, 10, 1), mods=SCORE_V2_LEGACY_BIT, hp='', timestamp=ticks, frames=frames,
        ))
        self.assertEqual(compute_mod_score_ratio(s_v2, hd=False, nf=True, cl=True), (Decimal('1'), Decimal('1')))
        self.assertEqual(compute_mod_score_ratio(s_v2, hd=True, nf=True, cl=True), (Decimal('1.06'), Decimal('1')))
        # Catch ScoreV2 HD = 1.0, Mania V1 HD = 1.0
        s_catch_v2 = Replay.from_bytes(encode_stable_bytes(
            mode=2, version=DEFAULT_STABLE_VERSION, beatmap_hash='c' * 32, username='U',
            stats=(10, 0, 0, 0, 0, 0, 1_000_000, 10, 1), mods=SCORE_V2_LEGACY_BIT, hp='', timestamp=ticks, frames=frames,
        ))
        self.assertEqual(compute_mod_score_ratio(s_catch_v2, hd=True, nf=True, cl=True), (Decimal('1'), Decimal('1')))
        s_mania_v1 = Replay.from_bytes(encode_stable_bytes(
            mode=3, version=DEFAULT_STABLE_VERSION, beatmap_hash='c' * 32, username='U',
            stats=(10, 0, 0, 0, 0, 0, 1_000_000, 10, 1), mods=0, hp='', timestamp=ticks, frames=frames,
        ))
        self.assertEqual(compute_mod_score_ratio(s_mania_v1, hd=True, nf=False, cl=True), (Decimal('1'), Decimal('1')))

        # Lazer < 30000017 (std V1 calc): HD 1.06, NF 0.5, CL 0.96
        lz_v1 = Replay.from_bytes(_make_lazer_osr(
            mode=0, version=30000001, legacy_mods=0, info_mods=[{'acronym': 'CL'}],
            stats=(10, 0, 0, 2, 0, 0, 960_000, 10, 1),
        ))
        with TemporaryDirectory() as tmp:
            p = lz_v1.save_edited(Path(tmp) / 'lz1.osr', username='Alice', hd=True, cl=False, nf=True)
            self.assertEqual(Replay.open(p).stats[6], 530_000)  # 960000 / 0.96 * 1.06 * 0.5

        # Lazer >= 30000017 (std V2 calc): HD 1.04, only_fade 1.02, w/ BL 1.0, NF 0.5, CL 0.96 / 0.985
        lz_v2_nm = Replay.from_bytes(_make_lazer_osr(
            mode=0, version=LAZER_MULTIPLIER_V2_VERSION, legacy_mods=0, info_mods=[],
            stats=(10, 0, 0, 2, 0, 0, 824_941, 10, 1),
        ))
        with TemporaryDirectory() as tmp:
            p_hd = lz_v2_nm.save_edited(Path(tmp) / 'lz2_hd.osr', username='Alice', hd=True, cl=False)
            self.assertEqual(Replay.open(p_hd).stats[6], 857_939)
            p_back = Replay.open(p_hd).save_edited(Path(tmp) / 'lz2_back.osr', username='Alice', hd=False, cl=False)
            self.assertEqual(Replay.open(p_back).stats[6], 824_941)

        lz_v2_of = Replay.from_bytes(_make_lazer_osr(
            mode=0, version=LAZER_MULTIPLIER_V2_VERSION, legacy_mods=HD_LEGACY_BIT,
            info_mods=[
                {'acronym': 'HD', 'settings': {'only_fade_approach_circles': True}},
                {'acronym': 'CL', 'settings': {'classic_note_lock': True}},
            ],
            stats=(10, 0, 0, 2, 0, 0, 1_004_700, 10, 1),
        ))
        self.assertEqual(
            compute_mod_score_ratio(lz_v2_of, hd=False, nf=False, cl=False),
            (Decimal('1'), Decimal('1.02') * Decimal('0.985')),
        )

        lz_v2_bl = Replay.from_bytes(_make_lazer_osr(
            mode=0, version=LAZER_MULTIPLIER_V2_VERSION, legacy_mods=0,
            info_mods=[{'acronym': 'BL'}],
            stats=(10, 0, 0, 2, 0, 0, 1_240_000, 10, 1),
        ))
        self.assertEqual(compute_mod_score_ratio(lz_v2_bl, hd=True, nf=False, cl=False), (Decimal('1'), Decimal('1')))


if __name__ == '__main__':
    unittest.main()
