#!/usr/bin/env python3
"""Cross-platform loopback port probing with permission-aware fallbacks. Stdlib only."""

from __future__ import annotations

import errno
import os
import pathlib
import socket
import subprocess
import sys

from devloop_ports import DEFAULT_PORTS_SPEC, is_none_ports, parse_ports

PERM_ERRNOS = frozenset({errno.EPERM, errno.EACCES, 10013})
IPV6_SKIP_ERRNOS = frozenset(
    code for name in ("EAFNOSUPPORT", "EADDRNOTAVAIL", "ENETUNREACH", "EPROTONOSUPPORT")
    if (code := getattr(errno, name, None)) is not None
)
PERM_MARKERS = ("access is denied", "permission denied", "operation not permitted", "requires elevation", "拒绝访问")


class PortProbeError(RuntimeError):
    """Port probing failed for reasons other than a closed/free port."""

    code = "PROBE_ERROR"


class ProbePermissionError(PortProbeError):
    """Port probing was blocked by OS/sandbox socket or table permissions."""

    code = "PROBE_PERMISSION_DENIED"


def _parse_win_row(parts: list[str], port_set: set[int]) -> tuple[int, int] | None:
    if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING" or ":" not in parts[1]:
        return None
    port_text = parts[1].rsplit(":", 1)[1]
    if not (port_text.isdigit() and parts[4].isdigit()):
        return None
    port, pid = int(port_text), int(parts[4])
    return (port, pid) if (port in port_set and pid > 0) else None


def parse_windows_netstat(stdout: str, port_set: set[int]) -> dict[int, list[int]]:
    if not stdout.strip():
        raise PortProbeError("netstat returned empty output")
    found: dict[int, set[int]] = {}
    for line in stdout.splitlines():
        parsed = _parse_win_row(line.split(), port_set)
        if parsed is not None:
            found.setdefault(parsed[0], set()).add(parsed[1])
    return {port: sorted(pids) for port, pids in sorted(found.items())}


