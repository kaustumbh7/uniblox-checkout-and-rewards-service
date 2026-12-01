# Decisions

This document explains what the service guarantees, how each guarantee is
delivered, and the choices made where the brief left room. File and constraint
names refer to this repository; every constraint is defined, by name, in
`alembic/versions/0001_initial_schema.py`.

## 1. Invariants

Each invariant is delivered in one of three ways, and this section states which
one honestly:

- **Constraint-backed**: the application logic enforces it, and a PostgreSQL
  constraint also rejects any write that would break it. A bug in the logic
  turns into an error, not bad data.
- **Transaction logic**: delivered by row locks, rollback or a snapshot read.
  No constraint could express it, so a bug in that logic could break it.
- **By construction**: no code path could break it, but nothing in the database
  stops a future change from doing so.

| # | Invariant | Strength | How | Tests |
|---|---|---|---|---|
| 1 | Product stock never goes below zero; units sold never exceed the units that existed. | Constraint-backed | `build_quote` (`app/quote.py`) locks the product rows and refuses any line asking for more than the stock. The decrement in `place_order` (`app/checkout.py`) is a relative update, `stock = stock - n`, so if the lock were ever missing, `ck_products_stock_non_negative` would reject the update. | `test_concurrent_checkouts_never_oversell`, `test_insufficient_stock_fails_whole_checkout` |
| 2 | A cart produces at most one order. | Constraint-backed | `lock_cart` (`app/carts.py`) serialises checkouts of one cart, and checkout refuses a cart whose status is `CHECKED_OUT`. Backstop: `uq_orders_cart_id`. | `test_parallel_checkouts_of_one_cart_with_different_keys`, `test_different_key_on_checked_out_cart` |
| 3 | Retrying a checkout never creates a second order and never decrements stock twice. | Transaction logic | The cart lock makes a retry wait for the first attempt; it then sees `CHECKED_OUT` and `replay_order` returns the stored order without writing anything. | `test_parallel_retries_create_one_order`, `test_retry_with_same_key_returns_same_order`, `test_retry_of_coupon_checkout_replays` |
| 4 | A coupon is redeemed by at most one order. | Constraint-backed | `build_quote` locks the coupon row and refuses a `REDEEMED` coupon. Backstops: `uq_orders_coupon_code` (no two orders carry the same code), `uq_coupons_redeemed_order_id`, and `ck_coupons_redeemed_has_order` (a coupon is `REDEEMED` exactly when it points at an order). | `test_two_checkouts_race_for_one_coupon`, `test_many_checkouts_race_for_one_coupon`, `test_coupon_discount_applied_and_redeemed_once` |
| 5 | A failed checkout changes nothing: no stock taken, no coupon consumed, no order written. | Transaction logic | All of checkout runs inside one `with transaction()` block (`app/db.py`). Every failure raises, and the block rolls back everything. | `test_insufficient_stock_fails_whole_checkout`, `test_failed_checkout_does_not_consume_coupon`, `test_price_mismatch_does_not_consume_coupon`, `test_unknown_coupon_fails_checkout`, the stock checks in the coupon race tests, and for a lock timeout, a deadlock and an unexpected exception the three tests in `tests/test_failures.py` |
| 6 | At most one coupon exists per milestone. | Constraint-backed | `generate_coupon` (`app/admin.py`) takes a PostgreSQL advisory transaction lock, so only one generation runs at a time. Backstop: `uq_coupons_milestone`. | `test_parallel_coupon_generation_yields_one_per_milestone`, `test_one_coupon_per_milestone`, `test_skipped_milestones_are_filled_one_per_call` |
| 7 | An order is immutable and self-describing. | By construction | Order lines store copies of the product name and unit price, plus the coupon code, percent and discount. No code updates or deletes `orders` or `order_items`. There are no triggers or permissions preventing it. | `test_order_is_a_snapshot` |
| 8 | `total = subtotal - discount` and `0 <= discount <= subtotal`; all money is integer cents. | Constraint-backed | `discount_cents` (`app/money.py`) rounds down and cannot exceed the subtotal. Backstops: `ck_orders_total_is_subtotal_minus_discount`, `ck_orders_discount_range`, and `BIGINT` money columns. | `test_discount_cents`, `test_discount_rejects_out_of_range`, `test_coupon_discount_applied_and_redeemed_once` |
| 9 | The customer is never charged a total they did not see. | Transaction logic | Checkout requires `expected_total_cents` and compares it with the total computed under lock, after stock and coupon checks. A mismatch is 409 `PRICE_CHANGED` and nothing is written. | `test_price_change_requires_confirmation`, `test_cart_edit_racing_checkout_is_consistent`, `test_price_mismatch_does_not_consume_coupon` |
| 10 | The report is a pure read and equals what the stored orders and coupons add up to. | Transaction logic | `report` runs every query in one `REPEATABLE READ READ ONLY` transaction (`snapshot()` in `app/db.py`) and stores nothing. | `test_report_reconciles_with_orders_and_coupons`, `test_report_is_a_pure_read`, `test_report_consistent_while_checkouts_run` |

