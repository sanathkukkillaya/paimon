"""PC control (Phase 3): open apps, system status, screenshots.

Merged from the Antigravity (rich app aliases, safe launching, Pillow screenshots)
and Claude (allowlist safety) lineages. Safe by default: PAIMON may only open
applications on the allowlist (config.ALLOWED_APPS); shell metacharacters are
always rejected; no shell is ever invoked.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import webbrowser
from datetime import datetime

from core import config
from tools import register

# ---------------- Windows 11 application alias map (Antigravity) ----------------
APP_ALIASES = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "task manager": "taskmgr.exe",
    "taskmgr": "taskmgr.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "control panel": "control.exe",
    "snipping tool": "snippingtool.exe",
    "snip": "snippingtool.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "browser": "msedge.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "firefox": "firefox.exe",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "code": "code",
    "word": "winword.exe",
    "excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "outlook": "olk.exe",
    "spotify": "spotify.exe",
    "discord": "discord.exe",
}

_UNSAFE_CHARS_RE = re.compile(r"[&|;><$\r\n`]")

SCREENSHOTS_DIR = config.SCREENSHOTS_DIR


def _allowed_targets() -> dict[str, str]:
    """name -> launch target. Built-in aliases merged with .env allowlist."""
    allowed = dict(APP_ALIASES)
    # Also allow plain alias keys as targets (e.g. notepad=notepad.exe entries).
    if config.ALLOWED_APPS_UNRESTRICTED:
        return allowed
    allowed.update(config.ALLOWED_APPS)
    return allowed


def _is_allowed(key: str) -> bool:
    if config.ALLOWED_APPS_UNRESTRICTED:
        return True
    if config.ALLOWED_APPS:
        # Explicit .env allowlist replaces built-ins (Claude semantics).
        return key in config.ALLOWED_APPS
    return key in APP_ALIASES


# ---------------- system status (Antigravity) ----------------
def _format_uptime(boot_timestamp: float) -> str:
    elapsed = datetime.now() - datetime.fromtimestamp(boot_timestamp)
    total_seconds = int(elapsed.total_seconds())
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def get_system_status() -> str:
    """Windows system status: OS, CPU, RAM, disks, uptime, battery."""
    try:
        import psutil

        cpu_percent = psutil.cpu_percent(interval=0.5)
        logical_cores = psutil.cpu_count(logical=True)
        physical_cores = psutil.cpu_count(logical=False)

        mem = psutil.virtual_memory()
        mem_used_gb = mem.used / (1024 ** 3)
        mem_total_gb = mem.total / (1024 ** 3)

        disk_lines = []
        seen_mounts = set()
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts.lower() or not part.fstype:
                continue
            if part.mountpoint in seen_mounts:
                continue
            seen_mounts.add(part.mountpoint)
            try:
                usage = psutil.disk_usage(part.mountpoint)
                free_gb = usage.free / (1024 ** 3)
                total_gb = usage.total / (1024 ** 3)
                disk_lines.append(
                    f"  - {part.mountpoint} {usage.percent}% used "
                    f"({free_gb:.1f} GB free / {total_gb:.1f} GB total)"
                )
            except (PermissionError, OSError):
                continue

        lines = [
            f"System: {platform.system()} {platform.release()} ({platform.node()})",
            f"Uptime: {_format_uptime(psutil.boot_time())}",
            f"CPU: {cpu_percent}% ({physical_cores} physical / {logical_cores} logical cores)",
            f"Memory: {mem.percent}% used ({mem_used_gb:.1f} GB / {mem_total_gb:.1f} GB)",
            "Disks:",
            *(disk_lines or ["  - No accessible fixed drives found"]),
        ]

        battery = psutil.sensors_battery()
        if battery is not None:
            plug_state = "Plugged in" if battery.power_plugged else "On battery"
            lines.append(f"Battery: {battery.percent:.0f}% ({plug_state})")

        return "\n".join(lines)
    except ImportError:
        return "psutil not installed. Run: pip install psutil"
    except Exception as e:  # noqa: BLE001
        return f"Error retrieving system status: {e}"


# ---------------- screenshots (Antigravity, Pillow) ----------------
def take_screenshot(filename: str | None = None) -> str:
    """Capture the desktop to data/screenshots/ as PNG. Safe basename only."""
    try:
        from PIL import ImageGrab
    except ImportError:
        return "Screenshot unavailable. Run: pip install pillow"
    try:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

        if filename and str(filename).strip():
            clean_name = re.sub(r"[^\w.\-]", "_", os.path.basename(str(filename).strip()))
            if not clean_name.lower().endswith(".png"):
                clean_name += ".png"
        else:
            clean_name = f"screenshot_{datetime.now():%Y%m%d_%H%M%S}.png"

        output_path = SCREENSHOTS_DIR / clean_name

        try:
            image = ImageGrab.grab(all_screens=True)
        except TypeError:
            image = ImageGrab.grab()

        image.save(str(output_path), format="PNG")
        width, height = image.size
        return f"Screenshot saved to {output_path} ({width}x{height})."
    except Exception as e:  # noqa: BLE001
        return f"Error capturing screenshot: {e}"


# ---------------- open apps (Antigravity + Claude safety) ----------------
def open_application(app_name: str) -> str:
    """Launch a Windows application or URL safely; never invokes a shell."""
    name = str(app_name or "").strip()
    if not name:
        return "Error: No application name provided."
    if _UNSAFE_CHARS_RE.search(name):
        return "Error: Application name contains invalid characters."

    # Web URLs -> default browser.
    if name.lower().startswith(("http://", "https://")):
        try:
            webbrowser.open(name)
            return f"Opened URL in default browser: {name}"
        except Exception as e:  # noqa: BLE001
            return f"Error opening URL '{name}': {e}"

    key = name.lower()
    if not _is_allowed(key):
        allowed = sorted(config.ALLOWED_APPS or APP_ALIASES)
        return f"'{name}' is not allowed. Allowed: {', '.join(allowed[:40])}."

    target = _allowed_targets().get(key, name)

    # Windows URI protocols (e.g. ms-settings:)
    if target.lower().startswith("ms-") and ":" in target:
        try:
            os.startfile(target)  # type: ignore[attr-defined]
            return f"Launched '{name}' ({target})."
        except OSError as e:
            return f"Error launching '{name}': {e}"

    # PATH lookup first (with fallback from Windows Terminal to PowerShell)
    resolved = shutil.which(target)
    if not resolved and target == "wt.exe":
        target = "powershell.exe"
        resolved = shutil.which(target)

    if resolved:
        try:
            creation_flags = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            subprocess.Popen(  # noqa: S603 - no shell, resolved executable
                [resolved],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
            return f"Launched '{name}' ({os.path.basename(resolved)})."
        except OSError as e:
            return f"Error launching '{name}': {e}"

    # Fallback: Windows ShellExecute (resolves App Paths registry entries)
    try:
        os.startfile(target)  # type: ignore[attr-defined]
        return f"Launched '{name}' ({target})."
    except (OSError, AttributeError) as e:
        return f"Error: Could not find or launch application '{name}' ({e})."


def open_app(name: str) -> str:
    """Claude-style short name; same allowlisted launching as open_application."""
    return open_application(name)


# ---------------- tool registration ----------------
register("open_app", f"Open an application. Allowed names: {', '.join(sorted(APP_ALIASES))}.", "name: str")(open_app)
register("open_application", "Open a Windows application or http(s) URL safely.", "app_name: str")(open_application)
register("take_screenshot", "Take a screenshot of the screen and save it to disk.", "filename: optional str")(take_screenshot)
register("get_system_status", "Get CPU, RAM, disk, uptime and battery status of this PC.")(get_system_status)
register("system_status", "Get CPU, RAM and free disk space of this PC.")(get_system_status)


if __name__ == "__main__":
    print("--- System Status ---")
    print(get_system_status())
