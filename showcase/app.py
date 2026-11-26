"""BlockPulse showcase app: market explorer, incident replay, evaluation.

Run locally:  streamlit run showcase/app.py
Deploy free:  Streamlit Community Cloud (public repo, this file as entrypoint).
Data sources: the BlockPulse API (env BLOCKPULSE_API_URL) for live candles,
incidents, freshness and AI investigations; committed evaluation JSON and
chart PNGs for the evaluation/replay tabs (no database access needed).
"""

import os
from pathlib import Path

import httpx
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

try:
    from showcase.data import (
        candles_frame,
        events_frame,
        fetch_json,
        folds_frame,
        load_evaluation,
        parse_freshness,
        post_json,
    )
except ImportError:  # Streamlit puts showcase/ itself on sys.path
    from data import (  # type: ignore[no-redef]
        candles_frame,
        events_frame,
        fetch_json,
        folds_frame,
        load_evaluation,
        parse_freshness,
        post_json,
    )

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "docs" / "assets"
EVAL_PATH = ROOT / "docs" / "evaluation.json"

st.set_page_config(page_title="BlockPulse Showcase", page_icon="📈", layout="wide")

st.title("📈 BlockPulse — Binance market-health & anomaly intelligence")
st.caption(
    "Real Binance Spot data · watermark collection · quality-gated features · "
    "conformal-calibrated detection · grounded AI investigations"
)

api_url = st.sidebar.text_input(
    "API base URL", value=os.getenv("BLOCKPULSE_API_URL", "http://localhost:8000")
)
symbol = st.sidebar.selectbox("Symbol", ["ETHUSDT", "BTCUSDT", "BNBUSDT", "SOLUSDT"])
interval = st.sidebar.selectbox("Interval", ["1h", "4h", "1d"], index=0)


def _api_get(path: str, **kwargs):
    try:
        return fetch_json(api_url, path, **kwargs)
    except Exception as exc:  # noqa: BLE001 - showcase must degrade gracefully
        st.warning(f"API unavailable ({type(exc).__name__}); showing committed data only.")
        return None


tab_market, tab_replay, tab_eval, tab_quality, tab_ai = st.tabs(
    ["Market Explorer", "Incident Replay", "Evaluation", "Data Quality", "AI Investigation"]
)

with tab_market:
    st.subheader(f"{symbol} ({interval}) — latest candles from the live API")
    payload = _api_get(
        f"/api/v1/markets/{symbol}/klines", params={"interval": interval, "limit": 500}
    )
    if payload:
        frame = candles_frame(payload)
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3])
        fig.add_trace(
            go.Scatter(x=frame["open_time"], y=frame["close_price"], name="close"), row=1, col=1
        )
        fig.add_trace(
            go.Bar(x=frame["open_time"], y=frame["volume"], name="volume"), row=2, col=1
        )
        fig.update_layout(height=480, margin=dict(t=30, b=10), showlegend=False)
        st.plotly_chart(fig, use_container_width=True)
        latest = frame.iloc[-1]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Last close", f"{latest['close_price']:.2f}")
        c2.metric("Last volume", f"{latest['volume']:.1f}")
        c3.metric("Trades (current candle)", f"{int(latest['trade_count']):,}")
        c4.metric("Candles shown", len(frame))

with tab_replay:
    st.subheader("Incident replay — the 2024-08-05 selloff (real data)")
    replay_png = ASSETS / "incident_replay.png"
    if replay_png.exists():
        st.image(str(replay_png), use_container_width=True)
    else:
        st.info("Replay chart not generated yet — run scripts/make_showcase_charts.py.")
    try:
        evaluation = load_evaluation(EVAL_PATH)
        st.markdown("**Known-event study (weak labels, verified in-data):**")
        st.dataframe(events_frame(evaluation, symbol), use_container_width=True)
    except Exception as exc:  # noqa: BLE001
        st.warning(f"Evaluation export unavailable: {exc}")

