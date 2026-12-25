"""Offline regressions for the next-open ledger and daily replay."""

import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
import pytest
from sqlalchemy import select

from src.services.simulation_portfolio_engine import GRID_RULE_VERSION, step
from src.services.simulation_portfolio_service import SimulationPortfolioService
from src.services.trading_agent_service import TradingAgentService
from src.storage import DatabaseManager, SimulationPortfolioRunRecord, SimulationRunRecord, WorkspaceArtifactRecord


def _config(**overrides):
    config = dict(
        engine="agent", market="US", decisionBackend="llm", symbols=["AAPL"],
        initialCash=100000, maxPositions=3, maxWeight=0.25, lotSize=1,
        commissionRate=0.0003, sellTaxRate=0, slippageRate=0.001,
    )
    return {**config, **overrides}


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("weight, expected", [(0.20, 200), (0.19, 200), (0.10, 108), (0, 0)])
def test_out_of_scope_position_cannot_grow_on_gap_down(legacy, weight, expected):
    pending = dict(date="2025-02-10", weights={"AAPL": weight}, reasons={"AAPL": "reduce only"})
    state = dict(cash=80000, equity=100000, positions={"AAPL": dict(quantity=200, averageCost=100)},
                 pending=pending)
    if legacy:
        state["universe"] = {"candidates": []}
    else:
        pending["reduceOnly"] = ["AAPL"]
    day = "2025-02-11"
    bars = {"AAPL": [dict(date=day, open=90, close=90)]}
    after, result = step(_config(), state, day, bars, 100)
    assert after["positions"].get("AAPL", {}).get("quantity", 0) == expected
    assert all(trade["side"] == "sell" for trade in result["trades"])
    if weight >= .19:
        assert result["executionConstraints"][0]["maxQuantity"] is None
        assert result["executionConstraints"][0]["allowedQuantity"] == 200


@pytest.mark.parametrize("held, ceiling, expected", [(200, 200, 200), (180, 200, 180), (200, 180, 180)])
def test_reduce_only_cap_uses_lower_quantity_and_preserves_reason(held, ceiling, expected):
    pending = dict(date="2025-02-10", weights={"AAPL": .20}, reasons={"AAPL": "hold"},
                   reduceOnly=["AAPL"], maxQuantities={"AAPL": ceiling})
    state = dict(cash=80000, equity=100000, pending=pending,
                 positions={"AAPL": dict(quantity=held, averageCost=100)})
    day = "2025-02-11"
    after, result = step(_config(reportLanguage="zh"), state, day,
                         {"AAPL": [dict(date=day, open=90, close=90)]}, 100)
    assert after["positions"]["AAPL"]["quantity"] == expected
    constraint, = result["executionConstraints"]
    assert constraint["reasonCode"] == "reduce_only" and "禁止增仓" in constraint["reason"]
    assert constraint["signalDate"] == pending["date"] and constraint["code"] == "AAPL"
    assert constraint["requestedQuantity"] > held
    assert constraint["maxQuantity"] == ceiling and constraint["heldQuantity"] == held
    assert constraint["allowedQuantity"] == expected
    if held == expected:
        assert result["trades"] == [] and result["tradedValue"] == 0
    else:
        trade, = result["trades"]
        assert trade["side"] == "sell" and trade["quantity"] == held - expected
        assert constraint["reason"] in trade["reason"]


@pytest.mark.parametrize("ceiling", [-1, float("nan"), float("inf"), "200", 199.5])
def test_invalid_saved_quantity_limit_cannot_create_an_order(ceiling):
    pending = dict(date="2025-02-10", weights={"AAPL": .20}, reasons={"AAPL": "hold"},
                   reduceOnly=["AAPL"], maxQuantities={"AAPL": ceiling})
    state = dict(cash=80000, equity=100000, pending=pending,
                 positions={"AAPL": dict(quantity=200, averageCost=100)})
    day = "2025-02-11"
    with pytest.raises(ValueError, match="持仓上限"):
        step(_config(), state, day, {"AAPL": [dict(date=day, open=90, close=90)]}, 100)
    assert state["positions"]["AAPL"]["quantity"] == 200


