"""
room_manager.py - Thread-safe management of chat rooms and online users.

RoomManager is the single source of truth for:
  - Which rooms exist.
  - Which username maps to which client socket.
  - Which usernames are subscribed to which room.

All public methods acquire self._lock, so they are safe to call from
multiple server threads simultaneously.
"""

import threading
import logging

logger = logging.getLogger("server.room_manager")


class RoomManager:
    def __init__(self, default_rooms: list[str]):
        self._lock = threading.Lock()

        # room_name -> set of usernames
        self._rooms: dict[str, set[str]] = {}

        # username -> socket
        self._users: dict[str, object] = {}

        # username -> set of room names the user has joined
        self._user_rooms: dict[str, set[str]] = {}

        for room in default_rooms:
            self._rooms[room.strip()] = set()
        logger.info("RoomManager initialised with rooms: %s", list(self._rooms))

    # ── User lifecycle ───────────────────────────────────────────────────────

    def register_user(self, username: str, sock) -> bool:
        """
        Register a new user.  Returns False if the name is already taken.
        """
        with self._lock:
            if username in self._users:
                return False
            self._users[username] = sock
            self._user_rooms[username] = set()
            logger.info("User registered: %s", username)
            return True

    def unregister_user(self, username: str) -> list[str]:
        """
        Remove user from all rooms and the user registry.
        Returns the list of rooms the user was in (for broadcasting departures).
        """
        with self._lock:
            rooms_left = list(self._user_rooms.get(username, []))
            for room in rooms_left:
                self._rooms[room].discard(username)
            self._users.pop(username, None)
            self._user_rooms.pop(username, None)
            logger.info("User unregistered: %s (was in %s)", username, rooms_left)
            return rooms_left

    def get_user_socket(self, username: str):
        with self._lock:
            return self._users.get(username)

    def is_username_taken(self, username: str) -> bool:
        with self._lock:
            return username in self._users

    def list_online_users(self) -> list[str]:
        with self._lock:
            return list(self._users.keys())

    # ── Room lifecycle ───────────────────────────────────────────────────────

    def create_room(self, room_name: str) -> bool:
        """Create a new room. Returns False if it already exists."""
        with self._lock:
            if room_name in self._rooms:
                return False
            self._rooms[room_name] = set()
            logger.info("Room created: %s", room_name)
            return True

    def room_exists(self, room_name: str) -> bool:
        with self._lock:
            return room_name in self._rooms

    def list_rooms(self) -> list[str]:
        with self._lock:
            return sorted(self._rooms.keys())

    def list_room_users(self, room_name: str) -> list[str]:
        with self._lock:
            return sorted(self._rooms.get(room_name, set()))

    # ── Membership ───────────────────────────────────────────────────────────

    def join_room(self, username: str, room_name: str) -> bool:
        """
        Subscribe *username* to *room_name*.
        Returns False if the room does not exist or user is already in it.
        """
        with self._lock:
            if room_name not in self._rooms:
                return False
            self._rooms[room_name].add(username)
            self._user_rooms[username].add(room_name)
            logger.debug("%s joined room %s", username, room_name)
            return True

    def leave_room(self, username: str, room_name: str) -> bool:
        with self._lock:
            if room_name not in self._rooms:
                return False
            self._rooms[room_name].discard(username)
            self._user_rooms[username].discard(room_name)
            logger.debug("%s left room %s", username, room_name)
            return True

    def user_in_room(self, username: str, room_name: str) -> bool:
        with self._lock:
            return username in self._rooms.get(room_name, set())

    def get_user_rooms(self, username: str) -> list[str]:
        with self._lock:
            return sorted(self._user_rooms.get(username, set()))

    def get_room_sockets(self, room_name: str, exclude: str | None = None):
        """
        Return a list of (username, socket) tuples for all members of *room_name*,
        optionally skipping *exclude*.
        """
        with self._lock:
            members = list(self._rooms.get(room_name, set()))
        result = []
        for uname in members:
            if uname == exclude:
                continue
            sock = self.get_user_socket(uname)
            if sock:
                result.append((uname, sock))
        return result
