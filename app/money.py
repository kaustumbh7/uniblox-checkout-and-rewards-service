"""Money is integer cents everywhere. No floats, no Decimal."""


def discount_cents(subtotal_cents: int, percent: int) -> int:
    """Percent of the subtotal, rounded down to a whole cent.

    Rounding down means a fraction of a cent is never given away, and with
    percent <= 100 the discount can never exceed the subtotal.
    """
    if subtotal_cents < 0:
        raise ValueError("subtotal_cents must not be negative")
    if not 1 <= percent <= 100:
        raise ValueError("percent must be between 1 and 100")
    return subtotal_cents * percent // 100
