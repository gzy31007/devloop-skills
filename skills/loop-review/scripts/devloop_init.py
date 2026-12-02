#!/usr/bin/env python3
"""Idempotent devloop workspace initializer with atomic preflight checks. Stdlib only."""

from __future__ import annotations

import json
import pathlib

from devloop_docs import ref_dir
from devloop_git import inspect_ignore, is_ignored, is_tracked, legacy_shadow_config_path, repo_prefix, resolve_git_root
from devloop_markers import INDEX_END, INDEX_START, STATUS_END, STATUS_START, render_agents_block, render_status_block, upsert_marker_block, validate_marker_pair

VALID_MODES = ("own", "external")
REQUIRED_TEMPLATES = ("config.example.json", "decisions.template.md", "feature_map.template.md", "handoff.template.md")


def detect_languages(cwd: pathlib.Path) -> list[str] | str:
    found: set[str] = set()
    if (cwd / "pyproject.toml").is_file() or (cwd / "setup.py").is_file() or any(cwd.glob("*.py")):
        found.add("python")
    if (cwd / "tsconfig.json").is_file() or any(cwd.glob("*.ts")) or any(cwd.glob("*.tsx")):
        found.add("ts")
    if (cwd / "package.json").is_file() or any(cwd.glob("*.js")) or any(cwd.glob("*.jsx")):
        found.add("js")
    return sorted(found) if found else "auto"


def _load_existing_config(cfg_path: pathlib.Path) -> tuple[dict | None, str]:
    if not cfg_path.exists():
        return None, ""
    if cfg_path.is_symlink() or not cfg_path.is_file():
        return None, f"invalid config path: {cfg_path}"
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return None, f"corrupt JSON in {cfg_path}: {exc}"
    return (loaded, "") if isinstance(loaded, dict) else (None, f"config root must be JSON object: {cfg_path}")


def _resolve_mode(requested: str, existing: dict | None, switch_mode: bool) -> tuple[str, str]:
    prev = str(existing.get("mode", "")).strip() if existing else ""
    if prev and prev not in VALID_MODES:
        return "", f"invalid existing mode in config: {prev!r}"
    if not requested:
        return prev or "own", ""
    if requested not in VALID_MODES:
        return "", f"unsupported mode: {requested!r}"
    if prev and prev != requested and not switch_mode:
        return "", f"mode conflict (existing={prev}, requested={requested}); pass --switch-mode"
    return requested, ""


def _check_untracked(git_root: pathlib.Path, rel_paths: tuple[str, ...], mode: str) -> str:
    for rel in rel_paths:
        tr = is_tracked(git_root, rel)
        if tr is None or tr:
            return f"{mode} mode refuses tracked or unreadable {rel}/"
    return ""


def _build_ignore_probes(git_root: pathlib.Path, mode: str, prefix: str) -> tuple[list[tuple[str, str, bool]], str]:
    if mode == "external":
        err = _check_untracked(git_root, (f"{prefix}.loop",), mode)
        if err:
            return [], err
        return [(f"/{prefix}.loop/", f"{prefix}.loop/{sub}", False) for sub in ("config.json", "reviews/_probe/r01-pass.md", "archive/_probe/r01-pass.md")], ""
    err = _check_untracked(git_root, (f"{prefix}.loop/reviews", f"{prefix}.loop/archive"), mode)
    if err:
        return [], err
    return [
        (f"/{prefix}.loop/reviews/", f"{prefix}.loop/reviews", True),
        (f"/{prefix}.loop/reviews/", f"{prefix}.loop/reviews/_probe/r01-pass.md", False),
        (f"/{prefix}.loop/archive/", f"{prefix}.loop/archive", True),
        (f"/{prefix}.loop/archive/", f"{prefix}.loop/archive/_probe/r01-pass.md", False),
    ], ""


