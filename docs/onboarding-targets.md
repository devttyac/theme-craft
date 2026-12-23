# Onboarding a New Target App

`theme-craft` defines every supported app in a single declarative `TARGET_REGISTRY` inside `src/theme_craft/cli.py`. You can inspect it anytime:

```bash
theme-craft targets --json
```

## Checklist for Adding a Target

1. **Confirm schema & OS scope:**
   - Identify config path(s) on macOS, Linux, and Windows (avoid editing core user settings files unless a safe section merge + backup strategy exists).
   - Confirm file format (JSON, JSONC, TOML, XML, plist, CSS, key=value), wallpaper support, and whether auto-apply/reload is safe.

2. **Register metadata in `src/theme_craft/cli.py`:**
   - Add the slug to `ALL_CORE_TARGETS` or `ALL_KNOWN_TARGETS`.
   - Add a `TARGET_REGISTRY` entry with `label`, `core`, `platforms`, `supports_wallpaper`, `wallpaper_surfaces`, `auto_apply`, `config_path`, and `notes`.
   - If the app is POSIX-only or Windows-only, update `_POSIX_ONLY_TARGETS` or platform guards accordingly.

3. **Add read-only auto-discovery:**
   - Add a detection probe in `detect_installed_targets()` so `theme-craft discover` and `--targets auto` detect the app automatically.

4. **Implement builder, validator, and lifecycle hooks:**
   - Put pure generators/validators in `src/theme_craft/extra_targets.py` (stdlib only).
   - Wire into `cmd_generate`, `cmd_validate`, `cmd_install` (Phase 1 validate-before-write + exclusive backup), `cmd_list`, `cmd_current`, `cmd_revert` (if backing up an existing file), and `cmd_remove`.

5. **Enforce safety invariants:**
   - Use `_read_text_nofollow` / `_read_bytes_nofollow` (`O_NOFOLLOW | O_BINARY`, `1 MiB` cap).
   - Use `_is_reparse_or_symlink` and `_reject_symlink_chain` (never bare `.is_symlink()`).
   - Use `write_exclusive_backup` (`O_CREAT | O_EXCL | O_NOFOLLOW | O_BINARY`, `0o600` on POSIX) and guard `os.fchmod` with `hasattr(os, "fchmod")`.
   - Use `_minimal_subprocess_env()` and explicit timeouts for any subprocess (never `shell=True`).
   - Add strict allowlist validation before copying or invoking any external parser.
   - Add `_sanitize_display` for human output and `ALLOWED_RESTORE_NAMES` if restoring a backup file.

6. **Add tests:**
   - Cover generation, validation, discovery, `install`/`list`/`current`/`revert`/`remove`, and negative security payloads (malformed syntax, traversal, symlink/reparse points, ANSI/control/`Cf`/Tag-block chars) in `tests/test_theme_craft.py`.
   - Run `python3 -B -m unittest discover -s tests -v`.
