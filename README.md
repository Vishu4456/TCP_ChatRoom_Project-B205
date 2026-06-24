# TCP Chat Room

A multi-room, multi-user instant messaging application built with Python using
raw TCP socket programming. Supports real-time group chat across multiple rooms
with a dark-themed Tkinter GUI.

---

## Features

| Requirement | Status |
|---|---|
| TCP socket programming | ✅ Raw `socket` module, no high-level chat libraries |
| Client-Server architecture | ✅ |
| ≥ 3 simultaneous users | ✅ One thread per client on the server |
| ≥ 2 group chat rooms | ✅ General, Tech, Random (configurable) |
| Create rooms | ✅ Via toolbar button |
| Switch between rooms | ✅ Room tabs + sidebar double-click |
| Invite users to rooms | ✅ Server-relayed invite with accept dialog |
| Unique usernames | ✅ Server rejects duplicate names |
| GUI client | ✅ Tkinter dark-theme GUI |
| Error handling & logging | ✅ Rotating log files + console |
| Modular code | ✅ `protocol/`, `server/`, `client/` packages |
| Config management | ✅ `.ini` files for server and client |
| Windows / Linux / macOS | ✅ Pure Python standard library |

---

## Architecture

```
┌────────────────────────────────────────────────────┐
│                  Clients (N)                       │
│  ┌───────────────────────────────────────────┐     │
│  │  gui_client.py  (Tkinter main thread)     │     │
│  │   ↕ queue (thread-safe)                  │     │
│  │  client_network.py (reader + writer       │     │
│  │                      daemon threads)      │     │
│  └────────────────────┬──────────────────────┘     │
│                       │ TCP (length-prefixed JSON) │
└───────────────────────┼────────────────────────────┘
                        │
┌───────────────────────┼────────────────────────────┐
│                  Server                            │
│  ┌────────────────────┴──────────────────────┐     │
│  │  server.py  (accept loop, main thread)    │     │
│  │   └─ ClientHandler (one thread per conn)  │     │
│  │         ↕                                 │     │
│  │  room_manager.py  (thread-safe state)     │     │
│  └───────────────────────────────────────────┘     │
└────────────────────────────────────────────────────┘
```

### Message framing

All messages use a **length-prefixed JSON** format:

```
┌─────────────────────┬──────────────────────────────┐
│  4 bytes (uint32BE) │  N bytes (UTF-8 JSON body)   │
│  payload length     │  {"type": "...", ...}         │
└─────────────────────┴──────────────────────────────┘
```

This is implemented in `protocol/protocol.py` and used identically by both
the server and the client.

---

## Protocol Specification

### Client → Server

| Type | Fields | Description |
|---|---|---|
| `JOIN` | `username`, `room` | Connect and join initial room |
| `CREATE_ROOM` | `room` | Create a new chat room |
| `LIST_ROOMS` | — | Request all room names |
| `SWITCH_ROOM` | `room` | Join an existing room |
| `INVITE` | `target_user`, `room` | Invite another user |
| `CHAT` | `room`, `text` | Send a message |
| `LEAVE` | `room` | Leave a room |
| `DISCONNECT` | — | Graceful disconnect |

### Server → Client

| Type | Fields | Description |
|---|---|---|
| `OK` | `info` | Success acknowledgement |
| `ERROR` | `info` | Failure reason |
| `ROOM_LIST` | `rooms[]` | List of available rooms |
| `USER_LIST` | `room`, `users[]` | Members of a room |
| `MSG` | `room`, `sender`, `text`, `timestamp` | Chat message |
| `SERVER_MSG` | `room`, `text`, `timestamp` | System announcement |
| `ROOM_CREATED` | `room` | A new room was created |
| `INVITED` | `room`, `inviter` | An invitation was received |

---

## Installation

### Prerequisites

- Python 3.11 or newer
- `tkinter` (included with official Python installers on Windows and macOS)
  - Ubuntu/Debian: `sudo apt install python3-tk`

