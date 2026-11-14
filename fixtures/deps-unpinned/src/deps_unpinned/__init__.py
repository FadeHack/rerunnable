from packaging.version import LegacyVersion


def parse(s: str) -> LegacyVersion:
    return LegacyVersion(s)
