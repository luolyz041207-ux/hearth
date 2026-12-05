# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Hearth room service executable (HearthRoom.exe).

The company-PC independent-room install must work on machines without Python:
this bundles the entire room service into one exe. Invoked as
`HearthRoom.exe --config <path> serve` by the installer's logon task."""
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

native = Path(SPECPATH).resolve()
root = native.parents[1]  # Z:\Hearth

hidden = collect_submodules("hearth") + ["zstandard", "psutil"]

a = Analysis(
    [str(root / "hearth.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["webview", "tkinter", "PySide6", "PyQt5", "PyQt6",
              "hearth.qwenwork_webview_inspect", "hearth.qwenwork_webview_probe", "hearth.qwenwork_webview_roundtrip"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="HearthRoom",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
