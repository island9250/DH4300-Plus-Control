#!/usr/bin/env python3
"""fnOS CGI: the only production entry point for the JSON API.

nginx terminates TLS and enforces the NAS login session before this script
runs, so the app never exposes a second listening port. Hardening on top of
that: POST must be JSON (a cross-site HTML form cannot send that without a
preflight), Origin / Sec-Fetch-Site must be same-origin when present, methods
are whitelisted and request ids are sanitised before they reach the log.
"""
import ipaddress
import json
import os
import re
import sys
import urllib.parse
import uuid

APP_NAME = "App.Native.DH4300Plus"
APP_ROOT = os.environ.get("TRIM_APPDEST") or os.environ.get("APP_ROOT") or "/var/apps/" + APP_NAME
for d in (os.path.join(APP_ROOT, "server"), os.path.join(APP_ROOT, "target", "server")):
    if os.path.isfile(os.path.join(d, "service.py")):
        sys.path.insert(0, d)
        break
else:
    sys.path.insert(0, os.path.join(APP_ROOT, "server"))

ALLOWED_METHODS = ("GET", "POST")
MAX_BODY = 65536
REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large",
           415: "Unsupported Media Type", 500: "Internal Server Error",
           503: "Service Unavailable"}


def api_path():
    for key in ("PATH_INFO", "REQUEST_URI", "REDIRECT_URL", "DOCUMENT_URI"):
        value = os.environ.get(key) or ""
        if not value:
            continue
        uri = value.split("?", 1)[0]
        if "api.cgi/" in uri:
            return "/" + uri.split("api.cgi/", 1)[1]
        if uri.endswith("api.cgi"):
            return "/"
        if uri.startswith("/"):
            return uri
    return "/"


def clean_request_id(raw):
    """Header value lands in logs and JSON: keep it short and inert."""
    return re.sub(r"[^A-Za-z0-9._-]", "", str(raw or ""))[:48] or "cgi-" + uuid.uuid4().hex[:12]


LOOPBACK_NAMES = frozenset(("localhost", "127.0.0.1", "::1", "0.0.0.0"))


def _hostname(raw):
    """'192.0.2.10:5666' / 'https://a.b/x' / '[::1]:443' -> host name."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if "//" not in raw:
        raw = "//" + raw
    try:
        return (urllib.parse.urlsplit(raw).hostname or "").lower()
    except ValueError:
        return ""


def _local_host(name):
    """True when the name can only refer to this machine.

    A hostile page always presents its own domain and DNS rebinding needs one
    too, so loopback names, single-label host names, *.local and bare IP
    literals stay trustworthy even when the proxy hides the real Host header.
    """
    if not name:
        return False
    if name in LOOPBACK_NAMES or name.endswith(".local"):
        return True
    if ":" in name or "." not in name:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def same_origin():
    """Reject writes that provably come from another site.

    fnOS proxies /cgi/ThirdParty with ``Host: localhost`` and does not forward
    Sec-Fetch-Site, so the Host header cannot anchor anything: comparing it
    with the browser's Origin reported every real write as cross-site. What is
    left, strongest first:

    * ``Sec-Fetch-Site: cross-site`` - the browser says so outright;
    * Origin equals a host name the request advertises;
    * Origin is a loopback / .local / single-label / IP literal, i.e. the
      ordinary "I opened the NAS by its address" case;
    * Origin equals the Referer, so the page really was served from there.

    A hostile cross-site write still cannot land: it needs a JSON content type
    plus the X-Request-ID header, both of which force a CORS preflight this CGI
    never answers, and a plain HTML form cannot send application/json (415).
    """
    site = (os.environ.get("HTTP_SEC_FETCH_SITE") or "").strip().lower()
    if site == "cross-site":
        return False
    if site == "same-origin":
        return True

    origin = (os.environ.get("HTTP_ORIGIN") or "").strip()
    if not origin or origin.lower() == "null":
        return True
    parts = urllib.parse.urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False
    o_host = (parts.hostname or "").lower()
    if not o_host:
        return False

    declared = set()
    for key in ("HTTP_HOST", "HTTP_X_FORWARDED_HOST", "HTTP_X_ORIGINAL_HOST",
                "HTTP_X_REAL_HOST", "SERVER_NAME"):
        name = _hostname(os.environ.get(key))
        if name:
            declared.add(name)
    if o_host in declared:
        return True
    if not declared or declared <= LOOPBACK_NAMES:
        # The gateway rewrote Host, so Origin cannot be cross-checked; fall
        # back to the shape of the source and to Referer.
        if _local_host(o_host):
            return True
        if _hostname(os.environ.get("HTTP_REFERER")) == o_host:
            return True
    return False


def log_blocked(request_id):
    """A 403 here means the UI cannot write: leave a trace with both sides."""
    try:
        from dh4300 import log as hwlog
        hwlog("WARN", "api.cross_site_blocked", "跨站写请求被拒绝",
              request_id=request_id,
              host=(os.environ.get("HTTP_HOST") or "")[:64],
              origin=(os.environ.get("HTTP_ORIGIN") or "")[:96],
              referer=(os.environ.get("HTTP_REFERER") or "")[:96],
              fwd_host=(os.environ.get("HTTP_X_FORWARDED_HOST") or "")[:64],
              server_name=(os.environ.get("SERVER_NAME") or "")[:64],
              site=(os.environ.get("HTTP_SEC_FETCH_SITE") or "")[:16])
    except Exception:
        pass


def blocked_reason():
    origin = (os.environ.get("HTTP_ORIGIN") or "").strip()
    return "跨站写请求已被拒绝（来源 %s）" % origin if origin else "跨站写请求已被拒绝"


def emit(status, data, request_id):
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
    headers = [
        "Status: %d %s" % (status, REASONS.get(status, "OK")),
        "Content-Type: application/json; charset=utf-8",
        "Cache-Control: no-store",
        "X-Content-Type-Options: nosniff",
        "X-Frame-Options: DENY",
        "Referrer-Policy: no-referrer",
        "Content-Security-Policy: default-src 'none'; frame-ancestors 'none'",
        "X-Request-ID: " + request_id,
        "Content-Length: %d" % len(payload),
    ]
    if status == 405:
        headers.append("Allow: GET, POST")
    out = sys.stdout.buffer
    out.write(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
    out.write(payload)
    out.flush()


def main():
    request_id = clean_request_id(os.environ.get("HTTP_X_REQUEST_ID"))
    method = (os.environ.get("REQUEST_METHOD") or "GET").upper()
    if method not in ALLOWED_METHODS:
        emit(405, {"ok": False, "error": "method not allowed", "request_id": request_id}, request_id)
        return
    if method == "POST":
        ctype = (os.environ.get("CONTENT_TYPE") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            emit(415, {"ok": False, "error": "content-type must be application/json",
                       "request_id": request_id}, request_id)
            return
        if not same_origin():
            log_blocked(request_id)
            emit(403, {"ok": False, "error": blocked_reason(), "request_id": request_id},
                 request_id)
            return
    try:
        length = int(os.environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if length < 0 or length > MAX_BODY:
        emit(413, {"ok": False, "error": "body too large", "request_id": request_id}, request_id)
        return
    body = sys.stdin.buffer.read(length).decode("utf-8", "replace") if length else ""
    try:
        from service import dispatch
        status, data = dispatch(method, api_path(), os.environ.get("QUERY_STRING") or "",
                                body, request_id)
    except Exception:  # keep the CGI response well-formed and opaque
        status, data = 500, {"ok": False, "error": "internal error", "request_id": request_id}
    emit(status, data, request_id)


if __name__ == "__main__":
    main()
