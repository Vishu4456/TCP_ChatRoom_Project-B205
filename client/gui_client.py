"""
gui_client.py - Tkinter GUI for the TCP Chat Room client.

Startup:
    python client/gui_client.py [--config client/client_config.ini]

Architecture:
  - ChatApp (tk.Tk) owns the main window and all widgets.
  - NetworkClient (separate module) owns the TCP socket and two daemon threads.
  - Server messages arrive via NetworkClient._on_message → put into
    self._msg_queue → polled every 100 ms by ChatApp._poll_queue on the
    main thread (Tkinter is not thread-safe, so all widget updates happen here).
"""

import sys
import os
import queue
import logging
import configparser
import argparse
import datetime
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, scrolledtext

# Allow sibling-package imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from client.client_network import NetworkClient
from protocol.protocol import (
    MSG_OK, MSG_ERROR, MSG_ROOM_LIST, MSG_USER_LIST,
    MSG_MSG, MSG_SERVER_MSG, MSG_ROOM_CREATED, MSG_INVITED,
)


# ── Logging setup ─────────────────────────────────────────────────────────────

def setup_logging(level_str: str, log_file: str) -> None:
    os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
    level = getattr(logging, level_str.upper(), logging.DEBUG)
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    except OSError as e:
        print(f"Warning: cannot open log file {log_file}: {e}")
    logging.basicConfig(level=level, format=fmt, handlers=handlers)


logger = logging.getLogger("client.gui")


# ── Config ────────────────────────────────────────────────────────────────────

def load_config(path: str) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    cfg.read(path)
    return cfg


# ── Colour palette (dark theme) ───────────────────────────────────────────────

BG_DARK     = "#1e1e2e"
BG_PANEL    = "#2a2a3e"
BG_ENTRY    = "#313145"
FG_MAIN     = "#cdd6f4"
FG_DIM      = "#a6adc8"
FG_SERVER   = "#89b4fa"   # blue  – system announcements
FG_SELF     = "#a6e3a1"   # green – own messages
FG_OTHER    = "#cba6f7"   # mauve – other users' messages
FG_ERROR    = "#f38ba8"   # red
ACCENT      = "#89dceb"   # sky
BTN_BG      = "#45475a"
BTN_FG      = "#cdd6f4"
BTN_ACTIVE  = "#585b70"
ROOM_SEL    = "#313145"
ROOM_HOVER  = "#3a3a55"
DIVIDER     = "#313145"


# ── Connect / Login dialog ────────────────────────────────────────────────────

class ConnectDialog(tk.Toplevel):
    """Modal dialog that collects server address, username, and initial room."""

    def __init__(self, parent, default_host="127.0.0.1", default_port=9000):
        super().__init__(parent)
        self.title("Connect to Chat Server")
        self.resizable(False, False)
        self.grab_set()
        self.configure(bg=BG_DARK)

        self.result: dict | None = None

        pad = {"padx": 10, "pady": 6}

        # ── Title bar ──
        tk.Label(
            self, text="TCP Chat Room", font=("Segoe UI", 16, "bold"),
            bg=BG_DARK, fg=ACCENT,
        ).grid(row=0, column=0, columnspan=2, pady=(18, 6))

        # ── Fields ──
        fields = [
            ("Server Host:", default_host),
            ("Port:", str(default_port)),
            ("Your Username:", ""),
            ("Initial Room:", "General"),
        ]
        self._vars: list[tk.StringVar] = []
        for i, (label, default) in enumerate(fields, start=1):
            tk.Label(self, text=label, bg=BG_DARK, fg=FG_DIM,
                     font=("Segoe UI", 10)).grid(row=i, column=0, sticky="e", **pad)
            var = tk.StringVar(value=default)
            entry = tk.Entry(
                self, textvariable=var, bg=BG_ENTRY, fg=FG_MAIN,
                insertbackground=FG_MAIN, relief="flat",
                font=("Segoe UI", 10), width=26,
            )
            entry.grid(row=i, column=1, sticky="w", **pad)
            self._vars.append(var)

        # ── Buttons ──
        btn_frame = tk.Frame(self, bg=BG_DARK)
        btn_frame.grid(row=len(fields) + 1, column=0, columnspan=2, pady=(8, 16))

        tk.Button(
            btn_frame, text="Connect", command=self._on_connect,
            bg=ACCENT, fg=BG_DARK, font=("Segoe UI", 10, "bold"),
            relief="flat", padx=16, pady=4, cursor="hand2",
        ).pack(side="left", padx=6)

        tk.Button(
            btn_frame, text="Cancel", command=self.destroy,
            bg=BTN_BG, fg=BTN_FG, font=("Segoe UI", 10),
            relief="flat", padx=16, pady=4, cursor="hand2",
        ).pack(side="left", padx=6)

        self.bind("<Return>", lambda _: self._on_connect())
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        # Centre on parent
        self.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        dw, dh = self.winfo_width(), self.winfo_height()
        self.geometry(f"+{px + (pw - dw)//2}+{py + (ph - dh)//2}")

    def _on_connect(self):
        host     = self._vars[0].get().strip()
        port_str = self._vars[1].get().strip()
        username = self._vars[2].get().strip()
        room     = self._vars[3].get().strip()

        if not host:
            messagebox.showerror("Error", "Host is required.", parent=self); return
        try:
            port = int(port_str)
            assert 1 <= port <= 65535
        except Exception:
            messagebox.showerror("Error", "Port must be 1-65535.", parent=self); return
        if not username:
            messagebox.showerror("Error", "Username is required.", parent=self); return
        if not room:
            messagebox.showerror("Error", "Initial room is required.", parent=self); return

        self.result = {"host": host, "port": port, "username": username, "room": room}
        self.destroy()


