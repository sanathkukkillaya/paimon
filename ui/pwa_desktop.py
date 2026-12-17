"""Desktop tray bridge to the same PWA and CLI-backed realm worker."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path

from dotenv import dotenv_values


class PwaDesktopWindow:
    """Tray-compatible facade that opens and submits through the shared PWA."""

    def __init__(self, on_quit=None, realm: str = "personal"):
        self.root = Path(__file__).resolve().parent.parent
        self.realm = realm
        self.env_file = self.root / f".env.{realm}"
        settings = dotenv_values(self.env_file)
        self.token = str(settings.get("PAIMON_API_TOKEN") or "").strip()
        self.port = int(settings.get("PAIMON_API_PORT") or 8765)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.on_quit = on_quit
        self._server: subprocess.Popen | None = None
        self._closed = threading.Event()
        self._lock = threading.Lock()

    def _authorized_request(self, path: str, method: str = "GET", body: dict | None = None):
        headers = {"Authorization": f"Bearer {self.token}"}
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=payload, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=600) as response:
            return json.loads(response.read().decode("utf-8"))

    def _server_ready(self) -> bool:
        if not self.token:
            return False
        try:
            data = self._authorized_request("/api/realm")
            return data.get("realm") == self.realm
        except (OSError, ValueError, urllib.error.URLError):
            return False

    def _ensure_server(self) -> None:
        if not self.token:
            raise RuntimeError(f"Set PAIMON_API_TOKEN in {self.env_file} to use the shared PWA chat.")
        if not self.env_file.is_file():
            raise RuntimeError(f"Create {self.env_file} and enable the PWA realm first.")
        if self._server_ready():
            return

        script = self.root / "pwa_server.py"
        if not script.is_file():
            raise RuntimeError(f"PWA server entry point is missing: {script}")
        venv_python = self.root / "venv" / "Scripts" / "python.exe"
        python_exe = str(venv_python) if venv_python.is_file() else sys.executable
        log_path = self.root / "data" / "realms" / self.realm / "pwa-server.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_file:
            kwargs = {"cwd": str(self.root), "stdin": subprocess.DEVNULL, "stdout": log_file,
                      "stderr": subprocess.STDOUT, "close_fds": True}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._server = subprocess.Popen(
                [python_exe, str(script), "--realm", self.realm], **kwargs
            )

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self._server_ready():
                return
            if self._server is not None and self._server.poll() is not None:
                break
            time.sleep(0.2)
        raise RuntimeError(
            f"Could not start the {self.realm} PWA server. Check {log_path} and ensure port {self.port} is free."
        )

    def show(self) -> None:
        try:
            self._ensure_server()
            self._open_app_window()
        except Exception as exc:  # noqa: BLE001 - shown as a desktop error, not lost in pythonw
            self._show_error(str(exc))

    def _open_app_window(self) -> None:
        if os.name == "nt":
            candidates = [
                shutil.which("msedge.exe"),
                str(Path(os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(os.getenv("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(os.getenv("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe"),
            ]
            edge = next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)
            if edge:
                kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                          "stderr": subprocess.DEVNULL, "close_fds": True}
                if os.name == "nt":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.Popen([edge, f"--app={self.base_url}/"], **kwargs)
                return
        webbrowser.open_new(self.base_url + "/")

    def submit_task(self, prompt: str) -> dict:
        self._ensure_server()
        return self._authorized_request("/api/tasks", "POST", {
            "task_id": uuid.uuid4().hex,
            "prompt": str(prompt).strip(),
            "realm": self.realm,
        }).get("task", {})

    @staticmethod
    def _show_error(message: str) -> None:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, message, "Paimon", 0x10)
        else:
            print(f"Paimon: {message}", file=sys.stderr)

    # Preserve the tray/wake-word callback surface. Chat content and approvals
    # are now rendered by the shared PWA instead of a second Tk conversation UI.
    def post_status(self, _text: str) -> None: pass
    def post_busy(self, _busy: bool) -> None: pass
    def post_user_message(self, _text: str) -> None: pass
    def post_system_message(self, _text: str) -> None: pass
    def post_stream_chunk(self, _chunk: str) -> None: pass
    def post_stream_end(self) -> None: pass
    def refresh_microphones(self) -> None: pass
    def set_active_mic(self, _identifier) -> None: pass

    def post_assistant_message(self, text: str, is_error: bool = False) -> None:
        if is_error:
            self._show_error(text)

    def hide(self) -> None: pass
    def toggle(self) -> None: self.show()

    def close(self) -> None:
        self._closed.set()
        if self._server is not None and self._server.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/PID", str(self._server.pid), "/T", "/F"],
                                   capture_output=True, check=False, timeout=10,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except (OSError, subprocess.TimeoutExpired):
                    self._server.kill()
            else:
                self._server.terminate()

    def request_app_quit(self) -> None:
        if self.on_quit:
            self.on_quit()
        else:
            self.close()

    def run_mainloop(self) -> None:
        self._closed.wait()
