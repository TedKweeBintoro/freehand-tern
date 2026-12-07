import json
import subprocess
from queue import Empty, Queue
from threading import Thread
from typing import BinaryIO


def obj(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def text(value: object) -> str:
    return value if isinstance(value, str) else ""


class AcpError(RuntimeError):
    pass


class Acp:
    def __init__(self, command: list[str]) -> None:
        self.inbox: Queue[dict[str, object] | AcpError] = Queue()
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert self.process.stdin is not None and self.process.stdout is not None
        self.stdin, self.stdout = self.process.stdin, self.process.stdout
        self.request_id = 0
        self.reader = Thread(target=self.read, args=(self.stdout,), daemon=True)
        self.reader.start()

    def read(self, output: BinaryIO) -> None:
        with output:
            try:
                for line in output:
                    packet = obj(json.loads(line))
                    if packet.get("jsonrpc") != "2.0":
                        raise ValueError
                    self.inbox.put(packet)
            except (OSError, ValueError):
                self.inbox.put(AcpError("Invalid response from Freehand ACP."))
            else:
                self.inbox.put(AcpError("Freehand disconnected. Reopen this pane to continue."))

    def take(self) -> dict[str, object] | None:
        try:
            packet = self.inbox.get_nowait()
        except Empty:
            return None
        if isinstance(packet, AcpError):
            raise packet
        return packet

    def write(self, **packet: object) -> None:
        try:
            self.stdin.write((json.dumps({"jsonrpc": "2.0", **packet}) + "\n").encode())
            self.stdin.flush()
        except OSError as exc:
            raise AcpError("Lost the connection to Freehand.") from exc

    def request(self, method: str, **params: object) -> int:
        self.request_id += 1
        self.write(id=self.request_id, method=method, params=params)
        return self.request_id

    def notify(self, method: str, **params: object) -> None:
        self.write(method=method, params=params)

    def close(self) -> None:
        try:
            self.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(timeout=0.1)
