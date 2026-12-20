# PyInstaller 打包設定（GUI 版）：python -m PyInstaller StreamDownloaderGUI.spec --noconfirm
# → dist/StreamDownloaderGUI.exe（視窗程式，不開主控台；ffmpeg 內嵌方式與 CLI 版相同）
import os
import shutil
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


def find_ffmpeg():
    candidates = [os.environ.get("FFMPEG_BIN"),
                  r"C:\ProgramData\chocolatey\lib\ffmpeg\tools\ffmpeg\bin\ffmpeg.exe",
                  shutil.which("ffmpeg")]
    for c in candidates:
        # chocolatey 的 PATH 上是 shim（數百 KB），不能內嵌
        if c and Path(c).is_file() and Path(c).stat().st_size > 10_000_000:
            return c
    return None


ffmpeg = find_ffmpeg()
print(f"[spec] ffmpeg: {ffmpeg or '不內嵌'}")

a = Analysis(
    ["streamdl_gui/__main__.py"],
    pathex=["."],
    binaries=[(ffmpeg, ".")] if ffmpeg else [],
    datas=[("streamdl_gui/assets/icon.ico", "streamdl_gui/assets")],     # 視窗左上角與工作列圖示
    # 提取器以 pkgutil 動態載入、Fetcher / Protocol 為延遲匯入，必須明確收集
    hiddenimports=collect_submodules("streamdl") + collect_submodules("streamdl_gui")
                  + collect_submodules("rich._unicode_data"),
    excludes=["pytest", "PyQt5", "PyQt6", "PySide2", "PySide6", "matplotlib",
              "numpy", "pandas", "scipy", "IPython", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="StreamDownloaderGUI",
    icon="streamdl_gui/assets/icon.ico",
    console=False,
    upx=False,
)
