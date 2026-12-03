#!/usr/bin/env bash
# 用 XeLaTeX 编译指定的 .tex 文件，PDF 输出到该文件所在目录。
# 用法：build_mtg.sh <文件.tex>
# 示例（在仓库根目录调用）：
#   ./latex/build_mtg.sh ./reports/meeting.tex
# 示例（从任意目录调用，传入绝对路径或相对于当前目录的路径）：
#   /home/cone/codes/Draft/latex/build_mtg.sh /path/to/meeting.tex
#   /home/cone/codes/Draft/latex/build_mtg.sh "./会议记录/本周汇报.tex"
# 查看帮助：./latex/build_mtg.sh --help
# 需要 PATH 中有 xelatex；必须明确指定要编译的文件。
# 编译两次以解析交叉引用和目录；成功后清理常见中间文件，失败时保留日志。
set -euo pipefail

usage() {
    printf '用法：%s [--] <文件.tex>\n' "${0##*/}"
    printf '支持绝对路径、相对于调用目录的路径，以及带空格或中文的路径。\n'
    printf 'PDF 输出到 .tex 所在目录；使用 -h 或 --help 查看帮助。\n'
}

die() {
    printf '错误：%s\n' "$*" >&2
    exit 1
}

if [[ $# -eq 1 && ( $1 == -h || $1 == --help ) ]]; then
    usage
    exit 0
fi

if [[ ${1:-} == -- ]]; then
    shift
fi

if [[ $# -ne 1 ]]; then
    usage >&2
    exit 2
fi

tex_path=$1
[[ -f "$tex_path" ]] || die "文件不存在或不是普通文件：$tex_path"
[[ -r "$tex_path" ]] || die "文件不可读：$tex_path"
case "$tex_path" in
    *.[tT][eE][xX]) ;;
    *) die "请输入扩展名为 .tex 的文件：$tex_path" ;;
esac
command -v xelatex >/dev/null 2>&1 || die '未找到 xelatex，请安装 XeLaTeX 并将其加入 PATH。'

# 在切换目录前解析输入路径，避免路径被误认为相对于脚本目录。
# 加上 ./ 可避免以连字符开头的文件名被当作命令选项。
[[ "$tex_path" == /* ]] || tex_path="./$tex_path"
tex_name=${tex_path##*/}
tex_dir=$(CDPATH= cd -- "${tex_path%/*}" && pwd -P) || die "无法访问文件所在目录：$tex_path"
base=${tex_name%.*}
[[ -w "$tex_dir" ]] || die "文件所在目录不可写：$tex_dir"

# 在源文件目录编译，使 \input、图片等相对路径也能正确解析。
cd -- "$tex_dir"
for pass in 1 2; do
    printf '正在编译（%s/2）：%s/%s\n' "$pass" "$tex_dir" "$tex_name"
    if xelatex -interaction=nonstopmode -halt-on-error -file-line-error \
        -output-directory=. -jobname="$base" "./$tex_name" </dev/null; then
        :
    else
        status=$?
        printf '错误：第 %s 次编译失败（退出码 %s），中间文件已保留。\n' "$pass" "$status" >&2
        printf '若已生成日志，请查看：%s/%s.log\n' "$tex_dir" "$base" >&2
        exit "$status"
    fi
done

[[ -s "$base.pdf" ]] || die "编译未生成非空 PDF：$tex_dir/$base.pdf"

# 仅在成功后清理常见中间文件，保留可能需要复用的参考文献文件。
rm -f -- "$base".{aux,log,out,toc,lof,lot}

printf '完成：%s/%s.pdf\n' "$tex_dir" "$base"
