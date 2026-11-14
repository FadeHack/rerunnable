import tomli_w


def dump(d: dict[str, int]) -> str:
    return tomli_w.dumps(d)
