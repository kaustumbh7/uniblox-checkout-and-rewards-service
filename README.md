# Checkout and Rewards Service

A small ecommerce backend: products, carts, checkout, orders, a discount coupon
that becomes available after every *n*th order, and an admin report.

It is built with FastAPI, synchronous SQLAlchemy and PostgreSQL. The focus is on
staying correct when requests are retried and when customers check out at the
same time. The reasoning behind every design choice is in
[DECISIONS.md](DECISIONS.md).

## Prerequisites

Docker with Docker Compose. Nothing else needs to be installed locally.

## Run

```sh
docker compose up --build
```

This starts PostgreSQL, runs the database migrations, seeds five products and
serves the API on <http://localhost:8000>. Interactive API documentation is at
<http://localhost:8000/docs>.

Data is kept in the `pgdata` volume. To start again from an empty database, run
`docker compose down -v`.

To run two instances of the service against the same database:

```sh
docker compose --profile two-instances up --build
```

This also starts `api2` on <http://localhost:8001>. Both instances run the
migrations at start-up; an advisory lock makes them take turns. A cart created
through one instance can be checked out through the other. Stop both with
`docker compose --profile two-instances down`.

## Run the tests

```sh
docker compose run --rm --build tests
```

The test suite (114 tests) creates its own database, `shop_test`, and empties it
before each test. It starts the real application in a background thread and
sends real HTTP requests to it. The concurrency tests send many requests at the
same moment, so they really overlap inside PostgreSQL; four of them run a second
time with the requests split between that server and a second instance started
as a separate process. `tests/test_failures.py` holds row locks from its own
database connection to force a lock timeout and a deadlock, and forces an
unexpected exception mid-checkout. `tests/test_migrations.py` runs six
`alembic upgrade head` processes at once on a fresh database. The test
environment sets `REWARD_EVERY_NTH_ORDER=3` so that milestones are quick to
reach, and `LOCK_TIMEOUT_MS=1500` so that the timeout test is quick.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | set in `docker-compose.yml` | SQLAlchemy URL of the PostgreSQL database. |
| `REWARD_EVERY_NTH_ORDER` | `5` | *n*: a coupon can be generated after every *n*th order. Must be at least 1. |
| `REWARD_DISCOUNT_PERCENT` | `10` | *x*: the percentage discount of a newly generated coupon. Must be an integer from 1 to 100. |
| `LOCK_TIMEOUT_MS` | `5000` | How long a request waits for a database row lock before giving up with 503 `LOCK_TIMEOUT`, in milliseconds. Must be at least 1. |

To run with other values: `REWARD_EVERY_NTH_ORDER=3 docker compose up --build`.

## Endpoints

All amounts are integer cents. Every error uses the same shape:

```json
{"error": {"code": "INSUFFICIENT_STOCK", "message": "...", "details": {}}}
```

### Shop

| Method and path | Purpose | Success | Errors |
|---|---|---|---|
| `GET /products` | List products with price and stock. | 200 | |
| `POST /carts` | Create an empty cart. | 201 | |
| `GET /carts/{cart_id}` | View a cart with live prices, line totals, subtotal and per-line `available_stock` / `in_stock`. Optional `?coupon_code=` previews the discount; it reserves nothing. | 200 | 404 `CART_NOT_FOUND`; 422 `COUPON_NOT_FOUND`; 409 `COUPON_ALREADY_REDEEMED` |
| `PUT /carts/{cart_id}/items/{product_id}` body `{"quantity": 2}` | Add an item or set its quantity (1 to 1000). It sets the quantity rather than adding to it, so a retried request leaves the same cart. | 200 (cart) | 404 `CART_NOT_FOUND`, `PRODUCT_NOT_FOUND`; 409 `INSUFFICIENT_STOCK`, `CART_ALREADY_CHECKED_OUT`; 422 `VALIDATION_ERROR`; 503 `LOCK_TIMEOUT` |
| `DELETE /carts/{cart_id}/items/{product_id}` | Remove an item. Removing an item that is not in the cart also succeeds. | 204 | 404 `CART_NOT_FOUND`; 409 `CART_ALREADY_CHECKED_OUT`; 422 `VALIDATION_ERROR`; 503 `LOCK_TIMEOUT` |
| `POST /carts/{cart_id}/checkout` | Place the order (see below). | 201 (order); 200 on a replayed retry | 404 `CART_NOT_FOUND`; 409 `CART_ALREADY_CHECKED_OUT`, `INSUFFICIENT_STOCK`, `COUPON_ALREADY_REDEEMED`, `PRICE_CHANGED`; 422 `CART_EMPTY`, `COUPON_NOT_FOUND`, `IDEMPOTENCY_KEY_REUSED`, `VALIDATION_ERROR`; 503 `LOCK_TIMEOUT` |
| `GET /orders/{order_id}` | Retrieve an order with its lines and totals. | 200 | 404 `ORDER_NOT_FOUND` |

