"""Watch Fakturama for popups. The thread only detects them; the main thread decides."""

import ctypes
import threading
import time
from collections import deque
from contextlib import contextmanager
from ctypes import wintypes

from runlog import log, stop

user32 = ctypes.WinDLL("user32")
WindowCallback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPVOID,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
user32.EnumChildWindows.argtypes = [wintypes.HWND, WindowCallback, wintypes.LPARAM]

WM_GETTEXT, BM_CLICK, SMTO_ABORTIFHUNG = 0x000D, 0x00F5, 0x0002
GWL_STYLE, TITLE_BAR, MINIMIZE_BOX = -16, 0x00C00000, 0x00020000
SW_MAXIMIZE, SW_MINIMIZE_QUIETLY = 3, 7
UNUSED_KEY, KEY_UP = 0xFF, 0x0002
MAX_RETURNS = 3
NET_NOTICE = "Net values are used!"


# ---------- windows ----------

def process_of(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def class_of(hwnd):
    buffer = ctypes.create_unicode_buffer(100)
    user32.GetClassNameW(hwnd, buffer, 100)
    return buffer.value


def title(hwnd):
    buffer = ctypes.create_unicode_buffer(300)
    user32.GetWindowTextW(hwnd, buffer, 300)
    return buffer.value


def is_open(hwnd):
    return bool(user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd))


def children(parent=None):
    """Child windows of a window, or every top window when no parent is given."""
    found = []
    collect = WindowCallback(lambda hwnd, _: found.append(hwnd) or True)
    user32.EnumChildWindows(parent, collect, 0) if parent else user32.EnumWindows(collect, 0)
    return found


def texts(hwnd):
    """All text inside a popup. WM_GETTEXT also reads text boxes; GetWindowText returns ''."""
    lines = []
    for child in children(hwnd):
        buffer, done = ctypes.create_unicode_buffer(2000), ctypes.c_size_t()
        user32.SendMessageTimeoutW(child, WM_GETTEXT, 2000, buffer, SMTO_ABORTIFHUNG, 200, done)
        if buffer.value.strip():
            lines.append(buffer.value.strip())
    return " | ".join(lines)


def dialogs_of(pid, main):
    """Visible popups: standard dialogs, and any other window with a title bar."""
    for hwnd in children():
        if hwnd == main or process_of(hwnd) != pid or not is_open(hwnd):
            continue
        # An open dropdown has one of the two title bar bits, so both must be set.
        has_title_bar = user32.GetWindowLongW(hwnd, GWL_STYLE) & TITLE_BAR == TITLE_BAR
        if class_of(hwnd) == "#32770" or has_title_bar:
            yield hwnd


def minimize_others(pid):
    """Minimize every window that isn't Fakturama's. Nothing is closed."""
    for hwnd in children():
        if (process_of(hwnd) != pid and is_open(hwnd) and not user32.IsIconic(hwnd)
                and user32.GetWindowLongW(hwnd, GWL_STYLE) & MINIMIZE_BOX):
            user32.ShowWindowAsync(hwnd, SW_MINIMIZE_QUIETLY)
    time.sleep(0.3)


def bring_to_front(hwnd):
    """Windows only lets a program change the front window after it sent some input,
    so press a key that does nothing first."""
    user32.keybd_event(UNUSED_KEY, 0, 0, 0)
    user32.keybd_event(UNUSED_KEY, 0, KEY_UP, 0)
    user32.SetForegroundWindow(hwnd)


# ---------- guard ----------

class Guard(threading.Thread):
    def __init__(self, main):
        super().__init__(daemon=True)
        self.main, self.pid = main, process_of(main)
        self.expected = None  # title of the popup we opened on purpose
        self.seen, self.alerts = set(), deque()
        self.returns = 0  # how often Fakturama had to be brought back
        self.error, self.lock, self.done = None, threading.Lock(), threading.Event()

    def run(self):
        try:
            while not self.done.wait(0.2):
                self.scan()
        except Exception as error:
            self.error = error  # check() reports it: a dead guard must stop the run

    def scan(self):
        with self.lock:  # both threads call this
            now = set(dialogs_of(self.pid, self.main))
            self.seen &= now
            for hwnd in now - self.seen:
                name, body = title(hwnd), texts(hwnd)
                if name != self.expected and is_open(hwnd):
                    self.seen.add(hwnd)
                    self.alerts.append((hwnd, name, body))

    def check(self):
        """Call before and after every action. Stops the run on anything unexpected."""
        if self.error or not self.is_alive():
            stop(f"the popup guard is not running: {self.error}")
        self.scan()
        while self.alerts:
            self.handle(*self.alerts.popleft())
        self.keep_in_front()

    def handle(self, hwnd, name, body):
        log(f"popup '{name}': {body}")
        if NET_NOTICE not in f"{name} {body}":
            stop(f"unexpected popup '{name}': {body}")
        press_button(hwnd, "OK")
        self.seen.discard(hwnd)

    def keep_in_front(self):
        # Windows can report another window for a moment while switching.
        if self.in_front(0.4):
            return
        name = title(user32.GetForegroundWindow())
        if self.returns == MAX_RETURNS:
            stop(f"'{name}' came in front again: is someone using the computer?")
        self.returns += 1
        log(f"'{name}' is in front, minimizing it and going back to Fakturama")
        minimize_others(self.pid)
        if user32.IsIconic(self.main):
            user32.ShowWindow(self.main, SW_MAXIMIZE)
        popups = list(dialogs_of(self.pid, self.main))
        bring_to_front(popups[0] if popups else self.main)
        if not self.in_front(2):
            stop(f"Fakturama is not in front, '{title(user32.GetForegroundWindow())}' is")

    def in_front(self, timeout):
        deadline = time.monotonic() + timeout
        while process_of(user32.GetForegroundWindow()) != self.pid:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.05)
        return True

    @contextmanager
    def expect(self, name):
        """Allow the popup we open inside the block, and make sure it closes."""
        self.expected = name
        try:
            yield
            deadline = time.monotonic() + 5
            while any(title(hwnd) == name for hwnd in dialogs_of(self.pid, self.main)):
                if time.monotonic() > deadline:
                    stop(f"the popup '{name}' didn't close")
                time.sleep(0.05)
        finally:
            self.expected = None


def press_button(hwnd, name):
    """Click a button of exactly this popup and wait until the popup is gone."""
    button = next((child for child in children(hwnd) if title(child).replace("&", "") == name), None)
    if not button:
        stop(f"the popup '{title(hwnd)}' has no {name} button")
    user32.PostMessageW(button, BM_CLICK, 0, 0)
    deadline = time.monotonic() + 5
    while is_open(hwnd):
        if time.monotonic() > deadline:
            stop(f"the popup '{title(hwnd)}' didn't close")
        time.sleep(0.05)
