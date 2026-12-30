# -*- mode: python ; coding: utf-8 -*-

import re
import sys
from pathlib import Path

is_windows = sys.platform == 'win32'
version_info = None
if is_windows:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
        VarStruct, VSVersionInfo,
    )

    source = Path(SPECPATH, 'core', '__init__.py').read_text(encoding='utf-8')
    version = re.search(r"^__version__ = '([0-9.]+)'", source, re.MULTILINE).group(1)
    windows_version = tuple(map(int, version.split('.'))) + (0,)
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=windows_version, prodvers=windows_version, fileType=1),
        kids=[
            StringFileInfo([StringTable('040904B0', [
                StringStruct('CompanyName', 'INformigados'),
                StringStruct('FileDescription', 'RevivaX'),
                StringStruct('FileVersion', version),
                StringStruct('ProductName', 'RevivaX'),
                StringStruct('ProductVersion', version),
            ])]),
            VarFileInfo([VarStruct('Translation', [1033, 1200])]),
        ],
    )

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('web/templates', 'templates'),
        ('web/static', 'static'),
        ('core/signatures/builtin.json', 'core/signatures'),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='RevivaX',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=not is_windows,
    uac_admin=is_windows,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='web/static/images/revivax.ico' if is_windows else None,
    version=version_info,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='RevivaX',
)
