"""Loopback Decision fixture for one dedicated arena. Supply a seed and point only its client here."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import random


def choices(request, rng):
    answers = {}
    for key, question in request.get("questions", {}).items():
        options = list(question.get("criteria") or {})
        if options:
            answers[key] = {"choice": rng.choice(options)}
    return answers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    model = f"uniform-{args.seed}"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answers = choices(request, rng)
            encoded = json.dumps({"model": model, "answers": answers}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/v1/systemone", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
