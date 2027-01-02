#!/usr/bin/env python3
"""通过 IMAP 拉取最近几天的邮件，每封连同附件原样保存为一个 .eml 文件；Python 3.7+，仅使用标准库。

用法（可从任意目录执行，参数均可省略）：
    python3 Mail/fetch_mail.py
    python3 Mail/fetch_mail.py --output-dir ~/Downloads/mails

    --output-dir PATH   本次的保存目录，优先于配置中的 fetch_output_dir；相对路径以当前工作目录为准
    --status            显示后台进程的状态并退出，不会登录，也不会拉取邮件
    --version           显示版本号并退出
    --help              显示本说明并退出

后台进程：第一次运行时登录，并留下一个后台进程保持连接；之后再运行就直接用这条连接拉取，不用重新登录。
- 不会重复创建：同一台机器上，同一个系统用户的同一个邮箱帐号最多只有一个，fetch_mail.go 也共用它。
  启动它之前必须先锁住锁文件，它运行期间一直占着这把锁。所以同时运行多个脚本时，只有一个能启动它，
  其余的会等它登录好再共用。它退出或被强制结束后，锁由系统自动释放，不影响下次启动。
- 例外：修改 username 或服务器设置后，会按新设置另外启动一个，原来的到时间自动退出；它运行时如果
  手动删除了 /tmp/fetch_mail-<用户 ID>/，下次运行也会另外启动一个，原来的会在 5 分钟内自动退出。
- 它只负责保持登录，不会主动收信。掉线后它会退出，不会自己重连；下次运行脚本时再登录，每次运行最多登录一次。
- 超过 fetch_keep_minutes 分钟没有使用就自动退出。
- 查看状态：python3 Mail/fetch_mail.py --status
- 提前结束：pkill -f '[f]etch_mail.*--background'

配置：读取本脚本同目录的 config.json，与 send_mail 共用，模板见 config.example.json。
username、password 和 imap_host 必填，其余省略时使用默认值；smtp_* 和 send_* 只用于发信，拉取时会忽略。
    username、password  与发信相同；password 填应用专用密码或授权码
    imap_host           收信服务器，例如 imap.gmail.com、imap.qq.com；发信服务器是另一台，填在 smtp_host 中
    imap_security       ssl（默认）或 starttls
    imap_port           默认 993；使用 starttls 时默认 143
    fetch_mailbox       要拉取的文件夹，默认 INBOX；可以写中文，例如 其他文件夹/工作
    fetch_days          拉取最近几天的邮件，默认 3，可以是小数；按服务器收到邮件的时间计算
    fetch_output_dir    保存目录，默认 mails；相对路径以本脚本所在目录为准，也可用绝对路径或以 ~/ 开头
    fetch_overwrite     默认 false，只下载新邮件，跳过保存目录中已有的；设为 true 时全部重新下载并覆盖
    fetch_keep_minutes  后台进程在最后一次使用后保持登录的分钟数，默认 60，最多 1440；设为 0 时不留后台进程，每次都登录

输出：文件名为 <时间戳>_uid-<编号>_<标题>.eml，例如 1798607520_uid-3_会议提醒.eml。
时间戳是服务器收到邮件的 Unix 时间（秒），可用 date -d @1798607520 换算成本地时间。
编号是邮件服务器分配的 UID，同一文件夹内不重复，用来区分时间和标题都相同的邮件。
同一封邮件的文件名固定不变，重复运行不会多出文件。
标题中不能用于文件名的字符换成 _，过长会截断，没有标题时写作 no-subject；邮件原文不受影响。

只读：不会把邮件标为已读，也不会移动或删除服务器上的邮件。后台进程只转发查询和下载邮件的命令，其他命令一律拒绝。

限制：
- 只支持密码或授权码登录，不支持 OAuth2。Outlook.com 和 Microsoft 365 已停用 IMAP 密码登录，无法使用。
- QQ、网易等邮箱需要先在网页版设置中开启 IMAP 服务。
- 网易邮箱要求登录后先发送 ID 才能打开邮箱。脚本已经处理，但只在模拟服务器上测试过，未用真实帐号验证。
- QQ 邮箱会限制短时间内多次登录，但没有公布具体次数。登录失败时脚本直接退出，不会自动重试；
  如果被限制，请等 10 到 15 分钟再运行。
- 只支持 Linux 和 macOS，目前只在 Linux 上测试过。
- 默认根据保存目录中的文件判断哪些邮件已经下载。文件被删除或移走后，只要邮件还在 fetch_days 天内，就会重新下载；
  如果超过 fetch_days 天没有运行，中间收到的邮件会漏掉。
- 每次只拉取一个帐号的一个文件夹。
- fetch_mail.go 的设置和文件名规则与本脚本相同，可以换着用。只有极少数字符（例如 Big5 标题中的日文假名）
  在两边的转码结果不同。fetch_overwrite 为 true 时换用另一个版本拉取，这样的邮件会多存一份。

退出码 0：全部成功，没有符合条件的邮件也算；1：配置、连接或登录出错，或有邮件拉取失败
（单封失败不影响其余邮件）；2：命令行参数有误。用 --status 查询时，不论有没有后台进程都返回 0。
修改本脚本时，需要同步修改 fetch_mail.go。
"""

