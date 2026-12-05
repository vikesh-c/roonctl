#!/usr/bin/env python3
"""Minimal OpenAI-compatible HTTP stub for the skill-load proofs.

Standard library only. It answers ``POST /v1/chat/completions`` (streaming or
not) and ``GET /v1/models``, and records every request body to ``--record`` as
one JSON object per line. The recorded body is the evidence: the harness's own
system prompt is inside it, so a grep for the skill name proves the harness
loaded the skill.

It never talks to a model provider and needs no API key.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _completion(model: str, content: str, stream: bool) -> bytes:
    now = int(time.time())
    if stream:

        def chunk(delta: dict, finish: str | None) -> bytes:
            payload = {
                "id": "chatcmpl-skill-load-stub",
                "object": "chat.completion.chunk",
                "created": now,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            return b"data: " + json.dumps(payload).encode() + b"\n\n"

        return b"".join(
            (
                chunk({"role": "assistant", "content": ""}, None),
                chunk({"content": content}, None),
                chunk({}, "stop"),
                b"data: [DONE]\n\n",
            )
        )
    payload = {
        "id": "chatcmpl-skill-load-stub",
        "object": "chat.completion",
        "created": now,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    return json.dumps(payload).encode()


class Handler(BaseHTTPRequestHandler):
    server_version = "SkillLoadStub/1.0"

    def log_message(self, format: str, *args: object) -> None:  # silence access logs
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.rstrip("/") in ("/v1/models", "/models"):
            body = json.dumps(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": "skill-load-proof",
                            "object": "model",
                            "created": 0,
                            "owned_by": "stub",
                        }
                    ],
                }
            ).encode()
            self._send(200, body, "application/json")
        else:
            self._send(404, b'{"error":"not found"}', "application/json")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            request = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            request = {"_unparsed": raw.decode("utf-8", "replace")}
        with (
            self.server.record_lock,
            open(  # type: ignore[attr-defined]
                self.server.record_path,
                "a",
                encoding="utf-8",  # type: ignore[attr-defined]
            ) as fh,
        ):
            fh.write(json.dumps({"path": self.path, "body": request}) + "\n")

        if self.path.rstrip("/") not in ("/v1/chat/completions", "/chat/completions"):
            self._send(404, b'{"error":"not found"}', "application/json")
            return
        stream = bool(request.get("stream"))
        model = str(request.get("model") or "skill-load-proof")
        body = _completion(model, "SKILL-LOAD-PROOF-OK", stream)
        if stream:
            self._send(200, body, "text/event-stream")
        else:
            self._send(200, body, "application/json")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", required=True, help="JSONL file for request bodies")
    parser.add_argument("--port-file", required=True, help="file to receive the chosen port")
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, 0), Handler)
    server.record_path = args.record  # type: ignore[attr-defined]
    server.record_lock = threading.Lock()  # type: ignore[attr-defined]
    with open(args.port_file, "w", encoding="utf-8") as fh:
        fh.write(str(server.server_address[1]))
    server.serve_forever()


if __name__ == "__main__":
    main()
