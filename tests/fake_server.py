#!/usr/bin/env python3
"""A fake FastFlowLM chat server for testing lib/chat.py without the NPU.

Usage: fake_server.py <port|auto> [tokens per second] [tokens per answer] [prefill seconds]

Listens on 127.0.0.1 only and answers POST /v1/chat/completions with server-sent events shaped
like FastFlowLM 1.0.9's (src/server/streaming_ostream_openai.hpp): one chunk per token with
"delta": {"role": "assistant", "content": ...}, then a final chunk with "content": null, a
finish_reason and a "usage" block (decoding_speed_tps, completion_tokens, ...), then [DONE].
Chunked transfer encoding, as the proxy on 52625 sends it.

What it answers depends on the last user message:
  "think ..."  streams a few reasoning_content tokens first (like --think)
  "error"      HTTP 500 with FastFlowLM's {"error": {...}} body
  "midfail"    a few tokens, then an error chunk in the stream (ModelRequestError)
  "jsonerr"    HTTP 200 with a plain JSON error body instead of a stream
  "wide"       CJK, emoji, a long URL, a list and a code block
  anything else: plain English prose
Standard library only. Never run it on 52625 or 6669.
"""

import http.server
import json
import random
import sys
import time

PROSE = (
    "A neural processing unit is a small accelerator built for the matrix arithmetic that "
    "neural networks spend most of their time on. Instead of running every multiply on the CPU, "
    "the work goes to an array of tiles that each hold their own memory, so data moves less and "
    "the chip draws far less power for the same answer. On this laptop the NPU sits next to the "
    "CPU and the integrated GPU, and it can run speech recognition or a small language model "
    "while the rest of the machine stays cool and quiet.\n\n"
)
WIDE = (
    "Here is a mixed answer.\n"
    "- First item in a list that is long enough to wrap onto a second line at forty columns.\n"
    "- 日本語のテキストも正しく折り返されるべきです。全角文字は二列を使います。\n"
    "12. A numbered item, with an emoji 🚀 and accents: café, naïve, résumé.\n"
    "See https://example.com/a/very/long/path/that/does/not/fit/on/one/line/at/all?query=1 for more.\n"
    "```\n"
    "def hello(name):\n"
    "    print(f\"hello {name}, this line of code is rather long and will need to wrap\")\n"
    "```\n"
    "Done.\n"
)


def tokens_of(text):
    # Model-like pieces of 1 to 4 characters, so chunk boundaries land inside words as they do
    # with real tokenizers.
    out, i = [], 0
    while i < len(text):
        n = 1 + (i * 7 + 3) % 4
        out.append(text[i:i + n])
        i += n
    return out


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    rate = 25.0
    count = 400
    prefill = 0.6

    def log_message(self, *args):
        pass

    def chunk(self, data):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def event(self, obj):
        self.chunk(b"data: " + json.dumps(obj).encode() + b"\n\n")

    def plain(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.plain(404, {"error": {"message": "not found", "code": 404}})
        length = int(self.headers.get("Content-Length") or 0)
        request = json.loads(self.rfile.read(length) or b"{}")
        model = request.get("model", "fake")
        messages = request.get("messages") or []
        last = messages[-1]["content"] if messages else ""
        if model.split(":")[0].endswith("-flash") and any(m.get("role") == "assistant" for m in messages):
            return self.plain(400, {"error": {"message": "flash models are single-turn",
                                              "type": "model_error", "code": 400}})
        if last.startswith("error"):
            return self.plain(500, {"error": {"message": "Failed to load model!",
                                              "type": "model_error", "code": 500}})
        if last.startswith("jsonerr"):
            return self.plain(200, {"error": {"message": "Max length reached!",
                                              "type": "model_error", "code": 400}})

        if last.startswith("wide"):
            pieces = tokens_of(WIDE)
        else:
            pieces = tokens_of(PROSE)
            pieces = (pieces * (self.count // len(pieces) + 1))[:self.count]
        thinking = tokens_of("The user asks a question. I should answer briefly and clearly.") \
            if last.startswith("think") else []

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        base = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": int(time.time()),
                "model": model}
        time.sleep(self.prefill)
        start = time.monotonic()
        step = 1.0 / self.rate
        sent = 0
        try:
            for kind, piece in [("reasoning_content", p) for p in thinking] + [("content", p) for p in pieces]:
                # Paced against the clock, so the rate holds whatever the client does.
                delay = start + sent * step - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                if last.startswith("midfail") and sent == 20:
                    self.event({"error": {"message": "Model request failed", "type": "model_error", "code": 500}})
                    break
                self.event({**base, "choices": [{"index": 0, "delta": {"role": "assistant", kind: piece},
                                                 "finish_reason": None}]})
                sent += 1
            else:
                elapsed = max(time.monotonic() - start, 1e-6)
                self.event({**base, "choices": [{"index": 0, "delta": {"content": None}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 12, "completion_tokens": sent, "total_tokens": sent + 12,
                                      "prefill_speed_tps": 400.0, "decoding_speed_tps": sent / elapsed}})
            self.chunk(b"data: [DONE]\n\n")
            self.chunk(b"")
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client stopped the answer (Ctrl+C)


def main():
    # "auto" takes the first free port from a random start between 47000 and 49000, and prints it.
    auto = sys.argv[1] == "auto"
    ports = [random.randrange(47000, 49000)] if auto else [int(sys.argv[1])]
    Handler.rate = float(sys.argv[2]) if len(sys.argv) > 2 else 25.0
    Handler.count = int(sys.argv[3]) if len(sys.argv) > 3 else 400
    Handler.prefill = float(sys.argv[4]) if len(sys.argv) > 4 else 0.6
    for _ in range(200):
        port = ports[-1]
        if port in (52625, 6669) or port <= 40000:
            sys.exit("use a free port above 40000")
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            if not auto:
                raise
            ports.append(47000 + (port - 47000 + 1) % 2000)
    else:
        sys.exit("no free port")
    print(port, flush=True)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