with tab_eval:
    st.subheader("Walk-forward evaluation on real backfilled data")
    try:
        evaluation = load_evaluation(EVAL_PATH)
        chosen = evaluation["symbols"][symbol]
        st.write(
            f"Manifest `{chosen['manifest_id'][:12]}` · {chosen['row_count']:,} real candles · "
            f"alpha={chosen['chosen_alpha']} · drift significant on "
            f"{chosen['drift_significant']}/{chosen['drift_features']} features"
        )
        folds = folds_frame(evaluation, symbol)
        if not folds.empty:
            fig = go.Figure()
            fig.add_trace(
                go.Scatter(
                    x=folds["test_start"],
                    y=folds["alerts_per_day"],
                    mode="lines+markers",
                    name="alerts/day",
                )
            )
            fig.add_hline(y=2.0, line_dash="dash", line_color="red", annotation_text="budget 2/day")
            fig.update_layout(height=380, margin=dict(t=30, b=10), yaxis_title="alerts/day")
            st.plotly_chart(fig, use_container_width=True)
            calibration_png = ASSETS / "calibration.png"
            if calibration_png.exists():
                st.image(str(calibration_png), use_container_width=True)
            drift_png = ASSETS / "drift_psi.png"
            if drift_png.exists():
                st.image(str(drift_png), use_container_width=True)
            st.dataframe(folds, use_container_width=True)
    except Exception as exc:  # noqa: BLE001
        st.warning(f"Evaluation export unavailable: {exc}")

with tab_quality:
    st.subheader("Data quality — freshness & completeness")
    try:
        metrics_text = httpx.get(f"{api_url.rstrip('/')}/metrics", timeout=15).text
        lag = parse_freshness(metrics_text, symbol, interval)
        if lag is None:
            st.info("Freshness gauge not published yet (collector may still be bootstrapping).")
        else:
            st.metric("Freshness lag (seconds)", f"{lag:,.0f}")
            st.write(
                "Lag is measured from the end of the newest complete candle "
                "(collection watermark) to now; >2 intervals fires the "
                "BinanceFreshnessLagHigh alert."
            )
    except Exception as exc:  # noqa: BLE001
        st.warning(f"Metrics unavailable ({type(exc).__name__}).")
    st.caption(
        "Quality gates (gaps, staleness, OHLC invariants) run in the feature builder; "
        "quarantined rows and quality reports are visible in Grafana."
    )

with tab_ai:
    st.subheader("Grounded AI investigation")
    incidents = _api_get("/api/v1/incidents", params={"limit": 20})
    if incidents:
        options = {
            f"{row['title']} · {row['severity']} · {row['incident_id'][:12]}": row["incident_id"]
            for row in incidents
        }
        selected_label = st.selectbox("Incident", list(options))
        if st.button("Investigate"):
            headers = {}
            try:
                key = st.secrets.get("INVESTIGATION_API_KEY")  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - no secrets configured locally
                key = None
            if key:
                headers["X-API-Key"] = str(key)
            try:
                result = post_json(
                    api_url,
                    f"/api/v1/incidents/{options[selected_label]}/investigate",
                    headers=headers or None,
                )
                badge = "✅ grounded" if result.get("grounded") else "⚠️ abstained"
                st.write(f"**{badge}** · confidence {result.get('confidence')}")
                st.write(result.get("summary", ""))
                for claim in result.get("claims", []):
                    st.markdown(f"- {claim['text']}  \n  citations: `{claim['evidence_ids']}`")
                if result.get("unknowns"):
                    st.markdown("**Unknowns:**")
                    for unknown in result["unknowns"]:
                        st.markdown(f"- {unknown}")
            except Exception as exc:  # noqa: BLE001
                st.error(f"Investigation failed: {type(exc).__name__}: {exc}")
    st.caption(
        "Every number in a claim is verified against cited evidence before display; "
        "failures return an explicit abstention, never a fabricated explanation."
    )
