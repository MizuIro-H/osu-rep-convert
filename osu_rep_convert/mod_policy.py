# SPDX-License-Identifier: GPL-3.0-only
"""Stable <-> Lazer mod bitmask validation and transformation policy."""

from __future__ import annotations

from osu_rep_convert.osr import RATE_MODS, Replay

NF, EZ, HD, HR, SD, DT, HT, NC, FL, SO, PF, V2 = (
    1 << i for i in (0, 1, 3, 4, 5, 6, 8, 9, 10, 12, 14, 29)
)
BITS = {
    'NF': NF, 'EZ': EZ, 'HD': HD, 'HR': HR, 'SD': SD, 'DT': DT,
    'HT': HT, 'NC': NC | DT, 'FL': FL, 'SO': SO, 'PF': PF | SD,
}
ALLOWED_MASK = V2
for _bit in BITS.values():
    ALLOWED_MASK |= _bit

DEFAULTS = {
    'EZ': {'retries': 2},
    'HD': {'only_fade_approach_circles': False},
    'DT': {'speed_change': 1.5, 'adjust_pitch': False},
    'NC': {'speed_change': 1.5, 'adjust_pitch': True},
    'HT': {'speed_change': 0.75, 'adjust_pitch': False},
    'FL': {'follow_delay': 120, 'size_multiplier': 1, 'combo_based_size': True},
    'PF': {'restart': True},
    'SD': {'fail_on_slider_tail': False, 'restart': False},
}
REASONS = {
    'CL': 'Classic 的滑条、锁判与血量设置无法用单个 Stable Mod 位无损表示',
    'DA': 'Stable 回放头无法保存自定义 AR、OD、CS 或 HP',
    'DC': 'Stable 没有 Daycore 的独立标志',
    'WU': 'Stable 无法表示逐渐加速',
    'WD': 'Stable 无法表示逐渐减速',
    'AS': 'Stable 无法表示自适应倍速',
    'MR': '当前 standard 后端不支持镜像回放映射',
    'RX': 'Relax 需要自动按键模拟，离线后端未启用此控制器',
    'AP': 'Autopilot 需要自动瞄准模拟，离线后端未启用此控制器',
    'AT': '离线后端未启用自动游玩控制器',
    'CN': '离线后端未启用 Cinema 控制器',
    'TD': '当前未开放触屏标记映射',
}
LEGACY_NAMES = {2: 'TD', 7: 'RX', 11: 'AT', 13: 'AP', 21: 'RD', 22: 'CN', 23: 'TP'}
PASS_RANKS = {'D', 'C', 'B', 'A', 'S', 'SH', 'X', 'XH'}
MIN_STABLE_VERSION = 20140721


def format_mod_names(bits: int) -> str:
    shown = [name for name, mask in BITS.items() if (bits & mask) == mask]
    if 'NC' in shown:
        shown.remove('DT')
    if 'PF' in shown:
        shown.remove('SD')
    return ' + '.join(shown) or 'NM'


def format_replay_mods(replay: Replay) -> str:
    if replay.is_stable:
        parts = [format_mod_names(replay.legacy_mods)]
        unknown = replay.legacy_mods & ~ALLOWED_MASK
        if unknown:
            labels = [LEGACY_NAMES.get(i, f'bit{i}') for i in range(32) if unknown & (1 << i)]
            if parts == ['NM']:
                parts = labels
            else:
                parts.extend(labels)
        if replay.legacy_mods & V2:
            parts.append('SV2')
        return ' + '.join(parts)
    acronyms = [mod['acronym'] for mod in replay.old_mods]
    return ' + '.join(acronyms) if acronyms else 'NM'


def _check_mod_settings(name: str, settings: object) -> None:
    if not isinstance(settings, dict):
        raise ValueError(f'{name} 的 settings 必须是对象。')
    defaults = DEFAULTS.get(name, {})
    for key, actual in settings.items():
        if key not in defaults:
            raise ValueError(f'{name}.{key} 没有已确认的 Stable 默认映射。')
        expected = defaults[key]
        if isinstance(actual, bool) != isinstance(expected, bool) or actual != expected:
            raise ValueError(
                f'{name}.{key} = {actual!r} 无法无损写入 Stable，支持的默认值为 {expected!r}。'
            )


