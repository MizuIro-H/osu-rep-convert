# SPDX-License-Identifier: GPL-3.0-only
"""Stable has one bit per mod, and no space for custom Lazer settings."""
NF, EZ, HD, HR, SD, DT, HT, NC, FL, SO, PF, V2 = (1 << i for i in (0, 1, 3, 4, 5, 6, 8, 9, 10, 12, 14, 29))
BITS = dict(NF=NF, EZ=EZ, HD=HD, HR=HR, SD=SD, DT=DT, HT=HT, NC=NC|DT,
            FL=FL, SO=SO, PF=PF|SD)
ALLOWED = V2
for bit in BITS.values():
    ALLOWED |= bit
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
    'CL': 'Classic 的滑条、锁判与血量设置无法用 Stable SV2 的一个 Mod 位表示',
    'DA': 'Stable 回放头无法保存自定义 AR、OD、CS 或 HP',
    'DC': 'Stable 没有 Daycore 的独立标志',
    'WU': 'Stable 无法表示逐渐加速', 'WD': 'Stable 无法表示逐渐减速',
    'AS': 'Stable 无法表示自适应倍速',
    'MR': '此 standard 后端没有对应的 Stable 镜像回放映射',
    'RX': 'Relax 需要模拟自动按键，离线入口没有启用此控制器',
    'AP': 'Autopilot 需要模拟自动瞄准，离线入口没有启用此控制器',
    'AT': '离线入口没有自动游玩控制器', 'CN': '离线入口没有 Cinema 播放控制器',
    'TD': '当前仅支持已确认的鼠标和按键回放路径，未开放触屏标记',
}
LEGACY_NAMES = {2:'TD', 7:'RX', 11:'AT', 13:'AP', 21:'RD', 22:'CN', 23:'TP'}
def names(bits):
    shown = [name for name, mask in BITS.items() if bits & mask == mask]
    if 'NC' in shown:
        shown.remove('DT')
    if 'PF' in shown:
        shown.remove('SD')
    return ' + '.join(shown) or 'NM'

def check_settings(name, settings):
    if not isinstance(settings, dict):
        raise ValueError(f'{name} 的 settings 必须是对象。')
    defaults = DEFAULTS.get(name, {})
    for key, actual in settings.items():
        if key not in defaults:
            raise ValueError(f'{name}.{key} 没有已确认的 Stable 默认映射。')
        expect = defaults[key]
        if isinstance(actual, bool) != isinstance(expect, bool) or actual != expect:
            raise ValueError(f'{name}.{key} = {actual!r} 无法无损写入 Stable，支持的默认值为 {expect!r}。')

def target_mods(replay, append_nf, target):
    if target not in ('V1', 'V2'):
        raise ValueError('请选择 Stable ScoreV1 或 ScoreV2。')
    bits = replay.mods
    if replay.metadata is None:
        if replay.version < 20190510:
            raise ValueError('此 Stable 版本使用旧转盘或回放判定，当前后端不能可靠重算。')
    else:
        meta = replay.metadata
        if meta.get('passed') is False or str(meta.get('rank', '')).upper() == 'F':
            raise ValueError('源回放记录为失败，不能追加 NF 生成通过成绩。')
        rank = str(meta.get('rank', '')).upper()
        if rank not in {'D','C','B','A','S','SH','X','XH'} and meta.get('passed') is not True:
            raise ValueError('Lazer 元数据缺少可确认的通过状态，不能导出通过成绩。')
        listed = meta.get('mods', [])
        if not isinstance(listed,list):
            raise ValueError('Lazer Mod 列表无效。')
        seen = set()
        mapped = 0
        for mod in listed:
            if not isinstance(mod,dict) or not isinstance(mod.get('acronym'),str):
                raise ValueError('Lazer Mod 记录缺少有效缩写。')
            name = mod['acronym']
            if name == 'V2':
                if name in seen or mod.get('settings', {}) != {} or set(mod) - {'acronym','settings'} or not bits & V2:
                    raise ValueError('Lazer V2 标志重复、含设置或与回放头不符。')
                seen.add(name)
                continue
            if name not in BITS:
                reason = REASONS.get(name, '没有可用的 Stable standard 默认判定映射')
                raise ValueError(f'{name}：{reason}。')
            if name in seen or set(mod) - {'acronym', 'settings'}:
                raise ValueError(f'{name} 重复或携带无法映射的额外字段。')
            check_settings(name, mod.get('settings', {}))
            seen.add(name)
            mapped |= BITS[name]
        if {'NC','DT'} <= seen or {'SD','PF'} <= seen:
            raise ValueError('Lazer 同时指定了互斥的独立 Mod（NC/DT 或 PF/SD）。')
        if bits & ~V2 != mapped:
            raise ValueError(f'回放头的 Mod 位 {bits & ~V2:#x} 与 Lazer 元数据 {mapped:#x} 不符。')
        bits = mapped | V2
    if bits & ~ALLOWED:
        unknown = bits & ~ALLOWED
        labels = [LEGACY_NAMES.get(i, f'bit {i}') for i in range(32) if unknown & (1 << i)]
        raise ValueError('未支持的 Stable Mod：' + '、'.join(f'{k}（{REASONS.get(k, "当前后端不能可靠模拟")}）' for k in labels))
    if bits & NC and not bits & DT or bits & PF and not bits & SD:
        raise ValueError('Stable 回放缺少 NC 所需的 DT 位或 PF 所需的 SD 位。')
    if append_nf:
        bits |= NF
    for a,b,label in ((EZ,HR,'EZ / HR'),(HT,DT,'HT / DT 或 NC'),(NF,SD,'NF / SD 或 PF')):
        if bits & a and bits & b:
            raise ValueError(f'{label} 不能同时使用。')
    return (bits | V2) if target == 'V2' else (bits & ~V2)

