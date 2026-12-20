"""Issue 21: replay the built-in monthly strategy in the unmodified AlphaLab SDK event engine.
Run in a fresh process, using quant-framework/.venv/bin/python. No network or GPU.
"""

import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

T0 = time.monotonic()
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs" / "issue21_capacity"
sys.path.insert(0, str(ROOT))
for key in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ[key] = "1"
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pyarrow as pa  # noqa: E402

pa.set_cpu_count(1)
pa.set_io_thread_count(1)

START, END = "2021-08-31", "2026-07-10"
AUMS = [
    10000,
    30000,
    100000,
    300000,
    1000000,
    3000000,
    10000000,
    30000000,
    50000000,
    100000000,
    200000000,
    300000000,
    500000000,
    750000000,
    1000000000,
    1500000000,
    2000000000,
    3000000000,
    5000000000,
    7500000000,
    10000000000,
]
# lots, fees, market impact, participation cap
CASES = {
    "frictionless": (0, 0, 0, 0),
    "lots": (1, 0, 0, 0),
    "base": (1, 1, 0, 0),
    "impact": (1, 1, 1, 0),
    "cap": (1, 1, 0, 1),
    "both": (1, 1, 1, 1),
}


def revision():
    if (ROOT / ".git").exists():
        try:
            return subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            pass
    return "unknown (no Git metadata)"


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def prepare():
    m = ROOT / "data/market/bars.parquet"
    f = ROOT / "data/fundamentals/fundamentals.parquet"
    d = pd.read_parquet(m).sort_values(["date", "symbol"])
    fin = pd.read_parquet(f).sort_values("available_date")
    fin = fin[fin.available_date.between(d.date.min(), d.date.max())].copy()
    fin["anchor_px"] = fin.market_cap / fin.shares
    pair = pd.merge_asof(
        fin,
        d,
        left_on="available_date",
        right_on="date",
        by="symbol",
        direction="backward",
    )
    units = pair.amount / pair.volume / pair.anchor_px
    assert 99 < units.median() < 101 and len(pair) > 5000
    import alphalab.execution.settlement as sett

    d = d[d.symbol.str.fullmatch(sett._MAINBOARD_SYMBOL)].copy()
    assert not d.duplicated(["date", "symbol"]).any()
    info = dict(
        symbols=d.symbol.nunique(),
        bars=len(d),
        days=d.date.nunique(),
        data_sha256=sha(m),
        fundamentals_sha256=sha(f),
        volume_crosschecks=len(pair),
        implied_shares_per_unit_median=units.median(),
    )
    dates = sorted(d.date.unique())
    d["volume"] *= 100.0
    # Use only information available through each date. No backfilling from future reports.
    pair["scale"] = pair.anchor_px / pair.close
    d = pd.merge_asof(
        d,
        pair[["available_date", "symbol", "scale"]].sort_values("available_date"),
        left_on="date",
        right_on="available_date",
        by="symbol",
        direction="backward",
    )
    vwap = d.amount / d.volume
    # If a split makes the last disclosed factor implausible, use the current day's VWAP
    # vs adjusted typical price. The return series itself always uses adjusted OHLC.
    estimate = vwap / ((d.high.astype(float) + d.low + d.close) / 3.0)
    use = d.scale.isna() | (vwap < 0.98 * d.low * d.scale) | (vwap > 1.02 * d.high * d.scale)
    d["raw_close"] = d.close.astype(float) * d.scale.mask(use, estimate)
    info["fallback_price_rows"] = int(use.sum())
    info["fallback_after_start"] = int((use & (d.date >= START)).sum())
    info["scale_vs_vwap_median_abs_error"] = float((d.raw_close / vwap - 1).abs().median())
    d = (
        d.set_index(["date", "symbol"])
        .reindex(
            pd.MultiIndex.from_product([dates, sorted(d.symbol.unique())], names=["date", "symbol"])
        )
        .reset_index()
    )
    d["is_suspended"] = d.close.isna()
    for c in ["close", "raw_close"]:
        d[c] = d.groupby("symbol")[c].ffill()
    for c in ["open", "high", "low"]:
        d[c] = d[c].fillna(d.close)
    d[["volume", "amount"]] = d[["volume", "amount"]].fillna(0.0)
    prev = d.groupby("symbol").close.shift()
    # Constant, common illustrative price gates. No historical limit or suspension feed in the sample.
    ref = prev.astype(float) * (d.raw_close / d.close)
    d["limit_up"] = ref * 1.0995
    d["limit_down"] = ref * 0.9005
    d = d.drop(columns=["available_date", "scale"]).dropna(subset=["close"])
    assert d[d.date >= START].raw_close.gt(0).all()
    return d, info