import argparse
import base64
import fcntl
import hashlib
import imaplib
import json
import os
import re
import select
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

SCRIPT_VERSION = "0.5.0"
BASE_DIR = Path(__file__).resolve().parent
# 连续这么多秒没有收到数据就放弃；下载大附件的总时间不受限制。
TIMEOUT = 60
# 后台进程空闲时每隔这么多秒和服务器联系一次，避免连接因空闲被断开。
KEEPALIVE = 300
# 确认连接是否有效时最多等待的秒数，超过就当作已经掉线。
CHECK_TIMEOUT = 5
# 有其他脚本正在拉取时，最多等待的秒数。
BUSY_TIMEOUT = 600
# 一条命令最多查询的邮件数，避免命令过长被服务器拒绝。
BATCH_SIZE = 100
# 文件名最长 255 字节，扣除时间、UID 和扩展名后留给标题的长度。
MAX_SUBJECT_BYTES = 200

# 邮件实际使用的字符常超出其声明的编码，统一按超集解码。
CHARSET_ALIASES = {
    "ascii": "utf-8", "us-ascii": "utf-8", "utf8": "utf-8",
    "gb2312": "gb18030", "gbk": "gb18030", "big5": "cp950",
    "shift_jis": "cp932", "euc-kr": "cp949", "ks_c_5601-1987": "cp949",
}

# 后台进程只转发这几种命令，它们都不会改动邮箱。
READ_ONLY_COMMAND = re.compile(
    rb'\S+ (?:EXAMINE "(?:[^"\\\r\n]|\\["\\])*"|UID SEARCH SINCE [\w-]+'
    rb'|UID FETCH [\d,]+ \(UID (?:INTERNALDATE|BODY\.PEEK\[\])\))\r\n')
LITERAL_SIZE = re.compile(rb"\{(\d+)\}\r?\n$")
UID_FIELD = re.compile(rb"\bUID (\d+)", re.IGNORECASE)
DATE_FIELD = re.compile(rb'\bINTERNALDATE "([^"]+)"', re.IGNORECASE)
HEADER_END = re.compile(rb"\r?\n\r?\n")
SUBJECT_FIELD = re.compile(rb"^subject:(.*(?:\r?\n[ \t].*)*)", re.IGNORECASE | re.MULTILINE)
ENCODED_WORD = re.compile(rb"=\?([\w.:+-]+)(?:\*[^?\s]*)?\?([BbQq])\?(.*?)\?=")
UNSAFE_CHARS = re.compile(r'[\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f\\/:*?"<>|]+')


class Settings(NamedTuple):
    host: str
    port: int
    security: str
    username: str
    password: str
    mailbox: str
    days: float
    output_dir: Path
    overwrite: bool
    keep_minutes: float


class FetchError(Exception):
    """服务器拒绝了命令，或返回的内容不完整。"""


