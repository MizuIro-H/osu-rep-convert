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
    LAZER_WITH_METADATA,
    NC_LEGACY_BIT,
    NO_FAIL_LEGACY_BIT,
    SCORE_V2_LEGACY_BIT,
    STAT_FMT,
    V1_SCORE_LIMIT,
    Replay,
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
    out.write(struct.pack('<Bi', 0, LAZER_WITH_METADATA))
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
            # Lazer rename + HD off + DT -> NC (strip adjust_pitch) + multiplier
            lazer_raw = _make_lazer_osr(
                username='OldName',
                legacy_mods=SCORE_V2_LEGACY_BIT | HD_LEGACY_BIT | DT_LEGACY_BIT,
                info_mods=[
                    {'acronym': 'HD'},
                    {'acronym': 'DT', 'settings': {'speed_change': 1.5, 'adjust_pitch': False}},
                ],
                stats=(10, 0, 0, 5, 0, 0, 1005, 10, 1),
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
                multiplier=Decimal('0.5'),  # 1005 * 0.5 = 502.5 -> ROUND_HALF_EVEN -> 502
                rate_mod='NC',
            )
            out = Replay.open(saved)
            self.assertEqual(out.username, 'NewName')
            self.assertFalse(out.hd)
            self.assertEqual(out.stats[6], 502)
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

            # Stable -> Lazer metadata container conversion (strip V2/NF, keep companion bits)
            frames = _sample_frames()
            ticks = _dotnet_ticks(datetime(2025, 3, 1, 8, 0, 0))
            stable_raw = encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='b' * 32,
                username='StableUser',
                stats=(50, 4, 1, 10, 2, 1, 999999, 40, 0),
                mods=SCORE_V2_LEGACY_BIT | NO_FAIL_LEGACY_BIT | NC_LEGACY_BIT | PF_LEGACY_BIT,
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
            self.assertEqual(c_rep.legacy_mods, NC_LEGACY_BIT | DT_LEGACY_BIT | PF_LEGACY_BIT | SD_LEGACY_BIT)
            acrs = {m['acronym'] for m in c_rep.old_mods}
            self.assertEqual(acrs, {'CL', 'NC', 'PF'})
            self.assertEqual(c_rep.info['statistics'], {'great': 50, 'ok': 4, 'meh': 1, 'miss': 1})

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


if __name__ == '__main__':
    unittest.main()
