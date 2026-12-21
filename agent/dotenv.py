"""Minimal .env reader shared by the command-line entry points.

KEY=VALUE lines only. Real environment variables win, and empty values are
skipped so an empty ``ANTHROPIC_API_KEY=`` never hides an ``ant auth login``
profile.

    python -m agent.dotenv get KEY    # prints the value (environment first, then .env), no newline
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def read_dotenv(path: str | Path = ".env") -> dict[str, str]:
    p = Path(path)
    if not p.exists():
        return {}
    values = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            values.setdefault(key.strip(), value)
    return values


def load_dotenv(path: str | Path = ".env") -> None:
    for key, value in read_dotenv(path).items():
        os.environ.setdefault(key, value)


def get_value(key: str, path: str | Path = ".env") -> str:
    """The value of `key`: the environment first, then the .env file, else ""."""
    return os.environ.get(key) or read_dotenv(path).get(key, "")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "get":
        print("usage: python -m agent.dotenv get KEY", file=sys.stderr)
        return 2
    sys.stdout.write(get_value(argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