def load_settings():
    path = BASE_DIR / "config.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"未找到 {path}，请复制 config.example.json 并填写") from None
    except ValueError as exc:
        raise ValueError(f"{path} 格式错误：{exc}") from None
    if not isinstance(config, dict):
        raise ValueError(f"{path} 须为 JSON 对象")

    # 可选设置省略、为 null 或为空字符串时都使用默认值。
    def text(key, default=""):
        value = config.get(key)
        if value is None or value == "":
            return default
        if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError(f"config.json 中的 {key} 须为不含控制字符的字符串")
        return value

    username, password = text("username"), text("password")
    if not username or not password or not (username + password).isascii():
        raise ValueError("请检查 config.json 中的 username 和 password，须为非空的 ASCII 字符串")

    host = text("imap_host")
    if not host:
        raise ValueError("请在 config.json 中填写 imap_host，格式见 config.example.json")
    security = text("imap_security", "ssl")
    if security not in ("ssl", "starttls"):
        raise ValueError("config.json 中的 imap_security 须为 ssl 或 starttls")
    port = config.get("imap_port")
    if port is None:
        port = 993 if security == "ssl" else 143
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("config.json 中的 imap_port 须为 1 到 65535 之间的整数")

    days = config.get("fetch_days")
    if days is None:
        days = 3
    if type(days) not in (int, float) or not 0 < days <= 36500:
        raise ValueError("config.json 中的 fetch_days 须为大于 0 且不超过 36500 的数字")
    overwrite = config.get("fetch_overwrite")
    if overwrite is None:
        overwrite = False
    if type(overwrite) is not bool:
        raise ValueError("config.json 中的 fetch_overwrite 须为 true 或 false")
    keep_minutes = config.get("fetch_keep_minutes")
    if keep_minutes is None:
        keep_minutes = 60
    if type(keep_minutes) not in (int, float) or not 0 <= keep_minutes <= 1440:
        raise ValueError("config.json 中的 fetch_keep_minutes 须为 0 到 1440 之间的数字")
    # 相对路径以本脚本所在目录为准，与运行命令时的工作目录无关。
    output_dir = BASE_DIR / os.path.expanduser(text("fetch_output_dir", "mails"))
    return Settings(host, port, security, username, password,
                    text("fetch_mailbox", "INBOX"), days, output_dir, overwrite, keep_minutes)


def run(action, command, *args, **kwargs):
    """执行一条 IMAP 命令并返回数据；服务器拒绝时抛出 FetchError，断线等异常原样抛出。"""
    try:
        status, data = command(*args, **kwargs)
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error as exc:
        status, data = "NO", exc.args
    if status != "OK":
        detail = " ".join(item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
                          for item in data if item)
        raise FetchError(f"{action}失败：{detail}")
    return data


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def encode_mailbox(name):
    """IMAP 用修改版 UTF-7 表示非 ASCII 的文件夹名（RFC 3501 第 5.1.3 节）。"""
    def encode(match):
        data = base64.b64encode(match[0].encode("utf-16-be")).decode("ascii")
        return "&" + data.rstrip("=").replace("/", ",") + "-"
    return re.sub(r"[^\x20-\x7e]+", encode, name.replace("&", "&-"))


def login(cfg):
    """连接服务器并登录。"""
    context = ssl.create_default_context()
    if cfg.security == "ssl":
        conn = imaplib.IMAP4_SSL(cfg.host, cfg.port, ssl_context=context)
    else:
        conn = imaplib.IMAP4(cfg.host, cfg.port)
        run("STARTTLS ", conn.starttls, ssl_context=context)
    try:
        run("登录", conn.login, quote(cfg.username), cfg.password)
    except FetchError as exc:
        raise FetchError(f"{exc}（如果是登录太频繁，请等 10 到 15 分钟再试，不要连续重试）") from None
    if "ID" in conn.capabilities:
        # 网易邮箱登录后必须先发送 ID 才能打开邮箱；其他服务器如何答复都不影响后续操作。
        try:
            run("发送 ID ", conn.xatom, "ID", f'("name" "fetch_mail" "version" "{SCRIPT_VERSION}")')
        except FetchError:
            pass
    return conn


def background_paths(cfg):
    """返回后台进程的套接字和锁文件。

    同一个帐号的路径固定，Python 和 Go 版本也相同，因此共用一个后台进程。
    """
    directory = Path(f"/tmp/fetch_mail-{os.getuid()}")
    directory.mkdir(mode=0o700, exist_ok=True)
    # /tmp 是公共目录，要确认这个目录属于自己，并且其他用户无法进入。
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise FetchError(f"{directory} 的所有者或权限不正确，请删除后重试")
    # 开头的 1 是前台与后台之间的协议版本，修改 READ_ONLY_COMMAND 等约定时加一，避免用到旧的后台进程。
    account = "\n".join(["1", cfg.host, str(cfg.port), cfg.security, cfg.username])
    name = hashlib.sha256(account.encode("utf-8")).hexdigest()[:16]
    return directory / f"{name}.sock", directory / f"{name}.lock"


