"""Versioned policy evaluation and frozen holdings-risk analysis."""

from __future__ import annotations

from dataclasses import replace

import pandas as pd

from alphalab import ResultStore
from alphalab.analytics.holdings_risk import (
    HoldingsRiskParameters,
    analyse,
    frozen_inputs,
    input_hash,
)
from alphalab.dataio import MissingDataError
from alphalab.execution.risk_guard import (
    AccountSnapshot,
    PositionSnapshot,
    account_risk_metrics,
    pause_breaches,
    resume_decision,
)
from alphalab.execution.risk_policy import (
    SCOPE_ACCOUNT,
    SCOPE_STRATEGY,
    RiskPolicy,
    default_policy,
    policy_from_payload,
    policy_identity,
)
from apps.api.services.data_service import _engine


class RiskBlockedError(ValueError):
    """A hard risk rule refused the proposal; ``detail`` carries the findings."""

    def __init__(self, detail: dict):
        super().__init__(str(detail.get("message") or "Blocked by a risk rule"))
        self.detail = detail


class StalePreviewError(ValueError):
    """The approved preview no longer describes the account it would change."""

    def __init__(self, detail: dict):
        super().__init__(str(detail.get("message") or "The approved preview is out of date"))
        self.detail = detail


def _blocked_detail_from_preview(preview: dict) -> dict:
    blocking = list(preview.get("blocking") or [])
    first = blocking[0] if blocking else None
    return {
        "message": (
            f"Blocked by {len(blocking)} risk rule(s): {first['message']}"
            if first is not None
            else "Blocked by a risk rule"
        ),
        "policy": (preview.get("policy") or {}).get("label"),
        "preview_id": preview.get("preview_id"),
        "blocking": blocking,
        "warnings": list(preview.get("warnings") or []),
        "info": list(preview.get("info") or []),
        "checks": list(preview.get("checks") or []),
    }


def paper_risk_policy(account_id: str = "paper", strategy_id: str | None = None) -> dict:
    """The policy in force plus its full version history."""
    store = ResultStore()
    try:
        policy = _policy_for(store, account_id, strategy_id)
        versions = store.list_risk_policy_versions(policy.policy_id)
        account = store.paper_account(account_id)
    finally:
        store.close()
    return {
        "active": policy.to_json(),
        "versions": [_policy_version_summary(item) for item in versions],
        "account": account,
        "scope": {"account_id": account_id, "strategy_id": strategy_id},
    }


def _policy_version_summary(record: dict) -> dict:
    policy = RiskPolicy.from_record(record)
    return {
        "policy_id": policy.policy_id,
        "version": policy.version,
        "reason": policy.reason,
        "author": policy.author,
        "created_at": policy.created_at,
        "limits": policy.limits.as_dict(),
        "pause": policy.pause.as_dict(),
        "label": policy.label,
    }


def publish_paper_risk_policy(
    payload: dict,
    *,
    account_id: str = "paper",
    strategy_id: str | None = None,
) -> dict:
    """Append a new policy version and activate it. Old versions are untouched."""
    store = ResultStore()
    try:
        # A caller may address the scope through the payload instead of the
        # transport field; both must resolve to the same document.
        if strategy_id is None and str(payload.get("scope") or "") == SCOPE_STRATEGY:
            strategy_id = str(payload.get("scope_id") or "").strip() or None
        document = _policy_document(store, account_id, strategy_id)
        if strategy_id and not payload.get("scope"):
            payload = {**payload, "scope": SCOPE_STRATEGY, "scope_id": strategy_id}
        proposal = policy_from_payload(payload, base=document)
        saved = store.save_risk_policy(proposal.to_record())
        store.activate_risk_policy(
            account_id,
            proposal.policy_id,
            proposal.version,
            scope=proposal.scope,
            scope_id=proposal.scope_id,
            reason=proposal.reason,
        )
        versions = store.list_risk_policy_versions(proposal.policy_id)
    finally:
        store.close()
    return {
        "active": RiskPolicy.from_record(saved).to_json(),
        "versions": [_policy_version_summary(item) for item in versions],
    }


def resume_paper_risk(account_id: str = "paper", reason: str = "") -> dict:
    """Clear a pause explicitly, recording why."""
    if not str(reason or "").strip():
        raise ValueError("resume requires a reason")
    store = ResultStore()
    try:
        account = store.resume_paper_account(account_id, reason)
        store.save_risk_evaluation(
            {
                "account_id": account_id,
                "door": "manual_resume",
                "verdict": "resumed",
                "findings": [
                    {
                        "rule": "resume",
                        "severity": "info",
                        "message": str(reason),
                        "observed": None,
                        "limit": None,
                        "symbol": None,
                    }
                ],
                "orders": [],
                "snapshot_id": "",
                "policy_id": "",
                "policy_version": 0,
            }
        )
    finally:
        store.close()
    return {"account": account, "reason": reason}


