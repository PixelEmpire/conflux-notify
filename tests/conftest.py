"""
Runs conflux-notify's tests inside a Conflux checkout, with Conflux's own test fixtures (a fresh database per test,
users boss/leah/artie, a project with a shot).

    CONFLUX_ROOT=../Conflux python -m pytest        (default: a Conflux folder next to this repository)
"""

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(REPO, "notify")
CONFLUX_ROOT = os.path.abspath(os.environ.get("CONFLUX_ROOT") or os.path.join(REPO, "..", "Conflux"))
if not os.path.isfile(os.path.join(CONFLUX_ROOT, "core", "notifications.py")):
    raise SystemExit(f"conflux-notify's tests need a Conflux checkout: set CONFLUX_ROOT (looked in {CONFLUX_ROOT})")
for path in (PLUGIN_DIR, CONFLUX_ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)
os.chdir(CONFLUX_ROOT)  # Conflux finds its config, templates and publish plugins relative to its folder

from tests.conftest import *  # noqa: E402,F401,F403  Conflux's fixtures
from tests.test_publisher import shot_setup  # noqa: E402,F401
