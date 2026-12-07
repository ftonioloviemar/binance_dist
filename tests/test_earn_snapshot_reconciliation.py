from __future__ import annotations

import argparse
import sqlite3
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import app
from binance_client import Balance, BinanceClient, SimpleEarnPosition, SimpleEarnProduct
from config import EnvSettings
from portfolio import RebalanceDecision
from performance import compare_snapshots
from performance_store import record_portfolio_snapshot


def position(product, asset, amount, redeemable=None):
    return SimpleEarnPosition(product, asset, amount,
                              amount if redeemable is None else redeemable, True)


def product(product_id, asset):
    return SimpleEarnProduct(product_id, asset, "PURCHASING", True, True, True,
                             0, None, None, None, None)


def run_case(monkeypatch, tmp_path, *, before, after, redeem_response=None,
             subscribe_response=None, subscribe=0, dry_run=False, after_payload=None,
             before_payload=None):
    monkeypatch.chdir(tmp_path)
    calls, snapshots, steps = [], [], []
    redeem_response = {"success": True} if redeem_response is None else redeem_response
    subscribe_response = {"success": True} if subscribe_response is None else subscribe_response
    spot = [Balance("USDQ", 10, 0)]
    if subscribe:
        spot.append(Balance("TEST", subscribe, 0))

    class Auditor:
        run_id = "synthetic"
        def start_run(self, **kwargs): pass
        def log_step(self, **kwargs): steps.append(kwargs)
        def log_exception(self, **kwargs): steps.append({"name": "exception", **kwargs})
        def finalize_run(self, status): pass
        def close(self): pass

    class Client:
        def __init__(self, **kwargs):
            self.earn_reads = 0
            self.last_simple_earn_positions_complete = True
        def get_account_balances(self):
            calls.append("spot")
            return spot
        def get_simple_earn_flexible_positions(self):
            calls.append("earn")
            self.earn_reads += 1
            if self.earn_reads == 1:
                if before_payload is not None:
                    return BinanceClient.get_simple_earn_flexible_positions(self)
                return before
            if after_payload is not None:
                return BinanceClient.get_simple_earn_flexible_positions(self)
            if isinstance(after, Exception):
                raise after
            return after
        def _request(self, method, path, params, *, signed):
            calls.append(("position_request", method, path))
            return before_payload if self.earn_reads == 1 else after_payload
        def get_simple_earn_flexible_products(self):
            return {"p1": product("p1", "TEST")} if subscribe else {}
        def get_exchange_info(self): return {}
        def redeem_simple_earn_flexible(self, *, product_id, amount):
            calls.append(("redeem", product_id, amount))
            if isinstance(redeem_response, Exception): raise redeem_response
            return redeem_response
        def subscribe_simple_earn_flexible(self, *, product_id, amount):
            calls.append(("subscribe", product_id, amount))
            if isinstance(subscribe_response, Exception): raise subscribe_response
            return subscribe_response
        def close(self): pass

    monkeypatch.setattr(app, "BinanceClient", Client)
    monkeypatch.setattr(app, "AuditLogger", Auditor)
    monkeypatch.setattr(app, "load_env_settings", lambda recv_window: EnvSettings(
        api_key="fake", api_secret="fake", testnet=True,
        base_url="https://invalid.example", recv_window=recv_window,
        simple_earn_enabled=True, ai_provider="off"))
    monkeypatch.setattr(app, "fetch_macro_snapshot", lambda: SimpleNamespace(data={}, errors=[], sources={}))
    monkeypatch.setattr(app, "_fetch_asset_prices", lambda *_args: {"TEST": 1, "ALT": 1})
    monkeypatch.setattr(app, "_ensure_target_prices", lambda _client, values, *_args: values)
    monkeypatch.setattr(app, "record_portfolio_snapshot", lambda _path, payload: snapshots.append(payload))
    monkeypatch.setattr(app, "_build_shadow_run", lambda **kwargs: None)
    monkeypatch.setattr(app, "filter_dust_positions", lambda snapshot, *_args: (snapshot, {}))
    monkeypatch.setattr(app, "decide_rebalance", lambda *_args: RebalanceDecision(True, {"TEST": .5}))
    monkeypatch.setattr(app, "rebalance_has_tradable_orders", lambda **kwargs: True)
    monkeypatch.setattr(app, "build_trades", lambda **kwargs: [object()])
    monkeypatch.setattr(app, "filter_anti_churn_trades", lambda **kwargs: kwargs["trades"])
    monkeypatch.setattr(app, "_init_available_balances", lambda *_args: {})
    monkeypatch.setattr(app, "_fetch_fee_reference_prices", lambda *_args: {})
    monkeypatch.setattr(app, "execute_trades", lambda **kwargs: calls.append("trade"))
    monkeypatch.setattr(app, "_print_summary", lambda *_args: None)
    args = argparse.Namespace(command="rebalance", dry_run=dry_run, profile="moderate",
        drift=.01, max_slippage=.003, min_notional=0., targets="USDQ=1", quote="USDQ",
        recv_window=5000, config_path=Path("missing.toml"), adaptive=False)
    assert app.run_rebalance(args) == 0
    return snapshots, calls, steps


