#!/usr/bin/env python3
"""轮询微信未读角标，发现未读后通过已启用的通知渠道发送通知并退出。

通知发送逻辑采用可插拔设计：
- 在顶部 ENABLED_NOTIFIERS 中配置启用的通知渠道名称（可单个或多个，按顺序发送）。
- 每个渠道都是接收 (message, image_path=None) 的独立函数，用 @register_notifier 注册。
- 启动时只对已启用的渠道执行配置检查；禁用某个渠道时无需配置该渠道的凭据。

内置渠道准备：
- telegram：在本脚本同目录手动创建 weixin_unread.env（Bash 格式，不要提交到 Git）：
      TG_BOT_TOKEN='你的机器人 token'
      TG_CHAT_ID='你的会话 ID'
  建议执行 chmod 600 weixin_unread.env；启动时由 Bash source 检查非空，Python 不读取凭据。
- email：在 ENABLED_NOTIFIERS 中启用 "email"（收件人与发信凭据均可由外部邮件脚本自行管理；如需覆盖默认收件人可填写 MAIL_TO）。

运行：python3 weixin_unread.py
宿主机只需 Python 3、Docker 和对应渠道所需工具（如 Bash），图像处理使用容器自带的 Pillow。
完整截图只在内存中处理，通知裁剪图临时保存在 /tmp，发送流程结束后清理。
检测区域按微信全屏时的界面标定，调整 UI 缩放后需重新核对坐标。
"""

import base64
from datetime import datetime, timedelta, timezone
import inspect
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from typing import Callable, NamedTuple, Optional


# ==================== 用户配置 ====================
CONTAINER_NAME = "weixin"
POLL_INTERVAL_SECONDS = 10 * 60  # 轮询间隔，单位秒（默认 10 分钟）。
REMINDER_INTERVAL_SECONDS = 18 * 60 * 60  # 无消息时的运行提醒间隔；启动满此时长后首次提醒。

# 启用的通知渠道，按列表顺序发送；增删或注释即可插拔。
# 渠道名称对应下方通过 @register_notifier 注册的发送函数（如 "telegram"、"email"）。
ENABLED_NOTIFIERS = [
    "telegram",
    "email",
]
NOTIFY_RETRY_INTERVAL_SECONDS = 60  # 发送失败后等待 1 分钟再重试。
NOTIFY_MAX_RETRIES = 3  # 首次发送失败后最多再重试 3 次，总共最多发送 4 次。
# 所有启用渠道均重试耗尽时，在当前用户 home 目录 touch 此失败标记文件；设为 None 可关闭。
NOTIFY_FAILURE_MARKER = Path.home() / "WEIXIN_NOTIFY_FAILED"

# Telegram 渠道（"telegram"）配置：
TG_ENV_FILE = Path(__file__).resolve().with_name("weixin_unread.env")
TG_SEND_SCRIPT = Path.home() / "codes/Tools/Chat/tg_send.sh"  # 相对于当前用户的 home 目录。

# 邮件渠道（"email"）配置（直接调用外部邮件脚本，仅传入收件人、标题、正文与可选截图；
# 发信凭据由外部脚本自行管理，本脚本不读取也不检查密钥文件）：
MAIL_SEND_SCRIPT = Path.home() / "codes/Tools/Mail/send_mail.py"  # 支持 .py、.sh 或可执行文件。
MAIL_TO = []  # 收件邮箱列表（或单个邮箱字符串）；留空时由邮件脚本使用其默认收件地址（send_default_to）。
MAIL_SUBJECT = "微信消息提醒"  # 邮件标题（非空单行字符串）。

# 以下两个矩形参数专为 1024×768 桌面分辨率、微信窗口最大化状态校准，
# 对应 Docker 镜像 lscr.io/linuxserver/weixin:1a7800ae-ls50（tag：1a7800ae-ls50）。
# 更改分辨率、窗口状态、界面缩放或镜像版本后，需要重新核对并调整两个矩形。
# 检测区域：左、上、右、下；右边和下边不包含在内。
# 覆盖左侧消息图标及其右上角角标，避开会话列表里的头像。
DEFAULT_ROI = (0, 85, 60, 145)
MIN_RED_PIXELS = 50
# 通知附图区域：左、上、右、下；超出截图右/下边界时自动裁到边界。
# 左上角 300×410，包含文件传输助手及前四个会话。
NOTIFICATION_ROI = (0, 0, 300, 410)
# 红色判定：各通道在以下闭区间内，且 R 至少比 G、B 高 RED_MIN_DIFFERENCE。
RED_RGB_MIN = (200, 0, 0)
RED_RGB_MAX = (255, 130, 130)
RED_MIN_DIFFERENCE = 80
# ==================================================

