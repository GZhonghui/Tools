#!/usr/bin/env python3

# ========== home_tree v0.1 2026/12/01 ==========
# 列出当前用户家目录下的文件树，写入启动目录下的 <用户名>@<主机名>_<时间戳>.txt，
# 用来记录“家目录里有什么”。替代原来基于 tree 的 home_tree.sh：tree 的 -I 只能按名称
# 排除，被排除的目录在清单里整行消失，也无法把名称写在大小前面。
#
# 用法：python3 home_tree.py    （没有参数，排除规则在下方 EXCLUDE 中修改）
#
# 报告是 UTF-8 编码并带 BOM，方便编辑器识别中文文件名。每行一个条目，每级缩进两个空格：
#   /home/cone/                    第一行是家目录本身
#     .bashrc  [3771]              文件：名称、两个空格、方括号括起的字节数
#     codes/                       目录：名称后加 /，不写大小，内容缩进到下一级
#       .git/  [excluded]          命中 EXCLUDE 的目录只占一行，不展开
#     link -> target  [6]          符号链接：写出指向，字节数是链接本身的大小，不进入链接
#     private/  [unreadable: Permission denied]
# 同一目录内按名称的 Unicode 码位排序，与 LC_ALL=C.UTF-8 下的 tree 相同，目录和文件不分开。
# Linux 文件名不能包含 /，所以行尾的 / 一定表示目录。
#
# Linux 允许文件名以空格开头，也允许包含换行，但这样的名称会让上面的格式产生歧义。
# 遇到以下名称时，脚本会列出全部有问题的路径然后退出，不写报告：
#   - 以空白字符开头，会和缩进混在一起；
#   - 包含换行等控制字符，会把一个条目拆成多行；
#   - 不是合法的 UTF-8。
# 符号链接的指向也按后两条检查。可以改名，或者把所在目录加入 EXCLUDE。
#
# 读取失败（如权限不足）的条目不会中断运行，会在报告中标出原因，报告照常写入，
# 但退出码为 1。运行期间被其他程序删除的条目标为 [deleted during scan]，不算失败。
# 脚本不加锁，也不暂停其他程序，所以清单不是某一瞬间的快照：运行期间新建的文件
# 可能出现，也可能不出现。
#
# 只读：
#   脚本只列目录、读取文件属性和符号链接的指向，不打开家目录里的任何文件读取内容，
#   也不跟随符号链接。唯一的写操作是最后创建并写入这份报告。2026-12-01 用 strace
#   核实过：全部写类系统调用只有以 O_CREAT|O_EXCL 新建报告和随后写入报告。
#   例外是访问时间（atime）：按 Linux 默认的 relatime 挂载选项，内核读目录时可能更新
#   该目录的 atime，每个目录每天最多一次；文件内容和修改时间（mtime）不受影响，
#   ls、find、tree 也是这样。要完全避免，只能把分区改为 noatime 挂载；在脚本里用
#   O_NOATIME 只对自己拥有的文件有效，且会让代码复杂很多，所以没有采用。
#
# 不会独占文件，不妨碍其他程序读写：
#   - Linux 上打开文件或目录不会独占它，其他程序照样可以读写、新建、删除、改名，
#     这一点和 Windows 不同。Linux 的文件锁都是建议锁，只约束同样去加锁的程序；
#     强制锁从 5.15 内核起已经移除。
#   - 本脚本不加任何锁（没有 flock、fcntl 锁或租约），也不打开家目录里的普通文件：
#     读取文件属性（lstat）和符号链接指向（readlink）都不需要打开文件。
#   - 目录逐个以只读方式打开，列完内容立即关闭，任一时刻最多只打开一个目录。
#   2026-12-01 在 Linux 6.8 上用 strace 核实过：遍历期间打开的 6656 个目录全部是
#   O_RDONLY，同一时刻最多只有一个打开，没有任何加锁调用。
#   唯一能察觉到的影响：某个目录正在被列出的那几毫秒里，它所在的文件系统不能卸载
#   （umount 会提示 busy）。
#
# 性能（2026-12-01，4 核 KVM 虚拟机，ext4，缓存已预热）：
#   家目录约 50 万个条目，不排除任何目录时用时 10–12 秒、内存约 170 MB；同样条件下
#   tree -ans 为 13–17 秒。耗时主要在每个条目一次的 lstat 等系统调用上，tree 也一样，
#   所以 Python 不比 tree 慢。不排除时 tree -ans 的原始输出约 39 MB；只启用 EXCLUDE
#   前四条时报告约 24 万行、14.7 MB，内存约 100 MB；再启用标为“推荐”的六条，估计
#   剩约 8.8 万行。
#   为了让报告不把自己列进去，整份清单先在内存中生成再写入文件，所以内存占用随条目数
#   增长。

