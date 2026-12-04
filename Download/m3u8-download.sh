#!/usr/bin/env bash
# 用法：./m3u8-download.sh PLAYLIST.m3u8（.m3u 也一样）
# 前提：该播放列表能直接拖进播放器播放（认证信息已在文件里）。
# 按内容判断是哪种列表（与扩展名无关）：
#   - HLS 分片列表（有 #EXT-X- 标签）：一个视频被切成很多分片。
#     用 ffmpeg 按顺序下载所有分片，不转码，合并为同目录下的同名 .mp4。
#   - 普通播放列表：每条是一个完整文件（如每集一个 .mkv）。
#     用 curl 逐个原样下载到同目录，文件名取 #EXTINF 的标题，没有则取链接里的文件名。
#     已下载完的文件跳过；中断后重跑会从 .part 断点续传。
# 兼容 macOS 自带的 bash 3.2。
set -euo pipefail

MAX_TRY=5     # 普通列表：每个文件最多尝试次数（每次都从已下载的位置续传）
DELAY=5       # 普通列表：失败后等待秒数

need() {
  if ! command -v "$1" >/dev/null; then
    echo "找不到 $1，请先安装" >&2
    exit 1
  fi
}

# 解码链接中的 %XX
urldecode() {
  printf '%b' "${1//%/\\x}"
}

# ---------- HLS：ffmpeg 下载全部分片并合并 ----------
download_hls() {
  need ffmpeg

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
}

# ---------- 普通播放列表：curl 逐个下载原文件 ----------
download_list() {
  need curl
  trap 'echo; echo "已中断，重跑即可续传" >&2; exit 130' INT TERM

  dir=$(dirname -- "$input")

  # 解析：#EXTINF 行记下标题，非 # 开头的非空行是链接
  urls=()
  names=()
  total=0
  title=""
  while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}              # Windows 换行
    line=${line#$'\xEF\xBB\xBF'}    # UTF-8 BOM
    case $line in
      '#EXTINF:'*,*)
        title=${line#*,}            # 时长和属性之后、第一个逗号后面是标题
        ;;
      '#'* | '')
        ;;
      *)
        name=$title
        if [[ -z $name ]]; then
          name=${line%%[?#]*}       # 去掉 ?query 和 #fragment
          # 先解码再取最后一段：有的服务把整条路径编码进一段（/ 写成 %2F）
          name=$(urldecode "$name")
          name=${name##*/}
        fi
        name=${name//\//_}          # 文件名里不能有 /
        [[ -n $name ]] || name="item$(( total + 1 ))"
        urls[total]=$line
        names[total]=$name
        total=$(( total + 1 ))
        title=""
        ;;
    esac
  done < "$input"

  if (( total == 0 )); then
    echo "播放列表里没有找到链接：$input" >&2
    exit 1
  fi

  failed=()
  nfail=0
  for (( i = 0; i < total; i++ )); do
    url=${urls[i]}
    out="$dir/${names[i]}"
    part="$out.part"
    echo "[$(( i + 1 ))/$total] ${names[i]}"

    if [[ -e "$out" ]]; then
      echo "  已存在，跳过"
      continue
    fi

    ok=0
    for (( n = 1; n <= MAX_TRY; n++ )); do
      # -f：HTTP 错误时失败，而不是把错误页存成视频文件
      # -C -：从 .part 现有大小续传
      if curl -fL -C - -o "$part" "$url"; then
        ok=1
        break
      else
        rc=$?
      fi
      echo "  第 $n 次失败（curl 退出码 $rc）" >&2
      if (( rc == 33 )); then
        # 服务器不支持断点续传：丢掉半截文件从头下
        echo "  服务器不支持续传，从头下载" >&2
        rm -f "$part"
      fi
      if (( n < MAX_TRY )); then
        sleep "$DELAY"
      fi
    done

    if (( ok )); then
      mv -- "$part" "$out"
    else
      failed[nfail]=${names[i]}
      nfail=$(( nfail + 1 ))
    fi
  done

  echo
  if (( nfail > 0 )); then
    echo "以下 $nfail 个文件下载失败（已下载的部分保留为 .part，重跑可续传）：" >&2
    for (( i = 0; i < nfail; i++ )); do
      echo "  ${failed[i]}" >&2
    done
    exit 1
  fi

  echo "完成：$total 个文件，保存在 $dir"
}

# ---------- 入口 ----------
if (( $# != 1 )); then
  echo "用法：$0 PLAYLIST.m3u8" >&2
  exit 2
fi

input=$1
if [[ ! -f "$input" ]]; then
  echo "找不到文件：$input" >&2
  exit 1
fi

# ffmpeg 的 HLS 识别要求有 #EXT-X-STREAM-INF / TARGETDURATION / MEDIA-SEQUENCE 之一，
# 所以凡是 ffmpeg 能当 HLS 读的列表都有 #EXT-X- 标签；没有的就是普通播放列表。
if grep -q '^#EXT-X-' "$input"; then
  download_hls
else
  download_list
fi
