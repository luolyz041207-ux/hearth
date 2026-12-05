"""Hearth 每日备份。

备什么（不可替代的）：聊天历史 jsonl、成员记忆与状态 data/agents、群文件、
房间源码与配置、导引文档。不备什么（可再生的）：browser 缓存 1.4G、
code-approval 快照、desktop 构建产物、__pycache__。

保留最近 14 份。zip 放 Z:/Hearth-backups/——防误删防损坏，不防整盘暴毙
（真要防磁盘级故障得拷到别的盘，这点写在总报告里给主人决策）。
"""
import sys
import time
import zipfile
from pathlib import Path

BACKUP_DIR = Path(r'Z:\Hearth-backups')
KEEP = 14

INCLUDES = [
    # (根目录, 相对路径 glob 列表)
    (Path(r'Z:\Hearth'), [
        'config.json', 'hearth.py', 'Hearth.pyw', 'AGENTS.md',
        'hearth/**/*.py', 'docs/**/*', 'tests/**/*.py',
        'data/family.jsonl', 'data/agents/**/*', 'data/group-files/**/*',
        'data/digests/**/*', 'data/audit/**/*', 'data/logs/**/*', 'data/shared/**/*',
    ]),
    (Path(r'Z:\Hearth-company'), [
        'config.json', 'hearth.py', 'AGENTS.md',
        'data/company.jsonl',
    ]),
]
EXCLUDE_NAMES = {'__pycache__'}


def collect():
    files = []
    for root, globs in INCLUDES:
        for pattern in globs:
            for path in root.glob(pattern):
                if not path.is_file():
                    continue
                if any(part in EXCLUDE_NAMES for part in path.parts):
                    continue
                arcname = f"{root.name}/{path.relative_to(root)}"
                files.append((path, arcname))
    return files


def main():
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M')
    target = BACKUP_DIR / f'hearth-{stamp}.zip'
    files = collect()
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path, arcname in files:
            zf.write(path, arcname)
    size_mb = target.stat().st_size / 1024 / 1024
    print(f'backup written: {target} ({size_mb:.1f} MB, {len(files)} files)')

    # 完整性抽查：zip 能打开、名单对得上
    with zipfile.ZipFile(target) as zf:
        bad = zf.testzip()
        assert bad is None, f'corrupt entry: {bad}'
        assert len(zf.namelist()) == len(files)
    print('zip integrity: OK')

    backups = sorted(BACKUP_DIR.glob('hearth-*.zip'), key=lambda p: p.stat().st_mtime)
    while len(backups) > KEEP:
        victim = backups.pop(0)
        victim.unlink()
        print(f'rotated out: {victim.name}')
    print(f'backups kept: {len(backups)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