@pytest.mark.parametrize("after_amount,quality", [
    (6, "complete"), (6.00000001, "complete"), (6.00000002, "incomplete"),
    (8, "incomplete"), (0, "incomplete"),
])
def test_partial_redemption_reconciles_observed_position(monkeypatch, tmp_path, after_amount, quality):
    before = [position("p1", "TEST", 10, 4)]
    after = [position("p1", "TEST", after_amount)] if after_amount else []
    snapshots, calls, _ = run_case(monkeypatch, tmp_path, before=before, after=after)
    prior, final = (next(s for s in snapshots if s["phase"] == phase) for phase in ("before", "after"))
    assert prior["data_quality"] == "complete"
    assert final["data_quality"] == quality
    assert final["earn_value"] == f"{after_amount:.2f}"
    assert [c for c in calls if isinstance(c, tuple)] == [("redeem", "p1", 4)]
    assert calls.index(("redeem", "p1", 4)) < calls.index("trade") < len(calls) - 1
    assert calls.count("earn") == 2


def test_redeem_then_subscribe_uses_both_requests_without_extra_calls(monkeypatch, tmp_path):
    snapshots, calls, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 10, 4)], after=[position("p1", "TEST", 9)], subscribe=3)
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "complete"
    assert [c for c in calls if isinstance(c, tuple) or c == "trade"] == [
        ("redeem", "p1", 4), "trade", ("subscribe", "p1", 3)]
    assert calls.count("earn") == 2


def test_same_asset_different_products_do_not_cancel_mismatches(monkeypatch, tmp_path):
    snapshots, _, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 10, 4), position("p2", "TEST", 10, 4)],
        after=[position("p1", "TEST", 5), position("p2", "TEST", 7)])
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "incomplete"


def test_multiple_assets_are_compared_independently(monkeypatch, tmp_path):
    snapshots, _, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 10, 4), position("p2", "ALT", 10, 4)],
        after=[position("p1", "TEST", 5), position("p2", "ALT", 7)])
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "incomplete"


def test_failed_after_fetch_does_not_restore_before_positions(monkeypatch, tmp_path):
    snapshots, calls, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 10, 4)], after=RuntimeError("unavailable"))
    final = next(s for s in snapshots if s["phase"] == "after")
    assert final["data_quality"] == "incomplete"
    assert final["earn_value"] == "0.00"
    assert calls.count("earn") == 2


@pytest.mark.parametrize("response", [{}, {"success": None}, {"success": "true"},
                                      {"success": 1}, RuntimeError("uncertain")])
def test_ambiguous_redeem_cannot_confirm_snapshot(monkeypatch, tmp_path, response):
    snapshots, _, steps = run_case(monkeypatch, tmp_path, before=[position("p1", "TEST", 10, 4)],
                               after=[position("p1", "TEST", 6)], redeem_response=response)
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "incomplete"
    detail = " ".join(str(step.get("detail", "")) for step in steps
                      if "reconcil" in step.get("name", "").lower())
    assert "uncertain" in detail.lower()
    assert "reject" not in detail.lower()


@pytest.mark.parametrize("response", [{}, {"success": "true"}, RuntimeError("uncertain")])
def test_ambiguous_subscription_cannot_confirm_snapshot(monkeypatch, tmp_path, response):
    snapshots, _, _ = run_case(monkeypatch, tmp_path, before=[position("p1", "TEST", 10, 4)],
        after=[position("p1", "TEST", 9)], subscribe=3, subscribe_response=response)
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "incomplete"