from __future__ import annotations

import os
import pwd
import re
import socket
import sys
from datetime import datetime
from zoneinfo import ZoneInfo


# ---------------------------------------------------------------------------
# 用户配置
# ---------------------------------------------------------------------------

# 只列出一行、不展开内容的目录。
# 不含 / 的写法按目录名匹配，任何位置的同名目录都会被排除；
# 含 / 的写法是相对家目录的路径，只排除那一个目录。
# 括号里的行数是只启用前四条时，该目录在报告中占的行数（2026-12-01 实测）。
EXCLUDE = [
    ".git",                          # Git 仓库的版本历史和对象数据
    "node_modules",                  # npm、pnpm 等为项目安装的 JavaScript 依赖包
    "__pycache__",                   # Python 自动生成的字节码缓存
    "site-packages",                 # Python 环境里用 pip、conda 安装的第三方包
    ".local/share/pnpm",             # 推荐：pnpm 的全局包仓库，各项目共用的下载缓存（约 5.5 万行）
    ".local/texlive",                # 推荐：安装在用户目录的 TeX Live，可以重新安装（约 5.2 万行）
    "miniforge3/pkgs",               # 推荐：conda 下载并解压的安装包缓存，conda clean --all 会清空（约 3.1 万行）
    ".codex/.tmp",                   # 推荐：Codex 同步插件时下载的临时副本（约 8,000 行）
    ".cache",                        # 推荐：各程序的缓存，如 conda、mamba、matplotlib、aria2（约 4,500 行）
    ".npm",                          # 推荐：npm 的下载缓存、日志和 npx 临时安装的包（约 2,600 行）
    ".vscode-server",                # 推荐：VS Code 远程开发的服务端和扩展，连接时自动下载；排除后看不到装了哪些扩展（约 1.7 万行）
    # ".nvm/versions",               # 可选：nvm 安装的各个 Node.js 版本，可以重新安装（约 6,300 行）
    # "miniforge3/envs",             # 不推荐：conda 的各个环境，排除后看不到有哪些环境（约 2.6 万行）
    # "pyenvs",                      # 不需要：自己建的 Python 虚拟环境，site-packages 排除后只剩约 30 行
    # ".local/share/zed/languages",  # 不需要：Zed 编辑器下载的语言服务器，node_modules 排除后整个 zed 目录只剩约 900 行
]

# 报告文件名中的时间使用的时区。
TIMEZONE = "Asia/Tokyo"

# 无法读取的条目最多在终端列出多少个，完整情况见报告。
MAX_ERRORS_SHOWN = 20


# ---------------------------------------------------------------------------

# C0/C1 控制字符和 Unicode 行分隔符会被编辑器当成换行；
# 代理字符来自 Python 对非 UTF-8 字节的转义。
BAD_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f  \ud800-\udfff]")


def name_problem(name: str) -> str | None:
    """返回名称不能写入报告的原因；没有问题时返回 None。"""
    if name[:1].isspace():
        return "以空白字符开头"
    if BAD_CHARS.search(name):
        return "包含控制字符或不是合法 UTF-8"
    return None


