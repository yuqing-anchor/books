#!/usr/bin/env python3
"""扫描项目目录生成树状 README.md，将书籍变更自动 commit、push，并镜像同步到 iCloud Drive。"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
README_NAME = "README.md"
README = ROOT / README_NAME

SKIP_DIRS = {".git", ".workbuddy", "__pycache__"}
SKIP_FILES = {README_NAME, Path(__file__).name}
# 系统垃圾文件：不进 README，也不提交
IGNORED_NAMES = {".DS_Store", "Thumbs.db"}
# 不纳入提交的路径（项目内部数据）
EXCLUDE_FROM_COMMIT = (".workbuddy",)
# iCloud Drive 同步目标（macOS 本地挂载目录，系统自动上传）
ICLOUD_DIR = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/ebooks"
# 不同步到 iCloud 的内容
ICLOUD_EXCLUDES = (".git", ".workbuddy", "__pycache__", *sorted(IGNORED_NAMES))


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        check=check,
        capture_output=True,
        text=True,
    )


def build_tree(directory: Path, prefix: str = "") -> list[str]:
    entries = [
        p for p in directory.iterdir()
        if p.name not in SKIP_DIRS and p.name not in SKIP_FILES and p.name not in IGNORED_NAMES
    ]
    # 目录在前、文件在后，各自按名称排序
    entries.sort(key=lambda p: (p.is_file(), p.name.lower()))

    lines: list[str] = []
    for i, entry in enumerate(entries):
        last = i == len(entries) - 1
        connector = "└── " if last else "├── "
        name = entry.name + ("/" if entry.is_dir() else "")
        lines.append(f"{prefix}{connector}{name}")
        if entry.is_dir():
            child_prefix = prefix + ("    " if last else "│   ")
            lines.extend(build_tree(entry, child_prefix))
    return lines


def update_readme() -> bool:
    """重新生成 README.md，返回文件内容是否有变化。"""
    old = README.read_text(encoding="utf-8") if README.exists() else ""
    tree = [f"{ROOT.name}/"] + build_tree(ROOT)
    content = "# books\n\n```\n" + "\n".join(tree) + "\n```\n"
    if content == old:
        return False
    README.write_text(content, encoding="utf-8")
    return True


def collect_changes() -> list[tuple[str, str, str | None]]:
    """解析 git status，返回 (状态, 路径, 旧路径) 列表，排除不提交的路径。"""
    raw = git("status", "--porcelain", "-z", "--untracked-files=all").stdout
    tokens = raw.split("\0")
    changes: list[tuple[str, str, str | None]] = []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if not entry:
            continue
        code, path = entry[:2], entry[3:]
        old_path = None
        if "R" in code or "C" in code:
            old_path = tokens[i]
            i += 1
        # 忽略未跟踪的系统垃圾文件，但已跟踪文件的删除仍需记录
        if Path(path).name in IGNORED_NAMES and "D" not in code:
            continue
        if any(path == p or path.startswith(p + "/") for p in EXCLUDE_FROM_COMMIT):
            continue
        changes.append((code, path, old_path))
    return changes


def classify(code: str) -> str:
    if code == "??" or "A" in code:
        return "新增"
    if "D" in code:
        return "删除"
    if "R" in code:
        return "重命名"
    if "C" in code:
        return "复制"
    return "更新"


def build_commit_message(changes: list[tuple[str, str, str | None]]) -> str:
    groups: dict[str, list[str]] = {"新增": [], "删除": [], "重命名": [], "复制": [], "更新": []}
    for code, path, old_path in changes:
        kind = classify(code)
        line = f"- {old_path} -> {path}" if old_path else f"- {path}"
        groups[kind].append(line)

    body_parts = []
    for kind in ("新增", "删除", "重命名", "复制", "更新"):
        if groups[kind]:
            body_parts.append(f"{kind} ({len(groups[kind])}):\n" + "\n".join(groups[kind]))

    subject = "chore(books): 同步书籍变更"
    return subject + "\n\n" + "\n\n".join(body_parts)


def ensure_identity_args() -> list[str]:
    """缺少 git 用户配置时，回退到最近一次提交的作者身份。"""
    args: list[str] = []
    for key in ("user.name", "user.email"):
        if not git("config", key, check=False).stdout.strip():
            fmt = "%an" if key == "user.name" else "%ae"
            fallback = git("log", "-1", f"--format={fmt}", check=False).stdout.strip()
            if not fallback:
                sys.exit(f"错误: 未配置 git {key}，且仓库内没有可回退的历史提交作者")
            args += ["-c", f"{key}={fallback}"]
    return args


def sync_icloud() -> None:
    """将仓库工作区镜像到 iCloud Drive；系统会自动上传到云端。"""
    if ROOT == ICLOUD_DIR or ICLOUD_DIR in ROOT.parents:
        print("仓库已在 iCloud Drive 目录内，由系统自动同步，跳过 rsync")
        return
    if not ICLOUD_DIR.parent.exists():
        print("提示: 未找到 iCloud Drive 目录，跳过 iCloud 同步")
        return
    ICLOUD_DIR.mkdir(parents=True, exist_ok=True)
    args = ["rsync", "-a", "--delete"]
    for name in ICLOUD_EXCLUDES:
        args.append(f"--exclude={name}")
    result = subprocess.run(
        [*args, f"{ROOT}/", f"{ICLOUD_DIR}/"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(f"iCloud 同步失败:\n{(result.stderr or result.stdout).strip()}")
    print(f"已同步到 iCloud: {ICLOUD_DIR}")


def push() -> None:
    """推送到远程仓库；无上游分支时自动设置 upstream；成功后同步 iCloud。"""
    remotes = git("remote", check=False).stdout.split()
    if not remotes:
        print("提示: 未配置远程仓库，跳过 push")
        sync_icloud()
        return
    has_upstream = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False).returncode == 0
    args = ["push"] if has_upstream else ["push", "-u", remotes[0], "HEAD"]
    result = git(*args, check=False)
    if result.returncode != 0:
        sys.exit(f"push 失败:\n{(result.stderr or result.stdout).strip()}")
    print("已 push 到远程仓库")
    sync_icloud()


def push_if_ahead() -> None:
    """本地领先上游分支时补推送（例如上次 push 失败后重试）。"""
    ahead = git("rev-list", "--count", "@{u}..HEAD", check=False)
    if ahead.returncode == 0 and ahead.stdout.strip() not in ("", "0"):
        push()


def main() -> None:
    # 第一步：更新 README，并从 git 状态读取本次书籍的新增 / 删除 / 更新
    readme_changed = update_readme()
    changes = collect_changes()
    if not changes:
        print("没有需要提交的变更" + ("（README 已更新）" if readme_changed else ""))
        push_if_ahead()
        return

    # 第二步：暂存（排除内部目录）并生成 commit log
    excludes = [f":(exclude){p}" for p in EXCLUDE_FROM_COMMIT] + [
        f":(exclude,glob)**/{name}" for name in sorted(IGNORED_NAMES)
    ]
    git("add", "-A", "--", ".", *excludes)
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        print("暂存区为空，跳过提交")
        push_if_ahead()
        return

    message = build_commit_message(changes)
    args = ensure_identity_args() + ["commit", "-m", message]
    result = git(*args, check=False)
    if result.returncode != 0:
        sys.exit(f"提交失败:\n{result.stderr.strip()}")
    print(result.stdout.strip())

    # 第三步：push 到远程仓库
    push()


if __name__ == "__main__":
    main()
