from typing import TYPE_CHECKING

import yaml

try:
    import ujson as fast
except ImportError:
    fast = None

if TYPE_CHECKING:
    import numpy


def load(s: str) -> dict[str, int]:
    return yaml.safe_load(s)


def has_fast() -> bool:
    return fast is not None
