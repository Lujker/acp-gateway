"""Human-readable output for terminals and redirected Windows commands."""

import sys


def print_line(text: str) -> None:
    """Keep printable text and escape characters unavailable to a legacy stream."""
    try:
        print(text)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(encoding, errors="backslashreplace").decode(encoding))
