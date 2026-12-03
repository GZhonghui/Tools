#!/usr/bin/env bash
# 配置：运行前按需修改源、目标路径，并自行清空目标目录。
readonly remote_source='dbx:work/NetEaseMusic_TODO'
readonly remote_destination='dbx:work/NetEaseMusic_DONE'

# 下载 NetEaseMusic_TODO，转换本地 NCM，再复制到 NetEaseMusic_DONE。
# 远端只调用 rclone copy；临时目录始终保留，由用户手动清理。
set -euo pipefail

usage() {
    cat <<EOF
用法：./netease-music-convert.sh

需要 Bash 4.4+、rclone、ncmdump-go，以及 GNU find/sort 等常用工具。
请预先配置好以下路径对应的 rclone 远端。

流程：下载 TODO 全部文件（含子目录）→ 按扩展名报告清单和数量
      → 转换 NCM → 检查每个转换结果 → 删除本地 NCM → 核对总数
      → 复制全部剩余文件到 DONE。

源：$remote_source
目标：$remote_destination
请在运行前自行清空目标目录；脚本仅提醒，不检查或清空远端。
远端不删除文件；目标已有同名但内容不同的文件会报错，不覆盖。

临时目录建在 \${TMPDIR:-/tmp} 下；可用 TMPDIR=/有足够空间的目录 指定。
无论成功或失败，临时目录和报告都会保留，请检查后自行删除。
格式按扩展名统计（忽略大小写），不探测实际编码。
EOF
}

log() {
    printf '[%(%F %T)T] %s\n' -1 "$*" >&2
}

die() {
    log "[失败] $*"
    exit 1
}

# 日志写到 stderr，避免混入命令输出或文件清单。
run() {
    local command status
    printf -v command '%q ' "$@"
    log "执行命令：${command% }"
    if "$@"; then
        log '[成功] 命令完成（退出码 0）'
    else
        status=$?
        log "[失败] 命令失败（退出码 $status）：${command% }"
        return "$status"
    fi
}