**Checkout request.** The header `Idempotency-Key` is required (1 to 255
characters, chosen by the client, for example a UUID). The body is
`{"expected_total_cents": 12345, "coupon_code": "SAVE10-..."}`, where
`coupon_code` is optional (1 to 64 characters after trimming spaces).
`expected_total_cents` is 0 to 2^63 − 1 and must equal the total the
customer was shown (from `GET /carts/{cart_id}`, with the same coupon). If the
current total differs, checkout returns 409 `PRICE_CHANGED` with the new
breakdown and changes nothing. Sending the same request again with the same key
after a success returns the original order with status 200 and the header
`Idempotent-Replayed: true`.

### Administrative

These routes are grouped under `/admin` and tagged `admin` in `/docs`.
Authentication is not implemented.

| Method and path | Purpose | Success | Errors |
|---|---|---|---|
| `POST /admin/coupons` | Generate a coupon for the earliest milestone (n, 2n, 3n, ... orders) that has been reached and has no coupon yet. | 201 (coupon) | 409 `NO_ELIGIBLE_MILESTONE`, with `orders_placed`, `every_nth_order` and `next_milestone` in `details` |
| `GET /admin/coupons` | List all coupons, ordered by milestone. | 200 | |
| `GET /admin/orders` | List all orders, oldest first. | 200 | |
| `GET /admin/report` | Items sold per product, gross revenue, total discount, net revenue, coupon counts, total orders and the next milestone. | 200 | |
| `PATCH /admin/products/{product_id}` body `{"price_cents": 2999, "stock": 10}` | Change the price (1 to 10^12 cents), the stock (0 to 10^9), or both. Useful for trying out the "price or stock changed before checkout" cases. | 200 | 404 `PRODUCT_NOT_FOUND`; 422 `VALIDATION_ERROR`; 503 `LOCK_TIMEOUT` |

`GET /health` returns `{"status": "ok"}` when the database answers.

### Error codes

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 422 | The request is malformed: a missing or wrongly typed field, a malformed or out-of-range id in the URL (product ids are 1 to 2^31 − 1), a value outside its bounds, a missing `Idempotency-Key`, an empty or whitespace-only coupon code. `details.errors` lists each problem. Integers are strict: `"2"`, `2.5` and `true` are rejected. |
| `CART_EMPTY` | 422 | Checkout of a cart with no items. |
| `COUPON_NOT_FOUND` | 422 | The coupon code does not exist. Codes are compared after trimming spaces and upper-casing. |
| `IDEMPOTENCY_KEY_REUSED` | 422 | The cart was already checked out with this key, but this request has a different `coupon_code` or `expected_total_cents`. |
| `CART_NOT_FOUND` | 404 | No cart with this id. |
| `PRODUCT_NOT_FOUND` | 404 | No product with this id. |
| `ORDER_NOT_FOUND` | 404 | No order with this id. |
| `NOT_FOUND` | 404 | No such route. |
| `METHOD_NOT_ALLOWED` | 405 | The route exists but not with this HTTP method. |
| `INSUFFICIENT_STOCK` | 409 | One or more lines ask for more than is in stock. `details.items` lists every short line with `requested` and `available`. |
| `CART_ALREADY_CHECKED_OUT` | 409 | The cart already has an order. On checkout, `details.order_id` names it. |
| `COUPON_ALREADY_REDEEMED` | 409 | The coupon has already been used by another order. |
| `PRICE_CHANGED` | 409 | The current total differs from `expected_total_cents`. `details.current` holds the full current cart breakdown. |
| `NO_ELIGIBLE_MILESTONE` | 409 | No milestone without a coupon has been reached yet. |
| `LOCK_TIMEOUT` | 503 | The request waited longer than `LOCK_TIMEOUT_MS` (5 seconds by default) for a database lock, or PostgreSQL chose it as the victim of a deadlock. Nothing was changed; it is safe to retry. The server log records which of the two it was. |
| `HTTP_ERROR` | other | Any other HTTP-level error raised by the framework. |
| `INTERNAL_ERROR` | 500 | An unexpected error. No internal details are returned; the error is logged with its traceback, and its transaction is rolled back. |

## Walkthrough

These commands were run against a fresh `docker compose up --build` with the
default settings (n = 5, x = 10). The responses below are the real ones from
that run. Some output is shortened (HTTP headers, a repeated body) or reflowed
onto fewer lines to save space. The commands need `curl` and `jq`.

