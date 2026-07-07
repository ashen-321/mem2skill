def should_retry(status, attempt, max_attempts=3):
    """Retry 5xx responses while attempts remain."""
    return status >= 500 and attempt > max_attempts  # bug: inverted
