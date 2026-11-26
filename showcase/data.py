"""Data helpers for the BlockPulse showcase app (Streamlit-free, testable)."""

import json
import re
from pathlib import Path

import httpx
import pandas as pd


def load_evaluation(path: str | Path) -> dict:
    """Load the committed evaluation JSON export."""

    return json.loads(Path(path).read_text(encoding="utf-8"))


def folds_frame(evaluation: dict, symbol: str) -> pd.DataFrame:
    """Return one symbol's walk-forward folds as a typed DataFrame."""

    folds = evaluation["symbols"][symbol]["folds"]
    frame = pd.DataFrame(folds)
    if frame.empty:
        return frame
    frame["test_start"] = pd.to_datetime(frame["test_start"])
    frame["test_end"] = pd.to_datetime(frame["test_end"])
    return frame


def events_frame(evaluation: dict, symbol: str) -> pd.DataFrame:
    """Return one symbol's known-event study results as a DataFrame."""

    rows = []
    for result in evaluation["symbols"][symbol]["events"]:
        event = result["event"]
        rows.append(
            {
                "event": event["name"],
                "verified": result["verified"],
                "hit": result["hit"],
                "evidence": result["evidence"],
            }
        )
    return pd.DataFrame(rows)


def candles_frame(payload: list[dict]) -> pd.DataFrame:
    """Convert API kline payloads (newest first) to an ascending DataFrame."""

    frame = pd.DataFrame(payload)
    if frame.empty:
        return frame
    frame["open_time"] = pd.to_datetime(frame["open_time"], utc=True)
    return frame.sort_values("open_time").reset_index(drop=True)


def parse_entity(entity_id: str) -> tuple[str, str] | None:
    """Split a market entity_id like ``ETHUSDT:1h`` into (symbol, interval)."""

    parts = entity_id.split(":")
    if len(parts) != 2 or not all(parts):
        return None
    return parts[0], parts[1]


_FRESHNESS_RE = re.compile(
    r'blockpulse_binance_freshness_lag_seconds\{interval="([^"]+)",symbol="([^"]+)"\}\s+([0-9.eE+-]+)'
)


def parse_freshness(metrics_text: str, symbol: str, interval: str) -> float | None:
    """Extract the freshness lag gauge for one symbol/interval from /metrics."""

    for found_interval, found_symbol, value in _FRESHNESS_RE.findall(metrics_text):
        if found_symbol == symbol and found_interval == interval:
            return float(value)
    return None


def fetch_json(
    base_url: str, path: str, *, params: dict | None = None, headers: dict | None = None
):
    """GET JSON from the BlockPulse API (raises httpx errors to the caller)."""

    response = httpx.get(
        f"{base_url.rstrip('/')}{path}", params=params, headers=headers, timeout=15.0
    )
    response.raise_for_status()
    return response.json()


def post_json(base_url: str, path: str, *, headers: dict | None = None):
    """POST (no body) to the BlockPulse API and return parsed JSON."""

    response = httpx.post(
        f"{base_url.rstrip('/')}{path}", headers=headers, timeout=120.0
    )
    response.raise_for_status()
    return response.json()
