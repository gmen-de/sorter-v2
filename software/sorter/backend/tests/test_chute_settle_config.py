from __future__ import annotations

import pytest

from subsystems.distribution import settle_config


@pytest.fixture
def values(monkeypatch):
    current = settle_config._defaults()
    monkeypatch.setattr(settle_config, "_current", lambda: current)
    return current


def test_every_piece_waits_two_seconds_by_default(values):
    assert settle_config.settleMsFor(0, 5) == 2000
    assert settle_config.settleMsFor(2, 5) == 2000
    assert settle_config.settleMsFor(5, 5) == 2000
    assert settle_config.settleMsFor(None, 5) == 2000


def test_a_layer_or_the_bottom_can_have_its_own_wait(values):
    values["settle_ms"] = 1500
    values["layer_1_settle_ms"] = 900
    values["bottom_settle_ms"] = 1200
    assert settle_config.settleMsFor(0, 5) == 900
    assert settle_config.settleMsFor(2, 5) == 1500
    assert settle_config.settleMsFor(5, 5) == 1200


def test_values_outside_the_range_are_refused():
    with pytest.raises(ValueError):
        settle_config.validate({"settle_ms": 100})
    with pytest.raises(ValueError):
        settle_config.validate({"settle_ms": 0})
    with pytest.raises(ValueError):
        settle_config.validate({"layer_3_settle_ms": 7000})
    assert settle_config.validate({"layer_3_settle_ms": 0, "unknown": 5}) == {"layer_3_settle_ms": 0}


def test_fields_follow_the_layer_count():
    keys = [f["key"] for f in settle_config.fieldMeta(3)]
    assert keys == ["settle_ms", "layer_1_settle_ms", "layer_2_settle_ms", "layer_3_settle_ms", "bottom_settle_ms"]
