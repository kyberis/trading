"""Demo mode is live; real (order execution) mode is refused everywhere."""

import pytest

from arb.broker import BrokerMode, UnsupportedModeError, assert_supported


def test_demo_is_supported():
    assert assert_supported("demo") is BrokerMode.DEMO


def test_real_is_refused():
    with pytest.raises(UnsupportedModeError, match="no está implementado"):
        assert_supported("real")


def test_unknown_mode_is_refused():
    with pytest.raises(UnsupportedModeError):
        assert_supported("bogus")
