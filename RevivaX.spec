# -*- mode: python ; coding: utf-8 -*-

import re
import sys
from pathlib import Path

is_windows = sys.platform == 'win32'
is_macos = sys.platform == 'darwin'
source = Path(SPECPATH, 'core', '__init__.py').read_text(encoding='utf-8')
version = re.search(r"^__version__ = '([0-9.]+)'", source, re.MULTILINE).group(1)
smartmontools = Path(SPECPATH, 'build', 'smartmontools')
smartctl = smartmontools / ('smartctl.exe' if is_windows else 'smartctl')
smartctl_files = [smartmontools / name for name in (
    'drivedb.h', 'SMARTMONTOOLS-COPYING.txt', 'smartmontools-7.5.tar.gz',
)]
if not all(path.is_file() for path in [smartctl, *smartctl_files]):
    raise SystemExit('Run python scripts/prepare_smartctl.py before packaging RevivaX.')
version_info = None
if is_windows:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
        VarStruct, VSVersionInfo,
    )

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
    binaries=[(str(smartctl), 'tools')],
    datas=[
        ('web/templates', 'templates'),
        ('web/static', 'static'),
        ('core/signatures/builtin.json', 'core/signatures'),
        ('core/signatures/pronom.json', 'core/signatures'),
        *((str(path), 'tools') for path in smartctl_files),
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
    console=not (is_windows or is_macos),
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
    upx_exclude=['smartctl', 'smartctl.exe'],
    name='RevivaX',
)
if is_macos:
    app = BUNDLE(
        coll,
        name='RevivaX.app',
        bundle_identifier='br.com.informigados.revivax',
        version=version,
        info_plist={'NSHighResolutionCapable': True},
    )