Two notes on these:

- `uq_orders_coupon_code` was not in the first version of the design. While
  implementing, it became clear that `uq_coupons_redeemed_order_id` alone does
  not back invariant 4: if two checkouts both read a coupon as available, the
  second would simply overwrite the coupon row's `redeemed_order_id`, and two
  orders would carry the same discount. The mutation checks in section 9
  confirmed this: with the coupon lock removed and this constraint dropped,
  four parallel checkouts all redeemed one coupon.
- "Units that existed" in invariant 1 means the stock figure recorded in the
  database. An administrator can set stock to any value with
  `PATCH /admin/products/{id}`; the guarantee is that checkouts never take more
  than that figure.

## 2. Ambiguities and the semantics chosen

**Price and stock changes between adding to the cart and checking out.**

- A cart stores product ids and quantities only. It always shows live prices.
  Nothing is reserved when an item is added.
- Adding or changing an item is refused if the quantity exceeds the current
  stock. This is a courtesy check, not a guarantee.
- Checkout is the only authority. It charges current prices and takes stock
  under lock.
- A price change is caught by `expected_total_cents`. The customer either pays
  exactly the total they were shown, or gets `PRICE_CHANGED` with the new
  breakdown and must confirm by retrying with the new total.
- A stock shortfall fails the whole checkout and lists every short line. There
  are no partial orders.
- If stock drops below a cart's quantity, the cart is still viewable; the line
  shows `in_stock: false`.

**Coupons.** The brief fixes that a coupon for x% becomes available after every
nth order, that an administrator requests generation, and that a coupon is
single-use, survives a failed checkout, cannot be redeemed twice concurrently,
and never makes a total negative. The rest was chosen:

- Milestones are the order counts n, 2n, 3n, .... Every placed order counts,
  including one that used a coupon.
- Generation is an explicit admin action, never automatic. Each call creates one
  coupon for the earliest milestone reached that has no coupon. With 12 orders,
  n = 5 and no coupons, the first call covers milestone 5, the second covers 10,
  and the third returns `NO_ELIGIBLE_MILESTONE`.
- The discount percent is fixed on the coupon when it is generated. Changing x
  later does not change coupons already issued.
- Anyone holding the code may redeem it. The system has no customer identity,
  so a coupon is a bearer token.
- Coupons do not expire, and several may be outstanding at once.
- One coupon per order; it applies to the whole subtotal.
- A supplied coupon that is unknown or already redeemed fails the checkout. It
  is never silently ignored, because the customer would then pay more than they
  expected.
- Codes are compared after trimming spaces and upper-casing, so
  `" save10-abc "` matches `SAVE10-ABC`. An empty or whitespace-only string is
  a validation error, not "no coupon".

**Other choices.**

- `PUT /carts/{id}/items/{product_id}` sets the quantity; it does not add to it.
- Removing an item that is not in the cart succeeds (204).
- Checkout of an empty cart is 422 `CART_EMPTY`, checked before stock and coupon.
- Only successful orders are stored, so "orders placed" is the row count of
  `orders`.

## 3. Material decisions

### 3.1 PostgreSQL rather than SQLite or in-memory state

- **Context.** The brief grades correctness under concurrent requests and
  retries.
- **Options considered.** (a) PostgreSQL in Docker Compose. (b) SQLite.
  (c) In-memory state guarded by locks.
- **Choice.** PostgreSQL.
- **Why.** PostgreSQL gives row locks, transactions with rollback and
  constraints, and it coordinates any number of app processes. SQLite allows
  only one writer at a time, so races could not happen and the tests would
  prove nothing. In-memory state would need hand-built rollback, and it would
  break as soon as a second process ran.
- **Consequences.** Docker is required to run the service and the tests. In
  return, no correctness property depends on application memory.

### 3.2 Pessimistic row locks in a fixed order

