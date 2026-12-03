#!/usr/bin/env python3
"""Isolated unit, property, template, and git-E2E tests for handoff evidence guards. Stdlib only."""

from __future__ import annotations

import json, pathlib, random, subprocess, sys, time

SCRIPTS = pathlib.Path(__file__).resolve().parent
DEVLOOP_OPS = SCRIPTS / "devloop_ops.py"
TEMPLATE = SCRIPTS.parent / "references" / "handoff.template.md"

VALID_EVIDENCE = (
    "`pytest -> exit 0`",
    "`npm test -> exit 0`",
    "`pytest -q: 20 passed, exit 0`",
    "`运行 pytest -q：128 passed，exit 0`",
    '`curl -fsS http://127.0.0.1:8080/health -> HTTP 200 {"status":"UP"}`',
    "`tsc --noEmit 无报错`",
    "`python -m unittest -> Ran 12 tests in 0.1s OK`",
    "`go test ./... -> PASS`",
    "`mypy src/ -> Success: no issues found`",
    "`tsc --noEmit -> code=0`",
    "`pytest -> 退出码是 0`",
    "`pytest -q; 0 pending; 128 passed`",
    "`playwright test -> 12 passed, 0 failed (pending: 0)`",
    "`结果与预期相符，exit 0`",
    "`pytest tests/test_api.py -> 18 passed, exit 0 (按预期拦截非法参数)`",
    "`pytest -> exit 0（结果达到预期）`",
    "`P1-1: 修复完成后运行 pytest -q -> 42 passed, exit 0`",
    "`实现后验证: npm test -> 15 passed, exit 0`",
    "`npm test (todo-mvc) -> 12 passed, exit 0`",
    "`pytest tests/test_todo.py -> 15 passed`",
    "`pending test cleanup verified -> pytest 12 passed, exit 0`",
    "`P1-1(未运行init时阻断): pytest -> 5 passed, exit 0`",
    "`待办卡片编辑通过；pytest -> 12 passed`",
    """`python -c "assert not is_valid_evidence('<todo>')" -> exit 0`""",
    '`pytest -k "<待填>" -> 3 passed, exit 0`',
    "1. 先红：新增用例后 `node --test tests/board.test.ts` 失败（`Exit code: 1`）。<br>2. 后绿：实现修复后同一命令 `tests 32 / pass 32 / fail 0`。",
    "定向回归：写盘失败 2/2 通过；`python verify_scripts.py` -> `VERIFY_SCRIPTS PASSED: 16/16`",
    "1. `tsc --noEmit` -> exit 0。<br>2. `node --test` -> `tests 39 / pass 39 / fail 0`。",
)

INVALID_EVIDENCE = (
    "", "   ", "待填", "TBD", "N/A", "`<命令 -> exit 0>`", "<command> -> exit 0", "<自测命令> -> exit 0",
    "已通过", "全绿", "ok", "passed", "exit 0", "命令 -> exit 0", "ok?",
    "待回填：python verify.py", "待回填；预期 exit=0", "由 /loop-build 回填", "待 loop-build 完成后再回填 exit 0",
    "编码后回填 pytest", "说明：本轮待回填 exit 0", "- 待补 exit 0", "【待补】exit 0", "待验证通过后再提交，exit 0",
    "示例 `exit 0`（下轮再跑）", "目标全绿，当前未跑", "未验证 exit 0", "预计 exit 0（下轮补测）",
    "稍后运行 pytest -> exit 0", "placeholder: pytest -> exit 0", "pytest -> exit 0<br/>待补充",
    "pytest -> exit 0，待补充真实日志", "1. 待验证: pytest -> exit 0", "- [ ] 待运行: pytest -> exit 0",
    "仅静态检查通过，未测运行态", "pytest -> exit 0 (暂未验证浏览器)", "pytest -> exit 0 (not tested yet)",
    "pytest -> pending", "12 passed, 3 failed, 0 errors", "exit 1; 12 passed; 3 failed",
    "未通过 3 项，通过 9 项，exit 1", "非全绿，3 项失败", "通过率 0%，失败 12", "10 failed, 0 passed",
    "pytest -> 0 pass, 2 fail", "pytest -> passed: 0, failed: 3", "pytest -> exit 1 (仅冒烟通过)",
    "not  ok 1", "ok 0", "ok=false", "ok: 0", "pytest -> exit 01",
)


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _run(cmd: list[str], cwd: pathlib.Path, stdin_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), input=stdin_text, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)


