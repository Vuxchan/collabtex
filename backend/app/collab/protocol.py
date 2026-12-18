"""lib0 / y-protocols wire encoding (compatible with the `y-websocket` client)."""
from __future__ import annotations

import json

MSG_SYNC = 0
MSG_AWARENESS = 1
MSG_AUTH = 2
MSG_QUERY_AWARENESS = 3

SYNC_STEP1 = 0
SYNC_STEP2 = 1
SYNC_UPDATE = 2


def write_var_uint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    out.append(n & 0x7F)
    return bytes(out)


class Decoder:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def var_uint(self) -> int:
        num = 0
        shift = 0
        while True:
            if self.pos >= len(self.data):
                raise ValueError("unexpected end of message")
            b = self.data[self.pos]
            self.pos += 1
            num |= (b & 0x7F) << shift
            if b < 0x80:
                return num
            shift += 7
            if shift > 63:
                raise ValueError("varuint too long")

    def var_bytes(self) -> bytes:
        n = self.var_uint()
        if self.pos + n > len(self.data):
            raise ValueError("unexpected end of message")
        b = self.data[self.pos : self.pos + n]
        self.pos += n
        return b

    def var_string(self) -> str:
        return self.var_bytes().decode("utf-8")

    def rest(self) -> bytes:
        return self.data[self.pos :]


def var_bytes(b: bytes) -> bytes:
    return write_var_uint(len(b)) + b


def var_string(s: str) -> bytes:
    return var_bytes(s.encode("utf-8"))


def sync_step1(state_vector: bytes) -> bytes:
    return write_var_uint(MSG_SYNC) + write_var_uint(SYNC_STEP1) + var_bytes(state_vector)


def sync_step2(update: bytes) -> bytes:
    return write_var_uint(MSG_SYNC) + write_var_uint(SYNC_STEP2) + var_bytes(update)


def sync_update(update: bytes) -> bytes:
    return write_var_uint(MSG_SYNC) + write_var_uint(SYNC_UPDATE) + var_bytes(update)


def awareness_message(update: bytes) -> bytes:
    return write_var_uint(MSG_AWARENESS) + var_bytes(update)


def decode_awareness(update: bytes) -> list[tuple[int, int, str]]:
    """Return [(client_id, clock, state_json)] from an awareness update."""
    d = Decoder(update)
    n = d.var_uint()
    out = []
    for _ in range(n):
        client_id = d.var_uint()
        clock = d.var_uint()
        state = d.var_string()
        out.append((client_id, clock, state))
    return out


def encode_awareness(entries: list[tuple[int, int, str]]) -> bytes:
    out = bytearray(write_var_uint(len(entries)))
    for client_id, clock, state in entries:
        out += write_var_uint(client_id) + write_var_uint(clock) + var_string(state)
    return bytes(out)


def is_null_state(state: str) -> bool:
    try:
        return json.loads(state) is None
    except ValueError:
        return False
