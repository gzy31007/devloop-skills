#!/usr/bin/env python3
"""Native post-circuit-breaker manual adjudication pass recording. Stdlib only."""

from __future__ import annotations

import pathlib
import re
from datetime import datetime, timezone

from devloop_git import is_ancestor, run_git
from devloop_preflight import evaluate_preflight
from devloop_review_io import (
    acquire_review_lock,
    atomic_write_new,
    extract_adjudication,
    normalize_accepted_items,
    normalize_adjudication_reason,
    normalize_body,
)
from devloop_review_store import (
    FULL_SHA_RE,
    body_sha256,
    count_rejects,
    derive_summary,
    format_review_doc,
    list_scope_records,
)
from devloop_reviews import verify_lock_drift

DOC_BOUNDARY_WHITELIST = frozenset({
    "DECISIONS.md",
    "FEATURE_MAP.md",
    ".loop/handoff.md",
    ".loop/DECISIONS.md",
    ".loop/FEATURE_MAP.md",
})
ROUND_REF_RE = re.compile(r"^r?(\d+)$", re.IGNORECASE)


def _parse_reused_round(raw: str) -> tuple[int | None, str]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None, ""
    match = ROUND_REF_RE.fullmatch(cleaned)
    if not match or int(match.group(1)) < 1:
        return None, f"[REUSED_ROUND_INVALID] invalid --reused-round {raw!r}; expected positive integer or rNN"
    return int(match.group(1)), ""


def _resolve_reused_and_check_refs(
    records: list[dict], accepted_items: list[str], explicit_reused: int | None,
) -> tuple[dict | None, list[str]]:
    by_round = {r["round"]: r for r in records}
    errs: list[str] = []
    for item in accepted_items:
        r_num = int(item.split(":", 1)[0][1:])
        rec = by_round.get(r_num)
        if rec is None or rec.get("verdict") != "reject":
            errs.append(f"[ADJUDICATION_REF_INVALID] accepted item {item} must reference an existing reject round")
    if explicit_reused is not None:
        reused_rec = by_round.get(explicit_reused)
        if reused_rec is None or reused_rec.get("verdict") not in ("reject", "pending"):
            errs.append(f"[ADJUDICATION_REF_INVALID] --reused-round r{explicit_reused:02d} must reference an existing reject or pending round")
            return None, errs
        return reused_rec, errs
    non_pass = [r for r in records if r.get("verdict") in ("reject", "pending")]
    if not non_pass:
        errs.append("[ADJUDICATION_REF_INVALID] no reject or pending round available to reuse")
        return None, errs
    return non_pass[-1], errs


def _check_reused_sha_boundary(git_root: pathlib.Path, reused_rec: dict, cur_head: str) -> str:
    reused_sha = reused_rec.get("reviewed_sha", "")
    if not reused_sha:
        return "[ADJUDICATION_REF_INVALID] reused round lacks reviewed_sha"
    if reused_sha == cur_head:
        return ""
    if not is_ancestor(git_root, reused_sha, cur_head):
        return f"[ADJUDICATION_UNREVIEWED_CODE] reused round r{reused_rec['round']:02d} ({reused_sha[:12]}) is absent from candidate HEAD ({cur_head[:12]}); run /loop-review first"
    diff = run_git(["diff", "--name-only", f"{reused_sha}..{cur_head}"], git_root)
    if diff is None or diff.returncode != 0:
        return "[DIFF_ERROR] failed to verify diff between reused round and candidate HEAD"
    changed = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    unreviewed = [p for p in changed if p not in DOC_BOUNDARY_WHITELIST]
    if unreviewed:
        return f"[ADJUDICATION_UNREVIEWED_CODE] unreviewed code changes after r{reused_rec['round']:02d}: {', '.join(unreviewed[:5])}; run /loop-review first"
    return ""