@pytest.mark.parametrize("backend, direction, expected", [
    ("llm", None, 217), ("rules", None, 217), ("jev", "hold", 200), ("jev", "sell", 200),
])
def test_in_scope_rebalancing_and_direction_constraints(backend, direction, expected):
    pending = dict(date="2025-02-10", weights={"AAPL": 0.2}, reasons={"AAPL": "rebalance"})
    if direction:
        pending["directions"] = {"AAPL": direction}
    state = dict(cash=80000, equity=100000, positions={"AAPL": dict(quantity=200, averageCost=100)},
                 pending=pending, universe={"candidates": [{"code": "AAPL"}]})
    day = "2025-02-11"
    bars = {"AAPL": [dict(date=day, open=90, close=90)]}
    after, _ = step(_config(decisionBackend=backend), state, day, bars, 100)
    assert after["positions"]["AAPL"]["quantity"] == expected


@pytest.mark.parametrize("direction, scope, expected", [
    (None, {}, 200),
    (None, {"universe": {"candidates": [{"code": "AAPL"}]}}, 217),
    (None, {"scopeRefresh": "daily", "universe": {"candidates": [{"code": "AAPL"}]}}, 200),
    (None, {"universeHistory": "recorded", "universe": {"candidates": [{"code": "AAPL"}]}}, 200),
    ("buy", {}, 217), ("hold", {}, 200), ("sell", {}, 200),
])
def test_legacy_plan_missing_signal_snapshot_requires_evidence_to_add(direction, scope, expected):
    pending = dict(date="2025-02-10", selected=["AAPL"], weights={"AAPL": .20}, reasons={"AAPL": "target"})
    if direction:
        pending["directions"] = {"AAPL": direction}
    state = dict(cash=80000, equity=100000, positions={"AAPL": dict(quantity=200, averageCost=100)},
                 pending=pending)
    day = "2025-02-11"
    cfg = _config(decisionBackend="jev" if direction else "llm", **scope)
    after, _ = step(cfg, state, day, {"AAPL": [dict(date=day, open=90, close=90)]}, 100)
    assert after["positions"]["AAPL"]["quantity"] == expected


@pytest.mark.parametrize("selected, quantity", [([], 0), (["AAPL"], 200)])
def test_missing_snapshot_needs_explicit_entry_for_new_position(selected, quantity):
    pending = dict(date="2025-02-10", selected=selected, weights={"AAPL": .20}, reasons={"AAPL": "target"})
    state = dict(cash=100000, pending=pending)
    day = "2025-02-11"
    after, _ = step(_config(), state, day, {"AAPL": [dict(date=day, open=100, close=100)]}, 100)
    assert after["positions"].get("AAPL", {}).get("quantity", 0) == quantity


@pytest.fixture
def replay(tmp_path, monkeypatch):
    """Use a private SQLite ledger and a deterministic calendar with a Monday holiday."""
    DatabaseManager.reset_instance()
    db = DatabaseManager(f"sqlite:///{tmp_path / 'replay.sqlite'}")
    sessions = pd.bdate_range("2024-01-01", "2025-04-30").drop(pd.Timestamp("2025-02-17"))

    def between(start, end):
        return sessions[(sessions >= pd.Timestamp(start)) & (sessions <= pd.Timestamp(end))]

    calendar = SimpleNamespace(
        sessions_in_range=between,
        date_to_session=lambda day, direction: sessions.asof(pd.Timestamp(day)),
        session_close=lambda day: day.tz_localize("UTC") + pd.Timedelta(hours=21),
        previous_session=lambda day: day - pd.offsets.BDay(),
    )
    monkeypatch.setattr("src.core.trading_calendar.get_exchange_calendar", lambda exchange: calendar)

    def fetch(code, start_date, end_date, **kwargs):
        days = between(start_date, end_date)
        frame = pd.DataFrame(dict(date=days, open=100., close=95., high=110., low=90.,
                                  volume=1000., amount=100000.))
        frame.loc[days.dayofweek == 0, "volume"] = 2000.
        return frame, "fixture"

    service = SimulationPortfolioService(db, SimpleNamespace(get_daily_data=Mock(side_effect=fetch)))
    try:
        yield service
    finally:
        DatabaseManager.reset_instance()


def _create(service, end, symbols=None, **options):
    symbols = symbols or ["AAPL"]
    config = _config(
        name="replay", mode="backtest", template="agent", decisionBackend="rules",
        universe=dict(candidates=[dict(code=c) for c in symbols], scope=dict(mode="fixed")),
        symbols=symbols, riskFreeRate=0, startDate="2025-02-10", endDate=end, ruleVersion=GRID_RULE_VERSION,
        skillSnapshot=dict(id="high_volume_volatility_grid", digest="fixture", instructions="test"),
    )
    return service.create({**config, **options})["id"]