class BackgroundIMAP(imaplib.IMAP4):
    """经由后台进程使用它已登录的连接；它的问候语是 PREAUTH，表示不用再登录。"""

    def __init__(self, path):
        self.path = str(path)
        super().__init__()
        self.sock.settimeout(TIMEOUT)

    def _create_socket(self, *_):
        sock = socket.socket(socket.AF_UNIX)
        sock.connect(self.path)
        # 后台进程一次只处理一个脚本，轮到时先确认连接有效，再发问候语。
        if not select.select([sock], [], [], CHECK_TIMEOUT + 1)[0]:
            print("另一次拉取正在进行，等待它完成", flush=True)
        sock.settimeout(BUSY_TIMEOUT)
        return sock


def try_lock(path):
    """取得锁时返回文件描述符，锁已被占用时返回 None。"""
    lock = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock
    except BlockingIOError:
        os.close(lock)
        return None


def start_background(lock):
    """启动后台进程，等它登录完成。锁通过标准输入交给它，它退出时由系统自动释放。"""
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--background"], cwd="/", start_new_session=True,
        stdin=lock, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    with process.stdout:
        result = process.stdout.readline().decode("utf-8", "replace").strip()
    if result != "OK":
        raise FetchError(result or "后台进程意外退出")


def reuse_or_login(cfg):
    """后台进程在就用它已登录的连接，不在就登录一次并启动它。"""
    socket_path, lock_path = background_paths(cfg)
    # 每 0.2 秒重试一次，最多约 2 分钟；等待其他脚本拉取的时间不计在内。
    for _ in range(600):
        try:
            conn = BackgroundIMAP(socket_path)
        except (OSError, imaplib.IMAP4.error):
            pass
        else:
            print("使用后台已登录的连接", flush=True)
            return conn
        # 取得锁才能启动后台进程，所以不会重复。
        lock = try_lock(lock_path)
        if lock is None:
            # 另一个脚本正在登录，或者后台进程正在退出。
            time.sleep(0.2)
            continue
        try:
            start_background(lock)
        finally:
            os.close(lock)
        print(f"已登录，后台进程会保持连接 {cfg.keep_minutes:g} 分钟", flush=True)
        # 这里失败也不再重试，保证一次运行最多登录一次。
        return BackgroundIMAP(socket_path)
    raise FetchError("后台进程一直没有响应，请结束它后重试：pkill -f '[f]etch_mail.*--background'")


def check_alive(conn):
    """确认与服务器的连接仍然有效，同时避免它因空闲被断开；已经掉线时抛出异常。"""
    conn.socket().settimeout(CHECK_TIMEOUT)
    run("确认连接", conn.noop)
    conn.socket().settimeout(TIMEOUT)


def relay(conn, client, line):
    """把一条命令转发给服务器，再把完整的应答转发给前台，返回前台是否还在。

    前台中途退出时仍然读完应答，这样连接还能继续使用，不用重新登录。
    """
    tag = line.split(b" ", 1)[0] + b" "
    connected = True

    def forward(data):
        nonlocal connected
        if connected:
            try:
                client.sendall(data)
            except OSError:
                connected = False

    try:
        conn.send(line)
        new_response = True
        while True:
            reply = conn.readline()
            if not reply:
                raise imaplib.IMAP4.abort("服务器断开了连接")
            forward(reply)
            literal = LITERAL_SIZE.search(reply)
            if not literal and new_response and reply.startswith(tag):
                return connected
            # 数据块后面的内容仍属于同一条应答。
            new_response = not literal
            left = int(literal[1]) if literal else 0
            while left:
                chunk = conn.read(min(left, 65536))
                if not chunk:
                    raise imaplib.IMAP4.abort("服务器断开了连接")
                forward(chunk)
                left -= len(chunk)
    except OSError as exc:
        raise imaplib.IMAP4.abort(f"服务器断开了连接：{exc}") from exc


