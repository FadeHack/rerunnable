from clean_fixture import mean


def test_mean():
    assert mean([1.0, 2.0, 3.0]) == 2.0


def test_mean_wrong():
    assert mean([1.0, 2.0]) == 2.0