def _run(service, portfolio_id, closed):
    with patch.object(service, "_last_closed", return_value=date.fromisoformat(closed)), \
            patch("src.services.simulation_portfolio_service._POOL.submit", side_effect=lambda fn, *a: fn(*a)):
        assert service.enqueue(portfolio_id)
        return service.detail(portfolio_id)


def test_recorded_llm_keeps_signal_day_restriction_after_reentry(replay):
    """An out-of-scope holding on the 11th cannot grow at the open on the 12th."""
    pid = _create(replay, "2025-02-12", decisionBackend="llm", universeHistory="recorded",
                  commissionRate=0, slippageRate=0)
    replay.agent = TradingAgentService(replay.db)
    fetch = replay.fetcher.get_daily_data
    original = fetch.side_effect

    def prices(code, **kw):
        frame, source = original(code, **kw)
        frame["close"] = 100.
        frame.loc[frame["date"] == pd.Timestamp("2025-02-12"), "open"] = 90.
        return frame, source

    def recorded(market, scope, day):
        return dict(candidates=[] if day == "2025-02-11" else [{"code": "AAPL"}])

    fetch.side_effect = prices
    response = (dict(opinions=[dict(code="AAPL", targetWeight=0.20, reason="target")]),
                dict(tokens=10, model="fixture"))
    with patch.object(replay.agent, "recorded", side_effect=recorded), \
            patch.object(replay.agent, "call", return_value=response):
        first = _run(replay, pid, "2025-02-11")
        assert not first["error"] and first["days"][-1]["holdings"][0]["quantity"] == 200
        with replay.db.get_session() as session:
            state = json.loads(session.get(SimulationPortfolioRunRecord, pid).state_json)
            assert state["pending"]["reduceOnly"] == ["AAPL"]
            assert state["pending"]["maxQuantities"] == first["days"][-1]["maxQuantities"] == {"AAPL": 200}
        final = _run(replay, pid, "2025-02-12")
        assert not final["error"] and final["evaluation"]["complete"]
        assert final["days"][-1]["trades"] == []
        assert final["days"][-1]["holdings"][0]["quantity"] == 200
        constraint, = final["days"][-1]["executionConstraints"]
        assert constraint["requestedQuantity"] == 217 and constraint["allowedQuantity"] == 200
        assert final["evaluation"]["filledOrders"] == 1 and final["evaluation"]["rejectedOrders"] == 0


def test_unclosed_end_stays_incomplete_until_last_session_is_booked(replay):
    pid = _create(replay, "2025-02-18")
    partial = _run(replay, pid, "2025-02-14")
    assert not partial["error"]
    assert partial["lastDate"] == "2025-02-14"
    assert partial["status"] == "ready" and not partial["evaluation"]["complete"]
    assert partial["evaluation"]["expectedLastDate"] == "2025-02-18"
    assert partial["evaluation"]["lastDate"] == "2025-02-14"
    assert partial["evaluation"]["pendingReason"] == "awaiting_market_close"
    resumed = _run(replay, pid, "2025-02-18")
    assert resumed["lastDate"] == "2025-02-18" and resumed["evaluation"]["complete"]
    assert resumed["evaluation"]["pendingReason"] is None
    assert len(resumed["days"]) == 6


