"""Runtime import tracer. Runs inside the sandbox around the test command.

Standard library only, and must parse on Python 3.10.
Usage: python trace.py OUT -m MODULE [ARGS...]
Writes the top-level modules loaded by the end of the run. Subprocesses are not traced.
"""

import atexit
import json
import os
import runpy
import sys


def main() -> None:
    out, flag, mod, *rest = sys.argv[1:]
    if flag != "-m":
        raise SystemExit("usage: trace.py OUT -m MODULE [ARGS...]")

    def dump() -> None:
        loaded = sorted({n.partition(".")[0] for n in list(sys.modules)})
        with open(out, "w") as f:
            json.dump({"modules": loaded}, f)

    atexit.register(dump)
    sys.argv = [mod, *rest]
    sys.path[0] = os.getcwd()
    runpy.run_module(mod, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
