from retry import should_retry

def test_retries_server_error():
    assert should_retry(503, 1) is True

def test_stops_at_max():
    assert should_retry(503, 3) is False

def test_no_retry_on_404():
    assert should_retry(404, 1) is False
