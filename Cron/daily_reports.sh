#!/bin/bash
set -euo pipefail

version='0.1.0'
printf '%s v%s\n' "$(basename -- "$0")" "$version"

# 可以在任何位置直接调用此脚本
# 依赖于 Draft 仓库的 zh-search-daily-report skill：
#   Claude Code 使用 .claude/skills/ 下的副本，Codex 使用 .agents/skills/ 下的副本。

# 每天 JST 05:00，由外部调度触发
# 如果 cron 使用 UTC 时区，对应每天 UTC 20:00：
# 0 20 * * * /bin/bash /home/cone/codes/Draft/cron/05_00_jst.sh >> /home/cone/codes/Draft/cron/05_00_jst.log 2>&1

# 用法：05_00_jst.sh [模型ID] [思考强度]
# 两个参数可选，覆盖所选 Agent 的默认模型和思考强度。

# ======== 选择 Agent ========
# claude-code：Claude Code；codex：Codex；off：今日休刊，只发通知不生成日报。
# 可用环境变量临时覆盖，例如：DAILY_REPORT_AGENT=codex bash 05_00_jst.sh（设定环境变量后，手动触发）
agent="${DAILY_REPORT_AGENT:-claude-code}" # claude-code 为默认值

work_dir="$HOME/codes/Draft"
skill_name='zh-search-daily-report'
tg_env="$HOME/codes/Draft/cron/tg_gh.env"
tg_send="$HOME/codes/Tools/Chat/tg_send.sh"

# ======== Claude Code 配置 ========
# 固定会话 UUID：填写后每次都继续这个会话；留空则每次新建一个会话。
# 会话须在 Draft 目录下创建（claude 按工作目录查找会话），可在其中用 /status 查看 UUID。
# 注意：脚本运行期间不要在其他窗口同时使用这个会话，否则两边会交替写入同一份会话记录。
claude_session_id='89a431f0-0462-4ae2-a069-551a4d6c36e1'
claude_bin="$HOME/.local/bin/claude"
claude_model='claude-opus-5-5'    # 完整模型 ID，固定为 Opus 5.5；写别名 opus 则跟随最新的 Opus
claude_effort='xhigh'      # low | medium | high | xhigh | max
# -p 模式在主回复结束后只再等后台任务（如后台子代理）10 分钟，超时即全部停止。
# 放宽到 1 小时（毫秒）；设为 0 表示无限等待，但子代理卡住时任务会一直挂着。
claude_bg_wait_ms=3600000

# ======== Codex 配置 ========
# 填入手动创建的固定会话 UUID；后续每次都继续这个会话。
# 注意：执行前须关闭所有连接到目标 session_id 的前台窗口/客户端。
# 仅切换到其他会话不一定释放占用；最后一个客户端断开后，默认需空闲约 60 秒才卸载。
# 脚本执行期间，前台或其他任务不能同时打开/使用这个会话，否则可能报 already has an active writer。
# 其他独立会话可以继续运行，无需停止整个 Codex 后台服务。
codex_bin="$HOME/.local/bin/codex"
codex_session_id='01a1d9f9-c4bd-7f93-a145-8d8efe482bd7'
codex_model='gpt-6.1-sol'
codex_effort='max'

# ======== 共用提示词 ========
# 调用 skill 的写法两边不同（Codex 用 $名字，Claude Code 要求提示词以 /名字 开头），
# 由下面的分支加在提示词最前面，这里不要再写。
# 单引号 heredoc 保留提示词中的 $HOME 和代码块。
read -r -d '' prompt <<'PROMPT' || true
这是一次定时任务，请只执行本次请求。
这也是一次非交互运行，中途没有人会回复你：在报告发送完成或确认失败之前，不要结束回复。
如果使用子代理，请等待它们返回结果后再继续，不要先结束回复、等待之后的通知。
以下所有日期和时间都使用标准日本时间 JST（Asia/Tokyo）。
请先获取当前 JST 时间，以本次获取的时间确定报告月份和文件名，不要沿用历史会话中的时间。

请按本次调用的 skill zh-search-daily-report 生成日报。
将输出文件放在工作目录下的 cron/daily-reports/<YYYY-MM>/ 中；这是项目内的路径，
不是系统根目录下的 /cron。如果对应月份目录不存在，请创建。
tex 和 pdf 文件均以本次 JST 时间命名：<YYYY-MM-DD-HH-MM>.tex 和 <YYYY-MM-DD-HH-MM>.pdf。

如果生成pdf失败的话，可以直接报告错误然后退出。

如果生成pdf成功，请调用脚本将本次 pdf 发送给我。将下面的文件路径替换为生成的 pdf 的绝对路径，
将报告时间替换为本次 JST 时间：

```bash
(set -a; source "$HOME/codes/Draft/cron/tg_gh.env" && bash "$HOME/codes/Tools/Chat/tg_send.sh" --file '/path/report.pdf' '报告时间（JST）：<YYYY-MM-DD-HH-MM>')
```

发送脚本会返回 JSON，请检查是否发送成功。发送失败时，可以等待几十秒后重试 1–2 次。
如果仍然失败，例如文件太大或网络异常，请报告失败并输出错误原因，不要尝试修复环境、发送脚本或网络配置。
最后简要报告本次文件路径和发送结果。
PROMPT

case "$agent" in
    claude-code)
        model="${1:-$claude_model}"
        effort="${2:-$claude_effort}"
        cd "$work_dir"
        export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS="$claude_bg_wait_ms"
        session_args=()
        if [[ -n "$claude_session_id" ]]; then
            session_args=(--resume "$claude_session_id")
        fi
        # 关闭权限确认；直接返回 Claude Code 的退出状态。
        exec "$claude_bin" -p "/${skill_name} ${prompt}" \
            "${session_args[@]}" \
            --model "$model" \
            --effort "$effort" \
            --dangerously-skip-permissions \
            < /dev/null
        ;;
    codex)
        model="${1:-$codex_model}"
        effort="${2:-$codex_effort}"
        if [[ -z "$codex_session_id" ]]; then
            printf '%s\n' '错误：请先填写脚本中的 codex_session_id（固定 Codex 会话 UUID）。' >&2
            exit 1
        fi
        # 关闭 Codex 审批和沙箱；直接返回 Codex 的退出状态。
        exec "$codex_bin" exec \
            -C "$work_dir" \
            --model "$model" \
            -c "model_reasoning_effort=\"$effort\"" \
            --dangerously-bypass-approvals-and-sandbox \
            resume "$codex_session_id" - <<<"\$${skill_name} ${prompt}"
        ;;
    off)
        printf '%s\n' '已配置为休刊（agent=off），本次不生成日报。' >&2
        (set -a; source "$tg_env" && bash "$tg_send" '今日休刊！')
        exit 1
        ;;
    *)
        printf '错误：未知的 agent「%s」，可选 claude-code / codex / off。\n' "$agent" >&2
        exit 2
        ;;
esac
