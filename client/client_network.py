"""
client_network.py - Non-blocking network layer for the chat client.

NetworkClient runs a background thread that reads incoming messages from the
server and delivers them to the GUI via a callback queue (thread-safe).
The send_* methods are called from the GUI thread; they use a send queue so
that socket writes happen only in the writer thread, avoiding locking.

Usage:
    nc = NetworkClient(host, port, on_message_cb, on_disconnect_cb)
    nc.connect()
    nc.send_join("Alice", "General")
    ...
    nc.disconnect()
"""

import socket
import threading
import queue
import logging
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from protocol.protocol import (
    recv_message, send_message,
    MSG_JOIN, MSG_CREATE_ROOM, MSG_LIST_ROOMS, MSG_SWITCH_ROOM,
    MSG_INVITE, MSG_CHAT, MSG_LEAVE, MSG_DISCONNECT,
)

logger = logging.getLogger("client.network")


class NetworkClient:
    def __init__(self, host: str, port: int, on_message, on_disconnect):
        """
        :param on_message:    callable(dict) — called on every server message
        :param on_disconnect: callable(str)  — called with reason string on disconnect
        """
        self.host = host
        self.port = port
        self._on_message = on_message
        self._on_disconnect = on_disconnect

        self._sock: socket.socket | None = None
        self._send_queue: queue.Queue = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._writer_thread: threading.Thread | None = None
        self._connected = False

    # ── Connection lifecycle ──────────────────────────────────────────────────

    def connect(self) -> None:
        """Open TCP connection and start reader/writer threads. Raises OSError."""
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.connect((self.host, self.port))
        self._connected = True
        logger.info("Connected to %s:%d", self.host, self.port)

        self._reader_thread = threading.Thread(target=self._reader, daemon=True)
        self._writer_thread = threading.Thread(target=self._writer, daemon=True)
        self._reader_thread.start()
        self._writer_thread.start()

    def disconnect(self) -> None:
        """Gracefully disconnect from the server."""
        if not self._connected:
            return
        try:
            self._enqueue({MSG_DISCONNECT: True, "type": MSG_DISCONNECT})
        except Exception:
            pass
        self._shutdown("Client disconnected.")

    def is_connected(self) -> bool:
        return self._connected

    # ── Public send methods ───────────────────────────────────────────────────

    def send_join(self, username: str, room: str) -> None:
        self._enqueue({"type": MSG_JOIN, "username": username, "room": room})

    def send_create_room(self, room: str) -> None:
        self._enqueue({"type": MSG_CREATE_ROOM, "room": room})

    def send_list_rooms(self) -> None:
        self._enqueue({"type": MSG_LIST_ROOMS})

    def send_switch_room(self, room: str) -> None:
        self._enqueue({"type": MSG_SWITCH_ROOM, "room": room})

    def send_invite(self, target_user: str, room: str) -> None:
        self._enqueue({"type": MSG_INVITE, "target_user": target_user, "room": room})

    def send_chat(self, room: str, text: str) -> None:
        self._enqueue({"type": MSG_CHAT, "room": room, "text": text})

    def send_leave(self, room: str) -> None:
        self._enqueue({"type": MSG_LEAVE, "room": room})

    # ── Background threads ────────────────────────────────────────────────────

    def _reader(self):
        """Continuously receive messages and forward them to the callback."""
        try:
            while self._connected:
                msg = recv_message(self._sock)
                if msg is None:
                    logger.info("Server closed connection.")
                    break
                logger.debug("RX: %s", msg)
                self._on_message(msg)
        except OSError as exc:
            if self._connected:
                logger.error("Read error: %s", exc)
        finally:
            self._shutdown("Connection lost.")

    def _writer(self):
        """Drain the send queue and write messages to the socket."""
        try:
            while self._connected:
                try:
                    payload = self._send_queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                if payload is None:  # sentinel to stop the thread
                    break
                send_message(self._sock, payload)
                logger.debug("TX: %s", payload)
        except OSError as exc:
            if self._connected:
                logger.error("Write error: %s", exc)

    def _enqueue(self, payload: dict) -> None:
        self._send_queue.put(payload)

    def _shutdown(self, reason: str) -> None:
        if not self._connected:
            return
        self._connected = False
        self._send_queue.put(None)  # unblock writer
        try:
            self._sock.close()
        except OSError:
            pass
        self._on_disconnect(reason)
        logger.info("Disconnected: %s", reason)
