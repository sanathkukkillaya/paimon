"""PAIMON - main entry point.

Personal Autonomous Intelligence for Memory & Operations Network.
Merged best-of-breed from the Antigravity / Claude / Codex / Cursor lineages.

Modes:
    python paimon.py                 console chat (Phase 1), persistent memory
    python paimon.py --voice         push-to-talk voice input + spoken replies
    python paimon.py --service       always-listening 'Hey PAIMON' wake-word service
    python paimon.py --tray          Windows system tray + optional popup chat
    python paimon.py --chat          tray + popup chat opened immediately
    python paimon.py --tray --listen wake-word listening starts immediately
    python paimon.pyw                windowless tray launcher (see paimon.pyw)

The brain is swapped via .env only (core/llm.py - any OpenAI-compatible API).
"""
from __future__ import annotations

import argparse
import os
import queue
import site
import struct
import subprocess
import sys
import threading
import time

# Allow `python paimon.pyw` / `pythonw.exe` to find venv site-packages.
for _site_dir in os.environ.get("PAIMON_VENV_SITES", "").split(os.pathsep):
    if _site_dir and os.path.isdir(_site_dir):
        site.addsitedir(_site_dir)

from core import config
from core.llm import LLMManager
from core.memory import Memory
from core.orchestrator import Orchestrator
from core.workflows import is_daily_briefing_request as _is_daily_briefing_request, run_daily_briefing
from core.tts import TTS
from core.voice import VoiceInput, speak as voice_speak
from core.wakeword import WakeWordService

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
UI_LOG_PATH = os.path.join(PROJECT_ROOT, "data", "paimon_ui.log")

HISTORY_LIMIT = config.HISTORY_MESSAGES


