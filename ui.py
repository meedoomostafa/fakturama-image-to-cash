"""Find, click, type and read inside Fakturama. No screen position is stored anywhere:
every click uses the place where Windows says the control is right now."""

import ctypes
import re
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation

import uiautomation as uia  # must stay first: it turns on DPI awareness
from PIL import ImageGrab

from guard import (SW_MAXIMIZE, Guard, bring_to_front, children, class_of, minimize_others,
                   process_of, title, user32)
from runlog import RUN, debug, log, stop

uia.SetGlobalSearchTimeout(1)
ES_MULTILINE = 0x0004
DARK = 128  # table text is darker than this in the light theme

guard = None
main_window = 0
last_click = (None, 0)


# ---------- start and stop ----------

def connect():
    """Bring the running Fakturama to the front and start the popup guard."""
    global guard, main_window
    windows = [hwnd for hwnd in children()
               if class_of(hwnd) == "SWT_Window0" and title(hwnd).startswith("Fakturama")]
    if len({process_of(hwnd) for hwnd in windows}) != 1:
        stop("start Fakturama once and wait until its main window is open")
    main_window = windows[0]
    minimize_others(process_of(main_window))
    user32.ShowWindow(main_window, SW_MAXIMIZE)
    bring_to_front(main_window)
    guard = Guard(main_window)
    guard.start()
    time.sleep(0.5)
    guard.check()


def disconnect():
    if guard:
        guard.done.set()


def screenshot(name):
    RUN.mkdir(parents=True, exist_ok=True)
    file = RUN / f"{name}.png"
    ImageGrab.grab().save(file)
    return file


# ---------- finding controls ----------

def controls(root=None):
    """Every control below root. UIA lists only the tab that is in front."""
    root = root or uia.ControlFromHandle(main_window)
    return [control for control, _ in uia.WalkControl(root)]


def windows(class_name):
    """Fakturama's open windows of one class: dropdown lists, menus, tooltips, popups."""
    return [uia.ControlFromHandle(hwnd) for hwnd in children()
            if class_of(hwnd) == class_name and process_of(hwnd) == guard.pid
            and user32.IsWindowVisible(hwnd)]


def find(kind, name, root=None):
    """The control with this type and name, or None."""
    return next((c for c in controls(root) if c.ControlTypeName == f"{kind}Control"
                 and c.Name == name), None)


def need(kind, name, root=None):
    return wait(lambda: find(kind, name, root), f"{kind} '{name}'")


def wait(condition, what, timeout=10):
    """Poll until the condition is true. The guard is checked every time."""
    deadline = time.monotonic() + timeout
    while True:
        guard.check()
        result = condition()
        if result:
            return result
        if time.monotonic() > deadline:
            stop(f"waited {timeout} s for {what}. {error_panel()}".strip())
        time.sleep(0.1)


def editor():
    """The upper tab area, where records are edited."""
    tabs = [c for c in controls() if c.ControlTypeName == "TabControl"]
    return min(tabs, key=lambda tab: tab.BoundingRectangle.top)


def tab_title():
    return editor().Name.replace("&&", "&")  # a tab shows "&" as "&&"


def beside(label, kind="Edit", index=0, root=None):
    """The field to the right of a label. index=1 is the second field in that row.

    Some labels appear twice (VAT is a dropdown and a total), so the pair that is
    closest together wins.
    """
    found = controls(root or editor())
    labels = [c.BoundingRectangle for c in found
              if c.ControlTypeName in ("TextControl", "CheckBoxControl") and c.Name == label]
    fields = [(c.BoundingRectangle, c) for c in found if c.ControlTypeName == f"{kind}Control"]
    best = None
    for text in labels:
        row = sorted(((box.left, c) for box, c in fields
                      if box.left >= text.right and box.top <= text.ycenter() <= box.bottom),
                     key=lambda pair: pair[0])
        if len(row) > index and (best is None or row[0][0] - text.right < best[0]):
            best = (row[0][0] - text.right, row[index][1])
    return best and best[1]


def field(label, kind="Edit", index=0, root=None):
    return wait(lambda: beside(label, kind, index, root), f"the field '{label}'")


def value(control):
    return control.GetValuePattern().Value.strip()  # some dropdown texts end with a space


def scale():
    return user32.GetDpiForWindow(main_window) / 96


# ---------- mouse and keyboard ----------

