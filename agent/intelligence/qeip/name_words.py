"""agent/src/name_words.py (a clashing name gets a word, never a counter), loaded the way the portal loads
pipeline modules."""
from pathlib import Path


def words():
    from qeip.commands import load_pipeline_module
    return load_pipeline_module(Path(__file__).resolve().parents[2] / "src" / "name_words.py")
