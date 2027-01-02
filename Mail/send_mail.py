#!/usr/bin/env python3
"""通过 SMTP 发送纯文本或 HTML 邮件，支持内嵌图片和附件；Python 3.7+，仅使用标准库。

用法（可从任意目录执行，更多例子见 send_mail.md）：
    python3 Mail/send_mail.py --to recipient@example.com --subject 会议提醒 --body 周五下午三点见。

配置：读取本脚本同目录的 config.json，与 fetch_mail 共用，模板见 config.example.json。
username、password 和 smtp_host 必填，其余省略时使用默认值；imap_* 和 fetch_* 只用于拉取，发信时会忽略。
    username         完整的邮箱地址，同时用作发件人
    password         应用专用密码或授权码，不是网页登录密码
    smtp_host        发信服务器，例如 smtp.gmail.com、smtp.qq.com；收信服务器是另一台，填在 imap_host 中
    smtp_security    ssl（默认）或 starttls
    smtp_port        默认 465；使用 starttls 时默认 587
    send_default_to  没有传入 --to 时的收件人，可以是一个邮箱地址，也可以是地址列表；默认没有

限制：只支持密码或授权码登录，不支持 OAuth2。
退出码 0：服务器已接受发给所有收件人的邮件；非 0：参数、配置、连接或登录出错，或有收件人被拒收。
修改本脚本时，需要同步修改 send_mail.go。
"""

import argparse
import json
import mimetypes
import re
import smtplib
import ssl
import sys
from email import policy
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

SCRIPT_VERSION = "0.3.0"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"send_mail.py v{SCRIPT_VERSION}")
    parser.add_argument("--to", action="append", default=[],
                        help="收件邮箱，可重复；省略时使用 config.json 中的 send_default_to")
    parser.add_argument("--subject", required=True, help="邮件标题")
    parser.add_argument("--body", help="纯文本正文，也可用作 HTML 邮件的备用正文")
    parser.add_argument("--html-file", type=Path, help="UTF-8 编码的 HTML 正文文件")
    parser.add_argument("--image", action="append", default=[], metavar="ID=PATH",
                        help="内嵌图片，在 HTML 中用 cid:ID 引用，可重复")
    parser.add_argument("--attach", action="append", type=Path, default=[], metavar="PATH",
                        help="附件路径，可重复")
    return parser.parse_args()


def has_control(value):
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def validate_mailbox(value, label):
    try:
        addr = Address(addr_spec=value)
    except (ValueError, MessageError, IndexError):
        addr = None
    if (not value.isascii() or has_control(value) or addr is None or
            not addr.username or not addr.domain or addr.addr_spec != value):
        raise ValueError(f"{label} 需要单个完整的 ASCII 邮箱地址")