def list_paper_risk_evaluations(account_id: str = "paper", limit: int = 50) -> list[dict]:
    store = ResultStore()
    try:
        return store.list_risk_evaluations(account_id, limit=limit)
    finally:
        store.close()


def _policy_for(store: ResultStore, account_id: str, strategy_id: str | None = None) -> RiskPolicy:
    """The policy in force for this account or strategy, seeding a baseline once.

    Only the *account* document is seeded automatically. A strategy-scoped
    document exists only once someone publishes an override, so a preview never
    invents a second rulebook just because it names a strategy.
    """
    record = store.active_risk_policy(account_id, strategy_id)
    if record is None:
        seeded = default_policy(
            policy_id=policy_identity(account_id),
            scope=SCOPE_ACCOUNT,
        )
        store.save_risk_policy(seeded.to_record())
        store.activate_risk_policy(
            account_id,
            seeded.policy_id,
            seeded.version,
            scope=SCOPE_ACCOUNT,
            scope_id="",
            reason="Seeded baseline policy for this paper account",
        )
        record = store.active_risk_policy(account_id, strategy_id)
    if record is None:
        raise ValueError("no risk policy could be activated for this paper account")
    return RiskPolicy.from_record(record)


def _policy_document(
    store: ResultStore, account_id: str, strategy_id: str | None = None
) -> RiskPolicy:
    """The version history to extend when publishing.

    An account and each strategy override own separate documents, so publishing on
    one account cannot collide with another account's version numbers, and a
    strategy override keeps its own history instead of rewriting the account's.
    """
    identity = policy_identity(account_id, strategy_id)
    latest = store.get_risk_policy(identity)
    if latest is not None:
        return RiskPolicy.from_record(latest)
    effective = _policy_for(store, account_id, strategy_id)
    seeded = replace(
        effective,
        policy_id=identity,
        version=1,
        scope=SCOPE_STRATEGY if strategy_id else SCOPE_ACCOUNT,
        scope_id=strategy_id or "",
        reason=(
            f"Seeded from {effective.label} so this document has its own version history; "
            f"the effective rules are copied, not shared."
        ),
        created_at=None,
    )
    store.save_risk_policy(seeded.to_record())
    return RiskPolicy.from_record(store.get_risk_policy(identity) or seeded.to_record())


def _average_daily_volumes(
    engine, symbols: list[str], price_date: str | None, lookback_days: int
) -> dict[str, float]:
    if not symbols or not price_date:
        return {}
    try:
        start = (pd.Timestamp(price_date) - pd.Timedelta(days=max(lookback_days * 2, 45))).strftime(
            "%Y-%m-%d"
        )
        bars = engine.get_bars(
            symbols,
            start,
            price_date,
            fields=["close", "volume"],
            strict=False,
            use_cache=False,
        )
    except (KeyError, ValueError, MissingDataError):
        return {}
    if bars.empty or "volume" not in bars.columns:
        return {}
    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    recent = frame.sort_values("date").groupby("symbol").tail(int(lookback_days))
    volumes = recent.groupby("symbol")["volume"].mean()
    return {
        str(symbol).upper(): float(value)
        for symbol, value in volumes.items()
        if pd.notna(value) and float(value) > 0
    }


def _build_snapshot(
    store: ResultStore,
    *,
    account_id: str,
    engine,
    account: dict,
    positions: list[dict],
    prices: dict,
    price_date: str,
    strategy_id: str | None = None,
) -> tuple:
    """Freeze the account, decide a pause or resume, and return (snapshot, policy)."""
    policy = _policy_for(store, account_id, strategy_id)
    nav_frame = store.paper_nav(account_id, limit=500)
    volumes = _average_daily_volumes(
        engine, sorted(prices), price_date, policy.limits.volume_lookback_days
    )
    frozen_positions = []
    for row in positions:
        symbol = str(row["symbol"]).upper()
        price = prices.get(symbol)
        if price is None:
            market_price = row.get("market_price")
            price = float(market_price) if pd.notna(market_price) else None
        quantity = float(row["quantity"])
        frozen_positions.append(
            PositionSnapshot(
                symbol=symbol,
                quantity=quantity,
                avg_cost=float(row.get("avg_cost") or 0.0),
                price=price,
                market_value=(quantity * float(price)) if price is not None else None,
            )
        )
    snapshot = AccountSnapshot(
        account_id=account_id,
        cash=float(account["cash"]),
        initial_cash=float(account.get("initial_cash") or account["cash"]),
        equity=float(account["equity"]),
        positions=tuple(frozen_positions),
        prices={key: float(value) for key, value in prices.items()},
        volumes=volumes,
        nav=tuple(
            (str(row["date"]), float(row["equity"]))
            for row in nav_frame.to_dict("records")
            if pd.notna(row.get("equity"))
        ),
        price_date=price_date,
        status=str(account.get("status") or "active"),
        pause_reason=account.get("pause_reason"),
        paused_at=account.get("paused_at"),
        policy_id=policy.policy_id,
        policy_version=policy.version,
    )
    if snapshot.status == "paused":
        allowed, reason = resume_decision(
            policy,
            account_risk_metrics(snapshot),
            paused_at=snapshot.paused_at,
        )
        if allowed:
            store.resume_paper_account(account_id, reason)
            snapshot = replace(snapshot, status="active", pause_reason=None, paused_at=None)
    return snapshot, policy