class Sample:
    def __init__(self, d):
        self.d = d

    def get_instruments(self, *args):
        return pd.DataFrame(dict(symbol=sorted(self.d.symbol.unique()), asset_type="CS"))

    def get_bars(self, symbols, start, end, **kwargs):
        return self.d.loc[self.d.date.between(start, end)].copy()


def ref_run(tmp, d):
    from alphalab import StrategyRepository, run_strategy_backtest
    from alphalab.strategy.builtins import DEFAULT_STRATEGY_SOURCE

    source = DEFAULT_STRATEGY_SOURCE.replace(
        'activation="next_session_open",',
        'activation="next_session_close", rules_version="cn-mainboard-v1",',
    )
    assert source != DEFAULT_STRATEGY_SOURCE
    with closing(StrategyRepository(tmp / "demo.db")) as repo:
        repo.create_project(
            "cap-research",
            name="Capacity / Top 10",
            source=source,
            settings={"portfolio_value": 100000000.0},
        )
        return run_strategy_backtest(
            repo,
            "cap-research",
            START,
            END,
            Sample(d),
            execution_data_policy="illustrative",
        )


def main(tmp):
    d, info = prepare()
    print("Prepared", info, flush=True)
    run = ref_run(tmp, d)
    print(
        "Reference",
        time.monotonic() - T0,
        len(run.executions),
        run.project["settings"],
        (1 + run.returns).prod(),
        run.executions[0]["target_weights"],
        flush=True,
    )
    print("Counter", run.diagnostics["execution_summary"], flush=True)
    (OUT / "signals.json").write_text(
        json.dumps(
            [
                dict(
                    date=e["decision_date"],
                    trade=e["entry_date"],
                    targets=e["target_weights"],
                )
                for e in run.executions
            ],
            indent=2,
        )
    )
    run.returns.to_csv(OUT / "reference.csv", header=["daily_return"])
    experiment(tmp, d, info, run)


def launch():
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cap21-") as x:
        tmp = Path(x)
        for label, sub in [
            ("RUNTIME", "runtime"),
            ("CACHE", "cache"),
            ("APP_DATA", "app"),
        ]:
            os.environ["ALPHALAB_" + label + "_DIR"] = str(tmp / sub)
        main(tmp)


# Cache the SDK event inputs, not the trading outcomes. Each scenario still uses
# run_strategy_backtest, _execute_target and the PR's quote_order, cash and NAV logic.
class IndexedDay:
    def __init__(self, x):
        self.x = x.drop_duplicates("symbol", keep="last").set_index("symbol")
        self.x.attrs["day"] = self.x.date.iloc[0]

    def drop_duplicates(self, *a, **kw):
        return self

    def set_index(self, *a, **kw):
        return self.x


class FrozenSession:
    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def configure(self, *a):
        pass


