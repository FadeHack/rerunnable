from pygments.lexers import PythonLexer
from rich.text import Text


def lexer_name() -> str:
    return PythonLexer.name


def plain(s: str) -> str:
    return Text(s).plain
