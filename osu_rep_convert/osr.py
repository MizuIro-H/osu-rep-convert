# SPDX-License-Identifier: GPL-3.0-only
"""Unified binary codec and metadata editor for osu! Stable and Lazer .osr files."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import struct
import sys
from tempfile import NamedTemporaryFile

NO_FAIL_LEGACY_BIT = 1 << 0
HD_LEGACY_BIT = 1 << 3
SD_LEGACY_BIT = 1 << 5
DT_LEGACY_BIT = 1 << 6
NC_LEGACY_BIT = 1 << 9
PF_LEGACY_BIT = 1 << 14
SCORE_V2_LEGACY_BIT = 1 << 29

RATE_MODS = ('DT', 'NC')
LAZER_FIRST_VERSION = 30000000
LAZER_WITH_METADATA = 30000001
LAZER_MULTIPLIER_V2_VERSION = 30000017
_LAZER_V2_HD_TIMING_MODS = frozenset({'WG', 'GR', 'DF', 'RP', 'DP'})
STABLE_ONLINE_ID_INT32 = 20121008
STABLE_ONLINE_ID_INT64 = 20140721
DEFAULT_STABLE_VERSION = 20260101
DOTNET_EPOCH = datetime(1, 1, 1)

MAX_OSR_BYTES = 32 * 1024 * 1024
MAX_FRAME_BYTES = 64 * 1024 * 1024
MAX_META_BYTES = 2 * 1024 * 1024
V1_SCORE_LIMIT = 2_147_483_647
V1_OVERFLOW_MESSAGE = 'ScoreV1 重算总分超过 .osr 的上限 2,147,483,647，未写出回放。可改选 ScoreV2 重新计算。'

STAT_FMT = '<6HiHB'
STAT_SIZE = struct.calcsize(STAT_FMT)

COMMON_LEGACY_MODS = {
    0: 'NF', 1: 'EZ', 3: 'HD', 4: 'HR', 5: 'SD', 6: 'DT', 8: 'HT',
    9: 'NC', 10: 'FL', 11: 'AT', 14: 'PF', 22: 'CN',
}
RULESET_LEGACY_MODS = (
    {2: 'TD', 7: 'RX', 12: 'SO', 13: 'AP'},
    {7: 'RX'},
    {7: 'RX'},
    {15: '4K', 16: '5K', 17: '6K', 18: '7K', 19: '8K', 20: 'FI',
     24: '9K', 25: 'DS', 26: '1K', 27: '3K', 28: '2K', 30: 'MR'},
)
LEGACY_HIT_RESULTS = (
    ('great', 'ok', 'meh', None, None, 'miss'),
    ('great', 'ok', None, 'large_bonus', 'large_bonus', 'miss'),
    ('great', 'large_tick_hit', 'small_tick_hit', None, 'small_tick_miss', 'miss'),
    ('great', 'ok', 'meh', 'perfect', 'good', 'miss'),
)


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def read(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise ValueError('回放文件提前结束或数据长度无效。')
        value = self.data[self.pos:self.pos + count]
        self.pos += count
        return value

    def unpack(self, fmt: str):
        values = struct.unpack(fmt, self.read(struct.calcsize(fmt)))
        return values[0] if len(values) == 1 else values

    def read_string(self) -> str | None:
        tag = self.unpack('<B')
        if tag == 0:
            return None
        if tag != 11:
            raise ValueError(f'回放包含无法识别的字符串标记：{tag}。')
        size = 0
        for shift in range(0, 35, 7):
            b = self.unpack('<B')
            size |= (b & 0x7F) << shift
            if not b & 0x80:
                return self.read(size).decode('utf-8')
        raise ValueError('回放的字符串长度无效。')

    def read_blob(self) -> bytes | None:
        length = self.unpack('<i')
        if length < 0:
            return None
        if length > MAX_OSR_BYTES:
            raise ValueError('回放数据块超过大小上限。')
        return self.read(length)


def write_string(out: io.BytesIO, value: str | None) -> None:
    if value is None:
        out.write(b'\x00')
        return
    encoded = value.encode('utf-8')
    out.write(b'\x0b')
    size = len(encoded)
    while size >= 0x80:
        out.write(bytes([(size & 0x7F) | 0x80]))
        size >>= 7
    out.write(bytes([size]))
    out.write(encoded)


def write_blob(out: io.BytesIO, blob: bytes | None) -> None:
    if blob is None:
        out.write(struct.pack('<i', -1))
    else:
        out.write(struct.pack('<i', len(blob)))
        out.write(blob)


def read_uleb128_string(data: bytes, offset: int) -> str:
    """Read a 0x0B-prefixed ULEB128 UTF-8 string from a binary buffer (e.g. osu!.db)."""
    if offset >= len(data):
        raise ValueError('字符串偏移越界。')
    tag = data[offset]
    if tag == 0:
        return ''
    if tag != 11:
        raise ValueError(f'无法识别的字符串标记：{tag}。')
    pos = offset + 1
    size = 0
    for shift in range(0, 35, 7):
        if pos >= len(data):
            raise ValueError('字符串长度提前结束。')
        b = data[pos]
        pos += 1
        size |= (b & 0x7F) << shift
        if not b & 0x80:
            end = pos + size
            if end > len(data):
                raise ValueError('字符串内容提前结束。')
            return data[pos:end].decode('utf-8')
    raise ValueError('字符串长度无效。')


def lzma_compress_for_osu(payload: bytes) -> bytes:
    """Compress payload into the LZMA-alone format expected by osu! encoders."""
    filters = [{
        'id': lzma.FILTER_LZMA1,
        'dict_size': 1 << 21,
        'lc': 3,
        'lp': 0,
        'pb': 2,
        'nice_len': 255,
    }]
    result = bytearray(lzma.compress(payload, format=lzma.FORMAT_ALONE, filters=filters))
    result[5:13] = struct.pack('<Q', len(payload))
    return bytes(result)


def lzma_decompress_bounded(blob: bytes, limit: int) -> bytes:
    """Decompress an LZMA-alone blob with strict upper-bound enforcement."""
    if len(blob) < 13:
        raise ValueError('LZMA 数据不完整。')
    declared = int.from_bytes(blob[5:13], 'little')
    unknown = declared == (1 << 64) - 1
    if not unknown and declared > limit:
        raise ValueError('解压后的数据超过大小上限。')
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=128 * 1024 * 1024)
    max_len = (limit + 1) if unknown else min(declared, sys.maxsize)
    try:
        raw = decoder.decompress(blob, max_length=max_len)
    except lzma.LZMAError:
        if unknown:
            raise
        # Newer liblzma (e.g. CPython 3.12.10 on Windows) rejects FORMAT_ALONE streams
        # that declare a known uncompressed size while still carrying an EOS marker.
        # Retry with the unknown-size header and enforce the original declared length.
        patched = blob[:5] + b'\xff' * 8 + blob[13:]
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=128 * 1024 * 1024)
        raw = decoder.decompress(patched, max_length=declared + 1)
        if len(raw) != declared or not decoder.eof:
            raise ValueError('LZMA 数据长度不符。')
        return raw
    if unknown:
        if len(raw) > limit or not decoder.eof:
            raise ValueError('LZMA 数据超过上限或不完整。')
    elif len(raw) != declared:
        raise ValueError('LZMA 数据长度不符。')
    return raw


def replay_datetime(timestamp_ticks: int) -> datetime:
    """Convert .NET DateTime UTC ticks (100 ns units) to a naive UTC datetime."""
    return DOTNET_EPOCH + timedelta(microseconds=timestamp_ticks // 10)


def lazer_hash(username: str | None, local_time: datetime, offset_minutes: int) -> str:
    sign = '+' if offset_minutes >= 0 else '-'
    hours, mins = divmod(abs(offset_minutes), 60)
    stamp = f'{local_time:%m/%d/%Y %H:%M:%S} {sign}{hours:02d}:{mins:02d}'
    return hashlib.md5(f'lazer-{username or ""}-{stamp}'.encode('utf-8')).hexdigest()


def infer_lazer_hash(
    username: str | None,
    timestamp_ticks: int,
    old_hash: str | None,
    old_username: str | None,
) -> str:
    """Infer the original timezone offset from a Lazer replay hash when renaming."""
    if not old_hash:
        raise ValueError('回放缺少原始哈希，不能保存改名。')
    target_hash = old_hash.lower()
    stored_time = replay_datetime(timestamp_ticks)
    for minutes in range(-12 * 60, 14 * 60 + 1, 15):
        if lazer_hash(old_username, stored_time, minutes) == target_hash:
            return lazer_hash(username, stored_time, minutes)
        try:
            local_time = stored_time + timedelta(minutes=minutes)
        except OverflowError:
            continue
        if lazer_hash(old_username, local_time, minutes) == target_hash:
            return lazer_hash(username, local_time, minutes)
    raise ValueError('无法根据原哈希推断 lazer 回放的时区，不能保存改名。')


def write_replay_atomic(destination: Path, data: bytes | memoryview, *, unique: bool = False) -> Path:
    """Write output to a sibling temp file first, then atomically publish it."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with NamedTemporaryFile(dir=destination.parent, prefix='.orc-', suffix='.tmp', delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(data)
        if not unique:
            temp_path.replace(destination)
            return destination
        for number in range(1, 10001):
            candidate = destination if number == 1 else destination.with_stem(f'{destination.stem}_{number}')
            try:
                if os.name == 'nt':
                    temp_path.rename(candidate)
                else:
                    os.link(temp_path, candidate)
                return candidate
            except FileExistsError:
                continue
        raise FileExistsError('找不到空闲的输出文件名。')
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _lazer_hd_mult(mode: int, is_v2_calc: bool, settings: dict, other_acrs: set[str]) -> Decimal:
    if mode == 0:
        if is_v2_calc:
            if 'BL' in other_acrs:
                return Decimal('1')
            value = Decimal('1.04')
            if settings.get('only_fade_approach_circles') is True:
                value -= Decimal('0.02')
            if other_acrs & _LAZER_V2_HD_TIMING_MODS:
                value -= Decimal('0.02')
            return value
        return Decimal('1.06') if not settings.get('only_fade_approach_circles') else Decimal('1')
    if mode in (1, 2):
        return Decimal('1.06') if not settings or all(not v for v in settings.values()) else Decimal('1')
    return Decimal('1')


