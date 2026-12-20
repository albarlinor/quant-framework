"""Run the offline experiment, then rebuild the exhibits and check the results."""

import json
import os
import subprocess
import sys
from pathlib import Path

from run_capacity import OUT, ROOT, np, pd


def exhibits():
    sensitivity = pd.read_csv(OUT / "participation_sensitivity.csv")
    assert len(sensitivity) == 63
    thresholds = []
    for cap, g in sensitivity.groupby("cap"):
        for target in (0.90, 0.95, 0.97):
            qualified = g.loc[g.gross_fill_ratio >= target, "aum"]
            thresholds.append(
                dict(
                    cap=cap,
                    fill_target=target,
                    max_tested_cny=qualified.max() if len(qualified) else None,
                )
            )
    pd.DataFrame(thresholds).to_csv(OUT / "capacity_thresholds.csv", index=False)
    orders = pd.read_csv(OUT / "rebalance.csv")
    orders = orders[orders.model == "both"]
    five = orders[orders.aum == 500_000_000].copy()
    five["fill_rate"] = five.filled_cny / five.requested_cny
    bins = pd.cut(
        five.fill_rate,
        [0, 0.8, 0.9, 0.95, 0.99, 1.000001],
        right=False,
        labels=["<80%", "80-<90%", "90-<95%", "95-<99%", "99-100%"],
    )
    counts = bins.value_counts(sort=False)
    counts.to_csv(OUT / "fill_distribution.csv", index_label="band", header=["rebalances"])
    assert counts.tolist() == [2, 7, 16, 12, 22]
    causes = pd.read_csv(OUT / "shortfall_by_cause.csv")
    totals = []
    for aum, g in causes[causes.cap == 0.1].groupby("aum"):
        e = orders[orders.aum == aum]
        val = e.requested_cny.sum()
        amounts = [
            e.filled_cny.sum(),
            g.capacity.sum(),
            g.limit_up.sum() + g.limit_down.sum() + g.suspension.sum(),
            g.whole_lot.sum() + g.insufficient_cash.sum(),
        ]
        np.testing.assert_allclose(sum(amounts), val, rtol=1e-9)
        totals.append([aum, *[v / val for v in amounts]])
    pd.DataFrame(totals, columns=["aum", "filled", "capacity", "blocked", "other"]).to_csv(
        OUT / "unfilled_orders.csv", index=False
    )
    daily = pd.read_csv(OUT / "daily_returns.csv", parse_dates=True, index_col=0)
    by_year = (
        1 + daily[[f"{key}_1000000000" for key in ["base", "impact", "cap", "both"]]]
    ).groupby(daily.index.year).prod() - 1
    by_year.columns = ["base", "impact", "cap", "both"]
    by_year["gap"] = 100 * (by_year.both - by_year.impact)
    by_year.to_csv(OUT / "annual_comparison.csv", index_label="year")
    assert len(pd.read_csv(OUT / "impact_sensitivity.csv")) == 6
    print(
        "CNY 500m: pooled fill {:.2%}, {} of {} rebalances at or above 95%.".format(
            five.filled_cny.sum() / five.requested_cny.sum(),
            int((five.fill_rate >= 0.95).sum()),
            len(five),
        )
    )


def main():
    if not __debug__:
        raise RuntimeError("Run with assertions enabled (omit -O).")
    if not (ROOT / "alphalab/execution/settlement.py").exists():
        raise RuntimeError("Use the issue 21 settlement branch (PR 64, d698996).")
    OUT.mkdir(parents=True, exist_ok=True)
    for script in ["paper_checks", "run_capacity", "sensitivity", "verify"]:
        path = Path(__file__).with_name(script + ".py")
        cmd = [sys.executable, "-B", str(path)]
        if script == "paper_checks":
            completed = subprocess.run(
                cmd,
                check=True,
                cwd=ROOT,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            obj = json.loads(completed.stdout)
            (OUT / "paper_checks.json").write_text(json.dumps(obj, indent=2), encoding="utf-8")
        else:
            subprocess.run(cmd, cwd=ROOT, check=True)
    exhibits()
    print("Outputs:", OUT)


if __name__ == "__main__":
    main()
