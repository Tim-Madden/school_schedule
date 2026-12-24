# config.py

# standard library imports
import io
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# third-party imports
import pandas as pd

# ===================================
# Global File Paths and Variables
# ==================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = BASE_DIR / "data" / "cache"

SCHOOL_ID = "Demo Middle School"
SCHOOL_YEAR = "2027-2028"
RAW_SCHOOL_DIR = DATA_DIR / "raw" / "demo_one_year"



# ===================================
# Logging Setup
# ===================================
LOG_LEVEL = logging.INFO
PROGRESS = 25
logging.addLevelName(PROGRESS, "PROGRESS")


class _ColorFormatter(logging.Formatter):
    """Custom logging formatter to color INFO level messages in bright blue and leave other levels uncolored."""

    def format(self, record: logging.LogRecord) -> str:
        blue = "\033[94m"
        reset = "\033[0m"
        if logging.getLogger().isEnabledFor(logging.DEBUG):
            text = f"{record.levelname} {record.name}: {record.getMessage()}"
        else:
            text = f"{record.levelname}: {record.getMessage()}"
        if record.levelno == logging.INFO:
            return f"{blue}{text}{reset}"
        return text


def setup_logging(level: int = LOG_LEVEL) -> None:
    """Setup pretty logging with bright blue text for INFO level messages and normal text for other levels."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_ColorFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)


# ===================================
# Force Matplotlib to work in PyCharm
# ===================================
python_dir = os.path.dirname(sys.executable)
conda_bin_dir = os.path.join(python_dir, "Library", "bin")
if os.path.exists(conda_bin_dir) and conda_bin_dir not in os.environ["PATH"]:
    os.environ["PATH"] = conda_bin_dir + os.path.pathsep + os.environ["PATH"]