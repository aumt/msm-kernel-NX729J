#!/usr/bin/env python3
"""
检查各内核分支里的 SUSFS 是否提供本次 BakaSU（KernelSU 分支）需要的全部接口。

用法:
    check_susfs_bakasu_compat.py <BakaSU/kernel 目录> [分支名...]

若不给分支名，会扫描 origin 下所有 nx729j-5.15.* 分支。
以 git show origin/<branch>:<path> 读取分支里的 SUSFS 文件，不切换工作区。
有任一分支缺少接口时退出码 1（GitHub Actions 会标记 job 失败 -> 邮件通知）。
"""
import os
import re
import subprocess
import sys

SUSFS_FILES = (
    "include/linux/susfs.h",
    "include/linux/susfs_def.h",
    "fs/susfs.c",
)

TOKEN_RE = r"\bsusfs_[A-Za-z0-9_]+\b"
CMD_RE = r"\bCMD_SUSFS_[A-Z0-9_]+\b"


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def strip_comments_and_literals(src):
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    src = re.sub(r"//[^\n]*", " ", src)
    src = re.sub(r'"(?:\\.|[^"\\])*"', '""', src)
    src = re.sub(r"'(?:\\.|[^'\\])*'", "''", src)
    # 避免 #include <linux/susfs_def.h> 里的文件名被当作符号
    src = re.sub(r"(?m)^\s*#\s*include[^\n]*", "", src)
    return src


def collect_bakasu_requirements(ksu_kernel):
    tokens = set()
    cmds = set()
    own_defs = set()

    for root, dirs, files in os.walk(ksu_kernel):
        dirs[:] = [d for d in dirs if d != ".git"]
        for fn in files:
            if not fn.endswith((".c", ".h")):
                continue
            raw = read_text(os.path.join(root, fn))
            if not raw:
                continue
            body = strip_comments_and_literals(raw)

            tokens.update(re.findall(TOKEN_RE, body))
            cmds.update(re.findall(CMD_RE, body))

            # BakaSU 自己定义/声明的内部符号，不需要 SUSFS 提供；
            # 注意 extern 声明（如 extern int susfs_add_sus_type(...)）不算自己提供。
            for m in re.finditer(
                r"\b(susfs_[A-Za-z0-9_]+)\s*\([^;{}]*\)\s*\{", body
            ):
                own_defs.add(m.group(1))
            for m in re.finditer(
                r"(?m)^\s*(?!\s*extern\b)(?:static\s+)?(?:inline\s+)?"
                r"(?:const\s+)?[A-Za-z_][A-Za-z0-9_\s\*]*\b"
                r"(susfs_[A-Za-z0-9_]+)\s*(?:=|;|\[)",
                body,
            ):
                own_defs.add(m.group(1))
            # BakaSU 头文件里不带 extern 的函数原型（例如 susfs_set_ksu_sid）也是自己的符号
            for m in re.finditer(
                r"(?m)^[ \t]*(?!extern\b)"
                r"(?!(?:return|if|else|for|while|switch|case|goto|break|continue)\b)"
                r"[A-Za-z_][A-Za-z0-9_\s\*]*\b"
                r"(susfs_[A-Za-z0-9_]+)\s*\([^;{}]*\)\s*;",
                body,
            ):
                own_defs.add(m.group(1))
            for m in re.finditer(r"(?m)^\s*#\s*define\s+(susfs_[A-Za-z0-9_]+)", body):
                own_defs.add(m.group(1))

    required_tokens = sorted(t for t in tokens if t not in own_defs)
    return required_tokens, sorted(cmds), sorted(own_defs)


def git_show(ref, path):
    try:
        out = subprocess.check_output(
            ["git", "show", f"{ref}:{path}"],
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
        )
        return out
    except subprocess.CalledProcessError:
        return ""


def list_branches():
    out = subprocess.check_output(
        [
            "git",
            "for-each-ref",
            "--format=%(refname:strip=3)",
            "refs/remotes/origin/nx729j-5.15.*",
        ],
        text=True,
    )
    branches = sorted({b.strip() for b in out.splitlines() if b.strip()})
    return branches


