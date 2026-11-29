"""Local JSON storage with atomic writes (tmp file + os.replace)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from core.config import BORROWERS_PATH, OUTCOMES_PATH
from core.models import Borrower

_lock = threading.RLock()


def read_json(path: Path, default: Any) -> Any:
    for _ in range(5):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except (json.JSONDecodeError, PermissionError):
            time.sleep(0.05)  # a concurrent writer is mid-replace (Windows) — retry
    return default


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with _lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        last: Exception | None = None
        for _ in range(20):  # Windows: os.replace fails while a reader holds the file open
            try:
                os.replace(tmp, path)
                return
            except PermissionError as e:
                last = e
                time.sleep(0.05)
        raise last  # type: ignore[misc]


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with _lock:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for _ in range(20):  # Windows: os.replace fails while a reader holds the file open
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.05)
        os.replace(tmp, path)


TRACES_DIR = BORROWERS_PATH.parent / "traces"
RECORDINGS_DIR = BORROWERS_PATH.parent / "recordings"


def save_trace(call_id: str, trace: dict[str, Any]) -> None:
    write_json_atomic(TRACES_DIR / f"{call_id}.json", trace)


def load_trace(call_id: str) -> dict[str, Any] | None:
    return read_json(TRACES_DIR / f"{call_id}.json", None)


def get_outcome(call_id: str) -> dict[str, Any] | None:
    return next((r for r in load_outcomes() if r.get("call_id") == call_id), None)


def update_outcome(call_id: str, **fields: Any) -> None:
    with _lock:
        records = load_outcomes()
        for r in records:
            if r.get("call_id") == call_id:
                r.update(fields)
                write_json_atomic(OUTCOMES_PATH, records)
                return


def load_borrowers() -> list[Borrower]:
    return [Borrower.model_validate(b) for b in read_json(BORROWERS_PATH, [])]


def get_borrower(borrower_id: str) -> Borrower | None:
    return next((b for b in load_borrowers() if b.borrower_id == borrower_id), None)


def save_borrowers(borrowers: list[Borrower]) -> None:
    write_json_atomic(BORROWERS_PATH, [b.model_dump() for b in borrowers])


def load_outcomes() -> list[dict[str, Any]]:
    return read_json(OUTCOMES_PATH, [])


def append_outcome(record: dict[str, Any]) -> None:
    with _lock:
        records = load_outcomes()
        records = [r for r in records if r.get("call_id") != record.get("call_id")]
        records.append(record)
        write_json_atomic(OUTCOMES_PATH, records)
