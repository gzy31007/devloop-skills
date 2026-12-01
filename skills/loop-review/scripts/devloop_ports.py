#!/usr/bin/env python3
"""Port specification parsing and hierarchical config resolution for devloop. Stdlib only."""

from __future__ import annotations

import contextlib
import errno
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


def lock_file() -> pathlib.Path:
    override = os.environ.get(LOCK_FILE_ENV)
    return pathlib.Path(override).expanduser() if override else DEFAULT_LOCK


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
def acquire_lock(wait_sec: float):
    if os.environ.get(LOCK_ENV) == "1":
        yield
        return
    path = lock_file()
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
