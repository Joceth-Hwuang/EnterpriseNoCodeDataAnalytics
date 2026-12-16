"""Progress logging to the terminal running Streamlit. Level via NOCODEANALYTICS_LOG_LEVEL (default INFO)."""
from __future__ import annotations

import logging
import os
import sys

log = logging.getLogger("nocodeanalytics")
if not log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s nocodeanalytics  %(message)s", "%H:%M:%S"))
    log.addHandler(_h)
    log.setLevel(os.getenv("NOCODEANALYTICS_LOG_LEVEL", "INFO"))
    log.propagate = False
