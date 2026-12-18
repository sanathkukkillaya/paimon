"""Safe Windows Task Scheduler & optional autostart helper for PAIMON.

Safety invariants:
- Never auto-modifies Windows startup or Task Scheduler on import or normal run;
  requires explicit user CLI invocation / confirmation.
- Zero shell invocation (`shell=False`, list args only to `schtasks.exe`).
- Strictly rejects shell metacharacters and restricts scheduled commands to
  known PAIMON entry points (`paimon.pyw`, `pwa_server.py`, `celestia.reminders`).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

_REALM_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SUFFIX_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_UNSAFE_CHARS_RE = re.compile(r'[&|;><$\r\n`"]')
_VALID_TARGETS = ("tray", "pwa")


def _default_runner(args: list[str]) -> subprocess.CompletedProcess:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "check": False,
        "timeout": 15,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(args, **kwargs)  # noqa: S603 - explicit list args, no shell


def validate_realm_name(realm: str) -> str:
    clean = str(realm or "").strip().lower()
    if not _REALM_RE.fullmatch(clean):
        raise ValueError("realm name must be alphanumeric with optional '-' or '_'")
    return clean


def validate_task_suffix(suffix: str) -> str:
    clean = str(suffix or "").strip()
    if not _SUFFIX_RE.fullmatch(clean):
        raise ValueError("task suffix must be 1-48 alphanumeric, '-', or '_' characters")
    return clean


def _reject_unsafe(value: str, label: str) -> str:
    text = str(value or "")
    if _UNSAFE_CHARS_RE.search(text):
        raise ValueError(f"{label} contains unsafe characters")
    return text


def build_task_name(realm: str, suffix: str) -> str:
    clean_realm = validate_realm_name(realm)
    clean_suffix = validate_task_suffix(suffix)
    return f"Paimon-{clean_realm}-{clean_suffix}"


def build_autostart_task_name(realm: str = "personal", target: str = "tray") -> str:
    clean_target = str(target or "").strip().lower()
    if clean_target not in _VALID_TARGETS:
        raise ValueError("autostart target must be 'tray' or 'pwa'")
    return build_task_name(realm, f"autostart-{clean_target}")


def resolve_python_executable(root: Path, *, windowless: bool = False) -> Path:
    root = Path(root).resolve()
    exe_name = "pythonw.exe" if windowless else "python.exe"
    candidates = [
        root / "venv" / "Scripts" / exe_name,
        Path(sys.executable).resolve().parent / exe_name,
        Path(sys.executable).resolve(),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable).resolve()


def _quote_windows_arg(value: str) -> str:
    _reject_unsafe(value, "command argument")
    if " " in value or "\t" in value:
        return f'"{value}"'
    return value


def format_task_command(command_args: list[str]) -> str:
    if not command_args:
        raise ValueError("command_args cannot be empty")
    return " ".join(_quote_windows_arg(str(part)) for part in command_args)


def build_autostart_command(root: Path, *, target: str = "tray", realm: str = "personal") -> list[str]:
    root = Path(root).resolve()
    clean_realm = validate_realm_name(realm)
    clean_target = str(target or "").strip().lower()
    if clean_target == "tray":
        script = root / "paimon.pyw"
        if not script.is_file():
            raise ValueError(f"paimon.pyw not found at {script}")
        py = resolve_python_executable(root, windowless=True)
        return [str(py), str(script)]
    if clean_target == "pwa":
        script = root / "pwa_server.py"
        if not script.is_file():
            raise ValueError(f"pwa_server.py not found at {script}")
        py = resolve_python_executable(root, windowless=False)
        return [str(py), str(script), "--realm", clean_realm]
    raise ValueError("autostart target must be 'tray' or 'pwa'")


def build_reminder_runner_command(root: Path, *, data_dir: Path) -> list[str]:
    root = Path(root).resolve()
    py = resolve_python_executable(root, windowless=True)
    return [str(py), "-m", "celestia.reminders", "--data-dir", str(Path(data_dir).resolve()), "--run-due"]


def build_schtasks_create_args(
    task_name: str,
    command_args: list[str],
    *,
    schedule: str = "ONLOGON",
    modifier: int | None = None,
    start_time: str | None = None,
) -> list[str]:
    clean_name = _reject_unsafe(task_name, "task_name").strip()
    if not re.fullmatch(r"Paimon-[A-Za-z0-9_-]{1,80}", clean_name):
        raise ValueError("task_name must start with 'Paimon-' and contain only safe identifier characters")
    clean_schedule = str(schedule or "").strip().upper()
    if clean_schedule not in {"ONLOGON", "MINUTE", "HOURLY", "DAILY", "WEEKLY", "ONCE"}:
        raise ValueError(f"unsupported schedule: {clean_schedule}")
    tr_cmd = format_task_command(command_args)
    if len(tr_cmd) > 260:
        raise ValueError("schtasks /TR command exceeds Windows 261-character limit")

    args = [
        "schtasks.exe",
        "/Create",
        "/TN",
        clean_name,
        "/TR",
        tr_cmd,
        "/SC",
        clean_schedule,
        "/F",
    ]
    if modifier is not None:
        mod = int(modifier)
        if mod < 1 or mod > 1439:
            raise ValueError("modifier must be between 1 and 1439")
        args.extend(["/MO", str(mod)])
    if start_time is not None:
        clean_time = str(start_time).strip()
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clean_time):
            raise ValueError("start_time must use 24h HH:MM format")
        args.extend(["/ST", clean_time])
    return args


def _ensure_windows_or_mocked(runner: Callable[[list[str]], subprocess.CompletedProcess] | None) -> Callable[[list[str]], subprocess.CompletedProcess]:
    if runner is not None:
        return runner
    if os.name != "nt":
        raise RuntimeError("Windows Task Scheduler is only available on Windows.")
    return _default_runner


def install_autostart(
    root: str | Path,
    *,
    target: str = "tray",
    realm: str = "personal",
    runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[bool, str]:
    try:
        run = _ensure_windows_or_mocked(runner)
        root_path = Path(root).resolve()
        task_name = build_autostart_task_name(realm=realm, target=target)
        cmd_args = build_autostart_command(root_path, target=target, realm=realm)
        schtasks_args = build_schtasks_create_args(task_name, cmd_args, schedule="ONLOGON")
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)

    proc = run(schtasks_args)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, f"Failed to register Windows autostart task '{task_name}': {detail}"
    return True, f"Registered Windows logon autostart task '{task_name}' -> {format_task_command(cmd_args)}"


def uninstall_autostart(
    *,
    target: str = "tray",
    realm: str = "personal",
    runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[bool, str]:
    try:
        run = _ensure_windows_or_mocked(runner)
        task_name = build_autostart_task_name(realm=realm, target=target)
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)

    proc = run(["schtasks.exe", "/Delete", "/TN", task_name, "/F"])
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, f"Could not remove Windows autostart task '{task_name}': {detail}"
    return True, f"Removed Windows autostart task '{task_name}'."


def autostart_status(
    *,
    target: str = "tray",
    realm: str = "personal",
    runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[bool, str]:
    try:
        run = _ensure_windows_or_mocked(runner)
        task_name = build_autostart_task_name(realm=realm, target=target)
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)

    proc = run(["schtasks.exe", "/Query", "/TN", task_name, "/FO", "LIST"])
    if proc.returncode != 0:
        return False, f"Windows autostart task '{task_name}' is not installed."
    return True, f"Windows autostart task '{task_name}' is installed."


def install_reminder_runner_task(
    root: str | Path,
    *,
    realm: str = "personal",
    data_dir: str | Path,
    interval_minutes: int = 5,
    runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[bool, str]:
    try:
        run = _ensure_windows_or_mocked(runner)
        root_path = Path(root).resolve()
        task_name = build_task_name(realm, "reminder-runner")
        cmd_args = build_reminder_runner_command(root_path, data_dir=Path(data_dir))
        schtasks_args = build_schtasks_create_args(
            task_name,
            cmd_args,
            schedule="MINUTE",
            modifier=int(interval_minutes),
        )
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)

    proc = run(schtasks_args)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, f"Failed to register reminder runner task '{task_name}': {detail}"
    return True, f"Registered scheduled reminder runner '{task_name}' every {int(interval_minutes)} minute(s)."


def uninstall_reminder_runner_task(
    *,
    realm: str = "personal",
    runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[bool, str]:
    try:
        run = _ensure_windows_or_mocked(runner)
        task_name = build_task_name(realm, "reminder-runner")
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)

    proc = run(["schtasks.exe", "/Delete", "/TN", task_name, "/F"])
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, f"Could not remove reminder runner task '{task_name}': {detail}"
    return True, f"Removed scheduled reminder runner task '{task_name}'."