def test_old_truncated_completion_is_not_displayed_or_compared_as_complete(replay):
    pid = _create(replay, "2025-02-18")
    _run(replay, pid, "2025-02-14")
    with replay.db.session_scope() as session:
        session.get(SimulationPortfolioRunRecord, pid).status = "completed"
    assert replay.list()[0]["status"] == "ready"
    detail = replay.detail(pid)
    assert detail["status"] == "ready" and not detail["evaluation"]["complete"]
    with replay.db.get_session() as session:
        assert session.get(SimulationPortfolioRunRecord, pid).status == "completed"
    with patch("src.services.simulation_portfolio_service.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2025, 2, 10)
        paper = _create(replay, None, mode="paper")
    matched = _run(replay, paper, "2025-02-14")
    assert matched["evaluation"]["cohortKey"] == detail["evaluation"]["cohortKey"]
    assert not matched["comparisons"][0]["comparable"]
    finished = _run(replay, pid, "2025-02-18")
    assert finished["status"] == "completed" and len(finished["days"]) == 6


def test_interval_without_any_sessions_reports_error(replay):
    pid = _create(replay, "2025-02-17", startDate="2025-02-15")
    result = _run(replay, pid, "2025-02-18")
    assert "不包含交易日" in result["error"] and not result["evaluation"]["complete"]
    assert result["evaluation"]["pendingReason"] == "no_sessions"
    replay.fetcher.get_daily_data.assert_not_called()


def test_calendar_outage_does_not_certify_a_truncated_legacy_run(replay):
    pid = _create(replay, "2025-02-18")
    _run(replay, pid, "2025-02-14")
    with replay.db.session_scope() as session:
        session.get(SimulationPortfolioRunRecord, pid).status = "completed"
    with patch("src.core.trading_calendar.get_exchange_calendar", side_effect=RuntimeError("unavailable")):
        result = replay.detail(pid)
    assert result["status"] == "ready" and not result["evaluation"]["complete"]
    assert result["evaluation"]["pendingReason"] == "calendar_unavailable"
    assert result["evaluation"]["expectedLastDate"] is None
    assert result["evaluation"]["lastDate"] == "2025-02-14"


@pytest.mark.parametrize("end", ["2025-02-16", "2025-02-17"])
def test_closed_weekend_or_holiday_end_is_complete(replay, end):
    result = _run(replay, _create(replay, end), "2025-02-14")
    assert not result["error"]
    assert result["lastDate"] == "2025-02-14" and result["evaluation"]["complete"]
    assert result["evaluation"]["expectedLastDate"] == "2025-02-14"
    with replay.db.get_session() as session:
        artifact = session.scalar(select(WorkspaceArtifactRecord).where(
            WorkspaceArtifactRecord.artifact_type == "PortfolioUpdate"))
        assert json.loads(artifact.content_json)["decisionBackend"] == "rules"


def test_frozen_batch_matches_daily_replay_without_future_bars(replay):
    symbols = "AAPL MSFT NVDA AMZN GOOG META NFLX AMD TSLA INTC ORCL IBM".split()
    end = "2025-03-11"  # 21 sessions including one that belongs to the next invocation
    pid = _create(replay, end, symbols)
    result = _run(replay, pid, end)
    fetch = replay.fetcher.get_daily_data
    assert not result["error"] and len(result["days"]) == 20 and result["status"] == "ready"
    assert result["evaluation"]["pendingReason"] == "remaining_sessions"
    assert fetch.call_count == 13
    assert {call.kwargs["end_date"] for call in fetch.call_args_list} == {"2025-03-10"}
    assert result["evaluation"]["filledOrders"] > 0
    with replay.db.get_session() as session:
        for run in session.scalars(select(SimulationRunRecord)):
            snapshot = json.loads(run.input_snapshot_json)
            assert all(len(bars) == 21 and max(bar["date"] for bar in bars) == snapshot["date"]
                       for bars in snapshot["bars"].values())

    # An archived universe may change every day, so it must use the per-day path.
    fetch.reset_mock()
    replay.agent = TradingAgentService(replay.db)
    reference_id = _create(replay, end, symbols, universeHistory="recorded")
    with patch.object(replay.agent, "recorded", return_value=result["config"]["universe"]):
        reference = _run(replay, reference_id, end)
    assert not reference["error"] and fetch.call_count == 260
    assert result["evaluation"] == reference["evaluation"]
    assert result["metrics"] == reference["metrics"]
    for day, expected in zip(result["days"], reference["days"]):
        for field in ("date", "equity", "opinions", "trades", "holdings", "sources"):
            assert day[field] == expected[field]
    assert _run(replay, pid, end)["evaluation"]["samples"] == 21


@pytest.mark.parametrize("symbol, failure, day", [
    ("AAPL", "gap", 12), ("SPY", "gap", 12),
    ("AAPL", "duplicate", 12), ("AAPL", "gap", 14), ("SPY", "invalid", 12),
])
def test_bad_later_data_preserves_prefix_and_can_resume(replay, symbol, failure, day):
    end = "2025-02-14"
    pid = _create(replay, end)
    fetch = replay.fetcher.get_daily_data
    valid = fetch.side_effect

    def bad_data(code, **kw):
        frame, source = valid(code, **kw)
        if code == symbol:
            affected = frame["date"] == pd.Timestamp(2025, 2, day)
            if failure == "gap":
                frame = frame.loc[~affected]
            elif failure == "duplicate":
                frame = pd.concat([frame, frame.loc[affected]])
            else:
                frame.loc[affected, "close"] = -1.
        return frame, source

    fetch.side_effect = bad_data
    partial = _run(replay, pid, end)
    assert partial["error"] and not partial["evaluation"]["complete"]
    assert len(partial["days"]) == day - 10
    fetch.side_effect = valid
    resumed = _run(replay, pid, end)
    assert not resumed["error"] and resumed["evaluation"]["complete"]
    assert resumed["days"][:day - 10] == partial["days"]
    assert [d["date"] for d in resumed["days"]] == [f"2025-02-{i}" for i in range(10, 15)]


def test_old_out_of_scope_fills_are_flagged_without_rewriting_history(replay):
    pid = _create(replay, "2025-02-11")
    _run(replay, pid, "2025-02-11")
    with replay.db.session_scope() as session:
        signal, execution = session.scalars(select(SimulationRunRecord).where(
            SimulationRunRecord.execution_mode == "portfolio_day",
        ).order_by(SimulationRunRecord.id)).all()
        previous = json.loads(signal.result_snapshot_json)
        previous.update(universe={"candidates": [{"code": "MSFT"}]}, holdings=[{"code": "AAPL", "quantity": 200}])
        previous.pop("maxQuantities", None)
        signal.result_snapshot_json = json.dumps(previous)
        current = json.loads(execution.result_snapshot_json)
        fill = dict(code="AAPL", quantity=17, side="buy", status="filled", signalDate=previous["date"])
        current.update(trades=[fill, dict(fill, code="MSFT"), dict(fill, status="rejected"),
                               dict(fill, side="sell"), dict(fill, signalDate="2024-01-01")])
        original = execution.result_snapshot_json = json.dumps(current)
        execution_id = execution.id
    view = replay.detail(pid)
    assert view["historicalReview"] == [
        {"code": "AAPL", "quantity": 17, "date": "2025-02-11", "signalDate": "2025-02-10"}
    ]
    assert view["days"][-1]["trades"] == current["trades"]
    assert view["evaluation"]["filledOrders"] == 4
    with replay.db.get_session() as session:
        assert session.get(SimulationRunRecord, execution_id).result_snapshot_json == original


@pytest.mark.parametrize("opening, lot, expected", [(90, 1, 200), (100, 1, 200), (110, 1, 185),
                                                     (50, 100, 200), (110, 100, 100)])
def test_opening_price_and_lot_size_never_reverse_reduce_only(opening, lot, expected):
    pending = dict(date="2025-02-10", weights={"AAPL": .20}, reasons={"AAPL": "reduce only"},
                   maxQuantities={"AAPL": 200}, reduceOnly=["AAPL"])
    state = dict(cash=80000, equity=100000, positions={"AAPL": dict(quantity=200, averageCost=100)},
                 pending=pending)
    day = "2025-02-11"
    after, result = step(_config(lotSize=lot), state, day,
                         {"AAPL": [dict(date=day, open=opening, close=opening)]}, 100)
    assert after["positions"]["AAPL"]["quantity"] == expected
    assert all(trade["side"] == "sell" and trade["quantity"] % lot == 0 for trade in result["trades"])


def test_validation_uses_market_date_across_midnight(replay):
    from datetime import timezone

    instant = datetime(2025, 2, 12, 1, tzinfo=timezone.utc)
    with patch("src.services.simulation_portfolio_service.datetime", wraps=datetime) as clock:
        clock.now.side_effect = lambda tz: instant.astimezone(tz)
        # UTC is already Wednesday but New York is still on Tuesday.
        with pytest.raises(ValueError, match="回测日期"):
            _create(replay, "2025-02-12")
        pid = _create(replay, "2025-02-11")
    assert replay.detail(pid)["config"]["endDate"] == "2025-02-11"


def test_future_bars_cannot_change_an_earlier_batch_prefix(replay):
    end = "2025-02-21"
    baseline = _run(replay, _create(replay, end), end)
    original = replay.fetcher.get_daily_data.side_effect

    def revised(code, **kw):
        frame, source = original(code, **kw)
        mask = frame["date"] >= pd.Timestamp("2025-02-19")
        frame.loc[mask, ["open", "close", "high", "low"]] *= 2
        return frame, source

    replay.fetcher.get_daily_data.side_effect = revised
    changed = _run(replay, _create(replay, end), end)
    assert baseline["evaluation"]["sampleHash"] != changed["evaluation"]["sampleHash"]
    assert len(baseline["days"]) == len(changed["days"]) > 6
    for day, other in zip(baseline["days"], changed["days"]):
        if day["date"] < "2025-02-19":
            for key in ("cash", "equity", "holdings", "opinions", "trades", "benchmarkReturn"):
                assert day[key] == other[key]