- **Context.** Checkouts compete for stock and coupons.
- **Options considered.** (a) Row locks (`SELECT ... FOR UPDATE`, or
  `FOR NO KEY UPDATE` for products) on the rows that will be changed, always in
  the same order. (b) Optimistic concurrency with a version
  column and a retry loop. (c) `SERIALIZABLE` isolation with retry on
  serialization failure.
- **Choice.** (a): lock the cart, then the products in ascending id, then the
  coupon, at the default `READ COMMITTED` level.
- **Why.** Each step reads as "lock, check, write", which is easy to follow and
  to explain. The losers of a race get a clear business error (for example
  `INSUFFICIENT_STOCK`) instead of a generic retry. A fixed lock order means two
  checkouts that share products queue up instead of deadlocking.
  `SERIALIZABLE` would also be correct but pushes retry handling into every
  endpoint and makes failures harder to explain.
- **Consequences.** Checkouts of the same popular product run one after another.
  Each holds its locks only for one short transaction, but a very hot product
  would limit throughput (see section 8). A `lock_timeout` (`LOCK_TIMEOUT_MS`,
  5 seconds by default) turns a long wait into 503 `LOCK_TIMEOUT` rather than a
  hung request.

### 3.3 An idempotency key scoped to the cart; only successes remembered

- **Context.** Clients retry checkouts after timeouts. A retry must not create a
  second order or charge twice.
- **Options considered.** (a) Treat the cart as the key: a second checkout of a
  checked-out cart returns its order. (b) A required `Idempotency-Key` header,
  stored on the order and compared against the cart's order. (c) A separate,
  global idempotency table that also stores failed responses.
- **Choice.** (b).
- **Why.** The cart alone cannot tell a retry from a different second attempt,
  for example the same cart with another coupon. The key makes the three cases
  distinct: same key and same body is a replay (200 with
  `Idempotent-Replayed: true`); same key and different body is 422
  `IDEMPOTENCY_KEY_REUSED`; a different key is 409 `CART_ALREADY_CHECKED_OUT`.
  "Same body" means the same `coupon_code` and `expected_total_cents`. A failed
  checkout changed nothing, so it is not remembered: a retry with the same key
  is evaluated again, and a client is never stuck with a cached "out of stock"
  after stock returns.
- **Consequences.** The key has no unique constraint of its own; the same key
  sent for a different cart is an unrelated request. Two identical requests in
  flight at once are serialised by the cart lock: the second waits, then sees
  the order and replays it.

### 3.4 `expected_total_cents` rather than silent repricing or prices frozen at add time

- **Context.** A price can change between viewing the cart and checking out.
- **Options considered.** (a) Charge the current price silently. (b) Store the
  price on the cart line when the item is added and charge that. (c) Charge the
  current price, but only if it matches the total the client says it showed.
- **Choice.** (c).
- **Why.** (a) can charge a customer more than they saw. (b) makes the cart a
  price promise that the business may not want to keep, and it still needs a
  rule for what happens when the price changes. (c) is simple: the customer pays
  exactly what they confirmed or nothing, and gets the new breakdown to confirm.
- **Consequences.** Clients must send the total they displayed. A client that
  sends a stale total gets 409 and must ask the customer again.

### 3.5 PUT sets the quantity

- **Context.** Cart edits may also be retried.
- **Options considered.** (a) `POST` that adds to the quantity. (b) `PUT` that
  sets the quantity.
- **Choice.** (b).
- **Why.** Setting is naturally idempotent: sending "quantity 2" three times
  leaves quantity 2. Adding would turn a retry into a bigger order.
- **Consequences.** A client that wants "one more" must read the cart first.

### 3.6 Coupon semantics

- **Context.** The brief leaves most coupon rules open (section 2 lists them).
- **Options considered.** Automatic generation at each milestone versus an admin
  action; coupons tied to a customer versus bearer codes; a percent read at
  redemption versus fixed at generation; ignoring a bad coupon versus failing
  the checkout.
- **Choice.** Admin-triggered generation for the earliest unrewarded milestone;
  bearer codes; no expiry; percent fixed at generation; an unknown or used
  coupon fails the checkout.
- **Why.** The brief says an admin requests generation. There are no customer
  accounts to tie a coupon to. Fixing the percent means a coupon's value never
  changes after it is handed out. Failing the checkout means the customer is
  never charged more than they expected.
- **Consequences.** Anyone who learns a code can use it. Codes contain 48
  random bits (`secrets.token_hex(6)`), which resists guessing only if requests
  are rate-limited, and rate limiting is not implemented.

### 3.7 Explicit transactions in each endpoint

