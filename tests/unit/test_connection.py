"""Deterministic tests of the MT5 connection state machine (fake API, fake clock, no sleeping)."""

from __future__ import annotations

import random
from collections import deque
from dataclasses import replace

import pytest

from binary_bot.configuration.settings import TerminalSettings
from binary_bot.core.enums import ConnectionState as S
from binary_bot.core.exceptions import MT5ConnectionError, MT5NotAvailableError
from binary_bot.infrastructure.mt5.connection import Mt5ConnectionManager
from fixtures.clocks import ManualClock
from fixtures.fake_mt5 import EXE, FakeDiscovery, FakeMt5Api, make_terminal

MISSING = "C:\\x\\missing.exe"  # FakeDiscovery treats a path ending in missing.exe as nonexistent


def build(
    *,
    api: FakeMt5Api | None = None,
    disc: FakeDiscovery | None = None,
    settings: TerminalSettings | None = None,
    wait_broker: float = 5.0,
):
    api = api or FakeMt5Api()
    disc = disc or FakeDiscovery([EXE])
    clock = ManualClock()
    events: list[tuple[S, S, str]] = []
    mgr = Mt5ConnectionManager(
        api,
        settings or TerminalSettings(),
        disc,
        clock,
        listener=lambda o, n, r, d: events.append((o, n, r)),
        rng=random.Random(1),
        wait_for_broker_s=wait_broker,
    )
    return mgr, api, disc, clock, events


def test_happy_path_launches_terminal_when_none_running() -> None:
    mgr, api, _, _, events = build()
    delay = mgr.step()
    assert mgr.state is S.CONNECTED and delay == TerminalSettings().health_check_interval_seconds
    assert [e[1] for e in events] == [S.DISCOVERING, S.STARTING_TERMINAL, S.CONNECTING, S.CONNECTED]
    assert api.init_calls == [(EXE, 60000)]
    assert mgr.usable and mgr.snapshot().terminal is not None


def test_running_terminal_is_reused_not_relaunched() -> None:
    disc = FakeDiscovery([EXE], running=[(777, EXE)])
    mgr, api, _, _, events = build(disc=disc)
    mgr.step()
    assert mgr.state is S.CONNECTED and mgr.snapshot().reused_running_terminal
    assert S.STARTING_TERMINAL not in [e[1] for e in events]
    assert api.init_calls[0][0] == EXE and not mgr.snapshot().launched_by_us


def test_auto_launch_disabled_reports_error_and_never_initializes() -> None:
    mgr, api, _, _, _ = build(settings=TerminalSettings(auto_launch=False))
    delay = mgr.step()
    assert mgr.state is S.ERROR and mgr.snapshot().reason == "terminal_not_running"
    assert api.init_calls == [] and delay == 15.0
    # the user starts MT5 -> the next iteration attaches
    mgr._discovery.running = [(5, EXE)]  # type: ignore[attr-defined]
    mgr.step()
    assert mgr.state is S.CONNECTED


def test_terminal_not_found_is_an_error_that_recovers_when_installed() -> None:
    disc = FakeDiscovery([])
    mgr, _, _, _, events = build(disc=disc)
    assert mgr.step() == 15.0 and mgr.state is S.ERROR
    assert "No MetaTrader 5 terminal found" in mgr.snapshot().detail
    mgr.step()  # still missing: no state flapping
    assert [e[1] for e in events] == [S.DISCOVERING, S.ERROR]
    disc.installed = [EXE]
    mgr.step()
    assert mgr.state is S.CONNECTED


def test_bad_manual_path_without_fallback_is_error() -> None:
    mgr, _, _, _, _ = build(
        disc=FakeDiscovery([]), settings=TerminalSettings(terminal_path="C:\\x\\missing.exe")
    )
    mgr.step()
    assert mgr.state is S.ERROR and "does not exist" in mgr.snapshot().detail
    assert mgr.snapshot().notice == ""  # an error says it itself; a notice is for what still works


