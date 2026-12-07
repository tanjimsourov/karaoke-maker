"""Compatibility export of the project's shared content detector."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from content_checker.visual import *