- **Context.** The transaction boundary decides what rolls back together.
- **Options considered.** (a) A session dependency that commits after the
  endpoint returns. (b) `with transaction() as s:` written in each endpoint,
  with the response built inside the block and returned after it.
- **Choice.** (b).
- **Why.** With (a), whether the commit runs before or after the response is
  sent depends on framework details that have changed between FastAPI versions.
  If it runs after, a client could receive 201 for an order whose commit then
  failed. With (b), the commit happens when the `with` block ends, and the
  function returns only if it succeeded. The boundary is visible in each
  endpoint.
- **Consequences.** Each write endpoint repeats one `with` line. There is no
  generic unit-of-work layer to learn.

### 3.8 No payment step

- **Context.** A real checkout charges a payment provider.
- **Options considered.** (a) Call a (fake) provider inside the checkout
  transaction. (b) Treat a successful checkout as a successful payment.
- **Choice.** (b).
- **Why.** Calling a provider inside the transaction creates a "charged, but the
  commit failed" case. Handling it properly needs a pending order, a
  reservation, a provider idempotency key and a confirm-or-release step, which
  is beyond the timebox. Section 8 describes that design.
- **Consequences.** The service does not model payment failures.

## 4. Transactions, concurrency and idempotency

**Checkout** (`app/checkout.py`) is one transaction at `READ COMMITTED`, in this
order:

1. Lock the cart row (`SELECT ... FOR UPDATE`). Missing: 404 `CART_NOT_FOUND`.
2. If the cart is `CHECKED_OUT`, compare the request with its order: replay
   (200), `IDEMPOTENCY_KEY_REUSED` (422) or `CART_ALREADY_CHECKED_OUT` (409).
3. If the cart has no items: 422 `CART_EMPTY`.
4. Lock the cart's product rows in ascending id order. If any line asks for more
   than the stock: 409 `INSUFFICIENT_STOCK`, listing every short line.
5. Compute line totals and the subtotal from the current prices.
6. If a coupon was given, lock its row. Unknown: 422 `COUPON_NOT_FOUND`.
   Already redeemed: 409 `COUPON_ALREADY_REDEEMED`. Otherwise compute the
   discount.
7. If the total differs from `expected_total_cents`: 409 `PRICE_CHANGED`.
8. Insert the order and its lines, decrement stock, mark the coupon `REDEEMED`
   with the order id, mark the cart `CHECKED_OUT`, commit, respond 201.

Steps 4 to 6 are in `build_quote` (`app/quote.py`), which the cart view also
uses without locks, so the previewed total and the charged total come from the
same code.

**Lock order.** Every transaction that takes more than one row lock takes them
in the order cart, products by ascending id, coupon.

- Checkout locks its products `FOR NO KEY UPDATE`. That conflicts with other
  checkouts and with any update of those rows, but not with the `FOR KEY SHARE`
  lock PostgreSQL takes on a product when a `cart_items` row that references it
  is inserted.
- A cart edit locks its own cart `FOR UPDATE`. When it adds a new item, the
  foreign key also takes a `FOR KEY SHARE` lock on that product. That lock never
  waits for a checkout (`test_adding_a_product_does_not_wait_for_a_checkout_of_it`),
  but it does wait for an in-flight `PATCH /admin/products` of the same product.
- `PATCH /admin/products` locks one product `FOR UPDATE` and nothing else.
- Coupon generation takes only the advisory lock.

So no two transactions can wait on each other in a cycle.
`test_overlapping_multi_product_checkouts_do_not_deadlock` runs 20 overlapping
checkouts on the same two products, half of them added to the cart in the
opposite order, and expects every one to succeed with no 503. It has been
mutation-checked: with products locked in cart order instead, it fails every
time with deadlocks (section 9).

**Why `READ COMMITTED` is enough.** Every value a decision depends on is read
under a lock:

- the cart status, under the cart lock;
- the cart's items, which only cart edits change, and those take the cart lock
  first;
- stock and price, read by `SELECT ... FOR NO KEY UPDATE`, which in PostgreSQL
  returns the latest committed version of the row once the lock is granted;
- the coupon status, also read with `FOR UPDATE`;
- on a replay, the order, which was committed together with the `CHECKED_OUT`
  status that the cart lock made visible.

A stronger isolation level would add serialization failures without protecting
anything more.

**Coupon generation** takes `pg_advisory_xact_lock` with a fixed key, so only
one generation runs at a time across all app instances. The lock is released
automatically at commit or rollback. After acquiring it, the order count and
existing milestones are read fresh.

