import json
import struct
import socket
import logging

HEADER_SIZE = 4  # bytes for the length prefix

# ── Message type constants ──────────────────────────────────────────────────
MSG_JOIN        = "JOIN"
MSG_CREATE_ROOM = "CREATE_ROOM"
MSG_LIST_ROOMS  = "LIST_ROOMS"
MSG_SWITCH_ROOM = "SWITCH_ROOM"
MSG_INVITE      = "INVITE"
MSG_CHAT        = "CHAT"
MSG_LEAVE       = "LEAVE"
MSG_DISCONNECT  = "DISCONNECT"

MSG_OK          = "OK"
MSG_ERROR       = "ERROR"
MSG_ROOM_LIST   = "ROOM_LIST"
MSG_USER_LIST   = "USER_LIST"
MSG_MSG         = "MSG"
MSG_SERVER_MSG  = "SERVER_MSG"
MSG_ROOM_CREATED = "ROOM_CREATED"
MSG_INVITED     = "INVITED"


def encode_message(payload: dict) -> bytes:
    """Serialise a dict to length-prefixed UTF-8 JSON bytes."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header = struct.pack(">I", len(body))
    return header + body


def decode_message(data: bytes) -> dict:
    """Deserialise raw bytes (body only, no header) to a dict."""
    return json.loads(data.decode("utf-8"))


def recv_message(sock: socket.socket) -> dict | None:
    """
    Blocking read of exactly one message from *sock*.
    Returns the decoded dict, or None if the connection was closed cleanly.
    Raises OSError on network errors.
    """
    raw_len = _recv_exact(sock, HEADER_SIZE)
    if raw_len is None:
        return None
    (length,) = struct.unpack(">I", raw_len)
    if length == 0:
        return None
    body = _recv_exact(sock, length)
    if body is None:
        return None
    return decode_message(body)


def send_message(sock: socket.socket, payload: dict) -> None:
    """Send one message over *sock*. Raises OSError on failure."""
    sock.sendall(encode_message(payload))


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    """Read exactly *n* bytes; return None on clean EOF, raise on error."""
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf
