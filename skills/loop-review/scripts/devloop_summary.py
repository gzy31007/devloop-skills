#!/usr/bin/env python3
"""Compact summary formatters for devloop_ops.py preflight and review-status payloads. Stdlib only."""

from __future__ import annotations

STATUS_CORE_KEYS = (
    "status", "mode", "branch", "head_sha", "worktree_clean",
    "latest_verdict", "latest_reviewed_sha", "reject_count",
    "circuit_breaker_triggered", "recommended_next", "recommended_reason",
)
STATUS_NONEMPTY_KEYS = (
    "scope_key", "preflight_violations", "corrupt_records",
    "shipped_scope", "ship_kind", "released_tag", "archived_scope", "stale_archived_scope",
)
STATUS_TRUE_KEYS = ("pass_stale", "handoff_stale", "latest_adjudicated")
NON_GIT_KEYS = ("status", "is_git", "initialized", "recommended_next", "recommended_reason")


def summarize_preflight(payload: dict) -> dict:
    """Project preflight payload into a compact routing/gate summary while preserving error states."""
    if "candidate_sha" not in payload:
        out: dict = {
            "status": payload.get("status", "FAILED"),
            "violations": list(payload.get("violations") or []),
            "warnings": list(payload.get("warnings") or []),
        }
        if "error" in payload:
            out["error"] = payload["error"]
        return out
    diff_files = payload.get("diff_files")
    return {
        "status": payload.get("status", "FAILED"),
        "candidate_sha": payload.get("candidate_sha", ""),
        "head_sha": payload.get("head_sha", ""),
        "baseline_sha": payload.get("baseline_sha", ""),
        "scope_key": payload.get("scope_key", ""),
        "diff_files_count": len(diff_files) if isinstance(diff_files, list) else 0,
        "violations": list(payload.get("violations") or []),
        "warnings": list(payload.get("warnings") or []),
        "handoff_sha256": payload.get("handoff_sha256", ""),
    }


def summarize_review_status(payload: dict) -> dict:
    """Project review-status payload into core routing fields plus active alert/routing extras."""
    if "error" in payload and "is_git" not in payload:
        return {"status": payload.get("status", "FAILED"), "error": payload["error"]}
    if payload.get("is_git") is False:
        return {k: payload.get(k) for k in NON_GIT_KEYS if k in payload}
    out = {k: payload.get(k) for k in STATUS_CORE_KEYS}
    for key in STATUS_NONEMPTY_KEYS:
        val = payload.get(key)
        if val:
            out[key] = val
    for key in STATUS_TRUE_KEYS:
        if payload.get(key) is True:
            out[key] = True
    if payload.get("latest_adjudicated") is True and payload.get("adjudication"):
        out["adjudication"] = payload["adjudication"]
    pending = payload.get("pending_archive_scopes")
    if isinstance(pending, list) and pending:
        out["pending_archive_count"] = len(pending)
    return out