def _render_adjudication_body(
    pf: dict, adjudicator: str, reason: str, accepted_items: list[str],
    reused_rec: dict, counts: dict, attest: dict,
) -> str:
    r_tag = f"r{reused_rec['round']:02d}"
    items_str = ", ".join(accepted_items)
    lines = [
        f"# 人工裁决放行（熔断后） · {pf['version']}",
        "",
        f"- 结论：人工裁决放行（熔断后）",
        f"- 分支与候选 SHA：`{pf['branch']}` @ `{pf['candidate_sha']}`",
        f"- 裁决方：`{adjudicator}` | 累计打回：{counts['reject_count']} 次（method={counts['method_reject_count']}, env={counts['env_reject_count']}）",
        f"- 复用审查轮次：`REUSED({r_tag})`（`{reused_rec['reviewed_sha'][:12]}`）",
        "",
        "| 维度 | 状态 | 证据索引 |",
        "| --- | --- | --- |",
        f"| 1. 范围/契约与 Diff 审读 | REUSED({r_tag}) | 沿用 `{reused_rec['filename']}` 并核对文档边界白名单 |",
        f"| 2. 真实结果与单测排查 | REUSED({r_tag}) | 沿用 `{reused_rec['filename']}` |",
        f"| 3. Web 浏览器闭环 | REUSED({r_tag}) | 沿用 `{reused_rec['filename']}` |",
        f"| 4. 属性与故障注入 | REUSED({r_tag}) | 沿用 `{reused_rec['filename']}` |",
        f"| 5. 架构门禁与工作树洁净 | PASS | preflight 与文档指纹核验通过 |",
        "",
        "## 1. 复用审查证据",
        f"沿用 `{reused_rec['filename']}`（候选 `{reused_rec['reviewed_sha'][:12]}`），期间仅允许文档与交接边界同步。",
        "",
        "## 2. 人工接受的局限条目",
        f"- 接受条目：`{items_str}`",
        "",
        "## 3. 人工裁决理由",
        reason,
        "",
        "## 4. 文档指纹核验结果",
        f"- `DECISIONS.md`：`{attest['decisions_status']}` (`{attest['decisions_sha256'][:12]}`)",
        f"- `FEATURE_MAP.md`：`{attest['feature_map_status']}` (`{attest['feature_map_sha256'][:12]}`)",
        "",
        "## 5. 阻断打回清单",
        "无新增阻断；上述残余条目由人工明确裁决接受并放行。",
        "",
        "## 6. 非阻塞建议",
        f"见 `{reused_rec['filename']}` 第 6 节及本轮人工接受的局限条目，留待 `/loop-retro` 追踪。",
        "",
        "## 7. 下一步",
        "进入 `/loop-ship` 完成人工抽检摘要、发版门禁与 `.ship.json` 留证。",
    ]
    return normalize_body("\n".join(lines))


def _same_adjudication(
    latest: dict, cur_head: str, adjudicator: str, reason: str,
    accepted_items: list[str], reused_round: int, attest: dict,
) -> bool:
    if latest.get("verdict") != "pass" or latest.get("adjudicated") is not True:
        return False
    if latest.get("reviewed_sha") != cur_head or latest.get("adjudicator") != adjudicator:
        return False
    if latest.get("adjudication_reason") != reason or latest.get("accepted_items") != accepted_items:
        return False
    if latest.get("reused_round") != reused_round:
        return False
    keys = ("decisions_sha256", "feature_map_sha256", "decisions_status", "feature_map_status")
    return all(latest.get(k) == attest.get(k) for k in keys)


def _latest_pass_is_fresh(latest: dict, cur_head: str, attest: dict) -> bool:
    return (
        latest.get("verdict") == "pass"
        and latest.get("reviewed_sha") == cur_head
        and latest.get("decisions_sha256") == attest.get("decisions_sha256")
        and latest.get("feature_map_sha256") == attest.get("feature_map_sha256")
    )


def _save_adjudication_file(
    scope_dir: pathlib.Path, pf: dict, attest: dict, adjudicator: str, reason: str,
    accepted_items: list[str], reused_rec: dict, records: list[dict], counts: dict, summary: str,
) -> tuple[int, dict]:
    cur_head = pf["candidate_sha"]
    next_round = records[-1]["round"] + 1
    norm_body = _render_adjudication_body(pf, adjudicator, reason, accepted_items, reused_rec, counts, attest)
    eff_sum = derive_summary(summary or f"manual adjudication ({', '.join(accepted_items)}): {reason}", norm_body)
    meta = {
        "version": pf["version"], "branch": pf["branch"], "round": next_round, "verdict": "pass",
        "reviewed_sha": cur_head, "reviewer": adjudicator,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "body_sha256": body_sha256(norm_body), "summary": eff_sum,
        "breaker_authorized_sha": cur_head, "adjudicated": True, "adjudicator": adjudicator,
        "adjudication_reason": reason, "accepted_items": accepted_items, "reused_round": reused_rec["round"],
        **attest,
    }
    target = scope_dir / f"r{next_round:02d}-pass.md"
    atomic_write_new(target, format_review_doc(meta, norm_body))
    saved = {**meta, "filename": target.name, "path": str(target)}
    return 0, {"status": "PASSED", "idempotent": False, "scope_key": pf["scope_key"], "record": saved, "adjudication": extract_adjudication(saved), **count_rejects(records + [saved])}


