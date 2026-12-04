"""
src — Core Application Package for Sensationz WhatsApp Chat Automation.
"""

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src import ai_usage  # noqa: E402,F401  (counts the tokens of every AI call, in every process)