def metrics(r, name, aum):
    ret = r.returns
    years = (ret.index[-1] - ret.index[0]).days / 365.25
    nav = (1 + ret).cumprod()
    submitted = filled = cap_missed = direct = all_cost = 0.0
    by_event = []
    for e in r.executions:
        req = sum(o["quantity"] * o["price"] for o in e["orders"])
        got = sum(o["notional"] for o in e["orders"])
        lost = e["unfilled_notional_by_reason"]
        assert abs(req - got - sum(lost.values())) < 0.01, (req, got, lost)
        assert abs(sum(o["impact"] for o in e["orders"]) - e["impact_cost"] * e["capital"]) < 0.001
        if name in ["base", "lots", "frictionless", "impact"]:
            assert lost.get("capacity", 0) == 0
        if name not in ["impact", "both"]:
            assert e["impact_cost"] == 0.0
        submitted += req
        filled += got
        cap_missed += lost.get("capacity", 0)
        direct += e["impact_cost"]
        all_cost += e["total_cost"]
        by_event.append(
            dict(
                aum=aum,
                model=name,
                date=e["entry_date"],
                pre_trade_nav=e["capital"],
                requested_cny=req,
                filled_cny=got,
                impact_cny=e["impact_cost"] * e["capital"],
                cost_cny=e["total_cost"] * e["capital"],
                cap_missed_cny=lost.get("capacity", 0.0),
                other_missed_cny=req - got - lost.get("capacity", 0.0),
            )
        )
    return dict(
        aum=aum,
        model=name,
        cagr=float(nav.iloc[-1] ** (1 / years) - 1),
        gross_fill_ratio=filled / submitted,
        cap_missed_ratio=cap_missed / submitted,
        impact_bp_pa=direct * 10000 / years,
        costs_bp_pa=all_cost * 10000 / years,
        mean_cash=1 - r.weights.sum(axis=1).mean(),
        turnover_two_way_pa=sum(e["traded_weight"] for e in r.executions) / years,
        annual_vol=ret.std() * np.sqrt(252),
        sharpe_rf0=ret.mean() / ret.std() * np.sqrt(252),
        max_drawdown=(nav / nav.cummax() - 1).min(),
        end_nav=nav.iloc[-1],
    ), by_event


