"""Standalone agent package and explicitly bundled supervisor modules."""
from pathlib import Path
import sys

# The shared controller/supervisor also have standalone script entry points.
# Only this installed source directory is added, never a remotely supplied path.
_source = str(Path(__file__).resolve().parent)
if _source not in sys.path:
    sys.path.insert(0, _source)
