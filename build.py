#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Unified builder for osu-rep-convert helpers and standalone Windows EXE."""

from __future__ import annotations

import argparse
import ctypes
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
BIN_DIR = ROOT / 'osu_rep_convert' / 'bin'
STABLE_SRC = ROOT / 'src' / 'stable_engine' / 'stable_rescore.c'
LAZER_DIR = ROOT / 'src' / 'lazer_rescore'
LAUNCHER_SRC = ROOT / 'src' / 'launcher' / 'launcher.c'


def build_stable_engine() -> Path:
    """Compile the zero-dependency C11 osu!stable offline replay simulator."""
    gcc = shutil.which('gcc')
    if not gcc:
        raise RuntimeError('gcc not found in PATH.')
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    exe_name = 'stable-engine.exe' if sys.platform == 'win32' else 'stable-engine'
    output = BIN_DIR / exe_name

    cmd = [gcc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-s']
    if sys.platform == 'win32':
        cmd.extend(['-static', '-municode', '-mfpmath=sse', '-msse2'])
    cmd.extend(['-o', str(output), str(STABLE_SRC), '-lm'])
    print('Running:', ' '.join(cmd))
    subprocess.run(cmd, check=True)
    print(f'Built {output} ({output.stat().st_size:,} bytes)')
    return output


def _find_lazer_install() -> Path | None:
    env_dir = os.environ.get('OSU_LAZER_DIR')
    if env_dir and (Path(env_dir) / 'osu!.dll').is_file():
        return Path(env_dir)
    if sys.platform == 'win32':
        local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
        candidate = local / 'osulazer' / 'current'
        if (candidate / 'osu!.dll').is_file():
            return candidate
    return None


def _has_net10_sdk(dotnet: str) -> bool:
    proc = subprocess.run([dotnet, '--list-sdks'], capture_output=True, text=True, check=True)
    for line in proc.stdout.splitlines():
        ver = line.split()[0] if line.split() else ''
        if ver.startswith('1') and '.' in ver:
            try:
                if int(ver.split('.')[0]) >= 10:
                    return True
            except ValueError:
                pass
    return False


def build_lazer_engine() -> Path:
    """Compile LazerRescore.dll against an installed osu!lazer and .NET 10 runtime."""
    dotnet = shutil.which('dotnet')
    if not dotnet:
        raise RuntimeError('dotnet not found in PATH.')
    lazer_install = _find_lazer_install()
    if lazer_install is None:
        raise RuntimeError('osu!lazer installation not found. Set OSU_LAZER_DIR to the folder containing osu!.dll.')

    out_dir = BIN_DIR / 'lazer_rescore'
    out_dir.mkdir(parents=True, exist_ok=True)
    dll_out = out_dir / 'LazerRescore.dll'

    if _has_net10_sdk(dotnet):
        cmd = [
            dotnet, 'build', str(LAZER_DIR / 'LazerRescore.csproj'),
            '-c', 'Release',
            f'-p:OsuLazerDir={lazer_install}',
            '-o', str(out_dir),
        ]
        print('Running:', ' '.join(cmd))
        subprocess.run(cmd, check=True)
    else:
        # Fallback: invoke Roslyn csc.dll from an older SDK against the .NET 10 shared runtime.
        dotnet_root = Path(dotnet).resolve().parent
        cscs = sorted((dotnet_root / 'sdk').rglob('csc.dll'), reverse=True)
        net10_dirs = sorted(
            (p for p in (dotnet_root / 'shared' / 'Microsoft.NETCore.App').glob('10.*') if p.is_dir()),
            reverse=True,
        )
        if not cscs or not net10_dirs:
            raise RuntimeError('Need either a .NET 10+ SDK or Roslyn csc.dll + Microsoft.NETCore.App 10.x runtime.')
        native_prefixes = (
            'hostpolicy', 'coreclr', 'clrjit', 'clrgc', 'clrgcexp', 'clretwrc',
            'msquic', 'mscordac', 'mscordbi', 'mscorrc', 'dbgshim', 'createdump',
            'Microsoft.DiaSymReader.Native', 'System.IO.Compression.Native',
            'System.Globalization.Native', 'api-ms-win', 'ucrtbase',
        )
        refs = []
        for dll in sorted(net10_dirs[0].glob('*.dll')):
            if not any(dll.name.startswith(p) for p in native_prefixes):
                refs.append(f'-r:{dll}')
        for name in (
            'osu!.dll', 'osu.Game.dll', 'osu.Framework.dll', 'Realm.dll',
            'osu.Game.Rulesets.Osu.dll', 'osu.Game.Rulesets.Taiko.dll',
            'osu.Game.Rulesets.Catch.dll', 'osu.Game.Rulesets.Mania.dll',
        ):
            refs.append(f'-r:{lazer_install / name}')
        cmd = [
            dotnet, str(cscs[0]), '-nologo', '-optimize+', '-target:exe',
            '-langversion:latest', f'-out:{dll_out}', *refs, str(LAZER_DIR / 'LazerRescore.cs'),
        ]
        print(f'Running Roslyn csc fallback ({net10_dirs[0].name})...')
        subprocess.run(cmd, check=True)

    shutil.copy2(LAZER_DIR / 'LazerRescore.runtimeconfig.json', out_dir / 'LazerRescore.runtimeconfig.json')
    print(f'Built {dll_out} ({dll_out.stat().st_size:,} bytes)')
    return dll_out


def _extract_rcdata_101(exe_path: Path) -> bytes:
    if sys.platform != 'win32':
        raise RuntimeError('Extracting RCDATA from an EXE requires Windows.')
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32]
    k32.LoadLibraryExW.restype = ctypes.c_void_p
    k32.FreeLibrary.argtypes = [ctypes.c_void_p]
    k32.FindResourceW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    k32.FindResourceW.restype = ctypes.c_void_p
    k32.SizeofResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.SizeofResource.restype = ctypes.c_uint32
    k32.LoadResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.LoadResource.restype = ctypes.c_void_p
    k32.LockResource.argtypes = [ctypes.c_void_p]
    k32.LockResource.restype = ctypes.c_void_p

    handle = k32.LoadLibraryExW(str(exe_path), None, 2)
    if not handle:
        raise RuntimeError(f'Failed to open resource binary: {exe_path}')
    try:
        res = k32.FindResourceW(handle, 101, 10)
        if not res:
            raise RuntimeError(f'RCDATA 101 not found in: {exe_path}')
        size = k32.SizeofResource(handle, res)
        loaded = k32.LoadResource(handle, res)
        ptr = k32.LockResource(loaded)
        return ctypes.string_at(ptr, size)
    finally:
        k32.FreeLibrary(handle)


