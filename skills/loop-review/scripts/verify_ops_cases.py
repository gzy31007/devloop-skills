#!/usr/bin/env python3
"""Isolated self-tests for arch_gate generated_paths and devloop_ops init/resolve-kit."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

SCRIPTS = pathlib.Path(__file__).resolve().parent
SKILLS = SCRIPTS.parents[1]
ARCH_GATE = SCRIPTS / "arch_gate.py"
DEVLOOP_OPS = SCRIPTS / "devloop_ops.py"


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _run(cmd: list[str], cwd: pathlib.Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False, env=env,
    )


def _git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return _run(["git", *args], cwd)


def _init_git_repo(repo: pathlib.Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init", "-b", "main").returncode == 0
    _git(repo, "config", "user.name", "Test Bot")
    _git(repo, "config", "user.email", "test@users.noreply.github.com")
    _write(repo / "app.py", "def run():\n    return 1\n")
    assert _git(repo, "add", "app.py").returncode == 0
    assert _git(repo, "commit", "-m", "init").returncode == 0
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _gate(target: pathlib.Path, *extra: str, env: dict | None = None) -> tuple[int, dict]:
    proc = _run([sys.executable, str(ARCH_GATE), "--json", str(target), *extra], target, env=env)
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}


def _ops(*args: str, cwd: pathlib.Path, env: dict | None = None) -> tuple[int, dict]:
    proc = _run([sys.executable, str(DEVLOOP_OPS), *args, "--json"], cwd, env=env)
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}


def check_generated_paths(work: pathlib.Path) -> str:
    non_git = work / "gp-nongit"
    _write(non_git / "ok.py", "x = 1\n")
    _write(non_git / ".loop" / "config.json", json.dumps({"generated_paths": []}))
    code, rep = _gate(non_git)
    assert code == 0 and rep["generated_paths_checked"] is False, rep
    _write(non_git / ".loop" / "config.json", json.dumps({"generated_paths": ["board.md"]}))
    code, rep = _gate(non_git)
    assert code == 1 and any("[GENERATED_PATH_NOT_GIT]" in v for v in rep["violations"]), rep

    repo = work / "gp-repo"
    _init_git_repo(repo)
    _write(repo / ".loop" / "config.json", json.dumps({"generated_paths": ["board.md"]}))
    code, rep = _gate(repo)
    assert code == 1 and any("[GENERATED_PATH_UNIGNORED] board.md" in v for v in rep["violations"]), rep
    _write(repo / ".gitignore", "board.md\nout/\n")
    code, rep = _gate(repo)
    assert code == 0 and rep["generated_paths_checked"] is True, rep

    _write(repo / "board.md", "# tracked despite ignore\n")
    assert _git(repo, "add", "-f", "board.md").returncode == 0
    code, rep = _gate(repo)
    assert code == 1 and any("[GENERATED_PATH_TRACKED] board.md" in v for v in rep["violations"]), rep
    assert _git(repo, "rm", "--cached", "board.md").returncode == 0

    _write(repo / "out" / "nested.txt", "data\n")
    assert _git(repo, "add", "-f", "out/nested.txt").returncode == 0
    _write(repo / ".loop" / "config.json", json.dumps({"generated_paths": ["out/"]}))
    code, rep = _gate(repo)
    assert code == 1 and any("[GENERATED_PATH_TRACKED] out" in v for v in rep["violations"]), rep
    assert _git(repo, "rm", "--cached", "out/nested.txt").returncode == 0

    sub = repo / "sub"
    _write(sub / "mod.py", "y = 2\n")
    _write(sub / ".loop" / "config.json", json.dumps({"generated_paths": ["../board.md"]}))
    code, rep = _gate(sub)
    assert code == 0 and rep["generated_paths_checked"] is True, rep

    _write(repo / ".loop" / "config.json", json.dumps({"generated_paths": ["*.md"]}))
    code, rep = _gate(repo)
    assert code == 1 and any("[GENERATED_PATH_INVALID]" in v for v in rep["violations"]), rep

    no_git_env = {k: v for k, v in os.environ.items() if k.upper() != "PATH"}
    no_git_env["PATH"] = ""
    _write(repo / ".loop" / "config.json", json.dumps({"generated_paths": ["board.md"]}))
    code, rep = _gate(repo, env=no_git_env)
    assert code == 1 and any("[GENERATED_PATH_GIT_MISSING]" in v for v in rep["violations"]), rep
    return "generated_paths: board.md/tracked+ignored/dir-descendant/subdir/invalid/no-git verified"


def _git_exclude(repo: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").stdout.strip())


def _check_init_ext_rejections(work: pathlib.Path) -> None:
    from devloop_git import shadow_config_path

    non_git = work / "ext-nongit"
    non_git.mkdir(parents=True, exist_ok=True)
    code, rep = _ops("init", "--cwd", str(non_git), "--mode", "external", cwd=non_git)
    assert (code, (non_git / ".loop").exists(), (non_git / "AGENTS.md").exists()) == (2, False, False), rep

    unign = work / "ext-unignored"
    _init_git_repo(unign)
    code, rep = _ops("init", "--cwd", str(unign), "--mode", "external", cwd=unign)
    assert (code, (unign / ".loop").exists(), (unign / "AGENTS.md").exists()) == (2, False, False), rep
    assert (".loop" in _git_exclude(unign).read_text(encoding="utf-8"), shadow_config_path(unign).exists()) == (False, False)

    neg = work / "ext-negation"
    _init_git_repo(neg)
    _write(_git_exclude(neg), "/.loop/\n")
    _write(neg / ".gitignore", "!.loop/\n!.loop/**\n")
    code, rep = _ops("init", "--cwd", str(neg), "--mode", "external", cwd=neg)
    assert (code, (neg / ".loop").exists(), (neg / "AGENTS.md").exists()) == (2, False, False), rep


def _check_init_ext_pass(work: pathlib.Path) -> None:
    from devloop_git import shadow_config_path

    e1 = work / "dup-a" / "same-name"
    _init_git_repo(e1)
    _write(_git_exclude(e1), "/.loop/\n")
    code, dr = _ops("init", "--cwd", str(e1), "--mode", "external", "--dry-run", cwd=e1)
    assert (code, dr["status"], dr["docs_index_mode"]) == (0, "DRY_RUN", "handoff-fallback"), dr
    assert ("AGENTS.md" in dr["planned_writes"], (e1 / ".loop").exists()) == (False, False)
    code, rep = _ops("init", "--cwd", str(e1), "--mode", "external", cwd=e1)
    assert (code, rep["agents_md"], rep["docs_index_mode"], rep["exclude_verified"]) == (0, "skipped_external_mode", "handoff-fallback", True), rep
    assert ((e1 / "AGENTS.md").exists(), shadow_config_path(e1).exists(), _git(e1, "status", "--porcelain").stdout.strip()) == (False, False, "")


def _check_init_e2_tracked_agents(work: pathlib.Path) -> None:
    e2 = work / "ext-e2"
    _init_git_repo(e2)
    upstream_agents = "# Upstream Agents\nKeep verbatim.\n"
    _write(e2 / "AGENTS.md", upstream_agents)
    assert _git(e2, "add", "AGENTS.md").returncode == 0
    assert _git(e2, "commit", "-m", "track agents").returncode == 0
    _write(_git_exclude(e2), "/.loop/\n")
    code, rep = _ops("init", "--cwd", str(e2), "--mode", "external", cwd=e2)
    assert code == 0 and rep["agents_md"] == "skipped_external_mode" and rep["docs_index_mode"] == "handoff-fallback", rep
    assert (e2 / "AGENTS.md").read_text(encoding="utf-8") == upstream_agents
    assert "handoff-fallback" in (e2 / ".loop" / "handoff.md").read_text(encoding="utf-8")
    assert _git(e2, "status", "--porcelain").stdout.strip() == ""


def _check_init_preflight_rejections(work: pathlib.Path, own: pathlib.Path) -> None:
    assert _ops("init", "--cwd", str(own), "--mode", "external", cwd=own)[0] == 2
    bad_json = work / "bad-json"
    _write(bad_json / ".loop" / "config.json", "{invalid")
    assert _ops("init", "--cwd", str(bad_json), "--mode", "own", cwd=bad_json)[0] == 2
    assert not (bad_json / "AGENTS.md").exists()
    bad_mark = work / "bad-marker"
    _write(bad_mark / "AGENTS.md", "<!-- devloop:index:start -->\norphan\n")
    assert _ops("init", "--cwd", str(bad_mark), "--mode", "own", cwd=bad_mark)[0] == 2
    assert not (bad_mark / ".loop").exists()


def _check_ignore_dirs_merge(work: pathlib.Path) -> None:
    import arch_gate
    ex_cfg = json.loads((SKILLS / "loop-review" / "references" / "config.example.json").read_text(encoding="utf-8-sig"))
    assert arch_gate.DEFAULTS["ignore_dirs"] == ex_cfg["ignore_dirs"]

    repo = work / "k1-merge-repo"
    _init_git_repo(repo)
    _write(repo / ".loop" / "config.json", json.dumps({
        "mode": "own", "max_lines": 250, "ignore_dirs": [".git", "custom-out", " ", "custom-out", 123],
    }))
    code, rep = _ops("init", "--cwd", str(repo), cwd=repo)
    assert code == 0, rep
    cfg = json.loads((repo / ".loop" / "config.json").read_text(encoding="utf-8"))
    assert cfg["max_lines"] == 250 and cfg["ignore_dirs"][:2] == [".git", "custom-out"], cfg["ignore_dirs"]
    for req in (".opencode", ".agents", ".claude", ".codex", ".loop"):
        assert req in cfg["ignore_dirs"] and cfg["ignore_dirs"].count(req) == 1, cfg["ignore_dirs"]
    before = (repo / ".loop" / "config.json").read_bytes()
    assert _ops("init", "--cwd", str(repo), cwd=repo)[0] == 0
    assert (repo / ".loop" / "config.json").read_bytes() == before

    _write(repo / ".loop" / "config.json", json.dumps({"mode": "own", "ignore_dirs": "bad"}))
    assert _ops("init", "--cwd", str(repo), cwd=repo)[0] == 0
    assert json.loads((repo / ".loop" / "config.json").read_text(encoding="utf-8"))["ignore_dirs"] == ex_cfg["ignore_dirs"]

    from devloop_git import legacy_shadow_config_path, shadow_config_path
    mig = work / "k1-migrate-ext"
    _init_git_repo(mig)
    _write(_git_exclude(mig), "/.loop/\n")
    legacy = legacy_shadow_config_path(mig)
    _write(legacy, json.dumps({"ignore_dirs": [".git", "legacy-out"]}))
    try:
        assert _ops("init", "--cwd", str(mig), "--mode", "external", "--migrate-shadow", cwd=mig)[0] == 0
        m_cfg = json.loads((mig / ".loop" / "config.json").read_text(encoding="utf-8"))
        assert "legacy-out" in m_cfg["ignore_dirs"] and ".opencode" in m_cfg["ignore_dirs"], m_cfg["ignore_dirs"]
        assert not shadow_config_path(mig).exists()
        _write(legacy, "{corrupt")
        assert _ops("init", "--cwd", str(mig), "--mode", "external", "--migrate-shadow", cwd=mig)[0] == 0
    finally:
        legacy.unlink(missing_ok=True)


def _check_own_init(work: pathlib.Path) -> pathlib.Path:
    own = work / "own-repo"
    _init_git_repo(own)
    code, dr = _ops("init", "--cwd", str(own), "--mode", "own", "--dry-run", cwd=own)
    assert (code, dr["status"], dr["exclude_target"], "/.loop/reviews/" in dr["exclude_planned"]) == (0, "DRY_RUN", ".gitignore", True), dr
    assert ((own / ".loop").exists(), (own / "AGENTS.md").exists(), (own / ".gitignore").exists()) == (False, False, False)
    (own / ".gitignore").write_text("dist/", encoding="utf-8", newline="\n")
    code, rep = _ops("init", "--cwd", str(own), "--mode", "own", cwd=own)
    assert (code, rep["mode"], rep["agents_md"], rep["exclude_verified"], rep["exclude_target"]) == (0, "own", "created", True, ".gitignore"), rep
    assert "/.loop/reviews/" in rep["exclude_added"]
    assert (own / ".gitignore").read_text(encoding="utf-8") == "dist/\n/.loop/reviews/\n/.loop/archive/\n"
    assert ".loop" not in _git_exclude(own).read_text(encoding="utf-8")
    assert _git(own, "check-ignore", "-q", "--no-index", ".loop/reviews/_probe/r01-pass.md").returncode == 0
    assert _git(own, "check-ignore", "-q", "--no-index", ".loop/archive/_probe/r01-pass.md").returncode == 0
    orig_agents = (own / "AGENTS.md").read_text(encoding="utf-8")
    _write(own / "AGENTS.md", "# Custom Header\n\n" + orig_agents + "\n# Custom Footer\n")
    cfg = json.loads((own / ".loop" / "config.json").read_text(encoding="utf-8"))
    cfg["max_lines"] = 250
    _write(own / ".loop" / "config.json", json.dumps(cfg))
    _write(own / "DECISIONS.md", (own / "DECISIONS.md").read_text(encoding="utf-8") + "\n2026-11-25 | [active] | custom |\n")
    code, rep = _ops("init", "--cwd", str(own), cwd=own)
    assert (code, rep["agents_md"], rep["exclude_added"]) == (0, "updated", []), rep
    after_agents = (own / "AGENTS.md").read_text(encoding="utf-8")
    assert (after_agents.startswith("# Custom Header\n\n"), after_agents.endswith("# Custom Footer\n"), after_agents.count("<!-- devloop:index:start -->")) == (True, True, 1)
    assert json.loads((own / ".loop" / "config.json").read_text(encoding="utf-8"))["max_lines"] == 250
    return own


def _check_own_negations(work: pathlib.Path) -> None:
    for idx, gi_body in enumerate(("!.loop/reviews/\n!.loop/reviews/**\n", "!.loop/reviews/\n")):
        own_neg = work / f"own-negation-{idx}"
        _init_git_repo(own_neg)
        _write(own_neg / ".gitignore", gi_body)
        code, rep = _ops("init", "--cwd", str(own_neg), "--mode", "own", cwd=own_neg)
        assert code == 2 and not (own_neg / ".loop").exists() and not (own_neg / "AGENTS.md").exists(), rep
        assert (own_neg / ".gitignore").read_text(encoding="utf-8") == gi_body


def check_ops_init_and_resolve(work: pathlib.Path) -> str:
    env = {**os.environ, "DEVLOOP_KIT": str(SKILLS)}
    code, rep = _ops("resolve-kit", "--cwd", str(work), cwd=work, env=env)
    assert code == 0 and rep["source"] == "env:DEVLOOP_KIT", rep
    from devloop_git import is_valid_kit
    fake_kit = work / "partial-kit"
    _write(fake_kit / "loop-review" / "scripts" / "arch_gate.py", "# partial\n")
    assert not is_valid_kit(fake_kit)
    own = _check_own_init(work)
    _check_own_negations(work)
    _check_init_preflight_rejections(work, own)
    _check_init_ext_rejections(work)
    _check_init_ext_pass(work)
    _check_init_e2_tracked_agents(work)
    _check_ignore_dirs_merge(work)
    return "devloop_ops: resolve-kit, dry-run, own .gitignore/idempotency, external zero-concealment verified"