SCRIPT_VERSION = "0.6.0"
# 3001 是 Nginx 对外的 HTTPS 网页入口；8082 是容器内的 Selkies HTTP 后端。
# 截图请求通过 docker exec 在容器内执行，127.0.0.1 指容器自身，无需映射 8082。
# docker ps 只列声明/映射端口，因此未显示 8082 不代表它没有监听。
SCREENSHOT_URL = "http://127.0.0.1:8082/api/screenshot"
JST = timezone(timedelta(hours=9), "JST")
OPERATION_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)
TG_ENV_LOADER = '''set +x
set -ae
unset TG_BOT_TOKEN TG_CHAT_ID DEFAULT_BOT_TOKEN DEFAULT_CHAT_ID
source "$1" >/dev/null 2>&1
set +ax
: "${TG_BOT_TOKEN:?TG_BOT_TOKEN 不能为空}"
: "${TG_CHAT_ID:?TG_CHAT_ID 不能为空}"
'''


def capture_worker():
    """在容器内执行；截图和裁剪都只使用内存。"""
    import base64
    import io
    import json
    import sys
    from urllib.request import urlopen
    from PIL import Image

    options = json.loads(sys.argv[1])
    with urlopen(options["url"], timeout=20) as response:
        data = response.read()
    with Image.open(io.BytesIO(data)) as image:
        left, top, right, bottom = options["roi"]
        if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
            raise ValueError(f"检测区域超出截图范围 {image.size}")
        crop = image.crop((left, top, right, bottom)).convert("RGB")
        pixels = crop.load()
        red_min, red_max = options["red_min"], options["red_max"]
        red_pixels = 0
        for y in range(crop.height):
            for x in range(crop.width):
                r, g, b = pixels[x, y]
                if (red_min[0] <= r <= red_max[0]
                        and red_min[1] <= g <= red_max[1]
                        and red_min[2] <= b <= red_max[2]
                        and r - max(g, b) >= options["red_min_difference"]):
                    red_pixels += 1
        result = {"has_unread": red_pixels >= options["min_red_pixels"], "red_pixels": red_pixels}
        if result["has_unread"]:
            left, top, right, bottom = options["notification_roi"]
            right, bottom = min(right, image.width), min(bottom, image.height)
            if not (0 <= left < right and 0 <= top < bottom):
                raise ValueError("通知截图区域不在当前画面内")
            notification_roi = (left, top, right, bottom)
            with io.BytesIO() as buffer:
                image.crop(notification_roi).convert("RGB").save(buffer, format="PNG")
                result["notification_png_base64"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    print(json.dumps(result))


def check():
    """截取当前画面并返回检测结果，不留下截图或容器内脚本文件。"""
    # 只传递图像处理代码；配置中的通知凭据不会进入容器命令。
    worker = inspect.getsource(capture_worker) + "\ncapture_worker()\n"
    options = {
        "url": SCREENSHOT_URL,
        "roi": DEFAULT_ROI,
        "min_red_pixels": MIN_RED_PIXELS,
        "notification_roi": NOTIFICATION_ROI,
        "red_min": RED_RGB_MIN,
        "red_max": RED_RGB_MAX,
        "red_min_difference": RED_MIN_DIFFERENCE,
    }
    completed = subprocess.run(
        ["docker", "exec", CONTAINER_NAME, "python3", "-c", worker, json.dumps(options)],
        capture_output=True,
        timeout=30,
    )
    if completed.returncode:
        raise RuntimeError(completed.stderr.decode("utf-8", errors="replace").strip()
                           or f"容器命令退出码：{completed.returncode}")
    result = json.loads(completed.stdout)
    if result["has_unread"]:
        result["notification_png"] = base64.b64decode(result.pop("notification_png_base64"), validate=True)
    return result


def notification_message(timestamp=None):
    timestamp = int(time.time() if timestamp is None else timestamp)
    jst_time = datetime.fromtimestamp(timestamp, JST).strftime("%Y-%m-%d %H:%M:%S JST")
    return (f"Unix 时间：{timestamp}\n"
            f"JST 时间：{jst_time}\n"
            "微信有新的消息，微信消息检查脚本已经退出。")


def format_duration(seconds):
    if not math.isfinite(seconds) or seconds < 0:
        return f"{seconds:g} 秒"
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return " ".join(f"{value} {unit}" for value, unit in
                    ((hours, "小时"), (minutes, "分钟"), (seconds, "秒")) if value) or "0 秒"


def reminder_message(uptime, since_last_reminder, timestamp=None):
    timestamp = int(time.time() if timestamp is None else timestamp)
    jst_time = datetime.fromtimestamp(timestamp, JST).strftime("%Y-%m-%d %H:%M:%S JST")
    return (f"Unix 时间：{timestamp}\n"
            f"JST 时间：{jst_time}\n"
            f"程序已经运行 {format_duration(uptime)}，现在仍在运行中，"
            f"过去 {format_duration(since_last_reminder)}内没有消息。")


def log(message):
    timestamp = datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S JST")
    print(f"[{timestamp}] {message}", flush=True)


def brief_error(error):
    text = re.sub(r"\d{5,}:[A-Za-z0-9_-]{20,}", "<BOT_TOKEN>", str(error))
    return " ".join(text.split())[:240]


# ==================== 通知分发与渠道注册 ====================
class Notifier(NamedTuple):
    name: str
    send: Callable[[str, Optional[Path]], None]
    check: Optional[Callable[[], None]] = None


class NotificationResult(NamedTuple):
    ok: bool
    succeeded: tuple
    failed: tuple


NOTIFIERS = {}


def _validate_notifier_callable(func, label):
    if not callable(func):
        raise ValueError(f"通知渠道 {label} 的发送对象不可调用")
    try:
        inspect.signature(func).bind("", None)
    except TypeError as exc:
        raise ValueError(
            f"通知渠道 {label} 的发送函数必须可接收两个位置参数 (message, image_path=None)"
        ) from exc


def register_notifier(name, *, check=None):
    """注册一个通知渠道发送函数：fn(message, image_path=None)。

    可选提供 check() 用于启动时检查配置，只有该渠道被启用时才会调用 check()。
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("通知渠道名称必须是非空字符串")
    if check is not None and not callable(check):
        raise ValueError(f"通知渠道 {name} 的启动检查对象不可调用")

    def decorator(func):
        _validate_notifier_callable(func, name)
        if name in NOTIFIERS:
            raise ValueError(f"通知渠道重复注册：{name}")
        NOTIFIERS[name] = Notifier(name=name, send=func, check=check)
        return func

    return decorator


def resolve_enabled_notifiers(enabled=None):
    """按配置顺序解析已启用的通知渠道，支持渠道名字符串、Notifier 或发送函数。"""
    entries = ENABLED_NOTIFIERS if enabled is None else enabled
    if not isinstance(entries, (list, tuple)) or not entries:
        raise ValueError("ENABLED_NOTIFIERS 必须是非空列表，请至少启用一个通知渠道")

    resolved = []
    seen = set()
    for entry in entries:
        if isinstance(entry, str):
            if entry not in NOTIFIERS:
                available = ", ".join(NOTIFIERS) or "(无)"
                raise ValueError(f"未注册的通知渠道：{entry}；可用渠道：{available}")
            notifier = NOTIFIERS[entry]
        elif isinstance(entry, Notifier):
            _validate_notifier_callable(entry.send, entry.name)
            if entry.check is not None and not callable(entry.check):
                raise ValueError(f"通知渠道 {entry.name} 的启动检查对象不可调用")
            notifier = entry
        elif callable(entry):
            label = getattr(entry, "__name__", repr(entry))
            _validate_notifier_callable(entry, label)
            notifier = Notifier(name=label, send=entry)
        else:
            raise ValueError(f"无效的通知渠道配置项：{entry!r}")

        if notifier.name in seen:
            raise ValueError(f"ENABLED_NOTIFIERS 中存在重复渠道：{notifier.name}")
        seen.add(notifier.name)
        resolved.append(notifier)
    return resolved


def send_with_retries(message, image_path=None, notifiers=None):
    """向所有已启用的通知渠道分发消息；仅对失败渠道重试，已成功渠道不重复发送。"""
    active = list(resolve_enabled_notifiers() if notifiers is None else notifiers)
    if not active:
        raise ValueError("至少需要一个通知渠道")

    succeeded = []
    pending = active
    for attempt in range(NOTIFY_MAX_RETRIES + 1):
        next_pending = []
        for notifier in pending:
            try:
                notifier.send(message, image_path)
            except Exception as exc:
                log(f"通知发送失败（{notifier.name}）：{brief_error(exc)}")
                next_pending.append(notifier)
            else:
                succeeded.append(notifier.name)

        pending = next_pending
        if not pending:
            return NotificationResult(ok=True, succeeded=tuple(succeeded), failed=())

        if attempt < NOTIFY_MAX_RETRIES:
            failed_names = ", ".join(n.name for n in pending)
            log(f"待重试渠道：{failed_names}；"
                f"{format_duration(NOTIFY_RETRY_INTERVAL_SECONDS)}后进行第 {attempt + 1}/{NOTIFY_MAX_RETRIES} 次重试")
            time.sleep(NOTIFY_RETRY_INTERVAL_SECONDS)

    failed = tuple(n.name for n in pending)
    if succeeded:
        log(f"通知部分失败：已发送={', '.join(succeeded)}；"
            f"失败={', '.join(failed)}（已用完 {NOTIFY_MAX_RETRIES} 次重试）")
        return NotificationResult(ok=True, succeeded=tuple(succeeded), failed=failed)

    marker_note = ""
    if NOTIFY_FAILURE_MARKER is not None:
        marker = Path(NOTIFY_FAILURE_MARKER)
        try:
            marker.touch()
        except OSError as exc:
            marker_note = f"；写入失败标记失败（{marker}：{brief_error(exc)}）"
        else:
            marker_note = f"；失败标记：{marker}"
    log(f"所有通知渠道发送失败（{', '.join(failed)}）；"
        f"已用完 {NOTIFY_MAX_RETRIES} 次重试，脚本退出{marker_note}")
    return NotificationResult(ok=False, succeeded=(), failed=failed)


def notify_with_image(result, notifiers=None):
    """在所有渠道及重试中复用同一张裁剪图，离开流程时清理临时目录。"""
    with tempfile.TemporaryDirectory(prefix="weixin-unread-", dir="/tmp") as directory:
        image_path = Path(directory) / "notification.png"
        image_path.write_bytes(result["notification_png"])
        outcome = send_with_retries(notification_message(), image_path=image_path, notifiers=notifiers)
        if outcome.ok:
            if outcome.failed:
                channel_summary = (
                    f"成功渠道：{', '.join(outcome.succeeded)}；失败渠道：{', '.join(outcome.failed)}"
                )
            else:
                channel_summary = f"渠道：{', '.join(outcome.succeeded)}"
            log(f"check 有未读，红色像素={result['red_pixels']}；通知已发送（含截图，{channel_summary}），脚本退出")
            return 0
        return 1


# ==================== 通知渠道实现 ====================
# 新增通知渠道：
# 1. 编写一个接收 (message, image_path=None) 的函数，并用 @register_notifier("渠道名") 注册。
#    其中 message 为通知文本，image_path 为微信截图 Path（无截图提醒时为 None）；失败时抛出异常。
# 2. 若需启动时校验配置，可传入 check=校验函数，仅在该渠道启用时执行。
# 3. 将渠道名加入顶部的 ENABLED_NOTIFIERS 即可启用。


def check_telegram():
    if not TG_ENV_FILE.is_file():
        raise ValueError(f"请在脚本同目录创建配置文件：{TG_ENV_FILE}")
    loaded = subprocess.run(
        ["bash", "-c", TG_ENV_LOADER, "weixin-unread", str(TG_ENV_FILE)],
        capture_output=True,
        timeout=5,
    )
    if loaded.returncode:
        raise ValueError("无法加载 weixin_unread.env，请检查文件格式及 TG_BOT_TOKEN、TG_CHAT_ID 是否为空")
    if not TG_SEND_SCRIPT.is_file():
        raise ValueError(f"TG 发送脚本不存在：{TG_SEND_SCRIPT}")


@register_notifier("telegram", check=check_telegram)
def send_telegram(message, image_path=None):
    # 绝对路径保证不依赖启动目录；set -a 让 env 中的普通赋值也传给发送脚本。
    # 不回显 source 的输出或诊断，避免配置错误时将凭据带入日志。
    loader = TG_ENV_LOADER + '\nexec bash "${@:2}"\n'
    command = ["bash", "-c", loader, "weixin-unread", str(TG_ENV_FILE), str(TG_SEND_SCRIPT)]
    if image_path is not None:
        command.extend(["--image", str(image_path)])
    completed = subprocess.run(
        [*command, "--", message],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if completed.returncode:
        raise RuntimeError(brief_error(completed.stderr.strip())
                           or f"TG 发送脚本退出码：{completed.returncode}")
    try:
        response = json.loads(completed.stdout)
    except ValueError as exc:
        raise RuntimeError("TG 发送脚本未返回有效的 Telegram JSON 响应") from exc
    if not isinstance(response, dict) or response.get("ok") is not True:
        description = response.get("description", "未知错误") if isinstance(response, dict) else "未知错误"
        raise RuntimeError(f"Telegram 拒绝发送：{brief_error(description)}")


def _normalize_mail_recipients(recipients):
    if recipients is None or recipients == "":
        return []
    if isinstance(recipients, str):
        items = [recipients]
    elif isinstance(recipients, (list, tuple)):
        items = list(recipients)
    else:
        raise ValueError("MAIL_TO 必须是收件邮箱字符串、邮箱列表或留空")
    normalized = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("启用 email 渠道时，MAIL_TO 不能包含空邮箱")
        addr = item.strip()
        if not addr.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in addr) or "@" not in addr:
            raise ValueError(f"MAIL_TO 中的收件邮箱格式无效：{addr}")
        normalized.append(addr)
    return normalized


def _mail_script_command():
    script = str(MAIL_SEND_SCRIPT)
    if MAIL_SEND_SCRIPT.suffix == ".py":
        return [sys.executable, script]
    if MAIL_SEND_SCRIPT.suffix == ".sh":
        return ["bash", script]
    return [script]


def check_email():
    _normalize_mail_recipients(MAIL_TO)
    if (not isinstance(MAIL_SUBJECT, str) or not MAIL_SUBJECT.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in MAIL_SUBJECT)):
        raise ValueError("MAIL_SUBJECT 必须是非空的单行字符串")
    if not MAIL_SEND_SCRIPT.is_file():
        raise ValueError(f"邮件发送脚本不存在：{MAIL_SEND_SCRIPT}")
    if MAIL_SEND_SCRIPT.suffix not in (".py", ".sh") and not os.access(MAIL_SEND_SCRIPT, os.X_OK):
        raise ValueError(f"邮件发送程序不可执行：{MAIL_SEND_SCRIPT}")


@register_notifier("email", check=check_email)
def send_email(message, image_path=None):
    """调用外部邮件发送脚本（默认 Mail/send_mail.py），只传递收件人、标题、正文与可选截图。"""
    recipients = _normalize_mail_recipients(MAIL_TO)
    command = [
        *_mail_script_command(),
        *(f"--to={recipient}" for recipient in recipients),
        f"--subject={MAIL_SUBJECT}",
        f"--body={message}",
    ]
    if image_path is not None:
        command.append(f"--attach={image_path}")
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=45,
    )
    if completed.returncode:
        detail = brief_error(completed.stderr.strip() or completed.stdout.strip())
        raise RuntimeError(detail or f"邮件发送脚本退出码：{completed.returncode}")


# ==================== 主循环与入口 ====================
def monitor(notifiers):
    """启动后立即检查；发现未读后发送通知，重试耗尽或发送成功均退出。"""
    started = last_reminder = time.monotonic()
    while True:
        try:
            result = check()
        except OPERATION_ERRORS as exc:
            log(f"check 失败：{brief_error(exc)}；{format_duration(POLL_INTERVAL_SECONDS)}后重试")
        else:
            pixels = result["red_pixels"]
            if result["has_unread"]:
                return notify_with_image(result, notifiers=notifiers)
            else:
                now = time.monotonic()
                reminder_note = ""
                if now - last_reminder >= REMINDER_INTERVAL_SECONDS:
                    outcome = send_with_retries(
                        reminder_message(now - started, now - last_reminder),
                        notifiers=notifiers,
                    )
                    if not outcome.ok:
                        return 1
                    last_reminder = time.monotonic()
                    reminder_note = f"运行状态提醒已发送（渠道：{', '.join(outcome.succeeded)}）；"
                log(f"check 无未读，红色像素={pixels}；{reminder_note}{format_duration(POLL_INTERVAL_SECONDS)}后检查")
        time.sleep(POLL_INTERVAL_SECONDS)


def main():
    channel_text = (
        ", ".join(
            item.name if isinstance(item, Notifier) else getattr(item, "__name__", str(item))
            for item in ENABLED_NOTIFIERS
        )
        if isinstance(ENABLED_NOTIFIERS, (list, tuple)) and ENABLED_NOTIFIERS
        else "(未配置)"
    )
    log(f"weixin_unread.py v{SCRIPT_VERSION} | PID={os.getpid()} | 容器={CONTAINER_NAME} | "
        f"轮询间隔={format_duration(POLL_INTERVAL_SECONDS)} | "
        f"无消息提醒间隔={format_duration(REMINDER_INTERVAL_SECONDS)} | "
        f"通知渠道={channel_text}")
    print("提醒：请保持微信窗口全屏显示。", flush=True)

    for name, seconds in (("轮询间隔", POLL_INTERVAL_SECONDS), ("提醒间隔", REMINDER_INTERVAL_SECONDS)):
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError(f"{name}必须是大于 0 的有限秒数")
    if not math.isfinite(NOTIFY_RETRY_INTERVAL_SECONDS) or NOTIFY_RETRY_INTERVAL_SECONDS < 0:
        raise ValueError("重试间隔必须是大于等于 0 的有限秒数")
    if type(NOTIFY_MAX_RETRIES) is not int or NOTIFY_MAX_RETRIES < 0:
        raise ValueError("最大重试次数必须是大于等于 0 的整数")
    if NOTIFY_FAILURE_MARKER is not None and not isinstance(NOTIFY_FAILURE_MARKER, (str, Path)):
        raise ValueError("NOTIFY_FAILURE_MARKER 必须是路径或 None")

    for name, roi in (("检测区域", DEFAULT_ROI), ("通知截图区域", NOTIFICATION_ROI)):
        left, top, right, bottom = roi
        if not (0 <= left < right and 0 <= top < bottom):
            raise ValueError(f"{name}必须满足 0 <= 左 < 右、0 <= 上 < 下")
    left, top, right, bottom = DEFAULT_ROI
    if not 1 <= MIN_RED_PIXELS <= (right - left) * (bottom - top):
        raise ValueError("红色像素阈值必须在 1 和 ROI 总像素数之间")
    if not all(0 <= low <= high <= 255 for low, high in zip(RED_RGB_MIN, RED_RGB_MAX)):
        raise ValueError("红色 RGB 范围必须满足 0 <= 最小值 <= 最大值 <= 255")
    if not 0 <= RED_MIN_DIFFERENCE <= 255:
        raise ValueError("红色色差必须在 0 到 255 之间")

    notifiers = resolve_enabled_notifiers()
    for notifier in notifiers:
        if notifier.check is not None:
            notifier.check()
    return monitor(notifiers)


def handle_termination(signum, frame):
    # SIGTERM 走正常的异常清理流程，确保 /tmp 中的通知图片也被删除。
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, handle_termination)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("收到中断，脚本已退出")
        sys.exit(130)
    except OPERATION_ERRORS as exc:
        log(f"错误：{brief_error(exc)}")
        sys.exit(2)
