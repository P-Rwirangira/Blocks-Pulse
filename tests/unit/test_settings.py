from datetime import date

from blockpulse.infrastructure.config.settings import Settings


def test_phase8_settings_have_reproducible_september_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.replay_start_date == date(2026, 9, 1)
    assert settings.replay_end_date == date(2026, 9, 30)
    assert settings.rpc_error_rate_alert_threshold == 0.25
    assert settings.incident_alert_severities == ["critical"]


def test_detection_settings_defaults_and_overrides(monkeypatch) -> None:
    settings = Settings(_env_file=None)
    assert settings.detection_alpha == 0.01
    assert settings.detection_poll_seconds == 60
    assert settings.detector_train_candles == 1_500
    assert settings.detector_calibration_candles == 500

    monkeypatch.setenv("BLOCKPULSE_DETECTION_ALPHA", "0.05")
    monkeypatch.setenv("BLOCKPULSE_DETECTOR_TRAIN_CANDLES", "300")
    overridden = Settings(_env_file=None)
    assert overridden.detection_alpha == 0.05
    assert overridden.detector_train_candles == 300


def test_feature_build_loop_settings_defaults(monkeypatch) -> None:
    settings = Settings(_env_file=None)
    assert settings.feature_build_interval_seconds == 3600
    assert settings.feature_build_window_days == 2
    monkeypatch.setenv("BLOCKPULSE_FEATURE_BUILD_INTERVAL_SECONDS", "600")
    assert Settings(_env_file=None).feature_build_interval_seconds == 600


def test_settings_parse_phase8_environment_values(monkeypatch) -> None:
    monkeypatch.setenv("BLOCKPULSE_COLLECTOR_ENABLED", "false")
    monkeypatch.setenv("BLOCKPULSE_REPLAY_START_DATE", "2026-09-07")
    monkeypatch.setenv("BLOCKPULSE_INCIDENT_ALERT_SEVERITIES", '["warning", "critical"]')
    settings = Settings(_env_file=None)

    assert settings.collector_enabled is False
    assert settings.replay_start_date == date(2026, 9, 7)
    assert settings.incident_alert_severities == ["warning", "critical"]