def _gitignore_negates(gi_path: pathlib.Path, prefix: str) -> str:
    if not gi_path.is_file():
        return ""
    targets = (f"{prefix}.loop", f"{prefix}.loop/reviews", f"{prefix}.loop/archive")
    for lineno, raw in enumerate(gi_path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line.startswith("!"):
            continue
        pat = line[1:].strip().lstrip("/").rstrip("/")
        if pat and any(t == pat or t.startswith(pat + "/") for t in targets):
            return f"{gi_path.name}:{lineno}:{line}"
    return ""


def _inspect_probes(git_root: pathlib.Path, gi_path: pathlib.Path, mode: str, prefix: str, probes: list[tuple[str, str, bool]]) -> tuple[list[str], str]:
    missing: list[str] = []
    for rule, probe, is_dir in probes:
        status, detail = inspect_ignore(git_root, probe, is_dir=is_dir)
        if status in ("error", "negated"):
            return [], detail if status == "error" else f"explicit git ignore negation blocks {probe} ({detail})"
        if status == "unignored":
            if mode == "external":
                return [], f"external mode requires /{prefix}.loop/ to be ignored locally; add '/{prefix}.loop/' to your Git local exclude or core.excludesFile and re-run init"
            if neg_hit := _gitignore_negates(gi_path, prefix):
                return [], f"explicit git ignore negation blocks {probe} ({neg_hit})"
            if rule not in missing:
                missing.append(rule)
    return missing, ""


def _preflight_git_ignores(cwd: pathlib.Path, mode: str) -> tuple[dict | None, str]:
    status, git_root = resolve_git_root(cwd)
    if mode == "own" and status == "not_git":
        return None, ""
    if status != "ok" or git_root is None:
        return None, f"{mode} mode requires a git repository (status={status})"
    gi_path = git_root / ".gitignore"
    if mode == "own" and gi_path.is_symlink():
        return None, f"symlink rejected: {gi_path}"
    prefix = repo_prefix(cwd, git_root)
    probes, err = _build_ignore_probes(git_root, mode, prefix)
    if err:
        return None, err
    missing, err = _inspect_probes(git_root, gi_path, mode, prefix, probes)
    return (None, err) if err else ({"git_root": git_root, "gitignore_path": gi_path, "prefix": prefix, "probes": probes, "missing_rules": missing}, "")


def _preflight_targets(cwd: pathlib.Path, mode: str) -> str:
    doc_dir = (cwd / ".loop") if mode == "external" else cwd
    targets = [cwd / ".loop", cwd / ".loop" / "config.json", cwd / ".loop" / "handoff.md", cwd / ".loop" / "reviews", cwd / ".loop" / "archive", doc_dir / "DECISIONS.md", doc_dir / "FEATURE_MAP.md"]
    if mode == "own":
        targets.append(cwd / "AGENTS.md")
    for path in targets:
        if path.is_symlink():
            return f"symlink rejected: {path}"
    if mode == "own" and (cwd / "AGENTS.md").is_file():
        if err := validate_marker_pair((cwd / "AGENTS.md").read_text(encoding="utf-8"), INDEX_START, INDEX_END, "AGENTS.md")[1]:
            return err
    if (cwd / ".loop" / "handoff.md").is_file():
        return validate_marker_pair((cwd / ".loop" / "handoff.md").read_text(encoding="utf-8"), STATUS_START, STATUS_END, ".loop/handoff.md")[1]
    return ""


def _preflight_all(cwd: pathlib.Path, req_mode: str, switch_mode: bool) -> tuple[dict | None, str]:
    if not cwd.is_dir():
        return None, f"target directory missing: {cwd}"
    refs = ref_dir()
    missing = [name for name in REQUIRED_TEMPLATES if not (refs / name).is_file()]
    if missing:
        return None, f"kit template missing: {missing[0]}"
    existing_cfg, err = _load_existing_config(cwd / ".loop" / "config.json")
    if err:
        return None, err
    mode, err = _resolve_mode(req_mode, existing_cfg, switch_mode)
    if err:
        return None, err
    ext, err = _preflight_git_ignores(cwd, mode)
    if err:
        return None, err
    err = _preflight_targets(cwd, mode)
    return (None, err) if err else ({"mode": mode, "existing_cfg": existing_cfg, "ext": ext, "refs": refs}, "")


def _apply_gitignore(ext: dict) -> tuple[bool, list[str], str]:
    git_root, gi_path, missing = ext["git_root"], ext["gitignore_path"], ext["missing_rules"]
    if not missing:
        return True, [], ""
    orig_exists = gi_path.exists()
    orig_bytes = gi_path.read_bytes() if orig_exists else b""
    orig_text = orig_bytes.decode("utf-8", errors="replace") if orig_exists else ""
    existing = {line.rstrip() for line in orig_text.splitlines()}
    added = [rule for rule in missing if rule not in existing]
    if added:
        sep = "" if (not orig_text or orig_text.endswith(("\n", "\r"))) else "\n"
        gi_path.write_bytes(orig_bytes + (sep + "\n".join(added) + "\n").encode("utf-8"))
    for _, probe, is_dir in ext["probes"]:
        if is_ignored(git_root, probe, is_dir=is_dir) is not True:
            if added:
                gi_path.write_bytes(orig_bytes) if orig_exists else gi_path.unlink(missing_ok=True)
            return False, [], f"git check-ignore failed for {probe} after updating .gitignore"
    return True, added, ""


def _copy_if_missing(src: pathlib.Path, dst: pathlib.Path) -> str:
    if dst.exists():
        return "kept_existing"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    return "created"


def _merge_ignore_dirs(*cfgs: dict | None) -> list[str]:
    merged, seen = [], set()
    for cfg in cfgs:
        raw = cfg.get("ignore_dirs") if isinstance(cfg, dict) else None
        if not isinstance(raw, list):
            continue
        for item in raw:
            val = item.strip() if isinstance(item, str) else ""
            if val and val not in seen:
                seen.add(val)
                merged.append(val)
    return merged


def _write_config(cwd: pathlib.Path, state: dict, languages: str, migrate_shadow: bool) -> dict:
    defaults = json.loads((state["refs"] / "config.example.json").read_text(encoding="utf-8-sig"))
    merged, mode, old = dict(defaults), state["mode"], None
    if mode == "external" and migrate_shadow:
        old, _ = _load_existing_config(legacy_shadow_config_path(cwd))
        if old:
            merged.update(old)
    if state["existing_cfg"]:
        merged.update(state["existing_cfg"])
    elif languages == "auto":
        merged["languages"] = detect_languages(cwd)
    else:
        merged["languages"] = [item.strip() for item in languages.split(",") if item.strip()]
    merged["ignore_dirs"] = _merge_ignore_dirs(state["existing_cfg"], old, defaults)
    merged["mode"] = mode
    cfg_path = cwd / ".loop" / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return merged


def _dry_run_payload(cwd: pathlib.Path, state: dict, missing_rules: list[str]) -> dict:
    eff_mode, ext = state["mode"], state["ext"]
    planned: list[str] = []
    if eff_mode == "own" and ext and missing_rules:
        gi = ext["gitignore_path"]
        planned.append(".gitignore" if gi.parent == cwd else gi.as_posix())
    doc_prefix = ".loop/" if eff_mode == "external" else ""
    planned.extend([".loop/config.json", f"{doc_prefix}DECISIONS.md", f"{doc_prefix}FEATURE_MAP.md"])
    if eff_mode == "own":
        planned.append("AGENTS.md")
    planned.append(".loop/handoff.md")
    return {
        "status": "DRY_RUN", "dry_run": True, "cwd": str(cwd), "mode": eff_mode,
        "docs_index_mode": "agents-block" if eff_mode == "own" else "handoff-fallback",
        "planned_writes": planned, "exclude_target": ".gitignore" if missing_rules else "", "exclude_planned": missing_rules,
    }


def _apply_init(cwd: pathlib.Path, state: dict, languages: str, migrate_shadow: bool) -> tuple[int, dict]:
    eff_mode, ext = state["mode"], state["ext"]
    exclude_ok, exclude_added = bool(ext), []
    if eff_mode == "own" and ext:
        exclude_ok, exclude_added, err = _apply_gitignore(ext)
        if err:
            return 2, {"status": "FAILED", "error": err}
    cfg = _write_config(cwd, state, languages, migrate_shadow)
    doc_dir = (cwd / ".loop") if eff_mode == "external" else cwd
    dec_rel, feat_rel = (".loop/DECISIONS.md", ".loop/FEATURE_MAP.md") if eff_mode == "external" else ("DECISIONS.md", "FEATURE_MAP.md")
    dec_state = _copy_if_missing(state["refs"] / "decisions.template.md", doc_dir / "DECISIONS.md")
    feat_state = _copy_if_missing(state["refs"] / "feature_map.template.md", doc_dir / "FEATURE_MAP.md")
    if eff_mode == "external":
        agents_state, index_mode = "skipped_external_mode", "handoff-fallback"
    else:
        agents_state = upsert_marker_block(cwd / "AGENTS.md", INDEX_START, INDEX_END, render_agents_block(eff_mode))
        index_mode = "agents-block"
    handoff_path = cwd / ".loop" / "handoff.md"
    handoff_init = _copy_if_missing(state["refs"] / "handoff.template.md", handoff_path)
    upsert_marker_block(handoff_path, STATUS_START, STATUS_END, render_status_block(eff_mode, index_mode, dec_rel, feat_rel, exclude_ok))
    return 0, {
        "status": "PASSED", "cwd": str(cwd), "mode": eff_mode, "docs_index_mode": index_mode, "agents_md": agents_state,
        "decisions": {"path": dec_rel, "action": dec_state}, "feature_map": {"path": feat_rel, "action": feat_state},
        "handoff": {"path": ".loop/handoff.md", "action": handoff_init},
        "exclude_target": ".gitignore" if exclude_added else "", "exclude_added": exclude_added,
        "exclude_verified": exclude_ok, "languages": cfg["languages"],
    }


def run_init(cwd: pathlib.Path, mode: str = "", languages: str = "auto",
             switch_mode: bool = False, migrate_shadow: bool = False, dry_run: bool = False) -> tuple[int, dict]:
    cwd = cwd.expanduser().resolve()
    state, err = _preflight_all(cwd, mode, switch_mode)
    if err or state is None:
        return 2, {"status": "FAILED", "error": err}
    missing_rules = list(state["ext"]["missing_rules"]) if (state["mode"] == "own" and state["ext"]) else []
    if dry_run:
        return 0, _dry_run_payload(cwd, state, missing_rules)
    return _apply_init(cwd, state, languages, migrate_shadow)