def check_branch(branch, required_tokens, required_cmds):
    ref = f"origin/{branch}"
    sha = subprocess.run(
        ["git", "rev-parse", "--short=12", ref],
        capture_output=True,
        text=True,
    ).stdout.strip() or "?"

    provided_text = []
    found_files = []
    raw_header = ""
    for path in SUSFS_FILES:
        content = git_show(ref, path)
        if content:
            found_files.append(path)
            if path == "include/linux/susfs.h":
                raw_header = content
            provided_text.append(strip_comments_and_literals(content))
    provided = "\n".join(provided_text)

    version = "?"
    m = re.search(r'#define\s+SUSFS_VERSION\s+"([^"]+)"', raw_header)
    if m:
        version = m.group(1)

    missing_tokens = [
        t for t in required_tokens if not re.search(rf"\b{re.escape(t)}\b", provided)
    ]
    missing_cmds = [
        c for c in required_cmds if not re.search(rf"\b{re.escape(c)}\b", provided)
    ]
    ok = bool(found_files) and not missing_tokens and not missing_cmds
    return {
        "branch": branch,
        "sha": sha,
        "version": version,
        "found_files": found_files,
        "missing_tokens": missing_tokens,
        "missing_cmds": missing_cmds,
        "ok": ok,
    }


def main():
    if len(sys.argv) < 2:
        print("usage: check_susfs_bakasu_compat.py <BakaSU/kernel> [branch...]")
        return 2

    ksu_kernel = sys.argv[1]
    branches = sys.argv[2:] or list_branches()
    if not branches:
        print("::error::没有找到任何 nx729j-5.15.* 分支可检查")
        return 1

    required_tokens, required_cmds, own_defs = collect_bakasu_requirements(ksu_kernel)
    print(f"BakaSU kernel dir: {ksu_kernel}")
    print(
        f"需要 SUSFS 提供的符号 {len(required_tokens)} 个，CMD 宏 {len(required_cmds)} 个"
        f"（已排除 BakaSU 自有定义 {len(own_defs)} 个）"
    )
    print("  tokens:", " ".join(required_tokens))
    print("  cmds  :", " ".join(required_cmds))
    print()

    results = []
    for br in branches:
        r = check_branch(br, required_tokens, required_cmds)
        results.append(r)
        status = "PASS" if r["ok"] else "FAIL"
        print(
            f"[{status}] {br} @ {r['sha']}  SUSFS_VERSION={r['version']}  "
            f"files={', '.join(r['found_files']) or 'none'}"
        )
        if r["missing_tokens"]:
            print("    missing tokens:", " ".join(r["missing_tokens"]))
            print(
                "::error::"
                f"{br} 的 SUSFS 缺少 BakaSU 需要的符号: "
                + " ".join(r["missing_tokens"])
            )
        if r["missing_cmds"]:
            print("    missing cmds  :", " ".join(r["missing_cmds"]))
            print(
                "::error::"
                f"{br} 的 SUSFS 缺少 BakaSU 需要的 CMD 宏: "
                + " ".join(r["missing_cmds"])
            )

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### SUSFS × BakaSU 兼容性检测\n\n")
            f.write(f"- BakaSU 需要符号：{len(required_tokens)} 个，CMD 宏：{len(required_cmds)} 个\n\n")
            f.write("| 分支 | 提交 | SUSFS_VERSION | 结果 | 缺失 |\n")
            f.write("|---|---|---|---|---|\n")
            for r in results:
                missing = " ".join(r["missing_tokens"] + r["missing_cmds"]) or "-"
                f.write(
                    f"| {r['branch']} | `{r['sha']}` | {r['version']} | "
                    f"{'✅ PASS' if r['ok'] else '❌ FAIL'} | {missing} |\n"
                )

    failed = [r for r in results if not r["ok"]]
    if failed:
        print(f"\n失败分支数: {len(failed)}/{len(results)}")
        return 1
    print(f"\n全部 {len(results)} 个分支兼容")
    return 0


if __name__ == "__main__":
    sys.exit(main())
