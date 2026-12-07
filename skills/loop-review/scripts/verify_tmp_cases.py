#!/usr/bin/env python3
"""Isolated self-tests for .tmp read-only warnings, dirty-tree guards, and own/external ship flows."""

from __future__ import annotations

import json, os, pathlib, shutil, subprocess, sys

SCRIPTS = pathlib.Path(__file__).resolve().parent
DEVLOOP_OPS = SCRIPTS / "devloop_ops.py"


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _run(cmd: list[str], cwd: pathlib.Path, stdin_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), input=stdin_text, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)


def _git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return _run(["git", *args], cwd)


def _ops(*args: str, cwd: pathlib.Path, stdin_text: str | None = None) -> tuple[int, dict]:
    proc = _run([sys.executable, str(DEVLOOP_OPS), *args, "--json"], cwd, stdin_text=stdin_text)
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}


def _remove_tmp(path: pathlib.Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _init_git_repo(repo: pathlib.Path, gitignore: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init", "-b", "main").returncode == 0
    _git(repo, "config", "user.name", "Test Bot")
    _git(repo, "config", "user.email", "test@users.noreply.github.com")
    _write(repo / "app.py", "def run():\n    return 1\n")
    if gitignore:
        _write(repo / ".gitignore", gitignore)
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "init").returncode == 0


def _handoff_text(branch: str, base: str, scope: str = "app.py") -> str:
    return (
        f"# 交接\n\n| 字段 | 内容 |\n| --- | --- |\n| 版本 / 主题 | `v0.1 / tmp` |\n"
        f"| 分支 | `{branch}` |\n| 基线 SHA | `{base}` |\n| 改动范围 | `{scope}` |\n"
        "| 自测与返工验证证据 | `pytest -> exit 0` |\n\n## 文档同步声明\n\n| 文档 | 状态 | 摘要 |\n| --- | --- |\n"
        "| `DECISIONS.md` | `已更新` | 新增条目 |\n| `FEATURE_MAP.md` | `已更新` | 新增功能行 |\n"
    )


def _seed_own_repo(repo: pathlib.Path, branch: str = "feat/v0.1-tmp", gitignore: str = "/.tmp\n", track_tmp: bool = False) -> str:
    _init_git_repo(repo, gitignore)
    assert _ops("init", "--cwd", str(repo), "--mode", "own", cwd=repo)[0] == 0
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "init devloop").returncode == 0
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "checkout", "-b", branch).returncode == 0
    _write(repo / "app.py", "def run():\n    return 2\n")
    if track_tmp:
        _write(repo / ".tmp" / "keep.txt", "tracked-keep\n")
    _write(repo / "DECISIONS.md", "# DECISIONS\n\n2026-12-07 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(repo / "FEATURE_MAP.md", "# FEATURE_MAP\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | X | `x` | `t` |\n")
    _write(repo / ".loop" / "handoff.md", _handoff_text(branch, base, "app.py, .tmp/keep.txt" if track_tmp else "app.py"))
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "cand").returncode == 0
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _seed_external_repo(repo: pathlib.Path, branch: str = "feat/v0.1-ext") -> str:
    _init_git_repo(repo, "/.tmp\n")
    assert _git(repo, "check-ignore", ".tmp").returncode == 0
    excl = repo / ".git" / "info" / "exclude"
    excl.write_text(excl.read_text(encoding="utf-8") + "\n/.loop/\n", encoding="utf-8", newline="\n")
    assert _ops("init", "--cwd", str(repo), "--mode", "external", cwd=repo)[0] == 0
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "checkout", "-b", branch).returncode == 0
    _write(repo / "app.py", "def run():\n    return 3\n")
    assert _git(repo, "add", "app.py").returncode == 0 and _git(repo, "commit", "-m", "ext cand").returncode == 0
    _write(repo / ".loop" / "DECISIONS.md", "# DECISIONS\n\n2026-12-07 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(repo / ".loop" / "FEATURE_MAP.md", "# FEATURE_MAP\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | X | `x` | `t` |\n")
    _write(repo / ".loop" / "handoff.md", _handoff_text(branch, base))
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _check_preflight_and_review_tolerance(work: pathlib.Path, repo: pathlib.Path, cand_sha: str) -> None:
    code0, pf0 = _ops("preflight", "--cwd", str(repo), cwd=repo)
    assert code0 == 0 and pf0["status"] == "PASSED" and pf0["warnings"] == [], pf0
    _write(repo / ".tmp" / "proto.py", "print(1)\n")
    code1, pf1 = _ops("preflight", "--cwd", str(repo), cwd=repo)
    repo_tmp = str((repo / ".tmp").resolve())
    assert code1 == 0 and pf1["status"] == "PASSED" and len(pf1["warnings"]) == 1, pf1
    assert "[TMP_RESIDUAL]" in pf1["warnings"][0] and repo_tmp in pf1["warnings"][0], pf1
    assert _ops("review-status", "--cwd", str(repo), cwd=repo)[1]["recommended_next"] == "/loop-review"

    wt = work / "tmp-wt"
    assert _git(repo, "worktree", "add", "--detach", str(wt), cand_sha).returncode == 0
    (wt / ".tmp").mkdir()
    code_w, pf_w = _ops("preflight", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-tmp", cwd=wt)
    wt_tmp = str((wt / ".tmp").resolve())
    assert code_w == 0 and len(pf_w["warnings"]) == 2, pf_w
    assert any(wt_tmp in w for w in pf_w["warnings"]) and any(repo_tmp in w for w in pf_w["warnings"]), pf_w
    body = "# 审查\n\nok.\n"
    c1, _ = _ops("review-record", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-tmp", "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=wt, stdin_text=body)
    c2, r2 = _ops("review-record", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-tmp", "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=wt, stdin_text=body)
    assert c1 == 0 and c2 == 0 and r2.get("idempotent") is True, r2
    assert _git(repo, "worktree", "remove", "--force", str(wt)).returncode == 0


def _check_adjudicate_tolerance(repo: pathlib.Path, cand_sha: str) -> None:
    for idx in (2, 3):
        assert _ops("review-record", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=repo, stdin_text=f"# r{idx}\nP1-{idx}\n")[0] == 0
    ca1, _ = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--reason", "accept residual risk", "--accepted-items", "r03:P1-3", cwd=repo)
    ca2, a2 = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--reason", "accept residual risk", "--accepted-items", "r03:P1-3", cwd=repo)
    assert ca1 == 0 and ca2 == 0 and a2.get("idempotent") is True, a2


def _check_own_tracked_and_dirty_guards(work: pathlib.Path) -> None:
    repo = work / "v026-own-tracked"
    cand = _seed_own_repo(repo, branch="feat/v0.1-tracked", gitignore="", track_tmp=True)
    assert _ops("review-record", "--cwd", str(repo), "--reviewed-sha", cand, "--verdict", "pass", cwd=repo, stdin_text="# ok\n")[0] == 0
    cg, rg = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--tag", "v0.1", "--ports", "none", cwd=repo)
    assert cg == 0 and rg["status"] == "PASSED" and any("[TMP_RESIDUAL]" in w for w in rg["warnings"]), rg
    assert (repo / ".tmp" / "keep.txt").read_text(encoding="utf-8") == "tracked-keep\n"

    assert _git(repo, "config", "status.showUntrackedFiles", "no").returncode == 0
    _write(repo / ".tmp" / "dirty.txt", "untracked\n")
    cd, rd = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--tag", "v0.1", "--ports", "none", cwd=repo)
    assert cd == 1 and any("[DIRTY_WORKTREE]" in v for v in rd["violations"]) and any("[TMP_RESIDUAL]" in w for w in rd["warnings"]), rd
    assert (repo / ".tmp" / "dirty.txt").read_text(encoding="utf-8") == "untracked\n"
    (repo / ".tmp" / "dirty.txt").unlink()

    assert _git(repo, "checkout", "--no-overwrite-ignore", "main").returncode == 0
    assert _git(repo, "merge", "--no-overwrite-ignore", "--ff-only", "feat/v0.1-tracked").returncode == 0
    assert _git(repo, "tag", "-a", "v0.1", "-m", "release v0.1").returncode == 0
    assert _ops("release-gate", "--cwd", str(repo), "--phase", "post-tag", "--tag", "v0.1", "--branch", "main", "--reviewed-sha", cand, cwd=repo)[0] == 0
    cs1, rs1 = _ops("ship-record", "--cwd", str(repo), "--mode", "own", "--tag", "v0.1", "--reviewed-sha", cand, cwd=repo)
    assert cs1 == 0 and rs1["status"] == "PASSED" and any("[TMP_RESIDUAL]" in w for w in rs1["warnings"]), rs1
    receipt_bytes = pathlib.Path(rs1["receipt_path"]).read_bytes()
    cs2, rs2 = _ops("ship-record", "--cwd", str(repo), "--mode", "own", "--tag", "v0.1", "--reviewed-sha", cand, cwd=repo)
    assert cs2 == 0 and rs2.get("idempotent") is True and pathlib.Path(rs2["receipt_path"]).read_bytes() == receipt_bytes, rs2
    assert _ops("review-archive", "--cwd", str(repo), "--tag", "v0.1", cwd=repo)[0] == 0
    assert (repo / ".tmp" / "keep.txt").read_text(encoding="utf-8") == "tracked-keep\n"


def _check_own_no_overwrite_ignore_collision(work: pathlib.Path) -> None:
    repo = work / "v026-own-collision"
    _init_git_repo(repo, "/.tmp\n")
    assert _git(repo, "checkout", "-b", "feat/v0.1-col").returncode == 0
    _write(repo / ".tmp" / "cache.bin", "committed-version\n")
    assert _git(repo, "add", "-f", ".tmp/cache.bin").returncode == 0 and _git(repo, "commit", "-m", "track cache").returncode == 0
    assert _git(repo, "checkout", "main").returncode == 0
    _write(repo / ".tmp" / "cache.bin", "local-cache\n")
    merged = _git(repo, "merge", "--no-overwrite-ignore", "--ff-only", "feat/v0.1-col")
    assert merged.returncode != 0, merged.stdout
    assert (repo / ".tmp" / "cache.bin").read_text(encoding="utf-8") == "local-cache\n"
    assert _git(repo, "rev-parse", "-q", "--verify", "refs/tags/v0.1").returncode != 0


def _check_external_symlink(wt: pathlib.Path, repo: pathlib.Path, cand: str) -> str:
    wt_tmp = wt / ".tmp"
    _remove_tmp(wt_tmp)
    try:
        os.symlink(str(wt / "missing-target"), str(wt_tmp))
    except OSError:
        return "symlink=skipped(os)"
    cg, rg = _ops("release-gate", "--cwd", str(wt), "--state-root", str(repo), "--phase", "pre-merge", "--mode", "external", "--version", "v0.1", "--branch", "feat/v0.1-ext", "--reviewed-sha", cand, "--ports", "none", cwd=wt)
    assert cg == 0 and len(rg["warnings"]) == 2 and wt_tmp.is_symlink(), rg
    wt_tmp.unlink()
    return "symlink=checked"


def _check_external_tmp_and_leak(work: pathlib.Path) -> str:
    repo = work / "v026-ext"
    cand = _seed_external_repo(repo)
    wt = work / "v026-ext-wt"
    assert _git(repo, "worktree", "add", "--detach", str(wt), cand).returncode == 0
    assert _ops("review-record", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-ext", "--reviewed-sha", cand, "--verdict", "pass", cwd=wt, stdin_text="# ok\n")[0] == 0

    cs0, rs0 = _ops("ship-record", "--cwd", str(wt), "--state-root", str(repo), "--mode", "external", "--version", "v0.1", "--branch", "feat/v0.1-ext", "--reviewed-sha", cand, cwd=wt)
    assert cs0 == 0 and rs0["warnings"] == [], rs0
    receipt_bytes = pathlib.Path(rs0["receipt_path"]).read_bytes()

    _write(repo / ".tmp" / "state-cache.txt", "state-keep\n")
    cases = [
        ("dir", lambda p: _write(p / "c.txt", "wt-keep\n")),
        ("empty_dir", lambda p: p.mkdir()),
        ("regular_file", lambda p: p.write_text("file-keep\n", encoding="utf-8")),
    ]
    for label, creator in cases:
        wt_tmp = wt / ".tmp"
        _remove_tmp(wt_tmp)
        creator(wt_tmp)
        cg, rg = _ops("release-gate", "--cwd", str(wt), "--state-root", str(repo), "--phase", "pre-merge", "--mode", "external", "--version", "v0.1", "--branch", "feat/v0.1-ext", "--reviewed-sha", cand, "--ports", "none", cwd=wt)
        cs, rs = _ops("ship-record", "--cwd", str(wt), "--state-root", str(repo), "--mode", "external", "--version", "v0.1", "--branch", "feat/v0.1-ext", "--reviewed-sha", cand, cwd=wt)
        assert cg == 0 and rg["status"] == "PASSED" and len(rg["warnings"]) == 2, (label, rg)
        assert cs == 0 and rs.get("idempotent") is True and len(rs["warnings"]) == 2, (label, rs)
        assert pathlib.Path(rs["receipt_path"]).read_bytes() == receipt_bytes
        assert (repo / ".tmp" / "state-cache.txt").read_text(encoding="utf-8") == "state-keep\n"

    symlink_note = _check_external_symlink(wt, repo, cand)
    assert _git(repo, "worktree", "remove", "--force", str(wt)).returncode == 0
    assert _git(repo, "add", "-f", ".loop/handoff.md").returncode == 0 and _git(repo, "commit", "-m", "leak").returncode == 0
    cl, rl = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--mode", "external", "--version", "v0.1", "--branch", "feat/v0.1-ext", "--reviewed-sha", cand, "--ports", "none", cwd=repo)
    assert cl == 1 and any("[EXTERNAL_LEAK]" in v for v in rl["violations"]) and any("[TMP_RESIDUAL]" in w for w in rl["warnings"]), rl
    assert (repo / ".tmp" / "state-cache.txt").read_text(encoding="utf-8") == "state-keep\n"
    return symlink_note


def check_v024_tmp_guards(work: pathlib.Path) -> str:
    repo = work / "v024-tmp"
    cand_sha = _seed_own_repo(repo)
    _check_preflight_and_review_tolerance(work, repo, cand_sha)
    _check_adjudicate_tolerance(repo, cand_sha)
    _check_own_tracked_and_dirty_guards(work)
    _check_own_no_overwrite_ignore_collision(work)
    symlink_note = _check_external_tmp_and_leak(work)
    return f"v0.26 .tmp guards: preflight/pre-merge/ship-record warnings, tracked+ignored preservation, showUntrackedFiles=no, no-overwrite-ignore, external+leak ({symlink_note})"
