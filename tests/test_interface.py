import pytest
from pydantic import ValidationError

from rerunnable.adapters.base import INTERFACE_VERSION, EntryPoint


def test_version() -> None:
    assert INTERFACE_VERSION == 5


def test_run_needs_argv() -> None:
    with pytest.raises(ValidationError):
        EntryPoint(argv=[], source="README.md", line=3, action="run")


def test_skip_needs_reason() -> None:
    with pytest.raises(ValidationError):
        EntryPoint(argv=[], source="README.md", line=3, action="skip")
    e = EntryPoint(argv=[], source="README.md", line=3, action="skip", reason="installs packages")
    assert e.reason == "installs packages"
