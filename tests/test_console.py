import io
import sys

import pytest

from agent.cli import main as agent_main


def test_output_to_a_cp1252_file_does_not_crash_on_an_arrow(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(UnicodeEncodeError):
        print("image dev \u2192 1.1.0", flush=True)
    with pytest.raises(SystemExit):
        agent_main(["--help"])  # any entry through the CLI sets it up
    print("image dev \u2192 1.1.0", flush=True)
    assert b"image dev ? 1.1.0" in out.buffer.getvalue()
