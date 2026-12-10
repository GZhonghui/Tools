#!/usr/bin/env python3
"""在线转写：把本地录音发到云端 STT 服务，输出文本。只用 Python 标准库 + 系统 ffmpeg。

支持的服务（--provider）：
    groq    Groq 托管的 Whisper（默认 whisper-large-v3）。免费注册即可拿 key，不用绑卡。
            key 环境变量：GROQ_API_KEY     申请：https://console.groq.com/keys
    openai  OpenAI（默认 gpt-4o-transcribe）。需要充值过的账号。
            key 环境变量：OPENAI_API_KEY   申请：https://platform.openai.com/api-keys
    qwen    阿里云百炼 Qwen3-ASR-Flash（国际站/新加坡区）。中文效果最好。
            key 环境变量：DASHSCOPE_API_KEY  申请：https://modelstudio.console.alibabacloud.com/
            如果用的是中国大陆站，设置 QWEN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1

处理流程：ffmpeg 转成 16kHz 单声道 mp3（48kbps，体积约为原来 1/4）→ 超过单次上限时
按静音点切段 → 逐段上传 → 拼成带时间戳的 txt。

用法：
    export GROQ_API_KEY=gsk_xxx
    python online_transcribe.py --lang zh ../bin_files/*.aac
    python online_transcribe.py --provider qwen --lang zh --out-dir transcripts/qwen ../bin_files/*.aac
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

PROVIDERS = {
    # 单段最长秒数：groq 免费层单文件 25MB；qwen3-asr-flash 单次最长 5 分钟、base64 后 10MB
    "groq": dict(env="GROQ_API_KEY", model="whisper-large-v3", max_chunk=1200,
                 url="https://api.groq.com/openai/v1/audio/transcriptions"),
    "openai": dict(env="OPENAI_API_KEY", model="gpt-4o-transcribe", max_chunk=1200,
                   url="https://api.openai.com/v1/audio/transcriptions"),
    "qwen": dict(env="DASHSCOPE_API_KEY", model="qwen3-asr-flash", max_chunk=280,
                 url=os.environ.get("QWEN_BASE_URL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")
                 + "/chat/completions"),
}

# Whisper 系模型对中文常输出繁体或不加标点，给一个简体带标点的提示能明显改善
ZH_PROMPT = "以下是普通话的录音转写，使用简体中文，带标点符号。"


# ---------------- 音频处理 ----------------

def duration_of(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)],
                         capture_output=True, text=True).stdout.strip()
    return float(out)


def silence_midpoints(path: Path) -> list[float]:
    """用 ffmpeg silencedetect 找静音段，返回每段静音的中点（秒）。"""
    err = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-af",
                          "silencedetect=noise=-35dB:d=0.4", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", err)]
    return [(s + e) / 2 for s, e in zip(starts, ends)]


def plan_chunks(total: float, max_len: float, silences: list[float]) -> list[tuple[float, float]]:
    """把 [0, total] 切成不超过 max_len 的段，切点尽量落在静音处。"""
    chunks, start = [], 0.0
    while total - start > max_len:
        limit = start + max_len
        # 在 [limit-60s, limit] 范围内找最靠后的静音点，找不到就硬切
        cands = [s for s in silences if limit - 60 <= s <= limit and s > start + 1]
        cut = max(cands) if cands else limit
        chunks.append((start, cut))
        start = cut
    chunks.append((start, total))
    return chunks


def encode_chunk(src: Path, start: float, end: float, dst: Path) -> None:
    # -v fatal：iPhone 录的 aac 末帧常被截断，ffmpeg 会刷无害的 error，这里静音
    subprocess.run(["ffmpeg", "-v", "fatal", "-nostdin", "-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}",
                    "-i", str(src), "-ac", "1", "-ar", "16000", "-b:a", "48k", str(dst)], check=True)


# ---------------- HTTP ----------------

def http_post(url: str, headers: dict, body: bytes, retries: int = 4) -> dict:
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:500]
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = float(e.headers.get("retry-after") or 2 ** (attempt + 2))
                print(f"  HTTP {e.code}，{wait:.0f}s 后重试：{msg[:120]}", file=sys.stderr)
                time.sleep(wait)
                continue
            raise SystemExit(f"HTTP {e.code}: {msg}")
        except urllib.error.URLError as e:
            if attempt < retries:
                time.sleep(2 ** (attempt + 2))
                continue
            raise SystemExit(f"网络错误：{e}")


def multipart(fields: dict, file_field: str, file_path: Path, mime: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
                 f'filename="{file_path.name}"\r\nContent-Type: {mime}\r\n\r\n'.encode())
    parts.append(file_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


# ---------------- 各家服务 ----------------

def call_openai_compatible(cfg, key, model, audio: Path, lang, prompt, provider) -> list[tuple[float, float, str]]:
    """Groq / OpenAI 共用 /audio/transcriptions 接口。返回 [(start, end, text), ...]（相对本段）。"""
    fields = {"model": model, "temperature": "0"}
    # gpt-4o-*-transcribe 只支持 json/text；whisper 支持 verbose_json（带分句时间戳）
    fields["response_format"] = "verbose_json" if "whisper" in model else "json"
    if lang:
        fields["language"] = lang
    if prompt:
        fields["prompt"] = prompt
    body, ctype = multipart(fields, "file", audio, "audio/mpeg")
    res = http_post(cfg["url"], {"Authorization": f"Bearer {key}", "Content-Type": ctype}, body)
    segs = res.get("segments")
    if segs:
        return [(s["start"], s["end"], s["text"].strip()) for s in segs if s.get("text", "").strip()]
    return [(0.0, -1.0, res.get("text", "").strip())]


def call_qwen(cfg, key, model, audio: Path, lang, prompt, provider) -> list[tuple[float, float, str]]:
    data_uri = "data:audio/mpeg;base64," + base64.b64encode(audio.read_bytes()).decode()
    asr_options = {"enable_itn": True}
    if lang:
        asr_options["language"] = lang
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": data_uri}}]}],
        "stream": False,
        "asr_options": asr_options,
    }
    res = http_post(cfg["url"], {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json.dumps(payload).encode("utf-8"))
    text = res["choices"][0]["message"]["content"]
    if isinstance(text, list):  # 兼容 content 为分段列表的返回
        text = "".join(c.get("text", "") for c in text)
    return [(0.0, -1.0, text.strip())]


CALLERS = {"groq": call_openai_compatible, "openai": call_openai_compatible, "qwen": call_qwen}


# ---------------- 主流程 ----------------

def fmt_ts(sec: float) -> str:
    m, s = divmod(max(sec, 0.0), 60)
    return f"{int(m):02d}:{s:05.2f}"


def transcribe_file(path: Path, args, cfg, key) -> list[str]:
    total = duration_of(path)
    max_len = args.max_chunk or cfg["max_chunk"]
    chunks = plan_chunks(total, max_len, silence_midpoints(path) if total > max_len else [])
    lines = []
    with tempfile.TemporaryDirectory() as td:
        for i, (st, en) in enumerate(chunks):
            piece = Path(td) / f"chunk{i:03d}.mp3"
            encode_chunk(path, st, en, piece)
            print(f"  段 {i + 1}/{len(chunks)} [{fmt_ts(st)} - {fmt_ts(en)}] "
                  f"{piece.stat().st_size / 1e6:.2f}MB 上传中…", file=sys.stderr)
            for s, e, text in CALLERS[args.provider](cfg, key, args.model or cfg["model"], piece,
                                                      args.lang, args.prompt, args.provider):
                e_abs = en if e < 0 else st + e
                lines.append(f"[{fmt_ts(st + s)} - {fmt_ts(e_abs)}] {text}")
    return lines


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("audio", nargs="+", type=Path)
    ap.add_argument("--provider", choices=PROVIDERS, default="groq")
    ap.add_argument("--model", default=None, help="覆盖默认模型，如 whisper-large-v3-turbo / gpt-4o-mini-transcribe")
    ap.add_argument("--lang", default=None, help="语言代码，如 zh / ja / en；不填则自动识别")
    ap.add_argument("--prompt", default=None, help="提示词（仅 groq/openai）。--lang zh 时默认用简体+标点提示")
    ap.add_argument("--max-chunk", type=float, default=None, help="单段最长秒数，默认按服务限制")
    ap.add_argument("--out-dir", type=Path, default=None, help="输出目录，默认与音频同目录")
    args = ap.parse_args()

    cfg = PROVIDERS[args.provider]
    key = os.environ.get(cfg["env"])
    if not key:
        raise SystemExit(f"没有找到环境变量 {cfg['env']}，先 export {cfg['env']}=你的key")
    if args.prompt is None and args.lang == "zh" and args.provider != "qwen":
        args.prompt = ZH_PROMPT

    for path in args.audio:
        print(f"{path.name}（{args.provider} / {args.model or cfg['model']}）", file=sys.stderr)
        t0 = time.time()
        lines = transcribe_file(path, args, cfg, key)
        out_dir = args.out_dir or path.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / (path.stem + ".txt")
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"  完成，用时 {time.time() - t0:.1f}s -> {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
