"""Prometheus metrics adapter for BlockPulse operations."""

from collections.abc import Mapping
from time import perf_counter

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest


class MetricsRegistry:
    """Own a private Prometheus registry to keep tests and app instances isolated."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry(auto_describe=True)
        self.http_requests = Counter(
            "blockpulse_http_requests_total",
            "HTTP requests handled by BlockPulse",
            ("method", "route", "status"),
            registry=self.registry,
        )
        self.http_latency = Histogram(
            "blockpulse_http_request_duration_seconds",
            "HTTP request duration in seconds",
            ("method", "route"),
            registry=self.registry,
        )
        self.active_incidents = Gauge(
            "blockpulse_active_incidents",
            "Currently active incidents by severity",
            ("severity",),
            registry=self.registry,
        )
        self.anomalies = Counter(
            "blockpulse_anomalies_total",
            "Anomaly scores by severity and detector",
            ("detector", "severity"),
            registry=self.registry,
        )
        self.data_quality = Gauge(
            "blockpulse_data_quality_status",
            "Data quality state as 1 valid, 0 degraded",
            ("scope",),
            registry=self.registry,
        )
        self.collection_cycles = Counter(
            "blockpulse_collection_cycles_total",
            "Completed Binance market-data collection cycles",
            registry=self.registry,
        )
        self.collection_duration = Histogram(
            "blockpulse_collection_duration_seconds",
            "Collection cycle duration in seconds",
            registry=self.registry,
        )
        self.binance_klines = Counter(
            "blockpulse_binance_klines_total",
            "Normalized Binance candles collected",
            ("symbol", "interval"),
            registry=self.registry,
        )
        self.binance_failures = Counter(
            "blockpulse_binance_collection_failures_total",
            "Binance collection failures",
            registry=self.registry,
        )
        self.binance_freshness_lag = Gauge(
            "blockpulse_binance_freshness_lag_seconds",
            "Seconds between the newest complete candle end and now",
            ("symbol", "interval"),
            registry=self.registry,
        )
        self.binance_quarantined = Counter(
            "blockpulse_binance_quarantined_total",
            "Rejected Binance kline rows by reason",
            ("symbol", "interval", "reason"),
            registry=self.registry,
        )
        self.candle_features = Counter(
            "blockpulse_candle_features_total",
            "Candle feature snapshots built by feature name",
            ("feature_name",),
            registry=self.registry,
        )
        self.ai_validation = Counter(
            "blockpulse_ai_validation_total",
            "AI response validation outcomes",
            ("state",),
            registry=self.registry,
        )

    def observe_http(self, method: str, route: str, status: int, duration_seconds: float) -> None:
        self.http_requests.labels(method, route, str(status)).inc()
        self.http_latency.labels(method, route).observe(duration_seconds)

    def set_active_incidents(self, counts: Mapping[str, int]) -> None:
        for severity, count in counts.items():
            self.active_incidents.labels(severity).set(count)

    def observe_anomaly(self, detector: str, severity: str) -> None:
        self.anomalies.labels(detector, severity).inc()

    def set_data_quality(self, scope: str, valid: bool) -> None:
        self.data_quality.labels(scope).set(1 if valid else 0)

    def observe_collection(self, observation_count: int, duration_ms: float) -> None:
        self.collection_cycles.inc()
        self.collection_duration.observe(duration_ms / 1000)

    def observe_binance_klines(self, symbol: str, interval: str, count: int) -> None:
        self.binance_klines.labels(symbol, interval).inc(count)

    def observe_binance_failure(self) -> None:
        self.binance_failures.inc()

    def set_binance_freshness_lag(self, symbol: str, interval: str, lag_seconds: float) -> None:
        self.binance_freshness_lag.labels(symbol, interval).set(max(lag_seconds, 0.0))

    def observe_binance_quarantined(
        self, symbol: str, interval: str, reason: str, count: int = 1
    ) -> None:
        self.binance_quarantined.labels(symbol, interval, reason).inc(count)

    def observe_ai_validation(self, state: str) -> None:
        self.ai_validation.labels(state).inc()

    def observe_candle_features(self, feature_name: str, count: int) -> None:
        self.candle_features.labels(feature_name).inc(count)

    def render(self) -> bytes:
        return generate_latest(self.registry)

    @staticmethod
    def timer() -> "_Timer":
        return _Timer()


class _Timer:
    """Small dependency-free timer for service instrumentation."""

    def __enter__(self) -> "_Timer":
        self.started = perf_counter()
        return self

    def __exit__(self, *_: object) -> None:
        self.elapsed_seconds = perf_counter() - self.started