def load_config():
    path = Path(__file__).resolve().with_name("config.json")
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("config.json 须为 JSON 对象")
    for key in ("username", "password", "smtp_host"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise ValueError(f"请在 config.json 中填写 {key}，格式见 config.example.json")
    if has_control(config["smtp_host"]) or config["smtp_host"].strip() != config["smtp_host"]:
        raise ValueError("config.json 中的 smtp_host 须为 SMTP 主机名")
    # 可选设置省略、为 null 或为空字符串时都使用默认值。
    if config.get("smtp_security") in (None, ""):
        config["smtp_security"] = "ssl"
    if config["smtp_security"] not in ("ssl", "starttls"):
        raise ValueError("config.json 中的 smtp_security 须为 ssl 或 starttls")
    if config.get("smtp_port") is None:
        config["smtp_port"] = 465 if config["smtp_security"] == "ssl" else 587
    if type(config["smtp_port"]) is not int or not 1 <= config["smtp_port"] <= 65535:
        raise ValueError("config.json 中的 smtp_port 须为 1 到 65535 之间的整数")
    validate_mailbox(config["username"], "username")
    raw_default_to = config.get("send_default_to")
    if raw_default_to is None or raw_default_to == "":
        default_to = []
    elif isinstance(raw_default_to, str):
        validate_mailbox(raw_default_to, "send_default_to")
        default_to = [raw_default_to]
    elif isinstance(raw_default_to, list):
        default_to = []
        for item in raw_default_to:
            if not isinstance(item, str):
                raise ValueError("config.json 中的 send_default_to 须为邮箱字符串或邮箱列表")
            validate_mailbox(item, "send_default_to")
            default_to.append(item)
    else:
        raise ValueError("config.json 中的 send_default_to 须为邮箱字符串或邮箱列表")
    config["send_default_to"] = default_to
    return config


def media_type(path):
    if has_control(path.name):
        raise ValueError("图片和附件的文件名不能包含控制字符")
    content_type, encoding = mimetypes.guess_type(path.name)
    if not content_type or encoding:
        return "application", "octet-stream"
    return content_type.split("/", 1)


def build_message(args, sender, recipients=None):
    recipients = list(args.to if recipients is None else recipients)
    if not recipients:
        raise ValueError("请通过 --to 指定收件邮箱，或在 config.json 中填写 send_default_to")
    for recipient in recipients:
        validate_mailbox(recipient, "--to")
    if not args.subject.strip() or has_control(args.subject):
        raise ValueError("--subject 需要非空的单行标题")
    if args.image and not args.html_file:
        raise ValueError("--image 需要同时提供 --html-file")

    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = args.subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    if args.body is not None or not args.html_file:
        msg.set_content(args.body or "", cte="quoted-printable")
    if args.html_file:
        html = args.html_file.read_text(encoding="utf-8")
        if args.body is None:
            msg.set_content(html, subtype="html", cte="quoted-printable")
            html_part = msg
        else:
            msg.add_alternative(html, subtype="html", cte="quoted-printable")
            html_part = msg.get_payload()[-1]
        seen = set()
        for spec in args.image:
            cid, _, name = spec.partition("=")
            if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]*", cid):
                raise ValueError("--image 需要 ID=PATH，ID 仅可含 ASCII 字母、数字、_.@- 并以字母或数字开头")
            if cid in seen:
                raise ValueError(f"重复的图片 ID {cid}")
            seen.add(cid)
            path = Path(name)
            main, sub = media_type(path)
            if main != "image":
                raise ValueError(f"无法识别内嵌图片的扩展名 {path}")
            html_part.add_related(path.read_bytes(), maintype=main, subtype=sub,
                                  cid=f"<{cid}>", filename=path.name, disposition="inline")
        if args.image:
            html_part.set_param("type", "text/html")
    for path in args.attach:
        main, sub = media_type(path)
        msg.add_attachment(path.read_bytes(), maintype=main, subtype=sub, filename=path.name)
    return msg


def send(config, msg, recipients):
    context = ssl.create_default_context()
    host, port = config["smtp_host"], config["smtp_port"]
    if config["smtp_security"] == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=30, context=context)
    else:
        smtp = smtplib.SMTP(host, port, timeout=30)
    try:
        if config["smtp_security"] == "starttls":
            smtp.starttls(context=context)
        try:
            smtp.login(config["username"], config["password"])
        except UnicodeEncodeError:
            raise ValueError("SMTP 授权码须使用 ASCII 字符") from None
        refused = smtp.send_message(msg, from_addr=config["username"], to_addrs=recipients)
        # DATA 已获服务器确认。QUIT 时断开连接不会撤回邮件。
        try:
            smtp.quit()
        except OSError:
            pass
    finally:
        smtp.close()
    if refused:
        raise ValueError("服务器已接受其余收件人，以下地址被拒收：" + ", ".join(refused))


def main():
    args = parse_args()
    print(f"send_mail.py v{SCRIPT_VERSION}", flush=True)
    try:
        config = load_config()
        recipients = args.to or config["send_default_to"]
        msg = build_message(args, config["username"], recipients)
        send(config, msg, recipients)
    except smtplib.SMTPRecipientsRefused as exc:
        error = "服务器拒收以下地址：" + ", ".join(exc.recipients)
    except smtplib.SMTPAuthenticationError as exc:
        error = f"SMTP 认证失败（{exc.smtp_code}），请检查帐号及授权码"
    except smtplib.SMTPResponseException as exc:
        error = f"SMTP 服务器返回错误 {exc.smtp_code}"
    except (OSError, ValueError, MessageError) as exc:
        error = str(exc)
    else:
        print("SMTP 服务器已接受邮件")
        return 0
    print(f"发送失败：{error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
