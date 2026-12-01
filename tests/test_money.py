import pytest

from app.money import discount_cents


@pytest.mark.parametrize("subtotal,percent,expected", [
    (10000, 10, 1000),
    (1999, 10, 199),      # 199.9 rounds down
    (999, 15, 149),       # 149.85 rounds down
    (1, 10, 0),           # under one cent rounds to nothing
    (1, 99, 0),
    (12345, 100, 12345),  # never exceeds the subtotal
    (12345, 1, 123),      # 1 %: 123.45 rounds down
    (0, 50, 0),
    (99_999_999_999, 33, 32_999_999_999),
])
def test_discount_cents(subtotal, percent, expected):
    d = discount_cents(subtotal, percent)
    assert d == expected and isinstance(d, int) and 0 <= d <= subtotal


@pytest.mark.parametrize("subtotal,percent", [(-1, 10), (100, 0), (100, 101)])
def test_discount_rejects_out_of_range(subtotal, percent):
    with pytest.raises(ValueError):
        discount_cents(subtotal, percent)