def serve_client(conn, client, status):
    """处理一个前台脚本的命令，直到它退出；返回它是否使用了与服务器的连接，只查询状态不算。"""
    used = False
    try:
        client.settimeout(TIMEOUT)
        client.sendall(b"* PREAUTH ready\r\n")
        with client.makefile("rb") as lines:
            for line in lines:
                tag, _, command = line.strip().partition(b" ")
                if READ_ONLY_COMMAND.fullmatch(line):
                    used = True
                    if not relay(conn, client, line):
                        break
                elif command == b"XSTATUS":
                    client.sendall(b"* XSTATUS " + status + b"\r\n" + tag + b" OK done\r\n")
                elif command == b"CAPABILITY":
                    client.sendall(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")
                elif command == b"LOGOUT":
                    # 只结束前台的会话，与服务器的连接继续保留。
                    client.sendall(b"* BYE\r\n" + tag + b" OK done\r\n")
                    break
                else:
                    client.sendall(tag + b" BAD only read-only commands are allowed\r\n")
    except OSError:
        pass  # 前台中途退出，不影响之后使用。
    return used


def owns_lock(lock_path):
    """后台进程用来确认锁文件仍是自己占着的那个；它被删除后，别的脚本可能已经另外启动了一个后台进程。"""
    try:
        return os.path.samestat(os.fstat(0), lock_path.stat())
    except FileNotFoundError:
        return False


def serve(cfg):
    """后台进程：登录一次后保持连接，供之后运行的脚本使用。

    掉线、出错或超过保留时间没有使用时退出，不会自己重新登录。
    """
    socket_path, lock_path = background_paths(cfg)
    if not owns_lock(lock_path):
        raise FetchError("后台进程由脚本自动启动，不需要手动运行")
    # 更新锁文件的时间，避免系统定期清理 /tmp 时把它当作旧文件删除。
    os.utime(lock_path)
    conn = login(cfg)
    if socket_path.exists():
        socket_path.unlink()
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(socket_path))
    listener.listen(16)
    os.write(1, b"OK\n")

    keep_seconds = cfg.keep_minutes * 60
    started = time.monotonic()
    deadline = started + keep_seconds
    # 锁文件不再属于自己时直接退出，避免同时存在两个；这时套接字可能是新的后台进程的，不能删除。
    while owns_lock(lock_path):
        left = deadline - time.monotonic()
        if left <= 0:
            socket_path.unlink()
            break
        listener.settimeout(min(left, KEEPALIVE))
        try:
            client = listener.accept()[0]
        except socket.timeout:
            check_alive(conn)
            continue
        with client:
            check_alive(conn)
            now = time.monotonic()
            status = b"%d %d %d" % (os.getpid(), now - started, max(deadline - now, 0))
            if serve_client(conn, client, status):
                deadline = time.monotonic() + keep_seconds
    listener.close()
    conn.logout()


def run_background():
    try:
        serve(load_settings())
        return 0
    except (OSError, ValueError, FetchError, imaplib.IMAP4.error) as exc:
        # 登录时的错误交给前台显示；之后前台已经退出，写不出去也没有影响。
        try:
            os.write(1, (" ".join(str(exc).split()) + "\n").encode("utf-8"))
        except OSError:
            pass
        return 1


def duration(seconds):
    """把秒数写成便于阅读的时长。"""
    hours, minutes = seconds // 3600, seconds % 3600 // 60
    if seconds < 60:
        return f"{seconds} 秒"
    return " ".join(([f"{hours} 小时"] if hours else []) + ([f"{minutes} 分钟"] if minutes else []))


