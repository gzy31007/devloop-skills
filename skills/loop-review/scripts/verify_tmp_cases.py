#!/usr/bin/env python3
"""Isolated self-tests for .tmp residual warnings in preflight and hard gates in ship."""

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


def _seed_repo(repo: pathlib.Path, branch: str = "feat/v0.1-tmp") -> str:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init", "-b", "main").returncode == 0
    _git(repo, "config", "user.name", "Test Bot")
    _git(repo, "config", "user.email", "test@users.noreply.github.com")
    _write(repo / "app.py", "def run():\n    return 1\n")
    _write(repo / ".gitignore", "/.tmp/\n")
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "init").returncode == 0
    assert _ops("init", "--cwd", str(repo), "--mode", "own", cwd=repo)[0] == 0
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "init devloop").returncode == 0
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "checkout", "-b", branch).returncode == 0
    _write(repo / "app.py", "def run():\n    return 2\n")
    _write(repo / "DECISIONS.md", "# DECISIONS\n\n2026-12-05 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(repo / "FEATURE_MAP.md", "# FEATURE_MAP\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | X | `x` | `t` |\n")
    ho = (
        f"# 交接\n\n| 字段 | 内容 |\n| --- | --- |\n| 版本 / 主题 | `v0.1 / tmp` |\n"
        f"| 分支 | `{branch}` |\n| 基线 SHA | `{base}` |\n| 改动范围 | `app.py` |\n"
        "| 自测与返工验证证据 | `pytest -> exit 0` |\n\n## 文档同步声明\n\n| 文档 | 状态 | 摘要 |\n| --- | --- |\n"
        "| `DECISIONS.md` | `已更新` | 新增条目 |\n| `FEATURE_MAP.md` | `已更新` | 新增功能行 |\n"
    )
    _write(repo / ".loop" / "handoff.md", ho)
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "cand").returncode == 0
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _remove_tmp(path: pathlib.Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _check_preflight_and_review_tolerance(work: pathlib.Path, repo: pathlib.Path, cand_sha: str) -> None:
    code0, pf0 = _ops("preflight", "--cwd", str(repo), cwd=repo)
    assert code0 == 0 and pf0["status"] == "PASSED" and pf0["warnings"] == [], pf0
    _write(repo / ".tmp" / "proto.py", "print(1)\n")
    code1, pf1 = _ops("preflight", "--cwd", str(repo), cwd=repo)
    repo_tmp = str((repo / ".tmp").resolve())
    assert code1 == 0 and pf1["status"] == "PASSED" and len(pf1["warnings"]) == 1, pf1
    assert "[TMP_RESIDUAL]" in pf1["warnings"][0] and repo_tmp in pf1["warnings"][0], pf1
    st = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
    assert st["recommended_next"] == "/loop-review", st

    wt = work / "tmp-wt"
    assert _git(repo, "worktree", "add", "--detach", str(wt), cand_sha).returncode == 0
    (wt / ".tmp").mkdir()
    code_w, pf_w = _ops("preflight", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-tmp", cwd=wt)
    wt_tmp = str((wt / ".tmp").resolve())
    assert code_w == 0 and len(pf_w["warnings"]) == 2, pf_w
    assert any(wt_tmp in w for w in pf_w["warnings"]) and any(repo_tmp in w for w in pf_w["warnings"]), pf_w
    body = "# 审查\n\nok.\n"
    c_r1, r1 = _ops("review-record", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-tmp", "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=wt, stdin_text=body)
    c_r2, r2 = _ops("review-record", "--cwd", str(wt), "--state-root", str(repo), "--branch", "feat/v0.1-tmp", "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=wt, stdin_text=body)
    assert c_r1 == 0 and c_r2 == 0 and r2.get("idempotent") is True, (r1, r2)
    assert _git(repo, "worktree", "remove", "--force", str(wt)).returncode == 0


def _check_adjudicate_and_ship_hard_gates(repo: pathlib.Path, cand_sha: str) -> None:
    for idx in (2, 3):
        c, r = _ops("review-record", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=repo, stdin_text=f"# r{idx}\nP1-{idx}\n")
        assert c == 0, r
    c_a1, a1 = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--reason", "accept residual risk", "--accepted-items", "r03:P1-3", cwd=repo)
    c_a2, a2 = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--reason", "accept residual risk", "--accepted-items", "r03:P1-3", cwd=repo)
    assert c_a1 == 0 and c_a2 == 0 and a2.get("idempotent") is True, (a1, a2)

    tmp_path = repo / ".tmp"
    _remove_tmp(tmp_path)
    cases: list[tuple[str, callable]] = [
        ("empty_dir", lambda p: p.mkdir()),
        ("regular_file", lambda p: p.write_text("x\n", encoding="utf-8")),
    ]
    def _try_broken_link(p: pathlib.Path) -> bool:
        try:
            os.symlink(str(repo / "missing-target"), str(p))
            return True
        except OSError:
            return False

    for label, creator in cases:
        creator(tmp_path)
        cg, rg = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--tag", "v0.1", "--ports", "none", cwd=repo)
        cs, rs = _ops("ship-record", "--cwd", str(repo), "--mode", "external", "--version", "v0.1", "--branch", "feat/v0.1-tmp", "--reviewed-sha", cand_sha, cwd=repo)
        assert cg == 1 and any("[TMP_RESIDUAL]" in v for v in rg["violations"]), (label, rg)
        assert cs == 1 and any("[TMP_RESIDUAL]" in v for v in rs["violations"]), (label, rs)
        _remove_tmp(tmp_path)

    if _try_broken_link(tmp_path):
        cg, rg = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--tag", "v0.1", "--ports", "none", cwd=repo)
        assert cg == 1 and any("[TMP_RESIDUAL]" in v for v in rg["violations"]), rg
        _remove_tmp(tmp_path)

    cg_ok, rg_ok = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--tag", "v0.1", "--ports", "none", cwd=repo)
    assert cg_ok == 0 and rg_ok["status"] == "PASSED", rg_ok


def check_v024_tmp_guards(work: pathlib.Path) -> str:
    repo = work / "v024-tmp"
    cand_sha = _seed_repo(repo)
    _check_preflight_and_review_tolerance(work, repo, cand_sha)
    _check_adjudicate_and_ship_hard_gates(repo, cand_sha)
    return "v0.24 .tmp guards: preflight warnings (cwd/worktree), status/record/adjudicate tolerance, pre-merge & ship-record hard gates"
