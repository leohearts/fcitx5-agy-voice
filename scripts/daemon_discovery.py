#!/usr/bin/env python3
"""Cross-platform auto-discovery for the local Antigravity language_server daemon."""

import ctypes
import json
import os
import socket
import sys
from pathlib import Path

DAEMON_DIR = Path.home() / ".gemini" / "antigravity" / "daemon"
CONFIG_DIR = Path.home() / ".config" / "fcitx5-agy-voice"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        try:
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if not handle:
                return False
            try:
                return k32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _tcp_reachable(host: str, port: int, timeout: float = 0.25) -> bool:
    if port <= 0 or port > 65535:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _load_session_env() -> dict[str, str]:
    cfg: dict[str, str] = {}
    env_file = CONFIG_DIR / "session.env"
    if env_file.is_file():
        try:
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "LANGUAGE_CODES"):
        if k not in cfg and os.environ.get(k):
            cfg[k] = os.environ[k]
    return cfg


def discover_antigravity_daemon() -> tuple[str, str, str]:
    """Return (address 'host:port', csrf_token, safe_source_description).

    Never includes the token in safe_source_description.
    """
    # 1. Preferred: live daemon metadata written automatically by Antigravity on every launch.
    if DAEMON_DIR.is_dir():
        candidates = sorted(
            DAEMON_DIR.glob("*.json"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        for path in candidates:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            pid = int(data.get("pid") or 0)
            http_port = int(data.get("httpPort") or 0)
            token = str(data.get("csrfToken") or "").strip()
            version = str(data.get("lsVersion") or "unknown")
            if not token or http_port <= 0:
                continue
            if pid > 0 and not _pid_alive(pid):
                continue
            if not _tcp_reachable("127.0.0.1", http_port):
                continue
            return (
                f"127.0.0.1:{http_port}",
                token,
                f"daemon/{path.name} (pid={pid}, v={version})",
            )

    # 2. Fallback: explicit session.env or process environment variables.
    env_cfg = _load_session_env()
    addr = env_cfg.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = env_cfg.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if addr and token and ":" in addr:
        host, port_s = addr.rsplit(":", 1)
        try:
            if _tcp_reachable(host, int(port_s)):
                return addr, token, "session.env/env"
        except ValueError:
            pass

    return "", "", "none"


def load_gemini_api_key(settings: dict) -> str:
    """Resolve optional Gemini Cloud API key from env, key file, or settings (never logged)."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    key_file = CONFIG_DIR / "gemini_api_key"
    if key_file.is_file():
        try:
            for line in key_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    return line
        except OSError:
            pass
    return str(settings.get("gemini_api_key", "") or "").strip()


if __name__ == "__main__":
    addr, tok, src = discover_antigravity_daemon()
    print(json.dumps({"address": addr, "has_token": bool(tok), "source": src}, indent=2))