def parse_proc_net_tcp(text: str, port_set: set[int]) -> dict[int, list[int]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise PortProbeError("empty /proc/net/tcp table")
    head = lines[0].lower()
    if "local_address" not in head or "st" not in head.split():
        raise PortProbeError("invalid /proc/net/tcp header")
    found: dict[int, list[int]] = {}
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 4 and parts[3].upper() == "0A" and ":" in parts[1]:
            try:
                port = int(parts[1].rsplit(":", 1)[1], 16)
            except ValueError:
                continue
            if port in port_set:
                found[port] = []
    return {p: [] for p in sorted(found)}


def _extract_port(addr: str, dot_port: bool) -> int | None:
    if dot_port:
        if "." not in addr:
            return None
        host, tail = addr.rsplit(".", 1)
        if not tail.isdigit() or not (addr.startswith("*.") or ":" in host or host.count(".") == 3):
            return None
    else:
        if ":" not in addr:
            return None
        tail = addr.rsplit(":", 1)[1]
        if not tail.isdigit():
            return None
    port = int(tail)
    return port if 1 <= port <= 65535 else None


def parse_posix_netstat(stdout: str, port_set: set[int], dot_port: bool) -> dict[int, list[int]]:
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not any(("local address" in ln.lower() or "proto" in ln.lower()) for ln in lines[:3]):
        raise PortProbeError("unrecognized netstat output")
    found: dict[int, list[int]] = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 6 and parts[0].lower().startswith("tcp") and parts[-1].upper() in ("LISTEN", "LISTENING"):
            port = _extract_port(parts[3], dot_port)
            if port is not None and port in port_set:
                found[port] = []
    return {p: [] for p in sorted(found)}


def parse_ss_ltn(stdout: str, port_set: set[int]) -> dict[int, list[int]]:
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not lines or "local address" not in lines[0].lower():
        raise PortProbeError("unrecognized ss output")
    found: dict[int, list[int]] = {}
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 4 and parts[0].upper() == "LISTEN":
            port = _extract_port(parts[3], dot_port=False)
            if port is not None and port in port_set:
                found[port] = []
    return {p: [] for p in sorted(found)}


def _run_probe_cmd(cmd: list[str], timeout: float = 5.0) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except PermissionError as exc:
        raise ProbePermissionError(f"{cmd[0]} permission denied: {exc}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PortProbeError(f"{cmd[0]} failed: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        low = detail.lower()
        cls = ProbePermissionError if any(m in low for m in PERM_MARKERS) else PortProbeError
        raise cls(f"{cmd[0]} exited {proc.returncode}: {detail}" if detail else f"{cmd[0]} exited {proc.returncode}")
    return proc.stdout


def _default_connect(family: int, addr: str, port: int) -> int:
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.15)
        return sock.connect_ex((addr, port))


def _probe_one_socket(family: int, addr: str, port: int, connect_fn) -> str:
    try:
        rc = connect_fn(family, addr, port)
    except PermissionError as exc:
        raise ProbePermissionError(f"socket probe permission denied: {exc}") from exc
    except OSError as exc:
        if exc.errno in PERM_ERRNOS:
            raise ProbePermissionError(f"socket probe permission denied: {exc}") from exc
        if family == socket.AF_INET6 and exc.errno in IPV6_SKIP_ERRNOS:
            return "skip"
        raise PortProbeError(f"socket probe failed on {addr}:{port}: {exc}") from exc
    if rc == 0:
        return "open"
    if rc == errno.ECONNREFUSED:
        return "closed"
    if family == socket.AF_INET6 and rc in IPV6_SKIP_ERRNOS:
        return "skip"
    if rc in PERM_ERRNOS:
        raise ProbePermissionError(f"socket probe permission denied on {addr}:{port} (errno={rc})")
    raise PortProbeError(f"socket probe failed on {addr}:{port} (errno={rc})")


def _probe_posix_socket(ports: list[int], connect_fn=None, check_ipv6: bool | None = None) -> dict[int, list[int]]:
    conn = connect_fn or _default_connect
    use_v6 = socket.has_ipv6 if check_ipv6 is None else check_ipv6
    found: dict[int, list[int]] = {}
    for port in ports:
        if _probe_one_socket(socket.AF_INET, "127.0.0.1", port, conn) == "open":
            found[port] = []
        elif use_v6 and _probe_one_socket(socket.AF_INET6, "::1", port, conn) == "open":
            found[port] = []
    return found


def _read_proc_file(path: pathlib.Path, required: bool) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError as exc:
        if required:
            raise PortProbeError(f"{path} missing") from exc
        return None
    except PermissionError as exc:
        raise ProbePermissionError(f"{path} permission denied: {exc}") from exc
    except OSError as exc:
        raise PortProbeError(f"{path} unreadable: {exc}") from exc


def _probe_proc_net(port_set: set[int], proc_dir: pathlib.Path | None = None) -> dict[int, list[int]]:
    root = proc_dir or pathlib.Path("/proc/net")
    txt4 = _read_proc_file(root / "tcp", required=True)
    merged = parse_proc_net_tcp(txt4 or "", port_set)
    txt6 = _read_proc_file(root / "tcp6", required=False)
    if txt6 is not None:
        merged.update(parse_proc_net_tcp(txt6, port_set))
    return {p: [] for p in sorted(merged)}


def _probe_posix_fallback(
    port_set: set[int], primary_err: str, proc_dir: pathlib.Path | None = None,
    platform_name: str | None = None, cmd_runner=None,
) -> dict:
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    runner = cmd_runner or _run_probe_cmd
    netstat_cmd, dot_port = (["netstat", "-ltn"], False) if plat.startswith("linux") else (["netstat", "-an", "-p", "tcp"], True)
    steps = [
        ("proc_net_tcp", lambda: _probe_proc_net(port_set, proc_dir)),
        ("netstat", lambda: parse_posix_netstat(runner(netstat_cmd), port_set, dot_port)),
    ]
    if plat.startswith("linux"):
        steps.append(("ss", lambda: parse_ss_ltn(runner(["ss", "-ltn"]), port_set)))
    reasons: list[str] = []
    for method, fn in steps:
        try:
            return {"probe_status": "fallback", "probe_method": method, "probe_note": f"{primary_err}; used {method}", "listening": fn()}
        except (PortProbeError, OSError) as exc:
            reasons.append(f"{method}: {exc}")
    raise ProbePermissionError(f"{primary_err}; fallback tables unavailable ({'; '.join(reasons)})")


def _probe_posix_detailed(
    ports: list[int], *, connect_fn=None, check_ipv6: bool | None = None,
    proc_dir: pathlib.Path | None = None, platform_name: str | None = None, cmd_runner=None,
) -> dict:
    try:
        found = _probe_posix_socket(ports, connect_fn=connect_fn, check_ipv6=check_ipv6)
        return {"probe_status": "ok", "probe_method": "socket", "listening": found}
    except ProbePermissionError as exc:
        return _probe_posix_fallback(set(ports), str(exc), proc_dir=proc_dir, platform_name=platform_name, cmd_runner=cmd_runner)


def _probe_windows_detailed(port_set: set[int], cmd_runner=None) -> dict:
    out = (cmd_runner or _run_probe_cmd)(["netstat", "-ano", "-p", "TCP"])
    return {"probe_status": "ok", "probe_method": "netstat", "listening": parse_windows_netstat(out, port_set)}


def probe_ports_detailed(spec: str = DEFAULT_PORTS_SPEC) -> dict:
    """Return structured port probe outcome including status, method, and listening map."""
    if is_none_ports(spec):
        return {"probe_status": "disabled", "probe_method": "none", "listening": {}}
    ports = parse_ports(spec)
    return _probe_windows_detailed(set(ports)) if os.name == "nt" else _probe_posix_detailed(ports)


def probe_ports(spec: str = DEFAULT_PORTS_SPEC) -> dict[int, list[int]]:
    """Return {port: [pids...]} for active listeners within `spec`."""
    return probe_ports_detailed(spec)["listening"]