**The report** runs in one `REPEATABLE READ READ ONLY` transaction, so all its
queries see the same snapshot even while checkouts commit, and PostgreSQL would
reject any write inside it.

**Timeouts.** Each read-write transaction sets `lock_timeout` to
`LOCK_TIMEOUT_MS` (5000 by default; the test service uses 1500). A request that
waits longer (SQLSTATE `55P03`), or that PostgreSQL picks as a deadlock victim
(`40P01`), gets 503 `LOCK_TIMEOUT`, and the SQLSTATE is logged as a warning.
Its transaction has rolled back, so a retry is safe. Two tests in
`tests/test_failures.py` hold product row locks from a connection of their own:

- `test_checkout_waiting_on_a_locked_product_times_out` makes a checkout wait
  past the timeout;
- `test_checkout_chosen_as_deadlock_victim_changes_nothing` closes a real
  deadlock cycle with the checkout, and makes the checkout the victim by
  raising the test connection's own `deadlock_timeout`.

Both expect the 503 envelope, the logged SQLSTATE, an open cart, unchanged
stock and no order, and then 201 for the same `Idempotency-Key` once the lock
is released. The deadlock test depends on PostgreSQL's default
`deadlock_timeout` (1 second) being shorter than `LOCK_TIMEOUT_MS`; it asserts
that, and checks the SQLSTATE, so it cannot silently pass as a plain timeout.

**Migrations.** Every `api` container runs `alembic upgrade head` when it
starts. `alembic/env.py` takes `pg_advisory_xact_lock` inside Alembic's own
transaction, so instances starting together migrate one at a time: the first
migrates and commits, and the others then find the database at head and do
nothing. The lock has to be taken inside `context.begin_transaction()`: taken
on the connection before `context.configure()`, it opens a transaction that
Alembic treats as the caller's, and Alembic then never commits it (tried; every
process exited 0 and the schema was rolled back).
`test_concurrent_upgrades_of_an_empty_database_all_succeed` starts six
`alembic upgrade head` processes on an empty database and expects all to exit
0 with the database at head. Without the lock it failed in every run (7 of 7),
with 1 to 5 of the 6 processes exiting 1 on
`pg_type_typname_nsp_index` (two of them creating the same table).

## 5. Money and rounding

- All amounts are integer cents, stored as `BIGINT` and sent as integer
  `*_cents` fields. There are no floats or decimals anywhere in the money code.
  Request integers are strict: `"100"`, `100.0` and `true` are rejected.
- `line_total = unit_price_cents * quantity`; `subtotal = sum of line totals`.
- `discount = subtotal * percent // 100` (`discount_cents` in `app/money.py`).
  It is computed once on the order subtotal, not per line, so there is no
  rounding drift between lines. Rounding down means a fraction of a cent is
  never given away, and with the percent limited to 1–100 the discount never
  exceeds the subtotal.
- `total = subtotal - discount`, which is never negative. The check constraints
  in section 1 enforce this in the database too.
- PostgreSQL returns `SUM` over `BIGINT` as `NUMERIC`, which Python would read
  as a `Decimal`. The report casts its sums back to `BIGINT`.
- Inputs are bounded so that no accepted value can overflow a column:
  `price_cents` is 1 to 10^12 (ten billion in currency units), `stock` is 0 to
  10^9, quantity is 1 to 1000, `expected_total_cents` is 0 to 2^63 − 1, and
  product ids in the URL are 1 to 2^31 − 1. A line total is therefore at most
  10^15 cents; even a cart holding a thousand different products would stay at
  or below 10^18, under the `BIGINT` limit of about 9.2 × 10^18. Stock and product ids fit the 32-bit
  `INTEGER` columns. A value outside these bounds is 422 `VALIDATION_ERROR`
  before any database work.
- The money columns are mapped as `BigInteger` in `app/models.py` to match the
  migration (see section 9 for why this matters).

## 6. Error model

- Every error has the same body:
  `{"error": {"code": "...", "message": "...", "details": {...}}}`. `code` is a
  stable machine-readable string, `message` is for people, and `details` carries
  structured data such as the short lines or the current cart.
- FastAPI's default validation errors are converted into this shape as
  `VALIDATION_ERROR`, with one `{field, message}` entry per problem. Unknown
  routes become `NOT_FOUND`. Unexpected exceptions become `INTERNAL_ERROR` with
  no internal detail; they are logged on the server with the traceback. This
  is done by an HTTP middleware in `app/errors.py`, not by
  `@app.exception_handler(Exception)`: Starlette runs that handler in its
  outermost middleware, which sends the 500 and then re-raises, and uvicorn
  then closes the connection, so the client's next request on it was reset
  (section 9). `test_unexpected_error_mid_checkout_is_a_500_and_changes_nothing`
  raises inside the checkout transaction after its writes are flushed, and
  checks the envelope, that nothing leaked or was written, that the pool got
  its connection back, that the same client carries on, and that the error was
  logged once, by the app.
