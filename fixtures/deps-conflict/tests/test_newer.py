from deps_conflict import newer


def test_newer():
    assert newer("2.0", "1.9")