# ── Main Chat Application ─────────────────────────────────────────────────────

class ChatApp(tk.Tk):
    POLL_INTERVAL_MS = 80   # how often to drain the message queue

    def __init__(self, cfg: configparser.ConfigParser):
        super().__init__()
        self.cfg = cfg
        self._nc: NetworkClient | None = None
        self._msg_queue: queue.Queue = queue.Queue()

        # State
        self._username: str = ""
        self._current_room: str = ""
        self._joined_rooms: list[str] = []       # rooms the user is in
        self._available_rooms: list[str] = []    # all server rooms
        self._room_users: dict[str, list[str]] = {}  # room -> [users]

        self._setup_window()
        self._build_ui()
        self._apply_theme()
        self.after(self.POLL_INTERVAL_MS, self._poll_queue)

        # Show connect dialog on startup
        self.after(100, self._show_connect_dialog)

    # ── Window / theme ────────────────────────────────────────────────────────

    def _setup_window(self):
        self.title("TCP Chat Room")
        geo = self.cfg.get("ui", "geometry", fallback="950x650")
        if geo:
            self.geometry(geo)
        self.minsize(720, 480)
        self.configure(bg=BG_DARK)

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Vertical.TScrollbar",
                        background=BG_PANEL, troughcolor=BG_DARK,
                        arrowcolor=FG_DIM, bordercolor=BG_DARK)

    def _apply_theme(self):
        self.configure(bg=BG_DARK)

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)
        self.columnconfigure(2, weight=0)
        self.rowconfigure(0, weight=0)  # toolbar
        self.rowconfigure(1, weight=1)  # main area
        self.rowconfigure(2, weight=0)  # status bar

        self._build_toolbar()
        self._build_room_panel()
        self._build_chat_area()
        self._build_user_panel()
        self._build_input_bar()
        self._build_statusbar()

    def _build_toolbar(self):
        bar = tk.Frame(self, bg=BG_PANEL, height=42)
        bar.grid(row=0, column=0, columnspan=3, sticky="ew")
        bar.grid_propagate(False)

        tk.Label(bar, text="  TCP Chat Room", font=("Segoe UI", 13, "bold"),
                 bg=BG_PANEL, fg=ACCENT).pack(side="left", padx=8)

        # Toolbar buttons (right side)
        btn_cfg = dict(bg=BTN_BG, fg=BTN_FG, relief="flat",
                       font=("Segoe UI", 9), padx=10, pady=4,
                       activebackground=BTN_ACTIVE, activeforeground=FG_MAIN,
                       cursor="hand2")

        tk.Button(bar, text="Disconnect", command=self._cmd_disconnect,
                  **btn_cfg).pack(side="right", padx=6, pady=6)
        tk.Button(bar, text="Invite User", command=self._cmd_invite,
                  **btn_cfg).pack(side="right", padx=2, pady=6)
        tk.Button(bar, text="Create Room", command=self._cmd_create_room,
                  **btn_cfg).pack(side="right", padx=2, pady=6)
        tk.Button(bar, text="Refresh Rooms", command=self._cmd_list_rooms,
                  **btn_cfg).pack(side="right", padx=2, pady=6)

    def _build_room_panel(self):
        """Left sidebar: available rooms list."""
        frame = tk.Frame(self, bg=BG_PANEL, width=180)
        frame.grid(row=1, column=0, sticky="nsew", padx=(0, 1))
        frame.grid_propagate(False)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        tk.Label(frame, text="ROOMS", font=("Segoe UI", 8, "bold"),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 4))

        list_frame = tk.Frame(frame, bg=BG_PANEL)
        list_frame.grid(row=1, column=0, sticky="nsew")

        self._room_listbox = tk.Listbox(
            list_frame, bg=BG_PANEL, fg=FG_MAIN, selectbackground=ROOM_SEL,
            selectforeground=ACCENT, font=("Segoe UI", 10),
            relief="flat", borderwidth=0, activestyle="none",
            highlightthickness=0,
        )
        self._room_listbox.pack(fill="both", expand=True)
        self._room_listbox.bind("<Double-Button-1>", self._on_room_double_click)
        self._room_listbox.bind("<Return>", self._on_room_double_click)

    def _build_chat_area(self):
        """Centre: scrollable chat log."""
        frame = tk.Frame(self, bg=BG_DARK)
        frame.grid(row=1, column=1, sticky="nsew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        # Room tab strip
        self._tab_frame = tk.Frame(frame, bg=BG_PANEL)
        self._tab_frame.grid(row=0, column=0, sticky="ew")

        self._chat_display = scrolledtext.ScrolledText(
            frame, state="disabled", wrap="word",
            bg=BG_DARK, fg=FG_MAIN, font=("Segoe UI", 10),
            relief="flat", borderwidth=0,
            padx=8, pady=6,
            selectbackground=BTN_BG,
        )
        self._chat_display.grid(row=1, column=0, sticky="nsew")
        frame.rowconfigure(1, weight=1)

        # Tag configuration for coloured text
        self._chat_display.tag_configure("server_msg",   foreground=FG_SERVER, font=("Segoe UI", 9, "italic"))
        self._chat_display.tag_configure("self_msg",     foreground=FG_SELF,   font=("Segoe UI", 10, "bold"))
        self._chat_display.tag_configure("other_msg",    foreground=FG_OTHER,  font=("Segoe UI", 10, "bold"))
        self._chat_display.tag_configure("body",         foreground=FG_MAIN,   font=("Segoe UI", 10))
        self._chat_display.tag_configure("error",        foreground=FG_ERROR,  font=("Segoe UI", 10, "italic"))
        self._chat_display.tag_configure("timestamp",    foreground=FG_DIM,    font=("Segoe UI", 8))
        self._chat_display.tag_configure("room_header",  foreground=ACCENT,    font=("Segoe UI", 10, "bold"))

        # Room tab buttons dict: room_name -> button widget
        self._room_tabs: dict[str, tk.Button] = {}

    def _build_user_panel(self):
        """Right sidebar: users in current room."""
        frame = tk.Frame(self, bg=BG_PANEL, width=160)
        frame.grid(row=1, column=2, sticky="nsew", padx=(1, 0))
        frame.grid_propagate(False)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        tk.Label(frame, text="ONLINE", font=("Segoe UI", 8, "bold"),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 4))

        self._user_listbox = tk.Listbox(
            frame, bg=BG_PANEL, fg=FG_MAIN, selectbackground=ROOM_SEL,
            font=("Segoe UI", 10), relief="flat", borderwidth=0,
            activestyle="none", highlightthickness=0,
        )
        self._user_listbox.grid(row=1, column=0, sticky="nsew", padx=4)

    def _build_input_bar(self):
        """Bottom: message input + send button, spanning all columns."""
        bar = tk.Frame(self, bg=BG_PANEL, height=52)
        bar.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(1, 0))
        bar.grid_propagate(False)
        bar.columnconfigure(0, weight=1)

        self._input_var = tk.StringVar()
        self._input_entry = tk.Entry(
            bar, textvariable=self._input_var,
            bg=BG_ENTRY, fg=FG_MAIN, insertbackground=FG_MAIN,
            font=("Segoe UI", 11), relief="flat", state="disabled",
        )
        self._input_entry.grid(row=0, column=0, padx=(12, 6), pady=10, sticky="ew")
        self._input_entry.bind("<Return>", self._on_send)

        self._send_btn = tk.Button(
            bar, text="Send", command=self._on_send,
            bg=ACCENT, fg=BG_DARK, font=("Segoe UI", 10, "bold"),
            relief="flat", padx=18, pady=4,
            activebackground=FG_SERVER, activeforeground=BG_DARK,
            cursor="hand2", state="disabled",
        )
        self._send_btn.grid(row=0, column=1, padx=(0, 12), pady=10)

    def _build_statusbar(self):
        bar = tk.Frame(self, bg=BG_PANEL, height=22)
        bar.grid(row=3, column=0, columnspan=3, sticky="ew")
        bar.grid_propagate(False)

        self._status_var = tk.StringVar(value="Not connected")
        tk.Label(bar, textvariable=self._status_var,
                 bg=BG_PANEL, fg=FG_DIM, font=("Segoe UI", 8),
                 anchor="w").pack(side="left", padx=10, fill="x")

    # ── Connect / disconnect ──────────────────────────────────────────────────

    def _show_connect_dialog(self):
        host = self.cfg.get("server", "host", fallback="127.0.0.1")
        port = self.cfg.getint("server", "port", fallback=9000)
        dlg = ConnectDialog(self, default_host=host, default_port=port)
        self.wait_window(dlg)
        if dlg.result:
            self._do_connect(**dlg.result)

    def _do_connect(self, host: str, port: int, username: str, room: str):
        self._username = username
        self._current_room = room

        self._nc = NetworkClient(
            host, port,
            on_message=self._on_server_message,
            on_disconnect=self._on_disconnected,
        )
        try:
            self._nc.connect()
        except OSError as exc:
            messagebox.showerror("Connection Failed", str(exc))
            self._nc = None
            return

        self._nc.send_join(username, room)
        self._nc.send_list_rooms()

        self._set_status(f"Connected to {host}:{port} as {username}")
        self._set_input_enabled(True)
        logger.info("GUI connected as %s to %s:%d", username, host, port)

    def _cmd_disconnect(self):
        if self._nc and self._nc.is_connected():
            self._nc.disconnect()
        else:
            self._show_connect_dialog()

    def _on_disconnected(self, reason: str):
        """Called from background thread — schedule GUI update on main thread."""
        self.after(0, lambda: self._handle_disconnected(reason))

    def _handle_disconnected(self, reason: str):
        self._set_input_enabled(False)
        self._set_status(f"Disconnected: {reason}")
        self._append_chat("[System] You have been disconnected: " + reason, tag="error")
        logger.info("Disconnected: %s", reason)

    # ── Message queue (thread-safe bridge) ───────────────────────────────────

    def _on_server_message(self, msg: dict):
        """Called from reader thread — push to queue for main thread."""
        self._msg_queue.put(msg)

    def _poll_queue(self):
        try:
            while True:
                msg = self._msg_queue.get_nowait()
                self._dispatch(msg)
        except queue.Empty:
            pass
        self.after(self.POLL_INTERVAL_MS, self._poll_queue)

    # ── Protocol dispatch ─────────────────────────────────────────────────────

    def _dispatch(self, msg: dict):
        mtype = msg.get("type")

        if mtype == MSG_OK:
            info = msg.get("info", "")
            logger.debug("Server OK: %s", info)

        elif mtype == MSG_ERROR:
            info = msg.get("info", "Unknown error")
            self._append_chat(f"[Error] {info}", tag="error")
            logger.warning("Server error: %s", info)

        elif mtype == MSG_ROOM_LIST:
            rooms = msg.get("rooms", [])
            self._available_rooms = rooms
            self._update_room_list(rooms)

        elif mtype == MSG_USER_LIST:
            room = msg.get("room", "")
            users = msg.get("users", [])
            self._room_users[room] = users
            if room == self._current_room:
                self._update_user_list(users)

        elif mtype == MSG_MSG:
            self._handle_chat_msg(msg)

        elif mtype == MSG_SERVER_MSG:
            room = msg.get("room", "")
            text = msg.get("text", "")
            ts   = self._fmt_ts(msg.get("timestamp", ""))
            if room == self._current_room:
                self._append_chat(f"[{ts}] *** {text} ***", tag="server_msg")

        elif mtype == MSG_ROOM_CREATED:
            room = msg.get("room", "")
            self._append_chat(f"[System] Room '{room}' created.", tag="server_msg")
            self._nc.send_list_rooms()

        elif mtype == MSG_INVITED:
            room    = msg.get("room", "")
            inviter = msg.get("inviter", "")
            self._handle_invite_received(room, inviter)

        else:
            logger.debug("Unhandled message type: %s", mtype)

    # ── Chat message rendering ────────────────────────────────────────────────

    def _handle_chat_msg(self, msg: dict):
        room   = msg.get("room", "")
        sender = msg.get("sender", "?")
        text   = msg.get("text", "")
        ts     = self._fmt_ts(msg.get("timestamp", ""))

        # Only render messages for the currently viewed room
        if room != self._current_room:
            # Flash the tab to signal unread
            self._flash_tab(room)
            return

        is_self = sender == self._username
        name_tag = "self_msg" if is_self else "other_msg"

        self._append_raw(f"[{ts}] ", tag="timestamp")
        self._append_raw(f"{sender}: ", tag=name_tag)
        self._append_raw(text + "\n", tag="body")

    def _append_chat(self, line: str, tag: str = "body"):
        self._chat_display.configure(state="normal")
        self._chat_display.insert("end", line + "\n", tag)
        self._chat_display.configure(state="disabled")
        self._chat_display.see("end")

    def _append_raw(self, text: str, tag: str = "body"):
        self._chat_display.configure(state="normal")
        self._chat_display.insert("end", text, tag)
        self._chat_display.configure(state="disabled")
        self._chat_display.see("end")

    # ── Room UI helpers ───────────────────────────────────────────────────────

    def _update_room_list(self, rooms: list[str]):
        self._room_listbox.delete(0, "end")
        for r in rooms:
            self._room_listbox.insert("end", "  " + r)
        # Refresh tab bar
        self._rebuild_tabs()

    def _rebuild_tabs(self):
        for w in self._tab_frame.winfo_children():
            w.destroy()
        self._room_tabs.clear()
        for room in self._joined_rooms:
            self._add_tab(room)

    def _add_tab(self, room: str):
        if room in self._room_tabs:
            return
        btn = tk.Button(
            self._tab_frame, text=f" {room} ",
            bg=BTN_BG if room != self._current_room else ACCENT,
            fg=BG_DARK if room == self._current_room else BTN_FG,
            relief="flat", font=("Segoe UI", 9),
            padx=6, pady=3, cursor="hand2",
            command=lambda r=room: self._switch_to_room(r),
        )
        btn.pack(side="left", padx=2, pady=4)
        self._room_tabs[room] = btn

    def _update_tab_highlight(self):
        for room, btn in self._room_tabs.items():
            if room == self._current_room:
                btn.configure(bg=ACCENT, fg=BG_DARK)
            else:
                btn.configure(bg=BTN_BG, fg=BTN_FG)

    def _flash_tab(self, room: str):
        """Briefly highlight a non-active room tab to signal unread messages."""
        btn = self._room_tabs.get(room)
        if not btn:
            return
        original_bg = btn.cget("bg")
        btn.configure(bg=FG_ERROR)
        self.after(600, lambda: btn.configure(bg=original_bg))

    def _switch_to_room(self, room: str):
        if room == self._current_room:
            return
        self._current_room = room
        self._update_tab_highlight()
        users = self._room_users.get(room, [])
        self._update_user_list(users)

        self._chat_display.configure(state="normal")
        self._chat_display.delete("1.0", "end")
        self._chat_display.configure(state="disabled")

        self._append_chat(f"─── Now viewing: {room} ───", tag="room_header")
        self._set_status(f"Room: {room}  |  User: {self._username}")

    def _on_room_double_click(self, _event=None):
        sel = self._room_listbox.curselection()
        if not sel:
            return
        room = self._room_listbox.get(sel[0]).strip()
        if not room:
            return
        if room in self._joined_rooms:
            self._switch_to_room(room)
        else:
            # Join the room via server
            self._nc.send_switch_room(room)
            if room not in self._joined_rooms:
                self._joined_rooms.append(room)
            self._add_tab(room)
            self._switch_to_room(room)
            self._nc.send_list_rooms()

    # ── User list helpers ─────────────────────────────────────────────────────

    def _update_user_list(self, users: list[str]):
        self._user_listbox.delete(0, "end")
        for u in users:
            self._user_listbox.insert("end", "  " + u)

    # ── Toolbar commands ──────────────────────────────────────────────────────

    def _cmd_list_rooms(self):
        if self._nc and self._nc.is_connected():
            self._nc.send_list_rooms()

    def _cmd_create_room(self):
        if not self._nc or not self._nc.is_connected():
            messagebox.showwarning("Not connected", "Connect to a server first.")
            return
        room = simpledialog.askstring("Create Room", "New room name:", parent=self)
        if room and room.strip():
            self._nc.send_create_room(room.strip())

    def _cmd_invite(self):
        if not self._nc or not self._nc.is_connected():
            messagebox.showwarning("Not connected", "Connect to a server first.")
            return
        target = simpledialog.askstring("Invite User",
                                        f"Username to invite to '{self._current_room}':",
                                        parent=self)
        if target and target.strip():
            self._nc.send_invite(target.strip(), self._current_room)

    def _handle_invite_received(self, room: str, inviter: str):
        answer = messagebox.askyesno(
            "Invitation",
            f"{inviter} invited you to join '{room}'.\nJoin now?",
        )
        if answer:
            self._nc.send_switch_room(room)
            if room not in self._joined_rooms:
                self._joined_rooms.append(room)
            self._add_tab(room)
            self._switch_to_room(room)
            self._nc.send_list_rooms()

    # ── Send message ──────────────────────────────────────────────────────────

    def _on_send(self, _event=None):
        text = self._input_var.get().strip()
        if not text:
            return
        if not self._nc or not self._nc.is_connected():
            messagebox.showwarning("Not connected", "You are not connected.")
            return
        if not self._current_room:
            messagebox.showwarning("No Room", "Please join a room first.")
            return
        self._nc.send_chat(self._current_room, text)
        self._input_var.set("")

    # ── Join success handling (inferred from server OK on join) ───────────────

    def _ensure_joined(self, room: str):
        """Add room to joined list and create its tab if needed."""
        if room not in self._joined_rooms:
            self._joined_rooms.append(room)
        self._add_tab(room)
        self._switch_to_room(room)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _set_input_enabled(self, enabled: bool):
        state = "normal" if enabled else "disabled"
        self._input_entry.configure(state=state)
        self._send_btn.configure(state=state)

    def _set_status(self, text: str):
        self._status_var.set(text)

    @staticmethod
    def _fmt_ts(iso_str: str) -> str:
        """Convert ISO-8601 UTC string to local HH:MM:SS display string."""
        try:
            dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
            local = dt.astimezone()
            return local.strftime("%H:%M:%S")
        except Exception:
            return iso_str[:8] if iso_str else ""

    # ── Window close ─────────────────────────────────────────────────────────

    def on_close(self):
        if self._nc and self._nc.is_connected():
            self._nc.disconnect()
        self.destroy()


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="TCP Chat Client")
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(__file__), "client_config.ini"),
        help="Path to client config file",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    log_level = cfg.get("logging", "level", fallback="DEBUG")
    log_file  = cfg.get("logging", "file",  fallback="logs/client.log")
    setup_logging(log_level, log_file)

    app = ChatApp(cfg)
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    main()
