# SPDX-License-Identifier: GPL-3.0-only
"""Zero-hardcoded-path beatmap and osu! client discovery with fast MD5 lookup."""

from __future__ import annotations

import hashlib
import mmap
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

if sys.platform == 'win32':
    import winreg
else:
    winreg = None

from osu_rep_convert.osr import read_uleb128_string

MAX_OSU_BYTES = 32 * 1024 * 1024
MD5_RE = re.compile(r'^[0-9a-f]{32}$')


class BeatmapNotFound(ValueError):
    """Raised when no beatmap matching the replay MD5 is found locally."""


def md5_file(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'md5').hexdigest()


def _unique_existing_dirs(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    result: list[Path] = []
    for raw in paths:
        try:
            resolved = raw.expanduser().resolve()
        except OSError:
            continue
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            result.append(resolved)
    return result


def _extract_exe_dir(command: str) -> Path | None:
    text = command.strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        exe = text[1:end] if end > 1 else ''
    else:
        exe = text.split(None, 1)[0] if text else ''
    if not exe:
        return None
    p = Path(os.path.expandvars(exe))
    return p.parent if p.suffix.lower() == '.exe' else p


def _winreg_get_default(root, subkey: str, value_name: str = '') -> str | None:
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(root, subkey) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return val if isinstance(val, str) and val.strip() else None
    except OSError:
        return None


def find_lazer_engine() -> Path | None:
    """Locate the installed osu!lazer engine directory containing osu!.dll."""
    candidates: list[Path] = []
    env_dir = os.environ.get('OSU_LAZER_DIR')
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    if sys.platform == 'win32':
        local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
        candidates.append(local / 'osulazer' / 'current')
        if winreg is not None:
            for subkey in (
                r'Software\Classes\osu.File.osr\shell\open\command',
                r'Software\Classes\osulazer\shell\open\command',
            ):
                cmd = _winreg_get_default(winreg.HKEY_CURRENT_USER, subkey)
                if cmd:
                    d = _extract_exe_dir(cmd)
                    if d:
                        candidates.append(d)
    for d in candidates:
        if (d / 'osu!.dll').is_file():
            return d
    return None


def lazer_data_roots() -> list[Path]:
    """Discover osu!lazer data roots (containing client.realm and files/)."""
    candidates: list[Path] = []
    custom = os.environ.get('OSU_LAZER_DATA')
    if custom:
        candidates.append(Path(custom).expanduser())
    if sys.platform == 'win32':
        roaming = Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming')
        default = roaming / 'osu'
    elif sys.platform == 'darwin':
        default = Path.home() / 'Library' / 'Application Support' / 'osu'
    else:
        xdg = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share')
        default = xdg / 'osu'

    configured = parse_storage_ini(default / 'storage.ini')
    if configured is not None:
        candidates.append(configured)
    candidates.append(default)
    return _unique_existing_dirs(candidates)


def parse_storage_ini(ini_path: Path) -> Path | None:
    """Parse osu!lazer's storage.ini for a custom FullPath."""
    try:
        for line in ini_path.read_text(encoding='utf-8-sig').splitlines():
            key, sep, value = line.partition('=')
            if sep and key.strip().casefold() == 'fullpath' and value.strip():
                configured = Path(os.path.expandvars(value.strip())).expanduser()
                return configured if configured.is_absolute() else ini_path.parent / configured
    except (OSError, UnicodeError):
        pass
    return None


def parse_beatmap_directory_from_cfg(cfg_path: Path, stable_root: Path) -> Path | None:
    """Parse BeatmapDirectory from an osu!.<user>.cfg file."""
    try:
        for line in cfg_path.read_text(encoding='utf-8-sig', errors='replace').splitlines():
            key, sep, value = line.partition('=')
            if sep and key.strip().casefold() == 'beatmapdirectory' and value.strip():
                configured = Path(os.path.expandvars(value.strip())).expanduser()
                return configured if configured.is_absolute() else stable_root / configured
    except (OSError, UnicodeError):
        pass
    return None


def stable_roots() -> list[Path]:
    """Discover osu!stable installation roots (containing osu!.db or Songs/)."""
    candidates: list[Path] = []
    env_dir = os.environ.get('OSU_STABLE_DIR')
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    if sys.platform == 'win32':
        if winreg is not None:
            uid = _winreg_get_default(winreg.HKEY_CURRENT_USER, r'Software\osu!', 'UninstallID')
            if uid:
                for hive, base in (
                    (winreg.HKEY_CURRENT_USER, rf'Software\Microsoft\Windows\CurrentVersion\Uninstall\{uid}'),
                    (winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\{uid}'),
                    (winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{uid}'),
                ):
                    for vname in ('InstallLocation', 'DisplayIcon', 'UninstallString'):
                        val = _winreg_get_default(hive, base, vname)
                        if val:
                            d = _extract_exe_dir(val) if vname != 'InstallLocation' else Path(val)
                            if d:
                                candidates.append(d)
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                cmd = _winreg_get_default(hive, r'Software\Classes\osu!\shell\open\command')
                if cmd:
                    d = _extract_exe_dir(cmd)
                    if d and 'osulazer' not in str(d).casefold():
                        candidates.append(d)
        local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
        candidates.append(local / 'osu!')
        for env_key in ('PROGRAMFILES', 'PROGRAMFILES(X86)'):
            pf = os.environ.get(env_key)
            if pf:
                candidates.append(Path(pf) / 'osu!')
    return _unique_existing_dirs(candidates)


def stable_songs_dirs() -> list[Path]:
    """Discover osu!stable Songs directories from env, per-user cfgs, and defaults."""
    candidates: list[Path] = []
    env_songs = os.environ.get('OSU_SONGS_DIR')
    if env_songs:
        candidates.append(Path(env_songs).expanduser())
    for root in stable_roots():
        try:
            for cfg in sorted(root.glob('osu!.*.cfg')):
                parsed = parse_beatmap_directory_from_cfg(cfg, root)
                if parsed is not None:
                    candidates.append(parsed)
        except OSError:
            pass
        candidates.append(root / 'Songs')
    return _unique_existing_dirs(candidates)


def is_protected_game_dir(directory: Path) -> bool:
    """Return True if directory sits inside a managed Songs/ or Lazer files/ store."""
    try:
        resolved = directory.resolve()
    except OSError:
        return False
    protected = [d for d in stable_songs_dirs()]
    protected.extend(r / 'files' for r in lazer_data_roots() if (r / 'files').is_dir())
    for target in protected:
        try:
            if resolved.is_relative_to(target.resolve()):
                return True
        except OSError:
            continue
    return False


def lookup_osu_db_filename(db_path: Path, md5_hex: str) -> str | None:
    """Fast hint lookup of the .osu filename inside osu!.db for a given MD5."""
    needle = b'\x0b\x20' + md5_hex.lower().encode('ascii')
    try:
        with db_path.open('rb') as f:
            if f.seek(0, os.SEEK_END) == 0:
                return None
            f.seek(0)
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                pos = mm.find(needle)
                if pos < 0:
                    return None
                name = read_uleb128_string(mm, pos + 34)
                if name and Path(name).name == name:
                    return name
    except (OSError, ValueError, UnicodeError):
        return None
    return None


def find_map_in_songs_by_hint(songs_dir: Path, filename: str, target_md5: str) -> Path | None:
    """Find a beatmap matching filename and exact MD5 without globbing brackets."""
    name_cf = filename.casefold()
    direct = songs_dir / filename
    try:
        if direct.is_file() and md5_file(direct) == target_md5:
            return direct
    except OSError:
        pass
    try:
        for entry in songs_dir.iterdir():
            if not entry.is_dir():
                continue
            cand = entry / filename
            try:
                if cand.is_file() and md5_file(cand) == target_md5:
                    return cand
                for child in entry.iterdir():
                    if child.is_file() and child.name.casefold() == name_cf:
                        if md5_file(child) == target_md5:
                            return child
            except OSError:
                continue
    except OSError:
        return None
    return None


def extract_osz_map(archive: Path, target_file: Path, expected_md5: str) -> Path:
    """Extract the .osu entry matching expected_md5 from an .osz archive."""
    target_md5 = expected_md5.lower()
    try:
        with ZipFile(archive) as zf:
            for member in zf.infolist():
                if member.is_dir() or not member.filename.lower().endswith('.osu'):
                    continue
                if member.file_size > MAX_OSU_BYTES:
                    continue
                data = zf.read(member)
                if hashlib.md5(data).hexdigest() == target_md5:
                    target_file.write_bytes(data)
                    return target_file
    except (BadZipFile, NotImplementedError, RuntimeError) as error:
        raise ValueError('无法读取该 .osz 谱面包。') from error
    raise ValueError('这个 .osz 中没有回放对应版本的谱面。')


def lazer_helper_path() -> Path:
    return Path(__file__).resolve().parent / 'bin' / 'lazer_rescore' / 'LazerRescore.dll'


def find_map_via_lazer_realm(
    target_md5: str,
    out_file: Path,
    *,
    engine_dir: Path | None = None,
    data_roots: list[Path] | None = None,
) -> Path | None:
    """Fast MD5 lookup against Lazer's client.realm using LazerRescore.dll --find-map."""
    dotnet = shutil.which('dotnet')
    helper = lazer_helper_path()
    engine = engine_dir or find_lazer_engine()
    roots = data_roots if data_roots is not None else lazer_data_roots()
    if not dotnet or not helper.is_file() or engine is None or not roots:
        return None
    if not any((r / 'client.realm').is_file() for r in roots):
        return None

    with TemporaryDirectory(prefix='orc-realm-') as scratch:
        cmd = [
            dotnet, str(helper), str(engine), '--find-map',
            scratch, str(out_file), target_md5, *map(str, roots),
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode == 0 and out_file.is_file() and md5_file(out_file) == target_md5:
            return out_file
    return None


def find_beatmap_by_md5(
    md5_hex: str,
    *,
    explicit_path: Path | None = None,
    scratch_dir: Path | None = None,
    lazer_engine: Path | None = None,
    data_roots: list[Path] | None = None,
) -> Path:
    """Resolve an exact MD5-verified .osu file using fast indexes before fallback scans."""
    target = (md5_hex or '').strip().lower()
    if not MD5_RE.match(target):
        raise ValueError('回放缺少有效的谱面 MD5。')

    if explicit_path is not None:
        if explicit_path.suffix.lower() == '.osz':
            if scratch_dir is None:
                raise ValueError('提取 .osz 需要提供临时目录。')
            return extract_osz_map(explicit_path, scratch_dir / 'manual.osu', target)
        if not explicit_path.is_file():
            raise ValueError('所选谱面文件不存在。')
        if md5_file(explicit_path) != target:
            raise ValueError('所选 .osu 与回放的谱面版本 MD5 不一致。')
        return explicit_path

    s_roots = stable_roots()
    songs_dirs = stable_songs_dirs()

    # 1. Fast osu!.db index hint (< 5 ms)
    for root in s_roots:
        db_path = root / 'osu!.db'
        if not db_path.is_file():
            continue
        hint = lookup_osu_db_filename(db_path, target)
        if not hint:
            continue
        for sdir in songs_dirs:
            found = find_map_in_songs_by_hint(sdir, hint, target)
            if found is not None:
                return found

    # 2. Fast osu!lazer client.realm lookup via LazerRescore.dll (< 200 ms)
    if scratch_dir is not None:
        found_realm = find_map_via_lazer_realm(
            target,
            scratch_dir / 'realm_matched.osu',
            engine_dir=lazer_engine,
            data_roots=data_roots,
        )
        if found_realm is not None:
            return found_realm

    # 3. Fallback scan over Stable Songs/
    for sdir in songs_dirs:
        try:
            for candidate in sdir.rglob('*.osu'):
                if candidate.is_file() and md5_file(candidate) == target:
                    return candidate
        except OSError:
            continue

    # 4. Fallback scan over Lazer content-addressed files/
    roots = data_roots if data_roots is not None else lazer_data_roots()
    for root in roots:
        files_dir = root / 'files'
        if not files_dir.is_dir():
            continue
        try:
            for bucket in files_dir.glob('*/*'):
                if not bucket.is_dir():
                    continue
                for candidate in bucket.iterdir():
                    if len(candidate.name) != 64 or not candidate.is_file():
                        continue
                    if candidate.stat().st_size > MAX_OSU_BYTES:
                        continue
                    with candidate.open('rb') as f:
                        prefix = f.read(64)
                        if not prefix.removeprefix(b'\xef\xbb\xbf').lstrip().startswith(b'osu file format v'):
                            continue
                        f.seek(0)
                        if hashlib.file_digest(f, 'md5').hexdigest() == target:
                            return candidate
        except OSError:
            continue

    raise BeatmapNotFound('本机 Stable 和 Lazer 谱面库中均未找到 MD5 完全匹配的谱面。')
