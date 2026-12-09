"""Loop-level pins for the ``overnight`` command's window semantics.

These exercise the market-clock loop in src/cli.py with a fake broker and
a real SessionStore (tmp sqlite).  They pin the 2026-11-13 reliability fix
after a week in which EVERY GitHub schedule event was delivered 2.5-7.5h
late (platform-wide scheduler degradation), which made the failure modes
below observable:

  1. a post-close run with a stale (previous-day) pending entry submits a
     resting market exit and logs it -- ``is_open`` is no longer required;
  2. a post-close run with nothing pending exits fast instead of sleeping
     into the job timeout (late delivery becomes a cheap visible no-op);
  3. a same-day overnight entry is NEVER exited by the same-day cycle
     (regression pin for the latent same-run instant-exit bug: the loop
     re-wakes 60s after the entry block while the market is still open,
     and without the ``entered_today`` gate the exit block sold the
     entries the same run had just submitted).

Offline only: patched clock/broker/settings, tmp session store.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import src.cli as cli
from src.store.session import SessionStore


class _LoopSlept(Exception):
    """Raised by the patched sleep to prove the loop reached a sleep."""


# All fake-clock timestamps are computed from REAL now so seconds_until()
# (left un-patched by design) always sees the intended positive gaps.
# Hardcoded dates age overnight and flip branch decisions (observed
# 2026-11-14: the "8h ahead" next_close became past and the window-far
# guard stopped firing).
_REAL_NOW = datetime.now(timezone.utc)
_FIXED_NOW = _REAL_NOW.replace(hour=20, minute=55, second=0, microsecond=0)
if _REAL_NOW.hour < 21:  # keep trade_date self-consistent, never in the future
    _FIXED_NOW = (_REAL_NOW - timedelta(days=1)).replace(
        hour=20, minute=55, second=0, microsecond=0)
_TODAY = _FIXED_NOW.date().isoformat()
_YESTERDAY = (_FIXED_NOW.date() - timedelta(days=1)).isoformat()


class _FakeBroker:
    def __init__(self, positions):
        self.positions = positions
        self.submitted = []

    def get_positions(self):
        return [dict(row) for row in self.positions]

    def submit_limit_orders(self, plans):
        for plan in plans:
            self.submitted.append(plan)
        return [{"status": "queued"}] * len(plans)


class _FakeSettings:
    watchlist = ["AAPL"]
    alpaca_api_key = "test-key"
    alpaca_secret_key = "test-secret"
    paper_only = True


def _seed(store: SessionStore, trade_date: str, ticker: str = "AAPL") -> None:
    store.log_action(
        trade_date=trade_date, ticker=ticker, side="buy",
        notional=1000.0, kind="overnight_entry",
    )


def _patch(monkeypatch, broker: _FakeBroker, store: SessionStore,
           clock: dict) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: _FakeSettings())
    monkeypatch.setattr(cli, "AlpacaClient",
                        lambda key, secret, paper_only: broker)
    monkeypatch.setattr(cli, "_fetch_clock", lambda broker_: dict(clock))
    monkeypatch.setattr(cli, "SessionStore", lambda db_path: store)
    monkeypatch.setattr(cli, "_store",
                        lambda: SimpleNamespace(log_decision=lambda *a, **k: None))
    monkeypatch.setattr(cli, "_exit_reference_prices",
                        lambda tickers: {"AAPL": 250.0})
    monkeypatch.setattr(cli, "datetime",
                        SimpleNamespace(now=lambda tz=None: _FIXED_NOW))

    def _no_sleep(seconds):
        raise _LoopSlept(f"loop slept {seconds}s (patched)")

    monkeypatch.setattr(cli, "_sleep_with_chunks", _no_sleep)
    monkeypatch.setenv("OVERNIGHT_STATS_PATH", "does/not/exist.json")


def _actions_of_kind(store: SessionStore, kind: str) -> list:
    rows = []
    for day in (_YESTERDAY, _TODAY):
        rows.extend(a for a in store.actions_for_date(day)
                    if a.get("kind") == kind)
    return rows


_CLOSED_CLOCK = {
    "is_open": False,
    "next_open": (_REAL_NOW + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "next_close": (_REAL_NOW + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
_OPEN_CLOCK = {
    "is_open": True,
    "next_close": (_REAL_NOW + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "next_open": (_REAL_NOW + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
_FAR_OPEN_CLOCK = {
    "is_open": True,
    "next_close": (_REAL_NOW + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "next_open": (_REAL_NOW + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
}


def test_postclose_stale_entry_exits_via_resting_order(tmp_path, monkeypatch, capsys):
    """Yesterday's entry + missed morning exit + post-close run -> resting
    market sell submitted and logged (``is_open`` not required)."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    _seed(store, _YESTERDAY)
    broker = _FakeBroker([{"symbol": "AAPL", "qty": "10"}])
    _patch(monkeypatch, broker, store, _CLOSED_CLOCK)

    with pytest.raises(_LoopSlept):
        cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                      exit_after_open_utc="13:35", submit=True, no_wait=False)

    assert len(broker.submitted) == 1
    order = broker.submitted[0]
    assert order.side == "sell"
    assert order.ticker == "AAPL"
    assert float(order.quantity) == pytest.approx(10.0)
    # closed market -> the exit rides market-on-open, the only instrument
    # the broker accepts outside regular hours for a next-open fill
    assert order.time_in_force == "opg"

    exits = _actions_of_kind(store, "overnight_exit")
    assert len(exits) == 1
    assert exits[0]["ticker"] == "AAPL"
    assert exits[0]["trade_date"] == _TODAY

    out = capsys.readouterr().out
    assert "overnight exit submitted: AAPL" in out


