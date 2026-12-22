"""The only thing a sandbox can reach: a narrow door to LiteLLM.

It passes chat requests for the two models under test and adds the API key
itself, so the key never enters a sandbox. Everything else gets a 403.
"""

import http.client
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = ("litellm", 4000)
KEY = open("/run/litellm.key").read().strip()
ALLOWED = set(sys.argv[1:])


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            model = json.loads(body).get("model")
        except (ValueError, AttributeError):
            model = None
        if self.path != "/v1/chat/completions" or model not in ALLOWED:
            self.send_error(403)
            return
        upstream = http.client.HTTPConnection(*UPSTREAM, timeout=3600)
        upstream.request(
            "POST",
            self.path,
            body,
            {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"},
        )
        response = upstream.getresponse()
        self.send_response(response.status)
        self.send_header(
            "Content-Type", response.getheader("Content-Type", "application/json")
        )
        self.end_headers()  # HTTP/1.0: the body ends when the connection closes
        while chunk := response.read1(65536):
            self.wfile.write(chunk)
            self.wfile.flush()
        upstream.close()

    def do_GET(self):
        self.send_error(403)


ThreadingHTTPServer(("0.0.0.0", 4000), Handler).serve_forever()
