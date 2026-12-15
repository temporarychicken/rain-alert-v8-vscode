"""Write and follow the rain agent's rolling text transcript."""

import json
import time
from datetime import datetime, timezone
from heapq import nlargest
from pathlib import Path
from typing import BinaryIO

LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_PATTERN = "competions_*.log"
TRACE_HEADER = "X-Rain-Trace"
DEFAULT_LOG_BYTES = 64 * 1024
MIN_LOG_BYTES = 256


def trace_id_from_header(value: str) -> str:
    if len(value) == 12 and value.isascii() and value.isalnum():
        return value
    return "-"


class CompletionLog:
    def __init__(self, directory: Path, max_bytes: int):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.stream: BinaryIO | None = None
        self.size = 0

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def _roll(self) -> None:
        self.close()
        while True:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%fZ")
            path = self.directory / f"competions_{stamp}.log"
            try:
                self.stream = path.open("xb")
                break
            except FileExistsError:
                continue
        self.size = 0

    def write(self, direction: str, text: str) -> None:
        self._write_record(direction, text)

    def write_http(self, direction: str, body: bytes) -> None:
        if not body:
            self.write(direction, "(no body)")
            return
        try:
            message = json.loads(body)
        except ValueError:
            message = body.decode("utf-8", errors="replace")
        self._write_record(direction, message)

    def _write_record(self, direction: str, message) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        prefix = f"{now} | {direction} | ".encode("utf-8")
        payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
        if len(prefix) + len(payload) + 1 <= self.max_bytes:
            self._append(prefix + payload + b"\n")
            return

        # A JSON-escaped character needs at most six bytes. Split long entries at
        # character boundaries so every part can still be read as a complete line.
        text = message if isinstance(message, str) else payload.decode("utf-8")
        chunk_size = (self.max_bytes - len(prefix) - 3) // 6
        for start in range(0, len(text), chunk_size):
            chunk = json.dumps(text[start : start + chunk_size], ensure_ascii=False).encode("utf-8")
            self._append(prefix + chunk + b"\n")

    def _append(self, entry: bytes) -> None:
        if self.stream is None or self.size + len(entry) > self.max_bytes:
            self._roll()
        assert self.stream is not None
        self.stream.write(entry)
        self.stream.flush()
        self.size += len(entry)


def _read_updates(directory: Path, offsets: dict[Path, int]):
    # Leave rows written during this scan for the next pass so both writers' rows
    # can be merged in timestamp order.
    cutoff = datetime.now(timezone.utc).isoformat(timespec="microseconds").encode("ascii")
    for path in directory.glob(LOG_PATTERN):
        try:
            offset = offsets.get(path, 0)
            if path.stat().st_size <= offset:
                continue
            with path.open("rb") as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n") or line.split(b" | ", 1)[0] >= cutoff:
                        break
                    offset += len(line)
                    offsets[path] = offset
                    yield line
        except FileNotFoundError:
            offsets.pop(path, None)


def follow_logs(directory: Path) -> None:
    offsets: dict[Path, int] = {}
    print(f"Following {directory / LOG_PATTERN}", flush=True)
    entries = reversed(nlargest(30, _read_updates(directory, offsets)))
    while True:
        for line in entries:
            print(line.decode("utf-8"), end="", flush=True)
        time.sleep(0.25)
        entries = sorted(_read_updates(directory, offsets))