def _lazer_cl_mult(mode: int, is_v2_calc: bool, settings: dict) -> Decimal:
    if mode == 0:
        if is_v2_calc:
            return Decimal('0.985') if settings.get('classic_note_lock') is True else Decimal('0.96')
        return Decimal('0.96')
    return Decimal('0.96') if not is_v2_calc else Decimal('1')


def compute_mod_score_ratio(
    replay: Replay,
    *,
    hd: bool,
    nf: bool,
    cl: bool,
) -> tuple[Decimal, Decimal]:
    """Return exact (numerator, denominator) score ratio for toggling HD/NF/CL.

    Matches the replay's own client, ruleset, and scoring version:
    - Stable ScoreV1: HD 1.06 (std/taiko/catch), NF 0.5
    - Stable ScoreV2: HD 1.06 (std/taiko; catch/mania 1.0), NF 1.0
    - Lazer < 30000017: HD 1.06 (std/taiko/catch), NF 0.5, CL 0.96
    - Lazer >= 30000017 (std V2 calc): HD 1.04 (-0.02 only_fade / timing mods; 1.0 w/ BL),
      NF 0.5, CL 0.96 (0.985 w/ classic_note_lock)
    """
    num = Decimal('1')
    den = Decimal('1')

    if replay.is_stable:
        is_v2 = bool(replay.legacy_mods & SCORE_V2_LEGACY_BIT)
        if is_v2:
            hd_mult = Decimal('1.06') if replay.mode in (0, 1) else Decimal('1')
            nf_mult = Decimal('1')
        else:
            hd_mult = Decimal('1.06') if replay.mode in (0, 1, 2) else Decimal('1')
            nf_mult = Decimal('0.5')
        if hd != replay.hd:
            if hd:
                num *= hd_mult
            else:
                den *= hd_mult
        if nf != replay.nf:
            if nf:
                num *= nf_mult
            else:
                den *= nf_mult
        return num, den

    is_v2_calc = replay.version >= LAZER_MULTIPLIER_V2_VERSION
    other_acrs = {m['acronym'] for m in replay.old_mods}
    hd_mod = next((m for m in replay.old_mods if m['acronym'] == 'HD'), None)
    cl_mod = next((m for m in replay.old_mods if m['acronym'] == 'CL'), None)

    if nf != replay.nf:
        nf_mult = Decimal('0.5')
        if nf:
            num *= nf_mult
        else:
            den *= nf_mult

    if hd != replay.hd:
        if hd:
            num *= _lazer_hd_mult(replay.mode, is_v2_calc, {}, other_acrs)
        else:
            old_settings = hd_mod.get('settings') if isinstance(hd_mod, dict) and isinstance(hd_mod.get('settings'), dict) else {}
            den *= _lazer_hd_mult(replay.mode, is_v2_calc, old_settings, other_acrs)

    if cl != replay.cl:
        if cl:
            num *= _lazer_cl_mult(replay.mode, is_v2_calc, {})
        else:
            old_settings = cl_mod.get('settings') if isinstance(cl_mod, dict) and isinstance(cl_mod.get('settings'), dict) else {}
            den *= _lazer_cl_mult(replay.mode, is_v2_calc, old_settings)

    return num, den


