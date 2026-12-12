"""合併：標題很長時 backup/{標題}/decrypted 超過 Windows 的 260 字元，ffmpeg 不能以它作為工作目錄啟動"""
import asyncio
import shutil
import subprocess

import pytest

from streamdl.postprocess import find_ffmpeg, merge_playlist

TITLE = "KAMITSUBAKI WARS 2026 神椿後楽園戦線 at Kanadevia Hall [DAY-2] 春猿火 4th ONE-MAN LIVE 「UNITY - Our Resonance -」 アーカイブ"


@pytest.mark.skipif(find_ffmpeg("ffmpeg") is None, reason="需要 ffmpeg")
def test_merge_under_long_path(tmp_path):
    exe = find_ffmpeg("ffmpeg")
    gen = tmp_path / "gen"
    gen.mkdir()
    subprocess.run([exe, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=4:size=160x120:rate=25",
                    "-c:v", "libx264", "-g", "25", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0",
                    str(gen / "i.m3u8")], check=True)
    root = tmp_path / TITLE
    backup = root / "backup" / TITLE
    fragments, decrypted = backup / "fragments", backup / "decrypted"
    fragments.mkdir(parents=True)
    decrypted.mkdir()
    segs = sorted(p.name for p in gen.glob("*.ts"))
    for name in segs:
        shutil.copy(gen / name, fragments / name)
    playlist = decrypted / "media.m3u8"
    playlist.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:2\n"
                        + "".join(f"#EXTINF:2.0,\n../fragments/{n}\n" for n in segs) + "#EXT-X-ENDLIST\n",
                        encoding="utf-8")
    output = root / f"{TITLE}.mp4"
    assert len(str(decrypted)) > 260

    assert asyncio.run(merge_playlist(playlist, output, exe)) is True
    assert output.stat().st_size > 0
