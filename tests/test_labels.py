import pytest

from teruji.labels import passes_needed


@pytest.mark.parametrize(("rate", "passes"), [(1, 5), (0.5, 5), (0.2, 14), (0.1, 29), (0.05, 59), (0, 59), (0.95, 5)])
def test_passes_needed(rate, passes):
    assert passes_needed(rate) == passes
