"""Progress logging to the terminal running Streamlit. Level via OLIST_LOG_LEVEL (default INFO)."""
from __future__ import annotations

import logging
import os
import sys

log = logging.getLogger("olist")
if not log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s olist  %(message)s", "%H:%M:%S"))
    log.addHandler(_h)
    log.setLevel(os.getenv("OLIST_LOG_LEVEL", "INFO"))
    log.propagate = False