def show_status(cfg):
    """显示后台进程的状态。只是查询，不会登录，也不会推迟自动退出的时间。"""
    socket_path, lock_path = background_paths(cfg)
    server = f"{cfg.host}:{cfg.port}"
    with socket.socket(socket.AF_UNIX) as sock:
        # 后台进程会先确认与服务器的连接有效再应答；等到超时，说明它正忙着处理别的脚本。
        sock.settimeout(CHECK_TIMEOUT + 1)
        try:
            sock.connect(str(socket_path))
        except OSError:
            lock = try_lock(lock_path) if lock_path.exists() else -1
            if lock is None:
                print(f"{server} 后台进程正在登录或退出，请稍后再查")
                return
            if lock >= 0:
                os.close(lock)
            print(f"{server} 没有后台进程，下次拉取时会重新登录")
            return
        try:
            with sock.makefile("rwb") as stream:
                stream.readline()
                stream.write(b"1 XSTATUS\r\n")
                stream.flush()
                reply = stream.readline()
        except socket.timeout:
            print(f"{server} 后台进程正在拉取邮件，与服务器的连接正在使用")
            return
        except OSError:
            reply = b""
    if not reply:
        print(f"{server} 后台进程已经掉线并退出，下次拉取时会重新登录")
        return
    print(f"{server} 后台进程正在运行，与服务器的连接正常")
    # 0.3.0 启动的后台进程不认识 XSTATUS，这时只显示上面一行。
    fields = re.match(rb"\* XSTATUS (\d+) (\d+) (\d+)", reply)
    if fields:
        pid, uptime, left = map(int, fields.groups())
        print(f"进程号 {pid}，已登录 {duration(uptime)}，{duration(left)}内没有拉取邮件就自动退出")


def connect(cfg):
    """取得已登录的连接，并以只读方式打开邮箱。"""
    conn = reuse_or_login(cfg) if cfg.keep_minutes else login(cfg)
    # readonly=True 使用 EXAMINE 命令，由服务器保证不改动邮箱。
    run(f"打开邮箱 {cfg.mailbox} ", conn.select, quote(encode_mailbox(cfg.mailbox)), readonly=True)
    return conn


def list_messages(conn, since):
    """返回 [(UID, 收到时间)]；服务器没有给出有效时间的邮件，时间为 None。"""
    # IMAP 只能按日期搜索，日期又以服务器时区为准，所以多查一天，再由调用方按时间精确筛选。
    first_day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
    lines = run("搜索邮件", conn.uid, "SEARCH", "SINCE", first_day)
    uids = sorted({int(uid) for line in lines if line for uid in line.split()})
    times = {}
    for start in range(0, len(uids), BATCH_SIZE):
        batch = ",".join(map(str, uids[start:start + BATCH_SIZE]))
        for line in run("读取收到时间", conn.uid, "FETCH", batch, "(UID INTERNALDATE)"):
            # 服务器可能夹带其他邮件的状态更新，缺少这两项的行直接忽略。
            if not isinstance(line, bytes):
                continue
            uid, date = UID_FIELD.search(line), DATE_FIELD.search(line)
            if uid and date:
                try:
                    times[int(uid[1])] = datetime.strptime(
                        date[1].decode("ascii").strip(), "%d-%b-%Y %H:%M:%S %z")
                except ValueError:
                    pass
    return [(uid, times.get(uid)) for uid in uids]


def download(conn, uid):
    # BODY.PEEK 与 BODY 的区别是不会把邮件标为已读。
    for item in run("下载", conn.uid, "FETCH", str(uid), "(UID BODY.PEEK[])"):
        if isinstance(item, tuple):
            return item[1]
    raise FetchError("服务器没有返回邮件内容，邮件可能刚被删除")


def decode_text(data, charset):
    """解码标题片段，丢弃无法解码的字节；未知编码按 UTF-8 处理。"""
    try:
        return data.decode(CHARSET_ALIASES.get(charset, charset), "ignore")
    except (LookupError, ValueError):
        return data.decode("utf-8", "ignore")


