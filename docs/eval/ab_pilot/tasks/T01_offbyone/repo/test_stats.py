from stats import moving_sum

def test_windows():
    assert moving_sum([1, 2, 3, 4], 2) == [3, 5, 7]

def test_single_window():
    assert moving_sum([5, 5], 2) == [10]
