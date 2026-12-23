"""The only thing a sandbox can reach: a narrow door to LiteLLM.

It passes chat requests for the two models under test, adds the API key itself
(so the key never enters a sandbox) and imposes the output limit. Everything else
gets a 403. Each request's settings (not its text) are logged, to show what
actually reaches the model.

It listens on a Unix socket, because the sandboxes have no network.

    proxy.py LITELLM_HOST:PORT MAX_TOKENS MODEL...
"""

import http.client
import json
import socketserver
import sys
from http.server import BaseHTTPRequestHandler

UPSTREAM = sys.argv[1]
KEY = open("/run/litellm.key").read().strip()
MAX_TOKENS = int(sys.argv[2])
ALLOWED = set(sys.argv[3:])


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            request = json.loads(body)
            model = request.get("model")
        except (ValueError, AttributeError):
            model = None
        if self.path != "/v1/chat/completions" or model not in ALLOWED:
            self.send_error(403)
            return
        sent = {k: v for k, v in request.items() if k not in ("messages", "tools")}
        replies = [m for m in request.get("messages") or [] if m.get("role") == "assistant"]
        sent["past_replies"] = len(replies)
        sent["past_replies_with_reasoning"] = sum(
            bool(m.get("reasoning_content")) for m in replies
        )
        print(json.dumps(sent), flush=True)
        request.pop("max_completion_tokens", None)
        request["max_tokens"] = MAX_TOKENS
        body = json.dumps(request).encode()
        upstream = http.client.HTTPConnection(UPSTREAM, timeout=3600)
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

    def log_message(self, *_):  # the default expects a network address
        pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


Server("/run/proxy/proxy.sock", Handler).serve_forever()
