"""Recalculate the reported metrics from generated data after the two sweeps."""

import json

from run_capacity import OUT as p
from run_capacity import np, pd


def check():
    x = pd.read_csv(p / "results.csv")
    t = pd.read_csv(p / "daily_returns.csv", index_col=0, parse_dates=True)
    z = pd.read_csv(p / "rebalance.csv")
    v = pd.read_csv(p / "attribution.csv", index_col="aum")
    s = json.loads((p / "signals.json").read_text())
    years = (t.index[-1] - t.index[0]).days / 365.25
    assert x.shape[0] == 126 and len(t) == 1175 and len(z) == 126 * 59 and len(s) == 59
    assert len(set(item["date"] for item in s)) == 59
    for item in s:
        trade = t.index[t.index.get_loc(item["date"]) + 1]
        assert (
            item["trade"] == str(trade.date())
            and len(item["targets"]) == 10
            and set(item["targets"].values()) == {0.1}
        )
    for r in x.itertuples():
        nav = (1 + t[f"{r.model}_{r.aum}"]).prod()
        zz = z[z.model.eq(r.model) & z.aum.eq(r.aum)]
        assert len(zz) == 59
        np.testing.assert_allclose(
            [
                nav,
                nav ** (1 / years) - 1,
                zz.filled_cny.sum() / zz.requested_cny.sum(),
                (zz.impact_cny / zz.pre_trade_nav).sum() * 1e4 / years,
            ],
            [r.end_nav, r.cagr, r.gross_fill_ratio, r.impact_bp_pa],
            atol=1e-10,
            rtol=0,
        )
        assert (zz.filled_cny <= zz.requested_cny + 0.01).all()
        assert (zz.cap_missed_cny >= -0.01).all()
        assert (zz.other_missed_cny >= -0.01).all()
        if r.model in ["impact", "base", "lots", "frictionless"]:
            assert zz.cap_missed_cny.sum() == 0
        if r.model not in ["impact", "both"]:
            assert zz.impact_cny.sum() == 0
    ref = pd.read_csv(p / "reference.csv", index_col=0)
    np.testing.assert_allclose(t.both_100000000, ref.daily_return, rtol=0, atol=1e-11)
    np.testing.assert_allclose(
        v.shapley_impact_bp + v.shapley_cap_bp, (v.both - v.base) * 10000, atol=1e-8
    )
    assert list(v[v.both_gross_fill_ratio.ge(0.95)].index) == [
        10000000,
        30000000,
        50000000,
        100000000,
        200000000,
        300000000,
        500000000,
    ]
    print(
        "126 runs, 7434 event summaries, 1175 daily returns per run, 59 signals. All checks passed."
    )


if __name__ == "__main__":
    check()
