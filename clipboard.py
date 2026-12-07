import base64
import binascii
import re
import time
from dataclasses import dataclass, field

import tern_sdk as tern
from tern_sdk.keys import KeyDecoder


OSC = b"\x1b]5522;"
PASTE_ON, PASTE_OFF = b"\x1b[?5522h", b"\x1b[?5522l"
TERMINATOR = re.compile(rb"\x07|\x1b")
MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif", "text/plain")
IMAGE_LIMIT = 8
BYTES_LIMIT = 10 * 1024 * 1024


class ClipboardKeys(KeyDecoder):
    def _one(self, buf: bytearray, i: int, final: bool) -> tuple[tern.Key | None, int]:
        if buf[i] != 0x1B:
            return super()._one(buf, i, final)
        if not buf.startswith(OSC, i):
            if not final and buf[i:i + 2] == b"\x1b]" and OSC.startswith(buf[i:i + len(OSC)]):
                return None, 0
            return super()._one(buf, i, final)
        start = i + len(OSC)
        end = TERMINATOR.search(buf, start)
        if end is None:
            return None, len(buf) - i if final or len(buf) - i > BYTES_LIMIT * 2 else 0
        at = end.start()
        if buf[at] == 7:
            tail = 1
        elif at + 1 == len(buf) and not final:
            return None, 0
        else:
            tail = 2 if buf[at:at + 2] == b"\x1b\\" else 0
        key = tern.Key("clipboard", buf[start:at].decode("ascii", "replace")) if tail else None
        return key, at + tail - i


def decode(encoded: str) -> bytes:
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return b""


def image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


@dataclass(frozen=True)
class Paste:
    mime: str
    data: bytes


@dataclass
class Transfer:
    password: str
    primary: bool
    kitty: bool = False
    deadline: float = field(default_factory=lambda: time.monotonic() + 7)
    mimes: set[str] = field(default_factory=set)
    mime: str = ""
    data: bytearray = field(default_factory=bytearray)


class Clipboard:
    def __init__(self, terminal: tern.Session) -> None:
        self.terminal = terminal
        terminal._keys = ClipboardKeys()
        self.transfer: Transfer | None = None

    def expire(self) -> str:
        if self.transfer and self.transfer.deadline < time.monotonic():
            self.transfer = None
            return "Paste timed out. Try again."
        return ""

    def packet(self, message: str) -> Paste | str | None:
        meta, _, payload = message.partition(";")
        fields = dict(part.split("=", 1) for part in meta.split(":") if "=" in part)
        if fields.get("type") != "read":
            return None
        status = fields.get("status")
        if status == "OK" and not (self.transfer and self.transfer.mime):
            password = fields.get("pw", "")
            if not re.fullmatch(r"[A-Za-z0-9_+/=-]{1,128}", password):
                password = ""
            self.transfer = Transfer(password, fields.get("loc") == "primary")
        state = self.transfer
        if not state:
            return None
        if status == "DATA":
            return self.receive(state, fields.get("mime", ""), payload)
        if status == "DONE":
            return self.finish(state)
        if status != "OK":
            self.transfer = None
            return "Tern could not read the clipboard."
        return None

    def receive(self, state: Transfer, encoded_mime: str, payload: str) -> str | None:
        mime = decode(encoded_mime).decode("ascii", "replace")
        if state.mime:
            if mime == state.mime:
                state.data.extend(decode(payload))
                if len(state.data) > BYTES_LIMIT:
                    self.transfer = None
                    return "Clipboard content exceeds 10 MB."
        elif mime == "." and payload:
            state.kitty = True
            state.mimes.update(decode(payload).decode("ascii", "replace").split())
        elif mime in MIMES:
            state.mimes.add(mime)
        return None

    def finish(self, state: Transfer) -> Paste | str | None:
        if state.mime:
            self.transfer = None
            if not state.data:
                return "The clipboard was empty."
            if state.mime != "text/plain" and image_mime(state.data) != state.mime:
                return "The clipboard image could not be read."
            return Paste(state.mime, bytes(state.data))
        state.mime = next((mime for mime in MIMES if mime in state.mimes), "")
        if not state.mime:
            self.transfer = None
            return "Paste a PNG, JPEG, WebP, GIF, or text."
        meta = "type=read"
        if state.primary:
            meta += ":loc=primary"
        if state.password:
            meta += f":pw={state.password}:name=UGFzdGUgZXZlbnQ="
        mime = base64.b64encode(state.mime.encode("ascii")).decode("ascii")
        target = f";{mime}" if state.kitty else f":mime={mime}"
        self.terminal.write(OSC + (meta + target).encode("ascii") + b"\x07")
        return None