def test_postclose_noop_breaks_without_sleeping(tmp_path, monkeypatch, capsys):
    """Closed market, nothing held -> the run prints its reason and exits
    without a single sleep (cheap visible no-op, no timeout burn)."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    broker = _FakeBroker([])
    _patch(monkeypatch, broker, store, _CLOSED_CLOCK)

    cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                  exit_after_open_utc="13:35", submit=True, no_wait=False)
    # must return; a sleep raises _LoopSlept

    out = capsys.readouterr().out
    assert "post-close no-op" in out
    assert broker.submitted == []


def test_openmarket_nothing_pending_window_far_breaks(tmp_path, monkeypatch, capsys):
    """Open market, nothing held, entry window hours away -> cheap early
    exit instead of sleeping out the job timeout (no-op morning runs)."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    broker = _FakeBroker([])
    _patch(monkeypatch, broker, store, _FAR_OPEN_CLOCK)

    cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                  exit_after_open_utc="13:35", submit=True, no_wait=False)

    out = capsys.readouterr().out
    assert "entry window far" in out
    assert broker.submitted == []


def test_same_day_entry_never_same_run_exit(tmp_path, monkeypatch, capsys):
    """Regression pin: entries logged TODAY (evening primary) must not be
    sold by a same-day wake, even with the market open, exit window due,
    and positions held.  On the pre-fix code this test FAILS (the loop
    sold the entries minutes after buying them)."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    _seed(store, _TODAY)
    broker = _FakeBroker([{"symbol": "AAPL", "qty": "10"}])
    _patch(monkeypatch, broker, store, _OPEN_CLOCK)

    with pytest.raises(_LoopSlept):   # loop keeps sleeping; no fast exit
        cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                      exit_after_open_utc="13:35", submit=True, no_wait=False)

    assert broker.submitted == []
    assert _actions_of_kind(store, "overnight_exit") == []


def test_preopen_pending_exit_holds_for_window_not_open(tmp_path, monkeypatch,
                                                        capsys):
    """Regression pin for week one (2026-11-16..20): a pending exit, market
    closed, exit window ~1 minute out.  The loop must HOLD for the window
    (bounded sleep) instead of sleeping to the open -- a sleep-to-open
    exceeds the morning job's timeout and swallowed the exit gate five
    days straight (Monday's SPY entry sat unexited all week)."""
    morning_now = datetime.now(timezone.utc).replace(
        hour=13, minute=34, second=44, microsecond=0)
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    seed_date = (morning_now - timedelta(days=1)).date().isoformat()
    store.log_action(trade_date=seed_date, ticker="AAPL", side="buy",
                     notional=1000.0, kind="overnight_entry")
    broker = _FakeBroker([{"symbol": "AAPL", "qty": "10"}])
    _patch(monkeypatch, broker, store, _CLOSED_CLOCK)
    # override the fake clock to the pre-window morning moment
    monkeypatch.setattr(
        cli, "datetime",
        SimpleNamespace(now=lambda tz=None: morning_now))

    with pytest.raises(_LoopSlept) as excinfo:
        cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                      exit_after_open_utc="13:35", submit=True, no_wait=False)

    out = capsys.readouterr().out
    assert "exit window opens in" in out
    assert "market closed; next open" not in out
    # the hold is bounded to the window (~16s), never to the open (the
    # pre-fix code slept min(seconds_to_open, 3600) = the full timeout)
    slept = float(str(excinfo.value).split("slept ")[1].split("s ")[0])
    assert slept < 60.0


