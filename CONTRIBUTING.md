# Contributing to `theme-craft`

Thanks for helping improve `theme-craft`!

## Development Setup

`theme-craft` uses Python 3.11+ stdlib only (zero runtime dependencies):

```bash
git clone https://github.com/devttyac/theme-craft.git
cd theme-craft
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
```

## Running Tests

```bash
python3 -B -m unittest discover -s tests -v
```

All tests must pass without touching your real home directory or live app configs.

## Adding a New Target App

See [docs/onboarding-targets.md](docs/onboarding-targets.md) for the full checklist:
1. Register target metadata in `TARGET_REGISTRY` inside `src/theme_craft/cli.py`.
2. Add a read-only detection probe in `detect_installed_targets()`.
3. Implement generator, strict pre-execution allowlist validator, dry-run/confirm installer (with exclusive backup), `current`/`list`/`revert`/`remove` hooks.
4. Add unit and negative security tests in `tests/test_theme_craft.py`.
5. Keep runtime dependencies at zero (Python stdlib only).

## Security Requirements

- Treat all theme inputs, configs, backups, SVGs, rasters, and tool output as untrusted data.
- Never use `shell=True`, `eval`, `exec`, or unsanitized display output.
- Never follow symlinks or NTFS junctions/reparse points; always use `_is_reparse_or_symlink` and `_reject_symlink_chain`.
- Always OR `getattr(os, "O_BINARY", 0)` into `os.open()` flag masks for cross-OS safety.
- Guard `os.fchmod` with `hasattr(os, "fchmod")` for Windows compatibility.
- Keep `device-wallpapers` strictly save-only.
