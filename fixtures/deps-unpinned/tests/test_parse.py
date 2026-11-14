from deps_unpinned import parse


def test_parse():
    assert str(parse("1.0-legacy")) == "1.0-legacy"