def experiment(tmp, d, info, run, on_ready=None):
    from alphalab import run_strategy_backtest
    from alphalab.execution import settlement as sett
    from alphalab.strategy import engine as eng

    tape = {pd.Timestamp(e["decision_date"]): e for e in run.executions}
    assert all(
        len(e["target_weights"]) == 10 and sum(e["target_weights"].values()) > 0.9999
        for e in tape.values()
    )
    history = eng._prepare_data(
        Sample(d),
        run.package,
        d.date.min(),
        pd.Timestamp(END),
        execution_data_policy="illustrative",
    )
    days = [(day, IndexedDay(x)) for day, x in history.bars.groupby("date")]
    assert all(
        pd.Timestamp(e["entry_date"]) == history.sessions[history.sessions.index(t) + 1]
        for t, e in tape.items()
    )
    cached = replace(history, bars=SimpleNamespace(groupby=lambda *a: days))
    prices = {(day, col): eng._prices(ix.x, col) for day, ix in days for col in ["open", "close"]}

    def price_fn(rows, field):
        return prices[rows.attrs["day"], field]

    def event(session, project, dt, *args, **kwargs):
        rec = tape[dt]
        decision = {"target_weights": dict(rec["target_weights"])}
        policy = {
            "rules_version": "cn-mainboard-v1",
            "activation": "next_session_close",
        }
        return (
            {},
            decision,
            dict(decision=decision, decision_date=rec["decision_date"], policy=policy),
            {},
        )

    reject = eng._trade_rejection_reason
    rc = {}

    def reject_cached(rows, symbol, field, *, side, strict_execution_data=False):
        key = (rows.attrs["day"], symbol, field, side, strict_execution_data)
        if key not in rc:
            rc[key] = reject(
                rows,
                symbol,
                field,
                side=side,
                strict_execution_data=strict_execution_data,
            )
        return rc[key]

    params = dict(sett.RULES)

    def rules(name):
        lots, fees, impact, cap = CASES[name]
        q = params.copy()
        if not lots:
            q["lot_size"] = 1e-6
        if not fees:
            for k in [
                "commission_rate",
                "minimum_commission",
                "sell_tax_rate",
                "transfer_rate",
            ]:
                q[k] = 0.0
        if not impact:
            q["impact_rate"] = 0.0
        if not cap:
            q["max_participation"] = 1e6
        return q

    curves = []
    events = []
    allret = {}

    def replay(name, aum):
        project = {
            **run.project,
            "settings": {**run.project["settings"], "portfolio_value": float(aum)},
        }
        with (
            patch.object(eng, "_project_package", lambda *a: (project, run.package)),
            patch.dict(sett.RULES, rules(name)),
        ):
            r = run_strategy_backtest(
                None,
                "cap-research",
                START,
                END,
                None,
                execution_data_policy="illustrative",
            )
        assert len(r.executions) == len(tape)
        assert all(
            (x["target_weights"], x["entry_date"]) == (y["target_weights"], y["entry_date"])
            for x, y in zip(r.executions, run.executions)
        )
        assert (r.weights.sum(axis=1) <= 1 + 1e-8).all()
        return r

    with ExitStack() as scope:
        # All trading decisions were generated by the original SDK run. The strategy's
        # position hook returns None. Never reuse this cache for a path-dependent signal.
        for key, fn in dict(
            _prepare_data=lambda *a, **kw: cached,
            SdkExecutionSession=FrozenSession,
            _event_needed=lambda m, k, t, s: k == "session_close" and t in tape,
            _run_event=event,
            _prices=price_fn,
            _available_symbols=lambda *a: (),
            _trade_rejection_reason=reject_cached,
        ).items():
            scope.enter_context(patch.object(eng, key, fn))
        check = replay("both", 100000000)
        info["replay_max_abs_return_error"] = float((check.returns - run.returns).abs().max())
        np.testing.assert_allclose(check.returns, run.returns, atol=1e-11, rtol=0)
        print("Validated full SDK path", info["replay_max_abs_return_error"], flush=True)
        if on_ready is not None:
            return on_ready(replay, params)
        for aum in AUMS:
            line = []
            for name in CASES:
                r = replay(name, aum)
                row, orders = metrics(r, name, aum)
                allret[f"{name}_{aum}"] = r.returns
                curves.append(row)
                events += orders
                line.append(round(row["cagr"] * 100, 4))
            print(
                round(time.monotonic() - T0, 1),
                aum,
                line,
                round(row["gross_fill_ratio"], 4),
                round(row["impact_bp_pa"], 3),
                flush=True,
            )
    pd.DataFrame(curves).to_csv(OUT / "results.csv", index=False)
    pd.DataFrame(allret).to_csv(OUT / "daily_returns.csv", index_label="date")
    pd.DataFrame(events).to_csv(OUT / "rebalance.csv", index=False)
    results = pd.DataFrame(curves)
    x = results.pivot(index="aum", columns="model", values="cagr")
    x["impact_without_cap_bp"] = (x.impact - x.base) * 1e4
    x["impact_with_cap_bp"] = (x.both - x.cap) * 1e4
    x["cap_without_impact_pp"] = (x.cap - x.base) * 100
    x["cap_with_impact_pp"] = (x.both - x.impact) * 100
    x["interaction_bp"] = (x.both - x.impact - x.cap + x.base) * 1e4
    x["shapley_impact_bp"] = (x.impact - x.base + x.both - x.cap) * 5000
    x["shapley_cap_bp"] = (x.cap - x.base + x.both - x.impact) * 5000
    assert np.allclose(x.shapley_impact_bp + x.shapley_cap_bp, (x.both - x.base) * 1e4)
    for name in ["base", "impact", "cap", "both"]:
        y = results[results.model == name].set_index("aum")
        for metric in ["gross_fill_ratio", "impact_bp_pa", "cap_missed_ratio"]:
            x[name + "_" + metric] = y[metric]
    x.to_csv(OUT / "attribution.csv")
    info.update(
        start=START,
        end=END,
        decisions=len(tape),
        sessions=len(run.returns),
        wall_seconds=round(time.monotonic() - T0, 2),
        cpus_visible=os.cpu_count(),
        version=platform.python_version(),
        pandas=pd.__version__,
        numpy=np.__version__,
        git=revision(),
        rules={k: rules(k) for k in CASES},
        sdk_source=run.package["source_sha256"],
        signal_hash=sha(OUT / "signals.json"),
    )
    (OUT / "metadata.json").write_text(json.dumps(info, indent=2))
    print("Finished", info["wall_seconds"], flush=True)


if __name__ == "__main__":
    launch()
