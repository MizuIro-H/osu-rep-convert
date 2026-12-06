"""Build the Windows GUI executable from the sibling runtime and launcher sources."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parent
def build(destination):
    runtime = root/'runtime'
    with TemporaryDirectory(dir=root,prefix='compile-') as tempdir:
        scratch = Path(tempdir)
        with ZipFile(scratch/'payload.zip','x',compression=ZIP_DEFLATED,compresslevel=8) as package:
            for f in sorted(runtime.rglob('*')):
                if f.is_file():
                    package.write(f,f.relative_to(runtime).as_posix())
        (scratch/'payload.rc').write_text('101 RCDATA "payload.zip"\n',encoding='ascii',newline='\n')
        subprocess.run(['windres','-i','payload.rc','-o','payload.o'],cwd=scratch,check=True)
        output=scratch/'offline_gui.exe'
        subprocess.run(['gcc','-Os','-s','-static','-municode','-mwindows',str(root/'launcher.c'),'payload.o',
                        '-lshell32','-luser32','-o',str(output)],cwd=scratch,check=True)
        with output.open('rb') as src, destination.open('xb') as dst:
            shutil.copyfileobj(src,dst)
        return destination.stat().st_size
if __name__=='__main__':
    path=Path(sys.argv[1]).resolve()
    print(path,build(path))