- Status rules: 404 when a resource named in the URL does not exist; 409 when
  the request is valid but conflicts with the current state; 422 when the
  request itself is invalid; 503 when a lock wait times out or a deadlock is
  detected, which is safe to retry.
- An unknown coupon is 422 rather than 404 because the coupon is named in the
  body, not in the URL.
- If a backstop constraint ever fires, the client gets 500 `INTERNAL_ERROR`.
  This is deliberate: those constraints only fire if the locking logic has a
  bug, and mapping them to business errors would hide that.
- The full list of codes is in the README.

## 7. Implemented versus deferred

**Implemented.** Every endpoint in the README, the migration with named
constraints, seed data, the money rules, idempotent checkout, coupons, the
report, and 114 tests including parallel-request tests against PostgreSQL,
tests of the 503 and 500 paths (`tests/test_failures.py`), the main races run
across two app processes, and a concurrent-migration test.

**Deferred**, on purpose: authentication and authorisation for `/admin`;
customer accounts; payment; coupon expiry; order cancellation and refunds;
pagination of the listings; creating or deleting products.

**Known weaknesses**, stated plainly:

- The cart preview is not a reservation. A customer can see "in stock" and then
  lose the last unit to someone who checks out first.
- A coupon is a bearer token. Anyone with the code can use it, and nothing
  limits guessing attempts.
- Milestones are computed with the current n. If n is changed after coupons
  exist, earlier coupons' milestones may not line up with the new multiples
  (for example, with coupons at 5 and 10, changing n to 3 makes 3, 6 and 9
  eligible). Coupons already issued keep their percent.
- Order immutability is by convention: no code changes an order, but the
  database does not forbid it.
- Idempotency keys are kept for as long as the order exists and are only
  compared within one cart.
- `LOCK_TIMEOUT` is one code for two causes, a lock wait that timed out and a
  deadlock. The client is told to retry either way; only the server log (the
  SQLSTATE) tells them apart.
- Every `api` container still runs `alembic upgrade head` when it starts. The
  advisory lock makes that safe, but a migration that is slow, or not backward
  compatible with the code still running, would still need a separate release
  step.
- The multi-instance tests use two processes started by the test harness inside
  one container, talking to one PostgreSQL. They do not cover a load balancer,
  network failures between the app and the database, PgBouncer, or more than
  two instances (section 8).
- Only two of the four races were mutation-checked specifically across
  instances (section 9); the other two run across instances but were not shown
  to fail there under a process-local mutation.

## 8. Several instances and production scale

**What already holds.** All state and all locking live in PostgreSQL: row locks,
the advisory locks, constraints and transactions. Nothing depends on memory in
the app process. Seeding uses `INSERT ... ON CONFLICT DO NOTHING` and migrations
take an advisory lock (section 4), so instances can start together.

**What is tested.** `tests/conftest.py` starts a second app instance as its own
OS process, with its own connection pool, against the test database. Four race
tests in `tests/test_concurrency.py` take a `racers` fixture and run twice:
once against the in-process server, and once with the racing requests
alternating between the two processes, with the same assertions:

- `test_concurrent_checkouts_never_oversell[two_instances]`
- `test_parallel_retries_create_one_order[two_instances]`
- `test_many_checkouts_race_for_one_coupon[two_instances]`
- `test_parallel_coupon_generation_yields_one_per_milestone[two_instances]`

`test_concurrent_upgrades_of_an_empty_database_all_succeed` covers instances
starting together. To see two instances by hand,
`docker compose --profile two-instances up --build` also starts `api2` on
port 8001 against the same database; stop it with
`docker compose --profile two-instances down`.

**What is still only argued.** Behaviour behind a real load balancer, under
network partitions or dropped database connections, with PgBouncer, and at
more than two instances or production load.

**What would change.**

- **Hot products.** Checkouts of the same product queue on its row lock. For a
  flash sale, the next step would be a single atomic statement per line
  (`UPDATE products SET stock = stock - n WHERE id = ... AND stock >= n`) to
  shorten the time the lock is held, or splitting stock into several rows.