```bash
# Clone the repository
git clone <repo-url>
cd TCP_ChatRoom_Project

# No pip packages required — only standard library
python -c "import tkinter; print('Ready')"
```

---

## Running

### 1. Start the server

```bash
# From the project root
python server/server.py

# With a custom config
python server/server.py --config server/server_config.ini
```

Default: listens on `0.0.0.0:9000` with rooms `General`, `Tech`, `Random`.

### 2. Start one or more clients

```bash
# From the project root
python client/gui_client.py

# With a custom config
python client/gui_client.py --config client/client_config.ini
```

A **Connect** dialog appears on launch. Enter:
- Server host (default `127.0.0.1`)
- Port (default `9000`)
- Your username (must be unique on the server)
- Initial room (e.g. `General`)

### Demo with 3 users (local)

Open three separate terminals and run `python client/gui_client.py` in each.
Use different usernames for each client.

---

## Configuration

### `server/server_config.ini`

```ini
[server]
host = 0.0.0.0
port = 9000
max_connections = 50
default_rooms = General,Tech,Random

[logging]
level = DEBUG
file = logs/server.log
```

### `client/client_config.ini`

```ini
[server]
host = 127.0.0.1
port = 9000

[logging]
level = DEBUG
file = logs/client.log

[ui]
font_size = 11
geometry = 950x650
```

---

## Project Structure

```
TCP_ChatRoom_Project/
├── server/
│   ├── server.py          # TCP server, one thread per client
│   ├── room_manager.py    # Thread-safe room & user state
│   └── server_config.ini
├── client/
│   ├── gui_client.py      # Tkinter GUI application
│   ├── client_network.py  # Non-blocking TCP client (reader + writer threads)
│   └── client_config.ini
├── protocol/
│   └── protocol.py        # Length-prefixed JSON framing + message constants
├── logs/
│   ├── server.log         # (generated at runtime)
│   └── client.log         # (generated at runtime)
├── requirements.txt
├── .gitignore
└── README.md
```

---

## Protocol Design Rationale

**Why TCP?**
TCP provides ordered, reliable, connection-oriented delivery — essential for
a chat application where message ordering and guaranteed delivery matter.
UDP would require re-implementing reliability ourselves.

**Why length-prefixed JSON?**
- JSON is human-readable and easy to debug with Wireshark.
- The 4-byte length prefix solves TCP's stream-boundary problem without
  requiring delimiters that could appear inside message text.
- No third-party serialisation library needed.

**Why not WebSockets or HTTP?**
The assignment explicitly requires socket programming. Using a higher-level
protocol (HTTP/WebSockets) would abstract away the socket layer we are
required to demonstrate.

**Concurrency model:**
- Server: one daemon thread per client → simple, low-overhead for classroom scale.
- Client: two daemon threads (reader + writer) + a thread-safe queue → Tkinter
  is single-threaded, so all widget updates happen on the main thread via
  `after()`-driven queue polling.

---

## Pros / Cons of Design Choices

| Choice | Pros | Cons |
|---|---|---|
| TCP over UDP | Reliable, ordered, no retransmit logic | Higher latency vs UDP |
| Thread-per-client | Simple code, good isolation | Doesn't scale past ~thousands of clients |
| Length-prefix framing | No delimiter escaping, O(1) parse | Fixed 4-byte overhead per message |
| JSON payload | Human-readable, debuggable | Larger than binary encoding |
| Tkinter GUI | Ships with Python, zero deps | Limited styling compared to Qt/web |

---

## Logging

Both server and client write structured logs to the `logs/` directory:

``` 
2026-06-23 10:00:00,123 [INFO]  server: Server listening on 0.0.0.0:9000
2026-06-23 10:00:01,456 [INFO]  server.room_manager: User registered: Alice
2026-06-23 10:00:01,789 [DEBUG] server: CHAT [General] Alice: Hello!
```

Log level is configurable via `server_config.ini` / `client_config.ini`.