def test_entry_older_than_lookback_window_still_exits(tmp_path, monkeypatch,
                                                     capsys):
    """A position held LONGER than the action lookback must still exit.

    2026-11-16..26: the exit set was built from _recent_actions(days=7),
    so Monday's SPY entry aged out of the window by 11/26.  The gate then
    saw "nothing pending", took the post-close no-op branch, and would
    have held the position forever while reporting a clean run.
    """
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    old_date = (_FIXED_NOW.date() - timedelta(days=10)).isoformat()
    _seed(store, old_date)
    broker = _FakeBroker([{"symbol": "AAPL", "qty": "10"}])
    _patch(monkeypatch, broker, store, _CLOSED_CLOCK)

    with pytest.raises(_LoopSlept):
        cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                      exit_after_open_utc="13:35", submit=True, no_wait=False)

    out = capsys.readouterr().out
    assert "overnight guard: post-close no-op" not in out
    assert len(broker.submitted) == 1
    assert broker.submitted[0].ticker == "AAPL"
    assert broker.submitted[0].side == "sell"
    assert broker.submitted[0].time_in_force == "opg"


def test_fractional_exit_defers_instead_of_posting_opg(tmp_path, monkeypatch,
                                                        capsys):
    """Fractional holdings must NOT be given an opg order.

    Broker rule, observed 2026-11-26 on the ten-day-old SPY probe:
    HTTP 422 "fractional orders must be DAY orders".  Pre-fix the gate
    posted it anyway, raised, and the exit never happened.  Now it is
    deferred to the post-open run and stays pending.
    """
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    _seed(store, _YESTERDAY)
    broker = _FakeBroker([{"symbol": "AAPL", "qty": "0.02"}])
    _patch(monkeypatch, broker, store, _CLOSED_CLOCK)

    # No sleep and no exception: the loop must stop, otherwise the job's
    # 10-minute timeout kills it before the state push and the ping
    # (observed 2026-11-26: run 45870092573 cancelled at 10m21s).
    cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                  exit_after_open_utc="13:35", submit=True, no_wait=False)

    out = capsys.readouterr().out
    assert broker.submitted == []
    assert "overnight exit deferred to the open: AAPL" in out
    assert "fractional exits wait for the open (AAPL)" in out
    assert "pending exits resolved" not in out