def test_explicit_rejection_is_not_counted_as_accepted(monkeypatch, tmp_path):
    snapshots, _, steps = run_case(monkeypatch, tmp_path,
        before=[position("PRIVATE_PRODUCT", "TEST", 10, 4)],
        after=[position("PRIVATE_PRODUCT", "TEST", 10)],
        redeem_response={"success": False, "private": "SENSITIVE_RESPONSE_SENTINEL"})
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "incomplete"
    reconciliation = [s for s in steps if "reconcil" in s.get("name", "").lower()]
    assert reconciliation
    detail = " ".join(str(s.get("detail", "")) for s in reconciliation)
    assert any(word in detail.lower() for word in ("reject", "rejeit"))
    assert any(char.isdigit() for char in detail)
    assert "PRIVATE_PRODUCT" not in detail
    assert "TEST" not in detail
    assert "SENSITIVE_RESPONSE_SENTINEL" not in detail


def test_decimal_reconciliation_detects_small_change_on_large_position():
    key = ("p1", "TEST")
    quantity = Decimal("100000000000000000000")
    with localcontext() as context:
        context.prec = 28
        reason, count = app._reconcile_earn_positions(
            before=[position("p1", "TEST", 1e20)],
            after=[position("p1", "TEST", 1e20)],
            events=[("p1", "TEST", Decimal("0.00000002"), "accepted")],
            before_complete=True,
            after_complete=True,
            before_amounts={key: quantity},
            after_amounts={key: quantity},
        )
    assert reason == "position mismatch"
    assert count == 1


def test_incomplete_after_is_persisted_and_suppresses_deltas(monkeypatch, tmp_path):
    snapshots, _, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 10, 4)], after=[position("p1", "TEST", 8)])
    before, after = (next(s for s in snapshots if s["phase"] == phase) for phase in ("before", "after"))
    db_path = tmp_path / "reconciliation.db"
    for snapshot in (before, after):
        record_portfolio_snapshot(db_path, snapshot)
    with sqlite3.connect(db_path) as connection:
        qualities = dict(connection.execute(
            "SELECT phase, data_quality FROM portfolio_snapshots WHERE run_id = ?", ("synthetic",)))
    assert qualities == {"before": "complete", "after": "incomplete"}
    comparison = compare_snapshots(before, after)
    assert comparison["observed_change"] is None
    assert comparison["hold_change"] is None
    assert comparison["attribution_status"] == "incomplete"


def test_dry_run_does_not_send_operations_or_fetch_after(monkeypatch, tmp_path):
    snapshots, calls, _ = run_case(monkeypatch, tmp_path, before=[position("p1", "TEST", 10, 4)],
                                   after=[], subscribe=3, dry_run=True)
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "simulation"
    assert not any(isinstance(c, tuple) for c in calls)
    assert calls.count("earn") == 1


@pytest.mark.parametrize("payload,expected", [
    ({"total": 2, "rows": [{"productId": "p1", "asset": "TEST", "totalAmount": "1"}]}, [("p1", "TEST", 1)]),
    ({"total": 1, "rows": [{"productId": "p1", "asset": "TEST", "totalAmount": "invalid"}]}, [("p1", "TEST", 0)]),
    ({"total": 1, "rows": [None]}, []),
    ({"total": 1}, []),
])
def test_invalid_or_truncated_positions_preserve_list_and_mark_metadata_incomplete(monkeypatch, payload, expected):
    client = BinanceClient(api_key="fake", api_secret="fake", base_url="https://invalid.example")
    calls = []
    def request(*args, **kwargs):
        calls.append((args, kwargs))
        return payload
    monkeypatch.setattr(client, "_request", request)
    try:
        positions = client.get_simple_earn_flexible_positions()
        assert isinstance(positions, list)
        assert [(p.product_id, p.asset, p.total_amount) for p in positions] == expected
        assert client.last_simple_earn_positions_complete is False
        assert len(calls) == 1
    finally:
        client.close()


def test_position_completeness_metadata_resets_on_next_complete_response(monkeypatch):
    client = BinanceClient(api_key="fake", api_secret="fake", base_url="https://invalid.example")
    responses = iter([{"total": 2, "rows": []}, {"total": 0, "rows": []}])
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: next(responses))
    try:
        assert client.get_simple_earn_flexible_positions() == []
        assert client.last_simple_earn_positions_complete is False
        assert client.get_simple_earn_flexible_positions() == []
        assert client.last_simple_earn_positions_complete is True
    finally:
        client.close()


