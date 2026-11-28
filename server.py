"""HTTP API of MallReceipts (standard library only)."""
import json
import os
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import store

MAX_BODY = 64 * 1024
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")


class Handler(BaseHTTPRequestHandler):
    server_version = "MallReceipts/1.0"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt, *args):  # replaced by our own one-line log
        pass

    def send_body(self, status, body, content_type):
        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, payload):
        self.send_body(status, (json.dumps(payload) + "\n").encode(), "application/json")

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise store.ApiError(411, "length_required", "Content-Length header is required")
        if length < 0 or length > MAX_BODY:
            raise store.ApiError(413, "too_large", f"Body must be at most {MAX_BODY} bytes")
        try:
            return json.loads(self.rfile.read(length) or b"null")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise store.ApiError(400, "bad_json", "Body is not valid JSON")

    def authenticate(self, db):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer ") or not 8 <= len(header) <= 200:
            raise store.ApiError(401, "unauthorized", "Send the API token as 'Authorization: Bearer <token>'")
        tenant = store.tenant_for_token(db, header[7:].strip())
        if tenant is None:
            raise store.ApiError(401, "unauthorized", "Unknown or invalid API token")
        return tenant

    # -- routing ----------------------------------------------------------
    def dispatch(self, method):
        self._status = 0
        self._tenant = "-"
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            if path == "/health":
                if method != "GET":
                    raise store.ApiError(405, "method_not_allowed", "Use GET")
                return self.send_json(200, {"status": "ok"})
            if path == "/" and method == "GET":
                with open(PAGE, "rb") as f:
                    return self.send_body(200, f.read(), "text/html; charset=utf-8")
            db = store.connect()
            try:
                tenant = self.authenticate(db)
                self._tenant = tenant["name"]
                self.route(db, tenant, method, path)
            finally:
                db.close()
        except store.ApiError as e:
            self.send_json(e.status, {"error": e.code, "message": e.message, **e.extra})
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self.send_json(500, {"error": "internal_error", "message": "Something went wrong"})
        finally:
            print(f"{method} {path} -> {self._status} tenant={self._tenant}", flush=True)

    def route(self, db, tenant, method, path):
        tid = tenant["id"]
        if path == "/me" and method == "GET":
            return self.send_json(200, store.usage(db, tenant))
        if path == "/products":
            if method == "GET":
                return self.send_json(200, store.list_products(db, tid))
            if method == "POST":
                return self.send_json(201, store.add_product(db, tid, self.read_json()))
        elif path == "/receipts":
            if method == "GET":
                return self.send_json(200, store.list_receipts(db, tenant))
            if method == "POST":
                return self.send_json(201, store.create_receipt(db, tenant, self.read_json()))
        else:
            m = re.fullmatch(r"/receipts/(\d{1,12})(/text)?", path)
            if m and method == "GET":
                receipt = store.get_receipt(db, tenant, int(m.group(1)))
                if m.group(2):
                    return self.send_body(200, store.render_text(receipt).encode(), "text/plain; charset=utf-8")
                return self.send_json(200, receipt)
            if not m:
                raise store.ApiError(404, "not_found", "Unknown endpoint")
        raise store.ApiError(405, "method_not_allowed", f"{method} is not supported here")

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")


def make_server(host, port):
    store.init_db()
    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    host = os.environ.get("MALL_HOST", "0.0.0.0")
    port = int(os.environ.get("MALL_PORT", "8080"))
    print(f"MallReceipts listening on {host}:{port}, database {store.db_path()}", flush=True)
    make_server(host, port).serve_forever()
