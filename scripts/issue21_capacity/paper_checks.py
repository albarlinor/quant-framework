"""Reproduce the extra issue 21 review scenarios. Run in a fresh Python process."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
SYMBOL = "600000.SH"
PROJECT = "classroom"


def run(root):
    for var, sub in [("RUNTIME", "runtime"), ("APP_DATA", "app"), ("CACHE", "cache")]:
        os.environ[f"ALPHALAB_{var}_DIR"] = str(root / sub)
    import pandas as pd

    from alphalab import ResultStore
    from alphalab.dataio.catalog import DataCatalog
    from alphalab.execution.ledger import configure_account, sleeve_id
    from alphalab.execution.settlement import RULES
    from alphalab.strategy.engine import _execute_target
    from apps.api.services.paper_service import run_paper

    def market(day, limits=(11.0, 9.0)):
        row = dict(
            date=pd.Timestamp(day),
            symbol=SYMBOL,
            raw_close=10.0,
            close=10.0,
            amount=100000.0,
            volume=10000.0,
            limit_up=limits[0],
            limit_down=limits[1],
        )
        catalog = DataCatalog(root / "runtime")
        for dataset, fields in [
            ("rq.bars", row),
            ("rq.paused", dict(date=row["date"], symbol=SYMBOL, paused=False)),
        ]:
            path = catalog.path(dataset)
            path.mkdir(parents=True, exist_ok=True)
            pd.DataFrame([fields]).to_parquet(path / "session.parquet", index=False)
        return pd.DataFrame([{**row, "is_suspended": False}])

    def signal(strategy, day, targets):
        with closing(ResultStore()) as store:
            store.ensure_backtest_subject(PROJECT, PROJECT)
            src = json.dumps({"strategy": strategy, "target_weights": targets}, sort_keys=True)
            return store.save_signal(
                PROJECT,
                day,
                targets,
                profile="runtime",
                strategy_key=strategy,
                revision=1,
                source_sha256=hashlib.sha256(src.encode()).hexdigest(),
            )

    def execute(account, signal_id):
        request = dict(account_id=account, signal_id=signal_id, profile="runtime")
        preview = run_paper(**request)
        request.update(execute=True, confirm=True, preview_id=preview["preview_id"])
        report = run_paper(**request)
        assert report == run_paper(**request)
        assert report["reconciliation"]["balanced"]
        return report

    def sdk(rows, targets, cash, shares):
        capital = cash + shares * 10
        _, _, _, audit = _execute_target(
            {
                "decision": {"target_weights": targets},
                "policy": {"rules_version": RULES["version"]},
            },
            {SYMBOL: shares * 10 / capital} if shares else {},
            cash / capital,
            {SYMBOL: 10.0} if shares else {},
            rows,
            1.0,
            field="close",
            project={"settings": {"portfolio_value": capital}},
            strict_execution_data=True,
            session=None,
            as_of=rows.iloc[0]["date"],
            event="session_close",
            execution_data_fill=False,
        )
        return audit

    def order(report):
        item = report["orders"][0]
        return {
            k: item[k]
            for k in ("action", "quantity", "fill_quantity", "status", "reason", "total_cost")
        }

    result = {}
    market("2025-01-03")
    budget = {"value": 80000.0, "trend": 120000.0}
    targets = {SYMBOL: 0.1}
    signals = {key: signal(key, "2025-01-02", targets) for key in budget}
    for account, sequence in [
        ("value_first", ["value", "trend"]),
        ("trend_first", ["trend", "value"]),
    ]:
        with closing(ResultStore()) as store:
            configure_account(
                store, account, 200000.0, {sleeve_id(PROJECT, k): v for k, v in budget.items()}
            )
        receipts = {key: execute(account, signals[key]) for key in sequence}
        final = receipts[sequence[-1]]
        costs = sum(report["total_cost"] for report in receipts.values())
        assert math.isclose(final["account"]["cash"], 190000 - costs, abs_tol=1e-6)
        result[account] = dict(
            orders={key: order(report) for key, report in receipts.items()},
            cash=final["account"]["cash"],
            costs=costs,
            balanced=final["reconciliation"]["balanced"],
            cash_difference=final["reconciliation"]["cash_difference"],
        )
    # Advance to a new session before selling the value sleeve's opening holdings.
    rows = market("2025-01-06")
    flat = execute("value_first", signal("value", "2025-01-03", {}))
    assert flat["price_date"] == "2025-01-06" and flat["starting_holdings"][SYMBOL] == 800
    result["all_cash"] = dict(
        paper=order(flat),
        sdk=order(sdk(rows, {}, flat["starting_cash"], 800)),
        failed_checks=[c["name"] for c in flat["checks"] if not c["passed"]],
    )
    assert result["value_first"]["orders"]["trend"]["fill_quantity"] == 200
    assert result["trend_first"]["orders"]["value"]["fill_quantity"] == 0
    return result


if __name__ == "__main__":
    with TemporaryDirectory(prefix="issue21-check-") as temp:
        print(json.dumps(run(Path(temp)), indent=2, allow_nan=False))
