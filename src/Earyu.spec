# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['hid', 'pystray', 'pystray._win32', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageTk', 'tkinter', 'tkinter.ttk']
hiddenimports += collect_submodules('pystray')


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('AutoSwitch.ps1', '.'), ('GetDefaultPlayback.ps1', '.'), ('qrcode.jpg', '.'), ('app.ico', '.')],
    hiddenimports=hiddenimports,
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
    a.binaries,
    a.datas,
    [],
    name='Earyu',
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
    icon=['app.ico'],
)
