"""UTF-8 text for CLI output, including redirected Windows pipes."""
import sys


def ensure_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        configure = getattr(stream, "reconfigure", None)
        if configure is not None:
            configure(encoding="utf-8", errors="replace")
