#!/usr/bin/env python3
"""检查一个目录下的各个 Git 仓库是否都已提交并同步到远端；Python 3.9+，仅使用标准库。

运行前按需修改顶部 Config，再执行 python3 Git/check_repos.py。
只检查指定目录的直接子目录，不递归。同时满足以下两项输出 Clean，否则输出具体问题：
  1. 工作区和暂存区为空；未跟踪的文件算作未提交，被 .gitignore 忽略的文件不算。
  2. 本地 HEAD 与远端对应分支的最新提交一致；领先、落后、分叉都算不一致。
对应分支取当前分支的上游；没有设置上游时，取 origin（或唯一的远端）上的同名分支。
远端状态通过 git ls-remote 实时查询，不依赖上次 fetch 的结果，因此需要网络。
全程只读：不执行 fetch、pull、push，不修改任何仓库。
只检查当前分支，不检查其他本地分支和 stash。
退出码 0：全部 Clean；1：至少一个子目录有问题；2：配置有误或缺少 git。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SCRIPT_VERSION = "0.1.0"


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
    """某个仓库无法完成检查；消息直接作为该仓库的问题输出。"""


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
    return lines[0] if lines else f"git 退出码 {result.returncode}"


def git_output(directory: Path, *arguments: str) -> str:
    result = run_git(directory, *arguments)
    if result.returncode != 0:
        raise CheckError(f"git {arguments[0]} 失败：{error_text(result)}")
    return result.stdout.strip()


def git_config(directory: Path, key: str) -> str:
    """读取配置项，不存在时返回空字符串。"""
    result = run_git(directory, "config", "--get", key)
    return result.stdout.strip() if result.returncode == 0 else ""


def ensure_repository(directory: Path) -> None:
    result = run_git(directory, "rev-parse", "--is-inside-work-tree", "--show-prefix")
    if result.returncode != 0:
        if "not a git repository" in result.stderr:
            raise CheckError("不是 Git 仓库")
        raise CheckError(f"无法读取仓库：{error_text(result)}")
    lines = result.stdout.splitlines()
    if lines[0] != "true":
        raise CheckError("裸仓库或 .git 目录，没有工作区")
    # 前缀非空说明 git 向上找到了外层仓库，这个子目录本身不是仓库。
    if len(lines) > 1 and lines[1]:
        raise CheckError("不是独立的 Git 仓库（属于上层目录的仓库）")


def check_local(directory: Path) -> tuple[list[str], str, str]:
    """返回（未提交的问题，HEAD 提交，当前分支）；没有提交或分支时对应空字符串。"""
    output = git_output(
        directory, "status", "--porcelain=v2", "--branch", "--untracked-files=normal"
    )
    head = branch = ""
    staged = unstaged = untracked = conflicts = 0
    for line in output.splitlines():
        if line.startswith("# branch.oid "):
            value = line[len("# branch.oid "):]
            head = "" if value == "(initial)" else value
        elif line.startswith("# branch.head "):
            value = line[len("# branch.head "):]
            branch = "" if value == "(detached)" else value
        elif line.startswith(("1 ", "2 ")):
            # 第 3、4 个字符分别是暂存区和工作区的状态，"." 表示没有变化。
            staged += line[2] != "."
            unstaged += line[3] != "."
        elif line.startswith("u "):
            conflicts += 1
        elif line.startswith("? "):
            untracked += 1

    problems = []
    if conflicts:
        problems.append(f"{conflicts} 个文件有未解决的冲突")
    if staged:
        problems.append(f"暂存区有 {staged} 个文件未提交")
    if unstaged:
        problems.append(f"工作区有 {unstaged} 个文件已修改")
    if untracked:
        problems.append(f"有 {untracked} 个未跟踪的文件或目录")
    return problems, head, branch


def find_remote_branch(directory: Path, branch: str) -> tuple[str, str]:
    """返回当前分支对应的（远端名，远端 ref）。"""
    remote = git_config(directory, f"branch.{branch}.remote")
    reference = git_config(directory, f"branch.{branch}.merge")
    if remote and reference:
        if remote == ".":
            raise CheckError(f"分支 {branch} 的上游是本地分支，没有对应的远端")
        return remote, reference

    remotes = git_output(directory, "remote").splitlines()
    if not remotes:
        raise CheckError("没有配置远端")
    if "origin" in remotes:
        remote = "origin"
    elif len(remotes) == 1:
        remote = remotes[0]
    else:
        raise CheckError(f"分支 {branch} 没有设置上游，且有多个远端，无法确定和谁比较")
    return remote, f"refs/heads/{branch}"


def query_remote_commit(directory: Path, remote: str, reference: str) -> str:
    """实时查询远端分支的提交；分支不存在时返回空字符串。"""
    try:
        result = run_git(
            directory, "ls-remote", remote, reference, timeout=CONFIG.remote_timeout
        )
    except subprocess.TimeoutExpired:
        raise CheckError(f"查询远端 {remote} 超时（{CONFIG.remote_timeout:g} 秒）") from None
    if result.returncode != 0:
        raise CheckError(f"无法查询远端 {remote}：{error_text(result)}")
    for line in result.stdout.splitlines():
        commit, _, name = line.partition("\t")
        # ls-remote 按结尾匹配，可能带出其他 ref，这里要求完全相同。
        if name == reference:
            return commit
    return ""


def check_remote(directory: Path, head: str, branch: str) -> Optional[str]:
    """HEAD 与远端一致时返回 None，否则返回问题描述。"""
    if not branch:
        return "HEAD 不在任何分支上（detached），无法和远端比较"
    if not head:
        return f"分支 {branch} 还没有任何提交"

    remote, reference = find_remote_branch(directory, branch)
    prefix = "refs/heads/"
    short_name = reference[len(prefix):] if reference.startswith(prefix) else reference
    label = f"{remote}/{short_name}"

    remote_commit = query_remote_commit(directory, remote, reference)
    if not remote_commit:
        return f"远端没有分支 {label}，本地分支 {branch} 未推送"
    if remote_commit == head:
        return None

    exists = run_git(directory, "cat-file", "-e", f"{remote_commit}^{{commit}}")
    if exists.returncode != 0:
        # 远端提交还没有 fetch 到本地，算不出准确的落后数量。
        message = f"{label} 有本地没有的提交（尚未 fetch）"
        unpushed = int(
            git_output(directory, "rev-list", "--count", "HEAD", "--not", f"--remotes={remote}")
        )
        return f"{message}，本地另有 {unpushed} 个提交未推送" if unpushed else message

    ahead, behind = map(
        int,
        git_output(
            directory, "rev-list", "--left-right", "--count", f"HEAD...{remote_commit}"
        ).split(),
    )
    if ahead and behind:
        return f"与 {label} 分叉：{ahead} 个提交未推送，落后 {behind} 个提交"
    if ahead:
        return f"领先 {label}：{ahead} 个提交未推送"
    return f"落后 {label} {behind} 个提交"


def check_directory(directory: Path) -> list[str]:
    """返回该子目录的全部问题；空列表表示 Clean。"""
    problems: list[str] = []
    try:
        ensure_repository(directory)
        problems, head, branch = check_local(directory)
        remote_problem = check_remote(directory, head, branch)
        if remote_problem:
            problems.append(remote_problem)
    except CheckError as exc:
        problems.append(str(exc))
    except OSError as exc:
        problems.append(f"无法检查：{exc}")
    return problems


def list_subdirectories() -> list[Path]:
    if CONFIG.workers < 1:
        raise ValueError("workers 必须大于等于 1")
    if CONFIG.remote_timeout <= 0:
        raise ValueError("remote_timeout 必须大于 0")
    root = CONFIG.root_directory.expanduser()
    if not root.is_dir():
        raise ValueError(f"root_directory 不是目录或不存在：{root}")
    return sorted(
        (path for path in root.iterdir() if path.is_dir()),
        key=lambda path: path.name.casefold(),
    )


def main() -> int:
    if len(sys.argv) > 1:
        print("本脚本不接受命令行参数，请修改脚本顶部的 Config。", file=sys.stderr)
        return 2
    if shutil.which("git") is None:
        print("找不到命令：git", file=sys.stderr)
        return 2
    try:
        directories = list_subdirectories()
    except (ValueError, OSError) as exc:
        print(f"配置有误：{exc}", file=sys.stderr)
        return 2

    clean = 0
    executor = ThreadPoolExecutor(max_workers=CONFIG.workers)
    try:
        # map 按目录顺序返回结果，输出顺序固定。
        for directory, problems in zip(
            directories, executor.map(check_directory, directories)
        ):
            clean += not problems
            print(f"{directory.name}: {'；'.join(problems) or 'Clean'}", flush=True)
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr, flush=True)
        # 直接退出，不等待其他线程里的网络查询。
        os._exit(130)
    executor.shutdown()

    print(f"\n共 {len(directories)} 个子目录：{clean} 个 Clean，{len(directories) - clean} 个有问题")
    return 0 if clean == len(directories) else 1


if __name__ == "__main__":
    raise SystemExit(main())
