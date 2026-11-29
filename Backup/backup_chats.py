#!/usr/bin/env python3
"""备份用户发送的消息和助手面向用户的回复，每个会话导出一个 Markdown 文件。

下面的命令在脚本所在目录执行。
python3 backup_chats.py --dry-run           # 预览范围和体积，不写文件
python3 backup_chats.py                     # 使用默认备份路径
python3 backup_chats.py --only antigravity  # 只备份 Antigravity CLI (agy)
python3 backup_chats.py --only dsh          # 只备份 DeepSeek Harness
python3 backup_chats.py --user cone-server  # 自定义整个目录标签，也可指定旧标签

启动时输出脚本名和版本号。
备份范围：扫描 Codex、Claude Code、Antigravity CLI 和 dsh 的本地会话目录，覆盖所有项目，
不会只备份当前项目，也不按启动目录或会话所属项目路径筛选。
默认读取当前系统账户的会话；源目录可通过对应的 --*-home 选项修改，
--only 可限定其中一种工具。仅处理本地仍存在的记录，并按下述规则排除子代理等内容。

默认备份路径为 __file__ 所在目录/../chat/<用户名>@<短主机名>/{codex,cc,antigravity,dsh}/。
__file__ 指本脚本文件。短主机名取第一个点之前的部分，与 Bash 提示符一致。
传入 --output ./chat 会改用启动命令时的当前目录下的 chat/，也可以用绝对路径指定备份根目录。
旧版备份留在原目录，可用 --user 指定原标签继续写入。

Python 3.14 起可用标准库 compression.zstd 读取 dsh 压缩日志；缺少该模块时使用系统 zstd 命令。
不调用模型、不执行 Git、不修改源记录。
排除工具调用/输出、思考过程、系统提示、注入的环境说明、子代理对话及附件数据。
保留助手面向用户的进度消息和最终回复。兼容 Codex 新旧消息事件并去除镜像重复；
不会因为两次真的发送了相同文字而删掉其中一次。源记录删除后仍保留已有备份。
这是可阅读的对话归档，不能用于恢复 CLI 状态，正文中的密钥不会自动脱敏。

记录位置与稳定性（Codex CLI 0.164.0、Claude Code 2.1.280 于 2026-10-25 核实）：
- Codex 的官方默认根目录为 ~/.codex，可通过 CODEX_HOME 改址，本脚本也支持
  --codex-home。本机完整会话在 sessions/YYYY/MM/DD/rollout-*.jsonl，日期对应
  会话创建日期；正常 resume 会追加原会话，不会因当天日期变化而另建文件。
  归档/取消归档会在 sessions 与 archived_sessions 之间移动源日志。
- Claude Code 的官方默认路径为 ~/.claude/projects/<project>/<session-id>.jsonl，
  同一会话正常续聊时继续写入原文件。<project> 通常由工作目录绝对路径编码得到，
  长路径还会截断并附哈希；改项目位置或使用其他 worktree 会影响项目子目录。
  CLAUDE_CONFIG_DIR 可改变根目录（本脚本支持 --claude-home）；同时设置
  CLAUDE_CODE_PROJECT_DIR_NAME 可指定项目目录名，本脚本扫描 projects/ 下所有项目。
- Codex 和 Claude Code 都按上述目录读取日志，共用同一目录的客户端也可能写入记录。
- Antigravity CLI 读取 ~/.gemini/antigravity-cli/brain/<会话 ID>/.system_generated/logs/
  下的 transcript_full.jsonl，只有精简日志时读取 transcript.jsonl。可用 --antigravity-home 改址。
  仅导出含用户直接输入的会话，跳过由系统发起的后台子代理。
- dsh 读取 ~/.dsh/sessions/<项目>/<会话 ID>/ 下的 session.jsonl 或 session.vN.jsonl，
  包括 .zstd 压缩版本。每个会话取编号最高的日志，升级后继续写入同一个 Markdown。
  DSH_HOME 或 --dsh-home 可改变根目录。
- 这些是可依赖的当前默认约定，不是永不改变的存储接口。尤其 CC 官方明确说明
  JSONL 内部格式会随版本改变；Codex 的具体子目录/文件名在此按本机版本核对。
  每次运行应使用相同的系统账户、备份标签和配置根目录。
  未持久化的会话没有可备份的本地文件（如 Codex --ephemeral、CC --no-session-persistence）。
- 路径固定不代表日志永久保留：CC CLI 默认按 cleanupPeriodDays=30 清理旧会话，
  应在清理之前定期备份；已经导出的 Markdown 不会因源日志消失而被本脚本删除。

重复运行时的 Git 差异：
- 每条消息使用源记录中的时间戳。重复运行时只更新内容发生变化的 Markdown 文件。
- 在源日志正常追加且解析格式/配置不变时，新会话新增一个 .md；旧会话的新消息
  追加到同一个 .md 的末尾。因此通常看到新增文件，或已有文件新增若干行。
- 本脚本每次从源日志重新生成快照，并非严格 append-only。正在生成的消息被补全、
  镜像事件补齐、源记录重写/截断、元数据修订或解析规则升级，都可能修改已有行。
  源路径改址/归档移动可能导出到新路径；旧副本保留，可能出现重复会话文件。
  分支/fork 会产生新会话，可能包含继承的旧消息。不能保证 diff 永远只有 + 行。
- 如果用 Git 管理 chat/，可以先提交一次备份作为基线，再从 chat/ 的父目录检查差异。
  git diff -- chat/ 只显示已跟踪文件的未暂存修改；
  新增且未跟踪的文件请用 git status --short -- chat/ 查看；暂存后看 git diff --cached。
  脚本不自动 git add/commit/push，也不会操作其他已暂存的改动。

核对来源（官方约定与本机观察分开记录）：
https://learn.chatgpt.com/docs/config-file/environment-variables#core-locations
https://learn.chatgpt.com/docs/app-server#api-overview
https://code.claude.com/docs/en/sessions#where-transcripts-are-stored
https://code.claude.com/docs/en/claude-directory#cleaned-up-automatically
https://antigravity.google/docs/hooks
https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/session/session-persistence-jsonl
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile


SCRIPT_VERSION = "v0.2.0"
TOOL_NAMES = {"codex": "Codex", "cc": "Claude Code", "antigravity": "Antigravity CLI", "dsh": "DeepSeek Harness (dsh)"}
DSH_LOG = re.compile(r"session(?:\.v([1-9][0-9]*))?\.jsonl(?:\.zstd)?")

DATA_URI = re.compile(r"data:[\w.+-]+/[\w.+-]+(?:;[^,\s\"'<>]*)?,[a-z0-9+/=_%~-]+", re.I)
LONG_BASE64 = re.compile(r"(?<![\w+/=-])[a-zA-Z0-9+/_-]{1024,}={0,2}(?![\w+/=-])")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
INJECTED_PREFIXES = ("# AGENTS.md instructions for ", "<environment_context>", "<skill>", "<subagent_notification>")
TEXT_TYPES = {"text", "input_text", "output_text"}
ATTACHMENT_TYPES = {"image", "input_image", "local_image", "audio", "input_audio", "local_audio", "document", "file"}


def clean_text(text: str):
    text = DATA_URI.sub("[附件数据已省略]", text)
    text = LONG_BASE64.sub("[编码数据已省略]", text)
    return CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", text).strip()


def content_text(content, *, filter_injected=False):
    if isinstance(content, str):
        return clean_text(content)
    parts = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type", "")).lower()
        if kind in TEXT_TYPES and isinstance(block.get("text"), str):
            text = block["text"]
            if filter_injected and text.lstrip().startswith(INJECTED_PREFIXES):
                continue
            parts.append(clean_text(text))
        elif kind in ATTACHMENT_TYPES:
            parts.append("[附件已省略]")
        elif kind == "skill" and isinstance(block.get("name"), str):
            parts.append("$" + clean_text(block["name"]))
    return "\n\n".join(part for part in parts if part)


def walk_files(root: Path):
    def fail(error):
        raise error

    if not root.is_dir() or root.is_symlink():
        return
    for parent, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        dirs[:] = sorted(d for d in dirs if d != "life" and not (Path(parent) / d).is_symlink())
        for name in sorted(names):
            path = Path(parent) / name
            if path.is_file() and not path.is_symlink():
                yield path


def matching_dirs(root: Path, *parts: str):
    """仅展开会话布局指定的目录层级。"""
    if root.name == "life" or root.is_symlink() or not root.is_dir():
        return
    if not parts:
        yield root
        return
    part, *rest = parts
    for child in sorted(root.iterdir()) if part == "*" else (root / part,):
        yield from matching_dirs(child, *rest)


def candidates(root: Path, tool: str):
    if tool == "antigravity":
        for logs in matching_dirs(root / "brain", "*", ".system_generated", "logs"):
            for name in ("transcript_full.jsonl", "transcript.jsonl"):
                path = logs / name
                if not path.is_symlink() and path.is_file() and path.stat().st_size:
                    yield path
                    break
        return
    if tool == "dsh":
        for session in matching_dirs(root / "sessions", "*", "*"):
            generations = []
            for path in session.iterdir():
                match = DSH_LOG.fullmatch(path.name)
                if match and not path.is_symlink() and path.is_file():
                    generations.append((int(match[1] or 0), path))
            if generations:
                yield max(generations)[1]
        return
    for subdir in ("sessions", "archived_sessions") if tool == "codex" else ("projects",):
        for path in walk_files(root / subdir):
            if path.suffix != ".jsonl":
                continue
            # CC 子代理可位于 subagents/，旧版也可能使用顶层 agent-*.jsonl。
            if tool == "cc" and (len(path.relative_to(root / subdir).parts) != 2 or path.name.startswith("agent-")):
                continue
            yield path


def markdown_path(source: Path, tool: str):
    if tool == "antigravity":
        session = source.parents[2]  # brain/<id>/.system_generated/logs/transcript*.jsonl
    elif tool == "dsh":
        session = source.parent      # sessions/<project>/<id>/session[.vN].jsonl[.zstd]
    else:
        return source.with_suffix(".md")
    return session.with_name(session.name + ".md")


@dataclass
class Message:
    role: str
    text: str
    timestamp: str
    order: int
    source: str
    identity: str = ""
    turn: str = "initial"


@dataclass
class Transcript:
    session_id: str
    source_bytes: int
    project: str = ""
    messages: list[Message] = field(default_factory=list)
    bad_lines: int = 0
    normalized_lines: int = 0
    partial_tail: bool = False
    skipped_reason: str = ""


def merge_messages(messages: list[Message]):
    """按轮次、身份和每种来源中的出现次数合并镜像，保留真实的重复发言。"""
    turns = defaultdict(list)
    for message in messages:
        turns[message.turn].append(message)
    result = []
    for turn_messages in turns.values():
        for role in ("user", "assistant"):
            streams = defaultdict(list)
            for message in turn_messages:
                if message.role == role:
                    streams[message.source].append(message)
            if role == "user" and (streams["display"] or streams["legacy"]):
                # 界面事件准确表示用户输入；底层 user 消息还可能包含环境和提示词。
                streams.pop("response", None)
            priority = ("display", "legacy", "response") if role == "user" else ("response", "display", "legacy")
            chosen, identities = {}, set()
            for source in priority:
                # 同一 ID 再次写入是重放或修订；无 ID 的相同文字仍按次数保留。
                unique, by_id = [], {}
                for message in streams[source]:
                    if message.identity and message.identity in by_id:
                        unique[by_id[message.identity]] = message
                    else:
                        if message.identity:
                            by_id[message.identity] = len(unique)
                        unique.append(message)
                occurrences = Counter()
                for message in unique:
                    occurrences[message.text] += 1
                    key = (message.text, occurrences[message.text])
                    if message.identity and message.identity in identities:
                        continue
                    if key not in chosen:
                        chosen[key] = message
                    if message.identity:
                        identities.add(message.identity)
            result.extend(chosen.values())
    return sorted(result, key=lambda message: message.order)


def codex_message(record, order, turn):
    payload = record.get("payload", {})
    if not isinstance(payload, dict):
        return None
    typ, subtype = record.get("type"), payload.get("type")
    role, source, body = None, None, payload
    if typ == "response_item" and subtype == "message":
        role, source = payload.get("role"), "response"
        attribution = payload.get("internal_chat_message_metadata_passthrough")
        if isinstance(attribution, dict):
            turn = str(attribution.get("turn_id") or turn)
        if payload.get("recipient") not in (None, "all", "user") or payload.get("channel") == "analysis":
            return None
    elif typ == "event_msg" and subtype == "item_completed":
        body = payload.get("item", {})
        if not isinstance(body, dict):
            return None
        role = {"UserMessage": "user", "AgentMessage": "assistant"}.get(body.get("type"))
        source = "display"
        turn = payload.get("turn_id") or turn
    elif typ == "event_msg" and subtype in ("user_message", "agent_message"):
        role = "user" if subtype == "user_message" else "assistant"
        source = "legacy"
    if role not in ("user", "assistant"):
        return None
    if body.get("phase") not in (None, "commentary", "final_answer"):
        return None
    text = content_text(body.get("message", body.get("content", [])), filter_injected=role == "user" and source == "response")
    if not text:
        return None
    return Message(role, text, str(record.get("timestamp") or ""), order, source, str(body.get("id") or ""), turn)


def claude_message(record, order):
    if record.get("isSidechain") or record.get("isMeta") or record.get("isCompactSummary"):
        return None
    role = record.get("type")
    body = record.get("message", {})
    if role not in ("user", "assistant") or not isinstance(body, dict):
        return None
    origin = record.get("origin")
    if role == "user" and isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return None
    text = content_text(body.get("content", []))
    if not text:
        return None
    identity = record.get("uuid") or (f"{body['id']}:{record.get('apiBlockIndex')}" if body.get("id") else "")
    return Message(role, text, str(record.get("timestamp") or ""), order, "response", str(identity))


def antigravity_message(record, order):
    text = record.get("content")
    if not isinstance(text, str):
        return None
    origin, kind = record.get("source"), record.get("type")
    if (origin, kind) == ("USER_EXPLICIT", "USER_INPUT"):
        role = "user"
        text = text.lstrip()
        if text.startswith("<USER_REQUEST>"):
            # agy 在结束标签之后附加工作区上下文和设置变更。
            text = text.removeprefix("<USER_REQUEST>").rsplit("</USER_REQUEST>", 1)[0]
    elif (origin, kind) == ("MODEL", "PLANNER_RESPONSE"):
        role = "assistant"
    else:
        return None
    text = clean_text(text)
    if text:
        step = record.get("step_index")
        return Message(role, text, str(record.get("created_at") or ""), order, "response",
                       str(step) if isinstance(step, int) else "")


def dsh_message(record, order):
    kind, data = record.get("type"), record.get("data")
    if not isinstance(data, dict):
        return None
    if kind == "user/message":
        origin = data.get("source")
        if not isinstance(origin, dict) or origin.get("kind") != "user":
            return None
        role, body = "user", data
    elif kind == "assistant/message" and isinstance(data.get("message"), dict):
        role, body = "assistant", data["message"]
    else:
        return None
    text = content_text(body.get("content"))
    if not text:
        return None
    timestamp = ""
    milliseconds = record.get("time")
    if isinstance(milliseconds, int):
        try:
            when = datetime.fromtimestamp(milliseconds / 1000, timezone.utc)
        except (OverflowError, OSError, ValueError):
            pass  # 损坏的时间戳不影响消息正文。
        else:
            timestamp = when.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return Message(role, text, timestamp, order, "response", str(body.get("id") or ""))


def zstd_lines(stream):
    try:
        from compression import zstd
    except ImportError:
        try:
            decoder = subprocess.Popen(["zstd", "-qdc"], stdin=stream, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
        except FileNotFoundError as error:
            raise ValueError("读取 .zstd 需要 Python 的 compression.zstd 模块或系统 zstd 命令") from error
        with decoder, decoder.stdout:
            yield from decoder.stdout
            if decoder.wait():
                raise ValueError("zstd 解压失败，文件可能损坏或尚未写完，请重试")
    else:
        try:
            with zstd.open(stream, "rb") as decoded:
                yield from decoded
        except (EOFError, zstd.ZstdError) as error:
            raise ValueError("zstd 解压失败，文件可能损坏或尚未写完，请重试") from error


def log_lines(source: Path, transcript: Transcript):
    with source.open("rb") as stream:
        remaining = transcript.source_bytes = os.fstat(stream.fileno()).st_size
        if source.suffix == ".zstd":
            yield from zstd_lines(stream)
            if os.fstat(stream.fileno()).st_size != transcript.source_bytes:
                raise ValueError("读取期间压缩日志大小发生变化，请重试")
            return
        while remaining:
            raw = stream.readline(remaining)
            if not raw:
                raise ValueError("读取期间源文件缩短，请重试")
            remaining -= len(raw)
            yield raw


def json_records(lines, transcript: Transcript):
    for order, raw in enumerate(lines, 1):
        try:
            text = raw.decode("utf-8")
        except UnicodeError as error:
            if not raw.endswith(b"\n"):
                transcript.partial_tail = True
                continue
            raise ValueError(f"第 {order} 行不是 UTF-8 文本") from error
        if not text.strip():
            continue
        try:
            record = json.loads(text)
        except json.JSONDecodeError:
            try:
                record = json.loads(text, strict=False)
                transcript.normalized_lines += 1
            except json.JSONDecodeError:
                if raw.endswith(b"\n"):
                    transcript.bad_lines += 1
                else:
                    transcript.partial_tail = True
                continue
        if isinstance(record, dict):
            yield order, record


def read_transcript(source: Path, tool: str):
    transcript = Transcript(markdown_path(source, tool).stem, 0)
    turn, got_meta = "initial", False
    has_user_input = False
    with closing(log_lines(source, transcript)) as lines:
        for order, record in json_records(lines, transcript):
            if tool == "codex":
                payload = record.get("payload", {})
                if not isinstance(payload, dict):
                    continue
                if record.get("type") == "session_meta" and not got_meta:
                    # 子代理文件先写自己的元数据，再复制父会话元数据；必须取第一份。
                    got_meta = True
                    origin = payload.get("source")
                    if isinstance(origin, dict) and "subagent" in origin:
                        transcript.skipped_reason = "子代理会话"
                        return transcript
                    transcript.session_id = str(payload.get("id") or payload.get("session_id") or source.stem)
                    transcript.project = str(payload.get("cwd") or "")
                if record.get("type") == "turn_context" or (record.get("type") == "event_msg" and payload.get("type") in ("task_started", "item_completed")):
                    next_turn = str(payload.get("turn_id") or turn)
                    if turn == "initial" and payload.get("type") == "item_completed":
                        for previous in transcript.messages:
                            if previous.turn == "initial":
                                previous.turn = next_turn
                    turn = next_turn
                message = codex_message(record, order, turn)
            elif tool == "cc":
                transcript.session_id = str(record.get("sessionId") or transcript.session_id)
                transcript.project = str(record.get("cwd") or transcript.project)
                message = claude_message(record, order)
            elif tool == "antigravity":
                if record.get("source") == "USER_EXPLICIT" and record.get("type") == "USER_INPUT":
                    has_user_input = True
                message = antigravity_message(record, order)
            elif tool == "dsh":
                if record.get("type") == "session":
                    if record.get("origin") == "subagent" or record.get("delegationDepth"):
                        transcript.skipped_reason = "子代理会话"
                        return transcript
                    transcript.session_id = str(record.get("id") or transcript.session_id)
                    transcript.project = str(record.get("cwd") or "")
                    continue
                message = dsh_message(record, order)
            else:
                raise ValueError(f"未知工具：{tool}")
            if message:
                transcript.messages.append(message)
    transcript.messages = merge_messages(transcript.messages)
    if not transcript.messages:
        transcript.skipped_reason = "没有用户可见消息"
    elif tool == "antigravity" and not has_user_input:
        # agy 也在 brain/ 下保存后台子代理，委派任务由系统消息发起。
        transcript.skipped_reason = "没有用户直接输入的会话"
    return transcript


def render_markdown(transcript: Transcript, tool: str):
    name = TOOL_NAMES[tool]
    lines = [f"# {name} 对话", "", f"会话：`{clean_text(transcript.session_id)}`", ""]
    if transcript.project:
        lines.extend([f"项目：`{clean_text(transcript.project)}`", ""])
    for message in transcript.messages:
        label = "用户" if message.role == "user" else "助手"
        heading = f"## {label}" + (f" · {message.timestamp}" if message.timestamp else "")
        lines.extend([heading, "", message.text, ""])
    return "\n".join(lines).encode("utf-8")


def check_destination(path: Path):
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("备份目标路径不能包含符号链接")


class TooLarge(ValueError):
    pass


@dataclass
class Export:
    changed: bool
    output_bytes: int
    transcript: Transcript


def export_file(source: Path, target: Path, *, tool="codex", dry_run=False, max_bytes=50 * 1024**2):
    check_destination(target)
    transcript = read_transcript(source, tool)
    if transcript.skipped_reason:
        return Export(False, 0, transcript)
    data = render_markdown(transcript, tool)
    if len(data) > max_bytes:
        raise TooLarge(f"导出后超过 {max_bytes / 1024**2:g} MiB，保留原有副本")
    changed = not target.is_file() or hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(data).digest()
    if changed and not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".chat-backup-", dir=target.parent, delete=False) as stream:
                temp_path = Path(stream.name)
                stream.write(data)
            os.replace(temp_path, target)
            temp_path = None
        finally:
            if temp_path:
                temp_path.unlink(missing_ok=True)
    return Export(changed, len(data), transcript)


def main(argv=None):
    print(f"{Path(__file__).name} {SCRIPT_VERSION}", flush=True)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default_label = f"{getpass.getuser()}@{socket.gethostname().split('.', 1)[0]}"
    parser.add_argument("--user", default=default_label, help=f"备份目录标签，默认 {default_label}")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "chat",
                        help="备份根目录，默认为 __file__ 所在目录/../chat/（%(default)s）。传入的相对路径按启动目录解析")
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser())
    parser.add_argument("--claude-home", type=Path, default=Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser())
    parser.add_argument("--antigravity-home", type=Path, default=Path("~/.gemini/antigravity-cli"),
                        help="Antigravity CLI 数据目录，默认 ~/.gemini/antigravity-cli")
    parser.add_argument("--dsh-home", type=Path, default=Path(os.environ.get("DSH_HOME") or "~/.dsh"),
                        help="DeepSeek Harness 数据目录，默认使用 DSH_HOME 或 ~/.dsh")
    parser.add_argument("--only", choices=TOOL_NAMES)
    parser.add_argument("--dry-run", action="store_true", help="解析、提取并统计，但不创建文件")
    parser.add_argument("--max-file-mib", type=int, default=50, help="单个 Markdown 文件上限，默认 50 MiB")
    parser.add_argument("--verbose", action="store_true", help="显示相对路径和消息数量，不显示聊天正文")
    args = parser.parse_args(argv)
    label_part = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
    if not re.fullmatch(rf"{label_part}(?:@{label_part})?", args.user):
        parser.error("--user 需要单个标签或 用户名@主机名，各部分可使用字母、数字、下划线、点和连字符")
    if args.max_file_mib < 1:
        parser.error("--max-file-mib 必须大于 0")
    output = args.output.expanduser().absolute() / args.user
    homes = {"codex": args.codex_home, "cc": args.claude_home,
             "antigravity": args.antigravity_home, "dsh": args.dsh_home}
    roots = {tool: home.expanduser().absolute() for tool, home in homes.items()}
    try:
        check_destination(output)
    except ValueError as error:
        parser.error(str(error))
    resolved_output = output.resolve()
    selected = (args.only,) if args.only else roots
    for tool, root in roots.items():
        resolved_root = root.resolve()
        if tool in selected and (root.is_symlink() or "life" in resolved_root.parts or "life" in resolved_output.parts):
            parser.error("不访问符号链接源目录或 life 目录")
        if resolved_output.is_relative_to(resolved_root):
            parser.error("备份目录不能放在源目录中")
    print(f"{'预览' if args.dry_run else '备份'}目标：{output}", flush=True)
    errors = 0
    for tool in selected:
        root = roots[tool]
        files = changed = saved_size = messages = skipped = 0
        if not root.is_dir():
            print(f"{tool}: 源目录不存在，跳过：{root}")
            continue
        try:
            for source in candidates(root, tool):
                relative = source.relative_to(root)
                relative_md = markdown_path(relative, tool)
                try:
                    result = export_file(source, output / tool / relative_md, tool=tool,
                                         dry_run=args.dry_run, max_bytes=args.max_file_mib * 1024**2)
                    transcript = result.transcript
                    if transcript.bad_lines:
                        print(f"  提示：{tool}/{relative} 跳过 {transcript.bad_lines} 行损坏 JSON")
                    if transcript.partial_tail:
                        print(f"  提示：{tool}/{relative} 末行尚未写完，下次运行会重试")
                    if transcript.skipped_reason:
                        skipped += 1
                        if args.verbose:
                            print(f"  跳过 {tool}/{relative}：{transcript.skipped_reason}")
                        continue
                    files += 1
                    changed += result.changed
                    saved_size += result.output_bytes
                    messages += len(transcript.messages)
                    if args.verbose:
                        print(f"  {'更新' if result.changed else '相同'} {tool}/{relative_md}：{len(transcript.messages)} 条消息")
                except (OSError, ValueError, RecursionError) as error:
                    errors += 1
                    print(f"  错误：{tool}/{relative}: {error}", file=sys.stderr)
        except OSError as error:
            errors += 1
            print(f"  错误：遍历 {root}: {error}", file=sys.stderr)
        print(f"{tool}: {files} 个会话，{messages} 条消息，{saved_size / 1024**2:.2f} MiB，"
              f"{changed} 个{'待更新' if args.dry_run else '已更新'}，跳过 {skipped} 个子代理或空会话", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