def _ops(*args: str, cwd: pathlib.Path, stdin_text: str | None = None) -> tuple[int, dict]:
    proc = _run([sys.executable, "-B", str(DEVLOOP_OPS), *args, "--json"], cwd, stdin_text=stdin_text)
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}


def _check_matrix() -> None:
    from devloop_evidence import diagnose_evidence, is_valid_evidence
    for sample in VALID_EVIDENCE:
        ok, reason = diagnose_evidence(sample)
        assert ok, (sample, reason)
    for sample in INVALID_EVIDENCE:
        assert not is_valid_evidence(sample), f"unexpected pass: {sample!r}"


def _check_notes_and_template() -> None:
    from devloop_evidence import is_placeholder_note, is_valid_evidence
    from devloop_review_store import HANDOFF_FIELD_KEYS, parse_handoff_meta_text
    for bad in ("<关联条目与摘要>", "待补充说明", "todo later", "待填", "无变更", "abc"):
        assert is_placeholder_note(bad), bad
    for good in ("新增条目", "新增功能行", "新增 SQLite 决策条目", "追加 v0.5 行为行"):
        assert not is_placeholder_note(good), good
    tmpl = TEMPLATE.read_text(encoding="utf-8")
    meta, errs = parse_handoff_meta_text(tmpl)
    assert not errs and not meta.get("has_evidence"), (meta, errs)
    assert is_valid_evidence("pytest -> exit 0") and "自测与返工验证证据" in HANDOFF_FIELD_KEYS


def _check_property_and_redos() -> None:
    from devloop_evidence import is_valid_evidence
    rng = random.Random(20261128)
    neg_markers = ("待回填", "待补充", "待验证", "由 /loop-build 回填", "预计 exit 0", "TBD", "not tested yet")
    for _ in range(200):
        base = rng.choice(VALID_EVIDENCE)
        marker = rng.choice(neg_markers)
        injected = f"{marker}; {base}" if rng.random() < 0.5 else f"{base}<br/>{marker} exit 0"
        assert not is_valid_evidence(injected), injected
        zw = rng.choice(("\u200b", "\ufeff"))
        pos_zw = zw.join(base[i:i + 5] for i in range(0, len(base), 5))
        assert is_valid_evidence(pos_zw)
        neg_base = rng.choice(INVALID_EVIDENCE[1:])
        assert not is_valid_evidence(neg_base.replace(";", "；").replace(":", "：") + zw)
    t0 = time.monotonic()
    assert not is_valid_evidence("<待" * 5000)
    assert not is_valid_evidence("<命令" * 5000)
    assert not is_valid_evidence(("noise; " * 1400) + "待验证")
    assert (time.monotonic() - t0) < 1.0


def _handoff(base_sha: str, evidence: str, dec_note: str = "新增条目") -> str:
    return (
        "# 交接\n\n| 字段 | 内容 |\n| --- | --- |\n"
        f"| 版本 / 主题 | `v0.1 / evidence` |\n| 分支 | `feat/v0.1-ev` |\n"
        f"| 基线 SHA | `{base_sha}` |\n| 改动范围 | `app.py` |\n| 自测与返工验证证据 | {evidence} |\n\n"
        "## 文档同步声明\n\n| 文档 | 状态 | 摘要 |\n| --- | --- | --- |\n"
        f"| `DECISIONS.md` | `已更新` | {dec_note} |\n| `FEATURE_MAP.md` | `已更新` | 新增功能行 |\n"
    )


