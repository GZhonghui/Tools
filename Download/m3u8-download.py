#!/usr/bin/env python3
"""下载 m3u / m3u8 播放列表里的每个文件；Python 3.9+，仅使用标准库。

运行前修改顶部的配置，再执行（不需要命令行参数）：
    python3 m3u8-download.py
前提：该播放列表能直接拖进播放器播放（认证信息已在文件里），每条是一个完整文件（如每集一个 .mkv）。
固定数量的线程同时下载，哪个线程空了就接着下载下一个文件。
每个文件交给 curl（单连接）或 aria2c（可以多连接分块）下载，要先装好对应的工具。
实际连接数 = 同时下载的文件数 × 每个文件的连接数，达到 8 时会提醒。
原样保存到播放列表所在目录，文件名取 #EXTINF 的标题，没有则取链接里的文件名（%XX 解码）。
已下载完的文件跳过；中断后重跑会从 .part 断点续传。
"""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlsplit

# ---- 配置：运行前按需修改 ----
# 播放列表文件；下载的文件保存在它所在的目录。默认是和本脚本放在同一目录的 playlist.m3u，
# 也可以写成绝对路径，如 Path.home() / "Downloads" / "playlist.m3u"。
PLAYLIST = Path(__file__).resolve().parent / "playlist.m3u"
# 下载单个文件用的工具："curl"（单连接）或 "aria2c"（可以多连接分块，需先 brew install aria2）。
DOWNLOADER = "curl"
# 同时下载的文件数：固定这么多个线程，哪个空了就接着下载下一个文件。
JOBS = 4
# 每个文件的连接数，1–16。仅 aria2c 有效，1 即不分块；curl 固定 1 条。
CONNECTIONS = 1
# 分块大小，1M–1024M（aria2c 的 --min-split-size）。仅 aria2c 有效；文件小于两块时不分块。
CHUNK = "20M"
# 实际连接数 = 同时下载的文件数 × 每个文件的连接数，达到这个数时提醒。
WARN_AT = 8
# 每个文件最多尝试次数（每次都从已下载的位置续传）。
MAX_TRY = 5
# 失败后等待秒数。
DELAY = 5
# 超过这么多秒没有收到数据就算失败。
TIMEOUT = 60


def die(message: str, code: int = 1):
    print(message, file=sys.stderr)
    sys.exit(code)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def read_text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")  # 顺带去掉 BOM
    except UnicodeDecodeError:
        return data.decode("gb18030")    # 中文 Windows 下生成的 .m3u 常是 GBK


def parse_chunk(text: str) -> Optional[int]:
    """'20M' / '1024K' / '1048576' -> 字节数；超出 aria2c 允许的 1M–1024M 返回 None。"""
    m = re.fullmatch(r"(\d+)([KkMm]?)", text)
    if not m:
        return None
    n = int(m.group(1)) * {"": 1, "k": 1 << 10, "m": 1 << 20}[m.group(2).lower()]
    return n if (1 << 20) <= n <= (1 << 30) else None