def build_listing(home: str) -> tuple[list[str], list[str], list[str]]:
    """遍历家目录，返回 (报告各行, 有问题的名称, 无法读取的路径)。"""
    exclude_names = {p for p in EXCLUDE if "/" not in p}
    exclude_paths = {os.path.join(home, p.strip("/")) for p in EXCLUDE if "/" in p}

    lines: list[str] = []
    bad_names: list[str] = []
    read_errors: list[str] = []
    # 待输出的条目。后进先出，每个目录的子条目按名称倒序压入，
    # 弹出顺序就是先序遍历顺序；用显式栈而不是递归，目录再深也不会超出递归上限。
    stack: list[tuple[os.DirEntry[str], int]] = []

    def failed(path: str, exc: OSError) -> str:
        """返回写在行尾的错误说明。遍历期间被其他程序删除的条目不算读取失败。"""
        if isinstance(exc, FileNotFoundError):
            return "  [deleted during scan]"
        read_errors.append(path)
        return f"  [unreadable: {exc.strerror or exc}]"

    def expand(path: str, depth: int) -> str:
        """把目录的子条目压栈。成功返回空字符串，失败返回写在目录行末尾的说明。"""
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name, reverse=True)
        except OSError as exc:
            return failed(path, exc)
        stack.extend((entry, depth) for entry in entries)
        return ""

    lines.append(home.rstrip("/") + "/" + expand(home, 1))

    while stack:
        entry, depth = stack.pop()
        name = entry.name
        indent = "  " * depth

        problem = name_problem(name)
        if problem:
            bad_names.append(f"{problem}: {entry.path!r}")

        try:
            if entry.is_dir(follow_symlinks=False):
                if name in exclude_names or entry.path in exclude_paths:
                    lines.append(f"{indent}{name}/  [excluded]")
                else:
                    lines.append(f"{indent}{name}/" + expand(entry.path, depth + 1))
                continue
            size = entry.stat(follow_symlinks=False).st_size
            target = os.readlink(entry.path) if entry.is_symlink() else None
        except OSError as exc:
            lines.append(f"{indent}{name}" + failed(entry.path, exc))
            continue

        if target is None:
            lines.append(f"{indent}{name}  [{size}]")
        else:
            if BAD_CHARS.search(target):
                bad_names.append(f"符号链接的指向包含控制字符或不是合法 UTF-8: {entry.path!r}")
            lines.append(f"{indent}{name} -> {target}  [{size}]")

    return lines, bad_names, read_errors


def main() -> int:
    home =os.path.abspath(os.path.expanduser("~"))
    user = pwd.getpwuid(os.geteuid()).pw_name
    now = datetime.now(ZoneInfo(TIMEZONE))
    timestamp = f"{int(now.timestamp())}_{now:%Z_%Y%m%d_%H%M%S}".lower()
    report = f"{user}@{socket.gethostname()}_{timestamp}.txt"

    # 先在内存中生成完整清单再创建报告文件，所以报告不会把自己列进去。
    lines, bad_names, read_errors = build_listing(home)

    if bad_names:
        print(f"发现 {len(bad_names)} 个无法写入报告的名称，未生成报告。"
              "请改名，或把所在目录加入 EXCLUDE：", file=sys.stderr)
        for item in bad_names:
            print(f"  {item}", file=sys.stderr)
        return 1

    # "x" 模式在文件已存在时失败：同一秒运行多次时保留先生成的报告。
    try:
        f = open(report, "x", encoding="utf-8-sig", newline="\n")
    except OSError as exc:
        print(f"无法创建报告 {report}：{exc}", file=sys.stderr)
        return 1
    try:
        with f:
            f.write("\n".join(lines))
            f.write("\n")
    except OSError as exc:
        os.remove(report)
        print(f"写入报告失败，已删除不完整的 {report}：{exc}", file=sys.stderr)
        return 1

    print(f"已写入 ./{report}（{len(lines)} 行）")
    if read_errors:
        print(f"有 {len(read_errors)} 个条目无法读取，已在报告中标出：", file=sys.stderr)
        for path in read_errors[:MAX_ERRORS_SHOWN]:
            print(f"  {path}", file=sys.stderr)
        if len(read_errors) > MAX_ERRORS_SHOWN:
            print("  ……", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