List the products:

```sh
$ curl -s localhost:8000/products | jq -c '.[]'
{"id":1,"name":"Mechanical Keyboard","price_cents":8999,"stock":50}
{"id":2,"name":"Wireless Mouse","price_cents":2499,"stock":100}
{"id":3,"name":"USB-C Hub","price_cents":4599,"stock":40}
{"id":4,"name":"27-inch Monitor","price_cents":32900,"stock":15}
{"id":5,"name":"Limited Edition Desk Mat","price_cents":1999,"stock":3}
```

Create a cart and add two keyboards and one desk mat:

```sh
$ CART=$(curl -s -X POST localhost:8000/carts | jq -r .id)
$ curl -s -X PUT localhost:8000/carts/$CART/items/1 \
    -H 'Content-Type: application/json' -d '{"quantity": 2}' > /dev/null
$ curl -s -X PUT localhost:8000/carts/$CART/items/5 \
    -H 'Content-Type: application/json' -d '{"quantity": 1}' > /dev/null
$ curl -s localhost:8000/carts/$CART | jq .
{
  "id": "c96c0903-803f-4bb4-b5fa-ba7bfd8b9a0a",
  "status": "OPEN",
  "items": [
    {"product_id": 1, "name": "Mechanical Keyboard", "unit_price_cents": 8999,
     "quantity": 2, "line_total_cents": 17998, "available_stock": 50, "in_stock": true},
    {"product_id": 5, "name": "Limited Edition Desk Mat", "unit_price_cents": 1999,
     "quantity": 1, "line_total_cents": 1999, "available_stock": 3, "in_stock": true}
  ],
  "subtotal_cents": 19997,
  "coupon_code": null,
  "discount_percent": null,
  "discount_cents": 0,
  "total_cents": 19997
}
```

Check out, confirming the total that was shown:

```sh
$ curl -s -i -X POST localhost:8000/carts/$CART/checkout \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-order-1' \
    -d '{"expected_total_cents": 19997}'
HTTP/1.1 201 Created
content-type: application/json

{"id":"39b1a3f8-7daa-4a85-ac3e-0ccdd02f8e0b","cart_id":"c96c0903-803f-4bb4-b5fa-ba7bfd8b9a0a","items":[{"product_id":1,"product_name":"Mechanical Keyboard","unit_price_cents":8999,"quantity":2,"line_total_cents":17998},{"product_id":5,"product_name":"Limited Edition Desk Mat","unit_price_cents":1999,"quantity":1,"line_total_cents":1999}],"subtotal_cents":19997,"coupon_code":null,"discount_percent":null,"discount_cents":0,"total_cents":19997,"created_at":"2026-12-01T08:03:33.540052+00:00"}
```

Retry the same request, as a client would after a timeout. The same order comes
back with status 200, and no stock is taken twice:

```sh
$ curl -s -i -X POST localhost:8000/carts/$CART/checkout \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-order-1' \
    -d '{"expected_total_cents": 19997}'
HTTP/1.1 200 OK
idempotent-replayed: true
content-type: application/json

{"id":"39b1a3f8-7daa-4a85-ac3e-0ccdd02f8e0b", ... same body as above ...}
```

A different key on the same cart is a second, different attempt and is refused:

```sh
$ curl -s -X POST localhost:8000/carts/$CART/checkout \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: another-key' \
    -d '{"expected_total_cents": 19997}' | jq -c .
{"error":{"code":"CART_ALREADY_CHECKED_OUT","message":"This cart has already been checked out.","details":{"order_id":"39b1a3f8-7daa-4a85-ac3e-0ccdd02f8e0b"}}}
```

Fetch the order:

```sh
$ curl -s localhost:8000/orders/39b1a3f8-7daa-4a85-ac3e-0ccdd02f8e0b \
    | jq -c '{id, subtotal_cents, total_cents, items: [.items[] | {product_name, quantity}]}'
{"id":"39b1a3f8-7daa-4a85-ac3e-0ccdd02f8e0b","subtotal_cents":19997,"total_cents":19997,"items":[{"product_name":"Mechanical Keyboard","quantity":2},{"product_name":"Limited Edition Desk Mat","quantity":1}]}
```

A coupon cannot be generated before the 5th order:

```sh
$ curl -s -X POST localhost:8000/admin/coupons | jq -c .
{"error":{"code":"NO_ELIGIBLE_MILESTONE","message":"...","details":{"orders_placed":1,"every_nth_order":5,"next_milestone":5}}}
```

After four more orders (one Wireless Mouse each, created the same way), the
5th-order milestone is reached and the admin generates the coupon:

