"""Automated checks. They start the real HTTP server on a free port with a temporary database.

    python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = tempfile.mkdtemp()
os.environ["MALL_DB"] = os.path.join(TMP, "test.sqlite")

import seed  # noqa: E402
import server  # noqa: E402
import store  # noqa: E402

A = "alpha-test-token-001"
B = "beta-test-token-002"


def call(base, method, path, token=None, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as r:
            payload = r.read().decode()
            return r.status, (json.loads(payload) if r.headers["Content-Type"].startswith("application/json") else payload)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server("127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        seed.store.seed(reset=True)

    def api(self, *a, **k):
        return call(self.base, *a, **k)

    def stock(self, token):
        self.api("POST", "/products", token, {"sku": "TSHIRT", "name": "T-Shirt", "price_cents": 1500, "discount_percent": 10})
        self.api("POST", "/products", token, {"sku": "SOCKS", "name": "Socks", "price_cents": 500})

    # ---- authentication
    def test_web_page_is_served_without_token(self):
        with urllib.request.urlopen(self.base + "/") as r:
            html = r.read().decode()
            self.assertEqual(r.status, 200)
            self.assertTrue(r.headers["Content-Type"].startswith("text/html"))
        self.assertIn("MallReceipts", html)
        # the page itself holds no shop data, the data calls still need a token
        self.assertEqual(self.api("GET", "/products")[0], 401)

    def test_missing_and_wrong_token(self):
        self.assertEqual(self.api("GET", "/me")[0], 401)
        self.assertEqual(self.api("GET", "/me", "not-a-real-token")[0], 401)
        self.assertEqual(self.api("GET", "/health")[0], 200)

    # ---- normal use and arithmetic
    def test_receipt_totals(self):
        self.stock(A)
        st, rc = self.api("POST", "/receipts", A, {"items": [{"sku": "TSHIRT", "qty": 2}, {"sku": "SOCKS", "qty": 3}], "extra_discount_percent": 5})
        self.assertEqual(st, 201)
        # gross 3000 + 1500 = 4500; product discount 300; net 4200; extra 5% = 210; taxable 3990; tax 10% = 399; total 4389
        self.assertEqual(rc["subtotal_cents"], 4500)
        self.assertEqual(rc["item_discount_cents"], 300)
        self.assertEqual(rc["extra_discount_cents"], 210)
        self.assertEqual(rc["tax_cents"], 399)
        self.assertEqual(rc["total_cents"], 4389)
        st, text = self.api("GET", f"/receipts/{rc['id']}/text", A)
        self.assertEqual(st, 200)
        self.assertIn("43.89", text)

    def test_both_tenants_work_on_own_data(self):
        for token in (A, B):
            self.stock(token)
            st, rc = self.api("POST", "/receipts", token, {"items": [{"sku": "SOCKS", "qty": 1}]})
            self.assertEqual(st, 201)
            self.assertEqual(self.api("GET", f"/receipts/{rc['id']}", token)[0], 200)
        self.assertEqual(len(self.api("GET", "/receipts", A)[1]), 1)
        self.assertEqual(len(self.api("GET", "/receipts", B)[1]), 1)

    def test_client_cannot_choose_prices_or_tenant(self):
        self.stock(A)
        st, rc = self.api("POST", "/receipts", A, {"tenant_id": 2, "items": [{"sku": "SOCKS", "qty": 1, "price_cents": 1}]})
        self.assertEqual(st, 201)
        self.assertEqual(rc["shop"], "Alpha Fashion")
        self.assertEqual(rc["items"][0]["unit_price_cents"], 500)

    # ---- tenant isolation
    def test_isolation(self):
        self.stock(B)
        _, rc = self.api("POST", "/receipts", B, {"items": [{"sku": "TSHIRT", "qty": 1}]})
        before = self.api("GET", f"/receipts/{rc['id']}", B)
        for path in (f"/receipts/{rc['id']}", f"/receipts/{rc['id']}/text"):
            st, body = self.api("GET", path, A)
            self.assertEqual(st, 404)
            self.assertNotIn("Beta", json.dumps(body))
        self.assertEqual(self.api("GET", "/receipts", A)[1], [])
        self.assertEqual(self.api("GET", "/receipts/999999", A)[0], 404)  # same answer as a real foreign id
        self.assertEqual(self.api("GET", f"/receipts/{rc['id']}", B), before)

    def test_products_are_private(self):
        self.stock(B)
        self.assertEqual(self.api("GET", "/products", A)[1], [])
        st, _ = self.api("POST", "/receipts", A, {"items": [{"sku": "TSHIRT", "qty": 1}]})
        self.assertEqual(st, 422)  # A cannot sell B's product

    # ---- plan limit
    def test_plan_limit(self):
        self.stock(A)
        self.stock(B)
        line = {"items": [{"sku": "SOCKS", "qty": 1}]}
        for _ in range(5):
            self.assertEqual(self.api("POST", "/receipts", A, line)[0], 201)
        st, body = self.api("POST", "/receipts", A, line)
        self.assertEqual(st, 429)
        self.assertEqual((body["error"], body["limit"], body["used"]), ("plan_limit_reached", 5, 5))
        self.assertEqual(len(self.api("GET", "/receipts", A)[1]), 5)
        self.assertEqual(self.api("GET", "/me", A)[1]["receipts_this_month"], 5)
        for _ in range(6):
            self.assertEqual(self.api("POST", "/receipts", B, line)[0], 201)

    def test_plan_limit_under_concurrency(self):
        self.stock(A)
        line = {"items": [{"sku": "SOCKS", "qty": 1}]}
        with ThreadPoolExecutor(12) as pool:
            codes = list(pool.map(lambda _: self.api("POST", "/receipts", A, line)[0], range(12)))
        self.assertEqual(codes.count(201), 5)
        self.assertEqual(codes.count(429), 7)
        self.assertEqual(len(self.api("GET", "/receipts", A)[1]), 5)

    # ---- validation
    def test_bad_input(self):
        self.stock(A)
        self.assertEqual(self.api("POST", "/receipts", A, raw=b"{not json")[0], 400)
        self.assertEqual(self.api("POST", "/receipts", A, {"items": []})[0], 422)
        self.assertEqual(self.api("POST", "/receipts", A, {"items": [{"sku": "SOCKS", "qty": 0}]})[0], 422)
        self.assertEqual(self.api("POST", "/receipts", A, {"items": [{"sku": "NOPE", "qty": 1}]})[0], 422)
        self.assertEqual(self.api("POST", "/receipts", A, {"items": [{"sku": "SOCKS", "qty": 1}], "extra_discount_percent": 90})[0], 422)
        self.assertEqual(self.api("POST", "/products", A, {"sku": "SOCKS", "name": "Dup", "price_cents": 1})[0], 409)
        self.assertEqual(self.api("POST", "/products", A, {"sku": "X", "name": "Neg", "price_cents": -5})[0], 422)
        self.assertEqual(self.api("GET", "/receipts", A)[1], [])  # nothing was stored by the failed attempts
        self.assertEqual(self.api("DELETE", "/receipts/1", A)[0], 405)
        self.assertEqual(self.api("GET", "/nothing", A)[0], 404)


if __name__ == "__main__":
    unittest.main()