def test_fractional_exit_sells_day_order_post_open(tmp_path, monkeypatch,
                                                   capsys):
    """Opened session: the same fractional holding sells with a DAY order
    and --exit-only stops cleanly (this is the 09:32 ET trigger's path)."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    _seed(store, _YESTERDAY)
    broker = _FakeBroker([{"symbol": "AAPL", "qty": "0.02"}])
    _patch(monkeypatch, broker, store, _OPEN_CLOCK)

    cli.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                  exit_after_open_utc="13:35", submit=True, no_wait=False,
                  exit_only=True)

    out = capsys.readouterr().out
    assert len(broker.submitted) == 1
    assert broker.submitted[0].time_in_force == "day"
    assert broker.submitted[0].side == "sell"
    assert "exit-only: pass complete" in out


# -- one pass per session (2026-12-07) -------------------------------------
# 2026-12-04: the budget ran out mid-week, nothing was bought, so
# ``entered_today`` stayed False and every 60s wake re-ran the full 51-name
# analysis -- four passes in 17 minutes at ~$2.3 each, and four duplicate
# decision rows for the same date (which double-count in the audit).

_HEALTHY_REPORT = {
    "agent": "technical", "ticker": "AAPL", "stance": "neutral",
    "confidence": 0.6, "thesis": "PRICE SERIES: flat 20d",
    "citations": ["PRICE SERIES: flat 20d"],
}
_DEGRADED_REPORT = {
    "agent": "technical", "ticker": "AAPL", "stance": "neutral",
    "confidence": 0.0, "thesis": "PRICE SERIES: unavailable this run",
    "citations": ["PRICE SERIES: unavailable this run"],
}


def _decision(report, orders=None):
    return {
        "ticker": "AAPL",
        "quant": {"signal": "HOLD", "confidence": 0.5, "z_score": 0.1},
        "veto": {"approved": False, "veto_reasons": []},
        "reports": {"technical": dict(report)},
        "orders": orders or [],
    }


def _run_two_wakes(monkeypatch, cli_mod, capsys, decisions):
    """Run the loop through two wakes (two sleeps), counting pipeline calls."""
    calls = []

    def fake_run_pipeline(tickers, components=None, as_of=None):
        calls.append(list(tickers))
        return [dict(d) for d in decisions]

    monkeypatch.setattr(cli_mod, "run_pipeline", fake_run_pipeline)

    sleeps = []

    def _two_wakes(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise _LoopSlept(f"loop slept {seconds}s (patched)")

    monkeypatch.setattr(cli_mod, "_sleep_with_chunks", _two_wakes)
    with pytest.raises(_LoopSlept):
        cli_mod.overnight(tickers="AAPL", max_names=5, entry_before_close_min=10,
                          exit_after_open_utc="13:35", submit=True, no_wait=False)
    return calls, sleeps, capsys.readouterr().out


def test_no_order_pass_latches_second_wake_makes_no_analyst_calls(
        tmp_path, monkeypatch, capsys):
    """A completed pass with no orders latches: the second wake must make
    ZERO analyst calls (pre-fix it re-ran the whole pipeline)."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    broker = _FakeBroker([])
    _patch(monkeypatch, broker, store, _OPEN_CLOCK)

    calls, sleeps, out = _run_two_wakes(
        monkeypatch, cli, capsys, [_decision(_HEALTHY_REPORT)])

    assert len(calls) == 1, out            # second wake skipped the pass
    assert len(sleeps) == 2                # wake/exit behaviour unchanged
    assert "pass 1 produced no orders — latching for the day" in out
    assert broker.submitted == []


def test_degraded_pass_does_not_latch_and_retries(tmp_path, monkeypatch,
                                                  capsys):
    """A pass whose every report is a fail-open sentinel is NOT a completed
    analysis: the latch must stay open so a transient outage can recover."""
    store = SessionStore(db_path=tmp_path / "decisions.sqlite3")
    broker = _FakeBroker([])
    _patch(monkeypatch, broker, store, _OPEN_CLOCK)

    calls, sleeps, out = _run_two_wakes(
        monkeypatch, cli, capsys, [_decision(_DEGRADED_REPORT)])

    assert len(calls) == 2, out            # both wakes retried
    assert "no usable analysis (fail-open sentinels) — not latching" in out
    assert "latching for the day" not in out

