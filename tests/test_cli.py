# SPDX-License-Identifier: GPL-3.0-only
"""CLI regression tests for osu_rep_convert.__main__."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from osu_rep_convert.__main__ import main as cli_main
from osu_rep_convert.osr import (
    DEFAULT_STABLE_VERSION,
    DOTNET_EPOCH,
    LAZER_WITH_METADATA,
    SCORE_V2_LEGACY_BIT,
    STAT_FMT,
    Replay,
    encode_stable_bytes,
    lazer_hash,
    lzma_compress_for_osu,
    write_blob,
    write_string,
)


def _dotnet_ticks(dt: datetime) -> int:
    delta = dt - DOTNET_EPOCH
    return (delta.days * 86_400 + delta.seconds) * 10_000_000 + delta.microseconds * 10


def _make_lazer_with_cl(username: str = 'Alice') -> bytes:
    dt = datetime(2025, 6, 15, 12, 0, 0)
    ticks = _dotnet_ticks(dt)
    rhash = lazer_hash(username, dt + timedelta(hours=8), 8 * 60)
    meta = {
        'online_id': 1,
        'user_id': 1,
        'rank': 'S',
        'passed': True,
        'mods': [{'acronym': 'CL', 'settings': {'no_slider_head_accuracy': False}}],
        'statistics': {'great': 1},
    }
    out = io.BytesIO()
    out.write(struct.pack('<Bi', 0, LAZER_WITH_METADATA))
    write_string(out, 'a' * 32)
    write_string(out, username)
    write_string(out, rhash)
    out.write(struct.pack(STAT_FMT, 1, 0, 0, 1, 0, 0, 1_000_000, 1, 1))
    out.write(struct.pack('<I', SCORE_V2_LEGACY_BIT))
    write_string(out, '')
    out.write(struct.pack('<q', ticks))
    write_blob(out, lzma_compress_for_osu(b'0|256|192|0,-12345|0|0|0'))
    out.write(struct.pack('<q', 1))
    write_blob(out, lzma_compress_for_osu(json.dumps(meta).encode('utf-8')))
    return out.getvalue()


class TestCliEdit(unittest.TestCase):
    def _run(self, argv: list[str]) -> str:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(argv)
        self.assertEqual(code, 0)
        return buf.getvalue().strip()

    def test_edit_preserves_cl_settings_and_supports_explicit_toggle(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'a.osr'
            src.write_bytes(_make_lazer_with_cl('Alice'))

            # Omitting --cl/--no-cl preserves CL and its custom settings
            kept_path = Path(self._run([str(src), '--edit', '--username', 'Bob']))
            kept = Replay.open(kept_path)
            self.assertEqual(kept.username, 'Bob')
            self.assertTrue(kept.cl)
            cl_mod = next(m for m in kept.old_mods if m['acronym'] == 'CL')
            self.assertEqual(cl_mod.get('settings'), {'no_slider_head_accuracy': False})

            # Second default edit must NOT overwrite the first output
            second_path = Path(self._run([str(src), '--edit', '--username', 'Carol']))
            self.assertNotEqual(kept_path, second_path)
            self.assertEqual(kept_path.name, 'a_edited.osr')
            self.assertEqual(second_path.name, 'a_edited_2.osr')
            self.assertEqual(Replay.open(kept_path).username, 'Bob')
            self.assertEqual(Replay.open(second_path).username, 'Carol')

            # Explicit --no-cl removes CL
            no_cl_dest = root / 'no_cl.osr'
            self._run([str(src), '--edit', '--no-cl', '-o', str(no_cl_dest)])
            no_cl = Replay.open(no_cl_dest)
            self.assertFalse(no_cl.cl)

            # Explicit --cl re-adds CL
            re_cl_dest = root / 're_cl.osr'
            self._run([str(no_cl_dest), '--edit', '--cl', '-o', str(re_cl_dest)])
            self.assertTrue(Replay.open(re_cl_dest).cl)

    def test_convert_header_defaults_cl_false_and_respects_flag(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'stable.osr'
            src.write_bytes(encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='b' * 32,
                username='Player',
                stats=(1, 0, 0, 1, 0, 0, 300, 1, 1),
                mods=0,
                hp='',
                timestamp=_dotnet_ticks(datetime(2025, 3, 1, 8, 0, 0)),
                frames=lzma_compress_for_osu(b'0|256|192|0,-12345|0|0|0'),
            ))

            default_out = Path(self._run([str(src), '--edit', '--convert-header']))
            self.assertFalse(Replay.open(default_out).cl)

            cl_out = Path(self._run([str(src), '--edit', '--convert-header', '--cl']))
            self.assertNotEqual(default_out, cl_out)
            self.assertTrue(Replay.open(cl_out).cl)

    def test_edit_auto_scales_hd_and_nf(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'nm.osr'
            src.write_bytes(encode_stable_bytes(
                mode=0,
                version=DEFAULT_STABLE_VERSION,
                beatmap_hash='b' * 32,
                username='Player',
                stats=(10, 0, 0, 2, 0, 0, 1000, 10, 1),
                mods=0,
                hp='',
                timestamp=_dotnet_ticks(datetime(2025, 3, 1, 8, 0, 0)),
                frames=lzma_compress_for_osu(b'0|256|192|0,-12345|0|0|0'),
            ))

            hd_nf_out = Path(self._run([str(src), '--edit', '--hd', '--nf']))
            hd_nf = Replay.open(hd_nf_out)
            self.assertTrue(hd_nf.hd and hd_nf.nf)
            self.assertEqual(hd_nf.stats[6], 530)

            reverted = Path(self._run([str(hd_nf_out), '--edit', '--no-hd', '--no-nf']))
            rev = Replay.open(reverted)
            self.assertFalse(rev.hd or rev.nf)
            self.assertEqual(rev.stats[6], 1000)


if __name__ == '__main__':
    unittest.main()
