"""Start Fakturama with a new, empty database. The old one is moved aside, never deleted."""

import os
import time
from datetime import datetime
from pathlib import Path

import psutil
from comtypes import COMError

import ui
from guard import children, class_of, dialogs_of, press_button, process_of, title, user32
from runlog import log, stop

WM_CLOSE = 0x0010


def start_new():
    """Close Fakturama, move its database aside and start it again.

    Fakturama creates an empty database when it finds none.
    """
    ui.connect()
    ui.stop_if_unfinished()
    ui.close_all_tabs()  # they would be opened again without their records
    ui.disconnect()
    folder = database_folder(title(ui.main_window))
    process = psutil.Process(process_of(ui.main_window))
    program = Path(process.exe())

    close(process, ui.main_window)
    old = move_aside(folder)
    log(f"the old database is now in {old}")
    os.startfile(program, cwd=program.parent)
    wait_until_ready()
    log("Fakturama started with a new database")


def database_folder(window_title):
    """Fakturama shows its data folder in the title: 'Fakturama - D:\\'."""
    folder = Path(window_title.partition(" - ")[2]) / "Database"
    if not (folder / "Database.script").exists():
        stop(f"no Fakturama database in {folder}")
    return folder.absolute()


def close(process, window):
    user32.PostMessageW(window, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + 60  # Fakturama makes a backup before it ends
    while process.is_running():
        for popup in list(dialogs_of(process.pid, window)):
            if title(popup) != "Quit Fakturama":
                stop(f"unexpected popup '{title(popup)}' while closing Fakturama")
            press_button(popup, "Yes")
        if time.monotonic() > deadline:
            stop("Fakturama didn't close")
        time.sleep(0.2)


def move_aside(folder):
    old = folder.with_name(f"Database.old-{datetime.now():%Y%m%d-%H%M%S}")
    try:
        return folder.rename(old)
    except OSError as error:
        stop(f"the database can't be moved, start Fakturama again: {error}")


def wait_until_ready():
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        for hwnd in children():
            if class_of(hwnd) == "SWT_Window0" and title(hwnd).startswith("Fakturama"):
                try:
                    if ui.find("Button", "Create: New Order", ui.uia.ControlFromHandle(hwnd)):
                        return
                except COMError:
                    pass  # the window is there, but still too busy to answer
        time.sleep(0.5)
    stop("Fakturama didn't start again, open it by hand")
