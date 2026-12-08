#!/usr/bin/env python3
"""Port specification parsing and hierarchical config resolution for devloop. Stdlib only."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import pathlib
import tempfile
import time

DEFAULT_PORTS_SPEC = "18700-18799"
LOCK_ENV = "OMB_REAPER_LOCK_HELD"
LOCK_FILE_ENV = "OMB_REAPER_LOCK_FILE"
DEFAULT_LOCK = pathlib.Path(tempfile.gettempdir()) / "devloop-reaper.lock"


class LockPermissionError(OSError):
    """Lock creation or acquisition was denied by OS/sandbox permissions."""


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _normalized_ports_key(ports_spec: str) -> str:
    eff = str(ports_spec or "").strip() or DEFAULT_PORTS_SPEC
    return ",".join(str(p) for p in parse_ports(eff))


def lock_file(
    cwd: pathlib.Path | str | None = None,
    ports_spec: str = "",
    platform_name: str | None = None,
) -> pathlib.Path:
    """Resolve reaper lock path: env override > legacy default (no args) > cwd/ports scoped lock.

    On Windows with active port cleanup, locks scope by normalized port set (custom ranges across
    concurrent repos should be non-overlapping). On POSIX or '--ports none', locks scope by cwd.
    """
    override = os.environ.get(LOCK_FILE_ENV)
    if override:
        return pathlib.Path(override).expanduser()
    raw_ports = str(ports_spec or "").strip()
    if cwd is None and not raw_ports:
        return DEFAULT_LOCK
    eff_os = platform_name if platform_name is not None else os.name
    base_dir = pathlib.Path(tempfile.gettempdir())
    if is_none_ports(raw_ports) or eff_os != "nt":
        norm_cwd = os.path.normcase(str(pathlib.Path(cwd or ".").expanduser().resolve()))
        return base_dir / f"devloop-reaper-cwd-{_short_hash(norm_cwd)}.lock"
    return base_dir / f"devloop-reaper-ports-{_short_hash(_normalized_ports_key(raw_ports))}.lock"


def _unlock(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _lock(handle, wait_sec: float, path: pathlib.Path) -> None:
    retry_errnos = (errno.EACCES, getattr(errno, "EDEADLK", errno.EACCES)) if os.name == "nt" else (errno.EWOULDBLOCK, errno.EAGAIN)
    deadline = time.monotonic() + max(5.0, float(wait_sec))
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno not in retry_errnos:
                raise LockPermissionError(f"cannot lock {path}: {exc}") from exc
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out waiting for {path}")
            time.sleep(0.1)


@contextlib.contextmanager
def acquire_lock(wait_sec: float, cwd: pathlib.Path | str | None = None, ports_spec: str = ""):
    if os.environ.get(LOCK_ENV) == "1":
        yield
        return
    path = lock_file(cwd=cwd, ports_spec=ports_spec)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+b")
    except (PermissionError, IsADirectoryError) as exc:
        raise LockPermissionError(f"cannot open lock {path}: {exc}") from exc
    except OSError as exc:
        if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
            raise LockPermissionError(f"cannot open lock {path}: {exc}") from exc
        raise
    try:
        _lock(handle, wait_sec, path)
        yield
    finally:
        _unlock(handle)
        handle.close()


def is_none_ports(spec: str | None) -> bool:
    """Return True when port specification explicitly disables port probing/cleanup."""
    return str(spec or "").strip().lower() == "none"


def parse_ports(spec: str) -> list[int]:
    """Parse '18700-18799' or '18750,18760-18762' into sorted ints."""
    ports: set[int] = set()
    for token in (part.strip() for part in str(spec).split(",")):
        if not token:
            continue
        if "-" in token:
            start, end = (int(x) for x in token.split("-", 1))
            if not (1 <= start <= end <= 65535):
                raise ValueError(f"invalid port range: {token}")
            ports.update(range(start, end + 1))
        else:
            port = int(token)
            if not (1 <= port <= 65535):
                raise ValueError(f"invalid port: {token}")
            ports.add(port)
    if not ports:
        raise ValueError(f"empty port spec: {spec!r}")
    return sorted(ports)


def _read_config_ports(directory: pathlib.Path | str | None) -> str:
    if not directory:
        return ""
    try:
        base = pathlib.Path(directory).expanduser().resolve()
        if not base.is_dir():
            return ""
        cfg = base / ".loop" / "config.json"
        if cfg.is_symlink() or not cfg.is_file():
            return ""
        loaded = json.loads(cfg.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if not isinstance(loaded, dict):
        return ""
    val = loaded.get("ports")
    return val.strip() if isinstance(val, str) and val.strip() else ""


def _normalize_resolved(raw: str, source: str) -> tuple[str, str]:
    return ("none", source) if is_none_ports(raw) else (raw, source)


def resolve_ports(
    cwd: pathlib.Path | str = ".",
    cli_ports: str = "",
    fallback_cwd: pathlib.Path | str | None = None,
) -> tuple[str, str]:
    """Resolve port spec by precedence: CLI > cwd .loop/config.json > fallback_cwd > default."""
    raw_cli = (cli_ports or "").strip()
    if raw_cli:
        return _normalize_resolved(raw_cli, "cli")
    cwd_val = _read_config_ports(cwd or ".")
    if cwd_val:
        return _normalize_resolved(cwd_val, "config")
    if fallback_cwd:
        try:
            same = os.path.normcase(str(pathlib.Path(fallback_cwd).expanduser().resolve())) == os.path.normcase(
                str(pathlib.Path(cwd or ".").expanduser().resolve())
            )
        except OSError:
            same = False
        if not same:
            fb_val = _read_config_ports(fallback_cwd)
            if fb_val:
                return _normalize_resolved(fb_val, "state_config")
    return DEFAULT_PORTS_SPEC, "default"
