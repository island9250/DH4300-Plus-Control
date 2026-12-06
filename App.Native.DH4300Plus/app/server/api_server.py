#!/usr/bin/env python3
"""Opt-in loopback HTTP endpoint, kept only for local debugging.

Production traffic goes through the fnOS gateway (app/ui/api.cgi), which runs
under nginx with the NAS login session. This listener is started only when the
daemon sees DH4300_LOCAL_API=1, is bound to 127.0.0.1, and demands the shared
token from var/run/api.token. The Host header must be loopback so a page in a
browser on the NAS cannot reach it through DNS rebinding.
"""
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import service

MAX_BODY = 65536
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dh4300-local"
    sys_version = ""

    def _json(self, status, payload):
        blob = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def _reject(self, status, message):
        # The body was not consumed, so keep-alive would desync the next request.
        self.close_connection = True
        self._json(status, {"ok": False, "error": message})

    def _host_is_loopback(self):
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True
        if host.startswith("["):
            return host.split("]", 1)[0] + "]" in LOOPBACK_HOSTS
        return host.rsplit(":", 1)[0] in LOOPBACK_HOSTS

    def _handle(self, method):
        parsed = urlparse(self.path)
        if not self._host_is_loopback():
            self._reject(403, "forbidden host")
            return
        token = getattr(self.server, "token", "")
        if token and not hmac.compare_digest(self.headers.get("X-DH4300-Token", ""), token):
            self._reject(401, "unauthorized")
            return
        if method != "GET":
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._reject(415, "content-type must be application/json")
                return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            self._reject(413, "body too large")
            return
        body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        status, data = service.dispatch(method, parsed.path, parsed.query, body,
                                        self.headers.get("X-Request-ID", ""))
        self._json(status, data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def log_message(self, fmt, *args):
        return


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve_thread(port=25089, host="127.0.0.1", token=""):
    server = Server((host, port), Handler)
    server.token = token
    thread = threading.Thread(target=server.serve_forever, name="api-http", daemon=True)
    thread.start()
    return server
