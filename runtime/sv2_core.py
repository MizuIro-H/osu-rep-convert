# SPDX-License-Identifier: GPL-3.0-only
"""Exact map lookup and offline score runner from the existing prototype."""
import hashlib
import json
from io import BytesIO
from pathlib import Path
import subprocess

from replay_format import V1_LIMIT_MESSAGE, decompress, FRAME_LIMIT, string as read_string

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / 'upstream' / 'sv2-engine.exe'
SONGS = Path(r'E:\Games\osu!stable\Songs')
LAZER_FILES = Path(r'E:\Games\osu!lazer\files')

def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'md5').hexdigest()

def exact_map(target, explicit=None):
    if len(target)!=32 or any(c not in '0123456789abcdef' for c in target):
        raise ValueError('Invalid beatmap MD5')
    if explicit:
        if digest(explicit)!=target:
            raise ValueError('Selected .osu has a different MD5')
        return explicit
    # The beatmap cache stores the .osu filename immediately after its MD5.
    # Treat the index as a hint and verify the actual bytes in all cases.
    idx = SONGS.parent/'osu!.db'
    name = None
    try:
        with idx.open('rb') as f:
            import mmap
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as db:
                at=db.find(b'\x0b\x20'+target.encode('ascii'))
                if at>=0:
                    name=read_string(BytesIO(db[at+34:at+34+2048]))
    except (OSError, ValueError, UnicodeError):
        pass
    if name and Path(name).name==name:
        for candidate in SONGS.rglob('*.osu'):
            if candidate.name.casefold()==name.casefold() and digest(candidate)==target:
                return candidate
    for candidate in SONGS.rglob('*.osu'):
        if digest(candidate)==target:
            return candidate
    # Map-only fallback for Lazer's content-addressed store, without opening its Realm.
    for folder in LAZER_FILES.glob('*/*'):
        if not folder.is_dir():
            continue
        for candidate in folder.iterdir():
            if len(candidate.name)!=64 or not candidate.is_file() or candidate.stat().st_size>32*1024**2:
                continue
            with candidate.open('rb') as f:
                prefix=f.read(64)
                if not prefix.removeprefix(b'\xef\xbb\xbf').lstrip().startswith(b'osu file format v'):
                    continue
                f.seek(0)
                if hashlib.file_digest(f,'md5').hexdigest()==target:
                    return candidate
    raise ValueError('Exact .osu missing from local beatmaps')

def simulate(source, beatmap, mods, version):
    # Bound and validate decompression before passing only the original compressed frames to the engine.
    frames=decompress(source.frames, FRAME_LIMIT)
    if not frames or len(frames)>FRAME_LIMIT:
        raise ValueError('Invalid frame block')
    result=subprocess.run([str(ENGINE),str(beatmap),source.beatmap,str(mods),str(version)],
                          input=source.frames,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          timeout=150,cwd=ENGINE.parent,check=False,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode and result.stderr.strip() == b'V1_SCORE_OVERFLOW':
        raise OverflowError(V1_LIMIT_MESSAGE)
    if result.returncode:
        raise RuntimeError(f'Engine exited {result.returncode}: '+result.stderr.decode('utf8','replace')[-2200:])
    data=json.loads(result.stdout)
    s=data['Score']
    stats=(s['Count300'],s['Count100'],s['Count50'],s['CountGeki'],s['CountKatu'],
           s['CountMiss'],s['Score'],s['Combo'],int(s['PerfectCombo']))
    return stats,data

