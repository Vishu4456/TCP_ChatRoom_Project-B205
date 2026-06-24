"""
server.py - Multi-threaded TCP chat server.

Startup:
    python server/server.py [--config server/server_config.ini]

Each accepted client gets its own daemon thread running _handle_client().
The RoomManager handles all shared state under a lock.
The protocol layer (protocol.py) handles framing / serialisation.

Logging goes to both the console and logs/server.log.
"""

import sys
import os
import socket
import threading
import logging
import configparser
import argparse
import datetime

# Allow imports from the project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from protocol.protocol import (
    recv_message, send_message,
    MSG_JOIN, MSG_CREATE_ROOM, MSG_LIST_ROOMS, MSG_SWITCH_ROOM,
    MSG_INVITE, MSG_CHAT, MSG_LEAVE, MSG_DISCONNECT,
    MSG_OK, MSG_ERROR, MSG_ROOM_LIST, MSG_USER_LIST,
    MSG_MSG, MSG_SERVER_MSG, MSG_ROOM_CREATED, MSG_INVITED,
)
from server.room_manager import RoomManager


# ── Logging setup ────────────────────────────────────────────────────────────

def setup_logging(level_str: str, log_file: str) -> None:
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    level = getattr(logging, level_str.upper(), logging.DEBUG)
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    handlers = [
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_file, encoding="utf-8"),
    ]
    logging.basicConfig(level=level, format=fmt, handlers=handlers)


logger = logging.getLogger("server")


# ── Config loading ────────────────────────────────────────────────────────────

def load_config(path: str) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    cfg.read(path)
    return cfg


# ── Per-client handler ────────────────────────────────────────────────────────

