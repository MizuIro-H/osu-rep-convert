# SPDX-License-Identifier: GPL-3.0-only
"""Unit tests for osu_rep_convert.beatmaps discovery and indexing helpers."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from osu_rep_convert.beatmaps import (
    BeatmapNotFound,
    extract_osz_map,
    find_beatmap_by_md5,
    find_map_in_songs_by_hint,
    lookup_osu_db_filename,
    parse_beatmap_directory_from_cfg,
    parse_storage_ini,
)
from osu_rep_convert.osr import write_string


class TestBeatmaps(unittest.TestCase):
    def test_parse_storage_ini_and_cfg(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ini = root / 'storage.ini'
            ini.write_text('\ufeffFullPath = custom_lazer\n', encoding='utf-8')
            self.assertEqual(parse_storage_ini(ini), root / 'custom_lazer')

            abs_dir = root / 'abs_songs'
            cfg = root / 'osu!.player.cfg'
            cfg.write_text(f'\ufeffBeatmapDirectory = {abs_dir}\n', encoding='utf-8')
            self.assertEqual(parse_beatmap_directory_from_cfg(cfg, root), abs_dir)

            rel_cfg = root / 'osu!.rel.cfg'
            rel_cfg.write_text('BeatmapDirectory = Songs\n', encoding='utf-8')
            self.assertEqual(parse_beatmap_directory_from_cfg(rel_cfg, root), root / 'Songs')

    def test_osu_db_hint_and_bracketed_songs_lookup(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            songs = root / 'Songs'
            map_dir = songs / '12345 Artist - Song [Pack]'
            map_dir.mkdir(parents=True)
            fname = 'Artist - Song (Mapper) [Insane [1]].osu'
            map_bytes = b'osu file format v14\n\n[General]\nMode: 0\n'
            md5 = hashlib.md5(map_bytes).hexdigest()
            map_path = map_dir / fname
            map_path.write_bytes(map_bytes)

            db_buf = io.BytesIO()
            db_buf.write(b'\x00\x00header')
            write_string(db_buf, md5)
            write_string(db_buf, fname)
            db_path = root / 'osu!.db'
            db_path.write_bytes(db_buf.getvalue())

            hint = lookup_osu_db_filename(db_path, md5)
            self.assertEqual(hint, fname)
            found = find_map_in_songs_by_hint(songs, hint, md5)
            self.assertEqual(found, map_path)

            # End-to-end find_beatmap_by_md5 via mocked stable_roots / stable_songs_dirs
            with (
                patch('osu_rep_convert.beatmaps.stable_roots', return_value=[root]),
                patch('osu_rep_convert.beatmaps.stable_songs_dirs', return_value=[songs]),
            ):
                self.assertEqual(find_beatmap_by_md5(md5), map_path)

    def test_extract_osz_and_explicit_paths(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_bytes = b'osu file format v14\n[Metadata]\nVersion:Hard\n'
            other_bytes = b'osu file format v14\n[Metadata]\nVersion:Easy\n'
            target_md5 = hashlib.md5(target_bytes).hexdigest()
            wrong_md5 = hashlib.md5(b'not in archive').hexdigest()

            osz = root / 'pack.osz'
            with ZipFile(osz, 'w') as zf:
                zf.writestr('easy.osu', other_bytes)
                zf.writestr('hard.osu', target_bytes)

            extracted = extract_osz_map(osz, root / 'out.osu', target_md5)
            self.assertEqual(extracted.read_bytes(), target_bytes)

            with self.assertRaises(ValueError):
                extract_osz_map(osz, root / 'bad.osu', wrong_md5)

            got = find_beatmap_by_md5(target_md5, explicit_path=osz, scratch_dir=root)
            self.assertEqual(got.read_bytes(), target_bytes)

            plain = root / 'single.osu'
            plain.write_bytes(other_bytes)
            with self.assertRaises(ValueError):
                find_beatmap_by_md5(target_md5, explicit_path=plain)

    def test_lazer_content_addressed_fallback(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            map_bytes = b'\xef\xbb\xbfosu file format v14\n[General]\nMode: 0\n'
            md5 = hashlib.md5(map_bytes).hexdigest()
            sha = hashlib.sha256(map_bytes).hexdigest()
            blob_path = root / 'files' / sha[0] / sha[:2] / sha
            blob_path.parent.mkdir(parents=True)
            blob_path.write_bytes(map_bytes)

            with (
                patch('osu_rep_convert.beatmaps.stable_roots', return_value=[]),
                patch('osu_rep_convert.beatmaps.stable_songs_dirs', return_value=[]),
                patch.dict(os.environ, {}, clear=False),
            ):
                found = find_beatmap_by_md5(md5, data_roots=[root])
                self.assertEqual(found, blob_path)
                with self.assertRaises(BeatmapNotFound):
                    find_beatmap_by_md5('0' * 32, data_roots=[root])


if __name__ == '__main__':
    unittest.main()
