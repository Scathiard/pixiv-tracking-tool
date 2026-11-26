# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import os

version_namespace = {}
exec(Path('src/version.py').read_text(encoding='utf-8'), version_namespace)
EXE_NAME = os.environ.get('PIXIV_EXE_NAME') or version_namespace['EXE_NAME']

a = Analysis(
    ['run.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('src/templates', 'src/templates'),
        ('static', 'static'),
        (os.environ.get('PIXIV_FRONTEND_DIST', 'frontend/dist'), 'frontend/dist'),
    ],
    hiddenimports=[
        'jinja2.ext',
        'PIL',
        'PIL.Image',
        'pystray',
        'pystray._win32',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'gallery_dl', 'tkinter', '_tkinter', 'tcl', 'tk',
        'unittest', 'pydoc', 'doctest', 'pdb', 'pytest', '_pytest',
        'numpy.testing', 'sqlalchemy.testing',
    ],
    noarchive=False,
    optimize=0,
)

a.datas = [entry for entry in a.datas
           if entry[0].replace('\\', '/').split('/')[0].lower() not in {'_tcl_data', '_tk_data'}]

sqlite_dll = os.environ.get('PIXIV_SQLITE_DLL')
if sqlite_dll:
    a.binaries = [b for b in a.binaries if b[0].lower() != 'sqlite3.dll']
    a.binaries.append(('sqlite3.dll', sqlite_dll, 'BINARY'))

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=EXE_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