def _ensure_windowless_streams() -> None:
    """Redirect None stdout/stderr (under pythonw.exe) to data/paimon_ui.log."""
    if sys.stdout is None or sys.stderr is None:
        os.makedirs(os.path.dirname(UI_LOG_PATH), exist_ok=True)
        log_fh = open(UI_LOG_PATH, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh


def _is_windows_gui_exe(path: str) -> bool:
    """True if the Windows PE executable uses subsystem WINDOWS_GUI (2)."""
    try:
        with open(path, "rb") as f:
            header = f.read(4096)
        pe_off = struct.unpack_from("<I", header, 0x3C)[0]
        subsystem = struct.unpack_from("<H", header, pe_off + 24 + 68)[0]
        return subsystem == 2
    except Exception:
        return False


def _resolve_gui_python() -> tuple[str, bool]:
    """Find a true GUI-subsystem pythonw.exe. Returns (executable_path, is_gui_binary)."""
    candidates = [
        os.path.join(os.path.dirname(sys.executable), "pythonw.exe"),
        os.path.join(sys.base_prefix, "pythonw.exe"),
    ]
    for path in candidates:
        if os.path.isfile(path) and _is_windows_gui_exe(path):
            return path, True
    return sys.executable, False


def _launch_detached_ui(tray: bool, chat: bool, listen: bool) -> int:
    """Launch PAIMON UI as a detached background process with no console window."""
    target_exe, is_gui = _resolve_gui_python()

    cmd = [target_exe, os.path.abspath(__file__)]
    if chat:
        cmd.append("--chat")
    elif tray:
        cmd.append("--tray")
    if listen:
        cmd.append("--listen")
    cmd.append("--fg")

    env = os.environ.copy()
    if os.path.normcase(os.path.dirname(target_exe)) != os.path.normcase(os.path.dirname(sys.executable)):
        site_dirs = [p for p in sys.path if "site-packages" in p.lower() and os.path.isdir(p)]
        if site_dirs:
            env["PAIMON_VENV_SITES"] = os.pathsep.join(site_dirs)

    os.makedirs(os.path.dirname(UI_LOG_PATH), exist_ok=True)
    if is_gui:
        creation_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        creation_flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )

    with open(UI_LOG_PATH, "a", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(
            cmd,
            cwd=PROJECT_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            creationflags=creation_flags,
            close_fds=True,
        )
    return proc.pid


def print_banner() -> None:
    banner = f"""
======================================================================
  P.A.I.M.O.N. - System Activated
  (Project {config.PROJECT_NAME}: Personal Autonomous Intelligence for Memory & Operations Network)
======================================================================
    """
    print(banner)
    print("Type your message to begin.")
    print("Commands: /briefing, /voice (speak), /service (wake word), /tray (UI), /tts, /facts, /fact_proposals, /skill_proposals, /reminders, /reset, /help, /exit")
    print("-" * 70)


def print_help() -> None:
    print("\n--- Available Commands ---")
    print("  /voice, /v              - Record voice input (press Enter to stop).")
    print("  /voice auto             - Record voice input (auto-stop on silence).")
    print("  /voice devices          - List available microphone input devices.")
    print("  /voice device <id|name> - Switch active microphone device.")
    print("  /voice test             - Record 1.5s to test active mic signal level.")
    print("  /voice status           - Check microphone and speech-to-text readiness.")
    print("  /service                - Start always-listening 'Hey PAIMON' wake word mode.")
    print("  /tray                   - Launch system tray icon + popup chat UI.")
    print("  /briefing               - Run the daily briefing directly, without waiting on the model.")
    print("  /tts [on|off|status]    - Toggle or check spoken TTS replies in console.")
    print("  /voice-out [on|off]     - Alias for /tts.")
    print("  /facts                  - Show durable facts remembered about you.")
    print("  /fact_proposals         - Show pending model-proposed fact changes.")
    print("  /approve_fact <id>      - Approve a pending fact proposal.")
    print("  /reject_fact <id>       - Reject a pending fact proposal.")
    print("  /forget_fact <text>     - Remove a remembered fact.")
    print("  /skills                 - List loaded Phase-8 skills.")
    print("  /skill_proposals        - Show pending inert candidate skill proposals.")
    print("  /approve_skill <id>     - Approve and install a pending skill proposal.")
    print("  /reject_skill <id>      - Reject a pending skill proposal.")
    print("  /reminders              - List pending realm-local reminders.")
    print("  /reset                  - Clear conversation memory (facts are kept).")
    print("  /exit, /quit            - Terminate the session.")
    print("  /help                   - Display this menu.")
    print("--------------------------\n")


def confirm(action: str) -> bool:
    """Confirmation callback for risky tools."""
    return input(f"  PAIMON wants to {action}. Allow? [y/N] ").strip().lower() == "y"


def print_fact_proposals(memory: Memory) -> None:
    """Print pending fact proposals for direct creator review."""
    proposals = memory.fact_proposals(status="pending")
    if not proposals:
        print("PAIMON: No pending fact proposals.")
        return
    print("Pending fact proposals:")
    for proposal in proposals:
        action = proposal.get("action", "remember")
        text = proposal.get("text", "")
        proposal_id = proposal.get("id", "(missing id)")
        print(f"  [{proposal_id}] {action}: {text}")


def show_tool(name: str, args: dict, result: str) -> None:
    preview = str(result).replace("\n", " ")
    print(f"  [tool] {name}({args}) -> {preview[:140]}")


def is_daily_briefing_request(text: str) -> bool:
    return _is_daily_briefing_request(text)


def run_direct_briefing(memory: Memory, tts: TTS | None = None, speak_replies: bool = False) -> None:
    print("[System: building your daily briefing directly...]")
    try:
        response = run_daily_briefing()
    except Exception as exc:  # noqa: BLE001
        response = f"Error: daily briefing failed: {exc}"

    memory.add("user", "Give me my daily briefing.")
    memory.add("assistant", response)
    print(f"PAIMON: {response}")
    if speak_replies and tts is not None and response and not response.startswith("Error:"):
        tts.speak_async(response)


def run_chat_turn(
    orchestrator: Orchestrator,
    user_input: str,
    tts: TTS | None = None,
    speak_replies: bool = False,
) -> None:
    """Run one turn with live streaming + tool status, print, optionally speak."""
    print("PAIMON...", end="", flush=True)
    result_queue: queue.Queue = queue.Queue(maxsize=1)
    print_lock = threading.Lock()
    cancelled = threading.Event()
    stream_state = {
        "started": False,
        "status": "thinking...",
        "started_at": time.monotonic(),
    }

    def status_callback(status):
        if cancelled.is_set():
            return
        stream_state["status"] = status
        with print_lock:
            if stream_state["started"]:
                print()
                stream_state["started"] = False
            else:
                print("\r" + " " * 60 + "\r", end="", flush=True)
            print(f"[System: {status}]")
            print("PAIMON...", end="", flush=True)

    def stream_callback(chunk):
        if cancelled.is_set():
            return
        stream_state["status"] = "streaming response..."
        with print_lock:
            if not stream_state["started"]:
                print("\r" + " " * 60 + "\r", end="", flush=True)
                print("PAIMON: ", end="", flush=True)
                stream_state["started"] = True
                chunk = chunk.lstrip()
            print(chunk, end="", flush=True)

    def tool_callback(name: str, args: dict, result: str) -> None:
        if cancelled.is_set():
            return
        with print_lock:
            show_tool(name, args, result)

    def worker() -> None:
        try:
            response = orchestrator.respond(
                user_input,
                on_tool=tool_callback,
                confirm=confirm,
                status_callback=status_callback,
                stream_callback=stream_callback,
            )
            result_queue.put(("ok", response))
        except Exception as exc:  # noqa: BLE001
            result_queue.put(("error", f"Error: {exc}"))

    threading.Thread(target=worker, daemon=True).start()

    while True:
        try:
            kind, response = result_queue.get(timeout=5)
            break
        except queue.Empty:
            elapsed = int(time.monotonic() - stream_state["started_at"])
            status = stream_state["status"]
            with print_lock:
                if not stream_state["started"]:
                    print("\r" + " " * 90 + "\r", end="", flush=True)
                    print(f"[System: still working ({elapsed}s) - {status}. Press Ctrl+C to stop waiting.]")
                    print("PAIMON...", end="", flush=True)
        except KeyboardInterrupt:
            cancelled.set()
            print("\n[System: Stopped waiting for this turn. The backend request may finish in the background.]")
            return

    if kind == "error":
        print("\r" + " " * 60 + "\r", end="", flush=True)
        print(f"PAIMON: {response}")
        return

    if stream_state["started"]:
        print()
    else:
        print("\r" + " " * 60 + "\r", end="", flush=True)
        print(f"PAIMON: {response}")

    if speak_replies and tts is not None and response and not response.startswith("Error:"):
        tts.speak_async(response)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="PAIMON Personal AI Assistant")
    parser.add_argument("--service", action="store_true",
                        help="Run in always-listening wake word ('Hey PAIMON') service mode.")
    parser.add_argument("--tray", action="store_true",
                        help="Run in Windows system tray mode with optional popup chat window.")
    parser.add_argument("--chat", action="store_true",
                        help="Launch system tray mode with the popup chat window opened immediately.")
    parser.add_argument("--listen", action="store_true",
                        help="With --tray or --chat, start 'Hey PAIMON' wake word listening immediately.")
    parser.add_argument("--voice", action="store_true",
                        help="Push-to-talk voice input and spoken replies in console mode.")
    parser.add_argument("--fg", "--foreground", action="store_true",
                        help="Keep UI attached to this terminal instead of launching in background.")
    parser.add_argument("--install-autostart", action="store_true",
                        help="Explicitly register Windows logon autostart for paimon.pyw.")
    parser.add_argument("--uninstall-autostart", action="store_true",
                        help="Remove Windows logon autostart for paimon.pyw.")
    parser.add_argument("--autostart-status", action="store_true",
                        help="Check Windows logon autostart status for paimon.pyw.")
    parser.add_argument("--yes", action="store_true",
                        help="Confirm autostart registration/removal without interactive prompt.")
    parser.add_argument("--celestia-worker", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def _reconfigure_utf8() -> None:
    for stream in (sys.stdout, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def main(argv=None) -> int:
    args = parse_args(argv)
    _reconfigure_utf8()

    if args.celestia_worker:
        return _run_celestia_worker()

    if args.install_autostart or args.uninstall_autostart or args.autostart_status:
        from pathlib import Path
        from core.windows_scheduler import autostart_status, install_autostart, uninstall_autostart

        realm_name = "personal"
        if args.autostart_status:
            ok, msg = autostart_status(target="tray", realm=realm_name)
            print(msg)
            return 0 if ok else 1
        if args.uninstall_autostart:
            if not args.yes:
                reply = input("Remove Windows logon autostart task for paimon.pyw? [y/N] ").strip().lower()
                if reply != "y":
                    print("Canceled.")
                    return 0
            ok, msg = uninstall_autostart(target="tray", realm=realm_name)
            print(msg)
            return 0 if ok else 1
        if args.install_autostart:
            if not args.yes:
                reply = input("Register Windows logon autostart task for paimon.pyw? [y/N] ").strip().lower()
                if reply != "y":
                    print("Canceled; Windows startup was not modified.")
                    return 0
            ok, msg = install_autostart(Path(PROJECT_ROOT), target="tray", realm=realm_name)
            print(msg)
            return 0 if ok else 1

    try:
        if args.tray or args.chat:
            running_pythonw = sys.executable.lower().endswith("pythonw.exe")
            if os.name == "nt" and not args.fg and not running_pythonw:
                pid = _launch_detached_ui(tray=args.tray, chat=args.chat, listen=args.listen)
                print(f"PAIMON UI launched in background (PID: {pid}).")
                print(f"Log file: {UI_LOG_PATH}")
                print("You can safely close this terminal. Quit PAIMON from the system tray icon.")
                return 0
            _ensure_windowless_streams()

        # Initialize brain, orchestrator, persistent memory, voice, TTS.
        llm = LLMManager()
        memory = Memory()
        orchestrator = Orchestrator(llm, memory)
        voice = VoiceInput()
        tts = TTS()

        if args.tray or args.chat:
            from ui.tray import PaimonTrayApp

            app = PaimonTrayApp(
                llm=llm,
                orchestrator=orchestrator,
                voice=voice,
                tts=tts,
                start_listening=args.listen,
                start_chat_open=args.chat,
            )
            app.run()
            return 0

        if args.service:
            service = WakeWordService(
                llm=llm, orchestrator=orchestrator, voice=voice, tts=tts,
            )
            service.run()
            return 0

        voice_ready, voice_detail = voice.check_ready()
        _, tts_detail = tts.check_ready()
        speak_replies = args.voice

        print_banner()
        print(f"Connected to backend: {llm.base_url}")
        print(f"Model configured: {llm.model}")
        print(f"Creator: {config.CREATOR_NAME}")
        print(f"Voice input: {'READY' if voice_ready else 'NOT READY'} - {voice_detail}")
        print(f"TTS output: {tts_detail}")
        print(f"Memory: {memory.dir} ({len(memory.messages())} messages, {len(memory.facts())} facts)")
        print("-" * 70)

        if args.voice:
            print("Voice mode on: press Enter on an empty line to talk, Enter again to stop. Typing still works.")

        while True:
            try:
                if args.voice:
                    user_input = input("\nYou (type, or press Enter to talk): ").strip()
                    if not user_input:
                        transcript = voice.listen_and_transcribe(auto_silence=False)
                        if transcript.startswith("Error:"):
                            print(f"PAIMON: {transcript}")
                            continue
                        if not transcript:
                            continue
                        user_input = transcript
                        print(f"You (voice): {user_input}")
                else:
                    user_input = input("\nYou: ").strip()
            except (KeyboardInterrupt, EOFError):
                print("\nPAIMON: Exiting. Powering down systems.")
                break

            if not user_input:
                continue

            # ---- slash commands ----
            if user_input.startswith("/"):
                command = user_input.lower()
                if command in ("/exit", "/quit"):
                    print("PAIMON: Powering down. Keep yourself out of trouble.")
                    break
                if command == "/reset":
                    memory.reset()
                    print("PAIMON: Memory buffer cleared. Facts are kept. Let's pretend that never happened.")
                    continue
                if command in ("/briefing", "/daily", "/daily_briefing"):
                    run_direct_briefing(memory, tts=tts, speak_replies=speak_replies)
                    continue
                if command == "/forget_fact" or command.startswith("/forget_fact "):
                    fact = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not fact:
                        print("PAIMON: Usage: /forget_fact <text of a remembered fact>")
                    elif memory.forget_fact(fact):
                        print(f"PAIMON: Forgotten: {fact}")
                    else:
                        print(f"PAIMON: No such fact remembered: {fact}")
                    continue
                if command == "/fact_proposals":
                    print_fact_proposals(memory)
                    continue
                if command == "/approve_fact" or command.startswith("/approve_fact "):
                    proposal_id = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not proposal_id:
                        print("PAIMON: Usage: /approve_fact <proposal id>")
                    else:
                        _, msg = memory.decide_fact_proposal(proposal_id, approve=True)
                        print(f"PAIMON: {msg}")
                    continue
                if command == "/reject_fact" or command.startswith("/reject_fact "):
                    proposal_id = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not proposal_id:
                        print("PAIMON: Usage: /reject_fact <proposal id>")
                    else:
                        _, msg = memory.decide_fact_proposal(proposal_id, approve=False)
                        print(f"PAIMON: {msg}")
                    continue
                if command == "/facts":
                    facts = memory.facts() or ["(none yet)"]
                    print("PAIMON known facts:")
                    for fact in facts:
                        print(f"  - {fact}")
                    continue
                if command == "/help":
                    print_help()
                    continue
                if command == "/skills":
                    from core import skills as _skills

                    _skills.load_skills(force=True)
                    loaded = _skills.skills()
                    if not loaded:
                        print("PAIMON: No skills loaded. Drop a *.py module in skills/.")
                    else:
                        print(f"PAIMON loaded {len(loaded)} skill(s):")
                        for s in loaded:
                            extra = f" — {s.description}" if s.description else ""
                            tools = f" [tools: {', '.join(s.tools)}]" if s.tools else ""
                            print(f"  - {s.name}{extra}{tools}")
                    continue
                if command == "/skill_proposals":
                    from core.skill_proposals import SkillProposalStore

                    proposals = SkillProposalStore(memory.dir / "skill_proposals.json").list(status="pending")
                    if not proposals:
                        print("PAIMON: No pending skill proposals.")
                    else:
                        print("Pending skill proposals:")
                        for p in proposals:
                            print(f"  [{p['id']}] {p['name']} — {p['description']}")
                    continue
                if command == "/approve_skill" or command.startswith("/approve_skill "):
                    from core.skill_proposals import SkillProposalStore

                    pid = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not pid:
                        print("PAIMON: Usage: /approve_skill <proposal id>")
                    else:
                        _, msg, _ = SkillProposalStore(memory.dir / "skill_proposals.json").decide(
                            pid, approve=True, install=True, reload_skills=True,
                        )
                        print(f"PAIMON: {msg}")
                    continue
                if command == "/reject_skill" or command.startswith("/reject_skill "):
                    from core.skill_proposals import SkillProposalStore

                    pid = user_input.split(maxsplit=1)[1].strip() if " " in user_input else ""
                    if not pid:
                        print("PAIMON: Usage: /reject_skill <proposal id>")
                    else:
                        _, msg, _ = SkillProposalStore(memory.dir / "skill_proposals.json").decide(
                            pid, approve=False, install=False,
                        )
                        print(f"PAIMON: {msg}")
                    continue
                if command == "/reminders":
                    from tools.reminders import list_reminders as _list_reminders

                    print(_list_reminders("active"))
                    continue
                if command == "/service":
                    service = WakeWordService(llm=llm, orchestrator=orchestrator, voice=voice, tts=tts)
                    service.run()
                    print_banner()
                    continue
                if command == "/tray":
                    if os.name == "nt":
                        pid = _launch_detached_ui(tray=False, chat=True, listen=False)
                        print(f"PAIMON: Switched to UI mode in background (PID: {pid}). Exiting terminal chat.")
                        break
                    from ui.tray import PaimonTrayApp

                    print("PAIMON: Launching system tray UI (close/quit from tray to return).")
                    app = PaimonTrayApp(llm=llm, orchestrator=orchestrator, voice=voice, tts=tts, start_chat_open=True)
                    app.run()
                    print_banner()
                    continue
                if command == "/tts" or command.startswith("/tts ") or command.startswith("/voice-out"):
                    parts = command.split(maxsplit=1)
                    arg = parts[1] if len(parts) > 1 else "status"
                    if arg == "on":
                        speak_replies = True
                        print("PAIMON: Console TTS replies enabled.")
                    elif arg == "off":
                        speak_replies = False
                        print("PAIMON: Console TTS replies disabled.")
                    elif arg == "status":
                        _, detail = tts.check_ready()
                        print(f"PAIMON [Console TTS {'ON' if speak_replies else 'OFF'}]: {detail}")
                    else:
                        print("PAIMON: Usage: /tts [on|off|status]")
                    continue
                if command == "/voice" or command == "/v" or command.startswith(("/voice ", "/v ")):
                    parts = user_input.split(maxsplit=2)
                    subcmd = parts[1].lower() if len(parts) > 1 else ""

                    if subcmd == "status":
                        ready, detail = voice.check_ready()
                        print(f"PAIMON [Voice {'READY' if ready else 'NOT READY'}]: {detail}")
                        continue
                    if subcmd == "devices":
                        devices = voice.list_input_devices()
                        active_id, _ = voice.get_active_device_info()
                        if not devices:
                            print("PAIMON: No microphone input devices found.")
                        else:
                            print("\n--- Input Microphones ---")
                            for d in devices:
                                tags = []
                                if d["id"] == active_id:
                                    tags.append("ACTIVE")
                                if d["is_default"]:
                                    tags.append("DEFAULT")
                                tag_str = f" [{' | '.join(tags)}]" if tags else ""
                                print(f"  [{d['id']}] {d['name']} ({d['api']}){tag_str}")
                            print("-------------------------")
                        continue
                    if subcmd == "device":
                        if len(parts) < 3:
                            print("PAIMON: Specify a device ID or name (e.g. /voice device 3).")
                        else:
                            ok, msg = voice.set_device(parts[2])
                            print(f"PAIMON: {msg}")
                        continue
                    if subcmd == "test":
                        print("Speak for 1.5 seconds to test microphone level...")
                        print(f"PAIMON: {voice.test_microphone()}")
                        continue
                    if subcmd not in ("", "auto"):
                        print(f"PAIMON: Unknown /voice option '{subcmd}'. Type /help for usage.")
                        continue

                    transcript = voice.listen_and_transcribe(auto_silence=(subcmd == "auto"))
                    if transcript.startswith("Error:"):
                        print(f"PAIMON: {transcript}")
                        continue
                    if not transcript:
                        continue
                    print(f"You (voice): {transcript}")
                    run_chat_turn(orchestrator, transcript, tts=tts, speak_replies=speak_replies)
                    continue

                print(f"PAIMON: Unknown command '{user_input}'. Type /help for assistance.")
                continue

            # ---- normal chat ----
            if is_daily_briefing_request(user_input):
                run_direct_briefing(memory, tts=tts, speak_replies=speak_replies)
                continue
            run_chat_turn(orchestrator, user_input, tts=tts, speak_replies=speak_replies)

    except Exception as e:  # noqa: BLE001
        print(f"\nCritical Initialization Error: {e}")
        return 1

    return 0


def _run_celestia_worker() -> int:
    """Execute one private JSON request in this realm-scoped child process."""
    try:
        request = __import__("json").load(sys.stdin)
        from celestia.realm import RealmConfig, RealmLink
        from core.managed_worker import build_managed_worker

        rc = request["realm_config"]
        realm = str(rc["name"])
        raw_links = rc.get("links") or []
        links = tuple(
            RealmLink(str(item["name"]), str(item["url"]))
            for item in raw_links
            if isinstance(item, dict) and item.get("name") and item.get("url")
        )
        realm_config = RealmConfig(
            name=realm, env_file=rc["env_file"], data_dir=rc["data_dir"], skills_dir=rc["skills_dir"],
            allowed_apps_unrestricted=bool(rc.get("allowed_apps_unrestricted", False)),
            api_bind_host=str(rc.get("api_bind_host", "127.0.0.1")),
            pwa_enabled=bool(rc.get("pwa_enabled", False)),
            token_auth_enabled=bool(rc.get("token_auth_enabled", True)),
            private_transport_enabled=bool(rc.get("private_transport_enabled", False)),
            label=rc.get("label"),
            color=rc.get("color"),
            links=links,
            notice=str(rc.get("notice") or ""),
        )
        data = request.get("request", {})
        managed = build_managed_worker(
            memory_dir=rc["memory_dir"], ledger_path=rc["ledger_path"], approvals_path=rc["approvals_path"],
            realm=realm, allowed_tools=data.get("allowed_tools"), realm_config=realm_config,
        )
        if request.get("operation") == "submit":
            from celestia.worker import WorkerRequest

            result = managed.worker.submit(WorkerRequest(
                task_id=str(data["task_id"]), prompt=str(data["prompt"]), realm=realm,
                idempotency_key=data.get("idempotency_key"),
                allowed_tools=tuple(data["allowed_tools"]) if data.get("allowed_tools") is not None else None,
                metadata=dict(data.get("metadata") or {}),
            ))
        elif request.get("operation") == "resume":
            from celestia.worker import ApprovalResume

            result = managed.worker.resume_approval(ApprovalResume(
                task_id=str(request["task_id"]), approval_id=str(request["approval_id"]), approved=True,
            ))
        elif request.get("operation") == "continue_after_transfer":
            import json as _json

            task_id = str(request["task_id"])
            events = managed.ledger.list_events(task_id)
            inputs = [ev.payload for ev in events if ev.type == "worker.input"]
            task_row = managed.ledger.get_task(task_id)
            original = inputs[0] if inputs else {"prompt": task_row.title if task_row else "Continue."}
            session_id = str(original.get("session_id") or "").strip() or None
            orig_allowed = original.get("allowed_tools")
            allowed_tools = tuple(str(t) for t in orig_allowed) if orig_allowed is not None else managed.allowed_tools
            prior = managed.memory.messages(session_id=session_id)
            original_prompt = str(original.get("prompt", ""))
            working = prior + [{"role": "user", "content": original_prompt}]
            for ev in events:
                if ev.type != "worker.approved_tool_result":
                    continue
                payload = ev.payload
                working.extend([
                    {"role": "assistant", "content": _json.dumps({
                        "action": "tool", "tool": payload.get("tool"), "args": payload.get("args", {}),
                    }, ensure_ascii=False)},
                    {"role": "user", "content": f"TOOL_RESULT [{payload.get('tool')}]: {payload.get('result', '')}\nContinue. Reply with JSON only."},
                ])
            answer = managed.orchestrator.execute_turn(
                working,
                allowed_tools=allowed_tools,
                task_id=task_id,
                stop_on_approval=True,
            )
            result = managed.worker._finish_turn(
                task_id,
                answer,
                {"approval_id": str(request.get("approval_id") or "")},
                user_prompt=original_prompt,
                session_id=session_id,
            )
        else:
            raise ValueError("unknown worker operation")
        print(__import__("json").dumps({"state": result.state, "message": result.message}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001 - serialized to the supervising host
        print(__import__("json").dumps({"state": "failed", "message": str(exc)}, ensure_ascii=False), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