def decode_word(encoding, data):
    """解码 RFC 2047 编码词的内容，容忍不规范的填充和字符。"""
    if encoding in b"Bb":
        data = re.sub(rb"[^A-Za-z0-9+/]", b"", data)
        if len(data) % 4 == 1:
            data = data[:-1]
        return base64.b64decode(data + b"=" * (-len(data) % 4))
    return re.sub(rb"=([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), data.replace(b"_", b" "))


def message_subject(raw):
    """取出邮件标题；只用于文件名，邮件原文不受影响。"""
    end = HEADER_END.search(raw)
    field = SUBJECT_FIELD.search(raw, 0, end.start() if end else len(raw))
    if not field:
        return ""
    value = re.sub(rb"\r?\n", b"", field[1])
    pieces = []
    position = 0
    for word in ENCODED_WORD.finditer(value):
        gap = value[position:word.start()]
        position = word.end()
        # 相邻编码词之间的空白不属于标题。
        if gap.strip():
            pieces.append(("utf-8", gap))
        charset = word[1].decode("ascii").lower()
        data = decode_word(word[2], word[3])
        if pieces and pieces[-1][0] == charset:
            # 有的发件程序会把一个汉字拆到两个编码词中，需要先拼接字节再解码。
            pieces[-1] = (charset, pieces[-1][1] + data)
        else:
            pieces.append((charset, data))
    pieces.append(("utf-8", value[position:]))
    return "".join(decode_text(data, charset) for charset, data in pieces)


def file_subject(raw):
    """把标题转换为可以放进文件名的形式。"""
    subject = " ".join(UNSAFE_CHARS.sub("_", message_subject(raw)).split())
    subject = subject.encode("utf-8", "ignore")[:MAX_SUBJECT_BYTES].decode("utf-8", "ignore")
    return subject.strip(" ._") or "no-subject"


def write_file(path, data):
    """先写临时文件再改名，中途出错时不会留下残缺文件，也不会损坏已有文件。"""
    fd, temp = tempfile.mkstemp(prefix=".fetch_mail-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def fetch(cfg):
    """拉取邮件并返回失败的封数。"""
    since = datetime.now(timezone.utc) - timedelta(days=cfg.days)
    cfg.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    print(f"{cfg.host}:{cfg.port} {cfg.mailbox}，最近 {cfg.days:g} 天", flush=True)
    conn = connect(cfg)
    # 连接时可能要等另一个脚本拉取完，之后再查看已有的文件，才不会重复下载。
    existing = [] if cfg.overwrite else [
        name for name in os.listdir(cfg.output_dir) if name.endswith(".eml")]
    created = replaced = skipped = failed = 0
    for uid, received in list_messages(conn, since):
        try:
            if received is None:
                raise FetchError("服务器没有返回有效的收到时间")
            if received < since:
                continue
            prefix = f"{int(received.timestamp())}_uid-{uid}_"
            # 不覆盖时凭时间和 UID 就能认出已有的邮件，不必重复下载。
            if any(name.startswith(prefix) for name in existing):
                skipped += 1
                continue
            raw = download(conn, uid)
        except FetchError as exc:
            # 单封邮件出错时继续处理其余邮件。
            print(f"UID {uid}：{exc}", file=sys.stderr, flush=True)
            failed += 1
            continue
        path = cfg.output_dir / f"{prefix}{file_subject(raw)}.eml"
        if path.exists():
            replaced += 1
            label = "已覆盖"
        else:
            created += 1
            label = "已保存"
        write_file(path, raw)
        print(f"{label}：{path}", flush=True)
    # 邮件都已保存，退出登录时出错不影响结果。
    try:
        conn.logout()
    except (imaplib.IMAP4.error, OSError):
        pass
    print(f"完成：新增 {created} 封，覆盖 {replaced} 封，跳过 {skipped} 封，失败 {failed} 封")
    return failed


def output_path(value):
    if not value:
        raise argparse.ArgumentTypeError("不能为空")
    return Path(os.path.abspath(os.path.expanduser(value)))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output-dir", type=output_path, metavar="PATH",
                        help="本次的保存目录，优先于 config.json 中的 fetch_output_dir；相对路径以当前工作目录为准")
    parser.add_argument("--status", action="store_true", help="显示后台进程的状态并退出，不会登录，也不会拉取邮件")
    parser.add_argument("--background", action="store_true", help="内部使用：脚本启动后台进程时自动传入")
    parser.add_argument("--version", action="version", version=f"fetch_mail.py v{SCRIPT_VERSION}")
    return parser.parse_args()


def main():
    args = parse_args()
    socket.setdefaulttimeout(TIMEOUT)
    if args.background:
        return run_background()
    try:
        if args.status:
            show_status(load_settings())
            return 0
        print(f"fetch_mail.py v{SCRIPT_VERSION}", flush=True)
        cfg = load_settings()
        if args.output_dir:
            cfg = cfg._replace(output_dir=args.output_dir)
        return 1 if fetch(cfg) else 0
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except (OSError, ValueError, FetchError, imaplib.IMAP4.error) as exc:
        print(f"{'查询' if args.status else '拉取'}失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
