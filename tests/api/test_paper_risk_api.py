"""The HTTP doors: a direct call cannot skip the rules, and stale previews are refused."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from alphalab import ResultStore, create_default_engine
from apps.api.routers import paper
from apps.api.services import paper_risk_service, paper_service, result_service


@pytest.fixture
def client(tmp_path, monkeypatch):
    database = tmp_path / "paper.db"
    for module in (result_service, paper_service, paper_risk_service):
        monkeypatch.setattr(module, "ResultStore", lambda: ResultStore(database))
    monkeypatch.setattr(paper_service, "max_weight", lambda conn, project_id: 1.0)

    engine = create_default_engine()
    symbols = engine.get_symbols()[:3]
    latest = engine.get_latest_date()
    # The demo history has adjusted closes only. Supply an explicit synthetic raw session.
    monkeypatch.setattr(
        paper_service,
        "session_quotes",
        lambda profile, symbols: (
            latest,
            {
                symbol: {"price": 10.0, "volume": 1_000_000, "amount": 10_000_000}
                for symbol in symbols
            },
        ),
    )
    store = ResultStore(database)
    store.ensure_backtest_subject("sdk-v1-default", "projects/sdk-v1-default")
    signal_id = store.save_signal(
        "sdk-v1-default",
        (date.fromisoformat(str(latest)[:10]) - timedelta(days=1)).isoformat(),
        {symbol: 0.05 for symbol in symbols},
        status="pending",
        profile="demo",
    )
    store.close()

    app = FastAPI()
    app.include_router(paper.router)
    return SimpleNamespace(
        api=TestClient(app),
        database=database,
        symbols=symbols,
        signal_id=signal_id,
    )


def account(client) -> dict:
    response = client.api.get(
        "/api/paper/account", params={"account_id": "paper", "profile": "demo"}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_a_direct_api_order_cannot_bypass_the_hard_rules(client):
    before = account(client)
    response = client.api.post(
        "/api/paper/orders",
        json={
            "symbol": client.symbols[0],
            "action": "buy",
            "quantity": 200_000,
            "profile": "demo",
            "account_id": "paper",
        },
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["blocking"]
    assert detail["policy"] == "account:paper v1"
    assert any(item["rule"] == "max_order_value" for item in detail["blocking"])

    after = account(client)
    assert after["account"]["cash"] == before["account"]["cash"]
    assert after["positions"] == before["positions"]


def test_execute_requires_the_preview_and_refuses_a_stale_one(client):
    preview = client.api.post(
        "/api/paper/rebalance/preview",
        json={"signal_id": client.signal_id, "profile": "demo", "account_id": "paper"},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["allowed"] is True

    missing = client.api.post(
        "/api/paper/rebalance/execute",
        json={
            "signal_id": client.signal_id,
            "profile": "demo",
            "account_id": "paper",
            "confirm": True,
        },
    )
    assert missing.status_code == 409, missing.text

    stale = client.api.post(
        "/api/paper/rebalance/execute",
        json={
            "signal_id": client.signal_id,
            "profile": "demo",
            "account_id": "paper",
            "confirm": True,
            "preview_id": "an-old-approval",
        },
    )
    assert stale.status_code == 409, stale.text
    assert "out of date" in str(stale.json()["detail"])

    filled = client.api.post(
        "/api/paper/rebalance/execute",
        json={
            "signal_id": client.signal_id,
            "profile": "demo",
            "account_id": "paper",
            "confirm": True,
            "preview_id": body["preview_id"],
        },
    )
    assert filled.status_code == 200, filled.text
    assert filled.json()["status"] == "filled"
    assert filled.json()["orders_created"] == len(body["orders"])

    replay = client.api.post(
        "/api/paper/rebalance/execute",
        json={
            "signal_id": client.signal_id,
            "profile": "demo",
            "account_id": "paper",
            "confirm": True,
            "preview_id": body["preview_id"],
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == filled.json()


def test_policy_versions_are_readable_and_change_the_verdict(client):
    first = client.api.get("/api/paper/risk/policy")
    assert first.status_code == 200
    assert first.json()["active"]["version"] == 1

    published = client.api.post(
        "/api/paper/risk/policy",
        json={
            "reason": "Tighten the order cap",
            "limits": {"max_order_value": 1_000.0},
            "account_id": "paper",
        },
    )
    assert published.status_code == 200, published.text
    assert published.json()["active"]["version"] == 2

    history = client.api.get("/api/paper/risk/policy").json()
    assert [item["version"] for item in history["versions"]] == [1, 2]
    assert history["versions"][0]["reason"].startswith("Baseline")

    blocked = client.api.post(
        "/api/paper/rebalance/preview",
        json={"signal_id": client.signal_id, "profile": "demo", "account_id": "paper"},
    )
    assert blocked.json()["allowed"] is False
    assert blocked.json()["policy"]["version"] == 2


def test_a_bad_policy_payload_is_a_readable_422(client):
    response = client.api.post(
        "/api/paper/risk/policy",
        json={"reason": "", "limits": {"max_order_value": 1.0}},
    )
    assert response.status_code == 422

    typo = client.api.post(
        "/api/paper/risk/policy",
        json={"reason": "typo", "limits": {"max_order_valu": 1.0}},
    )
    assert typo.status_code == 422
    assert "max_order_valu" in typo.text


def test_holdings_risk_and_the_audit_are_exposed(client):
    preview = client.api.post(
        "/api/paper/rebalance/preview",
        json={"signal_id": client.signal_id, "profile": "demo", "account_id": "paper"},
    ).json()
    client.api.post(
        "/api/paper/rebalance/execute",
        json={
            "signal_id": client.signal_id,
            "profile": "demo",
            "account_id": "paper",
            "confirm": True,
            "preview_id": preview["preview_id"],
        },
    )

    analysis = client.api.post(
        "/api/paper/risk/analysis",
        json={"account_id": "paper", "profile": "demo"},
    )
    assert analysis.status_code == 200, analysis.text
    body = analysis.json()
    assert body["input_hash"]
    assert body["portfolio"]["evaluated"] is True
    assert body["disclaimer"]
    assert body["assumptions"]["lookback_days"] >= 60

    audit = client.api.get("/api/paper/risk/evaluations", params={"account_id": "paper"})
    assert audit.status_code == 200
    doors = [item["door"] for item in audit.json()]
    assert "rebalance_preview" in doors
    assert all(item["snapshot_id"] for item in audit.json())


def test_lost_ack_after_policy_change_returns_original_receipt(client):
    api = client.api
    payload = {
        "account_id": "paper",
        "profile": "demo",
        "signal_id": client.signal_id,
        "idempotency_key": "rebalance-1",
    }
    preview = api.post("/api/paper/rebalance/preview", json=payload).json()
    request = {**payload, "confirm": True, "preview_id": preview["preview_id"]}
    first = api.post("/api/paper/rebalance/execute", json=request)
    assert first.status_code == 200 and first.json()["fill_ids"]
    changed = api.post(
        "/api/paper/risk/policy",
        json={
            "reason": "Tighten after settlement",
            "limits": {"max_order_value": 5},
        },
    )
    assert changed.json()["active"]["version"] == 2
    retry = api.post("/api/paper/rebalance/execute", json=request)
    assert retry.status_code == 200 and retry.json() == first.json()
    fresh = api.post(
        "/api/paper/orders",
        json={
            "symbol": client.symbols[0],
            "action": "buy",
            "quantity": 100,
            "profile": "demo",
            "signal_id": client.signal_id,
            "idempotency_key": "new-order",
        },
    )
    assert fresh.status_code == 409
    assert any(row["rule"] == "max_order_value" for row in fresh.json()["detail"]["blocking"])
    fills = api.get("/api/paper/fills").json()
    assert {row["id"] for row in fills} == set(first.json()["fill_ids"])
