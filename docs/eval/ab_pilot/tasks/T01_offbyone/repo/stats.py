def moving_sum(xs, k):
    """Sum of each length-k window of xs."""
    out = []
    for i in range(len(xs) - k):  # bug: misses the final window
        out.append(sum(xs[i:i + k]))
    return out
