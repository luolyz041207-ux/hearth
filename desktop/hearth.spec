# -*- mode: python ; coding: utf-8 -*-
# 采纳阿茶打包草稿，补上她标出的漏项：hearth.py 进 datas。
# 还没实打包。_MEIPASS 布局要打一次包才能定。
from PyInstaller.utils.hooks import collect_submodules
import sys
from pathlib import Path

# collect_submodules runs before Analysis applies pathex; make the package
# visible while evaluating this spec, not only during the later analysis.
repo = Path(SPECPATH).resolve().parent
sys.path.insert(0, str(repo))
hearth_modules = collect_submodules('hearth')
if not {'hearth.config', 'hearth.server'} <= set(hearth_modules):
    raise RuntimeError('Hearth modules were not discovered for the desktop bundle')

block_cipher = None

# 打包成目录版后 _MEIPASS\hearth 只放 web/adapters 会变成“命名空间包”，
# 把 PYZ 里的 hearth.config/hearth.server 挡住（实测报 cannot import name 'config'）。
# 干脆整个包按数据文件铺一份，文件系统包是完整的，run_path 稳定。
datas = [
    (str(repo / 'hearth.py'), '.'),
    (str(repo / 'hearth'), 'hearth'),
    (str(repo / 'config.example.json'), '.'),
]
# Only the approved style files travel with the app, never member journals or credentials.
datas += [(str(path), str(Path('data') / 'agents' / path.parent.name))
          for path in (repo / 'data' / 'agents').glob('*/persona.md')]

a = Analysis(
    ['desktop_main.py'],
    pathex=[str(repo), str(repo / 'desktop')],
    binaries=[],
    datas=datas,
    # 主人在 #2198 指出的坑：hearth.py 里 cmd_serve 是动态 from hearth.server import serve，
    # 只收 adapters 会漏 server（exe 双击报 No module named hearth.server）。整包全收。
    hiddenimports=hearth_modules,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    [],
    name='Hearth',
    icon=str(repo / 'hearth' / 'web' / 'hearth.ico'),
    console=False,
    exclude_binaries=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    name='Hearth',
)
