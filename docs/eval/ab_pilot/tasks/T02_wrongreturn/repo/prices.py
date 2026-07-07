def apply_discount(price, pct):
    """Return price reduced by pct percent, rounded to cents."""
    discounted = price * pct / 100.0  # bug: returns the discount
    return round(discounted, 2)
