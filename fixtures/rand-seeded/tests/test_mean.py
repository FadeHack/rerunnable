from rand_seeded import mean


def test_mean():
    assert mean([1.0, 2.0, 3.0]) == 2.0
