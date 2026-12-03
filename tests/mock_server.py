"""A tiny in-process OpenAI-compatible server used by the test suite."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


class MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.models_require_auth = False
        self.models_status = 200
        self.models_error = "models unavailable"
        self.chat_status = 200
        self.chat_error = "chat unavailable"
        self.chat_require_auth = False
        self.chat_expected_auth = ""
        self.chat_content_parts = False
        self.system_reject_once = False
        self.max_tokens_reject_once = False


class _Handler(BaseHTTPRequestHandler):
    server: "MockHTTPServer"

    def log_message(self, fmt, *args):  # noqa: N802 - stdlib hook
        return

    def _send(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _record(self, method: str, payload: Any = None) -> None:
        with self.server.state.lock:
            self.server.state.requests.append(
                {
                    "method": method,
                    "path": self.path,
                    "headers": dict(self.headers.items()),
                    "payload": payload,
                }
            )

    def do_GET(self):  # noqa: N802 - stdlib hook
        path = urlsplit(self.path).path.rstrip("/")
        self._record("GET")
        state = self.server.state

        if path != "/v1/models":
            self._send(404, {"error": {"message": "not found"}})
            return

        if state.models_require_auth and not self.headers.get("Authorization"):
            self._send(401, {"error": {"message": "missing api key"}})
            return

        if state.models_status != 200:
            self._send(
                state.models_status,
                {"error": {"message": state.models_error}},
            )
            return

        self._send(
            200,
            {
                "object": "list",
                "data": [
                    {
                        "id": "test-chat",
                        "object": "model",
                        "type": "chat",
                        "name": "Test Chat",
                    },
                    {
                        "id": "test-embed",
                        "object": "model",
                        "type": "embedding",
                        "name": "Test Embedding",
                    },
                    {
                        "id": "test-image",
                        "object": "model",
                        "type": "image",
                        "name": "Test Image",
                    },
                ],
            },
        )

    def do_POST(self):  # noqa: N802 - stdlib hook
        path = urlsplit(self.path).path.rstrip("/")
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = None
        self._record("POST", payload)
        state = self.server.state

        if path != "/v1/chat/completions":
            self._send(404, {"error": {"message": "not found"}})
            return

        if state.chat_require_auth and self.headers.get(
            "Authorization"
        ) != f"Bearer {state.chat_expected_auth}":
            self._send(401, {"error": {"message": "invalid chat key"}})
            return

        messages = (payload or {}).get("messages") or []

        if state.system_reject_once and messages and messages[0].get("role") == "system":
            state.system_reject_once = False
            self._send(
                400,
                {"error": {"message": "system role is not supported by this model"}},
            )
            return

        if state.max_tokens_reject_once and "max_tokens" in (payload or {}):
            state.max_tokens_reject_once = False
            self._send(
                400,
                {
                    "error": {
                        "message": (
                            "Unsupported parameter: max_tokens. Use "
                            "max_completion_tokens instead."
                        )
                    }
                },
            )
            return

        if state.chat_status != 200:
            self._send(
                state.chat_status,
                {"error": {"message": state.chat_error}},
            )
            return

        user_text = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                user_text = str(message.get("content") or "")
                break

        if state.chat_content_parts:
            content: Any = [
                {"type": "text", "text": "PART1 "},
                {"type": "text", "text": "PART2"},
            ]
        else:
            content = f"ENHANCED: {user_text}"

        self._send(
            200,
            {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ]
            },
        )


class MockHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    state: MockState


class MockOpenAIServer:
    def __init__(self) -> None:
        self.state = MockState()
        self.server = MockHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.state = self.state
        self.thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def models_url(self) -> str:
        return f"{self.base_url}/v1/models"

    def start(self) -> "MockOpenAIServer":
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="mock-openai",
            daemon=True,
        )
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        if self.thread:
            self.thread.join(timeout=5)

    def __enter__(self) -> "MockOpenAIServer":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the mock OpenAI server.")
    parser.add_argument("--port", type=int, default=8198)
    parser.add_argument(
        "--require-chat-key",
        default="",
        help="Require this bearer token for chat completions.",
    )
    args = parser.parse_args()

    server = MockHTTPServer(("127.0.0.1", args.port), _Handler)
    server.state = MockState()
    server.state.chat_require_auth = bool(args.require_chat_key)
    server.state.chat_expected_auth = args.require_chat_key
    print(f"Mock OpenAI server on http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
