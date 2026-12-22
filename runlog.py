"""Shared by every file: the run folder, the log and the way to stop a run."""

import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
DEBUG = False  # main.py sets it for --debug
RUN = ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")


class Stop(Exception):
    """The run can't continue safely. A person has to look at it."""


def stop(message):
    raise Stop(message)


def debug(message):
    """A small step, logged only with --debug."""
    if DEBUG:
        log(f"    {message}")


def log(message):
    # An error text can contain the API key, so hide anything that looks like one.
    text = re.sub(r"AIza[\w-]+|AQ\.[\w-]+", "[key]", str(message))
    line = f"{datetime.now():%H:%M:%S}  {text}"
    print(line)
    RUN.mkdir(parents=True, exist_ok=True)
    with open(RUN / "run.log", "a", encoding="utf-8") as file:
        file.write(line + "\n")
