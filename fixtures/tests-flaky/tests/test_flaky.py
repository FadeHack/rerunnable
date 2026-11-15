import random

import pytest

from tests_flaky import mean


@pytest.mark.parametrize("i", range(40))
def test_mean(i):
    assert random.random() >= 0.1
    assert mean([1.0, 2.0, 3.0]) == 2.0
