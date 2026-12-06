#!/usr/bin/env python3
"""A standalone Tk desktop editor for osu! Stable and lazer .osr files."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic
from tkinter import BooleanVar, StringVar, Tk, Toplevel, filedialog, messagebox, ttk
from zipfile import BadZipFile, ZipFile


NO_FAIL_LEGACY_BIT = 1 << 0
HD_LEGACY_BIT = 1 << 3
DT_LEGACY_BIT = 1 << 6
NC_LEGACY_BIT = 1 << 9
SCORE_V2_LEGACY_BIT = 1 << 29
RATE_MODS = ('DT', 'NC')
LAZER_WITH_METADATA = 30000001
STABLE_ONLINE_ID_INT32 = 20121008
STABLE_ONLINE_ID_INT64 = 20140721
DOTNET_EPOCH = datetime(1, 1, 1)
RESCORE_TIMEOUT = 180

# Stable bit positions and their lazer mod acronyms. Target Practice and
# mania Random require additional data to reproduce their gameplay.
COMMON_LEGACY_MODS = {
    1: 'EZ', 3: 'HD', 4: 'HR', 5: 'SD', 6: 'DT', 8: 'HT',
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


class Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def read(self, count):
        value = self.data[self.pos:self.pos + count]
        if len(value) != count:
            raise ValueError('回放文件提前结束。')
        self.pos += count
        return value

    def unpack(self, fmt):
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def read_string(self):
        # osu! SerializationWriter writes a 0x0B string marker followed by
        # the .NET 7-bit-encoded UTF-8 byte length.
        tag = self.unpack('<B')
        if tag == 0:
            return None
        if tag != 11:
            raise ValueError(f'回放包含无法识别的字符串标记：{tag}。')
        size, shift = 0, 0
        while True:
            b = self.unpack('<B')
            size |= (b & 0x7f) << shift
            if not b & 0x80:
                break
            shift += 7
            if shift > 35:
                raise ValueError('回放的字符串长度无效。')
        return self.read(size).decode('utf-8')

    def read_blob(self):
        length = self.unpack('<i')
        if length < 0:
            return None
        return self.read(length)


def write_string(out, value):
    if value is None:
        out.write(b'\x00')
        return
    encoded = value.encode('utf-8')
    out.write(b'\x0b')
    size = len(encoded)
    while size >= 0x80:
        out.write(bytes([(size & 0x7f) | 0x80]))
        size >>= 7
    out.write(bytes([size]))
    out.write(encoded)


def write_blob(out, blob):
    if blob is None:
        out.write(struct.pack('<i', -1))
    else:
        out.write(struct.pack('<i', len(blob)))
        out.write(blob)


def lzma_compress_for_osu(payload):
    # Use the same LZMA-alone container and 2 MiB dictionary as the encoder.
    filters = [{'id': lzma.FILTER_LZMA1, 'dict_size': 1 << 21,
                'lc': 3, 'lp': 0, 'pb': 2, 'nice_len': 255}]
    result = bytearray(lzma.compress(payload, format=lzma.FORMAT_ALONE,
                                     filters=filters))
    # Python's LZMA-alone encoder writes an unknown decompressed length;
    # osu!'s encoder stores that length explicitly in bytes 5..12.
    result[5:13] = struct.pack('<Q', len(payload))
    return bytes(result)


def lazer_hash(username, local_time, minutes):
    sign = '+' if minutes >= 0 else '-'
    hours, mins = divmod(abs(minutes), 60)
    stamp = f'{local_time:%m/%d/%Y %H:%M:%S} {sign}{hours:02d}:{mins:02d}'
    return hashlib.md5(f'lazer-{username or ""}-{stamp}'.encode('utf-8')).hexdigest()


def replay_date(timestamp):
    # The legacy replay wire format stores UTC ticks, without DateTime Kind bits.
    return DOTNET_EPOCH + timedelta(microseconds=timestamp // 10)


def build_hash(username, timestamp, old_hash, old_username):
    # osu! uses: MD5($"lazer-{username}-{ScoreInfo.Date}") with invariant
    # DateTimeOffset formatting. The .osr timestamp lacks an offset, so infer
    # the original offset by matching the original hash. This preserves the
    # source timezone rather than assuming it is UTC.
    if not old_hash:
        raise ValueError('回放缺少原始哈希，不能保存改名。')

    stored_time = replay_date(timestamp)
    # Exports can serialize local clock time or UTC ticks.
    for minutes in range(-12 * 60, 14 * 60 + 1, 15):
        if lazer_hash(old_username, stored_time, minutes) == old_hash.lower():
            return lazer_hash(username, stored_time, minutes)
        try:
            local_time = stored_time + timedelta(minutes=minutes)
        except OverflowError:
            continue
        if lazer_hash(old_username, local_time, minutes) == old_hash.lower():
            return lazer_hash(username, local_time, minutes)
    raise ValueError('无法根据原哈希推断 lazer 回放的时区，不能保存改名。')

@dataclass
class Replay:
    source: Path
    data: bytes
    mode: int
    username: str | None
    beatmap_hash: str | None
    replay_hash: str | None
    name_start: int
    name_end: int
    hash_end: int
    score_at: int
    mods_at: int
    timestamp_at: int
    timestamp: int
    tail_at: int
    replay_size: int
    legacy_mods: int
    stable_id_size: int
    info: dict | None
    old_mods: list
    newline: str

    @classmethod
    def open(cls, source):
        data = source.read_bytes()
        reader = Reader(data)
        mode = reader.unpack('<B')
        version = reader.unpack('<i')
        stable = version < LAZER_WITH_METADATA
        if mode not in range(4) or version < 20000000 or version == 30000000:
            raise ValueError(f'不支持此回放格式（玩法 {mode}，版本 {version}）。')

        beatmap_hash = reader.read_string()
        name_start = reader.pos
        username = reader.read_string()
        name_end = reader.pos
        replay_hash = reader.read_string()
        hash_end = reader.pos
        reader.read(12)  # Hit counts
        score_at = reader.pos
        reader.read(7)  # Score, max combo and perfect flag
        mods_at = reader.pos
        legacy_mods = reader.unpack('<I')
        reader.read_string()  # Life bar
        timestamp_at = reader.pos
        timestamp = reader.unpack('<q')
        replay_size = reader.unpack('<i')
        if replay_size >= 0:
            reader.read(replay_size)
        tail_at = reader.pos

        stable_id_size = 0
        info = None
        old_mods = []
        newline = '\n'
        if stable:
            if version >= STABLE_ONLINE_ID_INT64:
                stable_id_size = 8
            elif version >= STABLE_ONLINE_ID_INT32:
                stable_id_size = 4
            reader.read(stable_id_size)
        else:
            reader.read(8)
            payload = reader.read_blob()
            if not payload or len(payload) < 13:
                raise ValueError('缺少 lazer 成绩元数据。')
            if reader.pos != len(data):
                raise ValueError('lazer 成绩元数据之后还有无法识别的内容。')
            raw = decompress_metadata(payload)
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

        return cls(source, data, mode, username, beatmap_hash, replay_hash, name_start, name_end,
                   hash_end, score_at, mods_at, timestamp_at, timestamp, tail_at, replay_size, legacy_mods,
                   stable_id_size, info, old_mods, newline)

    @property
    def stable(self):
        return self.info is None

    @property
    def hd(self):
        if self.stable:
            return bool(self.legacy_mods & HD_LEGACY_BIT)
        return any(mod['acronym'] == 'HD' for mod in self.old_mods)

    @property
    def cl(self):
        return self.stable or any(mod['acronym'] == 'CL' for mod in self.old_mods)

    @property
    def rate_mod(self):
        if self.stable:
            if self.legacy_mods & NC_LEGACY_BIT:
                return {'acronym': 'NC'}
            if self.legacy_mods & DT_LEGACY_BIT:
                return {'acronym': 'DT'}
            return None
        return next((mod for mod in self.old_mods if mod['acronym'] in RATE_MODS), None)

    def lazer_metadata(self, mod_bits, cl):
        if not self.stable:
            raise ValueError('转换为 lazer 格式需要 Stable 回放。')
        if self.replay_size <= 0:
            raise ValueError('该回放缺少操作帧，无法转换。')

        mod_bits &= ~(SCORE_V2_LEGACY_BIT | NO_FAIL_LEGACY_BIT)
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
        statistics = {}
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

    def check_destination(self, destination):
        if self.source.resolve() == destination.resolve() or (
            destination.exists() and self.source.exists() and self.source.samefile(destination)
        ):
            raise ValueError('请选择另一个文件名，避免覆盖原始回放。')

    def save(self, destination, username, hd, cl, multiplier, *, convert=False, rate_mod=None):
        self.check_destination(destination)
        original_rate_mod = self.rate_mod
        if rate_mod is not None and (original_rate_mod is None or rate_mod not in RATE_MODS):
            raise ValueError('仅支持已有 DT 或 NC 的回放在这两种模组间切换。')
        change_rate_mod = rate_mod is not None and rate_mod != original_rate_mod['acronym']

        out = io.BytesIO()
        data = self.data
        header = struct.pack('<Bi', self.mode, LAZER_WITH_METADATA) if convert else data[:5]
        out.write(header)
        out.write(data[5:self.name_start])
        if convert:
            write_string(out, username)
            write_string(out, lazer_hash(username, replay_date(self.timestamp), 0))
        elif username == self.username:
            out.write(data[self.name_start:self.hash_end])
        else:
            write_string(out, username)
            if self.stable:
                out.write(data[self.name_end:self.hash_end])
            else:
                write_string(out, build_hash(username, self.timestamp,
                                             self.replay_hash, self.username))

        out.write(data[self.hash_end:self.score_at])
        score = struct.unpack_from('<i', data, self.score_at)[0]
        score = (Decimal(score) * multiplier).to_integral_value(rounding=ROUND_HALF_EVEN)
        if not -(1 << 31) <= score < (1 << 31):
            raise ValueError('调整后的分数超出了回放文件可保存的范围。')
        out.write(struct.pack('<i', int(score)))
        out.write(data[self.score_at + 4:self.mods_at])

        mod_bits = self.legacy_mods
        if hd != self.hd:
            mod_bits = mod_bits | HD_LEGACY_BIT if hd else mod_bits & ~HD_LEGACY_BIT
        if change_rate_mod:
            # Both formats encode NC in the header as DT + NC.
            mod_bits = (mod_bits | DT_LEGACY_BIT) & ~NC_LEGACY_BIT
            if rate_mod == 'NC':
                mod_bits |= NC_LEGACY_BIT
        if convert:
            mod_bits, info = self.lazer_metadata(mod_bits, cl)
        out.write(struct.pack('<I', mod_bits))
        out.write(data[self.mods_at + 4:self.tail_at])

        if self.stable and not convert:
            out.write(bytes(self.stable_id_size))
            out.write(data[self.tail_at + self.stable_id_size:])
        else:
            out.write(struct.pack('<q', -1))
            if not convert:
                info = dict(self.info, user_id=-1, online_id=-1)
                mods = self.old_mods
                if change_rate_mod:
                    replacement = dict(original_rate_mod, acronym=rate_mod)
                    # Keep speed_change. Nightcore sets its own pitch adjustment.
                    settings = replacement.get('settings')
                    if isinstance(settings, dict) and 'adjust_pitch' in settings:
                        replacement['settings'] = dict(settings)
                        del replacement['settings']['adjust_pitch']
                    mods = [replacement if mod is original_rate_mod else mod for mod in mods]
                changes = {}
                if hd != self.hd:
                    changes['HD'] = hd
                if cl != self.cl:
                    changes['CL'] = cl
                if changes:
                    mods = [mod for mod in mods if mod['acronym'] not in changes]
                    mods.extend({'acronym': name} for name, enabled in changes.items() if enabled)
                if change_rate_mod or changes:
                    info['mods'] = mods
            metadata = json.dumps(info, indent=2, ensure_ascii=False)
            metadata = metadata.replace('\n', self.newline).encode('utf-8')
            write_blob(out, lzma_compress_for_osu(metadata))

        write_replay(destination, out.getbuffer())


def write_replay(destination, data, *, unique=False):
    # Stage the complete output next to the target before replacing it.
    temp_path = None
    try:
        with NamedTemporaryFile(dir=destination.parent, suffix='.tmp', delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(data)
        if not unique:
            temp_path.replace(destination)
            return destination

        # Windows rename is atomic and fails if the target already exists.
        # Keep the staged file for the next candidate instead of overwriting.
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
        raise ValueError('找不到空闲的输出文件名。')
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def lazer_data_roots():
    roaming = Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming')
    default = roaming / 'osu'
    custom = os.environ.get('OSU_LAZER_DATA')
    result = [Path(custom).expanduser()] if custom else []
    try:
        for line in (default / 'storage.ini').read_text(encoding='utf-8-sig').splitlines():
            key, _, value = line.partition('=')
            if key.strip().casefold() == 'fullpath' and value.strip():
                configured = Path(os.path.expandvars(value.strip())).expanduser()
                result.append(configured if configured.is_absolute() else default / configured)
                break
    except (OSError, UnicodeError):
        pass
    result.append(default)
    return list(dict.fromkeys(result))


class BeatmapNotFound(ValueError):
    pass


def select_osz_map(archive, target, hash_value):
    try:
        with ZipFile(archive) as maps:
            for member in maps.infolist():
                if member.is_dir() or not member.filename.lower().endswith('.osu'):
                    continue
                # Do not extract archive paths or unbounded data.
                if member.file_size > 32 * 1024 * 1024:
                    continue
                data = maps.read(member)
                if hashlib.md5(data).hexdigest() == hash_value.lower():
                    target.write_bytes(data)
                    return target
    except (BadZipFile, NotImplementedError, RuntimeError) as error:
        raise ValueError('无法读取该 .osz 谱面包。') from error
    raise ValueError('这个 .osz 中没有回放对应版本的谱面。')


class LazerRescoreJob:
    def __init__(self, replay, destination, beatmap, engine, username, hd, cl, rate_mod, *,
                 unique=False, data_roots=None, simulation_step=None):
        if not unique:
            replay.check_destination(destination)
        self.source_timestamp = replay.timestamp
        self.unique = unique
        self.auto = beatmap is None
        if not replay.beatmap_hash:
            raise ValueError('回放缺少谱面哈希，无法重算。')
        dotnet = shutil.which('dotnet')
        if not dotnet:
            raise ValueError('重算需要 .NET 10 运行时。未找到 dotnet。')
        helper = Path(__file__).resolve().with_name('lazer_rescore') / 'LazerRescore.dll'
        if not helper.is_file():
            raise ValueError('缺少 lazer 重算组件。请使用带重算功能的 EXE。')

        self.destination = destination
        self.temp = TemporaryDirectory(prefix='osu-lazer-rescore-')
        work = Path(self.temp.name)
        self.output = work / 'scored.osr'
        self.errors = work / 'errors.txt'
        intermediate = work / 'input.osr'
        try:
            replay.save(intermediate, username, hd, cl, Decimal('1'),
                        convert=replay.stable, rate_mod=rate_mod)
            if beatmap is not None and beatmap.suffix.lower() == '.osz':
                beatmap = select_osz_map(beatmap, work / 'manual.osu', replay.beatmap_hash)
            command = [dotnet, str(helper), str(engine), str(work / 'game'),
                       str(intermediate), '--auto' if self.auto else str(beatmap), str(self.output)]
            if self.auto:
                command.extend([replay.beatmap_hash, *map(str, lazer_data_roots() if data_roots is None else data_roots)])
            env = dict(os.environ)
            if simulation_step is not None:
                env['MUG_STEP_MS'] = str(simulation_step)
            with self.errors.open('wb') as errors:
                self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=errors, env=env,
                                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (ValueError, OSError, ArithmeticError, lzma.LZMAError):
            self.temp.cleanup()
            raise
        self.deadline = monotonic() + RESCORE_TIMEOUT

    def poll(self):
        exit_code = self.process.poll()
        if exit_code is None:
            if monotonic() >= self.deadline:
                raise ValueError('lazer 重算超时。')
            return False
        if exit_code == 3 and self.auto:
            raise BeatmapNotFound('本机 lazer 谱面库中未找到可读取的完全相同版本。')
        if exit_code != 0:
            lines = self.errors.read_text(encoding='utf-8', errors='replace').splitlines()
            detail = next((line.partition('--->')[2].strip() for line in lines if '--->' in line),
                          next((line for line in lines if line.strip()), ''))
            raise ValueError(detail or 'lazer 未能完成重算。')
        # The legacy encoder passes DateTimeOffset.DateTime (Kind.Unspecified)
        # to a writer which calls ToUniversalTime(). Keep the input's UTC ticks.
        scored = Replay.open(self.output)
        data = bytearray(scored.data)
        struct.pack_into('<q', data, scored.timestamp_at, self.source_timestamp)
        self.destination = write_replay(self.destination, data, unique=self.unique)
        return True

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.temp.cleanup()


def decompress_metadata(payload):
    size = int.from_bytes(payload[5:13], 'little')
    if size == (1 << 64) - 1:
        return lzma.decompress(payload, format=lzma.FORMAT_ALONE)
    # Official exports declare a size and can omit the end-of-stream marker.
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    raw = decoder.decompress(payload, max_length=min(size, sys.maxsize))
    if len(raw) != size:
        raise ValueError('lazer 成绩元数据不完整。')
    return raw


class ReplayEditor:
    def __init__(self, root):
        self.root = root
        self.replay = None
        self.rescore_job = None
        self.rescore_options = None
        self.source_label = StringVar(value='尚未打开回放')
        self.username = StringVar()
        self.hd = BooleanVar()
        self.cl = BooleanVar()
        self.rate_mod = StringVar()
        self.convert = BooleanVar()
        self.multiplier = StringVar(value='1')
        self.format_note = StringVar()
        self.status = StringVar(value='请选择一个 Stable 或 lazer 的 .osr 文件。')

        root.title('osu! 回放编辑器 · 双向转换')
        root.minsize(550, 455)
        self.stable_window = None
        self.stable_converter = None
        self.forwarded_source = None
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.columnconfigure(0, weight=1)
        root.bind('<Control-o>', lambda event: self.open_file())
        root.bind('<Control-Shift-S>', lambda event: self.save_file())

        panel = ttk.Frame(root, padding=22)
        panel.grid(sticky='nsew')
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text='osu! 回放编辑器', font=('TkDefaultFont', 17, 'bold')).grid(
            row=0, column=0, sticky='w')
        self.open_button = ttk.Button(panel, text='打开 .osr…', command=self.open_file)
        self.open_button.grid(row=0, column=1, sticky='e', padx=(12, 0))
        ttk.Label(panel, textvariable=self.source_label, wraplength=420).grid(
            row=1, column=0, columnspan=2, sticky='w', pady=(8, 16))

        form = ttk.LabelFrame(panel, text='编辑与转为 Lazer 的设置', padding=14)
        form.grid(row=2, column=0, columnspan=2, sticky='ew')
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text='玩家名').grid(row=0, column=0, sticky='w', padx=(0, 12))
        self.name_entry = ttk.Entry(form, textvariable=self.username, state='disabled')
        self.name_entry.grid(row=0, column=1, sticky='ew')
        ttk.Label(form, text='模组').grid(row=1, column=0, sticky='w', pady=(11, 0))
        mods = ttk.Frame(form)
        mods.grid(row=1, column=1, sticky='w', pady=(11, 0))
        self.hd_check = ttk.Checkbutton(mods, text='HD · Hidden', variable=self.hd, state='disabled')
        self.hd_check.pack(side='left', padx=(0, 16))
        self.cl_check = ttk.Checkbutton(mods, text='CL · Classic', variable=self.cl, state='disabled')
        self.cl_check.pack(side='left')
        ttk.Label(form, text='倍速模组').grid(row=2, column=0, sticky='w', pady=(10, 0))
        self.rate_mod_choice = ttk.Combobox(form, textvariable=self.rate_mod, values=RATE_MODS,
                                            width=10, state='disabled')
        self.rate_mod_choice.grid(row=2, column=1, sticky='w', pady=(10, 0))
        ttk.Label(form, text='输出格式').grid(row=3, column=0, sticky='w', pady=(10, 0))
        self.convert_check = ttk.Checkbutton(form, text='转换为 lazer 格式', variable=self.convert,
                                             command=self.update_output_format, state='disabled')
        self.convert_check.grid(row=3, column=1, sticky='w', pady=(10, 0))
        ttk.Label(form, textvariable=self.format_note, wraplength=340).grid(
            row=4, column=1, sticky='w', pady=(4, 0))
        ttk.Label(form, text='分数倍率').grid(row=5, column=0, sticky='w', pady=(8, 0))
        self.multiplier_entry = ttk.Entry(
            form, textvariable=self.multiplier, width=10, state='disabled')
        self.multiplier_entry.grid(row=5, column=1, sticky='w', pady=(8, 0))

        ttk.Label(panel, textvariable=self.status, wraplength=350).grid(
            row=3, column=0, sticky='w', pady=(16, 0))
        actions = ttk.Frame(panel)
        actions.grid(row=3, column=1, sticky='ne', padx=(12, 0), pady=(16, 0))
        self.save_button = ttk.Button(actions, text='另存为（不重算）…', command=self.save_file, state='disabled')
        self.save_button.pack(fill='x')
        directions = ttk.LabelFrame(panel, text='转换方向', padding=10)
        directions.grid(row=4,column=0,columnspan=2,sticky='ew',pady=(12,0))
        directions.columnconfigure(0,weight=1)
        directions.columnconfigure(1,weight=1)
        self.rescore_button = ttk.Button(directions,text='转为 Lazer',command=self.choose_lazer)
        self.rescore_button.grid(row=0,column=0,sticky='ew',padx=(0,4))
        ttk.Button(directions,text='转为 Stable（V1 / V2）…',
                   command=self.open_stable_converter).grid(row=0,column=1,sticky='ew',padx=(4,0))

    def choose_lazer(self):
        if self.replay is None:
            self.open_file()
        if self.replay is not None:
            self.start_one_click()

    def open_stable_converter(self):
        from stable_converter import Window
        window = self.stable_window
        if window is None or not window.winfo_exists():
            window = self.stable_window = Toplevel(self.root)
            self.stable_converter = Window(window)
            self.forwarded_source = None
        source = self.replay.source if self.replay is not None else None
        if source is not None and source != self.forwarded_source and not self.stable_converter.busy:
            self.stable_converter.source.set(str(source))
            self.forwarded_source = source
        window.deiconify()
        window.lift()
        window.focus_set()

    def open_file(self):
        if self.rescore_job is not None:
            return
        name = filedialog.askopenfilename(
            parent=self.root, title='打开 osu! 回放',
            filetypes=[('osu! 回放', '*.osr'), ('所有文件', '*.*')])
        if name:
            self.load_file(Path(name))

    def load_file(self, path):
        try:
            replay = Replay.open(path)
        except (ValueError, OSError, lzma.LZMAError) as error:
            messagebox.showerror('打开失败', str(error), parent=self.root)
            return

        self.replay = replay
        format_name = 'Stable' if replay.stable else 'lazer'
        self.source_label.set(f'{path.name}  ·  {format_name}')
        self.username.set(replay.username or '')
        self.hd.set(replay.hd)
        self.cl.set(replay.cl)
        rate_mod = replay.rate_mod
        self.rate_mod.set(rate_mod['acronym'] if rate_mod else '无 DT / NC')
        self.rate_mod_choice.configure(state='readonly' if rate_mod else 'disabled')
        self.convert.set(False)
        self.multiplier.set('1')
        self.name_entry.configure(state='normal')
        self.hd_check.configure(state='normal')
        self.convert_check.configure(state='normal' if replay.stable else 'disabled')
        self.update_output_format()
        self.multiplier_entry.configure(state='normal')
        self.save_button.configure(state='normal')
        self.status.set('一键重算会自动找谱面，并把新回放保存到原文件旁。')
        self.name_entry.focus_set()
        self.name_entry.selection_range(0, 'end')

    def update_output_format(self):
        replay = self.replay
        if not replay.stable:
            self.cl_check.configure(state='normal')
            self.format_note.set('')
        elif self.convert.get():
            self.cl.set(False)
            self.cl_check.configure(state='normal')
            if replay.legacy_mods & SCORE_V2_LEGACY_BIT:
                self.format_note.set('移除 NF 和 ScoreV2。初始成绩沿用 Stable ScoreV2 的统计和分数。')
            else:
                self.format_note.set('移除 NF。初始成绩沿用 Stable ScoreV1 的统计和分数。')
        else:
            self.cl.set(True)
            self.cl_check.configure(state='disabled')
            self.format_note.set('Stable 回放导入 lazer 时会自动启用 CL。')
        self.update_rescore_button()

    def update_rescore_button(self):
        can_rescore = self.rescore_job is None and self.replay is not None
        self.rescore_button.configure(state='normal' if can_rescore else 'disabled')

    def save_file(self):
        if self.replay is None or self.rescore_job is not None:
            return
        try:
            multiplier = Decimal(self.multiplier.get().strip())
            if not multiplier.is_finite() or multiplier <= 0:
                raise InvalidOperation
        except InvalidOperation:
            messagebox.showerror('分数倍率无效', '请输入大于 0 的数字，例如 1 或 1.04。',
                                 parent=self.root)
            self.multiplier_entry.focus_set()
            return

        source = self.replay.source
        convert = self.convert.get()
        suffix = 'lazer' if convert else 'edited'
        name = filedialog.asksaveasfilename(
            parent=self.root, title='另存 osu! 回放', initialdir=str(source.parent),
            initialfile=f'{source.stem}_{suffix}.osr', defaultextension='.osr',
            filetypes=[('osu! 回放', '*.osr')], confirmoverwrite=True)
        if not name:
            return

        destination = Path(name)
        username = self.username.get()
        if username != (self.replay.username or ''):
            username = username.strip() or self.replay.username
        else:
            username = self.replay.username
        rate_mod = self.rate_mod.get()
        rate_mod = rate_mod if rate_mod in RATE_MODS else None
        try:
            self.replay.save(destination, username, self.hd.get(), self.cl.get(), multiplier,
                             convert=convert, rate_mod=rate_mod)
        except (ValueError, OSError, ArithmeticError, lzma.LZMAError) as error:
            messagebox.showerror('保存失败', str(error), parent=self.root)
            return
        self.status.set(f'已保存 {destination.name}')

    def start_one_click(self):
        if self.replay is None or self.rescore_job is not None:
            return
        engine = self.find_lazer()
        if engine is None:
            return
        replay = self.replay
        username = self.username.get()
        if username != (replay.username or ''):
            username = username.strip() or replay.username
        else:
            username = replay.username
        rate_mod = self.rate_mod.get()
        rate_mod = rate_mod if rate_mod in RATE_MODS else None
        # Stable defaults to native lazer scoring; users can explicitly select
        # Classic by enabling the conversion options and checking CL.
        cl = self.cl.get() if not replay.stable or self.convert.get() else False
        destination = replay.source.with_stem(f'{replay.source.stem}_rescored')
        self.rescore_options = (replay, destination, engine, username, self.hd.get(), cl, rate_mod)
        self.start_rescore(None)

    def start_rescore(self, beatmap):
        replay, destination, engine, username, hd, cl, rate_mod = self.rescore_options
        try:
            self.rescore_job = LazerRescoreJob(replay, destination, beatmap, engine, username,
                                              hd, cl, rate_mod, unique=True, simulation_step=1)
        except (ValueError, OSError, ArithmeticError, lzma.LZMAError) as error:
            self.rescore_options = None
            self.status.set('lazer 重算未开始。')
            messagebox.showerror('重算失败', str(error), parent=self.root)
            return
        self.status.set('正在查找谱面并进行 Lazer 重算…' if beatmap is None else '正在进行 Lazer 重算…')
        self.open_button.configure(state='disabled')
        self.save_button.configure(state='disabled')
        self.update_rescore_button()
        self.root.after(100, self.poll_rescore)

    def find_lazer(self):
        engine = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'osulazer' / 'current'
        if (engine / 'osu!.dll').is_file():
            return engine
        selected = filedialog.askopenfilename(parent=self.root, title='选择已安装的 osu!lazer 程序',
                                              filetypes=[('osu!lazer', 'osu!.exe')])
        return Path(selected).parent if selected else None

    def poll_rescore(self):
        job = self.rescore_job
        missing = False
        error_text = None
        try:
            if not job.poll():
                self.root.after(100, self.poll_rescore)
                return
        except BeatmapNotFound as error:
            missing = True
            self.status.set(str(error))
        except (ValueError, OSError) as error:
            error_text = str(error)
            self.status.set('lazer 重算失败。')
        else:
            self.status.set(f'已重算并保存到原文件旁：{job.destination.name}')

        job.close()
        self.rescore_job = None
        self.open_button.configure(state='normal')
        self.save_button.configure(state='normal')
        self.update_rescore_button()
        if missing:
            name = filedialog.askopenfilename(
                parent=self.root, title='本机未匹配谱面；请选择原版 .osu 或 .osz',
                initialdir=str(self.replay.source.parent),
                filetypes=[('osu! 谱面', ('*.osu', '*.osz')), ('所有文件', '*.*')])
            if name:
                self.start_rescore(Path(name))
                return
        self.rescore_options = None
        if error_text is not None:
            messagebox.showerror('重算失败', error_text, parent=self.root)

    def close(self):
        if self.stable_window is not None and self.stable_window.winfo_exists() and self.stable_converter.busy:
            self.stable_window.lift()
            messagebox.showinfo('正在转换','请等待 Stable 回放保存完毕后再关闭编辑器。',parent=self.stable_window)
            return
        if self.rescore_job is not None:
            self.rescore_job.close()
        self.root.destroy()


def main():
    root = Tk()
    editor = ReplayEditor(root)
    if len(sys.argv) > 1:
        root.after_idle(editor.load_file, Path(sys.argv[1]))
    root.mainloop()


if __name__ == '__main__':
    main()
