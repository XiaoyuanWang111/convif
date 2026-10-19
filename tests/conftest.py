"""A fake OpenAI-compatible endpoint on localhost for the runner tests."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def completion(content, reasoning=None, finish_reason="stop"):
    """A chat completion body with one choice, its reasoning in vLLM's ``reasoning`` field."""
    message = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning"] = reasoning
    return {
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


class FakeEndpoint:
    """Records each chat request and answers it with ``respond(body) -> (status, payload)``.

    ``/models`` lists ``models``, which hold the names that the tests pass as ``--model``.
    """

    completion = staticmethod(completion)

    def __init__(self):
        self.url = ""
        self.models = ["m", "judge-model"]
        self.requests = []
        self.authorizations = []
        self.lock = threading.Lock()
        self.respond = lambda body: (200, completion("ok"))

    def bodies(self):
        with self.lock:
            return list(self.requests)


@pytest.fixture
def endpoint():
    fake = FakeEndpoint()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, payload):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, {"data": [{"id": model} for model in fake.models]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with fake.lock:
                fake.requests.append(body)
                fake.authorizations.append(self.headers.get("Authorization"))
            self._send(*fake.respond(body))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    fake.url = f"http://127.0.0.1:{server.server_port}/v1"
    yield fake
    server.shutdown()
    server.server_close()
