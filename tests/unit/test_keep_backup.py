"""--no-keep-backup：成功後刪除 backup，開啟同步解密時保留解密結果"""
import asyncio

import pytest

from streamdl.core.models import MediaJob, StreamKind, StreamSpec
from streamdl.core.options import Options
from streamdl.core.pipeline import Pipeline
from streamdl.postprocess.cleanup import has_decrypted, remove_backup
from streamdl.session import cookies as ct

from .test_hls_e2e import FIRST_EXISTING, LAST, plain, server  # noqa: F401  (server 為 fixture)


def make_hls_backup(root):
    """模擬 HLS 備份：init 與一個未加密片段只在 fragments/，解密清單以 ../fragments/ 參照"""
    frag, dec, pl = root / "fragments", root / "decrypted", root / "playlists"
    for d in (frag, dec, pl):
        d.mkdir(parents=True)
    (frag / "init.mp4").write_bytes(b"init")
    (frag / "0000000000.m4s").write_bytes(b"plain")
    (frag / "0000000001.m4s").write_bytes(b"encrypted")
    (frag / "key.bin").write_bytes(b"k" * 16)
    (frag / "media.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
    (dec / "0000000001.m4s").write_bytes(b"decrypted")
    (dec / "media.m3u8").write_text(
        '#EXTM3U\n#EXT-X-MAP:URI="../fragments/init.mp4"\n#EXTINF:2.000,\n../fragments/0000000000.m4s\n'
        '#EXTINF:2.000,\n0000000001.m4s\n#EXT-X-ENDLIST\n', encoding="utf-8")
    (pl / "master.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
    (root / "store.json").write_text("{}", encoding="utf-8")


def test_remove_all_when_not_keeping_decrypted(tmp_path):
    backup = tmp_path / "backup" / "標題"
    make_hls_backup(backup)
    assert remove_backup(backup, keep_decrypted=False) is False
    assert not (tmp_path / "backup").exists()       # 空的 backup/ 一併移除


def test_keep_decrypted_and_localize_playlist(tmp_path):
    backup = tmp_path / "backup" / "標題"
    make_hls_backup(backup / "video")               # 分軌（video/、audio/）結構
    make_hls_backup(backup / "audio")
    assert has_decrypted(backup)
    assert remove_backup(backup, keep_decrypted=True) is True
    for track in ("video", "audio"):
        dec = backup / track / "decrypted"
        assert sorted(p.name for p in (backup / track).iterdir()) == ["decrypted"]
        assert sorted(p.name for p in dec.iterdir()) == ["0000000000.m4s", "0000000001.m4s", "init.mp4", "media.m3u8"]
        text = (dec / "media.m3u8").read_text(encoding="utf-8")
        assert "../fragments/" not in text and 'URI="init.mp4"' in text and "\n0000000000.m4s\n" in text
        assert (dec / "0000000001.m4s").read_bytes() == b"decrypted"
    assert not (backup / "store.json").exists()


def test_keep_dash_decrypted_files(tmp_path):
    backup = tmp_path / "backup" / "dash"
    (backup / "fragments").mkdir(parents=True)
    (backup / "fragments" / "video.mp4").write_bytes(b"enc")
    (backup / "fragments" / "video.decrypted.mp4").write_bytes(b"dec")
    (backup / "store.json").write_text("{}", encoding="utf-8")
    assert remove_backup(backup, keep_decrypted=True) is True
    assert [p.name for p in backup.rglob("*") if p.is_file()] == ["video.decrypted.mp4"]


def test_other_titles_in_backup_untouched(tmp_path):
    make_hls_backup(tmp_path / "backup" / "A")
    make_hls_backup(tmp_path / "backup" / "B")
    remove_backup(tmp_path / "backup" / "A", keep_decrypted=False)
    assert not (tmp_path / "backup" / "A").exists() and (tmp_path / "backup" / "B" / "store.json").exists()


# ---------------- 端對端（沿用 test_hls_e2e 的 AES-128 伺服器）----------------
def run_pipeline(server_url, tmp_path, **options):
    async def main():
        opts = Options(output=tmp_path, concurrency=4, retries=3, live_idle_limit=1, **options)
        pipe = Pipeline(opts)
        session = pipe.sessions.create(headers={"User-Agent": "test"})
        session.set_cookies([ct.make_cookie("token", "good", domain="127.0.0.1")])
        job = MediaJob(streams=[StreamSpec(kind=StreamKind.HLS, url=f"{server_url}/live/master.m3u8",
                                           title="demo", session_id=session.id)])
        try:
            return await pipe.execute(job)
        finally:
            await pipe.fetcher.aclose()
            await pipe.sessions.aclose()
    return asyncio.run(main())


def test_e2e_no_keep_backup_keeps_decrypted(server, tmp_path):     # noqa: F811
    result = run_pipeline(server, tmp_path, merge=False, decrypt=True, keep_backup=False)
    assert result.ok
    demo = tmp_path / "backup" / "demo"
    assert sorted(p.name for p in demo.iterdir()) == ["decrypted"]
    dec = demo / "decrypted"
    assert "../fragments/" not in (dec / "media.m3u8").read_text(encoding="utf-8")
    listed = [l for l in (dec / "media.m3u8").read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]
    assert listed and all((dec / name).is_file() for name in listed)
    assert (dec / listed[-1]).read_bytes() == plain(LAST)


def test_e2e_no_keep_backup_without_anything_to_keep(server, tmp_path):     # noqa: F811
    """沒有合併也沒有解密：刪除會失去全部內容，因此保留備份"""
    result = run_pipeline(server, tmp_path, merge=False, decrypt=False, keep_backup=False)
    assert result.ok
    assert (tmp_path / "backup" / "demo" / "fragments" / "media.m3u8").is_file()


def test_e2e_keep_backup_default(server, tmp_path):     # noqa: F811
    result = run_pipeline(server, tmp_path, merge=False, decrypt=True)
    assert result.ok and (tmp_path / "backup" / "demo" / "store.json").is_file()


@pytest.mark.parametrize("value", [True, False])
def test_cli_flag(value):
    from streamdl.cli import build_parser
    args = build_parser().parse_args(["--keep-backup" if value else "--no-keep-backup", "u"])
    assert Options(**vars(args)).keep_backup is value
