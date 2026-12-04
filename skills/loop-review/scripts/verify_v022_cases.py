#!/usr/bin/env python3
"""Isolated CLI, state-machine, and tamper tests for devloop v0.22 manual adjudication (Issue #3)."""

from __future__ import annotations

import json, pathlib, subprocess, sys

SCRIPTS = pathlib.Path(__file__).resolve().parent
SKILLS = SCRIPTS.parents[1]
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
    proc = _run([sys.executable, "-B", str(DEVLOOP_OPS), *args, "--json"], cwd, stdin_text=stdin_text)
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}


def _handoff(base: str, note: str = "新增条目") -> str:
    return (
        "# 交接\n\n| 字段 | 内容 |\n| --- | --- |\n| 版本 / 主题 | `v0.1 / adj` |\n"
        f"| 分支 | `feat/v0.1-adj` |\n| 基线 SHA | `{base}` |\n| 改动范围 | `app.py` |\n| 自测与返工验证证据 | `pytest -> exit 0` |\n\n"
        f"## 文档同步声明\n\n| 文档 | 状态 | 摘要 |\n| --- | --- |\n| `DECISIONS.md` | `已更新` | {note} |\n| `FEATURE_MAP.md` | `已更新` | 新增功能行 |\n"
    )


def _seed_breaker(repo: pathlib.Path, rejects: int = 3) -> tuple[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    for args in (("init", "-b", "main"), ("config", "user.name", "T"), ("config", "user.email", "t@users.noreply.github.com")):
        assert _git(repo, *args).returncode == 0
    _write(repo / "app.py", "x = 1\n")
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "init").returncode == 0
    assert _ops("init", "--cwd", str(repo), "--mode", "own", cwd=repo)[0] == 0
    assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", "init devloop").returncode == 0
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "checkout", "-b", "feat/v0.1-adj").returncode == 0
    _write(repo / "DECISIONS.md", "# D\n\n2026-12-04 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(repo / "FEATURE_MAP.md", "# F\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | X | `x` | `t` |\n")
    for idx in range(1, rejects + 1):
        _write(repo / "app.py", f"x = {idx + 1}\n")
        _write(repo / ".loop" / "handoff.md", _handoff(base))
        assert _git(repo, "add", ".").returncode == 0 and _git(repo, "commit", "-m", f"c{idx}").returncode == 0
        assert _ops("review-record", "--cwd", str(repo), "--verdict", "reject", "--category", "method", cwd=repo, stdin_text=f"# r{idx}\nP1-1 issue {idx}.\n")[0] == 0
    return base, _git(repo, "rev-parse", "HEAD").stdout.strip()


def _check_prebreaker_and_input_guards(work: pathlib.Path) -> None:
    pre = work / "v022-pre"
    _, c1 = _seed_breaker(pre, rejects=1)
    code, res = _ops("review-adjudicate", "--cwd", str(pre), "--reviewed-sha", c1, "--reason", "accept", "--accepted-items", "r01:P1-1", cwd=pre)
    assert code == 1 and any("[CIRCUIT_BREAKER_NOT_ACTIVE]" in v for v in res["violations"]), res
    for bad_sha in ("HEAD", c1[:12]):
        c_s, r_s = _ops("review-adjudicate", "--cwd", str(pre), "--reviewed-sha", bad_sha, "--reason", "accept", "--accepted-items", "r01:P1-1", cwd=pre)
        assert c_s == 1 and any("[REVIEW_SHA_INVALID]" in v for v in r_s["violations"]), r_s
    c_i, r_i = _ops("review-adjudicate", "--cwd", str(pre), "--reviewed-sha", c1, "--reason", "   ", "--accepted-items", "bad-item", cwd=pre)
    assert c_i == 2 and any("[ADJUDICATION_REASON_REQUIRED]" in v for v in r_i["violations"]) and any("[ACCEPTED_ITEM_INVALID]" in v for v in r_i["violations"]), r_i


def _assert_adjudicated_status_and_gate(repo: pathlib.Path, c_doc: str) -> str:
    c_idem, r_idem = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", c_doc, "--reason", "接受剩余单条边缘局限", "--accepted-items", "r03:P1-1,r03:#2", "--adjudicator", "owner-boss", cwd=repo)
    assert c_idem == 0 and r_idem["idempotent"] is True, r_idem
    c_dup, r_dup = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", c_doc, "--reason", "different reason", "--accepted-items", "r03:P1-1", cwd=repo)
    assert c_dup == 1 and any("[PASS_ALREADY_FRESH]" in v for v in r_dup["violations"]), r_dup

    st = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
    assert st["recommended_next"] == "/loop-ship" and st["latest_adjudicated"] is True and "manual adjudication" in st["recommended_reason"], st
    assert st["adjudication"]["adjudicator"] == "owner-boss", st
    c_g, r_g = _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--tag", "v0.1", "--ports", "none", cwd=repo)
    assert c_g == 0 and r_g["adjudicated"] is True and r_g["adjudication"]["reused_round"] == 3, r_g
    return st["scope_key"]


def _check_unreviewed_code_and_doc_boundary_flow(work: pathlib.Path) -> tuple[pathlib.Path, str, str]:
    repo = work / "v022-flow"
    base, c3 = _seed_breaker(repo, rejects=3)
    assert _ops("review-status", "--cwd", str(repo), cwd=repo)[1]["recommended_next"] == "manual_decision"

    _write(repo / "app.py", "x = 999\n")
    assert _git(repo, "add", "app.py").returncode == 0 and _git(repo, "commit", "-m", "unreviewed code").returncode == 0
    c_code = _git(repo, "rev-parse", "HEAD").stdout.strip()
    c_u, r_u = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", c_code, "--reason", "accept edge", "--accepted-items", "r03:P1-1", cwd=repo)
    assert c_u == 1 and any("[ADJUDICATION_UNREVIEWED_CODE]" in v for v in r_u["violations"]), r_u

    assert _git(repo, "reset", "--hard", c3).returncode == 0
    _write(repo / "DECISIONS.md", "# D\n\n2026-12-04 | [active] | 选择：A（接受边缘局限） | 放弃：B | 触发：C\n")
    _write(repo / ".loop" / "handoff.md", _handoff(base, note="记录人工接受局限"))
    assert _git(repo, "add", "DECISIONS.md", ".loop/handoff.md").returncode == 0
    assert _git(repo, "commit", "-m", "docs boundary update").returncode == 0
    c_doc = _git(repo, "rev-parse", "HEAD").stdout.strip()

    c_ref, r_ref = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", c_doc, "--reason", "accept", "--accepted-items", "r09:P1-1", cwd=repo)
    assert c_ref == 1 and any("[ADJUDICATION_REF_INVALID]" in v for v in r_ref["violations"]), r_ref

    c_ok, r_ok = _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", c_doc, "--reason", "接受剩余单条边缘局限", "--accepted-items", "r3:p1-1,r03:#2", "--adjudicator", "owner-boss", cwd=repo)
    assert c_ok == 0 and r_ok["idempotent"] is False and r_ok["record"]["adjudicated"] is True, r_ok
    assert r_ok["adjudication"] == {"adjudicator": "owner-boss", "reason": "接受剩余单条边缘局限", "accepted_items": ["r03:P1-1", "r03:#2"], "reused_round": 3, "round": 4}, r_ok
    body = pathlib.Path(r_ok["record"]["path"]).read_text(encoding="utf-8")
    assert "REUSED(r03)" in body and "r03:P1-1, r03:#2" in body and "接受剩余单条边缘局限" in body
    return repo, c_doc, _assert_adjudicated_status_and_gate(repo, c_doc)


def _check_ship_archive_and_tamper(repo: pathlib.Path, c_doc: str, scope_key: str) -> None:
    assert _git(repo, "checkout", "main").returncode == 0
    assert _git(repo, "merge", "--ff-only", "feat/v0.1-adj").returncode == 0
    assert _git(repo, "tag", "-a", "v0.1", "-m", "rel v0.1").returncode == 0
    assert _ops("release-gate", "--cwd", str(repo), "--phase", "post-tag", "--tag", "v0.1", "--branch", "main", "--reviewed-sha", c_doc, cwd=repo)[0] == 0
    c_sh, r_sh = _ops("ship-record", "--cwd", str(repo), "--mode", "own", "--tag", "v0.1", "--reviewed-sha", c_doc, cwd=repo)
    assert c_sh == 0 and r_sh["receipt"]["adjudicated"] is True and r_sh["receipt"]["adjudication"]["accepted_items"] == ["r03:P1-1", "r03:#2"], r_sh

    ship_path = pathlib.Path(r_sh["receipt_path"])
    orig_ship = ship_path.read_text(encoding="utf-8")
    tampered = json.loads(orig_ship)
    tampered["adjudication"]["reason"] = "tampered"
    _write(ship_path, json.dumps(tampered, ensure_ascii=False, indent=2) + "\n")
    c_cf, r_cf = _ops("review-archive", "--cwd", str(repo), "--tag", "v0.1", cwd=repo)
    assert c_cf == 1 and any("[ARCHIVE_META_CONFLICT]" in v for v in r_cf["violations"]), r_cf
    _write(ship_path, orig_ship)

    c_ar, r_ar = _ops("review-archive", "--cwd", str(repo), "--tag", "v0.1", cwd=repo)
    assert c_ar == 0 and r_ar["retro_meta"]["adjudicated"] is True and r_ar["retro_meta"]["adjudication"]["adjudicator"] == "owner-boss", r_ar
    _write(ship_path, json.dumps(tampered, ensure_ascii=False, indent=2) + "\n")
    c_res, r_res = _ops("review-archive", "--cwd", str(repo), "--tag", "v0.1", cwd=repo)
    assert c_res == 1 and any("[ARCHIVE_META_CONFLICT]" in v for v in r_res["violations"]), r_res
    _write(ship_path, orig_ship)
    assert _ops("review-archive", "--cwd", str(repo), "--tag", "v0.1", cwd=repo)[1]["idempotent"] is True


def _check_corrupt_meta_and_compat_archive(work: pathlib.Path) -> None:
    from devloop_review_store import format_review_doc
    repo = work / "v022-compat"
    _, c3 = _seed_breaker(repo, rejects=3)
    assert _ops("review-adjudicate", "--cwd", str(repo), "--reviewed-sha", c3, "--reason", "accept r03", "--accepted-items", "r03:P1-1", cwd=repo)[0] == 0
    rec_path = pathlib.Path(_ops("review-status", "--cwd", str(repo), cwd=repo)[1]["latest_record"]["path"])
    orig = rec_path.read_text(encoding="utf-8")
    meta = {k: v for k, v in _ops("review-status", "--cwd", str(repo), cwd=repo)[1]["latest_record"].items() if k not in ("filename", "path")}
    body = orig.split("\n\n", 1)[1]
    for bad in ({**meta, "adjudicated": "true"}, {**meta, "reused_round": 99}, {k: v for k, v in meta.items() if k != "breaker_authorized_sha"}):
        _write(rec_path, format_review_doc(bad, body))
        st_b = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
        assert st_b["recommended_next"] == "fix_corrupt_records" and any("[REVIEW_RECORD_CORRUPT]" in v for v in st_b["corrupt_records"]), st_b
    _write(rec_path, orig)

    assert _git(repo, "checkout", "main").returncode == 0
    assert _git(repo, "merge", "--ff-only", "feat/v0.1-adj").returncode == 0
    assert _git(repo, "tag", "-a", "v0.1", "-m", "compat").returncode == 0
    c_ca, r_ca = _ops("review-archive", "--cwd", str(repo), "--tag", "v0.1", cwd=repo)
    assert c_ca == 0 and r_ca["retro_meta"]["adjudicated"] is True and r_ca["retro_meta"]["adjudication"]["reused_round"] == 3, r_ca


def _check_skill_contracts() -> None:
    rev = (SKILLS / "loop-review" / "SKILL.md").read_text(encoding="utf-8")
    ship = (SKILLS / "loop-ship" / "SKILL.md").read_text(encoding="utf-8")
    hak = (SKILLS / "hakimi" / "SKILL.md").read_text(encoding="utf-8")
    ret = (SKILLS / "loop-retro" / "SKILL.md").read_text(encoding="utf-8")
    assert "review-adjudicate" in rev and "--accepted-items" in rev and "devloop_adjudicate.py" in rev
    assert "latest_adjudicated" in ship and "accepted_items" in ship
    assert "review-adjudicate" in hak and "latest_adjudicated" in hak
    assert "adjudicated" in ret


def check_v022_adjudication(work: pathlib.Path) -> str:
    _check_prebreaker_and_input_guards(work)
    repo, c_doc, scope_key = _check_unreviewed_code_and_doc_boundary_flow(work)
    _check_ship_archive_and_tamper(repo, c_doc, scope_key)
    _check_corrupt_meta_and_compat_archive(work)
    _check_skill_contracts()
    return "v0.22 review-adjudicate: breaker guard, doc-boundary whitelist, idempotency, status/gate/ship/archive audit & tamper rejection"
