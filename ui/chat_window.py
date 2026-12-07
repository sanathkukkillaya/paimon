"""Lightweight dark-themed Tkinter popup chat window for PAIMON.

All widget operations are marshalled onto the Tk main thread via a queue so
background workers (orchestrator, voice, wake word, tray) stay thread-safe.
"""
import queue
import threading
import tkinter as tk
from tkinter import scrolledtext


class ChatWindow:
    BG_DARK = "#0f172a"
    BG_PANEL = "#1e293b"
    BG_INPUT = "#0b1220"
    ACCENT = "#38bdf8"
    TEXT_PRIMARY = "#f1f5f9"
    TEXT_MUTED = "#94a3b8"
    TEXT_ERROR = "#f87171"
    TEXT_SYSTEM = "#fbbf24"

    def __init__(
        self,
        model_name: str,
        on_submit,
        on_voice=None,
        on_clear=None,
        on_quit=None,
        start_visible: bool = False,
        on_list_devices=None,
        on_select_device=None,
        on_get_active_device=None,
    ):
        self.model_name = model_name
        self.on_submit = on_submit
        self.on_voice = on_voice
        self.on_clear = on_clear
        self.on_quit = on_quit
        self.on_list_devices = on_list_devices
        self.on_select_device = on_select_device
        self.on_get_active_device = on_get_active_device

        self._queue: queue.Queue = queue.Queue()
        self._busy = False
        self._stream_open = False

        self.root = tk.Tk()
        self.root.title("P.A.I.M.O.N.")
        self.root.configure(bg=self.BG_DARK)
        self.root.minsize(400, 380)
        self._position_bottom_right(width=520, height=580)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.root.bind("<Escape>", lambda _e: self.hide())

        self._build_ui()

        if not start_visible:
            self.root.withdraw()

        self.root.after(50, self._poll_queue)

    def _position_bottom_right(self, width: int, height: int) -> None:
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = max(20, screen_w - width - 24)
        y = max(20, screen_h - height - 72)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _build_ui(self) -> None:
        # 1. Header bar pinned to top
        header = tk.Frame(self.root, bg=self.BG_PANEL, padx=12, pady=10)
        header.pack(side=tk.TOP, fill=tk.X)

        title_frame = tk.Frame(header, bg=self.BG_PANEL)
        title_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(
            title_frame, text="P.A.I.M.O.N.", font=("Segoe UI", 12, "bold"),
            fg=self.ACCENT, bg=self.BG_PANEL,
        ).pack(anchor="w")

        self.status_var = tk.StringVar(value=f"Ready • {self.model_name}")
        tk.Label(
            title_frame, textvariable=self.status_var, font=("Segoe UI", 9),
            fg=self.TEXT_MUTED, bg=self.BG_PANEL,
        ).pack(anchor="w")

        btn_style = {
            "bg": self.BG_DARK,
            "fg": self.TEXT_PRIMARY,
            "activebackground": "#334155",
            "activeforeground": self.TEXT_PRIMARY,
            "relief": tk.FLAT,
            "padx": 10,
            "pady": 4,
            "font": ("Segoe UI", 9),
            "cursor": "hand2",
        }

        tk.Button(header, text="Clear", command=self._handle_clear, **btn_style).pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(header, text="Hide", command=self.hide, **btn_style).pack(side=tk.RIGHT)

        # 2. Input bar packed BEFORE chat_box so Send & Mic stay pinned at the bottom
        footer = tk.Frame(self.root, bg=self.BG_PANEL, padx=10, pady=10)
        footer.pack(side=tk.BOTTOM, fill=tk.X)

        self.send_btn = tk.Button(
            footer, text="Send", command=self._handle_send,
            bg=self.ACCENT, fg="#0f172a", activebackground="#7dd3fc", activeforeground="#0f172a",
            relief=tk.FLAT, padx=14, pady=6, font=("Segoe UI", 9, "bold"), cursor="hand2",
        )
        self.send_btn.pack(side=tk.RIGHT)

        self.mic_btn = tk.Button(
            footer, text="Mic", command=self._handle_voice,
            bg="#334155", fg=self.TEXT_PRIMARY, activebackground="#475569", activeforeground=self.TEXT_PRIMARY,
            relief=tk.FLAT, padx=12, pady=6, font=("Segoe UI", 9, "bold"), cursor="hand2",
        )
        self.mic_btn.pack(side=tk.RIGHT, padx=(0, 6))

        self.input_entry = tk.Entry(
            footer, bg=self.BG_INPUT, fg=self.TEXT_PRIMARY, insertbackground=self.TEXT_PRIMARY,
            relief=tk.FLAT, font=("Segoe UI", 10),
        )
        self.input_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=7, padx=(0, 8))
        self.input_entry.bind("<Return>", lambda _e: self._handle_send())

        # 2b. Microphone picker (voice input device) — shared with tray + wake word
        self.mic_bar = tk.Frame(self.root, bg=self.BG_PANEL, padx=10, pady=6)
        self.mic_bar.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Label(self.mic_bar, text="Mic:", font=("Segoe UI", 9), fg=self.TEXT_MUTED, bg=self.BG_PANEL).pack(side=tk.LEFT)
        self.mic_var = tk.StringVar(value="System default")
        self._mic_label_to_id: dict = {"System default": None}
        self.mic_opt = tk.OptionMenu(self.mic_bar, self.mic_var, "System default", command=self._on_mic_changed)
        self.mic_opt.configure(bg=self.BG_DARK, fg=self.TEXT_PRIMARY, activebackground="#334155",
                               activeforeground=self.TEXT_PRIMARY, relief=tk.FLAT, font=("Segoe UI", 9),
                               highlightthickness=0, width=32)
        self.mic_opt.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.root.after(100, self._refresh_mic_options)

        # 3. Transcript display fills remaining middle space
        self.chat_box = scrolledtext.ScrolledText(
            self.root, width=1, height=1, wrap=tk.WORD, state=tk.DISABLED,
            bg=self.BG_DARK, fg=self.TEXT_PRIMARY, insertbackground=self.TEXT_PRIMARY,
            font=("Segoe UI", 10), relief=tk.FLAT, padx=12, pady=10, spacing3=6,
        )
        self.chat_box.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self._append_text("PAIMON: ", "assistant_label")
        self._append_text("Systems online. Ask away or click Mic to speak.\n", "body")

    # ---------- microphone picker ----------
    def _set_mic(self, label: str) -> None:
        self.mic_var.set(label)
        self._on_mic_changed(label)

    def _on_mic_changed(self, label: str) -> None:
        identifier = self._mic_label_to_id.get(label)
        if identifier is None and label != "System default":
            return
        if self.on_select_device:
            threading.Thread(target=self.on_select_device, args=(identifier if identifier is not None else "default",), daemon=True).start()

    def _refresh_mic_options(self) -> None:
        """Rebuild the dropdown (Tk main thread only)."""
        devices = []
        if self.on_list_devices:
            try:
                devices = self.on_list_devices() or []
            except Exception:
                devices = []

        # Remember current selection to restore it.
        prev_label = self.mic_var.get()

        mapping: dict = {"System default": None}
        labels = ["System default"]
        for d in devices:
            label = f"[{d['id']}] {d['name']} ({d.get('api', '')})".strip()
            mapping[label] = d["id"]
            labels.append(label)
        self._mic_label_to_id = mapping

        menu = self.mic_opt["menu"]
        menu.delete(0, tk.END)
        for label in labels:
            menu.add_command(label=label, command=lambda l=label: self._set_mic(l))

        # Prefer the ACTUAL active device over whatever was shown before.
        if self.on_get_active_device is not None:
            try:
                self._set_active_mic(self.on_get_active_device())
                return
            except Exception:
                pass

        if prev_label in mapping:
            self.mic_var.set(prev_label)
        else:
            self.mic_var.set("System default")

    def refresh_microphones(self) -> None:
        """Thread-safe request to rebuild the microphone list."""
        self._queue.put(("refresh_mics", None))

    def _set_active_mic(self, identifier) -> None:
        """Highlight the currently-active device in the dropdown (Tk thread only)."""
        if identifier is None or identifier == "default":
            self.mic_var.set("System default")
            return
        for label, dev_id in self._mic_label_to_id.items():
            if dev_id == identifier or (isinstance(dev_id, int) and isinstance(identifier, int) and dev_id == identifier):
                self.mic_var.set(label)
                return
        # numeric identifier passed as string
        for label, dev_id in self._mic_label_to_id.items():
            if str(dev_id) == str(identifier):
                self.mic_var.set(label)
                return

    def set_active_mic(self, identifier) -> None:
        """Thread-safe request to mark a device as selected in the dropdown."""
        self._queue.put(("set_active_mic", identifier))

    def _append_text(self, text: str, tag: str) -> None:
        self.chat_box.configure(state=tk.NORMAL)
        self.chat_box.insert(tk.END, text, tag)
        self.chat_box.see(tk.END)
        self.chat_box.configure(state=tk.DISABLED)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        self.send_btn.configure(state=state)
        self.mic_btn.configure(state=state)

    def _handle_send(self) -> None:
        if self._busy:
            return
        text = self.input_entry.get().strip()
        if not text:
            return
        self.input_entry.delete(0, tk.END)
        self.post_user_message(text)
        threading.Thread(target=self.on_submit, args=(text,), daemon=True).start()

    def _handle_voice(self) -> None:
        if self._busy or not self.on_voice:
            return
        threading.Thread(target=self.on_voice, daemon=True).start()

    def _handle_clear(self) -> None:
        if self._busy:
            return
        self.chat_box.configure(state=tk.NORMAL)
        self.chat_box.delete("1.0", tk.END)
        self.chat_box.configure(state=tk.DISABLED)
        self._append_text("[System: Conversation memory cleared.]\n", "system")
        if self.on_clear:
            self.on_clear()

    def _bring_to_front(self) -> None:
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.focus_force()
        self.root.attributes("-topmost", False)
        self.chat_box.see(tk.END)
        self.input_entry.focus_set()

    def _poll_queue(self) -> None:
        try:
            while True:
                action, payload = self._queue.get_nowait()
                if action == "show":
                    self._bring_to_front()
                elif action == "hide":
                    self.root.withdraw()
                elif action == "toggle":
                    if self.root.state() == "withdrawn":
                        self._bring_to_front()
                    else:
                        self.root.withdraw()
                elif action == "status":
                    self.status_var.set(payload)
                elif action == "busy":
                    self._set_busy(bool(payload))
                elif action == "user_msg":
                    if self._stream_open:
                        self._append_text("\n", "body")
                        self._stream_open = False
                    self._append_text("\nYou: ", "user_label")
                    self._append_text(f"{payload}\n", "body")
                elif action == "system_msg":
                    if self._stream_open:
                        self._append_text("\n", "body")
                        self._stream_open = False
                    self._append_text(f"[System: {payload}]\n", "system")
                elif action == "refresh_mics":
                    self._refresh_mic_options()
                elif action == "set_active_mic":
                    self._set_active_mic(payload)
                elif action == "stream_chunk":
                    if not self._stream_open:
                        self._append_text("\nPAIMON: ", "assistant_label")
                        self._stream_open = True
                        payload = payload.lstrip()
                    self._append_text(payload, "body")
                elif action == "stream_end":
                    if self._stream_open:
                        self._append_text("\n", "body")
                        self._stream_open = False
                elif action == "assistant_msg":
                    text, is_error = payload
                    if self._stream_open:
                        self._append_text("\n", "body")
                        self._stream_open = False
                    if is_error:
                        self._append_text(f"\n{text}\n", "error")
                    else:
                        self._append_text("\nPAIMON: ", "assistant_label")
                        self._append_text(f"{text}\n", "body")
                elif action == "quit_app":
                    if self.on_quit:
                        self.on_quit()
                    else:
                        self.root.quit()
                        self.root.destroy()
                        return
                elif action == "quit":
                    self.root.quit()
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(50, self._poll_queue)

    # Thread-safe public API for callers from any thread
    def show(self) -> None:
        self._queue.put(("show", None))

    def hide(self) -> None:
        self._queue.put(("hide", None))

    def toggle(self) -> None:
        self._queue.put(("toggle", None))

    def post_status(self, text: str) -> None:
        self._queue.put(("status", text))

    def post_busy(self, busy: bool) -> None:
        self._queue.put(("busy", busy))

    def post_user_message(self, text: str) -> None:
        self._queue.put(("user_msg", text))

    def post_system_message(self, text: str) -> None:
        self._queue.put(("system_msg", text))

    def post_stream_chunk(self, chunk: str) -> None:
        self._queue.put(("stream_chunk", chunk))

    def post_stream_end(self) -> None:
        self._queue.put(("stream_end", None))

    def post_assistant_message(self, text: str, is_error: bool = False) -> None:
        self._queue.put(("assistant_msg", (text, is_error)))

    def close(self) -> None:
        self._queue.put(("quit", None))

    def request_app_quit(self) -> None:
        """Thread- and signal-safe request to run full app shutdown on the Tk thread."""
        self._queue.put(("quit_app", None))

    def run_mainloop(self) -> None:
        self.root.mainloop()