class ClientHandler(threading.Thread):
    """Dedicated thread that drives one connected client."""

    def __init__(self, conn: socket.socket, addr, room_manager: RoomManager):
        super().__init__(daemon=True)
        self.conn = conn
        self.addr = addr
        self.rm = room_manager
        self.username: str | None = None

    def run(self):
        logger.info("New connection from %s", self.addr)
        try:
            self._serve()
        except Exception as exc:
            logger.error("Unhandled error for %s: %s", self.addr, exc, exc_info=True)
        finally:
            self._cleanup()

    def _serve(self):
        while True:
            msg = recv_message(self.conn)
            if msg is None:
                logger.info("Client %s disconnected (EOF)", self.addr)
                break
            mtype = msg.get("type")
            logger.debug("RX from %s: %s", self.username or self.addr, msg)

            if mtype == MSG_JOIN:
                self._handle_join(msg)
            elif mtype == MSG_CREATE_ROOM:
                self._handle_create_room(msg)
            elif mtype == MSG_LIST_ROOMS:
                self._handle_list_rooms()
            elif mtype == MSG_SWITCH_ROOM:
                self._handle_switch_room(msg)
            elif mtype == MSG_INVITE:
                self._handle_invite(msg)
            elif mtype == MSG_CHAT:
                self._handle_chat(msg)
            elif mtype == MSG_LEAVE:
                self._handle_leave(msg)
            elif mtype == MSG_DISCONNECT:
                break
            else:
                self._send({
                    "type": MSG_ERROR,
                    "info": f"Unknown message type: {mtype}",
                })

    # ── Message handlers ──────────────────────────────────────────────────────

    def _handle_join(self, msg: dict):
        username = str(msg.get("username", "")).strip()
        room = str(msg.get("room", "")).strip()

        if not username or not room:
            return self._send({"type": MSG_ERROR, "info": "username and room are required."})
        if len(username) > 32:
            return self._send({"type": MSG_ERROR, "info": "Username too long (max 32 chars)."})
        if self.username:
            return self._send({"type": MSG_ERROR, "info": "Already joined."})

        if not self.rm.register_user(username, self.conn):
            return self._send({"type": MSG_ERROR, "info": f"Username '{username}' is already taken."})

        self.username = username

        # Create default room if it doesn't exist
        if not self.rm.room_exists(room):
            self.rm.create_room(room)

        self.rm.join_room(username, room)
        self._send({"type": MSG_OK, "info": f"Welcome, {username}! Joined room '{room}'."})

        # Tell everyone in the room about the new arrival
        self._broadcast_server_msg(room, f"{username} has joined the room.")
        self._send_user_list(room)
        logger.info("%s joined room '%s'", username, room)

    def _handle_create_room(self, msg: dict):
        if not self._require_auth():
            return
        room = str(msg.get("room", "")).strip()
        if not room:
            return self._send({"type": MSG_ERROR, "info": "Room name is required."})
        if len(room) > 32:
            return self._send({"type": MSG_ERROR, "info": "Room name too long (max 32 chars)."})

        if not self.rm.create_room(room):
            return self._send({"type": MSG_ERROR, "info": f"Room '{room}' already exists."})

        self._send({"type": MSG_ROOM_CREATED, "room": room})
        logger.info("%s created room '%s'", self.username, room)

    def _handle_list_rooms(self):
        if not self._require_auth():
            return
        rooms = self.rm.list_rooms()
        self._send({"type": MSG_ROOM_LIST, "rooms": rooms})

    def _handle_switch_room(self, msg: dict):
        if not self._require_auth():
            return
        room = str(msg.get("room", "")).strip()
        if not room:
            return self._send({"type": MSG_ERROR, "info": "Room name is required."})
        if not self.rm.room_exists(room):
            return self._send({"type": MSG_ERROR, "info": f"Room '{room}' does not exist."})
        if self.rm.user_in_room(self.username, room):
            return self._send({"type": MSG_ERROR, "info": f"Already in room '{room}'."})

        self.rm.join_room(self.username, room)
        self._send({"type": MSG_OK, "info": f"Switched to room '{room}'."})
        self._broadcast_server_msg(room, f"{self.username} has joined the room.")
        self._send_user_list(room)
        logger.info("%s switched to room '%s'", self.username, room)

    def _handle_invite(self, msg: dict):
        if not self._require_auth():
            return
        target = str(msg.get("target_user", "")).strip()
        room = str(msg.get("room", "")).strip()

        if not target or not room:
            return self._send({"type": MSG_ERROR, "info": "target_user and room are required."})
        if not self.rm.room_exists(room):
            return self._send({"type": MSG_ERROR, "info": f"Room '{room}' does not exist."})
        if not self.rm.user_in_room(self.username, room):
            return self._send({"type": MSG_ERROR, "info": f"You are not in room '{room}'."})

        target_sock = self.rm.get_user_socket(target)
        if not target_sock:
            return self._send({"type": MSG_ERROR, "info": f"User '{target}' is not online."})

        try:
            send_message(target_sock, {
                "type": MSG_INVITED,
                "room": room,
                "inviter": self.username,
            })
        except OSError as exc:
            logger.warning("Failed to send invite to %s: %s", target, exc)
            return self._send({"type": MSG_ERROR, "info": f"Could not reach '{target}'."})

        self._send({"type": MSG_OK, "info": f"Invited '{target}' to room '{room}'."})
        logger.info("%s invited %s to room '%s'", self.username, target, room)

    def _handle_chat(self, msg: dict):
        if not self._require_auth():
            return
        room = str(msg.get("room", "")).strip()
        text = str(msg.get("text", "")).strip()

        if not room or not text:
            return self._send({"type": MSG_ERROR, "info": "room and text are required."})
        if not self.rm.room_exists(room):
            return self._send({"type": MSG_ERROR, "info": f"Room '{room}' does not exist."})
        if not self.rm.user_in_room(self.username, room):
            return self._send({"type": MSG_ERROR, "info": f"You are not in room '{room}'."})
        if len(text) > 2000:
            return self._send({"type": MSG_ERROR, "info": "Message too long (max 2000 chars)."})

        timestamp = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
        payload = {
            "type": MSG_MSG,
            "room": room,
            "sender": self.username,
            "text": text,
            "timestamp": timestamp,
        }

        # Deliver to every room member. get_room_sockets() with no exclude
        # already includes the sender, so we must NOT also call self._send()
        # afterwards or the sender would see the message twice.
        for _, sock in self.rm.get_room_sockets(room):
            try:
                send_message(sock, payload)
            except OSError:
                pass
        logger.debug("CHAT [%s] %s: %s", room, self.username, text[:80])

    def _handle_leave(self, msg: dict):
        if not self._require_auth():
            return
        room = str(msg.get("room", "")).strip()
        if not room:
            return self._send({"type": MSG_ERROR, "info": "room is required."})
        if not self.rm.user_in_room(self.username, room):
            return self._send({"type": MSG_ERROR, "info": f"You are not in room '{room}'."})

        self.rm.leave_room(self.username, room)
        self._broadcast_server_msg(room, f"{self.username} has left the room.")
        self._send({"type": MSG_OK, "info": f"Left room '{room}'."})
        logger.info("%s left room '%s'", self.username, room)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _require_auth(self) -> bool:
        if not self.username:
            self._send({"type": MSG_ERROR, "info": "Not authenticated. Send JOIN first."})
            return False
        return True

    def _send(self, payload: dict):
        try:
            send_message(self.conn, payload)
            logger.debug("TX to %s: %s", self.username or self.addr, payload)
        except OSError as exc:
            logger.warning("Failed to send to %s: %s", self.username or self.addr, exc)

    def _broadcast_server_msg(self, room: str, text: str):
        timestamp = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
        payload = {
            "type": MSG_SERVER_MSG,
            "room": room,
            "text": text,
            "timestamp": timestamp,
        }
        for _, sock in self.rm.get_room_sockets(room, exclude=None):
            try:
                send_message(sock, payload)
            except OSError:
                pass

    def _send_user_list(self, room: str):
        users = self.rm.list_room_users(room)
        payload = {"type": MSG_USER_LIST, "room": room, "users": users}
        for _, sock in self.rm.get_room_sockets(room):
            try:
                send_message(sock, payload)
            except OSError:
                pass

    def _cleanup(self):
        if self.username:
            rooms_left = self.rm.unregister_user(self.username)
            for room in rooms_left:
                self._broadcast_server_msg(room, f"{self.username} has disconnected.")
        try:
            self.conn.close()
        except OSError:
            pass
        logger.info("Connection closed: %s (%s)", self.addr, self.username or "unauthenticated")


