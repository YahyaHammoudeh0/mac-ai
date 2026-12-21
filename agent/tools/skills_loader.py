# righthand: platform=darwin role=hub
"""Loads agent/skills.py (JSON skills -> tools). core.load_tools only scans agent/tools/, so this is the hook."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("righthand_skills", Path(__file__).resolve().parent.parent / "skills.py")
_spec.loader.exec_module(importlib.util.module_from_spec(_spec))