- **Connections.** Each process opens up to 40 connections (pool 20, overflow
  20). With many instances, PgBouncer in transaction mode would be needed. The
  advisory lock is transaction-scoped, which works with transaction pooling;
  `SET LOCAL lock_timeout` is also transaction-scoped.
- **Migrations** would run as one release step instead of in every container;
  the advisory lock only makes the current approach safe.
- **Reporting** would move to a read replica, or to totals maintained as orders
  are written, once scanning all orders becomes slow.
- **Payment** would become a state machine: create a pending order and reserve
  stock and coupon in one transaction; call the provider with an idempotency key
  derived from the order id; then confirm the order, or release the reservation
  on failure or timeout. A background job would release reservations whose
  payment never completed.
- **Idempotency keys** would get a retention period, and possibly their own
  table keyed by (client, key) if keys need to work across carts.
- **Admin routes** would need authentication, and coupon redemption would need
  rate limiting.

## 9. How AI was used

I built this with Claude (Claude Code) at every stage: design, planning,
implementation and review. The process was set up so that AI output had to pass
a check before I accepted it.

### How the work was organised

1. **Design before code.** I chose FastAPI and Docker. The AI proposed
   PostgreSQL over SQLite or in-memory state and set out the trade-offs
   (section 3.1), and it listed the points the brief leaves open with a
   proposed answer for each (section 2). I reviewed those and approved the
   design before any code was written.
2. **A written plan.** The design became a task-by-task plan that fixed the
   interfaces, the lock order and the tests for each task.
3. **Test-first implementation.** The AI implemented the plan one task at a
   time, writing each test first and running it to see it fail, with one
   commit per task. Where it departed from the plan it had to record the
   change and the reason.
4. **Independent review.** A separate AI reviewer with no knowledge of the
   implementation session read every file, reasoned through the interleavings
   and probed the running service with malformed and oversized input.
5. **Mutation checks.** Each lock was removed in turn to prove that a test
   fails without it (table below).

### Where I redirected the AI

When the first complete version was done, the AI's summary listed four known
weaknesses and proposed leaving them documented: the 503 lock-timeout path had
no test; some unexpected errors had reached the client as a reset connection
and the cause was unknown; the deadlock test had never been shown to fail; and
behaviour across several instances was argued, not tested. I did not accept
that and had all four closed. That decision turned up a real defect:

- **The reset connection was a server bug.** The catch-all handler was
  registered with `@app.exception_handler(Exception)`. Starlette sends that
  handler's response and then re-raises the exception; uvicorn sees an
  exception after the response has started and closes the connection. The 500
  body arrived, but the client's next request on the same connection failed.
  With an exception forced inside checkout, the request after the 500 failed
  in 177 of 200 tries. The catch-all is now an HTTP middleware that does not
  re-raise; the same probe then gave no resets, and
  `test_unexpected_error_mid_checkout_is_a_500_and_changes_nothing` covers it.
- The lock-timeout and deadlock paths now have tests, the four core races run
  across two app processes, and concurrent migrations are serialised
  (sections 4 and 8).

### AI output that was wrong, and what caught it

- **Large amounts returned 500.** The migration declared the money columns as
  `BIGINT`, but the generated models used plain `Mapped[int]`, which SQLAlchemy
  sends as 32-bit `INTEGER`. A price of 2^31 cents or more, or a very large
  product id in the URL, failed in the database. The independent review found
  it. The fix maps the columns as `BigInteger` and bounds every input
  (section 5); the tests were written first and failed with 500.
- **Two planned race tests were too weak.** With the coupon lock removed, the
  two-cart coupon test still passed, and the coupon-generation test failed in
  only 2 of 3 runs. The mutation checks exposed this, and both tests were
  strengthened until they failed on every run. A test that passes is not
  evidence until it has been seen to fail.
- **A planned constraint did not do its job.** The design said "a coupon is
  redeemed by at most one order" was backed by a constraint, but the planned
  `uq_coupons_redeemed_order_id` would not stop two orders redeeming one
  coupon. `uq_orders_coupon_code` was added. With the coupon lock and that
  constraint both removed, four checkouts redeemed the same coupon.
- **A sentence in this document was false.** An earlier draft said cart edits
  lock only the cart. The review showed that adding a product could wait
  behind a checkout of that product, because checkout's `FOR UPDATE` blocks
  the key-share lock a foreign key takes. The lock is now `FOR NO KEY UPDATE`;
  the new test failed with 503 before the fix.