def click(control, from_left=None):
    """Click the middle of a control, or a point counted from its left edge."""
    debug(f"click {control.ControlTypeName.removesuffix('Control')} '{control.Name}'")
    box = control.BoundingRectangle
    x = box.xcenter() if from_left is None else box.left + int(from_left * scale())
    click_at(x, box.ycenter())


def click_at(x, y):
    global last_click
    guard.check()
    spot, when = last_click
    if spot == (x, y):
        # Two quick clicks on one spot are a double-click, which opens a record.
        time.sleep(max(0, when + 0.6 - time.monotonic()))
    uia.Click(x, y, waitTime=0.15)
    last_click = ((x, y), time.monotonic())
    guard.check()


def press(keys):
    debug(f"press {keys}")
    guard.check()
    uia.SendKeys(keys, waitTime=0.1)


def type_text(text):
    debug(f"type '{text}'")
    # SendKeys would read { and } as commands, so send plain characters.
    guard.check()
    for char in text:
        uia.SendUnicodeChar(char)
        time.sleep(0.005)
    time.sleep(0.1)


def focused_window():
    class GuiInfo(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("flags", ctypes.c_ulong),
                    *[(name, ctypes.c_void_p) for name in
                      ("active", "focus", "capture", "menu", "move", "caret")],
                    ("rect", ctypes.c_long * 4)]
    info = GuiInfo(size=ctypes.sizeof(GuiInfo))
    thread = user32.GetWindowThreadProcessId(main_window, None)
    user32.GetGUIThreadInfo(thread, ctypes.byref(info))
    return info.focus


def focused_in(control):
    """True if the keyboard goes to this control or to an editor inside it."""
    hwnd = focused_window()
    while hwnd:
        if hwnd == control.NativeWindowHandle:
            return True
        hwnd = user32.GetParent(ctypes.c_void_p(hwnd))
    return False


# ---------- fields ----------

def to_number(text):
    """Read '$1,250.00', '-10.00 %' or 'USD 250' as a number."""
    try:
        return Decimal(re.sub(r"[^\d.\-]", "", str(text)))
    except InvalidOperation:
        stop(f"'{text}' is not a number")


def same(shown, wanted):
    return to_number(shown) == wanted if isinstance(wanted, Decimal) else shown == wanted


def set_text(label, wanted, index=0, shown=None):
    """Type into a field, leave it, then read it back. Decimals are compared as numbers.

    Some fields show the text in another form, which is then given as shown.
    """
    debug(f"fill '{label}'")
    control = field(label, index=index)
    click(control)
    wait(lambda: focused_in(control), f"the focus in '{label}'", 3)
    press("{Ctrl}a")
    type_text(str(wanted))
    if not user32.GetWindowLongW(control.NativeWindowHandle, -16) & ES_MULTILINE:
        press("{Tab}")  # in a multi-line box, Tab would be typed as text
    confirm(label, wanted if shown is None else shown, index=index)


def confirm(label, wanted, kind="Edit", index=0):
    """Stop unless the field shows the wanted value."""
    shown = lambda: value(field(label, kind, index))
    deadline = time.monotonic() + 3
    while not same(shown(), wanted):
        if time.monotonic() > deadline:
            stop(f"'{label}' shows '{shown()}' instead of '{wanted}'")
        time.sleep(0.1)


def set_date(label, wanted):
    debug(f"fill the date '{label}'")
    control = field(label)
    click(control, from_left=8)  # start at the month; the middle is the day
    wait(lambda: focused_in(control), f"the focus in '{label}'", 3)
    type_text(f"{wanted:%m%d%Y}")
    press("{Tab}")
    confirm_date(label, wanted)


def confirm_date(label, wanted):
    # The month is shown by name, so a swapped day and month can't go unnoticed.
    confirm(label, f"{wanted:%b} {wanted.day}, {wanted.year}")


def pick(label, option, index=0):
    """Choose from a dropdown by clicking the option. Typing can choose a wrong one."""
    debug(f"choose '{option}' in '{label}'")
    combo = field(label, "ComboBox", index)
    if value(combo) != option:
        click(combo)
        choice = wait(lambda: option_of(option), f"'{option}' in the list '{label}'", 3)
        choice.GetScrollItemPattern().ScrollIntoView()
        click(choice)
    confirm(label, option, "ComboBox", index)


def option_of(option):
    return next((c for box in windows("ComboLBox") for c in controls(box)
                 if c.Name.strip() == option), None)