def test_truncated_after_response_propagates_to_snapshot_without_extra_calls(monkeypatch, tmp_path):
    payload = {"total": 2, "rows": [
        {"productId": "p1", "asset": "TEST", "totalAmount": "6", "redeemableAmount": "6"}]}
    snapshots, calls, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 10, 4)], after=[], after_payload=payload)
    before, after = (next(s for s in snapshots if s["phase"] == phase) for phase in ("before", "after"))
    assert before["data_quality"] == "complete"
    assert after["data_quality"] == "incomplete"
    assert after["earn_value"] == "6.00"
    assert [c for c in calls if isinstance(c, tuple) and c[0] == "redeem"] == [("redeem", "p1", 4)]
    assert calls.count("earn") == 2
    assert sum(isinstance(c, tuple) and c[0] == "position_request" for c in calls) == 1
    assert calls.index(("redeem", "p1", 4)) < calls.index("trade")


def test_conflicting_zero_total_and_fallback_amount_cannot_confirm_after(monkeypatch, tmp_path):
    payload = {"total": 1, "rows": [{"productId": "p1", "asset": "TEST",
        "totalAmount": 0, "amount": "100", "redeemableAmount": "100"}]}
    snapshots, calls, _ = run_case(monkeypatch, tmp_path,
        before=[position("p1", "TEST", 100)], after=[], after_payload=payload)
    final = next(s for s in snapshots if s["phase"] == "after")
    assert ("redeem", "p1", 100) in calls
    assert final["earn_value"] == "100.00"
    assert final["data_quality"] == "incomplete"
    assert calls.count("earn") == 2


def test_invalid_initial_redeemable_amount_cannot_confirm_after(monkeypatch, tmp_path):
    initial = {"total": 1, "rows": [{"productId": "p1", "asset": "TEST",
        "totalAmount": "10", "redeemableAmount": "invalid"}]}
    final_payload = {"total": 0, "rows": []}
    snapshots, calls, _ = run_case(monkeypatch, tmp_path,
        before=[], after=[], before_payload=initial, after_payload=final_payload)
    final = next(s for s in snapshots if s["phase"] == "after")
    assert ("redeem", "p1", 10) in calls
    assert final["earn_value"] == "0.00"
    assert final["data_quality"] == "incomplete"
    assert calls.count("earn") == 2
    assert sum(isinstance(c, tuple) and c[0] == "position_request" for c in calls) == 2


@pytest.mark.parametrize("before_amount,redeem_amount,after_amount,quality", [
    ("9007199254740994", "1", "9007199254740993", "incomplete"),
    ("9007199254740993", "1", "9007199254740992", "incomplete"),
    ("9007199254740994", "2", "9007199254740992", "complete"),
])
def test_real_parser_material_float_precision_loss_marks_after_incomplete(
        monkeypatch, tmp_path, before_amount, redeem_amount, after_amount, quality):
    initial = {"total": 1, "rows": [{"productId": "p1", "asset": "TEST",
        "totalAmount": before_amount, "redeemableAmount": redeem_amount}]}
    final_payload = {"total": 1, "rows": [{"productId": "p1", "asset": "TEST",
        "totalAmount": after_amount, "redeemableAmount": after_amount}]}
    snapshots, calls, _ = run_case(monkeypatch, tmp_path, before=[], after=[],
        before_payload=initial, after_payload=final_payload)
    before, after = (next(s for s in snapshots if s["phase"] == phase)
                     for phase in ("before", "after"))
    assert before["data_quality"] == "complete"
    assert after["data_quality"] == quality
    assert after["earn_value"] == f"{float(after_amount):.2f}"
    assert calls.count("earn") == 2
    assert sum(isinstance(c, tuple) and c[0] == "position_request" for c in calls) == 2
    assert [(c[0], c[1], c[2]) for c in calls
            if isinstance(c, tuple) and c[0] == "redeem"] == [
                ("redeem", "p1", float(redeem_amount))]
    assert calls.index(("redeem", "p1", float(redeem_amount))) < calls.index("trade")


def test_real_parser_float_precision_metadata_preserves_operational_positions(monkeypatch):
    payload = {"total": 1, "rows": [{"productId": "p1", "asset": "TEST",
        "totalAmount": "9007199254740993", "redeemableAmount": "1"}]}
    client = BinanceClient(api_key="fake", api_secret="fake", base_url="https://invalid.example")
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: payload)
    try:
        positions = client.get_simple_earn_flexible_positions()
        assert isinstance(positions, list)
        assert [(p.product_id, p.asset, p.total_amount, p.redeemable_amount)
                for p in positions] == [("p1", "TEST", float("9007199254740993"), 1.0)]
        assert client.last_simple_earn_positions_complete is False
    finally:
        client.close()


def rounded_json_response():
    response = requests.Response()
    response.status_code = 200
    response._content = (b'{"total":1,"rows":[{"productId":"p1","asset":"TEST",'
                         b'"totalAmount":9007199254740993.0,"redeemableAmount":"1"}]}')
    return response


