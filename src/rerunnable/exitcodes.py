from enum import IntEnum


class Exit(IntEnum):
    OK = 0
    TOOL_ERROR = 1
    USAGE = 2
    FAIL = 3
    INCONCLUSIVE = 4
