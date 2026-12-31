"""wheel 用 find_packages 打包：缺 __init__.py 的資料夾會整個漏掉"""
from pathlib import Path

from setuptools import find_packages

ROOT = Path(__file__).resolve().parent.parent.parent


def test_every_source_folder_is_packaged():
    packaged = set(find_packages(str(ROOT), include=["streamdl", "streamdl.*", "streamdl_gui", "streamdl_gui.*"]))
    folders = {".".join(path.parent.relative_to(ROOT).parts)
               for top in ("streamdl", "streamdl_gui") for path in (ROOT / top).rglob("*.py")}
    assert folders - packaged == set()
