from tests.helpers import checkout, earn_coupon, new_cart, place_orders, run_parallel


def test_empty_report(client):
    assert client.get("/admin/report").json() == {
        "total_orders": 0, "items_sold": [],
        "gross_revenue_cents": 0, "total_discount_cents": 0, "net_revenue_cents": 0,
        "coupons": {"generated": 0, "available": 0, "redeemed": 0},
        "reward": {"every_nth_order": 3, "discount_percent": 10,
                   "next_milestone": 3, "coupon_eligible_now": False},
    }
    assert client.get("/admin/orders").json() == []


def test_order_listing(client):
    first = place_orders(client, 2)
    assert client.get("/admin/orders").json() == first


def test_report_reconciles_with_orders_and_coupons(client):
    code = earn_coupon(client)                                   # 3 orders of product 2
    assert checkout(client, new_cart(client, {1: 2, 5: 1}), coupon=code).status_code == 201
    assert checkout(client, new_cart(client, {5: 1})).status_code == 201
    failed = checkout(client, new_cart(client, {5: 1}), expected_total=1)   # PRICE_CHANGED, must not count
    assert failed.status_code == 409
    report = client.get("/admin/report").json()
    orders = client.get("/admin/orders").json()
    coupons = client.get("/admin/coupons").json()
    assert report["total_orders"] == len(orders) == 5
    assert report["gross_revenue_cents"] == sum(o["subtotal_cents"] for o in orders)
    assert report["total_discount_cents"] == sum(o["discount_cents"] for o in orders) > 0
    assert report["net_revenue_cents"] == sum(o["total_cents"] for o in orders)
    assert report["net_revenue_cents"] == report["gross_revenue_cents"] - report["total_discount_cents"]
    sold = {}
    for o in orders:
        for i in o["items"]:
            sold[i["product_id"]] = sold.get(i["product_id"], 0) + i["quantity"]
    assert {i["product_id"]: i["quantity"] for i in report["items_sold"]} == sold == {1: 2, 2: 3, 5: 2}
    assert report["items_sold"][0] == {"product_id": 1, "product_name": "Mechanical Keyboard",
                                       "quantity": 2}
    assert report["coupons"] == {"generated": len(coupons), "available": 0, "redeemed": 1}
    assert report["reward"] == {"every_nth_order": 3, "discount_percent": 10,
                                "next_milestone": 6, "coupon_eligible_now": False}


def test_report_is_a_pure_read(client):
    place_orders(client, 3)                                      # eligible but not generated
    first = client.get("/admin/report").json()
    assert first["reward"]["coupon_eligible_now"] is True
    assert [client.get("/admin/report").json() for _ in range(3)] == [first] * 3
    assert client.get("/admin/coupons").json() == []             # reading did not generate one
    assert client.post("/admin/coupons").status_code == 201


def test_report_consistent_while_checkouts_run(client):
    carts = [new_cart(client, {2: 1}) for _ in range(15)]        # one unit of product 2 each
    calls = []
    for cart_id in carts:
        calls.append(lambda c=cart_id: checkout(client, c, expected_total=2499))
        calls.append(lambda: client.get("/admin/report"))
    results = run_parallel(calls)
    assert [r.status_code for r in results[0::2]] == [201] * 15
    for r in results[1::2]:
        report = r.json()
        # Every figure must come from the same snapshot of the same set of orders.
        assert report["net_revenue_cents"] == report["gross_revenue_cents"] - report["total_discount_cents"]
        assert sum(i["quantity"] for i in report["items_sold"]) == report["total_orders"]
        assert report["gross_revenue_cents"] == 2499 * report["total_orders"]
    assert client.get("/admin/report").json()["total_orders"] == 15
