#!/usr/bin/env python3
# ========== fetch gmail v0.1 ==========
#
# 作者：ChatGPT 5.6 Sol
# 运行环境：Python 3.7 或更高版本，无需安装任何第三方依赖
#
# 功能描述：
# 使用 IMAP 协议下载 Gmail 最近收到的邮件（默认 24 小时内），每封连同附件原样保存为一个 .eml 文件
# 只读，不会把邮件标为已读，也不会移动或删除服务器上的邮件
# 只支持 Gmail，其他邮箱请用同目录的 fetch_mail.py
#
# 执行方式（没有参数，在任何目录下执行都可以）：
# python3 Mail/fetch_gmail.py
#
# 需要提前准备：
# 1. 在下面的配置区填写 GMAIL_ADDRESS
# 2. 生成应用专用密码：https://myaccount.google.com/apppasswords
#    - 需要先为 Google 帐号开启两步验证
#    - 修改 Google 帐号的登录密码后，应用专用密码会失效，需要重新生成
# 3. 新建 Mail/keys/gm.txt，把 16 位应用专用密码写在第一行，中间有没有空格都可以
#    - 密码等同于登录凭证，而 Git 没有忽略这个文件，注意不要提交
#
# 输出：
# - 默认保存到 Mail/mails/，目录不存在时自动创建
# - 文件名为 <UTC 时间>_uid-<编号>_<标题>.eml，例如 20261230T061200Z_uid-3_会议提醒.eml
#   时间是 Gmail 收到邮件的时间，编号是 Gmail 分配的 UID，同一文件夹内不重复
#   标题中不能用于文件名的字符换成 _，最多保留 80 个字符，没有标题时写作 no-subject
# - 已有同名文件时保留原文件，不会覆盖
#
# 限制：
# - 每次运行都会登录一次，并重新下载时间范围内的全部邮件，已经保存过的也会再下载一遍
# - 有一封邮件出错就会停止，后面的不再下载，已经保存的会保留
# - 中文标题超过约 74 个字时，文件名会超出系统的长度限制，同样会出错停止
# - 没有设置超时，网络中断时可能会一直等待，可以按 Ctrl-C 结束
# - 默认和 fetch_mail 保存到同一个目录，但文件名格式不同，两个脚本都用时同一封邮件会存两份
#
# 退出码：0 表示成功，没有符合条件的邮件也算；1 表示配置、连接、登录或下载出错
# ======================================

from __future__ import annotations

import email.policy
import imaplib
import re
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Sequence


# ============================== 配置区 ===============================
# 完整的 Gmail 地址，必填
GMAIL_ADDRESS = ""
# 应用专用密码文件，只读取第一行；不要填写 Google 帐号的登录密码
GMAIL_APP_PASSWORD_PATH = Path(__file__).resolve().parent / "keys" / "gm.txt"

# Gmail 的 IMAP 服务器，不用修改
IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
# 要下载的文件夹，INBOX 是收件箱，也可以填写 Gmail 的标签
# 名称中有空格时要再加一层双引号，例如 '"my label"'；不能直接写中文名称
MAILBOX = "INBOX"
# 下载最近多长时间内收到的邮件，例如 3 天写作 timedelta(days=3)
LOOKBACK = timedelta(hours=24)
# 邮件的保存目录，默认是脚本所在目录下的 mails/
OUTPUT_DIR = Path(__file__).resolve().parent / "mails"
# =====================================================================


_INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"', re.IGNORECASE)
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')
_PLACEHOLDER_VALUES = {
    "",
    "your.name@gmail.com",
    "xxxx xxxx xxxx xxxx",
    "xxxxxxxxxxxxxxxx",
}


class FetchError(RuntimeError):
    """Gmail 返回了失败或不完整的响应。"""


def _read_app_password() -> str:
    """读取应用专用密码文件的第一行。"""
    path = GMAIL_APP_PASSWORD_PATH.expanduser()
    try:
        # Windows 上的编辑器可能会在文件开头加上 BOM，utf-8-sig 会自动去掉
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ValueError(f"未找到应用密码文件：{path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"无法读取应用密码文件 {path}：{exc}") from exc

    lines = text.splitlines()
    return lines[0] if lines else ""


def _validate_config() -> str:
    """检查配置，返回去掉空格后的应用专用密码。"""
    address = GMAIL_ADDRESS.strip()
    password = "".join(_read_app_password().split())
    password_path = GMAIL_APP_PASSWORD_PATH.expanduser()

    if address.lower() in _PLACEHOLDER_VALUES or "@" not in address:
        raise ValueError("请先在脚本顶部填写有效的 GMAIL_ADDRESS")
    if password.lower() in _PLACEHOLDER_VALUES:
        raise ValueError(
            f"请在 {password_path} 的第一行填写 Google 应用专用密码"
        )
    if len(password) != 16:
        raise ValueError(f"{password_path} 第一行的应用密码去除空格后应为 16 个字符")
    if LOOKBACK <= timedelta(0):
        raise ValueError("LOOKBACK 必须大于 0")

    return password


def _require_ok(status: str, data: Sequence[object], operation: str) -> None:
    if status != "OK":
        detail = data[0] if data else "unknown error"
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        raise FetchError(f"{operation}失败：{detail}")


def _extract_internaldate(fetch_data: Sequence[object]) -> datetime:
    """从 FETCH 响应中取出 Gmail 收到邮件的时间，返回值带时区。"""
    metadata_parts: list[bytes] = []

    for item in fetch_data:
        if isinstance(item, bytes):
            metadata_parts.append(item)
        elif isinstance(item, tuple) and item and isinstance(item[0], bytes):
            metadata_parts.append(item[0])

    metadata = b" ".join(metadata_parts)
    match = _INTERNALDATE_RE.search(metadata)
    if match is None:
        raise FetchError("FETCH 响应中缺少 INTERNALDATE")

    try:
        received_at = parsedate_to_datetime(match.group(1).decode("ascii"))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise FetchError("无法解析邮件的 INTERNALDATE") from exc

    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=timezone.utc)
    return received_at