def resolve_stable_target_mods(
    replay: Replay,
    target: str,
    *,
    append_nf: bool = False,
    nf: bool | None = None,
    hd: bool | None = None,
    rate_mod: str | None = None,
) -> int:
    """Validate source mods and compute the target Stable legacy mod bitmask."""
    if replay.mode != 0:
        raise ValueError('Stable 离线重算仅支持 osu!standard。')
    if target not in ('V1', 'V2'):
        raise ValueError('请选择 Stable ScoreV1 或 ScoreV2。')

    bits = replay.legacy_mods
    if replay.is_stable:
        if replay.version < MIN_STABLE_VERSION:
            raise ValueError('此 Stable 回放版本过旧，不受支持。')
    else:
        meta = replay.info or {}
        rank = str(meta.get('rank', '')).upper()
        if meta.get('passed') is False or rank == 'F':
            raise ValueError('源回放记录为失败，不能生成通过成绩。')
        if rank not in PASS_RANKS and meta.get('passed') is not True:
            raise ValueError('Lazer 元数据缺少可确认的通过状态，不能导出通过成绩。')
        listed = meta.get('mods', [])
        if not isinstance(listed, list):
            raise ValueError('Lazer Mod 列表无效。')
        seen: set[str] = set()
        mapped = 0
        for mod in listed:
            if not isinstance(mod, dict) or not isinstance(mod.get('acronym'), str):
                raise ValueError('Lazer Mod 记录缺少有效缩写。')
            name = mod['acronym']
            if name == 'V2':
                if (
                    name in seen
                    or mod.get('settings', {}) != {}
                    or set(mod) - {'acronym', 'settings'}
                    or not (bits & V2)
                ):
                    raise ValueError('Lazer V2 标志重复、含设置或与回放头不符。')
                seen.add(name)
                continue
            if name not in BITS:
                reason = REASONS.get(name, '没有可用的 Stable standard 默认判定映射')
                raise ValueError(f'{name}：{reason}。')
            if name in seen or set(mod) - {'acronym', 'settings'}:
                raise ValueError(f'{name} 重复或携带无法映射的额外字段。')
            _check_mod_settings(name, mod.get('settings', {}))
            seen.add(name)
            mapped |= BITS[name]
        if {'NC', 'DT'} <= seen or {'SD', 'PF'} <= seen:
            raise ValueError('Lazer 同时指定了互斥的独立 Mod（NC/DT 或 PF/SD）。')
        if (bits & ~V2) != mapped:
            raise ValueError(f'回放头的 Mod 位 {bits & ~V2:#x} 与 Lazer 元数据 {mapped:#x} 不符。')
        bits = mapped | V2

    if bits & ~ALLOWED_MASK:
        unknown = bits & ~ALLOWED_MASK
        labels = [LEGACY_NAMES.get(i, f'bit {i}') for i in range(32) if unknown & (1 << i)]
        detail = '、'.join(f'{k}（{REASONS.get(k, "当前后端不能可靠模拟")}）' for k in labels)
        raise ValueError('未支持的 Stable Mod：' + detail)
    if (bits & NC and not bits & DT) or (bits & PF and not bits & SD):
        raise ValueError('Stable 回放缺少 NC 所需的 DT 位或 PF 所需的 SD 位。')

    if hd is not None:
        bits = (bits | HD) if hd else (bits & ~HD)
    if rate_mod is not None:
        if rate_mod not in RATE_MODS:
            raise ValueError('倍速切换仅支持 DT 或 NC。')
        if not (bits & DT):
            raise ValueError('仅支持已有 DT 或 NC 的回放在这两种模组间切换。')
        bits = (bits | DT) & ~NC
        if rate_mod == 'NC':
            bits |= NC
    if nf is not None:
        bits = (bits | NF) if nf else (bits & ~NF)
    elif append_nf:
        bits |= NF

    for a, b, label in ((EZ, HR, 'EZ / HR'), (HT, DT, 'HT / DT 或 NC'), (NF, SD, 'NF / SD 或 PF')):
        if (bits & a) and (bits & b):
            raise ValueError(f'{label} 不能同时使用。')

    return (bits | V2) if target == 'V2' else (bits & ~V2)
