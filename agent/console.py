"""Console output that cannot crash a run."""

from __future__ import annotations

import sys


def tolerant_output() -> None:
    """Print '?' for a character the output encoding lacks instead of raising. On Windows a redirected
    stdout is cp1252, and one arrow in the model's text ended an eval run after the paid LLM calls."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
