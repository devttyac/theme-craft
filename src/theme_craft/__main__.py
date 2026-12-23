"""Allow running the CLI via `python -m theme_craft`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
