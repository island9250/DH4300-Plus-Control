#!/usr/bin/env python3
"""fnOS CGI: serve the bundled static web UI."""
import os
import sys

APP_NAME = "App.Native.DH4300Plus"
APP_ROOT = os.environ.get("TRIM_APPDEST") or os.environ.get("APP_ROOT") or "/var/apps/" + APP_NAME
CANDIDATES = [os.path.join(APP_ROOT, "www"), os.path.join(APP_ROOT, "target", "www")]
BASE = next((d for d in CANDIDATES if os.path.isfile(os.path.join(d, "index.html"))), CANDIDATES[0])
BASE_REAL = os.path.realpath(BASE)
MIMES = {
    "html": "text/html; charset=utf-8", "htm": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8", "js": "application/javascript; charset=utf-8",
    "json": "application/json; charset=utf-8", "png": "image/png",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
    "ico": "image/x-icon", "svg": "image/svg+xml",
    "woff": "font/woff", "woff2": "font/woff2",
}
# The UI is a static page with one external script; no inline JS, no eval, no
# third-party origins. Inline style attributes are used by the renderer.
# No frame-ancestors on purpose: fnOS serves the desktop on :443/:5667 and may
# embed the app from the other port, which SAMEORIGIN would turn into a blank
# frame. Writes are individually confirmed (power uses a single-use nonce).
CSP = ("default-src 'self'; img-src 'self' data: blob:; "
       "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'")
# same-origin, not no-referrer: the API's origin check falls back to Referer
# when the gateway has rewritten Host to localhost (it does), so the page must
# be allowed to send it. Cross-origin navigations still get no referrer.
REFERRER_POLICY = "same-origin"
CSP = ("default-src 'self'; img-src 'self' data: blob:; "
       "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'")


def emit(status, mime, payload=b"", body=None):
    headers = [
        "Status: %s" % status,
        "Content-Type: %s" % mime,
        "Cache-Control: no-cache",
        "X-Content-Type-Options: nosniff",
        "Referrer-Policy: " + REFERRER_POLICY,
        "Content-Length: %d" % len(payload),
    ]
    if mime.startswith("text/html"):
        headers.append("Content-Security-Policy: " + CSP)
    out = sys.stdout.buffer
    out.write(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
    out.write(payload if body is None else body)
    out.flush()


def main():
    method = (os.environ.get("REQUEST_METHOD") or "GET").upper()
    if method not in ("GET", "HEAD"):
        emit("405 Method Not Allowed", "text/plain; charset=utf-8", b"Method Not Allowed")
        return
    uri = os.environ.get("REQUEST_URI") or os.environ.get("DOCUMENT_URI") or ""
    uri = uri.split("?", 1)[0]
    rel = "/index.html"
    if "index.cgi" in uri:
        rel = uri.split("index.cgi", 1)[1] or "/index.html"
    if not rel.startswith("/"):
        rel = "/" + rel
    if rel == "/":
        rel = "/index.html"
    if ".." in rel or "\x00" in rel:
        emit("400 Bad Request", "text/plain; charset=utf-8", b"Bad Request")
        return
    target = os.path.realpath(os.path.join(BASE, rel.lstrip("/")))
    if not (target == BASE_REAL or target.startswith(BASE_REAL + os.sep)):
        emit("400 Bad Request", "text/plain; charset=utf-8", b"Bad Request")
        return
    if not os.path.isfile(target):
        emit("404 Not Found", "text/plain; charset=utf-8", ("404 Not Found: " + rel).encode("utf-8"))
        return
    ext = target.rsplit(".", 1)[-1].lower() if "." in target else ""
    mime = MIMES.get(ext)
    if not mime:
        # Never serve a file type that is not part of the UI bundle.
        emit("404 Not Found", "text/plain; charset=utf-8", b"Not Found")
        return
    try:
        with open(target, "rb") as fh:
            payload = fh.read()
    except OSError:
        emit("500 Internal Server Error", "text/plain; charset=utf-8", b"Read failed")
        return
    emit("200 OK", mime, payload, b"" if method == "HEAD" else None)


if __name__ == "__main__":
    main()
