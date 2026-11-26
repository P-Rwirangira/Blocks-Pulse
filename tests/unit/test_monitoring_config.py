import json
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_grafana_dashboards_are_valid_json() -> None:
    dashboards = list((ROOT / "monitoring" / "grafana" / "dashboards").glob("*.json"))
    assert len(dashboards) == 5
    for dashboard in dashboards:
        payload = json.loads(dashboard.read_text(encoding="utf-8"))
        assert payload["uid"].startswith("blockpulse-")
        assert payload["panels"]


def test_production_compose_hardens_exposure() -> None:
    prod = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "GF_AUTH_ANONYMOUS_ORG_ROLE" in prod and '"Viewer"' in prod
    assert "POSTGRES_PASSWORD must be set" in prod
    assert "mem_limit" in prod
    assert "127.0.0.1:3000:3000" in prod
    assert "127.0.0.1:9090:9090" in prod


def test_alert_rules_cover_freshness_failures_and_targets() -> None:
    rules = (ROOT / "monitoring" / "prometheus" / "alert_rules.yml").read_text(
        encoding="utf-8"
    )
    prometheus = (ROOT / "monitoring" / "prometheus" / "prometheus.yml").read_text(
        encoding="utf-8"
    )
    assert "/etc/prometheus/alert_rules.yml" in prometheus
    for alert in (
        "BinanceFreshnessLagHigh",
        "BinanceCollectionFailuresHigh",
        "BinanceQuarantineSpike",
        "DetectorDown",
        "ApiHighErrorRate",
    ):
        assert alert in rules


def test_prometheus_and_grafana_provisioning_reference_services() -> None:
    prometheus = (ROOT / "monitoring" / "prometheus" / "prometheus.yml").read_text()
    datasource_path = (
        ROOT / "monitoring" / "grafana" / "provisioning" / "datasources" / "prometheus.yml"
    )
    datasource = datasource_path.read_text()
    assert "blockpulse:8000" in prometheus
    assert "http://prometheus:9090" in datasource
