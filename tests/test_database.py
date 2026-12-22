"""Moving the database aside. Fakturama is not needed."""

import pytest
from comtypes import COMError

import database
from runlog import Stop


def test_database_folder_comes_from_the_window_title(tmp_path):
    (tmp_path / "Database").mkdir()
    (tmp_path / "Database" / "Database.script").touch()
    assert database.database_folder(f"Fakturama - {tmp_path}") == tmp_path / "Database"


@pytest.mark.parametrize("title", ["Fakturama", "Fakturama - Z:\\nothing"])
def test_unknown_folder_stops(title):
    with pytest.raises(Stop, match="no Fakturama database"):
        database.database_folder(title)


def test_the_old_database_is_kept(tmp_path):
    folder = tmp_path / "Database"
    folder.mkdir()
    (folder / "Database.script").write_text("orders")
    old = database.move_aside(folder)
    assert not folder.exists()
    assert (old / "Database.script").read_text() == "orders"


def test_a_locked_database_stops(tmp_path):
    folder = tmp_path / "Database"
    folder.mkdir()
    with open(folder / "Database.script", "w"), pytest.raises(Stop, match="can't be moved"):
        database.move_aside(folder)


def test_a_busy_window_is_asked_again(monkeypatch):
    answers = [COMError(-2146233083, None, (None, None, None, 0, None)), None, "the button"]

    def find(*args):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(database, "children", lambda: [1])
    monkeypatch.setattr(database, "class_of", lambda hwnd: "SWT_Window0")
    monkeypatch.setattr(database, "title", lambda hwnd: "Fakturama - D:\\")
    monkeypatch.setattr(database.ui.uia, "ControlFromHandle", lambda hwnd: None)
    monkeypatch.setattr(database.ui, "find", find)
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)
    database.wait_until_ready()
    assert not answers
