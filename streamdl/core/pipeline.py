"""主流程：match → extract → 各串流 protocol.run() → postprocess

取代舊的「任務池 + 節點串接」：流程以一般 async 函式表達，
並行由 TaskGroup（串流層級）與 Fetcher 內的 Semaphore（請求層級）控制；
TaskGroup 結束即代表全部完成，不需要毒藥丸 / soft_stop。
"""
import asyncio
import json
import os
import traceback
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from ..extractor import ExtractContext, LOAD_ERRORS, find_extractor, load_plugins
from ..extractor._extractor import options_for
from ..fetcher import FetchRequest, create_fetcher, fetch_with_retry
from ..postprocess import merge_playlist
from ..postprocess.cleanup import has_decrypted, remove_backup
from ..protocol import StreamContext, StreamError, StreamResult, protocol_for
from ..protocol.base import SelectionCancelled
from ..session import SessionManager
from ..utils import log, runlog
from ..utils.paths import (StreamPaths, long_path, path_exists, sanitize_filename, sniff_extension,
                           url_basename)
from . import claims
from .models import AttachmentKind, AttachmentSpec, MediaJob, StreamKind, StreamSpec
from .options import Options
from .result import AttachmentOutcome, DownloadResult, StreamOutcome


def _where(e: BaseException) -> str:
    """錯誤發生在本專案內的最後位置（略過第三方套件），方便回報問題"""
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f"{Path(__file__).parents[1]}" in f.filename]
    f = frames[-1] if frames else traceback.extract_tb(e.__traceback__)[-1]
    return f"{Path(f.filename).name}:{f.lineno}"


def _describe(e: BaseException) -> str:
    first = str(e).splitlines()[0] if str(e) else ""
    return f"{type(e).__name__}: {first}（{_where(e)}）"


def _same_source(backup: Path, url: str) -> bool:
    """備份資料夾中的續傳資料是否都來自這個網址（不比較查詢參數）"""
    def identity(value: str) -> str:
        parts = urlsplit(value)
        return f"{parts.netloc}{parts.path}".casefold()

    sources = []
    root = Path(long_path(backup))      # 標題很長時一般路徑讀不到
    for store in (root / "store.json", *root.glob("*/store.json")):
        try:
            sources.append(json.loads(store.read_text(encoding="utf-8")).get("source_url") or "")
        except (OSError, ValueError, AttributeError):
            continue
    return bool(sources) and all(identity(s) == identity(url) for s in sources)


BACKUP_RETRIES = 5