def test_a_configured_path_that_does_not_exist_is_reported_while_another_terminal_is_used() -> None:
    """Audit finding F18: the fallback is deliberate, but it must be visible."""
    mgr, api, _, _, _ = build(settings=TerminalSettings(terminal_path=MISSING))
    assert mgr.snapshot().notice == ""  # nothing has happened yet
    mgr.step()
    assert mgr.state is S.CONNECTED and api.init_calls[0][0] == EXE  # data keeps flowing
    notice = mgr.snapshot().notice
    assert notice == (
        f"Configured MT5 path does not exist: {MISSING}. Using {EXE} instead. "
        "Fix or clear the terminal path in Settings."
    )
    mgr.step()  # a health check changes nothing
    assert (
        mgr.snapshot().notice == notice and mgr.snapshot().detail == EXE
    )  # the path stays the path


@pytest.mark.parametrize("path", [None, EXE])
def test_there_is_no_notice_when_nothing_was_replaced(path: str | None) -> None:
    mgr, _, _, _, _ = build(settings=TerminalSettings(terminal_path=path))
    mgr.step()
    assert mgr.state is S.CONNECTED and mgr.snapshot().notice == ""


def test_the_notice_goes_away_when_a_later_attempt_no_longer_needs_the_fallback() -> None:
    class FixedMeanwhile(FakeDiscovery):
        def discover(self, manual_path: str | None = None):  # type: ignore[no-untyped-def]
            result = super().discover(manual_path)
            # from the second look on the file exists again
            return replace(result, manual_error=None) if len(self.manual_seen) > 1 else result

    mgr, api, _, clock, _ = build(
        disc=FixedMeanwhile([EXE]), settings=TerminalSettings(terminal_path=MISSING)
    )
    mgr.step()
    assert mgr.snapshot().notice != ""
    api.terminal = None
    mgr.step()
    clock.advance(31)
    mgr.step()  # full reconnect
    assert mgr.state is S.RECONNECTING
    api.terminal = make_terminal()
    mgr.step()
    assert mgr.state is S.CONNECTED and mgr.snapshot().notice == ""


def test_manual_path_wins_over_other_running_terminal() -> None:
    other = "C:\\Other\\terminal64.exe"
    disc = FakeDiscovery([EXE], running=[(1, other)])
    mgr, api, _, _, _ = build(disc=disc, settings=TerminalSettings(terminal_path=EXE))
    mgr.step()
    assert api.init_calls[0][0] == EXE and disc.manual_seen[0] == EXE


@pytest.mark.parametrize(("code", "needle"), [(-6, "log in"), (-2, "invalid path")])
def test_user_actionable_initialize_errors_go_to_error_state(code: int, needle: str) -> None:
    api = FakeMt5Api(init_results=deque([False]), last_error_value=(code, "x"))
    mgr, _, _, _, _ = build(api=api)
    mgr.step()
    assert mgr.state is S.ERROR and needle in mgr.snapshot().detail.lower()


def test_transient_initialize_failure_uses_bounded_exponential_backoff() -> None:
    api = FakeMt5Api(init_results=deque([False]), last_error_value=(-10005, "timeout"))
    mgr, _, _, _, _ = build(
        api=api, settings=TerminalSettings(reconnect_initial_seconds=1.0, reconnect_max_seconds=8.0)
    )
    delays = [mgr.step() for _ in range(8)]
    assert mgr.state is S.RECONNECTING
    for attempt, delay in enumerate(delays, start=1):
        nominal = min(8.0, 2 ** (attempt - 1))
        assert nominal * 0.8 - 1e-9 <= delay <= min(8.0, nominal * 1.2) + 1e-9, (attempt, delay)
    assert max(delays) <= 8.0
    assert delays[-1] > delays[0]
    api.init_results = deque([True])
    mgr.step()
    assert mgr.state is S.CONNECTED and mgr.snapshot().attempt == 0  # backoff resets on success


def test_backoff_delay_function_is_capped_and_jittered() -> None:
    mgr, *_ = build(
        settings=TerminalSettings(reconnect_initial_seconds=2.0, reconnect_max_seconds=30.0)
    )
    assert all(1.6 <= mgr.backoff_delay(1) <= 2.4 for _ in range(50))
    assert all(mgr.backoff_delay(20) <= 30.0 for _ in range(50))
    assert len({round(mgr.backoff_delay(3), 6) for _ in range(20)}) > 1  # jitter varies


