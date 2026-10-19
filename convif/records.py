"""JSON lines records: reading a responses file, and the append-only files that the runners write.

A runner writes its results to one file and, next to it, ``<stem>.failures.jsonl`` for the requests that
produced no result and ``<stem>.manifest.jsonl`` for the settings and counts of each invocation.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from convif.items import Item, load_items

PRIMARY_RUN = "greedy"
RERUN = "rerun"
SAMPLE_PREFIX = "sample"


class Failure(StrEnum):
    """Why a runner wrote a request to the failures file instead of the results."""

    ENDPOINT = "endpoint"
    EMPTY_ANSWER = "empty_answer"
    NOT_A_VERDICT = "not_a_verdict"


class Event(StrEnum):
    """The two lines that each invocation of a runner adds to the manifest."""

    START = "start"
    FINISH = "finish"


@dataclass(frozen=True)
class Response:
    model: str
    run: str
    item: Item
    turn: str | None


@dataclass
class FailureLog:
    """The failures file next to a results file, and how many failures this invocation added to it."""

    results: Path
    count: int = 0

    def add(self, cell: dict[str, Any], reason: Failure, detail: str, **extra: Any) -> None:
        row = cell | {"reason": reason.value, "detail": detail, "time": utc_now()} | extra
        append_jsonl(failures_file(self.results), row)
        self.count += 1


def read_jsonl(path: Path, missing_ok: bool = False) -> list[dict[str, Any]]:
    """The rows of a JSON lines file. With ``missing_ok``, a file that does not exist has none."""
    if missing_ok and not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def failures_file(results: Path) -> Path:
    return results.with_name(f"{results.stem}.failures.jsonl")


def manifest_file(results: Path) -> Path:
    return results.with_name(f"{results.stem}.manifest.jsonl")


def start_invocation(results: Path, identity: dict[str, Any], details: dict[str, Any]) -> float:
    """Add an invocation's start line to the manifest next to ``results``, and return its start time."""
    results.parent.mkdir(parents=True, exist_ok=True)
    append_jsonl(manifest_file(results), {"event": Event.START} | identity | details | {"time": utc_now()})
    return time.monotonic()


def finish_invocation(results: Path, identity: dict[str, Any], counts: dict[str, int], started: float) -> None:
    append_jsonl(manifest_file(results), {"event": Event.FINISH} | identity | counts | {
        "seconds": round(time.monotonic() - started, 1), "time": utc_now(),
    })


def exit_status(results: Path, summary: str, failed: int) -> int:
    """Print what an invocation did; the status is 1 when a request failed, so that a rerun can fill it in."""
    print(summary + (f"; {failed} failed (see {failures_file(results)})" if failed else ""))
    return 1 if failed else 0


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_responses(items_path: Path, responses_path: Path) -> Iterator[Response]:
    """Read every line of a responses file: {"item_id", "model", "run", "turn"}, and any other keys.

    A response to an unknown item, or a second response to one item from the same model and run, is an error.
    """
    items = {item.id: item for item in load_items(items_path)}
    seen: set[tuple[str, str, str]] = set()
    for row in read_jsonl(responses_path):
        item = items.get(row["item_id"])
        if item is None:
            raise ValueError(f"a response names {row['item_id']!r}, which is not in {items_path}")
        cell = (row["model"], row["run"], item.id)
        if cell in seen:
            raise ValueError(f"two responses for {item.id} from {row['model']}, run {row['run']}")
        seen.add(cell)
        yield Response(row["model"], row["run"], item, row["turn"])
