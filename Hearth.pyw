# 双击打开 Hearth：服务没在跑就在后台起，然后打开聊天窗口。
import runpy
import sys
from pathlib import Path

sys.argv = [str(Path(__file__).with_name("hearth.py")), "app"]
runpy.run_path(sys.argv[0], run_name="__main__")