```sh
$ curl -s -X POST localhost:8000/admin/coupons | jq .
{
  "code": "SAVE10-2DA20A2CA4D7",
  "milestone": 5,
  "discount_percent": 10,
  "status": "AVAILABLE",
  "redeemed_order_id": null,
  "created_at": "2026-12-01T08:03:33.938004+00:00",
  "redeemed_at": null
}
```

Preview the coupon on a new cart holding one USB-C Hub, then redeem it.
10% of 4599 is 459.9, which rounds down to 459:

```sh
$ curl -s "localhost:8000/carts/$CART2?coupon_code=SAVE10-2DA20A2CA4D7" \
    | jq -c '{subtotal_cents, coupon_code, discount_cents, total_cents}'
{"subtotal_cents":4599,"coupon_code":"SAVE10-2DA20A2CA4D7","discount_cents":459,"total_cents":4140}

$ curl -s -X POST localhost:8000/carts/$CART2/checkout \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-order-6' \
    -d '{"expected_total_cents": 4140, "coupon_code": "SAVE10-2DA20A2CA4D7"}' \
    | jq -c '{id, coupon_code, subtotal_cents, discount_percent, discount_cents, total_cents}'
{"id":"9daed5f9-2dcc-4ae8-b0f8-28107a0b98f6","coupon_code":"SAVE10-2DA20A2CA4D7","subtotal_cents":4599,"discount_percent":10,"discount_cents":459,"total_cents":4140}
```

The same coupon on another cart is refused:

```sh
$ curl -s -X POST localhost:8000/carts/$CART3/checkout \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-order-7' \
    -d '{"expected_total_cents": 2250, "coupon_code": "SAVE10-2DA20A2CA4D7"}' | jq -c .
{"error":{"code":"COUPON_ALREADY_REDEEMED","message":"Coupon SAVE10-2DA20A2CA4D7 has already been used.","details":{}}}
```

If the price changes after the customer saw the total, checkout refuses to
charge the new amount and returns the new breakdown instead:

```sh
$ curl -s -X PATCH localhost:8000/admin/products/2 \
    -H 'Content-Type: application/json' -d '{"price_cents": 2999}' | jq -c .
{"id":2,"name":"Wireless Mouse","price_cents":2999,"stock":96}

$ curl -s -X POST localhost:8000/carts/$CART3/checkout \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-order-7' \
    -d '{"expected_total_cents": 2499}' \
    | jq -c '.error | {code, expected: .details.expected_total_cents, current_total: .details.current.total_cents}'
{"code":"PRICE_CHANGED","expected":2499,"current_total":2999}
```

The report (19997 + 4 × 2499 + 4599 = 34592 gross; 34592 − 459 = 34133 net):

```sh
$ curl -s localhost:8000/admin/report | jq .
{
  "total_orders": 6,
  "items_sold": [
    {"product_id": 1, "product_name": "Mechanical Keyboard", "quantity": 2},
    {"product_id": 2, "product_name": "Wireless Mouse", "quantity": 4},
    {"product_id": 3, "product_name": "USB-C Hub", "quantity": 1},
    {"product_id": 5, "product_name": "Limited Edition Desk Mat", "quantity": 1}
  ],
  "gross_revenue_cents": 34592,
  "total_discount_cents": 459,
  "net_revenue_cents": 34133,
  "coupons": {"generated": 1, "available": 0, "redeemed": 1},
  "reward": {"every_nth_order": 5, "discount_percent": 10,
             "next_milestone": 10, "coupon_eligible_now": false}
}
```

Invalid input is rejected rather than coerced:

```sh
$ curl -s -X PUT localhost:8000/carts/$CART3/items/1 \
    -H 'Content-Type: application/json' -d '{"quantity": "2"}' | jq -c .
{"error":{"code":"VALIDATION_ERROR","message":"The request is invalid.","details":{"errors":[{"field":"body.quantity","message":"Input should be a valid integer"}]}}}
```

## Project layout

```
app/config.py     settings from environment variables
app/db.py         engine, transaction() and snapshot()
app/errors.py     ApiError and the error envelope handlers
app/models.py     table mappings
app/schemas.py    request bodies
app/money.py      the discount calculation
app/quote.py      build_quote: prices a cart, and locks rows for checkout
app/products.py   GET /products, PATCH /admin/products/{id}
app/carts.py      cart endpoints and lock_cart
app/checkout.py   checkout and GET /orders/{id}
app/admin.py      coupon generation, listings and the report
app/seed.py       the five seed products
alembic/env.py    runs migrations under an advisory lock
alembic/versions/0001_initial_schema.py   the schema and every named constraint
tests/            live-server tests, including tests/test_concurrency.py
```

## Time spent

Approximately ___ hours.