def icon(label, tooltip):
    """The unnamed picture below a label that shows this tooltip."""
    text = need("Text", label, editor()).BoundingRectangle
    pictures = [c for c in controls(editor()) if c.ControlTypeName == "ImageControl"
                and text.left - 5 <= c.BoundingRectangle.left <= text.right
                and c.BoundingRectangle.top >= text.bottom]
    for picture in sorted(pictures, key=lambda c: c.BoundingRectangle.top):
        box = picture.BoundingRectangle
        for step in range(-5, 1):  # a tooltip needs a moving mouse
            uia.SetCursorPos(box.xcenter() + step, box.ycenter())
            time.sleep(0.03)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if any(tooltip in window.Name for window in windows("tooltips_class32")):
                debug(f"found the icon '{tooltip}'")
                return picture
            time.sleep(0.05)
    stop(f"no icon '{tooltip}' beside '{label}'")


# ---------- tables ----------

def table(root):
    """The table inside root. Fakturama paints it itself, so UIA sees a big pane with
    nothing in it, except scrollbars."""
    def biggest_empty_pane():
        panes = [c for c in controls(root) if c.ControlTypeName == "PaneControl"
                 and all(child.ControlTypeName == "ScrollBarControl" for child in c.GetChildren())]
        return max(panes, key=lambda c: c.BoundingRectangle.width() * c.BoundingRectangle.height(),
                   default=None)

    return wait(biggest_empty_pane, "a table")


def has_rows(grid):
    """Look for dark pixels in the first row. Copying an empty table crashes Fakturama."""
    box, zoom = grid.BoundingRectangle, scale()
    # The header is 20 px high. The margins leave out the borders and the scrollbar.
    strip = ImageGrab.grab((box.left + int(6 * zoom), box.top + int(22 * zoom),
                            box.right - int(20 * zoom), box.top + int(37 * zoom)))
    return strip.convert("L").getextrema()[0] < DARK


def click_first_row(grid):
    box, zoom = grid.BoundingRectangle, scale()
    click_at(box.left + int(190 * zoom), box.top + int(30 * zoom))  # inside a text column
    wait(lambda: focused_in(grid), "the focus in the table", 3)


def copy_rows(grid):
    """Copy the selected rows as lists of cell texts."""
    before = user32.GetClipboardSequenceNumber()
    press("{Ctrl}c")
    wait(lambda: user32.GetClipboardSequenceNumber() != before, "the clipboard", 3)
    text = uia.GetClipboardText()
    if not text.strip():
        stop("the copied table is empty")
    rows = [line.split("\t") for line in text.splitlines()]
    if len({len(row) for row in rows}) != 1:
        stop(f"the copied table has uneven rows: {rows}")
    debug(f"copied {len(rows)} row(s)")
    for row in rows:
        debug("  " + " | ".join(row)[:150])
    return rows


def read_rows(grid, item_table=False):
    """Every row of a table, also those scrolled out of view."""
    guard.check()
    if not has_rows(grid):
        debug("the table is empty")
        return []
    debug("read the table: select all, then copy")
    if item_table:
        leave_cell(grid)  # not for other tables: Esc would close a popup
    else:
        click_first_row(grid)
    press("{Ctrl}a")
    return copy_rows(grid)


def read_stable(grid):
    """Read until two reads, 1 second apart, agree. The list updates a moment after typing."""
    rows = read_rows(grid)
    for _ in range(5):
        time.sleep(1)
        again = read_rows(grid)
        if again == rows:
            debug("two reads agree")
            return rows
        debug("the list changed, read it again")
        rows = again
    stop("the list keeps changing")


def select_row(grid, index, row):
    """Select one row by position and prove that it is the right one."""
    debug(f"select only row {index + 1}, then copy it to check it")
    click_first_row(grid)
    if index:
        press(f"{{Down {index}}}")
    if copy_rows(grid) != [row]:
        stop(f"could not select the row {row}")


def open_row(grid, index, name):
    """Open a record from a list with a double-click and wait for its tab."""
    debug(f"double-click row {index + 1} to open '{name}'")
    box, zoom = grid.BoundingRectangle, scale()
    x, y = box.left + int(190 * zoom), box.top + int((30 + 20 * index) * zoom)  # rows are 20 px high
    guard.check()
    uia.Click(x, y, waitTime=0.05)
    uia.Click(x, y, waitTime=0.1)
    wait(lambda: tab_title() == name, f"the tab '{name}'")


