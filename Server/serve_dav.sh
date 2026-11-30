#!/usr/bin/env bash
set -euo pipefail

# 修改这两个列表即可使用。路径使用 rclone 的「远端名:路径」格式。
# 路径含空格时也保留引号，由 rclone 负责解析和检查。
paths=(
    'dbx:'
    'dbx:upload/downloaded_audio'
    'music:'
    'openlist:'
    'disk:/home/ubuntu/downloads'
)

# 每项为「用户名:密码」，只按第一个冒号分隔。
# 使用单引号，避免密码中的 $、! 等字符被 Shell 解释。
accounts=(
    'user_a:pass'
    'user_b:pass'
)

addr='127.0.0.1:8082'

die() {
    printf '错误：%s\n' "$*" >&2
    exit 1
}

command -v rclone >/dev/null 2>&1 || die '未找到 rclone，请先安装。'
(( ${#paths[@]} > 0 && ${#accounts[@]} > 0 )) || die '请先填写路径和用户列表。'

# 菜单只显示用户名，不显示密码。
users=()
for account in "${accounts[@]}"; do
    [[ $account == *:* && -n ${account%%:*} && -n ${account#*:} ]] \
        || die '用户列表必须使用「用户名:密码」格式，且两者均不能为空。'
    users+=("${account%%:*}")
done

printf '请选择共享路径：\n'
path=''
PS3='输入路径编号：'
select path in "${paths[@]}"; do
    [[ -n $path ]] && break
    printf '编号无效，请重新输入。\n' >&2
done
[[ -n $path ]] || exit 1

printf '\n请选择用户：\n'
user=''
PS3='输入用户编号：'
select user in "${users[@]}"; do
    if [[ -n $user ]]; then
        account=${accounts[REPLY-1]}
        break
    fi
    printf '编号无效，请重新输入。\n' >&2
done
[[ -n $user ]] || exit 1
password=${account#*:}

printf '\n共享路径：%s\n用户：%s\n只读地址：http://%s/\n按 Ctrl+C 停止服务。\n\n' \
    "$path" "$user" "$addr"
exec rclone serve webdav "$path" --read-only --addr "$addr" --user "$user" --pass "$password"
