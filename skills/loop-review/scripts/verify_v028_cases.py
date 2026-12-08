#!/usr/bin/env python3
"""Isolated self-tests for v0.28: scoped reaper locks, --summary CLI output, and handoff history section."""

from __future__ import annotations

import json, os, pathlib, subprocess, sys, time

SCRIPTS = pathlib.Path(__file__).resolve().parent
DEVLOOP_OPS = SCRIPTS / "devloop_ops.py"
REAPER = SCRIPTS / "reap_and_run.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from devloop_ports import DEFAULT_LOCK, LOCK_FILE_ENV, lock_file
from verify_tmp_cases import _git, _handoff_text, _ops, _seed_own_repo, _write

STATUS_11_KEYS = {
    "status", "mode", "branch", "head_sha", "worktree_clean", "latest_verdict",
    "latest_reviewed_sha", "reject_count", "circuit_breaker_triggered", "recommended_next", "recommended_reason",
}
PREFLIGHT_SUMMARY_KEYS = {
    "status", "candidate_sha", "head_sha", "baseline_sha", "scope_key",
    "diff_files_count", "violations", "warnings", "handoff_sha256",
}


def _check_scoped_locks(work: pathlib.Path) -> None:
    d1, d2 = work / "lock-a", work / "lock-b"
    d1.mkdir(parents=True, exist_ok=True)
    d2.mkdir(parents=True, exist_ok=True)
    saved = os.environ.pop(LOCK_FILE_ENV, None)
    try:
        assert lock_file() == DEFAULT_LOCK
        p_posix_a = lock_file(cwd=d1, ports_spec="18700-18799", platform_name="posix")
        p_posix_b = lock_file(cwd=d2, ports_spec="18700-18799", platform_name="posix")
        assert p_posix_a != p_posix_b and "devloop-reaper-cwd-" in p_posix_a.name
        p_none_a = lock_file(cwd=d1, ports_spec="none", platform_name="nt")
        p_none_b = lock_file(cwd=d2, ports_spec="NONE", platform_name="nt")
        assert p_none_a != p_none_b and p_none_a == p_posix_a
        p_nt_1 = lock_file(cwd=d1, ports_spec="18750-18752", platform_name="nt")
        p_nt_2 = lock_file(cwd=d2, ports_spec="18752,18750,18751", platform_name="nt")
        p_nt_3 = lock_file(cwd=d1, ports_spec="18760-18762", platform_name="nt")
        assert p_nt_1 == p_nt_2 and p_nt_1 != p_nt_3 and "devloop-reaper-ports-" in p_nt_1.name
        try:
            lock_file(cwd=d1, ports_spec="18750--18752", platform_name="nt")
            raise AssertionError("expected ValueError for invalid ports_spec")
        except ValueError:
            pass
        custom = work / "override.lock"
        os.environ[LOCK_FILE_ENV] = str(custom)
        assert lock_file(cwd=d1, ports_spec="none", platform_name="posix") == custom
    finally:
        os.environ.pop(LOCK_FILE_ENV, None)
        if saved is not None:
            os.environ[LOCK_FILE_ENV] = saved

    env = os.environ.copy()
    env.pop("OMB_REAPER_LOCK_HELD", None)
    env.pop(LOCK_FILE_ENV, None)
    sleep_cmd = [sys.executable, "-c", "import time; time.sleep(0.6)"]
    t0 = time.monotonic()
    p1 = subprocess.Popen([sys.executable, str(REAPER), "--cwd", str(d1), "--ports", "none", "--", *sleep_cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p2 = subprocess.Popen([sys.executable, str(REAPER), "--cwd", str(d2), "--ports", "none", "--", *sleep_cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p1.wait(timeout=30) == 0 and p2.wait(timeout=30) == 0
    assert (time.monotonic() - t0) < 10.0


def _check_preflight_summary(work: pathlib.Path, repo: pathlib.Path, cand_sha: str) -> None:
    c_full, pf_full = _ops("preflight", "--cwd", str(repo), cwd=repo)
    c_sum, pf_sum = _ops("preflight", "--cwd", str(repo), "--summary", cwd=repo)
    assert c_full == 0 and c_sum == 0, (pf_full, pf_sum)
    assert "diff_files" in pf_full and "doc_fingerprints" in pf_full
    assert set(pf_sum.keys()) == PREFLIGHT_SUMMARY_KEYS, pf_sum
    assert pf_sum["candidate_sha"] == cand_sha and pf_sum["head_sha"] == cand_sha
    assert pf_sum["diff_files_count"] == len(pf_full["diff_files"]) and pf_sum["diff_files_count"] > 0
    assert pf_sum["handoff_sha256"] == pf_full["handoff_sha256"]
    non_git = work / "not-a-git-repo"
    non_git.mkdir(parents=True, exist_ok=True)
    c_ng, pf_ng = _ops("preflight", "--cwd", str(non_git), "--summary", cwd=non_git)
    assert c_ng == 2 and pf_ng["status"] == "FAILED" and "candidate_sha" not in pf_ng and pf_ng["violations"], pf_ng


def _check_status_summary_basics(work: pathlib.Path, repo: pathlib.Path) -> None:
    c_full, st_full = _ops("review-status", "--cwd", str(repo), cwd=repo)
    c_sum, st_sum = _ops("review-status", "--cwd", str(repo), "--summary", cwd=repo)
    assert c_full == 0 and c_sum == 0 and "active_records" in st_full and "active_records" not in st_sum
    assert STATUS_11_KEYS.issubset(st_sum.keys()) and st_sum.get("scope_key") == st_full["scope_key"], st_sum
    omitted = ("preflight_violations", "corrupt_records", "pass_stale", "shipped_scope", "released_tag", "handoff_stale", "latest_adjudicated", "pending_archive_count")
    assert not any(k in st_sum for k in omitted), st_sum
    non_git = work / "not-a-git-repo"
    c_ng, st_ng = _ops("review-status", "--cwd", str(non_git), "--summary", cwd=non_git)
    assert c_ng == 0 and st_ng["is_git"] is False and "head_sha" not in st_ng and st_ng["recommended_next"] == "/loop-init", st_ng
    missing = work / "missing-dir-v028"
    c_miss, st_miss = _ops("review-status", "--cwd", str(missing), "--summary", cwd=work)
    assert c_miss == 2 and st_miss["status"] == "FAILED" and "error" in st_miss, st_miss


def _check_status_summary_alerts(repo: pathlib.Path, cand_sha: str) -> None:
    for idx in (1, 2, 3):
        assert _ops("review-record", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--verdict", "reject", "--category", "method", cwd=repo, stdin_text=f"# r{idx}\nP1-{idx}\n")[0] == 0
    assert _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", cand_sha, "--reason", "accept residual", "--accepted-items", "r03:P1-3", cwd=repo)[0] == 0
    _, st_adj = _ops("review-status", "--cwd", str(repo), "--summary", cwd=repo)
    assert st_adj.get("latest_adjudicated") is True and st_adj.get("adjudication", {}).get("reason") == "accept residual", st_adj

    extra_scope = repo / ".loop" / "reviews" / "v0.0__other-12345678"
    _write(extra_scope / "r01-reject.md", "corrupt")
    _, st_pend = _ops("review-status", "--cwd", str(repo), "--summary", cwd=repo)
    assert st_pend.get("pending_archive_count") == 1, st_pend
    (extra_scope / "r01-reject.md").unlink()
    extra_scope.rmdir()

    _write(repo / "dirty.txt", "x\n")
    _, st_pf_fail = _ops("review-status", "--cwd", str(repo), "--summary", cwd=repo)
    assert st_pf_fail["worktree_clean"] is False, st_pf_fail
    (repo / "dirty.txt").unlink()


def _check_handoff_history_section(work: pathlib.Path) -> None:
    repo = work / "handoff-history-repo"
    _seed_own_repo(repo, branch="feat/v0.1-hist")
    base = _git(repo, "rev-parse", "main").stdout.strip()
    good_hist = (
        _handoff_text("feat/v0.1-hist", base)
        + "\n## 历史轮次留档（可选）\n\n### R1 留档\n- 首轮发现 P1-1 已修复\n\n| 轮次 | 结果 |\n| --- | --- |\n| R1 | 打回 |\n"
    )
    _write(repo / ".loop" / "handoff.md", good_hist)
    assert _git(repo, "add", ".loop/handoff.md").returncode == 0 and _git(repo, "commit", "-m", "add history").returncode == 0
    c_ok, pf_ok = _ops("preflight", "--cwd", str(repo), "--summary", cwd=repo)
    assert c_ok == 0 and pf_ok["status"] == "PASSED", pf_ok

    bad_hist = good_hist + "\n## 文档同步声明\n\n| 文档 | 状态 | 摘要 |\n| --- | --- |\n| `DECISIONS.md` | `已更新` | dup |\n"
    _write(repo / ".loop" / "handoff.md", bad_hist)
    assert _git(repo, "add", ".loop/handoff.md").returncode == 0 and _git(repo, "commit", "-m", "dup sync heading").returncode == 0
    c_bad, pf_bad = _ops("preflight", "--cwd", str(repo), "--summary", cwd=repo)
    assert c_bad == 1 and any("[DOC_SYNC_DUPLICATE]" in v for v in pf_bad["violations"]), pf_bad


def check_v028_upgrades(work: pathlib.Path) -> str:
    _check_scoped_locks(work)
    repo = work / "summary-repo"
    cand_sha = _seed_own_repo(repo, branch="feat/v0.1-sum")
    _check_preflight_summary(work, repo, cand_sha)
    _check_status_summary_basics(work, repo)
    _check_status_summary_alerts(repo, cand_sha)
    _check_handoff_history_section(work)
    return "v0.28: scoped reaper locks (posix/none/nt-ports/env), preflight & review-status --summary, handoff history compat"
