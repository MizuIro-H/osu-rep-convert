# SPDX-License-Identifier: GPL-3.0-only
"""Wrapper around LazerRescore.dll for Stable -> Lazer and Lazer rescoring."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from osu_rep_convert.beatmaps import BeatmapNotFound, extract_osz_map, find_lazer_engine, lazer_data_roots, lazer_helper_path
from osu_rep_convert.osr import Replay, patch_timestamp_bytes, write_replay_atomic

RESCORE_TIMEOUT = 180


class LazerRescoreJob:
    """Asynchronous subprocess wrapper for headless osu!lazer rescoring."""

    def __init__(
        self,
        replay: Replay,
        destination: Path,
        beatmap: Path | None,
        engine: Path,
        *,
        username: str | None,
        hd: bool,
        cl: bool,
        nf: bool | None = None,
        rate_mod: str | None,
        unique: bool = True,
        data_roots: list[Path] | None = None,
        simulation_step: float = 1.0,
    ):
        if not unique:
            replay.check_destination(destination)
        if not replay.beatmap_hash:
            raise ValueError('回放缺少谱面 MD5，无法重算。')
        dotnet = shutil.which('dotnet')
        if not dotnet:
            raise ValueError('Lazer 重算需要 .NET 10 运行时，未找到 dotnet。')
        helper = lazer_helper_path()
        if not helper.is_file():
            raise ValueError('缺少 Lazer 重算组件（LazerRescore.dll）。请先运行 python build.py lazer-engine。')

        self.source_timestamp = replay.timestamp
        self.destination = destination
        self.unique = unique
        self.auto = beatmap is None
        self.temp = TemporaryDirectory(prefix='orc-lazer-')
        work = Path(self.temp.name)
        self.output = work / 'scored.osr'
        self.errors = work / 'errors.txt'
        intermediate = work / 'input.osr'
        try:
            replay.save_edited(
                intermediate,
                username=username,
                hd=hd,
                cl=cl,
                nf=nf,
                convert_to_lazer=replay.is_stable,
                rate_mod=rate_mod,
            )
            map_arg = '--auto'
            if beatmap is not None:
                if beatmap.suffix.lower() == '.osz':
                    beatmap = extract_osz_map(beatmap, work / 'manual.osu', replay.beatmap_hash)
                map_arg = str(beatmap)
            command = [
                dotnet, str(helper), str(engine), str(work / 'game'),
                str(intermediate), map_arg, str(self.output),
            ]
            if self.auto:
                roots = lazer_data_roots() if data_roots is None else data_roots
                command.extend([replay.beatmap_hash, *map(str, roots)])
            env = dict(os.environ)
            env['OSU_RESCORE_STEP_MS'] = str(simulation_step)
            kwargs: dict = {
                'stdout': subprocess.DEVNULL,
                'stderr': self.errors.open('wb'),
                'env': env,
            }
            if sys.platform == 'win32':
                kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            self._err_file = kwargs['stderr']
            self.process = subprocess.Popen(command, **kwargs)
        except Exception:
            if hasattr(self, '_err_file'):
                self._err_file.close()
            self.temp.cleanup()
            raise
        self.deadline = monotonic() + RESCORE_TIMEOUT

    def poll(self) -> bool:
        exit_code = self.process.poll()
        if exit_code is None:
            if monotonic() >= self.deadline:
                raise TimeoutError('Lazer 重算超时。')
            return False
        self._err_file.close()
        if exit_code == 3 and self.auto:
            raise BeatmapNotFound('本机 osu!lazer 谱面库中未找到完全匹配的谱面版本。')
        if exit_code != 0:
            lines = self.errors.read_text(encoding='utf-8', errors='replace').splitlines()
            detail = next(
                (line.partition('--->')[2].strip() for line in lines if '--->' in line),
                next((line for line in lines if line.strip()), ''),
            )
            raise ValueError(detail or 'Lazer 未能完成重算。')

        # LegacyScoreEncoder passes DateTimeOffset.DateTime (Kind.Unspecified) to a
        # writer that calls ToUniversalTime(); restore the original UTC tick count.
        scored = Replay.open(self.output)
        patched = patch_timestamp_bytes(scored.data, scored.timestamp_at, self.source_timestamp)
        self.destination = write_replay_atomic(self.destination, patched, unique=self.unique)
        return True

    def close(self) -> None:
        if hasattr(self, '_err_file') and not self._err_file.closed:
            self._err_file.close()
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.temp.cleanup()


def convert_to_lazer(
    replay: Replay,
    output_dir: Path,
    *,
    username: str | None = None,
    hd: bool | None = None,
    cl: bool | None = None,
    nf: bool | None = None,
    rate_mod: str | None = None,
    beatmap_path: Path | None = None,
    engine_dir: Path | None = None,
    simulation_step: float = 1.0,
) -> Path:
    """Synchronously rescore a replay using the installed osu!lazer engine."""
    from time import sleep

    engine = engine_dir or find_lazer_engine()
    if engine is None:
        raise ValueError('未找到本机 osu!lazer 安装目录，请设置 OSU_LAZER_DIR 或使用图形界面选择。')
    destination = output_dir / f'{replay.path.stem}_lazer.osr'
    effective_cl = (False if replay.is_stable else replay.cl) if cl is None else cl
    job = LazerRescoreJob(
        replay,
        destination,
        beatmap_path,
        engine,
        username=replay.username if username is None else username,
        hd=replay.hd if hd is None else hd,
        cl=effective_cl,
        nf=nf,
        rate_mod=rate_mod,
        unique=True,
        simulation_step=simulation_step,
    )
    try:
        while not job.poll():
            sleep(0.1)
        return job.destination
    finally:
        job.close()