def is_loopback(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host in ("localhost", "::1") or host.startswith("127.")


def content_range(value: Optional[str]) -> tuple[Optional[int], Optional[int]]:
    """'bytes 100-199/1000' -> (100, 1000)；'bytes */1000' -> (None, 1000)。"""
    m = re.match(r"bytes (?:(\d+)-\d+|\*)/(\d+|\*)", value or "")
    if not m:
        return None, None
    start, total = m.groups()
    return (int(start) if start else None), (int(total) if total != "*" else None)


def last_response(path: Path) -> tuple[Optional[int], Optional[int]]:
    """读 curl -D 导出的响应头，返回最后一个响应（跟随跳转之后）的 (状态码, 文件总大小)。"""
    try:
        text = path.read_text("latin-1")
    except FileNotFoundError:
        return None, None
    block = re.split(r"(?m)^(?=HTTP/)", text)[-1]
    m = re.match(r"HTTP/\S+ (\d+)", block)
    if not m:
        return None, None
    status = int(m.group(1))
    headers = {}
    for line in block.splitlines()[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    total = content_range(headers.get("content-range"))[1]
    length = headers.get("content-length", "")
    if total is None and status == 200 and length.isdigit():
        total = int(length)
    return status, total


def text_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def fit(s: str, width: int) -> str:
    """截到终端宽度以内（中文算两格），免得状态行折行后刷新错乱。"""
    out, w = [], 0
    for c in s:
        w += text_width(c)
        if w > width:
            break
        out.append(c)
    return "".join(out)


# ---------- 解析播放列表 ----------
@dataclass
class Task:
    no: int                                   # 在列表中的序号，从 1 开始
    url: str
    path: Path
    size: Optional[int] = None                # 已写到磁盘的字节数，还不知道时是 None
    total: Optional[int] = None               # 文件总大小，还不知道时是 None
    pct: Optional[int] = None                 # 进度百分比
    proc: Optional[subprocess.Popen] = None   # 正在运行的 curl / aria2c

    @property
    def part(self) -> Path:
        return self.path.with_name(self.path.name + ".part")

    @property
    def control(self) -> Path:
        """aria2c 记录分段进度的控制文件，下载完成后 aria2c 会自己删掉。"""
        return self.path.with_name(self.path.name + ".part.aria2")


# #EXTINF:时长 属性...,标题 —— 属性值里可能带引号包住的逗号
EXTINF = re.compile(r'#EXTINF:(?:[^,"]|"[^"]*")*,(.*)')


def parse_list(text: str, directory: Path) -> list[Task]:
    tasks: list[Task] = []
    urls: set[str] = set()
    names: set[str] = set()
    title = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            m = EXTINF.match(line)
            title = m.group(1).strip() if m else ""
            continue
        if not line or line.startswith("#"):
            continue
        if line in urls:          # 同一个链接只下一次
            title = ""
            continue
        urls.add(line)

        # 没有标题就用链接里的文件名。先解码再取最后一段：有的服务把整条路径编码进一段（/ 写成 %2F）
        name = title or unquote(urlsplit(line).path).rsplit("/", 1)[-1]
        name = name.replace("/", "_").replace("\0", "")
        if name in ("", ".", ".."):
            name = f"item{len(tasks) + 1}"
        # 不同链接撞了同一个文件名：加 (2)、(3)…，免得两个线程写同一个文件
        stem, dot, ext = name.rpartition(".") if "." in name[1:] else (name, "", "")
        k = 2
        while name in names:
            name = f"{stem} ({k}){dot}{ext}"
            k += 1
        names.add(name)

        tasks.append(Task(no=len(tasks) + 1, url=line, path=directory / name))
        title = ""
    return tasks


# ---------- 下载 ----------
class Stopped(Exception):
    """按了 Ctrl+C。"""


class DownloadError(Exception):
    """这次没下成，可以重试。"""


# aria2c 每秒输出一行进度，如 [#3de269 7.3MiB/28MiB(25%) CN:4 DL:7.9MiB ETA:2s]，
# 这里只取总大小和百分比：数字只有两三位有效数字，算速度不够准
READOUT = re.compile(r"\[#\w+ [\d.]+\w+/([\d.]+)(\w+)(?:\((\d+)%\))?")
UNITS = {"B": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30, "TiB": 1 << 40}


class Downloader:
    def __init__(self, tasks: list[Task], tool: str, connections: int, chunk: str):
        self.tasks = tasks
        self.tool = tool
        self.connections = connections
        self.chunk = chunk
        self.queue: queue.Queue[Task] = queue.Queue()
        for t in tasks:
            self.queue.put(t)
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.active: list[Task] = []
        self.done = 0
        self.skipped = 0
        self.failed: list[Task] = []
        self.received = 0           # 本次运行写到磁盘的总字节数，用来算速度
        self.speed = 0.0
        self.last = (time.monotonic(), 0)
        self.tty = sys.stdout.isatty()
        self.tmp = Path(tempfile.mkdtemp(prefix="m3u8-download-"))   # 放 curl 导出的响应头

    # ---- 输出 ----
    def log(self, task: Task, message: str):
        with self.lock:
            if self.tty:
                sys.stdout.write("\r\033[K")   # 先擦掉状态行
            print(f"[{task.no}/{len(self.tasks)}] {message}", flush=True)

    def written(self, t: Task) -> Optional[int]:
        """.part 里实际写进去的字节数。"""
        try:
            st = t.part.stat()
        except FileNotFoundError:
            return None
        if self.tool == "curl":
            return st.st_size   # curl 从头顺序写，文件大小就是进度
        # aria2c 分段写，文件中间有还没下的空洞，按实际占用的磁盘块算
        return min(st.st_size, st.st_blocks * 512)

    def refresh(self, t: Task):
        """更新一个文件的进度，并把新写入的字节计入速度。调用时要持有 self.lock。"""
        if self.tool == "curl" and t.total is None:
            t.total = last_response(self.headers(t))[1]
        size = self.written(t)
        if size is None:
            return
        if t.size is not None and size > t.size:
            self.received += size - t.size
        t.size = size
        if self.tool == "curl" and t.total:
            t.pct = size * 100 // t.total

    def begin(self, t: Task):
        """下载工具启动前记下 .part 已有的字节数，之前下好的部分不算进本次速度。"""
        with self.lock:
            t.size = self.written(t) or 0

    def draw(self):
        """刷新进度和速度；在终端里时把总体进度显示在最后一行。"""
        now = time.monotonic()
        with self.lock:
            for t in self.active:
                self.refresh(t)
            t0, b0 = self.last
            if now - t0 >= 0.5:
                rate = (self.received - b0) / (now - t0)
                self.speed = rate if not self.speed else 0.6 * self.speed + 0.4 * rate
                self.last = (now, self.received)
            if not self.tty:
                return
            parts = [f"完成 {self.done + self.skipped}/{len(self.tasks)}"]
            if self.failed:
                parts.append(f"失败 {len(self.failed)}")
            parts.append(f"{human(self.speed)}/s")
            for t in self.active:
                if t.pct is not None:
                    parts.append(f"#{t.no} {t.pct}%")
                elif t.size:
                    parts.append(f"#{t.no} {human(t.size)}")
                else:
                    parts.append(f"#{t.no} 连接中")
            line = fit(" · ".join(parts), shutil.get_terminal_size().columns - 1)
            sys.stdout.write("\r\033[K" + line)
            sys.stdout.flush()

    def clear(self):
        if self.tty:
            with self.lock:
                sys.stdout.write("\r\033[K")
                sys.stdout.flush()

    # ---- 运行下载工具 ----
    def spawn(self, task: Task, cmd: list[str],
              on_line: Optional[Callable[[str], None]] = None) -> tuple[int, str]:
        """运行 curl / aria2c，on_line 逐行处理它的输出。返回 (退出码, 最后几行输出)。"""
        with self.lock:
            if self.stop.is_set():
                raise Stopped
            task.proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace")
        tail: deque[str] = deque(maxlen=20)
        for line in task.proc.stdout:
            tail.append(line)
            if on_line:
                on_line(line)
        rc = task.proc.wait()
        with self.lock:
            task.proc = None
        # 终端里按 Ctrl+C 时，下载工具和本脚本同时收到信号，工具可能先退出：
        # 稍等主线程设好 stop 标志，免得把中断当成下载失败
        if rc < 0 or (self.tool == "aria2c" and rc == 7):
            self.stop.wait(1)
        if self.stop.is_set():
            raise Stopped
        return rc, "".join(tail)

    def headers(self, task: Task) -> Path:
        return self.tmp / f"{task.no}.headers"

    def fetch_curl(self, task: Task):
        part = task.part
        if task.control.exists():
            # aria2c 的 .part 是分段写的，中间有空洞；curl 只会从文件末尾接着下，接不上
            self.log(task, "发现 aria2c 下到一半的文件，curl 接不上，从头下载")
            part.unlink(missing_ok=True)
            task.control.unlink()
        pos = part.stat().st_size if part.exists() else 0
        if pos:
            self.log(task, f"续传：从 {human(pos)} 开始")

        headers = self.headers(task)
        headers.unlink(missing_ok=True)
        cmd = ["curl", "-sS", "-fL",
               "-C", "-",                              # 从 .part 现有大小续传
               "-o", str(part), "-D", str(headers),   # 响应头另存，用来拿文件总大小
               "--connect-timeout", "30",
               "--speed-limit", "1", "--speed-time", str(TIMEOUT)]   # 卡住不动就算失败
        if is_loopback(task.url):
            cmd += ["--noproxy", "*"]   # 本机地址（如网盘客户端的服务）不走代理
        self.begin(task)
        rc, output = self.spawn(task, cmd + [task.url])
        with self.lock:
            self.refresh(task)   # 最后写入的部分也计入速度
        status, total = last_response(headers)

        if rc == 0 and status == 416:
            # 请求的起点已在文件末尾。curl 这时退出码也是 0，要自己核对大小
            if total == pos:
                return   # 上次其实已经下完，只是没来得及改名
            part.unlink()
            raise DownloadError("HTTP 416，.part 和服务器上的文件对不上，已删掉从头下载")
        if rc == 33:
            part.unlink(missing_ok=True)
            raise DownloadError("服务器不支持续传，已删掉 .part 从头下载")
        if rc != 0:
            lines = output.strip().splitlines()
            raise DownloadError(lines[-1] if lines else f"curl 退出码 {rc}")
        size = part.stat().st_size
        if total is not None and size != total:
            raise DownloadError(f"大小不对：收到 {human(size)}，应为 {human(total)}")

    def fetch_aria2c(self, task: Task):
        part = task.part
        if task.control.exists():
            self.log(task, "续传：按 aria2c 上次记录的分段接着下")
        elif part.exists():
            # curl 留下的 .part 是从头顺序写的，--continue 能接着下
            self.log(task, f"续传：从 {human(part.stat().st_size)} 开始")
        cmd = ["aria2c",
               f"--dir={part.parent}", f"--out={part.name}",
               "--continue=true",                    # 接着 .part 下，有 .aria2 控制文件时按分段续传
               "--always-resume=false", "--max-resume-failure-tries=0",   # 服务器不支持续传就从头下
               "--auto-file-renaming=false",         # 不要另存成 xxx.1.part
               "--file-allocation=none",             # 不预先占满磁盘，开始得快
               "--disk-cache=0",                     # 直接写盘：进度按磁盘上的字节统计，缓存在内存里会看不到
               f"--split={self.connections}", f"--max-connection-per-server={self.connections}",
               f"--min-split-size={self.chunk}",
               "--max-tries=1",                      # 重试由外层负责，每次重试都会续传
               f"--timeout={TIMEOUT}", "--connect-timeout=30",
               f"--stop-with-process={os.getpid()}", # 万一本脚本被强行结束，aria2c 也跟着停
               "--console-log-level=warn", "--summary-interval=1",
               "--enable-color=false", "--download-result=hide"]
        if is_loopback(task.url):
            cmd.append(f"--no-proxy={urlsplit(task.url).hostname}")   # 本机地址不走代理

        errors: deque[str] = deque(maxlen=3)

        def on_line(line: str):
            m = READOUT.search(line)
            if m and m.group(2) in UNITS:
                with self.lock:
                    task.total = int(float(m.group(1)) * UNITS[m.group(2)]) or None
                    task.pct = int(m.group(3)) if m.group(3) else None
            elif "errorCode=" in line:
                errors.append(line)

        self.begin(task)
        rc, _ = self.spawn(task, cmd + [task.url], on_line)
        with self.lock:
            self.refresh(task)   # 最后写入的部分也计入速度
        if rc == 13 and part.exists() and not task.control.exists():
            # 没有控制文件的 .part 接不上（比如比服务器上的文件还大），aria2c 不肯覆盖它
            part.unlink()
            raise DownloadError("aria2c 接不上现有的 .part（可能和服务器上的文件对不上），已删掉从头下载")
        if rc != 0:
            m = re.search(r"errorCode=\d+ (.*)", errors[-1]) if errors else None
            raise DownloadError(f"aria2c 退出码 {rc}" + (f"：{m.group(1).strip()}" if m else ""))

    def run(self, task: Task):
        if task.path.exists():
            self.log(task, f"已存在，跳过：{task.path.name}")
            with self.lock:
                self.skipped += 1
            return

        self.log(task, f"开始：{task.path.name}")
        with self.lock:
            self.active.append(task)
        try:
            for n in range(1, MAX_TRY + 1):
                with self.lock:
                    task.size = task.total = task.pct = None
                try:
                    if self.tool == "aria2c":
                        self.fetch_aria2c(task)
                    else:
                        self.fetch_curl(task)
                    task.part.replace(task.path)
                except Stopped:
                    return
                except (OSError, DownloadError) as e:
                    if n == MAX_TRY:
                        self.log(task, f"失败（已试 {MAX_TRY} 次）：{e}")
                        with self.lock:
                            self.failed.append(task)
                        return
                    self.log(task, f"第 {n} 次失败：{e}，{DELAY} 秒后重试")
                    if self.stop.wait(DELAY):
                        return
                else:
                    self.log(task, f"完成：{task.path.name}（{human(task.path.stat().st_size)}）")
                    with self.lock:
                        self.done += 1
                    return
        finally:
            with self.lock:
                self.active.remove(task)

    def worker(self):
        while not self.stop.is_set():
            try:
                task = self.queue.get_nowait()
            except queue.Empty:
                return
            self.run(task)

    def halt(self):
        """Ctrl+C：不再开始新的下载，让正在运行的 curl / aria2c 退出（aria2c 会先存好续传信息）。"""
        with self.lock:
            self.stop.set()
            procs = [t.proc for t in self.active if t.proc]
        # 终端里按的 Ctrl+C 它们也收到了，先给几秒自己退出；没退出的（比如信号只发给了本脚本）再结束掉
        deadline = time.monotonic() + 3
        for p in procs:
            try:
                p.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                p.terminate()


def download_list(playlist: Path, jobs: int, tool: str, connections: int, chunk: str) -> int:
    if not shutil.which(tool):
        die(f"找不到 {tool}，请先安装" + ("（brew install aria2）" if tool == "aria2c" else ""))
    directory = playlist.parent
    tasks = parse_list(read_text(playlist), directory)
    if not tasks:
        die(f"播放列表里没有找到链接：{playlist}")

    files = min(jobs, len(tasks))
    total = files * connections
    print(f"共 {len(tasks)} 个文件，保存到 {directory.resolve()}")
    print(f"用 {tool} 下载：同时 {files} 个文件 × 每个 {connections} 条连接"
          + (f"，分块 {chunk}" if tool == "aria2c" and connections > 1 else "")
          + f"，实际连接数 {total}", flush=True)
    if total >= WARN_AT:
        hint = "JOBS / CONNECTIONS" if tool == "aria2c" else "JOBS"
        print(f"注意：实际连接数 {total} 已达到 {WARN_AT}，连接太多可能被服务器限速或断开，"
              f"可以在脚本顶部调小 {hint}。", file=sys.stderr, flush=True)

    d = Downloader(tasks, tool, connections, chunk)
    # daemon：万一有线程卡住，也不妨碍脚本退出
    threads = [threading.Thread(target=d.worker, daemon=True) for _ in range(files)]
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            d.draw()
            time.sleep(1)
    except KeyboardInterrupt:
        d.clear()
        print("\n正在停止…", file=sys.stderr, flush=True)
        try:
            d.halt()
            for t in threads:
                t.join(timeout=5)
        except KeyboardInterrupt:
            pass
        print("已中断，重跑即可续传", file=sys.stderr)
        return 130
    finally:
        shutil.rmtree(d.tmp, ignore_errors=True)

    d.clear()
    # flush：输出到管道或日志时，保证这行出现在下面的 stderr 失败列表之前
    print(f"\n下载 {d.done} 个，跳过 {d.skipped} 个，失败 {len(d.failed)} 个", flush=True)
    if d.failed:
        print("以下文件下载失败（已下载的部分保留为 .part，重跑可续传）：", file=sys.stderr)
        for t in sorted(d.failed, key=lambda t: t.no):
            print(f"  [{t.no}] {t.path.name}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    if len(sys.argv) > 1:
        # 免得以为传进来的播放列表生效了，实际却下载了 PLAYLIST 里的那个
        die("不需要命令行参数，请在脚本顶部的配置里修改（播放列表是 PLAYLIST）", 2)
    if DOWNLOADER not in ("curl", "aria2c"):
        die(f'配置有误：DOWNLOADER 要写 "curl" 或 "aria2c"，现在是 {DOWNLOADER!r}')
    if JOBS < 1:
        die(f"配置有误：JOBS 至少为 1，现在是 {JOBS}")
    connections = 1
    chunk = CHUNK.upper()
    if DOWNLOADER == "aria2c":
        connections = CONNECTIONS
        if not 1 <= connections <= 16:
            die(f"配置有误：CONNECTIONS 要在 1 到 16 之间（aria2c 的上限），现在是 {CONNECTIONS}")
        if parse_chunk(chunk) is None:
            die(f'配置有误：CHUNK 要在 1M 到 1024M 之间，比如 "20M"，现在是 {CHUNK!r}')
    if not PLAYLIST.is_file():
        die(f"找不到播放列表：{PLAYLIST}（在脚本顶部的 PLAYLIST 修改）")
    return download_list(PLAYLIST, JOBS, DOWNLOADER, connections, chunk)


if __name__ == "__main__":
    sys.exit(main())