# ── Server entry point ────────────────────────────────────────────────────────

class ChatServer:
    def __init__(self, host: str, port: int, room_manager: RoomManager):
        self.host = host
        self.port = port
        self.rm = room_manager
        self._server_sock: socket.socket | None = None

    def start(self):
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server_sock.bind((self.host, self.port))
        self._server_sock.listen(50)
        logger.info("Server listening on %s:%d", self.host, self.port)

        try:
            while True:
                conn, addr = self._server_sock.accept()
                handler = ClientHandler(conn, addr, self.rm)
                handler.start()
        except KeyboardInterrupt:
            logger.info("Server shutting down.")
        finally:
            self._server_sock.close()


def main():
    parser = argparse.ArgumentParser(description="TCP Chat Server")
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(__file__), "server_config.ini"),
        help="Path to server config file",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    host = cfg.get("server", "host", fallback="0.0.0.0")
    port = cfg.getint("server", "port", fallback=9000)
    max_conn = cfg.getint("server", "max_connections", fallback=50)
    raw_rooms = cfg.get("server", "default_rooms", fallback="General")
    default_rooms = [r.strip() for r in raw_rooms.split(",") if r.strip()]
    log_level = cfg.get("logging", "level", fallback="DEBUG")
    log_file = cfg.get("logging", "file", fallback="logs/server.log")

    setup_logging(log_level, log_file)
    logger.info("Starting TCP Chat Server | host=%s port=%d rooms=%s", host, port, default_rooms)

    rm = RoomManager(default_rooms)
    server = ChatServer(host, port, rm)
    server.start()


if __name__ == "__main__":
    main()
