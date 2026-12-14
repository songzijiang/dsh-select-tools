# -*- coding: utf-8 -*-
"""打包成单文件 exe：python tools/build_exe.py

依赖：pip install pyinstaller
产物：dist/SelectTools.exe
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    if shutil.which("pyinstaller") is None:
        print("未检测到 pyinstaller，正在安装…")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", "SelectTools",
        "--onefile",
        "--windowed",
        "--add-data", f"{ROOT / 'src'};src",
        # assets 也要进去：球头像（orb-avatar.gif）和退出/重启 DSH 的助手脚本模板
        # （dsh-control.ps1）都在里面 —— 两者都按 <exe>/assets 找，缺了就各自降级
        # （头像变自绘圆、退出 DSH 报"准备脚本失败"）。
        "--add-data", f"{ROOT / 'assets'};assets",
        "--hidden-import", "PySide6.QtSvg",
        "--hidden-import", "PySide6.QtNetwork",
        # 朗读（speech.py）在函数里才 import QtMultimedia，静态分析看不到；少了它打包版
        # 点「朗读」只会报"没有可用的音频播放组件"。
        "--hidden-import", "PySide6.QtMultimedia",
        "--hidden-import", "edge_tts",
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.Qt3DCore",
        "--exclude-module", "PySide6.QtCharts",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtQml",
        str(ROOT / "run.py"),
    ]
    print("执行：", " ".join(args))
    return subprocess.call(args, cwd=str(ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