def _write_locked_adjudication(
    roots: dict, pf: dict, attest: dict, adjudicator: str, reason: str,
    accepted_items: list[str], explicit_reused: int | None, summary: str,
) -> tuple[int, dict]:
    scope_key, cur_head = pf["scope_key"], pf["candidate_sha"]
    scope_dir = roots["state"] / ".loop" / "reviews" / scope_key
    with acquire_review_lock(roots["state"]):
        drift_errs = verify_lock_drift(roots, pf)
        if drift_errs:
            return 1, {"status": "FAILED", "violations": drift_errs}
        records, rec_errs = list_scope_records(scope_dir)
        if rec_errs:
            return 1, {"status": "FAILED", "violations": rec_errs}
        counts = count_rejects(records)
        if not counts["circuit_breaker_triggered"]:
            return 1, {"status": "FAILED", "violations": ["[CIRCUIT_BREAKER_NOT_ACTIVE] manual adjudication requires circuit breaker (3+ rejections) and explicit human authorization"]}
        reused_rec, ref_errs = _resolve_reused_and_check_refs(records, accepted_items, explicit_reused)
        if ref_errs or reused_rec is None:
            return 1, {"status": "FAILED", "violations": ref_errs}
        if _same_adjudication(records[-1], cur_head, adjudicator, reason, accepted_items, reused_rec["round"], attest):
            return 0, {"status": "PASSED", "idempotent": True, "scope_key": scope_key, "record": records[-1], "adjudication": extract_adjudication(records[-1]), **counts}
        if _latest_pass_is_fresh(records[-1], cur_head, attest):
            return 1, {"status": "FAILED", "violations": ["[PASS_ALREADY_FRESH] latest pass record is already fresh for current candidate and docs"]}
        boundary_err = _check_reused_sha_boundary(roots["cwd_git"], reused_rec, cur_head)
        if boundary_err:
            return 1, {"status": "FAILED", "violations": [boundary_err]}
        return _save_adjudication_file(scope_dir, pf, attest, adjudicator, reason, accepted_items, reused_rec, records, counts, summary)


def _validate_adjudicate_inputs(
    reviewed_sha: str, reason: str, accepted_items: list[str], reused_round: str, adjudicator: str,
) -> tuple[dict | None, int, list[str]]:
    sha = reviewed_sha.strip().lower()
    if not sha or not FULL_SHA_RE.fullmatch(sha):
        return None, 1, [f"[REVIEW_SHA_INVALID] --reviewed-sha requires full commit SHA for manual adjudication, got {reviewed_sha.strip()!r}"]
    clean_reason, r_err = normalize_adjudication_reason(reason)
    items, i_err = normalize_accepted_items(accepted_items)
    exp_reused, u_err = _parse_reused_round(reused_round)
    eff_adj = (adjudicator or "").strip() or "manual-adjudication"
    errs = [e for e in (r_err, i_err, u_err) if e]
    if errs:
        return None, 2, errs
    return {"sha": sha, "reason": clean_reason, "items": items, "reused": exp_reused, "adjudicator": eff_adj}, 0, []


def run_review_adjudicate(
    cwd: pathlib.Path, reviewed_sha: str, reason: str, accepted_items: list[str],
    reused_round: str = "", adjudicator: str = "manual-adjudication", summary: str = "",
    state_root: str = "", docs_root: str = "", mode: str = "", version: str = "", branch: str = "",
    baseline: str = "", dec_status: str = "", dec_summary: str = "", feat_status: str = "",
    feat_summary: str = "", base_dec_sha: str = "", base_feat_sha: str = "",
) -> tuple[int, dict]:
    parsed, bad_code, bad_errs = _validate_adjudicate_inputs(reviewed_sha, reason, accepted_items, reused_round, adjudicator)
    if bad_code or parsed is None:
        return bad_code, {"status": "FAILED", "violations": bad_errs}
    pf_code, pf, roots, attest = evaluate_preflight(
        cwd, state_root=state_root, docs_root=docs_root, mode=mode,
        version=version, branch=branch, baseline=baseline, reviewed_sha=parsed["sha"],
        dec_status=dec_status, dec_summary=dec_summary, feat_status=feat_status, feat_summary=feat_summary,
        base_dec_sha=base_dec_sha, base_feat_sha=base_feat_sha,
    )
    if pf_code == 2 or roots is None:
        return 2, {"status": "FAILED", "violations": pf["violations"]}
    errors = list(pf["violations"])
    cand_sha = pf.get("candidate_sha", "")
    if cand_sha and parsed["sha"] != cand_sha.lower():
        errors.append(f"[REVIEW_SHA_MISMATCH] --reviewed-sha differs from candidate HEAD ({cand_sha[:12]})")
    if errors or attest is None:
        return 1, {"status": "FAILED", "violations": errors or ["[DOC_ATTESTATION_MISSING] unable to build doc attestation"]}
    return _write_locked_adjudication(
        roots, pf, attest, parsed["adjudicator"], parsed["reason"], parsed["items"], parsed["reused"], summary,
    )
