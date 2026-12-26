#!/usr/bin/env bash
# 用途：检查一个目录下的各个 Git 仓库是否都已提交并同步到远端。
# 用法：按需修改下方配置，再运行 bash check_repos.sh；可从任意工作目录执行。
# 只检查指定目录的直接子目录，不递归。结果以表格输出，分为三级：
#   Unsynced  本地有未提交或未推送的内容；无法确认是否已同步时也算（不是仓库、没有远端、查询失败等）。
#   Behind    本地内容都已推送，只是远端有更新的提交，不太重要。
#   Clean     工作区和暂存区为空，且本地 HEAD 与远端对应分支的最新提交一致。
# Uncommitted 列是文件数，未跟踪的文件也算，被 .gitignore 忽略的不算；Unpushed 和 Behind 列是提交数。
# 数字列中 - 表示没有，? 表示没能查到，1+ 表示至少 1 个但数量未知。
# 对应分支取当前分支的上游；没有设置上游时，取 origin（或唯一的远端）上的同名分支。
# 联网：每个仓库每次运行只执行一次 git ls-remote，实时取得远端分支的最新提交号，不下载代码；
# 其余数量都在本地计算，其中落后数量需要本地已经 fetch 过远端的提交，否则显示 1+。
# 频率上限：走 Git 协议，不调用 GitHub REST API，不受其每小时 60 / 5000 次的限制；
# GitHub 对 Git 读取的建议上限是每个仓库每秒 15 次，手动或定时运行都远低于这个值。
# 查询失败或被拒绝时显示为 Unsynced，原因写在 Note 列，不会误报为 Clean。
# 全程只读：不执行 fetch、pull、push，不修改任何仓库。
# 只检查当前分支，不检查其他本地分支和 stash。
# 退出码 0：没有 Unsynced 的子目录（可以有 Behind）；1：至少一个 Unsynced；2：配置有误或缺少依赖。
# 运行环境：Linux，依赖 git、awk、timeout 和 setsid。逐个检查，规则和输出与 check_repos.py 相同。
set -uo pipefail

SCRIPT_VERSION="v0.4.0"

# ---------- 按需修改这里 ----------
# 要检查的目录，只看它的直接子目录。
ROOT_DIRECTORY="$HOME/codes"
# 每个仓库查询远端的超时时间，单位秒。
REMOTE_TIMEOUT=20

# 输出只用英文，避免中文字体宽度不是英文的两倍时表格对不齐。
# 三个级别的名称和终端颜色，下标越大越重要。
LEVEL_NAMES=("Clean" "Behind" "Unsynced")
LEVEL_COLORS=(32 33 31)

# 当前仓库的检查结果，每检查一个子目录前由 reset_result 重置；数量为 ? 表示没能查到。
reset_result() {
    level=0
    uncommitted="?" ahead="?" behind="?"
    notes=()
}

# 记录说明，并把当前仓库标为 Unsynced。
mark_unsynced() {
    notes+=("$1")
    level=2
}

# 用空格把目录名补到指定的显示宽度；目录名可能有中文，wc -L 会按两列计算。
pad() {
    local width
    width=$(LC_ALL=C.UTF-8 wc -L <<<"$1")
    printf '%s%*s' "$1" "$(($2 - width))" ""
}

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
            mark_unsynced "not a git repository"
        else
            mark_unsynced "cannot read repository: $(first_line "$output")"
        fi
        return 1
    fi
    if [[ $output == false* ]]; then
        mark_unsynced "bare repository or .git directory, no worktree"
        return 1
    fi
    # 前缀非空说明 git 向上找到了外层仓库，这个子目录本身不是仓库。
    if [[ $output != true ]]; then
        mark_unsynced "not a repository itself, inside an outer one"
        return 1
    fi
}

# 统计未提交的文件，同时取得 head（当前提交）和 branch（当前分支）。
check_local() {
    local output line conflicts=0
    head="" branch=""
    # 未跟踪的目录逐个文件列出，这样得到的是文件数。
    if ! output=$(repo_git status --porcelain=v2 --branch --untracked-files=all 2>&1); then
        mark_unsynced "git status failed: $(first_line "$output")"
        return 1
    fi

    uncommitted=0
    while IFS= read -r line; do
        case $line in
            "# branch.oid (initial)" | "# branch.head (detached)") ;;
            "# branch.oid "*) head=${line#"# branch.oid "} ;;
            "# branch.head "*) branch=${line#"# branch.head "} ;;
            # 每个文件一行：1 和 2 是已跟踪的改动，? 是未跟踪，u 是冲突。
            "1 "* | "2 "* | "? "*) ((uncommitted++)) ;;
            "u "*) ((uncommitted++, conflicts++)) ;;
        esac
    done <<<"$output"

    ((uncommitted)) && level=2
    ((conflicts)) && mark_unsynced "unresolved conflicts: $conflicts"
    return 0
}