def _is_python_runtime_entry(rel_posix: str) -> bool:
    """Keep only CPython + Tcl/Tk runtime files; drop legacy engines and BASS/MinGW DLLs."""
    lower = rel_posix.lower()
    if lower.startswith(('dlls/', 'lib/', 'tcl/')):
        return True
    if lower in ('license.txt', 'licenses/tcl-license.terms'):
        return True
    if '/' not in rel_posix:
        if lower.startswith(('python', 'vcruntime')) and lower.endswith(('.dll', '.zip', '._pth', '.exe')):
            return True
    return False


def build_package(python_runtime: Path, output: Path) -> Path:
    """Build a standalone Windows GUI executable bundling Python/Tk + our helpers."""
    if sys.platform != 'win32':
        raise RuntimeError('Packaging the Windows GUI EXE requires Windows + MinGW windres/gcc.')
    gcc = shutil.which('gcc')
    windres = shutil.which('windres')
    if not gcc or not windres:
        raise RuntimeError('MinGW-w64 gcc and windres are required in PATH.')

    stable_bin = BIN_DIR / 'stable-engine.exe'
    lazer_dll = BIN_DIR / 'lazer_rescore' / 'LazerRescore.dll'
    lazer_cfg = BIN_DIR / 'lazer_rescore' / 'LazerRescore.runtimeconfig.json'
    if not stable_bin.is_file():
        build_stable_engine()
    if not lazer_dll.is_file():
        build_lazer_engine()

    with TemporaryDirectory(prefix='orc-pack-') as tmp:
        scratch = Path(tmp)
        payload = scratch / 'payload.zip'
        with ZipFile(payload, 'x', compression=ZIP_DEFLATED, compresslevel=8) as zf:
            # 1. CPython + Tcl/Tk runtime (from directory or existing packed EXE)
            if python_runtime.is_dir():
                for f in sorted(python_runtime.rglob('*')):
                    if not f.is_file():
                        continue
                    rel = f.relative_to(python_runtime).as_posix()
                    if _is_python_runtime_entry(rel):
                        zf.write(f, rel)
            elif python_runtime.is_file() and python_runtime.suffix.lower() == '.exe':
                raw_zip = _extract_rcdata_101(python_runtime)
                with ZipFile(io.BytesIO(raw_zip)) as src_zf:
                    for info in sorted(src_zf.infolist(), key=lambda i: i.filename):
                        if not info.is_dir() and _is_python_runtime_entry(info.filename):
                            zf.writestr(info.filename, src_zf.read(info.filename))
            else:
                raise RuntimeError(f'Invalid --python-runtime source: {python_runtime}')

            # 2. Application Python package & entry point
            zf.write(ROOT / 'osu_replay_editor.pyw', 'osu_replay_editor.pyw')
            for py in sorted((ROOT / 'osu_rep_convert').glob('*.py')):
                zf.write(py, py.relative_to(ROOT).as_posix())

            # 3. Compiled helper binaries
            zf.write(stable_bin, 'osu_rep_convert/bin/stable-engine.exe')
            zf.write(lazer_dll, 'osu_rep_convert/bin/lazer_rescore/LazerRescore.dll')
            zf.write(lazer_cfg, 'osu_rep_convert/bin/lazer_rescore/LazerRescore.runtimeconfig.json')

            # 4. Licenses
            zf.write(ROOT / 'LICENSE', 'LICENSE')
            zf.write(ROOT / 'NOTICE', 'NOTICE')

        (scratch / 'payload.rc').write_text('101 RCDATA "payload.zip"\n', encoding='ascii', newline='\n')
        subprocess.run([windres, '-i', 'payload.rc', '-o', 'payload.o'], cwd=scratch, check=True)
        temp_exe = scratch / 'osu_rep_convert.exe'
        subprocess.run(
            [
                gcc, '-Os', '-s', '-static', '-municode', '-mwindows',
                str(LAUNCHER_SRC), 'payload.o', '-lshell32', '-luser32', '-o', str(temp_exe),
            ],
            cwd=scratch,
            check=True,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        staged = output.with_suffix(output.suffix + '.tmp')
        shutil.copy2(temp_exe, staged)
        staged.replace(output)
        print(f'Packaged {output} ({output.stat().st_size:,} bytes)')
        return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Build osu-rep-convert engines and standalone EXE.')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('stable-engine', help='Compile C11 stable-engine')
    sub.add_parser('lazer-engine', help='Compile C# LazerRescore.dll')
    sub.add_parser('engines', help='Compile both engines')
    pkg = sub.add_parser('package', help='Build standalone Windows GUI executable')
    pkg.add_argument('--python-runtime', required=True, type=Path, help='Embedded Python/Tk dir or existing packed EXE')
    pkg.add_argument('--output', required=True, type=Path, help='Destination .exe path')

    args = parser.parse_args(argv)
    if args.cmd == 'stable-engine':
        build_stable_engine()
    elif args.cmd == 'lazer-engine':
        build_lazer_engine()
    elif args.cmd == 'engines':
        build_stable_engine()
        build_lazer_engine()
    elif args.cmd == 'package':
        build_package(args.python_runtime.resolve(), args.output.resolve())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