def test_waits_for_broker_then_degrades_without_relaunching() -> None:
    api = FakeMt5Api(terminal=make_terminal(connected=False))
    mgr, _, _, clock, _ = build(api=api, wait_broker=5.0)
    assert mgr.step() == 1.0 and mgr.state is S.CONNECTING
    clock.advance(2)
    assert mgr.step() == 1.0
    assert len(api.init_calls) == 1  # not re-initialised while waiting
    clock.advance(4)
    mgr.step()
    assert mgr.state is S.DEGRADED and "log in" in mgr.snapshot().detail.lower()
    api.terminal = make_terminal(connected=True)
    mgr.step()
    mgr.step()
    assert mgr.state is S.CONNECTED


def test_connected_degrades_then_recovers_without_reconnect_when_brief() -> None:
    mgr, api, _, clock, events = build()
    mgr.step()
    api.terminal = make_terminal(connected=False)
    mgr.step()
    assert mgr.state is S.DEGRADED
    clock.advance(10)
    api.terminal = make_terminal(connected=True)
    mgr.step()
    assert mgr.state is S.DEGRADED  # needs consecutive healthy checks
    mgr.step()
    assert mgr.state is S.CONNECTED and api.shutdowns == 0
    assert [e[1] for e in events][-2:] == [S.DEGRADED, S.CONNECTED]


def test_prolonged_degradation_triggers_full_reconnect() -> None:
    mgr, api, _, clock, _ = build()
    mgr.step()
    api.terminal = None  # terminal_info unavailable
    mgr.step()
    assert mgr.state is S.DEGRADED
    clock.advance(31)
    delay = mgr.step()
    assert mgr.state is S.RECONNECTING and api.shutdowns == 1 and 0.8 <= delay <= 1.2
    api.terminal = make_terminal()
    mgr.step()
    assert mgr.state is S.CONNECTED and len(api.init_calls) == 2


def test_data_layer_failures_degrade_and_recovery_reports_clear_them() -> None:
    mgr, _, _, _, _ = build()
    mgr.step()
    mgr.report_data_failure("copy_rates returned None for 3 minutes")
    mgr.step()
    assert mgr.state is S.DEGRADED and "copy_rates" in mgr.snapshot().detail
    mgr.report_data_ok()
    mgr.step()
    mgr.step()
    assert mgr.state is S.CONNECTED


def test_missing_python_package_is_a_permanent_error_with_manual_retry() -> None:
    class Broken(FakeMt5Api):
        def initialize(self, path, *, timeout_ms):  # type: ignore[no-untyped-def]
            raise MT5NotAvailableError("package missing")

    mgr, _, _, _, _ = build(api=Broken())
    assert mgr.step() == 3600.0 and mgr.state is S.ERROR
    assert mgr.snapshot().reason == "mt5_package_unavailable"
    mgr.retry_now()
    assert mgr.state is S.DISCONNECTED


def test_mt5_exceptions_during_initialize_trigger_retry_not_crash() -> None:
    class Flaky(FakeMt5Api):
        def initialize(self, path, *, timeout_ms):  # type: ignore[no-untyped-def]
            raise MT5ConnectionError("pipe broken")

    mgr, _, _, _, _ = build(api=Flaky())
    assert mgr.step() > 0 and mgr.state is S.RECONNECTING
    assert "pipe broken" in mgr.snapshot().detail


def test_unexpected_exceptions_are_contained() -> None:
    api = FakeMt5Api(raise_on_terminal_info=ValueError("weird"))
    mgr, _, _, _, _ = build(api=api)
    assert mgr.step() > 0
    assert mgr.state is S.RECONNECTING and "weird" in mgr.snapshot().detail


def test_listener_failure_does_not_break_state_machine() -> None:
    api, disc = FakeMt5Api(), FakeDiscovery([EXE])

    def boom(*_: object) -> None:
        raise RuntimeError("ui bug")

    mgr = Mt5ConnectionManager(
        api, TerminalSettings(), disc, ManualClock(), listener=boom, rng=random.Random(0)
    )
    mgr.step()
    assert mgr.state is S.CONNECTED