- **A plausible lock that did nothing.** The first placement of the migration
  advisory lock (before `context.configure()`) made every migration process
  exit 0 and commit nothing. Checking the database afterwards, not the exit
  code, caught it.
- **Tests hid a start-up failure.** The `alembic` command could not import the
  app, although the tests passed, because pytest adds the project to the
  Python path. Starting the real service and calling it with `curl` exposed
  it.
- **A misleading red run.** One full-suite run reported 4 failures because
  `docker compose run` without `--build` had reused an image from a throwaway
  probe. Every run since builds the image from the files under test.

### Mutation checks

Each change below was applied, the tests were run, and the change was
reverted.

| Mutation | Result |
|---|---|
| Remove `FOR UPDATE` on products in `build_quote` (now `FOR NO KEY UPDATE`; removing it was re-checked after that change and is still caught; this was before the test was repeated over five rounds) | `test_concurrent_checkouts_never_oversell` failed in 5 of 5 runs: 3 orders succeeded as expected, but some losers got 500 instead of 409. Every 500 was `ck_products_stock_non_negative` rejecting the decrement, so stock was never oversold; the constraint caught it. |
| Remove `FOR UPDATE` in `lock_cart` | Three tests failed in 4 of 4 runs. Parallel retries got `[201, 409 × 9]` instead of one 201 and nine 200 replays. Parallel checkouts of one cart with different keys got `[201, 500 × 5]`, the 500s being `uq_orders_cart_id`. In the edit-versus-checkout race, a cart edit succeeded after the cart had been checked out. |
| Remove `FOR UPDATE` on the coupon | The planned two-cart race test still passed in 3 of 3 runs, because two requests rarely overlap in the few milliseconds that matter. A stronger test (10 rounds of 4 carts racing for one coupon) was added; it failed in 3 of 3 runs with `[201, 409, 409, 500]`, the 500 being `uq_orders_coupon_code`. With that constraint also dropped, all four checkouts redeemed the same coupon. |
| Remove the advisory lock in coupon generation | The planned single-burst test failed in only 2 of 3 runs, so it was repeated over five milestones; it then failed in 5 of 5 runs, with between one and six 500s from `uq_coupons_milestone`. |
| Lock each product in its own statement, in the order the items were added to the cart (`ORDER BY ctid` on `cart_items`), instead of one statement in ascending id order | `test_overlapping_multi_product_checkouts_do_not_deadlock` failed in 14 of 14 runs. In 8 runs where the server log was counted, 16 or 17 of the 20 checkouts got 503 `LOCK_TIMEOUT`: between 2 and 11 per run were deadlock victims (SQLSTATE `40P01`) and the rest timed out (`55P03`) queued behind them. Reverted, the test passed in 10 of 10 runs. |
| Replace the advisory lock in coupon generation with a `threading.Lock` inside each process (passes on one process, should fail on two) | `test_parallel_coupon_generation_yields_one_per_milestone[one_instance]` passed and `[two_instances]` failed in 3 of 3 runs, with 500s from `uq_coupons_milestone`. |
| Replace the product row lock with a `threading.Lock` around each process's checkout | `test_concurrent_checkouts_never_oversell[two_instances]` failed in only 1 of 3 runs with one round of the race; after repeating it for five rounds, in 6 of 6 runs, with 500s from `ck_products_stock_non_negative`. `[one_instance]` passed every time, as expected. |
| Remove the advisory lock in `alembic/env.py` | `test_concurrent_upgrades_of_an_empty_database_all_succeed` failed in 7 of 7 runs: 1 to 5 of the 6 processes exited 1 with a `UniqueViolation` on `pg_type_typname_nsp_index`. |
| Use `READ COMMITTED` instead of the snapshot in the report (extra check) | `test_report_consistent_while_checkouts_run` failed in 5 of 5 runs: items sold and total orders were read at different moments and disagreed by one. |

### What I take from this

The AI was most useful for breadth: listing ambiguities, proposing
alternatives and writing tests. It was least reliable where code looked right
and had not been run against the case that breaks it. Each defect above was
found by running something: a probe with oversized input, a test with the lock
removed, a second process, or the real service started from a clean state. None
was found by reading the generated code and judging it plausible.

## 10. What to examine first with two more hours

1. Replace the lock-then-update stock path with a conditional atomic update and
   measure throughput on one hot product.
2. Decide what should happen to milestones when n changes, and record the n
   used on each coupon.
3. Add authentication to `/admin` and rate limiting to coupon redemption.
4. Run the two-instance race tests through PgBouncer in transaction mode and
   behind a load balancer, to cover what section 8 still only argues.
