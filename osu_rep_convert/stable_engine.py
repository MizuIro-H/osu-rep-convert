# SPDX-License-Identifier: GPL-3.0-only
"""Wrapper around the standalone C11 stable-engine offline replay simulator."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Callable

from osu_rep_convert.beatmaps import find_beatmap_by_md5, is_protected_game_dir
from osu_rep_convert.mod_policy import HD, NF, V2, format_mod_names, resolve_stable_target_mods
from osu_rep_convert.osr import DEFAULT_STABLE_VERSION, V1_OVERFLOW_MESSAGE, Replay

ENGINE_TIMEOUT = 120


def engine_executable() -> Path:
    name = 'stable-engine.exe' if sys.platform == 'win32' else 'stable-engine'
    return Path(__file__).resolve().parent / 'bin' / name


@dataclass(frozen=True)
class SimulationResult:
    stats: tuple[int, ...]
    failed: bool
    objects: int
    spinners: int
    accuracy: float


@dataclass(frozen=True)
class StableConversionResult:
    output_path: Path
    stats: tuple[int, ...]
    mods: int
    mod_label: str
    target: str


def simulate(replay: Replay, beatmap_path: Path, mods: int, version: int) -> SimulationResult:
    """Run stable-engine on a replay's decompressed frames and return structured results."""
    exe = engine_executable()
    if not exe.is_file():
        raise FileNotFoundError(f'缺少 Stable 判分引擎：{exe}。请先运行 python build.py stable-engine。')
    if not replay.beatmap_hash:
        raise ValueError('回放缺少谱面 MD5。')
    frames = replay.decompress_frames()
    if not frames:
        raise ValueError('回放操作帧为空。')

    kwargs: dict = {
        'input': frames,
        'stdout': subprocess.PIPE,
        'stderr': subprocess.PIPE,
        'timeout': ENGINE_TIMEOUT,
        'check': False,
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

    try:
        proc = subprocess.run(
            [str(exe), str(beatmap_path), replay.beatmap_hash.lower(), str(mods), str(version)],
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f'判分引擎超过 {ENGINE_TIMEOUT} 秒未返回。') from exc

    if proc.returncode != 0:
        err_text = proc.stderr.decode('utf-8', 'replace').strip()
        if err_text == 'V1_SCORE_OVERFLOW':
            raise OverflowError(V1_OVERFLOW_MESSAGE)
        raise RuntimeError(err_text or f'判分引擎异常退出（代码 {proc.returncode}）。')

    data = json.loads(proc.stdout.decode('utf-8'))
    s = data['Score']
    stats = (
        int(s['Count300']), int(s['Count100']), int(s['Count50']),
        int(s['CountGeki']), int(s['CountKatu']), int(s['CountMiss']),
        int(s['Score']), int(s['Combo']), int(bool(s['PerfectCombo'])),
    )
    return SimulationResult(
        stats=stats,
        failed=bool(data['Failed']),
        objects=int(data['Objects']),
        spinners=int(data['Spinners']),
        accuracy=float(s.get('Accuracy', 1.0)),
    )


def convert_to_stable(
    replay: Replay,
    output_dir: Path,
    target: str,
    *,
    username: str | None = None,
    append_nf: bool = False,
    nf: bool | None = None,
    hd: bool | None = None,
    rate_mod: str | None = None,
    beatmap_path: Path | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> StableConversionResult:
    """Convert a Lazer or Stable osu!standard replay into a verified Stable .osr."""
    if not output_dir.is_dir():
        raise ValueError('请选择已存在的输出文件夹。')
    if is_protected_game_dir(output_dir):
        raise ValueError('请选择游戏谱面目录以外的输出文件夹。')

    target_mods = resolve_stable_target_mods(
        replay, target, append_nf=append_nf, nf=nf, hd=hd, rate_mod=rate_mod
    )
    report = on_stage or (lambda _msg: None)

    with TemporaryDirectory(prefix='orc-stable-') as scratch:
        report('正在按 MD5 查找完全匹配的谱面…')
        beatmap = find_beatmap_by_md5(
            replay.beatmap_hash or '',
            explicit_path=beatmap_path,
            scratch_dir=Path(scratch),
        )
        version = replay.version if replay.is_stable else DEFAULT_STABLE_VERSION

        orig_result: SimulationResult | None = None
        orig_target: str | None = None
        if replay.is_stable:
            orig_target = 'V2' if (replay.legacy_mods & V2) else 'V1'
            report(f'正在核对原生 Stable Score{orig_target} 成绩…')
            try:
                orig_result = simulate(replay, beatmap, replay.legacy_mods, version)
            except OverflowError:
                if target == 'V1':
                    raise
                raise ValueError('原生 V1 的重算分数超过 int32 上限，无法与源成绩核对。') from None
            if orig_result.failed or orig_result.stats != replay.stats:
                raise ValueError(
                    f'Stable Score{orig_target} 原成绩未能由原 Mod 完整重现，已停止保存。'
                )

        report(f'正在按 Stable Score{target} 判定并计算…')
        if orig_result is not None and target_mods == replay.legacy_mods:
            result = orig_result
        else:
            result = simulate(replay, beatmap, target_mods, version)

        observed = sum(replay.stats[:3]) + replay.stats[5]
        if observed != result.objects:
            raise ValueError(f'源回放记录了 {observed} 个物件判定，谱面共有 {result.objects} 个。')
        if result.failed:
            raise ValueError('回放按目标规则计算未通过。')

        if orig_result is not None and orig_target == target and target_mods != replay.legacy_mods:
            same_judgements = result.stats[:6] + result.stats[7:] == orig_result.stats[:6] + orig_result.stats[7:]
            same_v2_mult = ((target_mods ^ replay.legacy_mods) & HD) == 0
            if not same_judgements or (target == 'V2' and same_v2_mult and result.stats[6] != orig_result.stats[6]):
                raise ValueError('修改模组后的判定、连击或 ScoreV2 总分出现意外差异，已停止保存。')

        report('正在保存新的 Stable 回放…')
        suffix_nf = '_nf' if (target_mods & NF) and not (replay.legacy_mods & NF) else ''
        out_name = f'{replay.path.stem}_stable_{target.lower()}{suffix_nf}.osr'
        out_path = replay.save_stable(
            output_dir / out_name,
            result.stats,
            target_mods,
            username=username,
            unique=True,
        )
        return StableConversionResult(
            output_path=out_path,
            stats=result.stats,
            mods=target_mods,
            mod_label=f'Score{target} · {format_mod_names(target_mods)}',
            target=target,
        )
