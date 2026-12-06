"""Serve the included Go module archives as a local file proxy for the offline build."""
from pathlib import Path
from zipfile import ZipFile
import json
import shutil
root = Path(__file__).resolve().parent
for source in (root/'modules').glob('*.zip'):
    name, version = source.stem.split('@')
    module = name.replace('__', '/')
    escaped = ''.join('!' + c.lower() if c.isupper() else c for c in module)
    target = root/'proxy'/escaped/'@v'
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target/(version+'.zip'))
    with ZipFile(source) as archive:
        mod = module+'@'+version+'/go.mod'
        data = archive.read(mod) if mod in archive.namelist() else ('module '+module+'\n').encode()
    (target/(version+'.mod')).write_bytes(data)
    (target/(version+'.info')).write_text(json.dumps({'Version': version}),encoding='ascii', newline='\n')

