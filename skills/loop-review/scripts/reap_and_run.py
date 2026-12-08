#!/usr/bin/env python3
"""Timeout and cleanup wrapper for one invoked child command tree and new non-privileged local test ports (>= 1024); --status is read-only. Stdlib only."""

import argparse
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from devloop_ports import (
    DEFAULT_LOCK,
    DEFAULT_PORTS_SPEC,
    LOCK_ENV,
    LOCK_FILE_ENV,
    LockPermissionError,
    acquire_lock,
    is_none_ports,
    lock_file,
    parse_ports,
    resolve_ports,
)
from devloop_probe import PortProbeError, ProbePermissionError, probe_ports, probe_ports_detailed

ALLOWED_ROOT_ENV = "OMB_REAPER_ALLOWED_ROOT"
MIN_REAP_PORT = 1024
PROBE_PERM_HINT = "Hint: pass --ports none before -- for pure local unit/CLI tests; rerun with socket-permitted privileges for local-port or browser suites."


def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def sandbox_env():
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env[LOCK_ENV] = "1"
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    return env


def port_pids(spec=DEFAULT_PORTS_SPEC):
    if is_none_ports(spec):
        return {}
    return {port: set(pids) for port, pids in probe_ports(spec).items()} if os.name == "nt" else {}


def _is_safe_pid(pid):
    if isinstance(pid, bool) or not isinstance(pid, int):
        return False
    min_pid = 4 if os.name == "nt" else 1
    return pid > min_pid and pid not in (os.getpid(), os.getppid())


def _reapable_port_pids(spec=DEFAULT_PORTS_SPEC):
    return {port: pids for port, pids in port_pids(spec).items() if port >= MIN_REAP_PORT}


def flatten(mapping):
    return {pid for group in mapping.values() for pid in group}