def test_real_request_json_float_rounded_before_validation_is_incomplete(monkeypatch):
    response = rounded_json_response()
    decoded = response.json()
    assert isinstance(decoded["rows"][0]["totalAmount"], float)
    assert decoded["rows"][0]["totalAmount"] == 9007199254740992.0

    client = BinanceClient(api_key="fake", api_secret="fake", base_url="https://invalid.example")
    requests_made = []
    monkeypatch.setattr(client.session, "request", lambda **kwargs: requests_made.append(kwargs) or response)
    try:
        positions = client.get_simple_earn_flexible_positions()
        assert [(p.product_id, p.asset, p.total_amount, p.redeemable_amount)
                for p in positions] == [("p1", "TEST", 9007199254740992.0, 1.0)]
        assert len(requests_made) == 1
        assert client.last_simple_earn_positions_complete is False
    finally:
        client.close()


def test_decoded_json_float_marks_after_incomplete(monkeypatch, tmp_path):
    decoded = rounded_json_response().json()
    before_payload = {"total": 1, "rows": [{"productId": "p1", "asset": "TEST",
        "totalAmount": "9007199254740994", "redeemableAmount": "2"}]}
    snapshots, calls, _ = run_case(monkeypatch, tmp_path, before=[], after=[],
        before_payload=before_payload, after_payload=decoded)
    final = next(s for s in snapshots if s["phase"] == "after")
    assert final["data_quality"] == "incomplete"
    assert final["earn_value"] == f"{9007199254740992.0:.2f}"
    assert ("redeem", "p1", 2.0) in calls
    assert calls.count("earn") == 2
    assert sum(isinstance(c, tuple) and c[0] == "position_request" for c in calls) == 2


@pytest.mark.parametrize("before_amount,after_amount,quality", [
    ("100000001.00000002", "100000000.00000002", "incomplete"),
    ("100000001", "100000000", "complete"),
])
def test_same_asset_float_aggregate_precision_controls_after_quality(
        monkeypatch, tmp_path, before_amount, after_amount, quality):
    tolerance = Decimal("0.00000001")
    exact_amount = Decimal(after_amount)
    parsed_amount = float(after_amount)
    assert abs(Decimal.from_float(parsed_amount) - exact_amount) <= tolerance
    aggregate_error = abs(Decimal.from_float(parsed_amount + parsed_amount) - 2 * exact_amount)
    assert (aggregate_error > tolerance) == (quality == "incomplete")

    def payload(amount, redeemable):
        return {"total": 2, "rows": [
            {"productId": product_id, "asset": "TEST", "totalAmount": amount,
             "redeemableAmount": redeemable}
            for product_id in ("p1", "p2")
        ]}

    snapshots, calls, _ = run_case(monkeypatch, tmp_path, before=[], after=[],
        before_payload=payload(before_amount, "1"),
        after_payload=payload(after_amount, after_amount))
    before, after = (next(s for s in snapshots if s["phase"] == phase)
                     for phase in ("before", "after"))
    assert before["data_quality"] == "complete"
    assert after["data_quality"] == quality
    assert [(c[1], c[2]) for c in calls if isinstance(c, tuple) and c[0] == "redeem"] == [
        ("p1", 1.0), ("p2", 1.0)]
    assert calls.count("earn") == 2
    assert sum(isinstance(c, tuple) and c[0] == "position_request" for c in calls) == 2


def test_reconciliation_audit_reports_reason_and_count_without_sensitive_details(monkeypatch, tmp_path):
    secret = "SENSITIVE_RESPONSE_SENTINEL"
    snapshots, _, steps = run_case(monkeypatch, tmp_path,
        before=[position("PRIVATE_PRODUCT", "TEST", 10, 4)],
        after=[position("PRIVATE_PRODUCT", "TEST", 8)],
        redeem_response={"success": True, "private": secret})
    assert next(s for s in snapshots if s["phase"] == "after")["data_quality"] == "incomplete"
    reconciliation = [s for s in steps if "reconcil" in s.get("name", "").lower()]
    assert reconciliation
    detail = " ".join(str(s.get("detail", "")) for s in reconciliation)
    assert any(char.isdigit() for char in detail)
    assert any(word in detail.lower() for word in ("mismatch", "inconsistent", "diverg"))
    assert secret not in detail
    assert "PRIVATE_PRODUCT" not in detail
    assert "TEST" not in detail
    assert "8.00000000" not in detail