class Pipeline:
    def __init__(self, options: Options, stop: Optional[asyncio.Event] = None):
        self.options = options
        self.stop = stop or asyncio.Event()
        self.sessions = SessionManager()
        self.fetcher = create_fetcher(options.fetcher, self.sessions, options)
        self.ctx = ExtractContext(options=options, sessions=self.sessions, stop=self.stop)
        self.extractor_name: Optional[str] = None
        self.last_error: Optional[str] = None

    async def run(self, url: str) -> DownloadResult:
        """執行一次下載；期間所有訊息另外寫入記錄檔（--log-file）"""
        run_log = await asyncio.to_thread(runlog.open_run, self.options)
        token = runlog.CURRENT.set(run_log)
        try:
            if run_log is not None:
                await self._log_environment(run_log)
            result = await self._run(url)
            if run_log is not None:
                result.log_file = run_log.path
                run_log.raw(f"結果：{'成功' if result.ok else '未完成'}；警告 {run_log.warnings}、錯誤 {run_log.errors}")
                if not result.ok or run_log.errors:
                    await log.info(f"詳細記錄：{run_log.path}（回報問題時請附上）")
            return result
        except (asyncio.CancelledError, KeyboardInterrupt):
            if run_log is not None:
                run_log.write("WARNING", "已中斷")
            raise
        except BaseException as e:
            runlog.write_exception("未預期的錯誤", e)
            raise
        finally:
            runlog.CURRENT.reset(token)
            if run_log is not None:
                run_log.close()

    async def _log_environment(self, run_log: "runlog.RunLog") -> None:
        try:
            lines = await asyncio.to_thread(runlog.environment, self.options)
        except Exception as e:
            run_log.write("WARNING", "讀取環境資訊失敗", exc=e)
            return
        if self.options.verbose:
            for line in lines:
                await log.debug(line)       # 也寫入記錄檔
        else:
            run_log.raw("\n".join(lines))

    async def _run(self, url: str) -> DownloadResult:
        try:
            job = await self.extract(url)
            if job is None:
                return DownloadResult(url=url, extractor=self.extractor_name, error=self.last_error)
            result = await self.execute(job)
            result.url, result.extractor = url, self.extractor_name
            return result
        finally:
            await self.fetcher.aclose()
            await self.sessions.aclose()        # 停止 cookies 同步；瀏覽器本身不受影響
            await self._keep_browsers_open()
            await self.ctx.close()

    async def _keep_browsers_open(self) -> None:
        """有開啟的瀏覽器時，等使用者決定何時關閉（例如下載完成後繼續觀看直播到結束）"""
        if not (self.ctx.browsers and self.options.keep_browser and log.interactive()) or self.stop.is_set():
            return
        if not self.options.media:      # --no-media 不進入直播間，沒有需要繼續觀看的瀏覽器
            return
        await log.state("lingering")
        await log.info(f"全部任務已結束，{len(self.ctx.browsers)} 個瀏覽器仍保持開啟，可以繼續觀看")
        await log.ask("按 Enter 關閉瀏覽器並結束（或按 Ctrl+C）…", stop=self.stop)

    # ---------------- 解析 ----------------
    async def extract(self, url: str) -> Optional[MediaJob]:
        if self.options.plugin_dirs:
            for err in load_plugins(self.options.plugin_dirs):
                await log.warning(err)
        extractor = find_extractor(url)
        for name, err in LOAD_ERRORS.items():
            await log.debug(f"提取器載入失敗 {name}: {err}")
        if extractor is None:
            self.last_error = f"沒有支援此網址的提取器：{url}"
            await log.error(self.last_error)
            return None
        self.extractor_name = extractor.config.name or type(extractor).__name__
        await log.info(f"使用提取器：{self.extractor_name}")
        self.ctx.options = options_for(self.options, extractor, url)     # 帳密只交給對應的網站
        try:
            return await extractor.extract(url, self.ctx)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.last_error = f"解析失敗：{_describe(e)}"
            await log.error(self.last_error)
            return None

    # ---------------- 執行 ----------------
    async def execute(self, job: MediaJob) -> DownloadResult:
        output_dir = Path(job.output_dir or self.options.output)
        result = DownloadResult(url=self.options.url, title=job.title, output_dir=output_dir)
        if not self.options.media:
            job.streams = []
        if not self.options.attachment:
            job.attachments = []
        if not job.streams and not job.attachments:
            await log.warning("提取結果沒有任何可下載的內容")
            return result

        await log.state("job", title=job.title, extractor=self.extractor_name, streams=len(job.streams))
        try:
            async with asyncio.TaskGroup() as tg:
                stream_tasks = [tg.create_task(self._run_stream(s, output_dir)) for s in job.streams]
                attach_task = tg.create_task(self._download_attachments(job.attachments, output_dir)) if job.attachments else None
            result.streams = [t.result() for t in stream_tasks]
            if attach_task:
                result.attachments = attach_task.result()
        except* SelectionCancelled:
            self.stop.set()         # 不保留瀏覽器
            result.cancelled, result.error = True, "已取消選擇畫質"
        finally:
            claims.release(self)
        return result

    async def _run_stream(self, stream: StreamSpec, output_dir: Path) -> StreamOutcome:
        """單一串流失敗不影響其他串流"""
        paths = StreamPaths(output_dir, stream.title)
        backup = paths.backup
        outcome = StreamOutcome(title=stream.title, kind=stream.kind, url=stream.url, ok=False,
                                backup=backup if backup.exists() else None)
        if not claims.claim(paths.output_dir / paths.title, self):
            outcome.error = (f"另一個進行中的下載正在寫入同名的輸出（{paths.output_dir / paths.title}）；"
                             f"請等它結束後重試，或改用不同的標題 / 輸出資料夾")
            await log.error(f"[{stream.title}] {outcome.error}")
            return outcome
        await log.state("downloading")
        await log.state("stream", title=paths.title, kind=stream.kind.value)
        await self._announce_files(stream, paths)
        ctx = StreamContext(stream=stream, options=self.options, sessions=self.sessions,
                            fetcher=self.fetcher, output_dir=output_dir, stop=self.stop)
        try:
            result: StreamResult = await protocol_for(stream.kind)(ctx).run()
        except SelectionCancelled:
            raise
        except (StreamError, NotImplementedError) as e:
            outcome.error = str(e)
            await log.error(f"[{stream.title}] {e}")
            return outcome
        except Exception as e:
            outcome.error = f"未預期的錯誤：{_describe(e)}"
            await log.error(f"[{stream.title}] {outcome.error}")
            return outcome
        finally:
            outcome.backup = backup if backup.exists() else None

        outcome.failed = list(result.failed)
        ok = result.complete
        if result.playlist and result.output and self.options.merge:
            if result.complete:
                try:
                    ok = await merge_playlist(result.playlist, result.output, self.options.ffmpeg,
                                              audio=result.audio_playlist, audio_offset=result.audio_offset)
                except Exception as e:      # 例如無法啟動 ffmpeg：立即顯示原因，不要等到程式結束
                    ok = False
                    await log.error(f"[{stream.title}] 合併時發生錯誤：{_describe(e)}；"
                                    f"片段已保留，可手動合併：{result.playlist}")
                if not ok:
                    outcome.error = "合併失敗"
            else:
                await log.warning(f"[{stream.title}] 有 {len(result.failed)} 個片段失敗，未合併。"
                                  f"重新執行相同指令即可續傳；或手動合併：{result.playlist}")
        outcome.ok = ok
        if ok and result.output and result.output.exists():
            outcome.output = result.output
            await log.state("output", title=paths.title, path=os.path.abspath(result.output))
        if ok and not self.options.keep_backup and backup.exists():
            await self._remove_backup(stream, backup, outcome)
        return outcome

    async def _announce_files(self, stream: StreamSpec, paths: StreamPaths) -> None:
        """告訴前端這個串流會寫入哪些位置（供移動 / 刪除任務使用）
        used：續傳資料所在；created：開始前不存在、因此確定屬於本次下載的項目"""
        if stream.kind is StreamKind.FILE:
            ext = Path(url_basename(stream.url)).suffix or ".bin"
            outputs = [paths.output_dir / f"{paths.title}{ext}"]
        else:
            outputs = [paths.final("mp4"), paths.final("m4a")]
        outputs += [o.with_name(o.stem + ".merging" + o.suffix) for o in outputs]
        outputs += [o.with_name(o.name + ".part") for o in outputs]
        backup = paths.backup
        created = [p for p in (backup, *outputs) if not path_exists(p)]
        if path_exists(backup) and _same_source(backup, stream.url):
            created.append(backup)          # 同一來源的續傳資料
        await self._files(used=[backup], created=created)

    async def _files(self, used=(), created=()) -> None:
        # 用 abspath：resolve() 會讀磁碟（長路徑可能失敗），也會把對應的網路磁碟換成 UNC 路徑
        base = Path(os.path.abspath(self.options.output))
        dirs = set()                        # 尚不存在的上層資料夾：清空後可一併移除
        for path in created:
            parent = Path(os.path.abspath(path)).parent
            while parent != base and base in parent.parents and not path_exists(parent):
                dirs.add(parent)
                parent = parent.parent
        await log.state("files", used=[os.path.abspath(p) for p in used],
                        created=[os.path.abspath(p) for p in created], dirs=sorted(map(str, dirs)))

    async def _remove_backup(self, stream: StreamSpec, backup: Path, outcome: StreamOutcome) -> None:
        """--no-keep-backup：成功完成後刪除備份；開啟同步解密時保留解密結果。
        沒有合併後的檔案、也沒有解密結果時不刪除（否則會失去全部內容）"""
        keep_decrypted = self.options.decrypt and await asyncio.to_thread(has_decrypted, backup)
        if outcome.output is None and not keep_decrypted:
            await log.warning(f"[{stream.title}] 沒有合併後的檔案，保留備份：{backup}")
            return
        for attempt in range(BACKUP_RETRIES):
            try:
                kept = await asyncio.to_thread(remove_backup, backup, keep_decrypted)
                break
            except OSError as e:        # 其他程式（預覽、防毒軟體）正在讀取某個檔案
                if attempt == BACKUP_RETRIES - 1:
                    await log.warning(f"[{stream.title}] 刪除備份失敗（{e}），請手動刪除：{backup}")
                    return
                await asyncio.sleep(0.3)
        outcome.backup = backup if kept else None
        await log.info(f"[{stream.title}] 已刪除備份" + ("，保留解密後的檔案" if kept else ""))

    async def _download_attachments(self, items: list[AttachmentSpec], output_dir: Path) -> list[AttachmentOutcome]:
        async def one(item: AttachmentSpec) -> AttachmentOutcome:
            dest = output_dir / item.path
            dest = dest.with_name(sanitize_filename(dest.name))
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not claims.claim(dest, self):
                await log.warning(f"另一個進行中的下載正在寫入同一個附件，略過：{dest}")
                return AttachmentOutcome(dest, False, item.url)
            existed = path_exists(dest)
            if not existed:
                await self._files(created=[dest, self.fetcher.part_path(dest)])
            if item.kind is AttachmentKind.JSON:
                dest.write_text(json.dumps(item.data, ensure_ascii=False, indent=2), encoding="utf-8")
                return AttachmentOutcome(dest, True)
            if item.kind is AttachmentKind.TEXT:
                dest.write_text(str(item.data), encoding="utf-8")
                return AttachmentOutcome(dest, True)
            if not dest.suffix:     # 網址沒有副檔名（例如圖片伺服器）：下載後依內容補上
                done = next((p for p in dest.parent.glob(dest.name + ".*") if p.suffix != ".part"), None)
                if done is not None:
                    return AttachmentOutcome(done, True, item.url)
            if path_exists(dest):
                return AttachmentOutcome(dest, True, item.url)
            res = await fetch_with_retry(self.fetcher, FetchRequest(url=item.url, dest=dest, session_id=item.session_id),
                                         retries=self.options.retries)
            if not res.ok:
                await log.warning(f"附件下載失敗：{item.url}（{res.error or res.status}）")
            elif not dest.suffix and dest.exists():
                dest = dest.replace(dest.with_name(dest.name + sniff_extension(dest)))
                if not existed:
                    await self._files(created=[dest])
            return AttachmentOutcome(dest, res.ok, item.url)

        results = await asyncio.gather(*(one(i) for i in items))
        await log.info(f"附件：成功 {sum(r.ok for r in results)} / {len(results)}")
        return list(results)
