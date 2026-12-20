"""--no-keep-backup：串流成功完成後清除 backup/{標題}/

- 沒有同步解密：整個資料夾刪除
- 有同步解密（--decrypt）：只保留解密結果
    HLS：decrypted/ 資料夾。其中的 media.m3u8 以 ../fragments/ 參照 init（EXT-X-MAP）與未加密的片段，
         刪除 fragments/ 前先把這些檔案移進 decrypted/ 並改寫參照，保留下來的清單仍可直接播放 / 合併
    DASH：*.decrypted.* 檔案（CENC 解密後的各軌）
- 其餘（原始片段、金鑰、播放清單備份、store.json）全部刪除

Windows 上標題很長時路徑會超過 260 字元，一律以 \\\\?\\ 前綴操作。
"""
import os
import re
import shutil
import sys
from pathlib import Path

DECRYPTED_DIR = "decrypted"
_FRAGMENT_REF = re.compile(r'\.\./fragments/([^"\r\n]+)')


def _long(path: Path) -> str:
    text = os.path.abspath(path)
    if sys.platform == "win32" and not text.startswith("\\\\?\\"):
        return "\\\\?\\" + text
    return text


def _is_kept_file(name: str) -> bool:
    return ".decrypted." in name


def _localize_playlist(playlist: str) -> int:
    """把 decrypted/media.m3u8 參照的 ../fragments/ 檔案移進 decrypted/，回傳移動的檔案數"""
    folder = os.path.dirname(playlist)
    fragments = os.path.join(os.path.dirname(folder), "fragments")
    with open(playlist, encoding="utf-8") as f:
        text = f.read()
    moved = 0
    for name in sorted(set(_FRAGMENT_REF.findall(text))):
        src, dst = os.path.join(fragments, name), os.path.join(folder, name)
        if os.path.exists(src) and not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            moved += 1
    new_text = _FRAGMENT_REF.sub(r"\1", text)
    if new_text != text:
        tmp = playlist + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.replace(tmp, playlist)
    return moved


def _prune(folder: str) -> bool:
    """刪除 folder 中所有非解密結果；回傳 folder 內是否還有保留的內容"""
    kept = False
    with os.scandir(folder) as entries:
        items = list(entries)
    for entry in items:
        if entry.is_dir(follow_symlinks=False):
            if entry.name == DECRYPTED_DIR:
                kept = True
            elif _prune(entry.path):
                kept = True
            else:
                os.rmdir(entry.path)
        elif _is_kept_file(entry.name):
            kept = True
        else:
            os.unlink(entry.path)
    return kept


def has_decrypted(backup: Path) -> bool:
    """backup 中是否有任何同步解密的結果"""
    root = _long(backup)
    if not os.path.isdir(root):
        return False
    for dirpath, dirnames, filenames in os.walk(root):
        if DECRYPTED_DIR in dirnames or any(_is_kept_file(n) for n in filenames):
            return True
    return False


def remove_backup(backup: Path, keep_decrypted: bool) -> bool:
    """清除備份；回傳是否保留了任何解密結果。backup/ 因此變成空資料夾時一併移除"""
    root = _long(backup)
    if not os.path.isdir(root):
        return False
    kept = False
    if keep_decrypted:
        for dirpath, dirnames, filenames in os.walk(root):
            if os.path.basename(dirpath) == DECRYPTED_DIR and "media.m3u8" in filenames:
                _localize_playlist(os.path.join(dirpath, "media.m3u8"))
        kept = _prune(root)
    if not kept:
        shutil.rmtree(root)
    parent = os.path.dirname(root)
    if os.path.basename(parent) == "backup":
        try:
            os.rmdir(parent)        # 只在 backup/ 已經空了時成功
        except OSError:
            pass
    return kept
