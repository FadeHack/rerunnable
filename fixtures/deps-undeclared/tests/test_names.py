from deps_undeclared import lexer_name, plain


def test_lexer():
    assert lexer_name() == "Python"


def test_plain():
    assert plain("x") == "x"
