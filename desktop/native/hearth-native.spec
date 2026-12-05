# -*- mode: python ; coding: utf-8 -*-
from importlib.metadata import distribution
from pathlib import Path

native = Path(SPECPATH).resolve()
root = native.parents[1]
icon = root / "hearth" / "web" / "hearth.ico"
datas = [(str(icon), "."), (str(root / "LICENSE"), "licenses/Hearth"), (str(native / "guide.html"), ".")]
for name in ("PySide6-Essentials", "shiboken6"):
    package = distribution(name)
    for file in package.files or []:
        if len(file.parts) > 2 and file.parts[0].endswith(".dist-info") and file.parts[1] == "licenses":
            datas.append((str(package.locate_file(file)), f"licenses/{name}"))

a = Analysis(
    [str(native / "hearth_native.py")],
    pathex=[str(native)],
    datas=datas,
    excludes=["PySide6.QtWebEngineQuick", "PySide6.QtQml", "PySide6.QtQuick", "webview", "hearth", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="HearthNative", icon=str(icon), console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="HearthNative")
