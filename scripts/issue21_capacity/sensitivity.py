"""Extra capacity checks. Single-process SDK replay, with one numerical thread."""

import json
import os
import tempfile
import time
from pathlib import Path

import run_capacity as sim

np, pd = sim.np, sim.pd
out = sim.OUT


def analyze(replay, params):
    original = params.copy()
    summary = []
    extra = []
    unfilled = []
    baseline = pd.read_csv(out / "results.csv").set_index(["aum", "model"])
    tape = pd.read_csv(out / "rebalance.csv")
    for participation in [0.05, 0.10, 0.20]:
        for aum in sim.AUMS:
            params["max_participation"] = participation
            params["impact_rate"] = original["impact_rate"]
            result = replay("both", aum)
            row, events = sim.metrics(result, "both", aum)
            events = pd.DataFrame(events)
            ratios = events.filled_cny / events.requested_cny
            assert len(ratios) == 59 and ratios.between(0, 1 + 1e-9).all()
            if participation == 0.10:
                for key in ("gross_fill_ratio", "cagr", "mean_cash", "impact_bp_pa"):
                    np.testing.assert_allclose(
                        row[key], baseline.loc[(aum, "both"), key], atol=1e-9
                    )
                prev = tape[(tape.aum == aum) & (tape.model == "both")]
                np.testing.assert_allclose(ratios, prev.filled_cny / prev.requested_cny, atol=1e-10)
            if aum in (100000000, 500000000, 1000000000, 10000000000):
                for e in result.executions:
                    loss = e["unfilled_notional_by_reason"]
                    unfilled.append(dict(aum=aum, cap=participation, date=e["entry_date"], **loss))
            summary.append(
                dict(
                    cap=participation,
                    **row,
                    pass_count=int((ratios >= 0.95).sum()),
                    n_rebalances=len(ratios),
                    p10=ratios.quantile(0.10),
                    median=ratios.median(),
                    minimum=ratios.min(),
                    max_shortfall_day=events.iloc[int(ratios.argmin())].date,
                    binds=int((events.cap_missed_cny > 0).sum()),
                )
            )
        print("Completed", participation, flush=True)
    for eta in [0.0005, 0.001, 0.002]:
        params.update(original)
        params["impact_rate"] = eta
        for key in ["impact", "both"]:
            r = replay(key, 1000000000)
            row, _ = sim.metrics(r, key, 1000000000)
            if eta == 0.001:
                np.testing.assert_allclose(
                    row["cagr"], baseline.loc[(1000000000, key), "cagr"], atol=1e-9
                )
            extra.append(dict(eta=eta, **row))
    params.update(original)
    x = pd.DataFrame(summary)
    x.to_csv(out / "participation_sensitivity.csv", index=False)
    pd.DataFrame(unfilled).fillna(0).to_csv(out / "shortfall_by_cause.csv", index=False)
    pd.DataFrame(extra).to_csv(out / "impact_sensitivity.csv", index=False)
    print("Max AUM by cutoff", flush=True)
    for t in [0.90, 0.95, 0.97]:
        print(t, x[x.gross_fill_ratio >= t].groupby("cap").aum.max().to_dict())
    print(
        x[x.aum.isin([200000000, 300000000, 500000000, 750000000, 1000000000, 1500000000])][
            ["cap", "aum", "gross_fill_ratio", "pass_count", "binds", "cagr"]
        ]
        .round(5)
        .to_string(index=False)
    )
    print(pd.DataFrame(extra)[["eta", "model", "cagr", "impact_bp_pa"]])
    print("Seconds", time.monotonic() - sim.T0)


def main():
    with tempfile.TemporaryDirectory(prefix="cap-verify-") as t:
        tmp = Path(t)
        for label, sub in [
            ("RUNTIME", "runtime"),
            ("CACHE", "cache"),
            ("APP_DATA", "app"),
        ]:
            os.environ["ALPHALAB_" + label + "_DIR"] = str(tmp / sub)
        data, info = sim.prepare()
        run = sim.ref_run(tmp, data)
        freeze = json.loads((out / "signals.json").read_text())
        assert freeze == [
            dict(
                date=e["decision_date"],
                trade=e["entry_date"],
                targets=e["target_weights"],
            )
            for e in run.executions
        ]
        sim.experiment(tmp, data, info, run, on_ready=analyze)


if __name__ == "__main__":
    main()
