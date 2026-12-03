#!/usr/bin/env bash
# 用法：./m3u8-download.sh INPUT.m3u8
# 前提：该 m3u8 能直接拖进播放器播放（认证信息已在文件里）。
# 用 ffmpeg 按顺序下载所有分片，不转码，合并为同目录下的同名 .mp4。
set -euo pipefail

if (( $# != 1 )); then
  echo "用法：$0 INPUT.m3u8" >&2
  exit 2
fi

input=$1
if [[ ! -f "$input" ]]; then
  echo "找不到文件：$input" >&2
  exit 1
fi

if ! command -v ffmpeg >/dev/null; then
  echo "找不到 ffmpeg，请先安装" >&2
  exit 1
fi

name=$(basename -- "$input")
output="$(dirname -- "$input")/${name%.*}.mp4"

if [[ -e "$output" ]]; then
  echo "输出文件已存在，不覆盖：$output" >&2
  exit 1
fi

log=$(mktemp)
trap 'rm -f "$log"' EXIT

# -protocol_whitelist：本地 m3u8 引用网络分片时，ffmpeg 默认不允许 http/https。
ffmpeg -hide_banner -n \
  -protocol_whitelist file,http,https,tcp,tls,crypto \
  -i "$input" \
  -c copy \
  "$output" 2>&1 | tee "$log"

# 某个分片下载失败时，ffmpeg 只打印警告、跳过该分片，退出码仍为 0。
# 不加 -seg_max_retry：实测 ffmpeg 6.1 开了重试后失败会直接截断输出，更难发现。
if grep -q 'Failed to open segment' "$log"; then
  echo >&2
  echo "有分片下载失败，输出不完整（文件已保留）：$output" >&2
  grep 'Failed to open segment' "$log" >&2
  exit 1
fi

echo "完成：$output"
