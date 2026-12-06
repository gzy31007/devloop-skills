#!/usr/bin/env python3
"""Isolated unit, property, and CLI tests for devloop v0.19 upgrades (Issue #1)."""

from __future__ import annotations

import errno, json, os, pathlib, random, socket, subprocess, sys, time

SCRIPTS = pathlib.Path(__file__).resolve().parent
DEVLOOP_OPS, REAPER = SCRIPTS / "devloop_ops.py", SCRIPTS / "reap_and_run.py"


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _run(cmd: list[str], cwd: pathlib.Path, stdin_text: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), input=stdin_text, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False, env=env)


def _ops(*args: str, cwd: pathlib.Path, stdin_text: str | None = None, env: dict | None = None) -> tuple[int, dict]:
    proc = _run([sys.executable, "-B", str(DEVLOOP_OPS), *args, "--json"], cwd, stdin_text=stdin_text, env=env)
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}


def _handoff(base: str, note: str = "新增条目") -> str:
    return (
        "# 交接\n\n| 字段 | 内容 |\n| --- | --- |\n| 版本 / 主题 | `v0.1 / brk` |\n"
        f"| 分支 | `feat/v0.1-brk` |\n| 基线 SHA | `{base}` |\n| 改动范围 | `app.py` |\n| 自测与返工验证证据 | `pytest -> exit 0` |\n\n"
        f"## 文档同步声明\n\n| 文档 | 状态 | 摘要 |\n| --- | --- | --- |\n| `DECISIONS.md` | `已更新` | {note} |\n| `FEATURE_MAP.md` | `已更新` | 新增功能行 |\n"
    )