def _extract_raw_message(fetch_data: Sequence[object]) -> bytes:
    """从 FETCH 响应中取出邮件原文。"""
    for item in fetch_data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1]
    raise FetchError("FETCH 响应中缺少邮件正文")


def _message_subject(raw_message: bytes) -> str:
    try:
        message = BytesParser(policy=email.policy.default).parsebytes(
            raw_message, headersonly=True
        )
        subject = str(message.get("Subject", "")).strip()
    except (LookupError, UnicodeError, ValueError):
        subject = ""
    return subject or "no-subject"


def _safe_filename_part(value: str, max_length: int = 80) -> str:
    value = _UNSAFE_FILENAME_RE.sub("_", value)
    value = re.sub(r"\s+", " ", value).strip(" ._")
    return (value[:max_length].rstrip(" ._") or "no-subject")


def _destination(uid: bytes, received_at: datetime, raw_message: bytes) -> Path:
    timestamp = received_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid_text = uid.decode("ascii", errors="replace")
    subject = _safe_filename_part(_message_subject(raw_message))
    return OUTPUT_DIR.expanduser() / f"{timestamp}_uid-{uid_text}_{subject}.eml"


def _save_message(path: Path, raw_message: bytes) -> bool:
    """保存邮件，不覆盖已有文件；文件已存在时返回 False。"""
    try:
        with path.open("xb") as output:
            output.write(raw_message)
        path.chmod(0o600)
    except FileExistsError:
        return False
    except BaseException:
        # 写入中断时，删除残缺的文件
        try:
            path.unlink()
        except OSError:
            pass
        raise
    return True


def fetch_recent_mails(now: datetime | None = None) -> tuple[int, int]:
    """下载最近收到的邮件，返回（新下载的封数，已存在的封数）。"""
    password = _validate_config()
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        raise ValueError("now 必须包含时区信息")
    threshold = current_time.astimezone(timezone.utc) - LOOKBACK

    output_dir = OUTPUT_DIR.expanduser()
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    downloaded = 0
    already_present = 0
    connection: imaplib.IMAP4_SSL | None = None

    try:
        context = ssl.create_default_context()
        connection = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=context)
        status, data = connection.login(GMAIL_ADDRESS.strip(), password)
        _require_ok(status, data, "登录")

        status, data = connection.select(MAILBOX, readonly=True)
        _require_ok(status, data, f"打开邮箱 {MAILBOX}")

        # IMAP 只能按日期搜索，不包含时间和时区，所以多往前查一天，避免漏掉零点前后的邮件
        # 多查到的邮件会在下面按收到时间精确筛掉
        since_date = (threshold - timedelta(days=1)).strftime("%d-%b-%Y")
        status, data = connection.uid("search", None, "SINCE", since_date)
        _require_ok(status, data, "搜索邮件")
        uids = data[0].split() if data and isinstance(data[0], bytes) else []

        for uid in uids:
            uid_text = uid.decode("ascii", errors="replace")
            status, metadata = connection.uid("fetch", uid, "(INTERNALDATE)")
            _require_ok(status, metadata, f"读取 UID {uid_text} 的时间")
            received_at = _extract_internaldate(metadata)
            received_utc = received_at.astimezone(timezone.utc)
            if received_utc < threshold or received_utc > current_time:
                continue

            # 时间符合才下载正文，避免白白下载大附件；BODY.PEEK 不会把邮件标为已读
            status, message_data = connection.uid("fetch", uid, "(BODY.PEEK[])")
            _require_ok(status, message_data, f"下载 UID {uid_text}")
            raw_message = _extract_raw_message(message_data)
            destination = _destination(uid, received_at, raw_message)
            if _save_message(destination, raw_message):
                downloaded += 1
                print(f"已下载：{destination}")
            else:
                already_present += 1
                print(f"已存在：{destination}")
    finally:
        if connection is not None:
            try:
                connection.logout()
            except (imaplib.IMAP4.error, OSError):
                pass

    return downloaded, already_present


def main() -> int:
    try:
        downloaded, already_present = fetch_recent_mails()
    except (
        ValueError,
        FetchError,
        imaplib.IMAP4.error,
        OSError,
        ssl.SSLError,
    ) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(f"完成：下载 {downloaded} 封，已存在 {already_present} 封。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
