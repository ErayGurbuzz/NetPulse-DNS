from pathlib import Path
import pytest

from netpulse_dns.config import from_mapping, load_settings


CONFIG = Path(__file__).resolve().parents[1] / "config" / "lab.yaml"


def test_lab_configuration():
    settings = load_settings(CONFIG)
    assert settings.name == "app.lab.test"
    assert settings.port == 1053
    assert [backend.id for backend in settings.backends] == ["A", "B", "C"]


def test_invalid_backend_ip_rejected():
    with pytest.raises(ValueError):
        from_mapping({"dns": {"name": "app.lab.test"}, "backends": [{"id": "A", "address": "not-an-ip"}]})


def test_duplicate_backend_ip_rejected():
    with pytest.raises(ValueError):
        from_mapping({"dns": {"name": "app.lab.test"}, "backends": [
            {"id": "A", "address": "10.0.0.1"}, {"id": "B", "address": "10.0.0.1"}]})


def test_policy_configuration():
    settings = load_settings(CONFIG)
    assert settings.policy == "p1"
    assert settings.probe.k_fail == 2
    assert settings.probe.k_rise == 2
    with pytest.raises(ValueError, match="Unsupported policy"):
        from_mapping({"dns": {"name": "app.lab.test", "policy": "p5"},
                      "backends": [{"id": "A", "address": "10.0.0.1"}]})


def test_invalid_health_threshold_rejected():
    with pytest.raises(ValueError, match="k_fail"):
        from_mapping({"dns": {"name": "app.lab.test"},
                      "backends": [{"id": "A", "address": "10.0.0.1"}],
                      "probe": {"k_fail": 0}})


def test_p4_parameters_are_validated():
    from netpulse_dns.config import P4Settings
    assert P4Settings().alpha == 0.3
    for invalid in (0, -0.1, 1.01):
        with pytest.raises(ValueError, match="alpha"):
            P4Settings(alpha=invalid)
    for invalid in (-0.01, 1.0):
        with pytest.raises(ValueError, match="hysteresis_fraction"):
            P4Settings(hysteresis_fraction=invalid)
    assert from_mapping({"dns": {"name": "app.lab.test", "policy": "p4"},
                         "backends": [{"id": "A", "address": "10.0.0.1"}],
                         "p4": {"alpha": 0.5, "hysteresis_fraction": 0.2}}).p4.alpha == 0.5


def test_zone_configuration():
    settings = load_settings(CONFIG)
    assert settings.zone == "lab.test"
    assert settings.nameserver_address == "172.29.123.10"
    assert settings.negative_ttl == 5
    for dns in ({"name": "app.lab.test", "zone": "example.org"},
                {"name": "ns.lab.test"}, {"name": "app.lab.test", "negative_ttl": -1}):
        with pytest.raises(ValueError):
            from_mapping({"dns": dns, "backends": [{"id": "A", "address": "10.0.0.1"}]})