def _seed_breaker_repo(repo: pathlib.Path) -> tuple[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    for args in (("init", "-b", "main"), ("config", "user.name", "T"), ("config", "user.email", "t@users.noreply.github.com")):
        assert _run(["git", *args], repo).returncode == 0
    _write(repo / "app.py", "x = 1\n")
    assert _run(["git", "add", "."], repo).returncode == 0 and _run(["git", "commit", "-m", "init"], repo).returncode == 0
    assert _ops("init", "--cwd", str(repo), "--mode", "own", cwd=repo)[0] == 0
    assert _run(["git", "add", "."], repo).returncode == 0 and _run(["git", "commit", "-m", "init devloop"], repo).returncode == 0
    base = _run(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    assert _run(["git", "checkout", "-b", "feat/v0.1-brk"], repo).returncode == 0
    _write(repo / "DECISIONS.md", "# D\n\n2026-12-01 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(repo / "FEATURE_MAP.md", "# F\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | X | `x` | `t` |\n")
    for idx in (1, 2, 3):
        _write(repo / "app.py", f"x = {idx + 1}\n")
        _write(repo / ".loop" / "handoff.md", _handoff(base))
        assert _run(["git", "add", "."], repo).returncode == 0 and _run(["git", "commit", "-m", f"c{idx}"], repo).returncode == 0
        assert _ops("review-record", "--cwd", str(repo), "--verdict", "reject", "--category", "method", cwd=repo, stdin_text=f"# r{idx}\nbad {idx}.\n")[0] == 0
    c3 = _run(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    assert _ops("review-record", "--cwd", str(repo), "--verdict", "reject", "--category", "method", cwd=repo, stdin_text="# r3\nbad 3.\n")[1]["idempotent"] is True
    return base, c3


def _check_breaker_continuation_and_binding(work: pathlib.Path) -> None:
    repo = work / "v019-brk"
    base, c3 = _seed_breaker_repo(repo)
    _write(repo / "app.py", "x = 10\n")
    assert _run(["git", "add", "app.py"], repo).returncode == 0 and _run(["git", "commit", "-m", "c4"], repo).returncode == 0
    c4 = _run(["git", "rev-parse", "HEAD"], repo).stdout.strip()

    assert _ops("review-status", "--cwd", str(repo), cwd=repo)[1]["recommended_next"] == "manual_decision"
    assert _ops("preflight", "--cwd", str(repo), "--reviewed-sha", c4[:10], cwd=repo)[0] == 0
    for bad_ref in ("HEAD", c3):
        assert any("[CANDIDATE_HEAD_MISMATCH]" in v for v in _ops("preflight", "--cwd", str(repo), "--reviewed-sha", bad_ref, cwd=repo)[1]["violations"])

    assert any("[CIRCUIT_BREAKER_ACTIVE]" in v for v in _ops("review-record", "--cwd", str(repo), "--verdict", "pass", cwd=repo, stdin_text="# unauth\nok.\n")[1]["violations"])
    for inv in ("HEAD", c4[:12]):
        assert any("[BREAKER_SHA_INVALID]" in v for v in _ops("review-record", "--cwd", str(repo), "--verdict", "pass", "--breaker-continue-sha", inv, cwd=repo, stdin_text="# inv\n")[1]["violations"])
    assert any("[BREAKER_SHA_MISMATCH]" in v for v in _ops("review-record", "--cwd", str(repo), "--verdict", "pass", "--breaker-continue-sha", c3, cwd=repo, stdin_text="# mm\nok.\n")[1]["violations"])
    assert _ops("review-record", "--cwd", str(repo), "--verdict", "pass", "--reviewed-sha", c4, "--breaker-continue-sha", c4, cwd=repo, stdin_text="# ok\npass.\n")[0] == 0
    assert _ops("review-status", "--cwd", str(repo), cwd=repo)[1]["recommended_next"] == "/loop-ship"

    assert any("[CIRCUIT_BREAKER_ACTIVE]" in v for v in _ops("review-record", "--cwd", str(repo), "--verdict", "pass", cwd=repo, stdin_text="# ok\npass.\n")[1]["violations"])
    assert _ops("review-record", "--cwd", str(repo), "--verdict", "pass", "--breaker-continue-sha", c4.upper(), cwd=repo, stdin_text="# ok\npass.\n")[1]["idempotent"] is True

    assert _run(["git", "commit", "--amend", "-m", "c4 amended"], repo).returncode == 0
    st_am = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
    assert st_am["recommended_next"] == "manual_decision" and st_am["pass_stale"] is True, st_am

    _write(repo / "app.py", "x = 11\n")
    assert _run(["git", "add", "app.py"], repo).returncode == 0 and _run(["git", "commit", "-m", "c5"], repo).returncode == 0
    st_c5 = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
    assert st_c5["recommended_next"] == "manual_decision" and st_c5["pass_stale"] is True, st_c5
    assert any("[BREAKER_SHA_MISMATCH]" in v for v in _ops("review-record", "--cwd", str(repo), "--verdict", "pass", "--breaker-continue-sha", c4, cwd=repo, stdin_text="# stale\nok.\n")[1]["violations"])
    assert _ops("release-gate", "--cwd", str(repo), "--phase", "pre-merge", "--ports", "none", cwd=repo)[0] == 1
    _check_corrupt_and_prebreaker(work, repo, base, c4)


def _check_corrupt_and_prebreaker(work: pathlib.Path, repo: pathlib.Path, base: str, c4: str) -> None:
    from devloop_review_store import format_review_doc
    rec_path = pathlib.Path(_ops("review-status", "--cwd", str(repo), cwd=repo)[1]["latest_record"]["path"])
    orig_txt = rec_path.read_text(encoding="utf-8")
    meta = dict(_ops("review-status", "--cwd", str(repo), cwd=repo)[1]["latest_record"])
    for key in ("filename", "path"):
        meta.pop(key, None)
    for bad_auth in ("", "0" * 40):
        _write(rec_path, format_review_doc({**meta, "breaker_authorized_sha": bad_auth}, "# ok\npass.\n"))
        st_bad = _ops("review-status", "--cwd", str(repo), cwd=repo)[1]
        assert st_bad["recommended_next"] == "fix_corrupt_records" and any("[REVIEW_RECORD_CORRUPT]" in v for v in st_bad["corrupt_records"]), st_bad
    _write(rec_path, orig_txt)

    pre = work / "pre-brk"
    pre.mkdir(parents=True, exist_ok=True)
    for args in (("init", "-b", "main"), ("config", "user.name", "T"), ("config", "user.email", "t@users.noreply.github.com")):
        _run(["git", *args], pre)
    _write(pre / "app.py", "x = 1\n")
    _run(["git", "add", "."], pre)
    _run(["git", "commit", "-m", "init"], pre)
    _ops("init", "--cwd", str(pre), "--mode", "own", cwd=pre)
    _run(["git", "add", "."], pre)
    _run(["git", "commit", "-m", "init d"], pre)
    b0 = _run(["git", "rev-parse", "HEAD"], pre).stdout.strip()
    _run(["git", "checkout", "-b", "feat/v0.1-brk"], pre)
    _write(pre / "DECISIONS.md", "# D\n\n2026-12-01 | [active] | 选择：A | 放弃：B | 触发：C\n")
    _write(pre / "FEATURE_MAP.md", "# F\n\n| 版本 | 功能 | 入口 | 验证 |\n| --- | --- | --- | --- |\n| v0.1 | X | `x` | `t` |\n")
    _write(pre / ".loop" / "handoff.md", _handoff(b0))
    _run(["git", "add", "."], pre)
    _run(["git", "commit", "-m", "c1"], pre)
    c1 = _run(["git", "rev-parse", "HEAD"], pre).stdout.strip()
    assert any("[BREAKER_SHA_MISMATCH]" in v for v in _ops("review-record", "--cwd", str(pre), "--verdict", "pass", "--breaker-continue-sha", c4, cwd=pre, stdin_text="# mm\nok.\n")[1]["violations"])
    c_ok, r_ok = _ops("review-record", "--cwd", str(pre), "--verdict", "pass", "--breaker-continue-sha", c1, cwd=pre, stdin_text="# ok\npass.\n")
    assert c_ok == 0 and "breaker_authorized_sha" not in r_ok["record"], r_ok


def _check_probe_parsers_and_prop(work: pathlib.Path) -> None:
    from devloop_probe import PortProbeError, parse_posix_netstat, parse_proc_net_tcp, parse_ss_ltn, parse_windows_netstat, _probe_proc_net
    pset = {18750, 18751, 18752, 18753}
    assert parse_windows_netstat("Active Connections\n  Proto  Local Address  Foreign Address  State  PID\n", pset) == {}
    assert parse_windows_netstat("活动连接\n  协议  本地地址  外部地址  状态  PID\n  TCP  127.0.0.1:18750  0.0.0.0:0  LISTENING  4200\n", pset) == {18750: [4200]}
    try:
        parse_windows_netstat("   \n", pset)
        raise AssertionError("empty windows netstat did not raise")
    except PortProbeError:
        pass
    mac_txt = "Proto Recv-Q Send-Q Local Address Foreign Address (state)\ntcp4 0 0 127.0.0.1.18750 *.* LISTEN\ntcp6 0 0 ::1.18751 *.* LISTEN\ntcp46 0 0 *.18752 *.* LISTEN\nudp4 0 0 127.0.0.1.18753 *.*\n"
    assert parse_posix_netstat(mac_txt, pset, dot_port=True) == {18750: [], 18751: [], 18752: []}
    lnx_txt = "Proto Recv-Q Send-Q Local Address Foreign Address State\ntcp 0 0 127.0.0.1:18750 0.0.0.0:* LISTEN\ntcp6 0 0 [::1]:18751 :::* LISTEN\n"
    assert parse_posix_netstat(lnx_txt, pset, dot_port=False) == {18750: [], 18751: []}
    assert parse_ss_ltn("State Recv-Q Send-Q Local Address:Port Peer Address:Port\nLISTEN 0 128 127.0.0.1:18750 0.0.0.0:*\nLISTEN 0 128 [::1]:18752 [::]:*\n", pset) == {18750: [], 18752: []}

    pdir = work / "proc_net"
    _write(pdir / "tcp", "  sl  local_address rem_address st tx_queue rx_queue\n   0: 0100007F:493E 00000000:0000 0A 0:0\n   1: 0100007F:493F 0100007F:9000 01 0:0\n")
    assert _probe_proc_net(pset, pdir) == {18750: []}
    _write(pdir / "tcp6", "  sl  local_address rem_address st\n   0: 00000000000000000000000001000000:493F 00000000000000000000000000000000:0000 0A\n")
    assert _probe_proc_net(pset, pdir) == {18750: [], 18751: []}
    _write(work / "proc_bad" / "tcp", "corrupt header\n")
    try:
        parse_proc_net_tcp((work / "proc_bad" / "tcp").read_text(encoding="utf-8"), pset)
        raise AssertionError("corrupt /proc/net/tcp header did not raise")
    except PortProbeError:
        pass

    rng = random.Random(20261201)
    port_pool = list(range(18750, 18770))
    for _ in range(200):
        chosen = sorted(rng.sample(port_pool, rng.randint(0, 6)))
        bsd_rows = [f"tcp4 0 0 {rng.choice(['127.0.0.1', '*'])}.{p} *.* LISTEN" if rng.random() < 0.6 else f"tcp6 0 0 ::1.{p} *.* LISTEN" for p in chosen]
        assert sorted(parse_posix_netstat("Proto Local Address State\n" + "\n".join(bsd_rows), set(port_pool), True)) == chosen
        lnx_rows = [f"tcp 0 0 {rng.choice(['127.0.0.1', '[::1]'])}:{p} 0.0.0.0:* LISTEN" for p in chosen]
        assert sorted(parse_posix_netstat("Proto Local Address State\n" + "\n".join(lnx_rows), set(port_pool), False)) == chosen


def _check_posix_fallback_and_cli(work: pathlib.Path) -> None:
    from devloop_probe import PortProbeError, ProbePermissionError, _probe_posix_detailed
    pset = {18750, 18751}
    pdir = work / "proc_fb"
    _write(pdir / "tcp", "sl local_address rem_address st\n 0: 0100007F:493E 00000000:0000 0A\n")
    r_proc = _probe_posix_detailed([18750, 18751], connect_fn=lambda f, a, p: (_ for _ in ()).throw(PermissionError("EPERM")), proc_dir=pdir, platform_name="linux")
    assert (r_proc["probe_status"], r_proc["probe_method"], r_proc["listening"]) == ("fallback", "proc_net_tcp", {18750: []}), r_proc
    r_bsd = _probe_posix_detailed([18750, 18751], connect_fn=lambda f, a, p: errno.EPERM, proc_dir=work / "no_proc", platform_name="darwin", cmd_runner=lambda c: "Proto Local Address (state)\ntcp6 0 0 ::1.18751 *.* LISTEN\n")
    assert (r_bsd["probe_status"], r_bsd["probe_method"], r_bsd["listening"]) == ("fallback", "netstat", {18751: []}), r_bsd
    for fn, exp in ((lambda f, a, p: errno.EPERM, ProbePermissionError), (lambda f, a, p: errno.ETIMEDOUT, PortProbeError)):
        try:
            _probe_posix_detailed([18750], connect_fn=fn, check_ipv6=False, proc_dir=work / "no_proc", platform_name="linux", cmd_runner=lambda c: (_ for _ in ()).throw(ProbePermissionError("denied")))
            raise AssertionError(f"{exp} not raised")
        except exp:
            pass

    hook = work / "pypath_hook"
    _write(hook / "sitecustomize.py", "import devloop_probe\n_orig_d = devloop_probe.probe_ports_detailed\ndef _deny(spec, *a, **kw):\n    if str(spec).strip().lower() == 'none':\n        return _orig_d(spec, *a, **kw)\n    raise devloop_probe.ProbePermissionError('Operation not permitted')\ndevloop_probe.probe_ports_detailed = _deny\ndevloop_probe.probe_ports = _deny\n")
    env = {**os.environ, "PYTHONPATH": f"{hook}{os.pathsep}{SCRIPTS}"}
    _check_reaper_perm_and_sha_edges(work, env)


def _check_reaper_perm_and_sha_edges(work: pathlib.Path, env: dict[str, str]) -> None:
    r_j = _run([sys.executable, str(REAPER), "--status", "--ports", "18750-18755", "--json"], work, env=env)
    pj = json.loads(r_j.stdout)
    exp_pj = {"checked_ports": "18750-18755", "ports_source": "cli", "probe_status": "unknown", "error_code": "PROBE_PERMISSION_DENIED", "error": "Operation not permitted", "listening": None}
    assert (r_j.returncode, pj) == (126, exp_pj), (r_j.returncode, r_j.stdout, r_j.stderr)
    assert all(t in r_j.stderr for t in ("REAPER_PROBE_PERMISSION_DENIED:", "--ports none", "socket-permitted")) and "Traceback" not in r_j.stderr
    r_t = _run([sys.executable, str(REAPER), "--status", "--ports", "18750-18755"], work, env=env)
    assert (r_t.returncode, r_t.stdout) == (126, "") and "REAPER_PROBE_PERMISSION_DENIED:" in r_t.stderr and "--ports none" in r_t.stderr
    r_run = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", "18750-18755", "--", sys.executable, "-c", "print('RUN_OK')"], work, env=env)
    assert (r_run.returncode, r_run.stdout) == (126, ""), (r_run.returncode, r_run.stdout, r_run.stderr)
    assert all(t in r_run.stderr for t in ("REAPER_PROBE_PERMISSION_DENIED:", "--ports none", "socket-permitted")) and "Traceback" not in r_run.stderr
    r_none = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", "none", "--", sys.executable, "-c", "print('RUN_OK')"], work, env=env)
    assert (r_none.returncode, r_none.stdout.strip()) == (0, "RUN_OK"), (r_none.returncode, r_none.stdout, r_none.stderr)
    r_st_none = _run([sys.executable, str(REAPER), "--status", "--ports", "none", "--json"], work, env=env)
    assert (r_st_none.returncode, json.loads(r_st_none.stdout)["probe_status"]) == (0, "disabled"), (r_st_none.returncode, r_st_none.stdout)
    nongit = work / "nongit_sha_check"
    nongit.mkdir(parents=True, exist_ok=True)
    c_ng_pf, r_ng_pf = _ops("preflight", "--cwd", str(nongit), cwd=nongit)
    c_ng_st, r_ng_st = _ops("review-status", "--cwd", str(nongit), cwd=nongit)
    assert (c_ng_pf, "candidate_sha" in r_ng_pf, "head_sha" in r_ng_pf) == (2, False, False), r_ng_pf
    assert (c_ng_st, r_ng_st["is_git"], "head_sha" in r_ng_st) == (0, False, False), r_ng_st
    c_g, r_g = _ops("release-gate", "--cwd", str(work / "v019-brk"), "--phase", "pre-merge", "--ports", "18750", cwd=work, env=env)
    assert c_g == 1 and any("[PORT_PROBE_PERMISSION_DENIED]" in v for v in r_g["violations"]), r_g


def _check_spawn_and_lock_errors(work: pathlib.Path, env: dict[str, str], dir_cmd: pathlib.Path) -> None:
    r_nf = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", "none", "nonexistent_cmd_xyz_123"], work, env=env)
    assert r_nf.returncode == 127 and "REAPER_SPAWN_NOT_FOUND:" in r_nf.stderr and "Traceback" not in r_nf.stderr
    r_pd = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", "none", str(dir_cmd)], work, env=env)
    assert r_pd.returncode == 126 and "REAPER_SPAWN_PERMISSION_DENIED:" in r_pd.stderr and "Traceback" not in r_pd.stderr
    if os.name == "nt":
        txt_cmd = _write(work / "not_exe.txt", "hello\n")
        r_se = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", "none", str(txt_cmd)], work, env=env)
        assert r_se.returncode == 126 and "REAPER_SPAWN_ERROR:" in r_se.stderr and "Traceback" not in r_se.stderr
    t0 = time.monotonic()
    r_lk = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", "none", sys.executable, "-c", "print(1)"], work, env={**env, "OMB_REAPER_LOCK_FILE": str(dir_cmd)})
    assert r_lk.returncode == 126 and "REAPER_LOCK_PERMISSION_DENIED:" in r_lk.stderr and (time.monotonic() - t0) < 5.0


def _check_listener_survival(work: pathlib.Path, env: dict[str, str], dir_cmd: pathlib.Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    srv = subprocess.Popen([sys.executable, "-c", f"import socket,time; s=socket.socket(); s.bind(('127.0.0.1',{port})); s.listen(1); time.sleep(30)"])
    time.sleep(0.5)
    try:
        st_on = json.loads(_run([sys.executable, str(REAPER), "--status", "--ports", str(port), "--json"], work, env=env).stdout)
        assert st_on["probe_status"] == "ok" and str(port) in st_on["listening"], st_on
        r_deny = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", str(port), str(dir_cmd)], work, env=env)
        assert r_deny.returncode == 126 and srv.poll() is None
        r_fail = _run([sys.executable, str(REAPER), "--cwd", str(work), "--ports", str(port), sys.executable, "-c", "import sys; sys.exit(7)"], work, env=env)
        assert r_fail.returncode == 7 and "REAPER_SPAWN_" not in r_fail.stderr and srv.poll() is None
    finally:
        srv.kill()
        srv.wait()
    st_off = json.loads(_run([sys.executable, str(REAPER), "--status", "--ports", str(port), "--json"], work, env=env).stdout)
    assert st_off["probe_status"] == "ok" and st_off["listening"] == {}, st_off


def _check_spawn_and_listener_survival(work: pathlib.Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("OMB_REAPER_LOCK_HELD", "OMB_REAPER_ALLOWED_ROOT")}
    env["OMB_REAPER_LOCK_FILE"] = str(work / "v019-reap.lock")
    dir_cmd = work / "exec_dir"
    dir_cmd.mkdir(exist_ok=True)
    _check_spawn_and_lock_errors(work, env, dir_cmd)
    _check_listener_survival(work, env, dir_cmd)


def _check_reaper_safety_guards() -> None:
    import reap_and_run

    for bad_pid in (0, -1, 1, True, False, os.getpid(), os.getppid(), 4 if os.name == "nt" else 1):
        assert not reap_and_run._is_safe_pid(bad_pid), bad_pid
        reap_and_run.kill_tree(bad_pid)
    assert reap_and_run._is_safe_pid(999999)

    orig = reap_and_run.port_pids
    reap_and_run.port_pids = lambda spec="": {80: {99999}, 443: {99997}, 18750: {99998}}
    try:
        assert reap_and_run._reapable_port_pids("80,443,18750") == {18750: {99998}}
    finally:
        reap_and_run.port_pids = orig


def check_v019_upgrades(work: pathlib.Path) -> str:
    _check_breaker_continuation_and_binding(work)
    _check_probe_parsers_and_prop(work)
    _check_posix_fallback_and_cli(work)
    _check_spawn_and_listener_survival(work)
    _check_reaper_safety_guards()
    return "v0.19: breaker single-turn auth, port probe fallbacks (seed=20261201), spawn/lock/reap guards verified"
