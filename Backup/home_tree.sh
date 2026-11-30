#!/usr/bin/env bash
export TZ='Asia/Tokyo'  # 报告文件名使用的时区，默认是日本时间。

set -euo pipefail

if ! command -v tree >/dev/null; then
    printf '缺少 tree 命令，可在 Ubuntu/Debian 上运行 sudo apt install tree 安装。\n' >&2
    exit 127
fi

user_name=$(id -un)
machine=$(hostname)
timestamp=$(date '+%s_%Z_%Y%m%d_%H%M%S' | tr '[:upper:]' '[:lower:]')
report="./${user_name}@${machine}_${timestamp}.txt"

# 先写临时文件，在家目录中运行时也能从清单中排除这次生成的文件。
temp_report=$(mktemp ./.home-tree.XXXXXXXXXX)
trap 'rm -f -- "$temp_report"' EXIT

# UTF-8 BOM 方便编辑器识别中文文件名。每级目录的四个 ASCII 绘图字符用两个空格表示。
printf '\xEF\xBB\xBF' > "$temp_report"
report_status=0
LC_ALL=C.UTF-8 tree -ans --charset=ASCII --noreport -I "${temp_report#./}" -- "$HOME" |
    LC_ALL=C awk '{
        match($0, /^[ |`-]*/)
        printf "%*s%s\n", RLENGTH / 2, "", substr($0, RLENGTH + 1)
    }' >> "$temp_report" || report_status=$?

# 同一秒运行多次时保留先生成的报告。
if ! mv -nT -- "$temp_report" "$report" || [[ -e "$temp_report" ]]; then
    printf '无法保存报告 %s，请检查是否已有同名文件。\n' "$report" >&2
    exit 1
fi

printf '已写入 %s\n' "$report"
if (( report_status != 0 )); then
    printf '生成清单的退出码为 %d，清单可能不完整。\n' "$report_status" >&2
fi
exit "$report_status"
