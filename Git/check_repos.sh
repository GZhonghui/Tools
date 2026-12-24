#!/usr/bin/env bash
# 用途：检查一个目录下的各个 Git 仓库是否都已提交并同步到远端。
# 用法：按需修改下方配置，再运行 bash check_repos.sh；可从任意工作目录执行。
# 只检查指定目录的直接子目录，不递归。同时满足以下两项输出 Clean，否则输出具体问题：
#   1. 工作区和暂存区为空；未跟踪的文件算作未提交，被 .gitignore 忽略的文件不算。
#   2. 本地 HEAD 与远端对应分支的最新提交一致；领先、落后、分叉都算不一致。
# 对应分支取当前分支的上游；没有设置上游时，取 origin（或唯一的远端）上的同名分支。
# 远端状态通过 git ls-remote 实时查询，不依赖上次 fetch 的结果，因此需要网络。
# 全程只读：不执行 fetch、pull、push，不修改任何仓库。
# 只检查当前分支，不检查其他本地分支和 stash。
# 退出码 0：全部 Clean；1：至少一个子目录有问题；2：配置有误或缺少依赖。
# 运行环境：Linux，依赖 git、awk、timeout 和 setsid。逐个检查，规则和输出与 check_repos.py 相同。
set -uo pipefail

SCRIPT_VERSION="v0.1.0"

# ---------- 按需修改这里 ----------
# 要检查的目录，只看它的直接子目录。
ROOT_DIRECTORY="$HOME/codes"
# 每个仓库查询远端的超时时间，单位秒。
REMOTE_TIMEOUT=20

# 当前仓库的问题列表，每检查一个子目录前清空。
problems=()

# --no-optional-locks：git status 不顺带改写 index，避免影响正在使用的仓库。
repo_git() {
    git --no-optional-locks -C "$directory" "$@"
}

# 从 git 的输出中取第一个非空行，通常是真正的错误原因。
first_line() {
    awk 'NF { sub(/^[ \t]+/, ""); print; exit }' <<<"$1"
}

# 确认子目录本身就是一个带工作区的仓库。
check_repository() {
    local output
    if ! output=$(repo_git rev-parse --is-inside-work-tree --show-prefix 2>&1); then
        if [[ $output == *"not a git repository"* ]]; then
            problems+=("不是 Git 仓库")
        else
            problems+=("无法读取仓库：$(first_line "$output")")
        fi
        return 1
    fi
    if [[ $output == false* ]]; then
        problems+=("裸仓库或 .git 目录，没有工作区")
        return 1
    fi
    # 前缀非空说明 git 向上找到了外层仓库，这个子目录本身不是仓库。
    if [[ $output != true ]]; then
        problems+=("不是独立的 Git 仓库（属于上层目录的仓库）")
        return 1
    fi
}

# 检查工作区和暂存区，同时取得 head（当前提交）和 branch（当前分支）。
check_local() {
    local output line staged=0 unstaged=0 untracked=0 conflicts=0
    head="" branch=""
    if ! output=$(repo_git status --porcelain=v2 --branch --untracked-files=normal 2>&1); then
        problems+=("git status 失败：$(first_line "$output")")
        return 1
    fi

    while IFS= read -r line; do
        case $line in
            "# branch.oid (initial)" | "# branch.head (detached)") ;;
            "# branch.oid "*) head=${line#"# branch.oid "} ;;
            "# branch.head "*) branch=${line#"# branch.head "} ;;
            "1 "* | "2 "*)
                # 第 3、4 个字符分别是暂存区和工作区的状态，"." 表示没有变化。
                [[ ${line:2:1} != . ]] && ((staged++))
                [[ ${line:3:1} != . ]] && ((unstaged++))
                ;;
            "u "*) ((conflicts++)) ;;
            "? "*) ((untracked++)) ;;
        esac
    done <<<"$output"

    ((conflicts)) && problems+=("$conflicts 个文件有未解决的冲突")
    ((staged)) && problems+=("暂存区有 $staged 个文件未提交")
    ((unstaged)) && problems+=("工作区有 $unstaged 个文件已修改")
    ((untracked)) && problems+=("有 $untracked 个未跟踪的文件或目录")
    return 0
}