def patch_timestamp_bytes(raw: bytes, timestamp_at: int, timestamp_ticks: int) -> bytes:
    buf = bytearray(raw)
    struct.pack_into('<q', buf, timestamp_at, timestamp_ticks)
    return bytes(buf)


def encode_stable_bytes(
    *,
    mode: int,
    version: int,
    beatmap_hash: str,
    username: str | None,
    stats: tuple[int, ...],
    mods: int,
    hp: str,
    timestamp: int,
    frames: bytes,
) -> bytes:
    """Serialize a local Stable .osr copying the compressed frame payload verbatim."""
    if not (mods & SCORE_V2_LEGACY_BIT):
        score_val = stats[6]
        if type(score_val) is not int or not 0 <= score_val <= V1_SCORE_LIMIT:
            raise ValueError(V1_OVERFLOW_MESSAGE if score_val > V1_SCORE_LIMIT else '无效的 ScoreV1 总分。')
    encoded_stats = struct.pack(STAT_FMT, *stats)
    user_str = username or ''
    kind = b'orc-local-SV2\0' if mods & SCORE_V2_LEGACY_BIT else b'orc-local-SV1\0'
    out_id = io.BytesIO()
    write_string(out_id, beatmap_hash)
    write_string(out_id, user_str)
    local_hash = hashlib.md5(
        kind + out_id.getvalue() + struct.pack('<qI', timestamp, mods) + encoded_stats + frames
    ).hexdigest()

    out = io.BytesIO()
    out.write(struct.pack('<Bi', mode, version))
    write_string(out, beatmap_hash)
    write_string(out, user_str)
    write_string(out, local_hash)
    out.write(encoded_stats)
    out.write(struct.pack('<I', mods))
    write_string(out, hp)
    out.write(struct.pack('<qi', timestamp, len(frames)))
    out.write(frames)
    out.write(struct.pack('<q', 0))
    return out.getvalue()


