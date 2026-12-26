#!/usr/bin/env python3
"""检查一个目录下的各个 Git 仓库是否都已提交并同步到远端；Python 3.9+，仅使用标准库。

运行前按需修改顶部 Config，再执行 python3 Git/check_repos.py。
只检查指定目录的直接子目录，不递归。结果以表格输出，分为三级：
  Unsynced  本地有未提交或未推送的内容；无法确认是否已同步时也算（不是仓库、没有远端、查询失败等）。
  Behind    本地内容都已推送，只是远端有更新的提交，不太重要。
  Clean     工作区和暂存区为空，且本地 HEAD 与远端对应分支的最新提交一致。
Uncommitted 列是文件数，未跟踪的文件也算，被 .gitignore 忽略的不算；Unpushed 和 Behind 列是提交数。
数字列中 - 表示没有，? 表示没能查到，1+ 表示至少 1 个但数量未知。
对应分支取当前分支的上游；没有设置上游时，取 origin（或唯一的远端）上的同名分支。
联网：每个仓库每次运行只执行一次 git ls-remote，实时取得远端分支的最新提交号，不下载代码；
其余数量都在本地计算，其中落后数量需要本地已经 fetch 过远端的提交，否则显示 1+。
频率上限：走 Git 协议，不调用 GitHub REST API，不受其每小时 60 / 5000 次的限制；
GitHub 对 Git 读取的建议上限是每个仓库每秒 15 次，手动或定时运行都远低于这个值。
查询失败或被拒绝时显示为 Unsynced，原因写在 Note 列，不会误报为 Clean。
全程只读：不执行 fetch、pull、push，不修改任何仓库。
只检查当前分支，不检查其他本地分支和 stash。
退出码 0：没有 Unsynced 的子目录（可以有 Behind）；1：至少一个 Unsynced；2：配置有误或缺少 git。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

SCRIPT_VERSION = "0.4.0"

# 输出只用英文，避免中文字体宽度不是英文的两倍时表格对不齐。
# 三个级别，数值越大越重要；一个仓库有多个问题时取最重要的。
CLEAN, BEHIND, UNSYNCED = 0, 1, 2
LEVEL_NAMES = ("Clean", "Behind", "Unsynced")
LEVEL_COLORS = (32, 33, 31)


# ---- 配置：运行前按需修改 ----
@dataclass(frozen=True)
class Config:
    # 要检查的目录，只看它的直接子目录。
    root_directory: Path = Path.home() / "codes"
    # 每个仓库查询远端的超时时间，单位秒。
    remote_timeout: float = 20.0
    # 同时检查的仓库数量。
    workers: int = 8


CONFIG = Config()


class CheckError(Exception):
    """某个仓库无法完成检查；消息写入 Note 列，该仓库标为 Unsynced。"""


@dataclass
class Report:
    """一个子目录的检查结果；数量为 "?" 表示没能查到。"""

    level: int = CLEAN
    uncommitted: str = "?"
    ahead: str = "?"
    behind: str = "?"
    notes: list[str] = field(default_factory=list)


def git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    # 这些变量会让 git 忽略 -C 指定的目录，转而操作别的仓库。
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        environment.pop(name, None)
    # 固定英文输出以便判断错误类型；需要输入密码时直接失败，不等待。
    environment["LC_ALL"] = "C"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    return environment


def run_git(
    directory: Path, *arguments: str, timeout: Optional[float] = None
) -> subprocess.CompletedProcess[str]:
    # --no-optional-locks：git status 不顺带改写 index，避免影响正在使用的仓库。
    command = ["git", "--no-optional-locks", "-C", str(directory), *arguments]
    # 独立会话没有终端，ssh 无法弹出密码或指纹确认；超时后也能连同 ssh 一起结束。
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=git_environment(),
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def error_text(result: subprocess.CompletedProcess[str]) -> str:
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    # ssh 和 git 的错误常有多行，第一行通常是真正的原因。
    return lines[0] if lines else f"git exited with {result.returncode}"


def git_output(directory: Path, *arguments: str) -> str:
    result = run_git(directory, *arguments)
    if result.returncode != 0:
        raise CheckError(f"git {arguments[0]} failed: {error_text(result)}")
    return result.stdout.strip()


def git_config(directory: Path, key: str) -> str:
    """读取配置项，不存在时返回空字符串。"""
    result = run_git(directory, "config", "--get", key)
    return result.stdout.strip() if result.returncode == 0 else ""


def ensure_repository(directory: Path) -> None:
    result = run_git(directory, "rev-parse", "--is-inside-work-tree", "--show-prefix")
    if result.returncode != 0:
        if "not a git repository" in result.stderr:
            raise CheckError("not a git repository")
        raise CheckError(f"cannot read repository: {error_text(result)}")
    lines = result.stdout.splitlines()
    if lines[0] != "true":
        raise CheckError("bare repository or .git directory, no worktree")
    # 前缀非空说明 git 向上找到了外层仓库，这个子目录本身不是仓库。
    if len(lines) > 1 and lines[1]:
        raise CheckError("not a repository itself, inside an outer one")


def check_local(directory: Path, report: Report) -> tuple[str, str]:
    """统计未提交的文件，返回（HEAD 提交，当前分支）；没有提交或分支时对应空字符串。"""
    # 未跟踪的目录逐个文件列出，这样得到的是文件数。
    output = git_output(
        directory, "status", "--porcelain=v2", "--branch", "--untracked-files=all"
    )
    head = branch = ""
    uncommitted = conflicts = 0
    for line in output.splitlines():
        if line.startswith("# branch.oid "):
            value = line[len("# branch.oid "):]
            head = "" if value == "(initial)" else value
        elif line.startswith("# branch.head "):
            value = line[len("# branch.head "):]
            branch = "" if value == "(detached)" else value
        elif line.startswith(("1 ", "2 ", "? ", "u ")):
            # 每个文件一行：1 和 2 是已跟踪的改动，? 是未跟踪，u 是冲突。
            uncommitted += 1
            conflicts += line.startswith("u ")

    report.uncommitted = str(uncommitted)
    if uncommitted:
        report.level = UNSYNCED
    if conflicts:
        report.notes.append(f"unresolved conflicts: {conflicts}")
    return head, branch


def find_remote_branch(directory: Path, branch: str) -> tuple[str, str]:
    """返回当前分支对应的（远端名，远端 ref）。"""
    remote = git_config(directory, f"branch.{branch}.remote")
    reference = git_config(directory, f"branch.{branch}.merge")
    if remote and reference:
        if remote == ".":
            raise CheckError(f"upstream of {branch} is a local branch, no remote to compare")
        return remote, reference

    remotes = git_output(directory, "remote").splitlines()
    if not remotes:
        raise CheckError("no remote configured")
    if "origin" in remotes:
        remote = "origin"
    elif len(remotes) == 1:
        remote = remotes[0]
    else:
        raise CheckError(f"{branch} has no upstream and there are multiple remotes")
    return remote, f"refs/heads/{branch}"


def query_remote_commit(directory: Path, remote: str, reference: str) -> str:
    """实时查询远端分支的提交；分支不存在时返回空字符串。"""
    try:
        result = run_git(
            directory, "ls-remote", remote, reference, timeout=CONFIG.remote_timeout
        )
    except subprocess.TimeoutExpired:
        raise CheckError(f"querying {remote} timed out ({CONFIG.remote_timeout:g}s)") from None
    if result.returncode != 0:
        raise CheckError(f"cannot query {remote}: {error_text(result)}")
    for line in result.stdout.splitlines():
        commit, _, name = line.partition("\t")
        # ls-remote 按结尾匹配，可能带出其他 ref，这里要求完全相同。
        if name == reference:
            return commit
    return ""


def check_remote(directory: Path, head: str, branch: str, report: Report) -> None:
    """比较 HEAD 和远端分支的最新提交，填写未推送和落后的数量。"""
    if not branch:
        raise CheckError("detached HEAD, cannot compare with remote")
    if not head:
        raise CheckError(f"no commits yet on {branch}")

    remote, reference = find_remote_branch(directory, branch)
    prefix = "refs/heads/"
    short_name = reference[len(prefix):] if reference.startswith(prefix) else reference
    label = f"{remote}/{short_name}"

    remote_commit = query_remote_commit(directory, remote, reference)
    if remote_commit == head:
        report.ahead = report.behind = "0"
        return

    if remote_commit and (
        run_git(directory, "cat-file", "-e", f"{remote_commit}^{{commit}}").returncode == 0
    ):
        report.ahead, report.behind = git_output(
            directory, "rev-list", "--left-right", "--count", f"HEAD...{remote_commit}"
        ).split()
    else:
        # 远端没有这个分支，或者它的最新提交还没有 fetch 到本地，无法直接比较；
        # 未推送的提交数按上次 fetch 的记录计算。
        report.ahead = git_output(
            directory, "rev-list", "--count", "HEAD", "--not", f"--remotes={remote}"
        )
        if not remote_commit:
            report.behind = "0"
            raise CheckError(f"branch not on remote: {label}")
        report.behind = "1+"
        report.notes.append(f"{label} has new commits, not fetched yet")

    if report.ahead != "0":
        report.level = UNSYNCED
    elif report.behind != "0":
        report.level = max(report.level, BEHIND)


def check_directory(directory: Path) -> Report:
    report = Report()
    try:
        ensure_repository(directory)
        head, branch = check_local(directory, report)
        check_remote(directory, head, branch, report)
    except CheckError as exc:
        report.level = UNSYNCED
        report.notes.append(str(exc))
    except OSError as exc:
        report.level = UNSYNCED
        report.notes.append(f"check failed: {exc}")
    return report


def display_width(text: str) -> int:
    """终端显示宽度，中文等全角字符占两列。"""
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def pad(text: str, width: int) -> str:
    return text + " " * (width - display_width(text))


def cell(count: str) -> str:
    """数字列的内容：0 显示为 -，让有问题的数字更显眼。"""
    return "-" if count == "0" else count


def list_subdirectories() -> list[Path]:
    if CONFIG.workers < 1:
        raise ValueError("workers must be at least 1")
    if CONFIG.remote_timeout <= 0:
        raise ValueError("remote_timeout must be greater than 0")
    root = CONFIG.root_directory.expanduser()
    if not root.is_dir():
        raise ValueError(f"root_directory is not a directory: {root}")
    return sorted(
        (path for path in root.iterdir() if path.is_dir()),
        key=lambda path: path.name.casefold(),
    )


def main() -> int:
    if len(sys.argv) > 1:
        print("This script takes no arguments; edit Config at the top of the file.", file=sys.stderr)
        return 2
    if shutil.which("git") is None:
        print("command not found: git", file=sys.stderr)
        return 2
    try:
        directories = list_subdirectories()
    except (ValueError, OSError) as exc:
        print(f"invalid config: {exc}", file=sys.stderr)
        return 2

    name_width = max([4, *(display_width(path.name) for path in directories)])
    print(f"{pad('Repo', name_width)}  Status    Uncommitted  Unpushed  Behind  Note")
    print(f"{'-' * name_width}  --------  -----------  --------  ------  ----", flush=True)

    counts = [0, 0, 0]
    executor = ThreadPoolExecutor(max_workers=CONFIG.workers)
    try:
        # map 按目录顺序返回结果，输出顺序固定。
        for directory, report in zip(
            directories, executor.map(check_directory, directories)
        ):
            counts[report.level] += 1
            status = f"{LEVEL_NAMES[report.level]:<8}"
            # 只在终端里上色，重定向到文件时保持纯文本。
            if sys.stdout.isatty():
                status = f"\033[{LEVEL_COLORS[report.level]}m{status}\033[0m"
            print(
                f"{pad(directory.name, name_width)}  {status}  {cell(report.uncommitted):>11}"
                f"  {cell(report.ahead):>8}  {cell(report.behind):>6}  {'; '.join(report.notes)}",
                flush=True,
            )
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr, flush=True)
        # 直接退出，不等待其他线程里的网络查询。
        os._exit(130)
    executor.shutdown()

    print(
        f"\n{len(directories)} directories: {counts[UNSYNCED]} unsynced, "
        f"{counts[BEHIND]} behind, {counts[CLEAN]} clean"
    )
    return 1 if counts[UNSYNCED] else 0


if __name__ == "__main__":
    raise SystemExit(main())
