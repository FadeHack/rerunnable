from deps_clean import has_fast, load


def test_load():
    assert load("a: 1") == {"a": 1}


def test_fast_is_optional():
    assert has_fast() in {True, False}