def _check_git_e2e(work: pathlib.Path) -> None:
    repo = work / "ev-e2e"
    repo.mkdir(parents=True, exist_ok=True)
    assert _run(["git", "init", "-b", "main"], repo).returncode == 0
    _run(["git", "config", "user.name", "Test Bot"], repo)
    _run(["git", "config", "user.email", "test@users.noreply.github.com"], repo)
    _write(repo / "app.py", "def clamp(x):\n    return max(0, x)\n")
    assert (_run(["git", "add", "."], repo).returncode, _run(["git", "commit", "-m", "init"], repo).returncode) == (0, 0)
    assert _ops("init", "--cwd", str(repo), "--mode", "own", cwd=repo)[0] == 0
    assert (_run(["git", "add", "."], repo).returncode, _run(["git", "commit", "-m", "init devloop"], repo).returncode) == (0, 0)
    base_sha = _run(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    assert _run(["git", "checkout", "-b", "feat/v0.1-ev"], repo).returncode == 0
    _write(repo / "DECISIONS.md", "# DECISIONS\n\n2026-11-29 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(repo / "FEATURE_MAP.md", "# FEATURE_MAP\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | clamp | `app.py` | `pytest` |\n")
    _write(repo / "app.py", "def clamp(x):\n    return min(10, max(0, x))\n")
    _write(repo / ".loop" / "handoff.md", _handoff(base_sha, "待回填：python verify.py；预期 exit=0"))
    assert (_run(["git", "add", "."], repo).returncode, _run(["git", "commit", "-m", "plan placeholder"], repo).returncode) == (0, 0)
    st0 = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
    assert (st0["recommended_next"], st0["preflight_checked"]) == ("/loop-build", False), st0
    c_pf0, r_pf0 = _ops("preflight", "--cwd", str(repo), cwd=repo)
    c_rec0, r_rec0 = _ops("review-record", "--cwd", str(repo), "--verdict", "pass", cwd=repo, stdin_text="# fail\nno.\n")
    assert c_pf0 == 1 and any("[HANDOFF_EVIDENCE_MISSING]" in v for v in r_pf0["violations"]), r_pf0
    assert c_rec0 == 1 and any("[HANDOFF_EVIDENCE_MISSING]" in v for v in r_rec0["violations"]), r_rec0

    _write(repo / ".loop" / "handoff.md", _handoff(base_sha, "`pytest -> 12 passed, 0 failed`", dec_note="<关联条目与摘要>"))
    assert (_run(["git", "add", ".loop/handoff.md"], repo).returncode, _run(["git", "commit", "-m", "template doc note"], repo).returncode) == (0, 0)
    c_doc, r_doc = _ops("preflight", "--cwd", str(repo), cwd=repo)
    assert c_doc == 1 and any("[DOC_SYNC_EMPTY]" in v for v in r_doc["violations"]), r_doc

    _write(repo / ".loop" / "handoff.md", _handoff(base_sha, "python verify.py -> VERIFY PASSED: 7/7 steps<br/>pytest -> 12 passed, 0 failed"))
    assert (_run(["git", "add", ".loop/handoff.md"], repo).returncode, _run(["git", "commit", "-m", "valid evidence"], repo).returncode) == (0, 0)
    assert _ops("preflight", "--cwd", str(repo), cwd=repo)[0] == 0
    st1 = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
    assert (st1["recommended_next"], st1["preflight_passed"]) == ("/loop-review", True), st1
    assert _ops("review-record", "--cwd", str(repo), "--verdict", "pass", cwd=repo, stdin_text="# ok\npass.\n")[0] == 0


def _check_ownership_skill_contracts() -> None:
    skills_root = SCRIPTS.parents[1]
    plan = (skills_root / "loop-plan" / "SKILL.md").read_text(encoding="utf-8")
    build = (skills_root / "loop-build" / "SKILL.md").read_text(encoding="utf-8")
    review = (skills_root / "loop-review" / "SKILL.md").read_text(encoding="utf-8")
    checklist = (skills_root / "loop-review" / "references" / "review-checklist.md").read_text(encoding="utf-8")
    assert "外部覆盖参数" in plan and "传输层边界" in plan, "loop-plan ownership boundary missing"
    assert all(k in build for k in ("归属不变量回归", "重复合法标识", "旧标识", "显式传参透传")), "loop-build ownership test rule missing"
    assert "公开入口暴露内部标识覆盖参数" in review, "loop-review step 1 ownership anchor missing"
    assert all(k in checklist for k in ("归属标识隔离", "不暴露外部覆盖参数", "显式传参透传")), "review-checklist ownership rule missing"


def check_evidence_guards(work: pathlib.Path) -> str:
    _check_matrix()
    _check_notes_and_template()
    _check_property_and_redos()
    _check_git_e2e(work)
    _check_ownership_skill_contracts()
    return "evidence: positive/negative matrix, doc notes, template, prop(seed=20261128,n=200), ReDoS, E2E & ownership contracts verified"