def test_shutdown_detaches_and_does_not_kill_a_terminal_we_did_not_start() -> None:
    terminated: list[int] = []
    disc = FakeDiscovery([EXE], running=[(10, EXE)])
    mgr, api, _, _, _ = build(disc=disc, settings=TerminalSettings(close_terminal_on_exit=True))
    mgr.step()
    mgr.shutdown()
    assert api.shutdowns == 1 and mgr.state is S.DISCONNECTED and terminated == []
    assert mgr.step() == 3600.0  # stays stopped


def test_close_on_exit_only_terminates_the_process_we_launched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed: list[int] = []

    class Proc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def name(self) -> str:
            return "terminal64.exe"

        def terminate(self) -> None:
            killed.append(self.pid)

    monkeypatch.setattr("binary_bot.infrastructure.mt5.connection.psutil.Process", Proc)
    disc = FakeDiscovery([EXE])
    api = FakeMt5Api()
    original_init = api.initialize

    def launching_init(path, *, timeout_ms):  # type: ignore[no-untyped-def]
        disc.running = [(4242, EXE)]  # the terminal appears once initialize() starts it
        return original_init(path, timeout_ms=timeout_ms)

    api.initialize = launching_init  # type: ignore[method-assign]
    mgr, _, _, _, _ = build(
        api=api, disc=disc, settings=TerminalSettings(close_terminal_on_exit=True)
    )
    mgr.step()
    assert mgr.snapshot().launched_by_us
    mgr.shutdown()
    assert killed == [4242]


def test_close_on_exit_disabled_by_default_leaves_launched_terminal_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(pid: int) -> None:  # pragma: no cover - must not be called
        raise AssertionError("terminal must not be touched")

    monkeypatch.setattr("binary_bot.infrastructure.mt5.connection.psutil.Process", forbidden)
    disc = FakeDiscovery([EXE])
    api = FakeMt5Api()
    original_init = api.initialize

    def launching_init(path, *, timeout_ms):  # type: ignore[no-untyped-def]
        disc.running = [(4242, EXE)]
        return original_init(path, timeout_ms=timeout_ms)

    api.initialize = launching_init  # type: ignore[method-assign]
    mgr, _, _, _, _ = build(api=api, disc=disc)
    mgr.step()
    mgr.shutdown()
    assert mgr.state is S.DISCONNECTED


# ---------------------------------------------------------------------------- unreadable terminal


def test_a_running_terminal_with_an_unreadable_path_is_never_answered_by_launching_another() -> (
    None
):
    """Starting a second copy next to the user's own terminal is exactly what must not happen."""
    disc = FakeDiscovery([EXE])  # an installation exists, so the old code would have launched it
    disc.unreadable = [4242]
    mgr, api, _, _, _ = build(disc=disc)
    delay = mgr.step()
    snap = mgr.snapshot()
    assert mgr.state is S.ERROR and snap.reason == "terminal_path_unreadable"
    assert api.init_calls == [], "no terminal may be launched or attached to"
    assert delay == 15.0  # re-checked soon, so the user's fix is noticed quickly
    assert "administrator" in snap.detail and "Settings" in snap.detail


def test_the_unreadable_terminal_error_clears_when_the_process_goes_away() -> None:
    disc = FakeDiscovery([EXE])
    disc.unreadable = [4242]
    mgr, api, _, _, _ = build(disc=disc)
    mgr.step()
    assert mgr.state is S.ERROR
    disc.unreadable = []  # the user closed it (or restarted it at the same privilege level)
    disc.running = [(5, EXE)]
    mgr.step()
    assert mgr.state is S.CONNECTED and api.init_calls[0][0] == EXE


def test_a_readable_running_terminal_is_used_even_if_another_one_is_unreadable() -> None:
    disc = FakeDiscovery([EXE], running=[(777, EXE)])
    disc.unreadable = [4242]
    mgr, *_ = build(disc=disc)
    mgr.step()
    assert mgr.state is S.CONNECTED and mgr.snapshot().reused_running_terminal


def test_a_manually_configured_path_is_trusted_even_with_an_unreadable_process() -> None:
    manual = "C:\\Broker\\terminal64.exe"
    disc = FakeDiscovery([EXE])
    disc.unreadable = [4242]
    mgr, api, _, _, _ = build(disc=disc, settings=TerminalSettings(terminal_path=manual))
    mgr.step()
    assert mgr.state is S.CONNECTED and api.init_calls[0][0] == manual