def wait_for_cell_editor(grid):
    """A click or a new line opens a cell editor, but only a moment later.

    A new line that is out of view opens none, so waiting in vain is fine.
    """
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if focused_in(grid) and focused_window() != grid.NativeWindowHandle:
            return
        time.sleep(0.05)


def leave_cell(grid):
    """Give the item table the keyboard, with no cell being edited."""
    if not focused_in(grid):
        click_first_row(grid)
        wait_for_cell_editor(grid)
    press("{Esc}")
    wait(lambda: focused_window() == grid.NativeWindowHandle, "the item table", 3)
    time.sleep(0.15)  # the closing editor would swallow the next key


def set_cell(grid, line, column, number):
    """Go to a cell of the item table with the keyboard and type a number."""
    leave_cell(grid)
    press("{Ctrl}{Home}")
    for key, times in (("Down", line - 1), ("Right", column)):
        if times:
            press(f"{{{key} {times}}}")
    type_text(str(number))
    press("{Enter}")
    time.sleep(0.3)  # the row is calculated again


# ---------- tabs, lists and popups ----------

def open_list(name):
    """Open a list from the Data menu on the left and return its area."""
    click(need("Text", name))
    return wait(lambda: find("Tab", name), f"the list '{name}'")


def search(area, text):
    debug(f"search for '{text}'")
    box = field("Search:", root=area)
    click(box)
    wait(lambda: focused_in(box), "the focus in the search box", 3)
    press("{Ctrl}a")
    type_text(text) if text else press("{Back}")
    if value(box) != text:
        stop(f"the search box shows '{value(box)}' instead of '{text}'")


def go_to_tab(name):
    """Bring an open editor tab to the front and give it the keyboard."""
    tab = next((c for c in controls(editor()) if c.ControlTypeName == "TabItemControl"
                and c.Name.lstrip("*").replace("&&", "&") == name), None)
    click(tab or stop(f"the tab '{name}' is not open"))
    wait(lambda: tab_title().lstrip("*") == name, f"the tab '{name}'")


def save():
    """Click Save once and wait until the tab loses its '*'."""
    if find("TabItem", "Delivery addr.", editor()):
        # Fakturama fails to save a new Order while the delivery tab is in front.
        click(need("TabItem", "Invoice addr.", editor()))
    if not tab_title().startswith("*"):
        stop(f"'{tab_title()}' has nothing to save")
    click(need("Button", "Save the current contents"))
    deadline = time.monotonic() + 15
    while tab_title().startswith("*"):
        guard.check()
        if time.monotonic() > deadline:
            stop(f"'{tab_title()}' was not saved. {error_panel()}")
        time.sleep(0.1)
    log(f"saved '{tab_title()}'")


def error_panel():
    """Fakturama shows some errors only in a small panel, not in a popup."""
    panel = find("Tab", "Error")
    return f"Fakturama says: {value(find('Edit', '', panel))}" if panel else ""


@contextmanager
def popup(name):
    """Work inside a popup that the caller opens: with popup("...") as window: ..."""
    with guard.expect(name):
        yield lambda: wait(lambda: popup_window(name), f"the popup '{name}'")


def popup_window(name):
    return next((window for window in windows("#32770") if window.Name == name), None)


def tabs():
    return [c for c in controls(editor()) if c.ControlTypeName == "TabItemControl"]


def stop_if_unfinished():
    unfinished = [tab.Name for tab in tabs() if tab.Name.startswith(("*", "New "))]
    if unfinished:
        stop(f"close these tabs in Fakturama first: {', '.join(unfinished)}")


def close_all_tabs():
    """Close the saved records. Only the start page stays open."""
    records = [tab for tab in tabs() if tab.Name != "Fakturama"]
    if records:
        click(records[-1])  # the start page would swallow the shortcut
        press("{Ctrl}{Shift}w")
        wait(lambda: len(tabs()) <= 1, "all tabs to close")


def close_tab(name):
    """Close a saved editor tab."""
    go_to_tab(name)
    press("{Ctrl}w")
    wait(lambda: tab_title() != name, f"the tab '{name}' to close")


def new_record(list_name, tab):
    """Create a record with the green + of its list and wait for the new tab.

    The links "New product" and "New Contact" on the left fail with an error after a
    customer was picked in an Order.
    """
    area = open_list(list_name)
    click(next(c for c in controls(area)
               if c.ControlTypeName == "ButtonControl" and c.Name.startswith("Create")))
    wait(lambda: tab_title().lstrip("*") == tab, f"the tab '{tab}'")
