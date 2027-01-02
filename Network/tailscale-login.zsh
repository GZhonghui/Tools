#!/usr/bin/env zsh
# ========== Tailscale Login V1.1 ==========
#
# 更新日期：2026/12/30
# 运行平台：Only on MacOS
# 代码作者：Claude Opus 5.6
#
# 功能描述：
# 用提前生成的 auth key 登录 Tailscale，把这台 Mac 加入自己的网络
# 不需要打开浏览器登录 GitHub，不需要 sudo
# 如果已经登录，则直接退出，不做任何改动
#
# 登录状态的检查方式：
# 读取 `Tailscale status --json` 里的 BackendState，这是 Tailscale 自己报告的状态
# - Running / Starting：已登录，直接退出
# - Stopped：已登录，只是断开了连接，提示后退出
# - NeedsMachineAuth：已登录，等待后台批准，提示后退出
# - 其他（NeedsLogin、Tailscale 没有运行等）：继续执行登录
# 重复执行不会创建新设备：即使这里判断失误，Tailscale 有登录记录时也会忽略 AuthKey
# 只有登录状态已经失效（重启还原、设备在后台被删除等）才可能注册成新设备
#
# 执行方式（没有参数，在任何目录下执行都可以）：
# zsh tailscale-login.zsh
#
# 需要提前安装：
# Tailscale 的 Standalone 版（不是 App Store 版）
# - 下载：https://tailscale.com/download/mac
# - 或者：brew install --cask tailscale-app
# - 安装后打开一次，允许系统扩展和 VPN 配置（需要管理员，只做一次）
# - 有 Deep Freeze 的话，在解冻状态下安装和更新，不要登录
#
# 需要提前准备 key：
# - 注册位置：https://console.tailscale.com/admin/settings/keys
# - 类型：Auth keys（tskey-auth- 开头），不是 API access tokens（tskey-api- 开头）
# - Reusable：勾选（可以重复使用）
# - Ephemeral：不勾选（离线后不自动清除设备）
# - Tags：不选
# - Expiration：最长 90 天，过期后重新生成，替换 key 文件
#   key 过期不影响已经登录的设备，只是不能再用它登录
#   登录状态有自己的有效期，默认 180 天，从登录时算起，和 key 无关
# - 存放位置：$HOME/.zh/keys/tailscale-login.key（文件里只放 key 这一行）
#
# 注意：
# - key 等同于登录凭证，不要泄露，泄露后在注册位置撤销
# - 每次重启还原后再登录，都会注册成一台新设备，IP 会变
# - 多余的设备在这里删除：https://console.tailscale.com/admin/machines
#
# =========================================

# ---------- 版本号（更新时和开头的标题一起改）----------
VERSION="1.1"
echo "==> Tailscale Login V${VERSION}"

KEY_FILE="$HOME/.zh/keys/tailscale-login.key"
PLIST="$HOME/Library/Preferences/io.tailscale.ipn.macsys.plist"
APP="/Applications/Tailscale.app/Contents/MacOS/Tailscale"

# 查询 Tailscale 的当前状态，没有运行时输出为空
tailscale_state() {
    TAILSCALE_BE_CLI=1 "$APP" status --json 2>/dev/null \
        | sed -n 's/.*"BackendState": *"\([A-Za-z]*\)".*/\1/p' | head -n 1
}

# 已经登录则提示并退出，否则什么都不做
exit_if_logged_in() {
    case "$(tailscale_state)" in
        Running|Starting) echo "已经登录"; exit 0 ;;
        Stopped) echo "已经登录，但没有连接，请在菜单栏的 Tailscale 图标里打开连接"; exit 0 ;;
        NeedsMachineAuth) echo "已经登录，等待在后台批准这台设备"; exit 0 ;;
    esac
}

# ---------- 检查 ----------
[[ -x "$APP" ]] || { echo "没有安装 Tailscale" >&2; exit 1; }
exit_if_logged_in
[[ -s "$KEY_FILE" ]] || { echo "找不到 key：$KEY_FILE" >&2; exit 1; }

KEY="$(cat "$KEY_FILE")"
[[ "$KEY" == tskey-api-* ]] && { echo "这是 API access token，需要换成 auth key" >&2; exit 1; }

# ---------- 登录 ----------
# Tailscale 只在启动时读取 AuthKey，所以先退出，写入后再打开
osascript -e 'quit app "Tailscale"' >/dev/null 2>&1
sleep 2
defaults write "$PLIST" AuthKey "$KEY"
open -a Tailscale

# ---------- 确认结果 ----------
echo "正在登录 ..."
for i in {1..30}; do
    [[ "$(tailscale_state)" == Running ]] && { echo "登录成功"; exit 0; }
    sleep 1
done
exit_if_logged_in

echo "30 秒内没有确认到登录，请查看菜单栏的 Tailscale 图标；key 也可能已过期" >&2
exit 1