# 找到当前分支对应的远端 remote 和远端分支 reference。
find_remote_branch() {
    local remotes
    remote=$(repo_git config --get "branch.$branch.remote")
    reference=$(repo_git config --get "branch.$branch.merge")
    if [[ -n $remote && -n $reference ]]; then
        if [[ $remote == . ]]; then
            problems+=("分支 $branch 的上游是本地分支，没有对应的远端")
            return 1
        fi
        return 0
    fi

    mapfile -t remotes < <(repo_git remote)
    if ((${#remotes[@]} == 0)); then
        problems+=("没有配置远端")
        return 1
    elif ((${#remotes[@]} == 1)); then
        remote=${remotes[0]}
    elif printf '%s\n' "${remotes[@]}" | grep -qx origin; then
        remote=origin
    else
        problems+=("分支 $branch 没有设置上游，且有多个远端，无法确定和谁比较")
        return 1
    fi
    reference="refs/heads/$branch"
}

# 比较 HEAD 和远端分支的最新提交。
check_remote() {
    local remote reference label output status remote_commit ahead behind counts message
    if [[ -z $branch ]]; then
        problems+=("HEAD 不在任何分支上（detached），无法和远端比较")
        return
    fi
    if [[ -z $head ]]; then
        problems+=("分支 $branch 还没有任何提交")
        return
    fi
    find_remote_branch || return
    label="$remote/${reference#refs/heads/}"

    # setsid 让 ssh 没有终端可用，需要密码或确认指纹时直接失败，不会停下来等输入。
    output=$(setsid -w timeout "$REMOTE_TIMEOUT" \
        git -C "$directory" ls-remote "$remote" "$reference" 2>&1 </dev/null)
    status=$?
    if ((status == 124)); then
        problems+=("查询远端 $remote 超时（$REMOTE_TIMEOUT 秒）")
        return
    elif ((status != 0)); then
        problems+=("无法查询远端 $remote：$(first_line "$output")")
        return
    fi

    # ls-remote 按结尾匹配，可能带出其他 ref，这里要求完全相同。
    remote_commit=$(awk -F '\t' -v ref="$reference" '$2 == ref { print $1; exit }' <<<"$output")
    if [[ -z $remote_commit ]]; then
        problems+=("远端没有分支 $label，本地分支 $branch 未推送")
        return
    fi
    [[ $remote_commit == "$head" ]] && return

    # 远端提交还没有 fetch 到本地时，算不出准确的落后数量。
    if ! repo_git cat-file -e "$remote_commit^{commit}" 2>/dev/null; then
        message="$label 有本地没有的提交（尚未 fetch）"
        ahead=$(repo_git rev-list --count HEAD --not "--remotes=$remote")
        ((ahead)) && message+="，本地另有 $ahead 个提交未推送"
        problems+=("$message")
        return
    fi

    if ! counts=$(repo_git rev-list --left-right --count "HEAD...$remote_commit" 2>&1); then
        problems+=("git rev-list 失败：$(first_line "$counts")")
        return
    fi
    read -r ahead behind <<<"$counts"
    if ((ahead && behind)); then
        problems+=("与 $label 分叉：$ahead 个提交未推送，落后 $behind 个提交")
    elif ((ahead)); then
        problems+=("领先 $label：$ahead 个提交未推送")
    else
        problems+=("落后 $label $behind 个提交")
    fi
}

main() {
    local tool directories directory head branch text total clean=0
    if (($# > 0)); then
        echo "本脚本不接受命令行参数，请修改脚本顶部的配置。" >&2
        return 2
    fi
    for tool in git awk timeout setsid; do
        if ! command -v "$tool" >/dev/null; then
            echo "缺少命令：$tool" >&2
            return 2
        fi
    done
    if [[ ! -d $ROOT_DIRECTORY ]]; then
        echo "配置有误：ROOT_DIRECTORY 不是目录或不存在：$ROOT_DIRECTORY" >&2
        return 2
    fi

    # 包括隐藏目录；目录为空时得到空列表。
    shopt -s nullglob dotglob
    directories=("$ROOT_DIRECTORY"/*/)
    total=${#directories[@]}

    # 固定英文输出以便判断错误类型；放在列目录之后，不影响目录的排序。
    export LC_ALL=C GIT_TERMINAL_PROMPT=0
    # 这些变量会让 git 忽略 -C 指定的目录，转而操作别的仓库。
    unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE

    for directory in "${directories[@]}"; do
        directory=${directory%/}
        problems=()
        check_repository && check_local && check_remote
        if ((${#problems[@]} == 0)); then
            text="Clean"
            ((clean++))
        else
            text=$(printf '；%s' "${problems[@]}")
            text=${text#；}
        fi
        printf '%s: %s\n' "${directory##*/}" "$text"
    done

    printf '\n共 %d 个子目录：%d 个 Clean，%d 个有问题\n' "$total" "$clean" "$((total - clean))"
    ((clean == total))
}

trap 'echo "已中断" >&2; exit 130' INT
main "$@"
