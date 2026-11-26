"""Generate publication charts for the BlockPulse showcase from real data.

Inputs are the real backfilled SQLite database (candles, anomaly scores,
drift reports) and the evaluation JSON export. Outputs are committed PNGs
under docs/assets/. Run after backfill + feature build + evaluation:

    python scripts/make_showcase_charts.py \
        --db /tmp/bp_real.db --eval-json docs/evaluation.json --out docs/assets
"""

import argparse
import json
import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

EVENT_START = "2024-08-05"
EVENT_END = "2024-08-06"


def _style(axis) -> None:
    axis.grid(True, alpha=0.25)
    axis.spines[["top", "right"]].set_visible(False)


def replay_chart(con: sqlite3.Connection, out: Path) -> Path:
    query = """
        SELECT open_time, close_price, volume
        FROM binance_klines
        WHERE symbol = 'ETHUSDT' AND interval = '1h'
          AND open_time >= '2024-08-04' AND open_time < '2024-08-06'
        ORDER BY open_time
    """
    frame = pd.read_sql_query(query, con, parse_dates=["open_time"])
    if frame.empty:
        raise SystemExit("no ETHUSDT candles in replay window; run backfill first")
    scores = pd.read_sql_query(
        """
        SELECT detected_at FROM anomaly_scores
        WHERE entity_id = 'ETHUSDT:1h'
          AND detected_at >= '2024-08-04' AND detected_at < '2024-08-06'
        ORDER BY detected_at
        """,
        con,
        parse_dates=["detected_at"],
    )

    fig, axes = plt.subplots(2, 1, figsize=(11, 5.2), sharex=True)
    axes[0].plot(frame["open_time"], frame["close_price"], color="#2563eb", lw=1.4)
    low_index = frame["close_price"].idxmin()
    axes[0].scatter(
        [frame.loc[low_index, "open_time"]],
        [frame.loc[low_index, "close_price"]],
        color="#dc2626",
        zorder=5,
        label="window low",
    )
    axes[0].annotate(
        "2024-08-05 selloff low",
        xy=(frame.loc[low_index, "open_time"], frame.loc[low_index, "close_price"]),
        xytext=(8, -28),
        textcoords="offset points",
        fontsize=9,
        arrowprops={"arrowstyle": "->", "color": "#dc2626"},
    )
    if not scores.empty:
        y = frame["close_price"].max()
        axes[0].scatter(
            scores["detected_at"],
            [y] * len(scores),
            marker="v",
            color="#dc2626",
            label="detector alerts",
        )
    event_end = pd.Timestamp(EVENT_START) + pd.Timedelta(hours=12)
    axes[0].axvspan(pd.Timestamp(EVENT_START), event_end, color="#f59e0b", alpha=0.12)
    axes[0].set_ylabel("ETHUSDT close (USDT)")
    axes[0].set_title(
        "Incident replay: ETHUSDT around the 2024-08-05 selloff (real Binance 1h data)"
    )
    axes[0].legend(loc="lower left", fontsize=8)
    _style(axes[0])

    axes[1].bar(frame["open_time"], frame["volume"], width=0.03, color="#64748b")
    axes[1].axvspan(pd.Timestamp(EVENT_START), event_end, color="#f59e0b", alpha=0.12)
    axes[1].set_ylabel("Volume")
    axes[1].set_xlabel("UTC")
    _style(axes[1])
    fig.tight_layout()
    path = out / "incident_replay.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"wrote {path}", flush=True)
    return path


def alerts_chart(evaluation: dict, out: Path) -> Path:
    fig, axis = plt.subplots(figsize=(11, 4.2))
    for symbol, data in evaluation["symbols"].items():
        folds = data["folds"]
        starts = pd.to_datetime([f["test_start"] for f in folds])
        axis.step(starts, [f["alerts_per_day"] for f in folds], where="mid", label=symbol)
    axis.axhline(2.0, color="#dc2626", linestyle="--", label="budget: 2 alerts/day")
    axis.set_ylabel("Alerts per day")
    axis.set_title("Walk-forward alerts per day by fold (real data, alpha as chosen per symbol)")
    axis.legend(fontsize=9)
    _style(axis)
    fig.tight_layout()
    path = out / "alerts_by_fold.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"wrote {path}", flush=True)
    return path


def calibration_chart(evaluation: dict, out: Path) -> Path:
    fig, axis = plt.subplots(figsize=(11, 4.2))
    for offset, (symbol, data) in enumerate(evaluation["symbols"].items()):
        rates = [
            f["empirical_p_rate"] for f in data["folds"] if f["empirical_p_rate"] is not None
        ]
        if not rates:
            continue
        xs = [raw + offset * 0.15 for raw in range(len(rates))]
        axis.scatter(xs, rates, s=28, label=f"{symbol} (chosen alpha={data['chosen_alpha']})")
        axis.hlines(
            data["chosen_alpha"], -1, len(rates), colors="#dc2626", linestyles="--", alpha=0.7
        )
    axis.set_xlabel("Fold index (offset per symbol)")
    axis.set_ylabel("Empirical P(p <= alpha)")
    axis.set_title("Conformal calibration on real folds: empirical exceedance vs nominal alpha")
    axis.legend(fontsize=9)
    _style(axis)
    fig.tight_layout()
    path = out / "calibration.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"wrote {path}", flush=True)
    return path


def drift_chart(con: sqlite3.Connection, out: Path) -> Path:
    frame = pd.read_sql_query(
        """
        SELECT entity_id, feature_name, psi FROM drift_reports
        WHERE computed_at = (SELECT MAX(computed_at) FROM drift_reports)
        ORDER BY feature_name, entity_id
        """,
        con,
    )
    if frame.empty:
        raise SystemExit("no drift_reports found; run blockpulse-evaluate first")
    pivot = frame.pivot(index="feature_name", columns="entity_id", values="psi")
    axis = pivot.plot(kind="barh", figsize=(11, 5.2), color=["#2563eb", "#f59e0b"])
    axis.axvline(0.1, color="#64748b", linestyle=":", label="PSI 0.1")
    axis.axvline(0.25, color="#dc2626", linestyle="--", label="PSI 0.25 (significant)")
    axis.set_xlabel("Population Stability Index")
    axis.set_title("Feature drift (PSI): training reference vs final test window")
    axis.legend(fontsize=9)
    _style(axis)
    fig = axis.figure
    fig.tight_layout()
    path = out / "drift_psi.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"wrote {path}", flush=True)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="/tmp/bp_real.db", help="real backfilled SQLite database")
    parser.add_argument("--eval-json", default="docs/evaluation.json")
    parser.add_argument("--out", default="docs/assets")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    evaluation = json.loads(Path(args.eval_json).read_text(encoding="utf-8"))
    con = sqlite3.connect(args.db)
    try:
        replay_chart(con, out)
        alerts_chart(evaluation, out)
        calibration_chart(evaluation, out)
        drift_chart(con, out)
    finally:
        con.close()


if __name__ == "__main__":
    main()