# 找到当前分支对应的远端 remote 和远端分支 reference。
find_remote_branch() {
    local remotes
    remote=$(repo_git config --get "branch.$branch.remote")
    reference=$(repo_git config --get "branch.$branch.merge")
    if [[ -n $remote && -n $reference ]]; then
        if [[ $remote == . ]]; then
            mark_unsynced "upstream of $branch is a local branch, no remote to compare"
            return 1
        fi
        return 0
    fi

    mapfile -t remotes < <(repo_git remote)
    if ((${#remotes[@]} == 0)); then
        mark_unsynced "no remote configured"
        return 1
    elif ((${#remotes[@]} == 1)); then
        remote=${remotes[0]}
    elif printf '%s\n' "${remotes[@]}" | grep -qx origin; then
        remote=origin
    else
        mark_unsynced "$branch has no upstream and there are multiple remotes"
        return 1
    fi
    reference="refs/heads/$branch"
}

# 比较 HEAD 和远端分支的最新提交，得到 ahead（未推送）和 behind（落后）。
check_remote() {
    local remote reference label output status remote_commit counts
    if [[ -z $branch ]]; then
        mark_unsynced "detached HEAD, cannot compare with remote"
        return
    fi
    if [[ -z $head ]]; then
        mark_unsynced "no commits yet on $branch"
        return
    fi
    find_remote_branch || return
    label="$remote/${reference#refs/heads/}"

    # setsid 让 ssh 没有终端可用，需要密码或确认指纹时直接失败，不会停下来等输入。
    output=$(setsid -w timeout "$REMOTE_TIMEOUT" \
        git -C "$directory" ls-remote "$remote" "$reference" 2>&1 </dev/null)
    status=$?
    if ((status == 124)); then
        mark_unsynced "querying $remote timed out (${REMOTE_TIMEOUT}s)"
        return
    elif ((status != 0)); then
        mark_unsynced "cannot query $remote: $(first_line "$output")"
        return
    fi

    # ls-remote 按结尾匹配，可能带出其他 ref，这里要求完全相同。
    remote_commit=$(awk -F '\t' -v ref="$reference" '$2 == ref { print $1; exit }' <<<"$output")
    if [[ $remote_commit == "$head" ]]; then
        ahead=0 behind=0
        return
    fi

    if [[ -n $remote_commit ]] && repo_git cat-file -e "$remote_commit^{commit}" 2>/dev/null; then
        if ! counts=$(repo_git rev-list --left-right --count "HEAD...$remote_commit" 2>&1); then
            mark_unsynced "git rev-list failed: $(first_line "$counts")"
            return
        fi
        read -r ahead behind <<<"$counts"
    else
        # 远端没有这个分支，或者它的最新提交还没有 fetch 到本地，无法直接比较；
        # 未推送的提交数按上次 fetch 的记录计算。
        if ! counts=$(repo_git rev-list --count HEAD --not "--remotes=$remote" 2>&1); then
            mark_unsynced "git rev-list failed: $(first_line "$counts")"
            return
        fi
        ahead=$counts
        if [[ -z $remote_commit ]]; then
            behind=0
            mark_unsynced "branch not on remote: $label"
        else
            behind="1+"
            notes+=("$label has new commits, not fetched yet")
        fi
    fi

    if ((ahead)); then
        level=2
    elif [[ $behind != 0 ]] && ((level < 1)); then
        level=1
    fi
}

# 数字列的内容：0 显示为 -，让有问题的数字更显眼。
cell() {
    if [[ $1 == 0 ]]; then echo "-"; else echo "$1"; fi
}

main() {
    local tool directories directory head branch text status name width name_width=4 counts=(0 0 0)
    local level uncommitted ahead behind notes
    if (($# > 0)); then
        echo "This script takes no arguments; edit the settings at the top of the file." >&2
        return 2
    fi
    for tool in git awk timeout setsid; do
        if ! command -v "$tool" >/dev/null; then
            echo "command not found: $tool" >&2
            return 2
        fi
    done
    if [[ ! -d $ROOT_DIRECTORY ]]; then
        echo "invalid config: ROOT_DIRECTORY is not a directory: $ROOT_DIRECTORY" >&2
        return 2
    fi

    # 包括隐藏目录；目录为空时得到空列表。
    shopt -s nullglob dotglob
    directories=("$ROOT_DIRECTORY"/*/)
    for directory in "${directories[@]}"; do
        name=$(basename "$directory")
        width=$(LC_ALL=C.UTF-8 wc -L <<<"$name")
        ((width > name_width)) && name_width=$width
    done

    # 固定英文输出以便判断错误类型；放在列目录之后，不影响目录的排序。
    export LC_ALL=C GIT_TERMINAL_PROMPT=0
    # 这些变量会让 git 忽略 -C 指定的目录，转而操作别的仓库。
    unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE

    printf '%s  Status    Uncommitted  Unpushed  Behind  Note\n' "$(pad Repo "$name_width")"
    printf -v text '%*s' "$name_width" ""
    printf '%s  --------  -----------  --------  ------  ----\n' "${text// /-}"
    for directory in "${directories[@]}"; do
        directory=${directory%/}
        reset_result
        check_repository && check_local && check_remote
        ((counts[level]++))
        text=""
        ((${#notes[@]})) && text=$(printf '; %s' "${notes[@]}")
        printf -v status '%-8s' "${LEVEL_NAMES[level]}"
        # 只在终端里上色，重定向到文件时保持纯文本。
        [[ -t 1 ]] && status=$'\e['"${LEVEL_COLORS[level]}m$status"$'\e[0m'
        printf '%s  %s  %11s  %8s  %6s  %s\n' "$(pad "${directory##*/}" "$name_width")" "$status" \
            "$(cell "$uncommitted")" "$(cell "$ahead")" "$(cell "$behind")" "${text#; }"
    done

    printf '\n%d directories: %d unsynced, %d behind, %d clean\n' \
        "${#directories[@]}" "${counts[2]}" "${counts[1]}" "${counts[0]}"
    ((counts[2] == 0))
}

trap 'echo "interrupted" >&2; exit 130' INT
main "$@"
