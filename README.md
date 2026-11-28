# MallReceipts

A small multi-tenant service for shops in a shopping mall. Each shop (tenant) keeps its own product list and rings up sales through the same running application. The server works out the prices, product discounts, an extra discount, tax and the total, stores the receipt, and can return it as JSON or as a printable text receipt.

Made for Cloud Computing Practical Works 5 and 6 (ITMO). All data is synthetic.

## How it works

* One shared application and one SQLite database. Every row that belongs to a shop has a `tenant_id`.
* Each shop has an API token. The server hashes the token, looks it up and gets the tenant from that. The tenant never comes from the request body or the URL.
* Every query on shop data filters by that tenant id. A receipt that belongs to another shop is answered with `404`, the same as a receipt that does not exist.
* Plans: **Basic** allows 5 receipts per calendar month (UTC), **Premium** allows 20. Creating a receipt uses one unit of the allowance. At the limit the server answers `429 plan_limit_reached` and stores nothing. The count and the insert happen in one `BEGIN IMMEDIATE` transaction, so parallel requests cannot go over the limit.
* Prices are calculated on the server from the product table (the client only sends SKU and quantity). Money is stored as whole cents.

Calculation order: line price x quantity, minus the product discount (per line), minus the extra discount on the receipt (0 to 30 percent), plus tax (10 percent by default), rounded half up to the cent.

## Test tenants

| Shop | Plan | Limit | API token (test only) |
| --- | --- | --- | --- |
| Alpha Fashion (A) | Basic | 5 receipts per month | `alpha-test-token-001` |
| Beta Electronics (B) | Premium | 20 receipts per month | `beta-test-token-002` |

## Build and run

Needs Docker and curl. Run these from the project folder:

```bash
bash run.sh build      # docker build from source, prints the image ID
bash run.sh up         # starts the container on 127.0.0.1:8080 with a data volume
bash run.sh seed       # creates the two test shops and their tokens
```

The same commands without the helper script:

```bash
docker build -t mallreceipts:1 .
docker volume create mallreceipts-data
docker run -d --name mallreceipts -p 127.0.0.1:8080:8080 \
  --mount type=volume,src=mallreceipts-data,dst=/data mallreceipts:1
docker exec mallreceipts python seed.py
```

Stop with `bash run.sh down` (the data volume stays). `bash run.sh reset` deletes products and receipts for a fresh demo.

## Web page

After `bash run.sh up` and `bash run.sh seed`, open http://127.0.0.1:8080/ in a browser. Sign in with a shop token (for example `alpha-test-token-001`), add products, make a receipt and watch the plan counter. The page uses the same API as the curl examples below.

## Making requests as each tenant

```bash
A=alpha-test-token-001
B=beta-test-token-002
BASE=http://127.0.0.1:8080

# who am I and how much of my plan is used
curl -s $BASE/me -H "Authorization: Bearer $A"

# add a product (price in cents, optional discount percent)
curl -s -X POST $BASE/products -H "Authorization: Bearer $A" -H 'Content-Type: application/json' \
  -d '{"sku":"TSHIRT","name":"T-Shirt","price_cents":1500,"discount_percent":10}'

# ring up a sale
curl -s -X POST $BASE/receipts -H "Authorization: Bearer $A" -H 'Content-Type: application/json' \
  -d '{"items":[{"sku":"TSHIRT","qty":2}],"extra_discount_percent":5}'

# read it back (JSON, or the printable text version)
curl -s $BASE/receipts/1 -H "Authorization: Bearer $A"
curl -s $BASE/receipts/1/text -H "Authorization: Bearer $A"
```

| Method and path | What it does |
| --- | --- |
| `GET /health` | Liveness check, no token needed |
| `GET /me` | Shop name, plan, limit and receipts used this month |
| `GET /products`, `POST /products` | List or add products of the calling shop |
| `POST /receipts` | Create a receipt (counts against the plan) |
| `GET /receipts` | The 50 latest receipts of the calling shop |
| `GET /receipts/{id}`, `GET /receipts/{id}/text` | One receipt as JSON or as text |

Status codes: `201` created, `200` ok, `400` bad JSON, `401` missing or unknown token, `404` not found (including other shops' receipts), `409` duplicate SKU, `422` invalid field or unknown SKU, `429` plan limit reached.

## Acceptance checks

```bash
bash run.sh reset      # start from empty data
bash run.sh demo       # runs the three checks with curl and saves the output in evidence/
```

The demo prints every request and response and ends with a table of expected against actual results:

1. **Normal use.** A and B each add products and create a receipt on their own data.
2. **Tenant isolation.** B creates a receipt and reads it. A asks for the same id with A's token and gets `404`. B reads it again and it is unchanged.
3. **Plan limit.** A creates receipts up to 5, the sixth gets `429` and A's count stays at 5. B's sixth receipt succeeds.

Unit tests (they start the real server on a temporary database):

```bash
bash run.sh test                      # inside a container
python3 -m unittest discover -s tests -v   # or directly on the host
```

## Files

| File | Purpose |
| --- | --- |
| `server.py` | HTTP API, authentication, routing, serves the web page |
| `static/index.html` | The simple web page (sign in, products, receipts, plan usage) |
| `store.py` | Database schema, tenant-scoped queries, plan limit, receipt calculation |
| `seed.py` | Creates the test shops and tokens |
| `Dockerfile` | Image built from `python:3.12-slim`, runs as a non-root user, data in `/data` |
| `run.sh`, `demo.sh` | Helper commands and the acceptance demo |
| `tests/test_api.py` | Automated tests |

## Limits of this prototype

No payment integration, no user accounts or token rotation (tokens are fixed test credentials), no HTTPS (it is meant to run on localhost), and the receipt text is a plain format. SQLite is enough for one container; a larger deployment would use a server database.


## Screenshots

Build and start in Docker:

![Docker build and run](screenshots/docker-build-and-run.png)

Sign in page:

![Login page](screenshots/login-page.png)

Check 1, normal use. A receipt with product discount, extra discount and tax:

![Receipt created](screenshots/receipt-created.png)

Check 3, plan limit. The 6th receipt on the Basic plan is refused:

![Plan limit reached](screenshots/plan-limit.png)

Check 2, tenant isolation. Shop B sees only its own data:

![Other shop data](screenshots/other-shop-data.png)

Acceptance demo, all checks passed:

![Demo checks](screenshots/demo-checks.png)

Unit tests:

![Unit tests](screenshots/unit-tests.png)