def _persist_pause(store: ResultStore, policy: RiskPolicy, snapshot: AccountSnapshot) -> None:
    if snapshot.status == "paused":
        return
    reasons = pause_breaches(policy, account_risk_metrics(snapshot))
    if reasons:
        store.pause_paper_account(snapshot.account_id, "; ".join(reasons))


def _record_evaluation(
    store: ResultStore,
    verdict,
    *,
    door: str,
    orders: list[dict],
    strategy_id: str | None = None,
    signal_id: str | None = None,
    preview_id: str | None = None,
) -> dict:
    snapshot_id = store.save_risk_snapshot(verdict.snapshot.snapshot_record())
    evaluation_id = store.save_risk_evaluation(
        {
            "account_id": verdict.snapshot.account_id,
            "door": door,
            "strategy_id": strategy_id,
            "signal_id": signal_id,
            "preview_id": preview_id or verdict.preview_id,
            "snapshot_id": snapshot_id,
            "policy_id": verdict.policy.policy_id,
            "policy_version": verdict.policy.version,
            "verdict": verdict.status,
            "findings": [item.as_dict() for item in verdict.findings],
            "orders": orders,
        }
    )
    return {"snapshot_id": snapshot_id, "evaluation_id": evaluation_id}


def _price_history(
    profile: str, symbols: list[str], price_date: str | None, lookback_days: int
) -> dict[str, list[list]]:
    if not symbols or not price_date:
        return {}
    engine = _engine(profile)
    start = (pd.Timestamp(price_date) - pd.Timedelta(days=int(lookback_days * 1.7) + 45)).strftime(
        "%Y-%m-%d"
    )
    bars = engine.get_bars(
        symbols,
        start,
        price_date,
        fields=["close"],
        strict=False,
        use_cache=False,
    )
    if bars.empty:
        return {}
    frame = bars[["date", "symbol", "close"]].dropna()
    frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    frame = frame.sort_values("date").groupby("symbol").tail(int(lookback_days))
    series: dict[str, list[list]] = {}
    for symbol, group in frame.groupby("symbol"):
        series[str(symbol).upper()] = [
            [str(row["date"]), float(row["close"])] for row in group.to_dict("records")
        ]
    return series


def paper_risk_analysis(
    *,
    account_id: str = "paper",
    profile: str = "demo",
    parameters: dict | None = None,
) -> dict:
    """Holdings risk for the account as it stands, replayed from frozen inputs."""
    parameters = HoldingsRiskParameters(**(parameters or {}))
    store = ResultStore()
    try:
        positions = store.list_paper_positions(account_id)
        symbols = (
            [str(value).upper() for value in positions["symbol"].tolist()]
            if not positions.empty
            else []
        )
        from apps.api.services.paper_service import session_quotes

        price_date, quotes = session_quotes(profile, symbols)
        prices = {symbol: q["price"] for symbol, q in quotes.items() if q["price"]}
        account = store.mark_paper_positions(prices, price_date, account_id=account_id)
        positions = store.list_paper_positions(account_id)
    finally:
        store.close()

    holdings = []
    for row in positions.to_dict("records"):
        symbol = str(row["symbol"]).upper()
        price = prices.get(symbol)
        if price is None:
            market_price = row.get("market_price")
            price = float(market_price) if pd.notna(market_price) else None
        if price is None or price <= 0:
            continue
        quantity = float(row["quantity"])
        holdings.append(
            {
                "symbol": symbol,
                "quantity": quantity,
                "price": float(price),
                "market_value": quantity * float(price),
            }
        )
    series = _price_history(
        profile, [item["symbol"] for item in holdings], price_date, parameters.lookback_days
    )
    inputs = frozen_inputs(
        holdings=holdings,
        series=series,
        price_date=price_date,
        parameters=parameters,
        source=profile,
    )
    digest = input_hash(inputs)

    store = ResultStore()
    try:
        cached = store.get_risk_analysis(digest)
        if cached is not None:
            return {
                **cached["result"],
                "cached": True,
                "stored_at": cached["created_at"],
                "account": account,
            }
        result = analyse(inputs)
        store.save_risk_analysis(
            {
                "input_hash": digest,
                "account_id": account_id,
                "price_date": price_date,
                "inputs": inputs,
                "result": result,
            }
        )
    finally:
        store.close()
    return {**result, "cached": False, "account": account}