@dataclass
class Replay:
    path: Path
    data: bytes
    mode: int
    version: int
    beatmap_hash: str | None
    username: str | None
    replay_hash: str | None
    stats: tuple[int, ...]
    legacy_mods: int
    life_bar: str | None
    timestamp: int
    frames: bytes
    online_id: int
    info: dict | None
    old_mods: list[dict]
    newline: str
    # Byte offsets for surgical metadata-preserving edits
    name_start: int
    name_end: int
    hash_end: int
    score_at: int
    mods_at: int
    timestamp_at: int
    tail_at: int
    stable_id_size: int

    @classmethod
    def open(cls, source: Path) -> Replay:
        with source.open('rb') as f:
            data = f.read(MAX_OSR_BYTES + 1)
        if len(data) > MAX_OSR_BYTES:
            raise ValueError('仅支持 32 MiB 以内的 .osr 文件。')
        return cls.from_bytes(data, path=source)

    @classmethod
    def from_bytes(cls, data: bytes, path: Path | None = None) -> Replay:
        reader = _Reader(data)
        mode = reader.unpack('<B')
        version = reader.unpack('<i')
        if mode not in range(4) or version < 20000000 or version == LAZER_FIRST_VERSION:
            raise ValueError(f'不支持此回放格式（玩法 {mode}，版本 {version}）。')
        is_stable = version < LAZER_WITH_METADATA

        beatmap_hash = reader.read_string()
        name_start = reader.pos
        username = reader.read_string()
        name_end = reader.pos
        replay_hash = reader.read_string()
        hash_end = reader.pos
        stats = reader.unpack(STAT_FMT)
        score_at = hash_end + 12
        mods_at = score_at + 7
        legacy_mods = reader.unpack('<I')
        life_bar = reader.read_string()
        timestamp_at = reader.pos
        timestamp = reader.unpack('<q')
        frames = reader.read_blob()
        tail_at = reader.pos

        stable_id_size = 0
        online_id = 0
        info: dict | None = None
        old_mods: list[dict] = []
        newline = '\n'
        if is_stable:
            if version >= STABLE_ONLINE_ID_INT64:
                stable_id_size = 8
                online_id = reader.unpack('<q')
            elif version >= STABLE_ONLINE_ID_INT32:
                stable_id_size = 4
                online_id = reader.unpack('<i')
        else:
            online_id = reader.unpack('<q')
            payload = reader.read_blob()
            if not payload or len(payload) < 13:
                raise ValueError('缺少 lazer 成绩元数据。')
            if reader.pos != len(data):
                raise ValueError('lazer 成绩元数据之后还有无法识别的内容。')
            raw = lzma_decompress_bounded(payload, MAX_META_BYTES)
            info = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(info, dict):
                raise ValueError('无法读取 lazer 成绩元数据。')
            old_mods = info.get('mods') or []
            if not isinstance(old_mods, list) or any(
                not isinstance(mod, dict) or not isinstance(mod.get('acronym'), str)
                for mod in old_mods
            ):
                raise ValueError('无法读取 lazer 的模组列表。')
            if b'\r\n' in raw:
                newline = '\r\n'

        return cls(
            path=path or Path('<memory>.osr'),
            data=data,
            mode=mode,
            version=version,
            beatmap_hash=beatmap_hash,
            username=username,
            replay_hash=replay_hash,
            stats=stats,
            legacy_mods=legacy_mods,
            life_bar=life_bar,
            timestamp=timestamp,
            frames=frames or b'',
            online_id=online_id,
            info=info,
            old_mods=old_mods,
            newline=newline,
            name_start=name_start,
            name_end=name_end,
            hash_end=hash_end,
            score_at=score_at,
            mods_at=mods_at,
            timestamp_at=timestamp_at,
            tail_at=tail_at,
            stable_id_size=stable_id_size,
        )

    @property
    def is_stable(self) -> bool:
        return self.info is None

    @property
    def nf(self) -> bool:
        if self.is_stable:
            return bool(self.legacy_mods & NO_FAIL_LEGACY_BIT)
        return any(mod['acronym'] == 'NF' for mod in self.old_mods)

    @property
    def has_sudden_death(self) -> bool:
        if self.legacy_mods & (SD_LEGACY_BIT | PF_LEGACY_BIT):
            return True
        return not self.is_stable and any(mod['acronym'] in ('SD', 'PF') for mod in self.old_mods)

    @property
    def hd(self) -> bool:
        if self.is_stable:
            return bool(self.legacy_mods & HD_LEGACY_BIT)
        return any(mod['acronym'] == 'HD' for mod in self.old_mods)

    @property
    def cl(self) -> bool:
        return self.is_stable or any(mod['acronym'] == 'CL' for mod in self.old_mods)

    @property
    def rate_mod(self) -> dict | None:
        if self.is_stable:
            if self.legacy_mods & NC_LEGACY_BIT:
                return {'acronym': 'NC'}
            if self.legacy_mods & DT_LEGACY_BIT:
                return {'acronym': 'DT'}
            return None
        return next((mod for mod in self.old_mods if mod['acronym'] in RATE_MODS), None)

    def decompress_frames(self, limit: int = MAX_FRAME_BYTES) -> bytes:
        if not self.frames:
            raise ValueError('这份 .osr 只有成绩，没有操作帧。')
        return lzma_decompress_bounded(self.frames, limit)

    def check_destination(self, destination: Path) -> None:
        if self.path.resolve() == destination.resolve() or (
            destination.exists() and self.path.exists() and self.path.samefile(destination)
        ):
            raise ValueError('请选择另一个文件名，避免覆盖原始回放。')

    def _build_lazer_metadata(self, mod_bits: int, cl: bool) -> tuple[int, dict]:
        if not self.is_stable:
            raise ValueError('转换为 lazer 格式需要 Stable 回放。')
        if not self.frames:
            raise ValueError('该回放缺少操作帧，无法转换。')

        mod_bits &= ~SCORE_V2_LEGACY_BIT
        mapping = COMMON_LEGACY_MODS | RULESET_LEGACY_MODS[self.mode]
        unsupported = mod_bits & ~sum(1 << bit for bit in mapping)
        if unsupported:
            raise ValueError(f'Stable 回放包含无法转换的模组位 0x{unsupported:08X}。')

        acronyms = {acronym for bit, acronym in mapping.items() if mod_bits & (1 << bit)}
        for primary, companion, bit in (('NC', 'DT', 6), ('PF', 'SD', 5), ('CN', 'AT', 11)):
            if primary in acronyms:
                acronyms.discard(companion)
                mod_bits |= 1 << bit
        if cl:
            acronyms.add('CL')

        counts = struct.unpack_from('<6H', self.data, self.hash_end)
        statistics: dict[str, int] = {}
        for result, count in zip(LEGACY_HIT_RESULTS[self.mode], counts):
            if result is not None and count:
                statistics[result] = statistics.get(result, 0) + count

        info = {
            'online_id': -1,
            'user_id': -1,
            'mods': [{'acronym': acronym} for acronym in sorted(acronyms)],
            'statistics': statistics,
        }
        return mod_bits, info

    def save_edited(
        self,
        destination: Path,
        *,
        username: str | None,
        hd: bool,
        cl: bool,
        nf: bool | None = None,
        convert_to_lazer: bool = False,
        rate_mod: str | None = None,
        unique: bool = False,
    ) -> Path:
        if not unique:
            self.check_destination(destination)
        target_nf = self.nf if nf is None else nf
        if target_nf and self.has_sudden_death:
            raise ValueError('NF 与 SD / PF 不能同时使用。')
        original_rate_mod = self.rate_mod
        if rate_mod is not None and (original_rate_mod is None or rate_mod not in RATE_MODS):
            raise ValueError('仅支持已有 DT 或 NC 的回放在这两种模组间切换。')
        change_rate_mod = rate_mod is not None and rate_mod != original_rate_mod['acronym']

        out = io.BytesIO()
        data = self.data
        header = struct.pack('<Bi', self.mode, LAZER_WITH_METADATA) if convert_to_lazer else data[:5]
        out.write(header)
        out.write(data[5:self.name_start])
        if convert_to_lazer:
            write_string(out, username)
            write_string(out, lazer_hash(username, replay_datetime(self.timestamp), 0))
        elif username == self.username:
            out.write(data[self.name_start:self.hash_end])
        else:
            write_string(out, username)
            if self.is_stable:
                out.write(data[self.name_end:self.hash_end])
            else:
                write_string(out, infer_lazer_hash(username, self.timestamp, self.replay_hash, self.username))

        out.write(data[self.hash_end:self.score_at])
        score = struct.unpack_from('<i', data, self.score_at)[0]
        num, den = compute_mod_score_ratio(self, hd=hd, nf=target_nf, cl=cl)
        if num != den:
            score = (Decimal(score) * num / den).to_integral_value(rounding=ROUND_HALF_EVEN)
        if not -(1 << 31) <= score < (1 << 31):
            raise ValueError('调整后的分数超出了回放文件可保存的范围。')
        out.write(struct.pack('<i', int(score)))
        out.write(data[self.score_at + 4:self.mods_at])

        mod_bits = self.legacy_mods
        if hd != self.hd:
            mod_bits = (mod_bits | HD_LEGACY_BIT) if hd else (mod_bits & ~HD_LEGACY_BIT)
        if target_nf != self.nf:
            mod_bits = (mod_bits | NO_FAIL_LEGACY_BIT) if target_nf else (mod_bits & ~NO_FAIL_LEGACY_BIT)
        if change_rate_mod:
            mod_bits = (mod_bits | DT_LEGACY_BIT) & ~NC_LEGACY_BIT
            if rate_mod == 'NC':
                mod_bits |= NC_LEGACY_BIT
        if convert_to_lazer:
            mod_bits, info = self._build_lazer_metadata(mod_bits, cl)
        out.write(struct.pack('<I', mod_bits))
        out.write(data[self.mods_at + 4:self.tail_at])

        if self.is_stable and not convert_to_lazer:
            out.write(bytes(self.stable_id_size))
            out.write(data[self.tail_at + self.stable_id_size:])
        else:
            out.write(struct.pack('<q', -1))
            if not convert_to_lazer:
                info = dict(self.info, user_id=-1, online_id=-1)
                mods = list(self.old_mods)
                if change_rate_mod:
                    replacement = dict(original_rate_mod, acronym=rate_mod)
                    settings = replacement.get('settings')
                    if isinstance(settings, dict) and 'adjust_pitch' in settings:
                        replacement['settings'] = {k: v for k, v in settings.items() if k != 'adjust_pitch'}
                    mods = [replacement if mod is original_rate_mod else mod for mod in mods]
                changes: dict[str, bool] = {}
                if hd != self.hd:
                    changes['HD'] = hd
                if target_nf != self.nf:
                    changes['NF'] = target_nf
                if cl != self.cl:
                    changes['CL'] = cl
                if changes:
                    mods = [mod for mod in mods if mod['acronym'] not in changes]
                    mods.extend({'acronym': name} for name, enabled in changes.items() if enabled)
                if change_rate_mod or changes:
                    info['mods'] = mods
            metadata = json.dumps(info, indent=2, ensure_ascii=False).replace('\n', self.newline).encode('utf-8')
            write_blob(out, lzma_compress_for_osu(metadata))

        return write_replay_atomic(destination, out.getbuffer(), unique=unique)

    def build_stable_bytes(
        self,
        stats: tuple[int, ...],
        mods: int,
        *,
        username: str | None = None,
        hp: str = '',
    ) -> bytes:
        version = self.version if self.is_stable else DEFAULT_STABLE_VERSION
        if not self.beatmap_hash:
            raise ValueError('回放缺少谱面 MD5。')
        return encode_stable_bytes(
            mode=self.mode,
            version=version,
            beatmap_hash=self.beatmap_hash.lower(),
            username=self.username if username is None else username,
            stats=stats,
            mods=mods,
            hp=hp,
            timestamp=self.timestamp,
            frames=self.frames,
        )

    def save_stable(
        self,
        destination: Path,
        stats: tuple[int, ...],
        mods: int,
        *,
        username: str | None = None,
        unique: bool = True,
    ) -> Path:
        if not unique:
            self.check_destination(destination)
        expected_user = self.username if username is None else username
        payload = self.build_stable_bytes(stats, mods, username=expected_user)
        written = Replay.from_bytes(payload)
        if (
            written.stats != stats
            or written.legacy_mods != mods
            or written.frames != self.frames
            or (written.username or '') != (expected_user or '')
        ):
            raise RuntimeError('导出的成绩、模组、玩家名或输入帧与计算结果不一致。')
        return write_replay_atomic(destination, payload, unique=unique)
