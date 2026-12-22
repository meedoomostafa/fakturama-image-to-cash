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
    monkeypatch.setattr(g, "press_button", lambda hwnd, name: popups.pop(hwnd))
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


@pytest.fixture
def covered(monkeypatch):
    """Another program (window 7, process 2) is in front of Fakturama (window 99)."""
    state = {"front": 7, "minimized": []}
    monkeypatch.setattr(g, "process_of", lambda hwnd: 1 if hwnd == 99 else 2)
    monkeypatch.setattr(g, "minimize_others", state["minimized"].append)
    monkeypatch.setattr(g.user32, "GetForegroundWindow", lambda: state["front"])
    monkeypatch.setattr(g, "bring_to_front", lambda hwnd: state.update(front=hwnd))
    return state


def test_covered_fakturama_comes_back(guard, covered):
    guard.check()
    assert covered == {"front": 99, "minimized": [1]}


def test_stops_when_someone_uses_the_computer(guard, covered):
    for _ in range(g.MAX_RETURNS):
        guard.check()
        covered["front"] = 7
    with pytest.raises(Stop, match="using the computer"):
        guard.check()
    assert covered["front"] == 7  # their window is left alone


def test_stops_if_fakturama_cannot_come_back(guard, covered, monkeypatch):
    monkeypatch.setattr(g, "bring_to_front", lambda hwnd: None)
    with pytest.raises(Stop, match="not in front"):
        guard.check()


def test_only_open_windows_of_others_are_minimized(monkeypatch):
    # Window 1 is Fakturama, 2 is a normal one, 3 is minimized, 4 (the taskbar) can't be.
    done = []
    monkeypatch.setattr(g, "children", lambda: [1, 2, 3, 4])
    monkeypatch.setattr(g, "process_of", lambda hwnd: hwnd)
    monkeypatch.setattr(g, "is_open", lambda hwnd: True)
    monkeypatch.setattr(g.user32, "IsIconic", lambda hwnd: hwnd == 3)
    monkeypatch.setattr(g.user32, "GetWindowLongW",
                        lambda hwnd, _: 0 if hwnd == 4 else g.MINIMIZE_BOX)
    monkeypatch.setattr(g.user32, "ShowWindowAsync", lambda hwnd, _: done.append(hwnd))
    g.minimize_others(pid=1)
    assert done == [2]
