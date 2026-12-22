"""The popup guard with simulated windows. Fakturama is not needed."""

import time

import pytest

import guard as g
import runlog
from runlog import Stop


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """A fake desktop: a dict of open popups {handle: (title, text)}."""
    popups = {}
    monkeypatch.setattr(runlog, "RUN", tmp_path)
    monkeypatch.setattr(g, "process_of", lambda hwnd: 1)
    monkeypatch.setattr(g, "dialogs_of", lambda pid, main: list(popups))
    monkeypatch.setattr(g, "title", lambda hwnd: popups.get(hwnd, ("", ""))[0])
    monkeypatch.setattr(g, "texts", lambda hwnd: popups.get(hwnd, ("", ""))[1])
    monkeypatch.setattr(g, "is_open", lambda hwnd: hwnd in popups)
    monkeypatch.setattr(g, "press_ok", popups.pop)
    return popups


@pytest.fixture
def guard(desk):
    watcher = g.Guard(main=99)
    watcher.start()
    yield watcher
    watcher.done.set()


def test_nothing_open(guard):
    guard.check()


def test_unknown_popup_stops(guard, desk):
    desk[1] = ("Internal Error", "NullPointerException")
    with pytest.raises(Stop, match="NullPointerException"):
        guard.check()


def test_short_popup_is_still_reported(guard, desk):
    desk[1] = ("Error", "gone soon")
    time.sleep(0.5)  # only the thread can see it
    desk.clear()
    with pytest.raises(Stop, match="gone soon"):
        guard.check()


def test_net_notice_is_confirmed(guard, desk):
    desk[1] = ("Information", "Net values are used!")
    guard.check()
    assert not desk


def test_expected_popup_is_allowed(guard, desk):
    with guard.expect("Select the address"):
        desk[1] = ("Select the address", "")
        guard.check()
        desk.clear()
    guard.check()


def test_popup_without_title_can_be_expected(guard, desk):
    desk[1] = ("", "Invoice addr.")
    with pytest.raises(Stop):
        guard.check()
    desk.clear()
    with guard.expect(""):
        desk[2] = ("", "Invoice addr.")
        guard.check()
        desk.clear()


def test_second_popup_during_expect_stops(guard, desk):
    with pytest.raises(Stop, match="Internal Error"):
        with guard.expect("Select the address"):
            desk[1] = ("Select the address", "")
            desk[2] = ("Internal Error", "")
            guard.check()


def test_real_error_is_not_hidden_by_an_open_popup(guard, desk):
    start = time.monotonic()
    with pytest.raises(Stop, match="two matching debtors"):
        with guard.expect("Select the address"):
            desk[1] = ("Select the address", "")
            raise Stop("two matching debtors")
    assert time.monotonic() - start < 1


def test_dead_guard_stops_the_run(guard, monkeypatch):
    def broken(pid, main):
        raise OSError("lost")
    monkeypatch.setattr(g, "dialogs_of", broken)
    guard.join(2)
    with pytest.raises(Stop, match="not running: lost"):
        guard.check()


def test_other_window_in_front_stops(guard, monkeypatch):
    monkeypatch.setattr(g, "process_of", lambda hwnd: 2)
    monkeypatch.setattr(g.user32, "SetForegroundWindow", lambda hwnd: 0)
    with pytest.raises(Stop, match="not in front"):
        guard.check()
