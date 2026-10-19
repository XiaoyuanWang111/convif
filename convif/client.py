"""A small client for OpenAI-compatible chat completion endpoints, such as a vLLM server.

Transport errors and the statuses in ``RETRY_STATUSES`` are retried with exponential backoff; any other
status fails at once. A request that fails for good raises ``EndpointError``, and its message is never
written as a model turn or a judge verdict. ``call_all`` runs many requests on a thread pool, and the
command-line helpers give the runners the same endpoint flags and the same check at startup.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
RETRIES = 5
CONCURRENCY = 16
EXCERPT = 300

T = TypeVar("T")
R = TypeVar("R")


class EndpointError(RuntimeError):
    """A request that failed after its retries, or with a status that retrying does not fix."""


def _error_body(error: urllib.error.HTTPError) -> str:
    try:
        return error.read()[:EXCERPT].decode("utf-8", "replace")
    except (OSError, http.client.HTTPException):
        return "no readable body"


@dataclass(frozen=True)
class Reply:
    """One chat completion: its final content, the separate reasoning field if the server has one, and usage."""

    content: str | None
    reasoning: str | None
    finish_reason: str | None
    usage: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    api_key: str | None = field(default=None, repr=False)
    timeout: float = 300.0
    retries: int = RETRIES
    backoff: float = 1.0

    def public_url(self) -> str:
        """The base URL without a user name, a password or a query, for manifests."""
        parts = urllib.parse.urlsplit(self.base_url)
        return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2], query="", fragment=""))

    def _call(self, path: str, body: dict[str, Any] | None) -> Any:
        url = self.base_url.rstrip("/") + path
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=self.timeout) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as error:
                problem = f"HTTP {error.code}: {_error_body(error)}"
                if error.code not in RETRY_STATUSES:
                    raise EndpointError(problem) from error
            except (OSError, http.client.HTTPException, ValueError) as error:
                problem = f"{type(error).__name__}: {error}"
            if attempt < self.retries:
                time.sleep(self.backoff * 2**attempt * random.uniform(0.5, 1.0))
        raise EndpointError(f"{problem}; gave up after {self.retries} retries")

    def chat(self, body: dict[str, Any]) -> Reply:
        """Send one chat completion request and return its first choice."""
        completion = self._call("/chat/completions", body)
        try:
            choice = completion["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as error:
            raise EndpointError(f"a completion without a message: {json.dumps(completion)[:EXCERPT]}") from error
        # vLLM's reasoning parsers fill "reasoning"; earlier vLLM releases called it "reasoning_content".
        reasoning = message.get("reasoning") or message.get("reasoning_content")
        return Reply(message.get("content"), reasoning, choice.get("finish_reason"), completion.get("usage") or {})

    def model_ids(self) -> list[str]:
        return [model["id"] for model in self._call("/models", None).get("data", [])]


@dataclass(frozen=True)
class Answered(Generic[T, R]):
    """A task whose call returned, with the seconds it took."""

    task: T
    result: R
    seconds: float


@dataclass(frozen=True)
class _Failed(Generic[T]):
    task: T
    error: EndpointError


def call_all(
    tasks: Iterable[T], call: Callable[[T], R], concurrency: int, on_error: Callable[[T, EndpointError], None],
) -> Iterator[Answered[T, R]]:
    """Run ``call`` on every task on ``concurrency`` threads, and yield each task that returns as it finishes.

    A task whose call raises ``EndpointError`` goes to ``on_error`` instead, on the caller's thread. Tasks that have
    not started are cancelled when the caller stops early.
    """

    def timed(task: T) -> Answered[T, R] | _Failed[T]:
        start = time.monotonic()
        try:
            result = call(task)
        except EndpointError as error:
            return _Failed(task, error)
        return Answered(task, result, time.monotonic() - start)

    pool = ThreadPoolExecutor(max_workers=concurrency)
    try:
        for future in as_completed([pool.submit(timed, task) for task in tasks]):
            if isinstance(outcome := future.result(), _Failed):
                on_error(outcome.task, outcome.error)
            else:
                yield outcome
    finally:
        pool.shutdown(cancel_futures=True)


def add_endpoint_arguments(parser: argparse.ArgumentParser, timeout: float) -> None:
    """The flags that name an endpoint and set how the runner calls it."""
    parser.add_argument("--base-url", required=True, help="the endpoint's OpenAI-compatible base URL, such as http://host:8000/v1")
    parser.add_argument("--model", required=True, help="the model name that the endpoint serves")
    parser.add_argument("--api-key-env", help="the environment variable that holds the endpoint's API key")
    parser.add_argument("--note", help="how the endpoint was served, such as its vLLM version and model revision")
    parser.add_argument("--concurrency", type=int, default=CONCURRENCY, help=f"requests at a time (default {CONCURRENCY})")
    parser.add_argument("--timeout", type=float, default=timeout, help=f"seconds per request (default {timeout:g})")
    parser.add_argument("--retries", type=int, default=RETRIES, help=f"retries after a transport error (default {RETRIES})")


def connect(parser: argparse.ArgumentParser, args: argparse.Namespace) -> tuple[Endpoint, list[str]]:
    """The endpoint that the flags name and the models it serves; a bad flag or an unreachable endpoint exits.

    The endpoint must list ``--model`` under ``/models``, so a wrong address or model name stops the runner
    before its first request.
    """
    if args.retries < 0 or args.concurrency < 1:
        parser.error("--retries must be at least 0 and --concurrency at least 1")
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    if args.api_key_env and not api_key:
        parser.error(f"the environment variable {args.api_key_env} is not set")
    endpoint = Endpoint(args.base_url, api_key, timeout=args.timeout, retries=args.retries)
    try:
        served = endpoint.model_ids()
    except EndpointError as error:
        parser.error(f"could not list the models at {endpoint.public_url()}: {error}")
    if args.model not in served:
        parser.error(f"{endpoint.public_url()} does not serve {args.model!r}; it serves {', '.join(served[:10]) or 'nothing'}")
    return endpoint, served