if (( $# > 0 )); then
    case "$1" in
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
fi

log "[准备] 源目录：$remote_source"
log "[准备] 目标目录：$remote_destination"
log "[提醒] 请在运行前自行清空目标目录：$remote_destination"
log '[提醒] 脚本将继续执行，不检查或清空远端目录。'

if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
    die '需要 Bash 4.4 或更新版本。'
fi
for tool in rclone ncmdump-go find sort mktemp mkdir tee rm; do
    command -v "$tool" >/dev/null 2>&1 || die "找不到必需命令：$tool"
done
log '[成功] 所需命令均可用。'

work_dir=''
current_step='准备临时目录'

on_exit() {
    local status=$?
    if (( status != 0 )); then
        log "[失败] 任务在「$current_step」中止（退出码 $status），请检查上方错误。"
    fi
    if [[ -n "$work_dir" ]]; then
        printf '\n临时目录已保留：%s\n' "$work_dir" >&2
        printf '文件在 source/，清单和转换日志在其外层；请检查后记得自行删除此临时目录。\n' >&2
    fi
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

log "[开始] $current_step"
work_dir=$(run mktemp -d -- "${TMPDIR:-/tmp}/netease-music.XXXXXXXX")
work_dir=$(cd -- "$work_dir" && pwd -P)
readonly source_dir="$work_dir/source"
run mkdir -- "$source_dir"
printf '临时目录：%s\n请在任务结束并检查结果后自行删除。\n' "$work_dir"

# 清单使用 NUL 分隔，正确处理空格、中文、换行和通配符文件名。
# 清单/报告位于 source/ 外，不参与文件数量统计或上传。
snapshot() {
    local command status
    printf -v command 'find %q -type f -print0 | LC_ALL=C sort -z > %q' "$source_dir" "$1"
    log "执行命令：$command"
    if find "$source_dir" -type f -print0 | LC_ALL=C sort -z > "$1"; then
        log "[成功] 文件清单已写入：$1"
    else
        status=$?
        log "[失败] 生成文件清单失败（退出码 $status）"
        return "$status"
    fi
}

file_extension() {
    local name=${1##*/}
    if [[ "$name" == *.* && -n "${name##*.}" ]]; then
        extension=${name##*.}
        extension=${extension,,}
    else
        extension='(无扩展名)'
    fi
}

report_formats() {
    local title=$1 manifest=$2 file extension quoted
    local -a files=() formats=()
    local -A counts=() listings=()
    mapfile -d '' -t files < "$manifest"
    printf '\n%s\n文件总数：%d（递归统计，按扩展名分类）\n' "$title" "${#files[@]}"
    for file in "${files[@]}"; do
        file_extension "$file"
        counts["$extension"]=$(( ${counts["$extension"]:-0} + 1 ))
        printf -v quoted '%q' "${file#"$source_dir/"}"
        listings["$extension"]+="  $quoted"$'\n'
    done
    if (( ${#files[@]} == 0 )); then
        printf '（空目录）\n'
        return
    fi
    mapfile -d '' -t formats < <(printf '%s\0' "${!counts[@]}" | LC_ALL=C sort -z)
    for extension in "${formats[@]}"; do
        printf '\n%s：%d 个\n%s' "$extension" "${counts["$extension"]}" "${listings["$extension"]}"
    done
}

current_step='[1/4] 下载文件并统计格式'
log "[开始] $current_step"
if ! run rclone copy "$remote_source" "$source_dir" --progress; then
    die '下载失败；未开始转换或上传。'
fi

snapshot "$work_dir/before.files0"
mapfile -d '' -t before_files < "$work_dir/before.files0"
readonly before_count=${#before_files[@]}
report_formats '下载后的格式清单' "$work_dir/before.files0" | tee "$work_dir/before-formats.txt"
log "[成功] 格式报告已写入：$work_dir/before-formats.txt"

declare -a ncm_files=()
declare -A original_files=()
for file in "${before_files[@]}"; do
    original_files["$file"]=1
    file_extension "$file"
    if [[ "$extension" == ncm ]]; then
        ncm_files+=("$file")
    fi
done
readonly ncm_count=${#ncm_files[@]}
printf '\n原始总数：%d；NCM：%d；其他文件：%d。\n' "$before_count" "$ncm_count" "$((before_count - ncm_count))"
log "[成功] $current_step 完成。"

if (( before_count == 0 )); then
    log '[成功] 源目录为空，任务结束，无需转换或上传。'
    exit 0
fi

current_step='[2/4] 转换 NCM'
log "[开始] $current_step"
if (( ncm_count > 0 )); then
    # -d 默认只处理一层目录，--recursive 确保覆盖所有下载的子目录。
    if ! run ncmdump-go -d "$source_dir" --recursive 2>&1 | tee "$work_dir/ncmdump.log"; then
        die 'ncmdump-go 执行失败；保留本地 NCM，不上传。'
    fi
    log "[成功] 转换命令已完成，下一步检查输出；日志：$work_dir/ncmdump.log"
else
    log '[跳过] 没有 NCM，跳过转换。'
fi
log "[成功] $current_step 完成。"

current_step='[3/4] 检查转换结果并删除本地 NCM'
log "[开始] $current_step"
snapshot "$work_dir/converted.files0"
mapfile -d '' -t converted_files < "$work_dir/converted.files0"
expected_count=$((before_count + ncm_count))
if (( ${#converted_files[@]} != expected_count )); then
    die "转换后、删除前应有 $expected_count 个文件，实际为 ${#converted_files[@]}；可能漏转、覆盖同名文件或生成额外文件。保留 NCM，不上传。"
fi
log "[成功] 删除前数量检查：原始 $before_count + NCM $ncm_count = 当前 ${#converted_files[@]}。"
# 逐个检查同名、非空的新增 MP3/FLAC；已有文件不算本次转换结果。
for file in "${ncm_files[@]}"; do
    matches=0
    for format in mp3 flac; do
        output="${file%.*}.$format"
        if [[ -f "$output" && ! -L "$output" && -z "${original_files["$output"]:-}" ]]; then
            [[ -s "$output" ]] || die "转换结果为空：$output；保留 NCM，不上传。"
            matches=$((matches + 1))
            matched_output=$output
        fi
    done
    (( matches == 1 )) || die "NCM 未对应到唯一的新增 MP3/FLAC：$file；保留 NCM，不上传。"
    log "[成功] 输出检查：$file -> $matched_output（新增文件，大小非 0）"
done

# 只删除本次下载清单里的本地 NCM，绝不对远端执行删除命令。
log "[开始] 删除本地 NCM，共 $ncm_count 个。"
for file in "${ncm_files[@]}"; do
    run rm -- "$file"
done
log "[成功] 已删除本地 NCM $ncm_count 个。"

snapshot "$work_dir/after.files0"
mapfile -d '' -t after_files < "$work_dir/after.files0"
after_count=${#after_files[@]}
(( after_count == before_count )) || die "删除 NCM 后数量不一致：原始 $before_count，最终 $after_count；不上传。"
for file in "${after_files[@]}"; do
    file_extension "$file"
    [[ "$extension" != ncm ]] || die "仍有 NCM：$file；不上传。"
done
log "[成功] 数量检查通过：原始 $before_count = 最终 $after_count；没有残留 NCM。"
report_formats '转换并删除本地 NCM 后的格式清单' "$work_dir/after.files0" | tee "$work_dir/after-formats.txt"
log "[成功] 格式报告已写入：$work_dir/after-formats.txt"
log "[成功] $current_step 完成。"

current_step='[4/4] 上传文件'
log "[开始] $current_step：共 $after_count 个文件，目标 $remote_destination"
# copy 不删除目标多余文件；immutable 防止同名不同内容覆盖远端原文件。
# checksum 使重复运行时相同内容不会因转换时间不同而被判为冲突。
# 文档：https://rclone.org/commands/rclone_copy/
if ! run rclone copy "$source_dir" "$remote_destination" --progress --checksum --immutable; then
    die '上传失败（可能有同名文件冲突）；保留本地结果，远端可能已上传部分文件。'
fi
log "[成功] $current_step 完成。"

log "[成功] 全部完成：处理 $ncm_count 个 NCM，共 $after_count 个文件已上传。"