def _kill_posix_group(pid, is_pgid=False):
    try:
        pgid = pid if is_pgid else os.getpgid(pid)
    except (OSError, ProcessLookupError):
        if _is_safe_pid(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        return
    if not (_is_safe_pid(pgid) and pgid != os.getpgrp()):
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
        for _ in range(5):
            os.killpg(pgid, 0)
            time.sleep(0.05)
        os.killpg(pgid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def kill_tree(pid, is_pgid=False):
    if not _is_safe_pid(pid):
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        return
    _kill_posix_group(pid, is_pgid=is_pgid)


def reap_new(baseline, spec=DEFAULT_PORTS_SPEC):
    if is_none_ports(spec):
        return [], []
    new_pids = sorted(pid for pid in (flatten(_reapable_port_pids(spec)) - baseline) if _is_safe_pid(pid))
    for pid in new_pids:
        kill_tree(pid)
    if new_pids:
        time.sleep(0.2)
    return new_pids, sorted(pid for pid in (flatten(_reapable_port_pids(spec)) - baseline) if _is_safe_pid(pid))


def _spawn_checked(cmd, work_dir):
    options = {"cwd": str(work_dir), "env": sandbox_env()}
    if os.name != "nt":
        options["start_new_session"] = True
    try:
        return subprocess.Popen(cmd, **options), 0
    except FileNotFoundError as exc:
        print(f"REAPER_SPAWN_NOT_FOUND: {cmd[0]}: {exc}", file=sys.stderr)
        return None, 127
    except PermissionError as exc:
        print(f"REAPER_SPAWN_PERMISSION_DENIED: {cmd[0]}: {exc}", file=sys.stderr)
        return None, 126
    except OSError as exc:
        print(f"REAPER_SPAWN_ERROR: {cmd[0]}: {exc}", file=sys.stderr)
        return None, 126


def _check_work_dir(cwd):
    work_dir = pathlib.Path(cwd).expanduser().resolve()
    if not work_dir.is_dir():
        return None, f"REAPER_REFUSED: cwd {work_dir} is missing"
    allowed = os.environ.get(ALLOWED_ROOT_ENV, "").strip()
    if allowed:
        root = pathlib.Path(allowed).expanduser().resolve()
        if not work_dir.is_relative_to(root):
            return None, f"REAPER_REFUSED: cwd {work_dir} outside allowed root {root}"
    return work_dir, ""


def _validate_port_spec(work_dir, spec, fallback_cwd):
    eff_spec = spec.strip() if str(spec or "").strip() else resolve_ports(work_dir, "", fallback_cwd=fallback_cwd or None)[0]
    if is_none_ports(eff_spec):
        return "none", 0
    try:
        parse_ports(eff_spec)
        return eff_spec, 0
    except ValueError as exc:
        print(f"REAPER_PROBE_ERROR: {exc}", file=sys.stderr)
        return "", 2


def run_with_reaper(cmd, timeout_sec, cwd, spec="", fallback_cwd=""):
    work_dir, err = _check_work_dir(cwd)
    if err or work_dir is None:
        print(err, file=sys.stderr)
        return 126
    eff_spec, bad_code = _validate_port_spec(work_dir, spec, fallback_cwd)
    if bad_code:
        return bad_code
    try:
        with acquire_lock(timeout_sec, cwd=work_dir, ports_spec=eff_spec):
            return _execute(cmd, timeout_sec, work_dir, eff_spec)
    except LockPermissionError as exc:
        print(f"REAPER_LOCK_PERMISSION_DENIED: {exc}", file=sys.stderr)
        return 126
    except TimeoutError as exc:
        print(f"REAPER_LOCK_TIMEOUT: {exc}", file=sys.stderr)
        return 124
    except ProbePermissionError as exc:
        print(f"REAPER_PROBE_PERMISSION_DENIED: {exc}\n{PROBE_PERM_HINT}", file=sys.stderr)
        return 126
    except (PortProbeError, RuntimeError) as exc:
        print(f"REAPER_PROBE_ERROR: {exc}", file=sys.stderr)
        return 125


def _cleanup_after_run(proc, skip_ports, baseline, spec, child_rc, timed_out=False):
    if os.name != "nt":
        kill_tree(proc.pid, is_pgid=True)
    elif timed_out or proc.poll() is None:
        kill_tree(proc.pid)
    if skip_ports:
        return child_rc
    try:
        killed, surviving = reap_new(baseline, spec)
    except PortProbeError as exc:
        print(f"REAPER_CLEANUP_FAILED: post-run port probe failed: {exc}", file=sys.stderr)
        return child_rc if child_rc != 0 else 125
    if killed:
        print(f"REAPER_PORT_CLEANUP: terminated run PIDs={killed}")
    if surviving:
        print(f"REAPER_CLEANUP_FAILED: surviving PIDs={surviving}", file=sys.stderr)
        return 125
    return child_rc


def _execute(cmd, timeout_sec, work_dir, spec):
    skip_ports = is_none_ports(spec)
    baseline = set() if skip_ports else flatten(_reapable_port_pids(spec))
    proc, spawn_rc = _spawn_checked(cmd, work_dir)
    if spawn_rc or proc is None:
        return spawn_rc
    timed_out, code = False, 0
    try:
        code = proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc.pid, is_pgid=(os.name != "nt"))
        print(f"REAPER_TIMEOUT: killed process tree PID={proc.pid} after {timeout_sec}s", file=sys.stderr)
    return _cleanup_after_run(proc, skip_ports, baseline, spec, 124 if timed_out else code, timed_out=timed_out)


def _emit_status_error(ports_spec, ports_source, as_json, prefix, err_code, exc, probe_status, rc):
    msg = f"{prefix}: {exc}\n{PROBE_PERM_HINT}" if err_code == "PROBE_PERMISSION_DENIED" else f"{prefix}: {exc}"
    print(msg, file=sys.stderr)
    if as_json:
        payload = {
            "checked_ports": ports_spec, "ports_source": ports_source,
            "probe_status": probe_status, "error_code": err_code, "error": str(exc), "listening": None,
        }
        print(json.dumps(payload, ensure_ascii=False))
    return rc


def _handle_status(ports_spec, as_json, ports_source="default"):
    try:
        res = probe_ports_detailed(ports_spec)
    except ProbePermissionError as exc:
        return _emit_status_error(ports_spec, ports_source, as_json, "REAPER_PROBE_PERMISSION_DENIED", "PROBE_PERMISSION_DENIED", exc, "unknown", 126)
    except (PortProbeError, RuntimeError) as exc:
        return _emit_status_error(ports_spec, ports_source, as_json, "REAPER_PROBE_ERROR", "PROBE_ERROR", exc, "unknown", 2)
    except ValueError as exc:
        return _emit_status_error(ports_spec, ports_source, as_json, "REAPER_PROBE_ERROR", "INVALID_PORTS", exc, "error", 2)
    listening = res["listening"] or {}
    if as_json:
        payload = {"checked_ports": ports_spec, "ports_source": ports_source, "probe_status": res["probe_status"], "listening": {str(k): v for k, v in listening.items()}}
        if res["probe_status"] != "disabled":
            payload["probe_method"] = res["probe_method"]
        if res.get("probe_note"):
            payload["probe_note"] = res["probe_note"]
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"REAPER_PORTS_STATUS: {listening}")
    return 0


def main(argv=None):
    configure_stdio()
    parser = argparse.ArgumentParser(description="Run one command under a process/port reaper.")
    parser.add_argument("--cwd", default=".", help="working directory for the command")
    parser.add_argument("--state-root", default="", help="fallback root for .loop/config.json ports")
    parser.add_argument("--timeout", type=int, default=60, help="seconds before the tree is killed")
    parser.add_argument("--ports", default="", help="port range, comma list, or 'none'")
    parser.add_argument("--status", action="store_true", help="print the current sandbox-port map")
    parser.add_argument("--json", action="store_true", help="print structured JSON with --status")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="command and arguments")
    args = parser.parse_args(argv)
    ports_spec, ports_source = resolve_ports(args.cwd, args.ports, fallback_cwd=args.state_root or None)
    if args.status:
        return _handle_status(ports_spec, args.json, ports_source)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        print("REAPER_USAGE_ERROR: missing command", file=sys.stderr)
        return 2
    return run_with_reaper(command, args.timeout, args.cwd, ports_spec, fallback_cwd=args.state_root)


if __name__ == "__main__":
    sys.exit(main())
