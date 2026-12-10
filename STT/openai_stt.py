#!/usr/bin/env python3
"""使用 OpenAI Audio Transcriptions 接口进行语音转文字（纯 Python 标准库，无本地音频处理）。

用法：
    export OPENAI_API_KEY="sk-..."
    python stt/openai_stt.py --in audio.m4a --out transcript.txt
    python stt/openai_stt.py --in audio.mp3 --out -   # 输出到标准输出
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

# ==================== 配置参数区域 ====================

# API 基础地址（官方 OpenAI 或兼容 OpenAI 接口的中转地址）
API_BASE_URL = "https://api.openai.com/v1"

# 存放 API Key 的环境变量名
API_KEY_ENV = "OPENAI_API_KEY"

# 转写模型：
#   - "gpt-4o-transcribe"          高精度，推荐（仅支持 json / text）
#   - "gpt-4o-mini-transcribe"     更快更便宜（仅支持 json / text）
#   - "gpt-4o-transcribe-diarize"  支持说话人区分（支持 diarized_json）
#   - "whisper-1"                  经典 Whisper（支持 json / text / srt / vtt / verbose_json）
MODEL = "gpt-4o-transcribe"

# 音频语言（ISO-639-1 代码，如 "zh" / "en" / "ja"；设为 None 表示自动识别）
LANGUAGE: str | None = None

# 提示词（可用于引导简体中文、标点、专有名词等；不需要则设为 None）
# 示例："以下是普通话录音转写，请使用简体中文并加上标点符号。"
PROMPT: str | None = None

# 返回格式："json" | "text" | "srt" | "vtt" | "verbose_json" | "diarized_json"
# 说明：
#   - "json"：兼容性最好，脚本会自动提取其中的 text 字段写入 --out
#   - "text" / "srt" / "vtt"：直接将接口返回的文本写入 --out
#   - "verbose_json" / "diarized_json"：--out 后缀为 .json 时写入格式化 JSON，否则输出带时间戳的文本
RESPONSE_FORMAT = "json"

# 采样温度（0.0 ~ 1.0，0.0 最稳定；设为 None 使用接口默认值）
TEMPERATURE: float | None = 0.0

# 服务端切分策略（如 "auto"；部分模型支持，不需要则设为 None）
CHUNKING_STRATEGY: str | None = None

# 单文件大小检查上限（MB）。OpenAI 官方接口限制为 25MB；设为 None 可关闭检查
MAX_FILE_SIZE_MB: float | None = 25

# 请求超时（秒）与遇到限流/服务端异常时的最大重试次数
TIMEOUT_SECONDS = 600
MAX_RETRIES = 4

# 额外表单字段（如需透传其他接口参数可填在这里，例如 {"timestamp_granularities[]": ["segment"]}）
EXTRA_FORM_FIELDS: dict[str, str | list[str]] = {}

# ======================================================

MIME_TYPES = {
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".mp4": "audio/mp4",
    ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".oga": "audio/ogg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
}

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def guess_mime_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    mime, _ = mimetypes.guess_type(path.name)
    return mime or "application/octet-stream"


def safe_upload_filename(path: Path) -> str:
    """保留扩展名，避免非 ASCII 或特殊字符导致 multipart header 异常。"""
    name = path.name.replace('"', "").replace("\r", "").replace("\n", "")
    if name.isascii() and name:
        return name
    suffix = path.suffix.lower()
    if suffix and suffix.isascii():
        return f"audio{suffix}"
    return "audio.bin"


def build_multipart(
    fields: dict[str, str | list[str]],
    file_field: str,
    file_path: Path,
) -> tuple[bytes, str]:
    boundary = f"----OpenAISTT{uuid.uuid4().hex}"
    parts: list[bytes] = []

    for key, value in fields.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                    f"{item}\r\n"
                ).encode("utf-8")
            )

    upload_name = safe_upload_filename(file_path)
    mime = guess_mime_type(file_path)
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{upload_name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(file_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def parse_retry_after(raw: str | None, attempt: int) -> float:
    if raw:
        try:
            wait = float(raw)
            if wait >= 0:
                return wait
        except ValueError:
            pass
    return float(2 ** (attempt + 1))


def http_post(url: str, headers: dict[str, str], body: bytes) -> str:
    for attempt in range(MAX_RETRIES + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            if e.code in RETRYABLE_STATUS_CODES and attempt < MAX_RETRIES:
                wait = parse_retry_after(e.headers.get("retry-after"), attempt)
                print(
                    f"HTTP {e.code}，{wait:.1f}s 后重试（{attempt + 1}/{MAX_RETRIES}）：{err_body[:160]}",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue
            raise SystemExit(f"接口请求失败（HTTP {e.code}）：{err_body[:500]}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < MAX_RETRIES:
                wait = float(2 ** (attempt + 1))
                print(
                    f"网络错误，{wait:.1f}s 后重试（{attempt + 1}/{MAX_RETRIES}）：{e}",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue
            raise SystemExit(f"网络错误：{e}")
    raise SystemExit("接口请求失败：已超过最大重试次数")


def fmt_ts(sec: float) -> str:
    minutes, seconds = divmod(max(sec, 0.0), 60.0)
    return f"{int(minutes):02d}:{seconds:05.2f}"


def format_segments(segments: list[dict]) -> str:
    lines: list[str] = []
    for seg in segments:
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        prefix_parts: list[str] = []
        start = seg.get("start")
        end = seg.get("end")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)):
            prefix_parts.append(f"[{fmt_ts(start)} - {fmt_ts(end)}]")
        speaker = seg.get("speaker")
        if speaker:
            prefix_parts.append(f"{speaker}:")
        prefix = " ".join(prefix_parts)
        lines.append(f"{prefix} {text}" if prefix else text)
    return "\n".join(lines)


def extract_output(raw_response: str, output_path: str) -> str:
    if RESPONSE_FORMAT in {"text", "srt", "vtt"}:
        return raw_response.strip()

    try:
        data = json.loads(raw_response)
    except json.JSONDecodeError:
        return raw_response.strip()

    if isinstance(data, str):
        return data.strip()

    if not isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False, indent=2)

    if RESPONSE_FORMAT in {"verbose_json", "diarized_json"}:
        if output_path != "-" and Path(output_path).suffix.lower() == ".json":
            return json.dumps(data, ensure_ascii=False, indent=2)
        segments = data.get("segments")
        if isinstance(segments, list) and segments:
            formatted = format_segments(segments)
            if formatted:
                return formatted

    text = data.get("text")
    if isinstance(text, str):
        return text.strip()
    return json.dumps(data, ensure_ascii=False, indent=2)


def transcribe(audio_path: Path, api_key: str, output_target: str) -> str:
    fields: dict[str, str | list[str]] = {
        "model": MODEL,
        "response_format": RESPONSE_FORMAT,
    }
    if LANGUAGE:
        fields["language"] = LANGUAGE
    if PROMPT:
        fields["prompt"] = PROMPT
    if TEMPERATURE is not None:
        fields["temperature"] = str(TEMPERATURE)
    if CHUNKING_STRATEGY:
        fields["chunking_strategy"] = CHUNKING_STRATEGY
    fields.update(EXTRA_FORM_FIELDS)

    body, content_type = build_multipart(fields, "file", audio_path)
    url = f"{API_BASE_URL.rstrip('/')}/audio/transcriptions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": content_type,
    }
    raw = http_post(url, headers, body)
    return extract_output(raw, output_target)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="调用 OpenAI Audio Transcriptions 接口将音频转写为文本。"
    )
    parser.add_argument(
        "--in",
        dest="input_path",
        required=True,
        type=Path,
        help="输入音频文件路径",
    )
    parser.add_argument(
        "--out",
        dest="output_path",
        required=True,
        help="输出文本文件路径（传 '-' 表示输出到标准输出）",
    )
    args = parser.parse_args()

    audio_path: Path = args.input_path
    if not audio_path.is_file():
        raise SystemExit(f"找不到音频文件：{audio_path}")

    size_bytes = audio_path.stat().st_size
    if size_bytes == 0:
        raise SystemExit(f"音频文件为空：{audio_path}")

    size_mb = size_bytes / (1024 * 1024)
    if MAX_FILE_SIZE_MB is not None and size_mb > MAX_FILE_SIZE_MB:
        raise SystemExit(
            f"音频文件过大：{size_mb:.2f} MB（当前上限 {MAX_FILE_SIZE_MB} MB）。"
            "OpenAI 单次上传上限为 25 MB，长音频需先切分或改用 stt/online_transcribe.py。"
        )

    api_key = os.environ.get(API_KEY_ENV, "").strip()
    if not api_key:
        raise SystemExit(f"未检测到环境变量 {API_KEY_ENV}，请先设置：export {API_KEY_ENV}=你的APIKey")

    print(
        f"正在上传 {audio_path.name}（{size_mb:.2f} MB）-> {MODEL} ...",
        file=sys.stderr,
    )
    t0 = time.time()
    result = transcribe(audio_path, api_key, args.output_path)
    content = f"{result}\n" if result else ""

    if args.output_path == "-":
        sys.stdout.write(content)
    else:
        out_path = Path(args.output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        print(f"转写完成（用时 {time.time() - t0:.1f}s）-> {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
