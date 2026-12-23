#!/usr/bin/env python3
"""Deterministic Kitty & Fastfetch helper for `theme-craft`.

Manages self-contained Kitty themes + paired Fastfetch startup profiles under
~/.config/kitty/themes/:
- <id>.conf              Kitty color palette + wallpaper/tint/opacity/blur
- <id>-bg.<ext>          Optional paired terminal wallpaper
- <id>-fastfetch.jsonc   Optional paired Fastfetch layout & styling
- <id>-logo.<ext>        Optional paired Fastfetch Kitty-graphics emblem (or ASCII file)

Subcommands:
- list:    list installed themes, active status, and Fastfetch pairing
- current: inspect active Kitty theme, surface settings, and Fastfetch status
- check:   audit directive/module allowlists, hex colors, WCAG 2.1 contrast, assets,
           Kitty syntax, and paired Fastfetch config/logo
- apply:   safely swap the managed include block in kitty.conf and sync paired
           ~/.config/fastfetch/config.jsonc with exclusive backups, validation, and atomic writes
- tune:    update tint, opacity, blur, layout, or wallpaper inside a theme file safely
- revert:  restore the latest (or named) kitty.conf backup (and optionally Fastfetch backup)

Python 3 stdlib only. Zero third-party dependencies.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
BACKUP_NAME_RE = re.compile(r"^kitty\.conf\.bak-([A-Za-z0-9._-]+)$")
FF_BACKUP_NAME_RE = re.compile(r"^config\.jsonc\.bak-([A-Za-z0-9._-]+)$")
BACKUP_STAMP_RE = re.compile(r"^(\d{8})-(\d{6})(?:-(\d+))?$")
ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
ALLOWED_LAYOUTS = frozenset(
    {"cscaled", "scaled", "centered", "clamped", "tiled", "mirror-tiled"}
)
MAX_CONFIG_BYTES = 1 * 1024 * 1024  # 1 MiB cap for .conf / .jsonc reads
MAX_IMAGE_BYTES = 16 * 1024 * 1024  # 16 MiB hard cap
WARN_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MiB advisory warning (matches SKILL.md)
MAX_ASCII_LOGO_BYTES = 512 * 1024  # 512 KiB cap for file/file-raw ASCII logos
OPACITY_MIN = 0.1
OPACITY_MAX = 1.0
BLUR_MIN = 0
BLUR_MAX = 64

BEGIN_MARKER = "# BEGIN_KITTY_THEME_SKILL"
END_MARKER = "# END_KITTY_THEME_SKILL"
LEGACY_BEGIN_MARKER = "# BEGIN_KITTY_THEME"
LEGACY_END_MARKER = "# END_KITTY_THEME"

REQUIRED_COLOR_KEYS = (
    "background",
    "foreground",
    "cursor",
    *(f"color{i}" for i in range(16)),
)

# Strict allowlist of Kitty directives permitted inside self-contained themes/<id>.conf.
# Explicitly excludes geninclude, include, globinclude, envinclude, shell, watcher,
# allow_remote_control, listen_on, env, map, startup_session, etc.
ALLOWED_THEME_DIRECTIVES = frozenset(
    {
        "background",
        "foreground",
        "selection_background",
        "selection_foreground",
        "cursor",
        "cursor_text_color",
        "url_color",
        "active_border_color",
        "inactive_border_color",
        "bell_border_color",
        "tab_bar_background",
        "tab_bar_margin_color",
        "active_tab_foreground",
        "active_tab_background",
        "active_tab_font_style",
        "inactive_tab_foreground",
        "inactive_tab_background",
        "inactive_tab_font_style",
        "mark1_foreground",
        "mark1_background",
        "mark2_foreground",
        "mark2_background",
        "mark3_foreground",
        "mark3_background",
        "background_image",
        "background_image_layout",
        "background_image_linear",
        "background_tint",
        "background_tint_gaps",
        "background_opacity",
        "dynamic_background_opacity",
        "background_blur",
        "dim_opacity",
        *(f"color{i}" for i in range(256)),
    }
)

# Optional color directives that accept Kitty non-hex keywords in addition to #rgb/#rrggbb.
OPTIONAL_COLOR_KEYWORDS: dict[str, frozenset[str]] = {
    "selection_background": frozenset({"none"}),
    "selection_foreground": frozenset({"none"}),
    "cursor_text_color": frozenset({"background"}),
    "active_border_color": frozenset({"none"}),
    "inactive_border_color": frozenset({"none"}),
    "bell_border_color": frozenset({"none"}),
    "tab_bar_background": frozenset({"none"}),
    "tab_bar_margin_color": frozenset({"none"}),
    "active_tab_foreground": frozenset(),
    "active_tab_background": frozenset(),
    "inactive_tab_foreground": frozenset(),
    "inactive_tab_background": frozenset(),
    "url_color": frozenset(),
    "mark1_foreground": frozenset(),
    "mark1_background": frozenset(),
    "mark2_foreground": frozenset(),
    "mark2_background": frozenset(),
    "mark3_foreground": frozenset(),
    "mark3_background": frozenset(),
}

# Strict allowlists for passive Fastfetch configs (bans `command`, `command-raw`, `publicip`, `weather`).
RASTER_LOGO_TYPES = frozenset({"kitty", "kitty-direct", "kitty-icat"})
ASCII_LOGO_TYPES = frozenset({"file", "file-raw"})
ALLOWED_FASTFETCH_LOGO_TYPES = frozenset(
    {"", "none", "auto", "builtin", "small"} | RASTER_LOGO_TYPES | ASCII_LOGO_TYPES
)
ALLOWED_FASTFETCH_MODULE_TYPES = frozenset(
    {
        "title",
        "separator",
        "break",
        "custom",
        "os",
        "host",
        "bios",
        "bootmgr",
        "board",
        "chassis",
        "kernel",
        "initsystem",
        "uptime",
        "loadavg",
        "processes",
        "packages",
        "shell",
        "display",
        "brightness",
        "monitor",
        "lm",
        "de",
        "wm",
        "wmtheme",
        "theme",
        "icons",
        "font",
        "cursor",
        "wallpaper",
        "terminal",
        "terminalfont",
        "terminalsize",
        "terminaltheme",
        "cpu",
        "cpucache",
        "cpuusage",
        "gpu",
        "memory",
        "physicalmemory",
        "swap",
        "disk",
        "diskio",
        "physicaldisk",
        "battery",
        "poweradapter",
        "player",
        "media",
        "localip",
        "dns",
        "wifi",
        "datetime",
        "locale",
        "vulkan",
        "opengl",
        "opencl",
        "users",
        "bluetooth",
        "bluetoothradio",
        "sound",
        "camera",
        "gamepad",
        "version",
        "colors",
    }
)

# Static snippet passed to `kitty +runpy` — paths are ALWAYS supplied via sys.argv[1].
# Fails closed when Kitty reports any invalid config lines via accumulate_bad_lines.
KITTY_VALIDATE_SNIPPET = (
    "import sys; "
    "from kitty.config import load_config; "
    "bad = []; "
    "o = load_config(sys.argv[1], accumulate_bad_lines=bad); "
    "sys.stderr.write('\\n'.join(f'line {b.number}: {b.line} ({b.exception})' for b in bad) + ('\\n' if bad else '')); "
    "sys.exit(1 if bad else 0) if bad else print(o.background.as_sharp)"
)

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-Z\\-_])"
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class ThemeError(Exception):
    """Domain or validation error for kitty_theme_ctl."""


def _sanitize_display(text: Any) -> str:
    """Strip ANSI escape sequences, C0/C1 controls (incl. HT/LF/CR -> space), Unicode Cf/Tag-block formatters, and line/para separators."""
    s = _ANSI_ESCAPE_RE.sub("", str(text))
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = _CTRL_CHARS_RE.sub("", s)
    return "".join(
        ch for ch in s
        if unicodedata.category(ch) != "Cf"
        and not (0xE0000 <= ord(ch) <= 0xE007F)
        and ch not in ("\u0085", "\u2028", "\u2029")
    )


def _sanitize_json_value(val: Any) -> Any:
    if isinstance(val, str):
        return _sanitize_display(val)
    if isinstance(val, list):
        return [_sanitize_json_value(v) for v in val]
    if isinstance(val, dict):
        return {_sanitize_display(k): _sanitize_json_value(v) for k, v in val.items()}
    return val


def _minimal_subprocess_env() -> dict[str, str]:
    """Build a minimal environment for kitty/fastfetch validation (strips secrets/API keys)."""
    keep = ("PATH", "HOME", "TERM", "LANG", "LC_ALL", "LC_CTYPE", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR")
    if sys.platform.startswith("win"):
        keep = keep + ("SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    if not sys.platform.startswith("win"):
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        env.setdefault("TERM", "xterm-256color")
    return env


def validate_theme_id(theme_id: str) -> str:
    if not isinstance(theme_id, str) or not THEME_ID_RE.fullmatch(theme_id):
        raise ThemeError(
            f"Invalid theme id {theme_id!r}. Must match ^[a-z0-9][a-z0-9_-]{{0,63}}$."
        )
    return theme_id


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(path, "is_junction", lambda: False)():
        return True
    if sys.platform.startswith("win"):
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_flag and (getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    return False


def _reject_symlink(path: Path, label: str) -> None:
    if _is_reparse_or_symlink(path):
        raise ThemeError(f"Refusing symlink/reparse point for {label}: {path}")


def _reject_symlink_chain(root: Path, target: Path, label: str) -> None:
    """Reject any symlink on `root`, `target`, or any intermediate component between them."""
    _reject_symlink(root, "root directory")
    try:
        rel = target.relative_to(root)
    except ValueError:
        _reject_symlink(target, label)
        return
    cur = root
    for part in rel.parts:
        cur = cur / part
        _reject_symlink(cur, label)


def resolve_config_dir(raw: str | None) -> Path:
    base = Path(raw).expanduser() if raw else Path.home() / ".config" / "kitty"
    _reject_symlink(base, "config directory")
    return base.resolve()


def resolve_fastfetch_dir(raw: str | None) -> Path:
    base = Path(raw).expanduser() if raw else Path.home() / ".config" / "fastfetch"
    _reject_symlink(base, "fastfetch directory")
    return base.resolve()


def resolve_confined_file(root: Path, target: Path, label: str) -> Path:
    """Ensure `target` and intermediate components under `root` are non-symlinks strictly inside `root`."""
    _reject_symlink_chain(root, target, label)
    root_real = os.path.realpath(root)
    parent_real = os.path.realpath(target.parent)
    target_real = os.path.join(parent_real, target.name)
    try:
        common = os.path.commonpath([root_real, target_real])
    except ValueError as exc:
        raise ThemeError(f"Path {target} escapes root {root}") from exc
    if common != root_real or target_real == root_real:
        raise ThemeError(f"Path {target} escapes root {root}")
    return Path(target_real)


def _read_text_nofollow(path: Path, label: str, max_bytes: int = MAX_CONFIG_BYTES) -> str:
    """Read a regular non-symlink UTF-8 file using O_NOFOLLOW with a strict size cap."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise ThemeError(f"Cannot safely read {label} ({path}): {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ThemeError(f"Refusing non-regular file for {label}: {path}")
        if st.st_size > max_bytes:
            raise ThemeError(
                f"{label} exceeds {max_bytes} byte limit ({st.st_size} bytes): {path}"
            )
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        raise ThemeError(f"{label} exceeds {max_bytes} byte limit: {path}")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ThemeError(f"{label} is not valid UTF-8 ({path}): {exc}") from exc


def theme_path_for(config_dir: Path, theme_id: str) -> Path:
    validate_theme_id(theme_id)
    themes_dir = config_dir / "themes"
    _reject_symlink(themes_dir, "themes directory")
    candidate = themes_dir / f"{theme_id}.conf"
    return resolve_confined_file(themes_dir, candidate, "theme file")


def fastfetch_bundle_path_for(config_dir: Path, theme_id: str) -> Path:
    validate_theme_id(theme_id)
    themes_dir = config_dir / "themes"
    _reject_symlink(themes_dir, "themes directory")
    candidate = themes_dir / f"{theme_id}-fastfetch.jsonc"
    return resolve_confined_file(themes_dir, candidate, "fastfetch bundle")


def parse_jsonc(text: str) -> Any:
    """Single-pass O(N) JSONC parser stripping optional UTF-8 BOM, comments & trailing commas ONLY outside strings."""
    if text.startswith("\ufeff"):
        text = text[1:]
    n = len(text)
    out: list[str] = []
    i = 0
    in_str = False
    escape = False

    # Pass 1: strip // and /* ... */ comments outside strings (reject unclosed /*).
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue

        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                raise ThemeError("Invalid JSONC syntax: unclosed block comment /*")
            out.append(" ")
            i = end + 2
        else:
            out.append(ch)
            i += 1

    # Pass 2: strip trailing commas before } or ] ONLY outside double-quoted strings.
    stripped = "".join(out)
    m = len(stripped)
    cleaned: list[str] = []
    j = 0
    in_str = False
    escape = False
    while j < m:
        ch = stripped[j]
        if in_str:
            cleaned.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            j += 1
            continue

        if ch == '"':
            in_str = True
            cleaned.append(ch)
            j += 1
        elif ch == ",":
            k = j + 1
            while k < m and stripped[k] in (" ", "\t", "\r", "\n"):
                k += 1
            if k < m and stripped[k] in ("}", "]"):
                j += 1  # Drop trailing comma outside strings
            else:
                cleaned.append(ch)
                j += 1
        else:
            cleaned.append(ch)
            j += 1

    def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise ThemeError(f"Duplicate JSON key {k!r} in JSONC object")
            obj[k] = v
        return obj

    def _reject_bad_const(c: str) -> Any:
        raise ThemeError(f"Disallowed JSONC constant {c!r}")

    try:
        return json.loads("".join(cleaned), object_pairs_hook=_reject_dup_keys, parse_constant=_reject_bad_const)
    except json.JSONDecodeError as exc:
        raise ThemeError(f"Invalid JSONC syntax: {exc}") from exc


def parse_kitty_conf_directives(text: str) -> tuple[dict[str, str], list[tuple[int, str, str]], list[str]]:
    """Parse Kitty directives accurately (comments only at line start; strips leading BOM; detects line continuations).

    Returns (last_value_kv, all_entries[(lineno, key, val)], parse_errors).
    """
    text = text.lstrip("\ufeff")
    kv: dict[str, str] = {}
    entries: list[tuple[int, str, str]] = []
    errors: list[str] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw_line.rstrip("\r\n").endswith("\\"):
            errors.append(f"Line {lineno}: backslash line continuations are not permitted in theme files")
            continue
        parts = stripped.split(None, 1)
        if len(parts) == 2:
            key, val = parts[0], parts[1].strip()
            kv[key] = val
            entries.append((lineno, key, val))
        else:
            errors.append(f"Line {lineno}: malformed directive without value: {parts[0]!r}")
    return kv, entries, errors


def parse_kitty_conf_kv(text: str) -> dict[str, str]:
    """Convenience wrapper returning last-value-wins directive mapping."""
    kv, _, _ = parse_kitty_conf_directives(text)
    return kv


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    if not HEX_COLOR_RE.fullmatch(color):
        raise ThemeError(f"Invalid hex color: {color!r}")
    h = color[1:]
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _lin(channel: int) -> float:
        c = channel / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = relative_luminance(hex_to_rgb(fg_hex))
    l2 = relative_luminance(hex_to_rgb(bg_hex))
    lighter, darker = max(l1, l2), min(l1, l2)
    return round((lighter + 0.05) / (darker + 0.05), 2)


def find_active_theme(kitty_conf_text: str) -> dict[str, Any]:
    """Identify the active theme include in kitty.conf (ignoring unrelated includes)."""
    lines = kitty_conf_text.splitlines()
    in_managed = False
    in_legacy = False
    managed_include: str | None = None
    legacy_include: str | None = None
    last_theme_include: str | None = None

    theme_inc_re = re.compile(r"^themes/([a-z0-9][a-z0-9_-]{0,63})\.conf$")

    for raw in lines:
        stripped = raw.strip()
        if stripped == BEGIN_MARKER:
            in_managed = True
            continue
        if stripped == END_MARKER:
            in_managed = False
            continue
        if stripped == LEGACY_BEGIN_MARKER:
            in_legacy = True
            continue
        if stripped == LEGACY_END_MARKER:
            in_legacy = False
            continue
        if stripped.startswith("#") or not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) == 2 and parts[0] == "include":
            inc_val = parts[1].strip()
            if in_managed:
                managed_include = inc_val
            elif in_legacy:
                legacy_include = inc_val
            if theme_inc_re.fullmatch(inc_val):
                last_theme_include = inc_val

    chosen = managed_include or last_theme_include or legacy_include
    theme_id: str | None = None
    if chosen:
        m = theme_inc_re.fullmatch(chosen)
        if m:
            theme_id = m.group(1)
    return {
        "include": chosen,
        "theme_id": theme_id,
        "managed_block": managed_include is not None,
    }


def _ensure_abs_posix_path(path: Path, label: str) -> str:
    abs_str = os.path.abspath(str(path))
    if not abs_str.startswith("/"):
        raise ThemeError(f"Expected absolute POSIX path for {label}: {abs_str!r}")
    return abs_str


def validate_with_kitty(conf_path: Path, require_kitty: bool = False) -> dict[str, Any]:
    kitty_bin = shutil.which("kitty")
    if not kitty_bin:
        if require_kitty:
            return {"status": "failed", "detail": "kitty binary not found in PATH"}
        return {"status": "skipped", "detail": "kitty binary not found in PATH"}

    abs_conf = _ensure_abs_posix_path(conf_path, "kitty config")
    try:
        proc = subprocess.run(
            [kitty_bin, "+runpy", KITTY_VALIDATE_SNIPPET, abs_conf],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=_minimal_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "failed", "detail": f"kitty parser invocation error: {exc}"}

    stderr = proc.stderr.strip()
    stdout = proc.stdout.strip()
    if proc.returncode != 0:
        return {
            "status": "failed",
            "returncode": proc.returncode,
            "detail": stderr or stdout or "kitty parser returned non-zero",
        }
    return {
        "status": "passed",
        "returncode": 0,
        "parsed_background": stdout.splitlines()[-1] if stdout else "",
        "warnings": stderr,
    }


def validate_with_fastfetch(ff_path: Path) -> dict[str, Any]:
    ff_bin = shutil.which("fastfetch")
    if not ff_bin:
        return {"status": "skipped", "detail": "fastfetch binary not found in PATH"}
    abs_ff = _ensure_abs_posix_path(ff_path, "fastfetch config")
    try:
        proc = subprocess.run(
            [ff_bin, "--config", abs_ff, "--logo", "none", "--pipe"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=_minimal_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "failed", "detail": f"fastfetch invocation error: {exc}"}

    stderr = proc.stderr.strip()
    if proc.returncode != 0:
        return {
            "status": "failed",
            "returncode": proc.returncode,
            "detail": stderr or proc.stdout.strip() or "fastfetch returned non-zero",
        }
    return {"status": "passed", "returncode": 0, "warnings": stderr}


def _has_control_chars(val: str) -> bool:
    return any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or (0x80 <= ord(ch) <= 0x9F)
        or unicodedata.category(ch) == "Cf" or (0xE0000 <= ord(ch) <= 0xE007F)
        or ch in ("\u0085", "\u2028", "\u2029")
        for ch in val
    )


def resolve_asset_file(
    raw_value: str,
    config_dir: Path,
    field_label: str,
    *,
    require_raster_ext: bool = True,
    allow_external: bool = False,
    max_bytes: int = MAX_IMAGE_BYTES,
) -> tuple[Path | None, list[str], list[str]]:
    """Validate an asset path (`background_image` or Fastfetch `logo.source`)."""
    errors: list[str] = []
    warnings: list[str] = []

    if _has_control_chars(raw_value):
        errors.append(f"{field_label} contains disallowed control or newline characters")
        return None, errors, warnings

    val = raw_value.strip()
    if not val or val.lower() == "none":
        return None, errors, warnings

    if val.startswith("~/"):
        candidate = Path.home() / val[2:]
    elif os.path.isabs(val):
        candidate = Path(val)
    else:
        candidate = config_dir / val

    themes_dir = config_dir / "themes"
    try:
        _reject_symlink(config_dir, "config directory")
        _reject_symlink(themes_dir, "themes directory")
        _reject_symlink_chain(config_dir, candidate, field_label)
        _reject_symlink_chain(themes_dir, candidate, field_label)
        _reject_symlink(candidate, field_label)
    except ThemeError as exc:
        errors.append(str(exc))
        return None, errors, warnings

    if not candidate.exists():
        errors.append(f"{field_label} file does not exist: {candidate}")
        return None, errors, warnings
    if not candidate.is_file():
        errors.append(f"{field_label} is not a regular file: {candidate}")
        return None, errors, warnings

    themes_real = os.path.realpath(themes_dir)
    cand_real = os.path.realpath(candidate)
    in_themes = False
    try:
        in_themes = os.path.commonpath([themes_real, cand_real]) == themes_real and cand_real != themes_real
    except ValueError:
        in_themes = False

    if not in_themes and not allow_external:
        errors.append(
            f"{field_label} escapes {themes_dir} (store paired assets in themes/ or pass --allow-external-image)"
        )
        return None, errors, warnings

    if require_raster_ext:
        ext = candidate.suffix.lower()
        if ext not in ALLOWED_IMAGE_EXTS:
            errors.append(
                f"Unsupported {field_label} extension {ext!r} (allowed: {sorted(ALLOWED_IMAGE_EXTS)})"
            )

    try:
        fd = os.open(str(candidate), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        errors.append(f"Failed to open {field_label}: {exc}")
        return None, errors, warnings
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            errors.append(f"{field_label} is not a regular file: {candidate}")
            return None, errors, warnings
        size = st.st_size
        if size > max_bytes:
            errors.append(f"{field_label} exceeds {max_bytes} byte limit ({size} bytes): {candidate}")
        elif require_raster_ext and size > WARN_IMAGE_BYTES:
            warnings.append(
                f"{field_label} is large ({size / (1024 * 1024):.1f} MiB); consider compressing below 4 MiB"
            )
        if require_raster_ext and not errors:
            ext = candidate.suffix.lower()
            head = os.read(fd, 16)
            if ext == ".png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
                errors.append(f"{field_label} does not have a valid PNG header: {candidate}")
            elif ext in (".jpg", ".jpeg") and not head.startswith(b"\xff\xd8\xff"):
                errors.append(f"{field_label} does not have a valid JPEG header: {candidate}")
            elif ext == ".webp" and not (len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
                errors.append(f"{field_label} does not have a valid WEBP header: {candidate}")
    finally:
        os.close(fd)

    return Path(cand_real), errors, warnings


def _scan_json_strings(obj: Any, context: str, errors: list[str]) -> None:
    """Recursively reject ANSI escapes, C0/C1 controls, Unicode Cf, Tag-block, and line/para separators."""
    if isinstance(obj, str):
        if (
            _ANSI_ESCAPE_RE.search(obj)
            or _CTRL_CHARS_RE.search(obj)
            or any(
                unicodedata.category(ch) == "Cf"
                or 0xE0000 <= ord(ch) <= 0xE007F
                or ch in ("\u0085", "\u2028", "\u2029")
                for ch in obj
            )
        ):
            errors.append(f"Disallowed ANSI/control/Unicode format character in {context}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_json_strings(item, f"{context}[{idx}]", errors)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                _scan_json_strings(k, f"{context}.<key>", errors)
            _scan_json_strings(v, f"{context}.{k}", errors)


def validate_fastfetch_parsed_object(
    parsed: Any, config_dir: Path, *, allow_external_logo: bool = False
) -> tuple[str | None, list[str], list[str]]:
    """Enforce passive Fastfetch logo & module allowlists before executing fastfetch."""
    errors: list[str] = []
    warnings: list[str] = []
    logo_source: str | None = None

    if not isinstance(parsed, dict):
        return None, ["Fastfetch config root must be a JSON object"], []

    _scan_json_strings(parsed, "fastfetch", errors)

    # Validate logo block
    logo = parsed.get("logo")
    if logo is not None:
        if isinstance(logo, str):
            if _has_control_chars(logo):
                errors.append("fastfetch logo contains disallowed control or newline characters")
            else:
                logo_source = logo.strip()
                if logo_source:
                    if "/" in logo_source or "\\" in logo_source or logo_source.startswith("~") or "." in logo_source:
                        _, str_errs, str_warns = resolve_asset_file(
                            logo_source,
                            config_dir,
                            "fastfetch logo",
                            require_raster_ext=False,
                            allow_external=allow_external_logo,
                        )
                        errors.extend(str_errs)
                        warnings.extend(str_warns)
                    elif not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", logo_source):
                        errors.append(f"Disallowed Fastfetch string logo '{logo_source}'")
        elif isinstance(logo, dict):
            raw_type = logo.get("type", "")
            if not isinstance(raw_type, str):
                errors.append(f"Disallowed Fastfetch logo.type {raw_type!r} (must be string)")
                ltype = ""
            else:
                ltype = raw_type.strip().lower()
            if ltype not in ALLOWED_FASTFETCH_LOGO_TYPES:
                errors.append(
                    f"Disallowed Fastfetch logo.type {ltype!r} (only passive/image/file types permitted)"
                )
            src = logo.get("source")
            if src is not None and not isinstance(src, str):
                errors.append("Fastfetch logo.source must be a string")
            elif isinstance(src, str) and src.strip():
                logo_source = src.strip()
                if ltype in RASTER_LOGO_TYPES:
                    _, img_errs, img_warns = resolve_asset_file(
                        logo_source,
                        config_dir,
                        "fastfetch logo.source",
                        require_raster_ext=True,
                        allow_external=allow_external_logo,
                    )
                    errors.extend(img_errs)
                    warnings.extend(img_warns)
                elif ltype in ASCII_LOGO_TYPES:
                    _, asc_errs, asc_warns = resolve_asset_file(
                        logo_source,
                        config_dir,
                        "fastfetch logo.source",
                        require_raster_ext=False,
                        allow_external=allow_external_logo,
                        max_bytes=MAX_ASCII_LOGO_BYTES,
                    )
                    errors.extend(asc_errs)
                    warnings.extend(asc_warns)
                elif ltype in ("", "auto"):
                    if "/" in logo_source or "\\" in logo_source or logo_source.startswith("~") or "." in logo_source:
                        _, auto_errs, auto_warns = resolve_asset_file(
                            logo_source,
                            config_dir,
                            "fastfetch logo.source",
                            require_raster_ext=False,
                            allow_external=allow_external_logo,
                        )
                        errors.extend(auto_errs)
                        warnings.extend(auto_warns)
                    elif not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", logo_source):
                        errors.append(f"Disallowed Fastfetch auto logo.source '{logo_source}'")
                elif ltype in ("small", "builtin", "none"):
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", logo_source):
                        errors.append(f"Disallowed Fastfetch {ltype} logo.source '{logo_source}'")
                else:
                    errors.append(f"Disallowed Fastfetch logo.source for type '{ltype}'")
        else:
            errors.append("Fastfetch 'logo' field must be an object or string")

    # Validate modules allowlist (bans `command`, `publicip`, `weather`, etc.)
    modules = parsed.get("modules")
    if modules is not None:
        if not isinstance(modules, list):
            errors.append("Fastfetch 'modules' field must be a list")
        else:
            for idx, item in enumerate(modules):
                if isinstance(item, str):
                    mtype = item.strip().lower()
                elif isinstance(item, dict):
                    raw_t = item.get("type")
                    if not isinstance(raw_t, str):
                        errors.append(f"Fastfetch modules[{idx}] missing string 'type'")
                        continue
                    mtype = raw_t.strip().lower()
                else:
                    errors.append(f"Fastfetch modules[{idx}] must be a string or object")
                    continue
                if mtype not in ALLOWED_FASTFETCH_MODULE_TYPES:
                    errors.append(
                        f"Disallowed Fastfetch module type {mtype!r} at modules[{idx}] (command/network modules prohibited)"
                    )

    return logo_source, errors, warnings


def audit_fastfetch_bundle(config_dir: Path, theme_id: str) -> dict[str, Any]:
    """Validate optional paired `<id>-fastfetch.jsonc` safely (allowlist BEFORE running fastfetch)."""
    ff_path = fastfetch_bundle_path_for(config_dir, theme_id)
    if not ff_path.exists():
        return {"present": False, "path": str(ff_path), "errors": [], "warnings": [], "text": None}

    try:
        ff_text = _read_text_nofollow(ff_path, "fastfetch bundle")
        parsed = parse_jsonc(ff_text)
    except ThemeError as exc:
        return {
            "present": True,
            "path": str(ff_path),
            "errors": [f"Fastfetch config error: {exc}"],
            "warnings": [],
            "text": None,
        }

    logo_source, errors, warnings = validate_fastfetch_parsed_object(parsed, config_dir)

    ff_exec: dict[str, Any] = {"status": "skipped", "detail": "blocked by static allowlist errors"}
    if not errors:
        # Validate via fastfetch on a clean temp copy of the exact in-memory text we just audited
        fd, tmp_ff = tempfile.mkstemp(prefix=".ff-check-", suffix=".jsonc", dir=str(ff_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(ff_text)
            ff_exec = validate_with_fastfetch(Path(tmp_ff))
        finally:
            try:
                os.unlink(tmp_ff)
            except OSError:
                pass
        if ff_exec["status"] == "failed":
            errors.append(f"Fastfetch parser failed: {ff_exec['detail']}")

    return {
        "present": True,
        "path": str(ff_path),
        "logo_source": logo_source,
        "fastfetch_parser": ff_exec,
        "errors": errors,
        "warnings": warnings,
        "text": ff_text,
    }


def _validate_theme_directives_allowlist(
    text: str,
) -> tuple[dict[str, str], list[str]]:
    """Parse theme text and enforce ALLOWED_THEME_DIRECTIVES before any Kitty invocation."""
    kv, entries, errors = parse_kitty_conf_directives(text)
    for lineno, key, _ in entries:
        if key not in ALLOWED_THEME_DIRECTIVES:
            errors.append(
                f"Line {lineno}: disallowed directive {key!r} in theme file (only palette/surface directives permitted)"
            )
    return kv, errors


def audit_theme_file(
    config_dir: Path,
    theme_id: str,
    require_kitty: bool = False,
) -> dict[str, Any]:
    path = theme_path_for(config_dir, theme_id)
    if not path.is_file():
        raise ThemeError(f"Theme file not found: {path}")

    text = _read_text_nofollow(path, "theme file")
    kv, errors = _validate_theme_directives_allowlist(text)
    warnings: list[str] = []
    contrasts: dict[str, float] = {}

    # 1. Required color keys & hex validity
    for key in REQUIRED_COLOR_KEYS:
        if key not in kv:
            errors.append(f"Missing required color directive: {key}")
        elif not HEX_COLOR_RE.fullmatch(kv[key]):
            errors.append(f"Invalid hex value for {key}: {kv[key]!r}")

    for key, keywords in OPTIONAL_COLOR_KEYWORDS.items():
        if key in kv:
            val = kv[key]
            if not HEX_COLOR_RE.fullmatch(val) and val.lower() not in keywords:
                errors.append(f"Invalid color value for {key}: {val!r}")

    # 2. WCAG 2.1 contrast checks
    bg = kv.get("background")
    fg = kv.get("foreground")
    if bg and fg and HEX_COLOR_RE.fullmatch(bg) and HEX_COLOR_RE.fullmatch(fg):
        ratio = contrast_ratio(fg, bg)
        contrasts["foreground_on_background"] = ratio
        if ratio < 4.5:
            errors.append(
                f"WCAG AA failure: foreground ({fg}) on background ({bg}) is {ratio}:1 (need >= 4.5:1)"
            )

        c8 = kv.get("color8")
        if c8 and HEX_COLOR_RE.fullmatch(c8):
            r8 = contrast_ratio(c8, bg)
            contrasts["color8_on_background"] = r8
            if r8 < 3.0:
                warnings.append(
                    f"Low comment contrast: color8 ({c8}) on background ({bg}) is {r8}:1 (recommend >= 3.0:1)"
                )

        url_c = kv.get("url_color")
        if url_c and HEX_COLOR_RE.fullmatch(url_c):
            ru = contrast_ratio(url_c, bg)
            contrasts["url_on_background"] = ru
            if ru < 3.0:
                warnings.append(
                    f"Low URL contrast: url_color ({url_c}) on background ({bg}) is {ru}:1 (recommend >= 3.0:1)"
                )

        for idx in (*range(1, 7), *range(9, 15)):
            ckey = f"color{idx}"
            cval = kv.get(ckey)
            if cval and HEX_COLOR_RE.fullmatch(cval):
                rc = contrast_ratio(cval, bg)
                contrasts[f"{ckey}_on_background"] = rc
                if rc < 3.0:
                    warnings.append(
                        f"Low ANSI contrast: {ckey} ({cval}) on background ({bg}) is {rc}:1 (recommend >= 3.0:1)"
                    )

    sel_fg = kv.get("selection_foreground")
    sel_bg = kv.get("selection_background")
    if sel_fg and sel_bg and HEX_COLOR_RE.fullmatch(sel_fg) and HEX_COLOR_RE.fullmatch(sel_bg):
        rs = contrast_ratio(sel_fg, sel_bg)
        contrasts["selection"] = rs
        if rs < 4.5:
            errors.append(
                f"WCAG AA failure: selection_foreground ({sel_fg}) on selection_background ({sel_bg}) is {rs}:1 (need >= 4.5:1)"
            )

    at_fg = kv.get("active_tab_foreground")
    at_bg = kv.get("active_tab_background")
    if at_fg and at_bg and HEX_COLOR_RE.fullmatch(at_fg) and HEX_COLOR_RE.fullmatch(at_bg):
        rat = contrast_ratio(at_fg, at_bg)
        contrasts["active_tab"] = rat
        if rat < 4.5:
            errors.append(
                f"WCAG AA failure: active_tab_foreground ({at_fg}) on active_tab_background ({at_bg}) is {rat}:1 (need >= 4.5:1)"
            )

    it_fg = kv.get("inactive_tab_foreground")
    it_bg = kv.get("inactive_tab_background")
    if it_fg and it_bg and HEX_COLOR_RE.fullmatch(it_fg) and HEX_COLOR_RE.fullmatch(it_bg):
        rit = contrast_ratio(it_fg, it_bg)
        contrasts["inactive_tab"] = rit
        if rit < 3.0:
            warnings.append(
                f"Low inactive tab contrast: {it_fg} on {it_bg} is {rit}:1 (recommend >= 3.0:1)"
            )

    # 3. Surface directives
    if "background_image" not in kv:
        warnings.append(
            "Self-contained bundle recommendation: declare `background_image none` (or image path) explicitly so switching clears prior wallpapers"
        )
    else:
        _, wp_errors, wp_warnings = resolve_asset_file(
            kv["background_image"], config_dir, "background_image", require_raster_ext=True
        )
        errors.extend(wp_errors)
        warnings.extend(wp_warnings)

    if "background_image_layout" in kv and kv["background_image_layout"] not in ALLOWED_LAYOUTS:
        errors.append(
            f"Invalid background_image_layout {kv['background_image_layout']!r} (allowed: {sorted(ALLOWED_LAYOUTS)})"
        )

    for num_key, lo, hi in (
        ("background_tint", 0.0, 1.0),
        ("background_opacity", OPACITY_MIN, OPACITY_MAX),
    ):
        if num_key in kv:
            try:
                fval = float(kv[num_key])
                if not (lo <= fval <= hi):
                    errors.append(f"{num_key} out of range [{lo}, {hi}]: {fval}")
            except ValueError:
                errors.append(f"Invalid float for {num_key}: {kv[num_key]!r}")

    if "background_blur" in kv:
        try:
            bval = int(kv["background_blur"])
            if not (BLUR_MIN <= bval <= BLUR_MAX):
                errors.append(f"background_blur out of range [{BLUR_MIN}, {BLUR_MAX}]: {bval}")
        except ValueError:
            errors.append(f"Invalid integer for background_blur: {kv['background_blur']!r}")

    # 4. Kitty parser validation — ONLY after directive allowlist passes (prevents geninclude RCE)
    kitty_check: dict[str, Any] = {
        "status": "skipped",
        "detail": "blocked by static allowlist/validation errors",
    }
    if not errors:
        fd, tmp_theme = tempfile.mkstemp(prefix=".theme-check-", suffix=".conf", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            kitty_check = validate_with_kitty(Path(tmp_theme), require_kitty=require_kitty)
        finally:
            try:
                os.unlink(tmp_theme)
            except OSError:
                pass
        if kitty_check["status"] == "failed":
            errors.append(f"Kitty parser failed: {kitty_check['detail']}")

    # 5. Optional paired Fastfetch bundle audit
    ff_audit = audit_fastfetch_bundle(config_dir, theme_id)
    errors.extend(ff_audit["errors"])
    warnings.extend(ff_audit["warnings"])
    ff_public = {k: v for k, v in ff_audit.items() if k != "text"}

    return {
        "theme_id": theme_id,
        "path": str(path),
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "contrasts": contrasts,
        "surface": {
            "background_image": kv.get("background_image"),
            "background_image_layout": kv.get("background_image_layout"),
            "background_tint": kv.get("background_tint"),
            "background_opacity": kv.get("background_opacity"),
            "background_blur": kv.get("background_blur"),
        },
        "kitty_parser": kitty_check,
        "fastfetch": ff_public,
        "_fastfetch_text": ff_audit.get("text"),
        "_theme_text": text,
    }


def _existing_file_mode(target: Path, default_mode: int = 0o600) -> int:
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return default_mode
    if stat.S_ISLNK(st.st_mode):
        raise ThemeError(f"Refusing symlink for target file: {target}")
    return stat.S_IMODE(st.st_mode)


def write_exclusive_backup(target: Path, content: str) -> Path:
    """Create a timestamped backup exclusively via O_CREAT|O_EXCL|O_NOFOLLOW with mode 0o600."""
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)

    candidates = [target.parent / f"{target.name}.bak-{stamp}"] + [
        target.parent / f"{target.name}.bak-{stamp}-{idx}" for idx in range(1, 100)
    ]
    for cand in candidates:
        if os.path.lexists(cand):
            continue
        try:
            fd = os.open(str(cand), flags, 0o600)
        except FileExistsError:
            continue
        except OSError as exc:
            raise ThemeError(f"Failed to create backup {cand}: {exc}") from exc
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            try:
                if cand.exists() and not _is_reparse_or_symlink(cand):
                    os.unlink(cand)
            except OSError:
                pass
            raise
        return cand
    raise ThemeError("Could not allocate unique backup filename")


def atomic_write_text(target: Path, content: str, default_mode: int = 0o600) -> None:
    """Atomically write UTF-8 text while refusing symlinks and preserving existing file mode."""
    mode = _existing_file_mode(target, default_mode=default_mode)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(parent))
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def rewrite_kitty_conf_include(text: str, theme_id: str) -> str:
    """Linear O(N) rewrite of managed/legacy/standalone theme includes (CRLF-safe)."""
    validate_theme_id(theme_id)
    eol = "\r\n" if "\r\n" in text else "\n"
    block_lines = [
        BEGIN_MARKER + eol,
        f"include themes/{theme_id}.conf" + eol,
        END_MARKER + eol,
    ]
    standalone_re = re.compile(r"^\s*include\s+themes/[a-z0-9][a-z0-9_-]{0,63}\.conf\s*$")

    raw_lines = text.splitlines(keepends=True)
    out: list[str] = []
    placed = False
    i = 0
    n = len(raw_lines)
    missing_ends: set[str] = set()
    while i < n:
        stripped = raw_lines[i].strip()
        if stripped in (BEGIN_MARKER, LEGACY_BEGIN_MARKER):
            end_marker = END_MARKER if stripped == BEGIN_MARKER else LEGACY_END_MARKER
            if end_marker not in missing_ends:
                j = i + 1
                while j < n and raw_lines[j].strip() != end_marker:
                    j += 1
                if j < n:
                    if not placed:
                        out.extend(block_lines)
                        placed = True
                    i = j + 1
                    continue
                missing_ends.add(end_marker)
        if standalone_re.fullmatch(stripped):
            if not placed:
                out.extend(block_lines)
                placed = True
            i += 1
            continue
        out.append(raw_lines[i])
        i += 1

    if not placed:
        # Append at end so Kitty's last-directive-wins rule guarantees the theme takes effect
        if out and not out[-1].endswith(("\n", "\r\n")):
            out[-1] = out[-1] + eol
        if out and out[-1].strip() != "":
            out.append(eol)
        out.extend(block_lines)

    return "".join(out)


def reload_kitty_instances() -> dict[str, Any]:
    if not hasattr(os, "getuid"):
        return {"reloaded": False, "detail": "os.getuid unavailable on this platform"}
    pkill_bin = shutil.which("pkill")
    if not pkill_bin:
        return {"reloaded": False, "detail": "pkill not found; press Ctrl+Shift+F5 in Kitty"}
    uid = str(os.getuid())
    try:
        proc = subprocess.run(
            [pkill_bin, "-USR1", "-u", uid, "-x", "kitty"],
            capture_output=True,
            text=True,
            env=_minimal_subprocess_env(),
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"reloaded": False, "detail": f"pkill invocation failed: {exc}"}
    if proc.returncode == 0:
        return {"reloaded": True, "detail": "Sent SIGUSR1 to running Kitty windows"}
    if proc.returncode == 1:
        return {"reloaded": False, "detail": "No running Kitty process found for current user"}
    return {"reloaded": False, "detail": proc.stderr.strip() or f"pkill exit {proc.returncode}"}


def _backup_sort_key(path: Path, pattern: re.Pattern[str]) -> tuple[int, str, str, int, int, str]:
    m = pattern.fullmatch(path.name)
    if m:
        sm = BACKUP_STAMP_RE.fullmatch(m.group(1))
        if sm:
            return (1, sm.group(1), sm.group(2), int(sm.group(3) or "0"), path.stat().st_mtime_ns, path.name)
    return (0, "", "", 0, path.stat().st_mtime_ns, path.name)


def cmd_list(args: argparse.Namespace) -> dict[str, Any]:
    config_dir = resolve_config_dir(args.config_dir)
    themes_dir = config_dir / "themes"
    _reject_symlink(themes_dir, "themes directory")

    kitty_conf = resolve_confined_file(config_dir, config_dir / "kitty.conf", "kitty.conf")
    active: dict[str, Any] = {"include": None, "theme_id": None, "managed_block": False}
    if kitty_conf.exists():
        active = find_active_theme(_read_text_nofollow(kitty_conf, "kitty.conf"))

    themes: list[dict[str, Any]] = []
    if themes_dir.is_dir():
        for entry in sorted(themes_dir.iterdir()):
            if _is_reparse_or_symlink(entry) or not entry.is_file() or entry.suffix != ".conf":
                continue
            tid = entry.stem
            if not THEME_ID_RE.fullmatch(tid):
                continue
            kv = parse_kitty_conf_kv(_read_text_nofollow(entry, f"theme {tid}"))
            ff_bundle = themes_dir / f"{tid}-fastfetch.jsonc"
            has_ff = ff_bundle.is_file() and not _is_reparse_or_symlink(ff_bundle)
            themes.append(
                {
                    "id": tid,
                    "active": tid == active["theme_id"],
                    "path": str(entry),
                    "background": kv.get("background"),
                    "foreground": kv.get("foreground"),
                    "background_image": kv.get("background_image"),
                    "background_opacity": kv.get("background_opacity"),
                    "background_blur": kv.get("background_blur"),
                    "has_fastfetch": has_ff,
                }
            )

    return {
        "config_dir": str(config_dir),
        "active_theme": active["theme_id"],
        "active_include": active["include"],
        "managed_block": active["managed_block"],
        "themes": themes,
    }


def cmd_current(args: argparse.Namespace) -> dict[str, Any]:
    config_dir = resolve_config_dir(args.config_dir)
    ff_dir = resolve_fastfetch_dir(args.fastfetch_dir)
    kitty_conf = resolve_confined_file(config_dir, config_dir / "kitty.conf", "kitty.conf")
    if not kitty_conf.is_file():
        raise ThemeError(f"kitty.conf not found at {kitty_conf}")

    text = _read_text_nofollow(kitty_conf, "kitty.conf")
    active = find_active_theme(text)
    kv = parse_kitty_conf_kv(text)
    theme_kv: dict[str, str] = {}
    paired_ff: Path | None = None
    if active["theme_id"]:
        tpath = theme_path_for(config_dir, active["theme_id"])
        if tpath.is_file():
            theme_kv = parse_kitty_conf_kv(_read_text_nofollow(tpath, "active theme"))
        ff_cand = fastfetch_bundle_path_for(config_dir, active["theme_id"])
        if ff_cand.is_file():
            paired_ff = ff_cand

    ff_live = resolve_confined_file(ff_dir, ff_dir / "config.jsonc", "fastfetch config.jsonc")
    ff_synced = False
    if paired_ff and ff_live.is_file():
        ff_synced = _read_text_nofollow(ff_live, "fastfetch config.jsonc") == _read_text_nofollow(
            paired_ff, "paired fastfetch bundle"
        )

    effective = {**kv, **theme_kv}
    return {
        "config_dir": str(config_dir),
        "kitty_conf": str(kitty_conf),
        "active_theme": active["theme_id"],
        "active_include": active["include"],
        "managed_block": active["managed_block"],
        "fastfetch": {
            "live_config": str(ff_live),
            "paired_bundle": str(paired_ff) if paired_ff else None,
            "synced_with_theme": ff_synced,
        },
        "effective_surface": {
            "background": effective.get("background"),
            "foreground": effective.get("foreground"),
            "background_image": effective.get("background_image"),
            "background_image_layout": effective.get("background_image_layout"),
            "background_tint": effective.get("background_tint"),
            "background_opacity": effective.get("background_opacity"),
            "background_blur": effective.get("background_blur"),
            "tab_bar_style": effective.get("tab_bar_style"),
            "enabled_layouts": effective.get("enabled_layouts"),
        },
    }


def cmd_check(args: argparse.Namespace) -> dict[str, Any]:
    config_dir = resolve_config_dir(args.config_dir)
    res = audit_theme_file(config_dir, args.theme_id, require_kitty=args.require_kitty)
    res.pop("_fastfetch_text", None)
    res.pop("_theme_text", None)
    return res


_UNSAFE_KITTY_DIRECTIVES = frozenset({"geninclude", "include", "globinclude", "envinclude"})


def _kitty_conf_has_unsafe_directives(
    text: str, *, allow_managed_theme_include: str | None = None
) -> bool:
    """Return True if kitty.conf has parse errors, line continuations, or unmanaged include/geninclude directives."""
    _kv, entries, parse_errs = parse_kitty_conf_directives(text)
    if parse_errs:
        return True
    for _lineno, key, val in entries:
        lk = key.lower()
        if (
            lk == "include"
            and allow_managed_theme_include is not None
            and val.strip() == allow_managed_theme_include
        ):
            continue
        if lk in _UNSAFE_KITTY_DIRECTIVES:
            return True
    return False


def cmd_apply(args: argparse.Namespace) -> dict[str, Any]:
    config_dir = resolve_config_dir(args.config_dir)
    ff_dir = resolve_fastfetch_dir(args.fastfetch_dir)
    theme_id = validate_theme_id(args.theme_id)
    audit = audit_theme_file(config_dir, theme_id, require_kitty=args.require_kitty)
    if not audit["passed"]:
        raise ThemeError(
            f"Refusing to apply theme {theme_id!r} with check errors: {'; '.join(audit['errors'])}"
        )

    kitty_conf = resolve_confined_file(config_dir, config_dir / "kitty.conf", "kitty.conf")
    existing = _read_text_nofollow(kitty_conf, "kitty.conf") if kitty_conf.is_file() else ""
    updated = rewrite_kitty_conf_include(existing, theme_id)

    if _kitty_conf_has_unsafe_directives(
        updated, allow_managed_theme_include=f"themes/{theme_id}.conf"
    ):
        stage_validation = {
            "status": "skipped",
            "detail": (
                "skipped Kitty parser validation: kitty.conf contains unmanaged "
                "include/geninclude or continuation directives"
            ),
        }
    elif shutil.which("kitty"):
        with tempfile.TemporaryDirectory(prefix="kitty-stage-") as stage_tmp:
            stage_dir = Path(stage_tmp)
            stage_themes = stage_dir / "themes"
            stage_themes.mkdir(parents=True, exist_ok=True)
            staged_theme_text = audit.get("_theme_text")
            if staged_theme_text is None:
                theme_file = resolve_confined_file(
                    config_dir / "themes", config_dir / "themes" / f"{theme_id}.conf", "theme file"
                )
                staged_theme_text = _read_text_nofollow(theme_file, "theme file")
            atomic_write_text(stage_themes / f"{theme_id}.conf", staged_theme_text, default_mode=0o600)
            staged_conf = stage_dir / "kitty.conf"
            atomic_write_text(staged_conf, updated, default_mode=0o600)
            stage_validation = validate_with_kitty(staged_conf, require_kitty=args.require_kitty)
        if stage_validation["status"] == "failed":
            raise ThemeError(f"Staged kitty.conf failed validation: {stage_validation['detail']}")
    else:
        if args.require_kitty:
            raise ThemeError("kitty binary not found in PATH")
        stage_validation = {"status": "skipped", "detail": "kitty binary not found in PATH"}

    ff_bundle_text: str | None = audit.get("_fastfetch_text")
    ff_bundle_path = fastfetch_bundle_path_for(config_dir, theme_id)
    sync_ff = (not args.no_fastfetch) and (ff_bundle_text is not None)
    ff_live = (
        resolve_confined_file(ff_dir, ff_dir / "config.jsonc", "fastfetch config.jsonc")
        if sync_ff
        else None
    )

    if args.dry_run:
        return {
            "action": "apply",
            "dry_run": True,
            "theme_id": theme_id,
            "kitty_conf": str(kitty_conf),
            "changed": existing != updated,
            "fastfetch_sync": {
                "enabled": sync_ff,
                "source": str(ff_bundle_path) if sync_ff else None,
                "target": str(ff_live) if ff_live else None,
            },
            "stage_validation": stage_validation,
            "audit_warnings": audit["warnings"],
        }

    backup_path: Path | None = None
    if kitty_conf.is_file():
        backup_path = write_exclusive_backup(kitty_conf, existing)
    atomic_write_text(kitty_conf, updated)

    ff_result: dict[str, Any] = {"synced": False, "detail": "no paired fastfetch bundle"}
    if sync_ff and ff_live is not None and ff_bundle_text is not None:
        ff_dir.mkdir(parents=True, exist_ok=True)
        ff_backup: Path | None = None
        if ff_live.is_file():
            existing_ff = _read_text_nofollow(ff_live, "fastfetch config.jsonc")
            ff_backup = write_exclusive_backup(ff_live, existing_ff)
        # Write the exact in-memory validated bundle text (no TOCTOU re-read)
        atomic_write_text(ff_live, ff_bundle_text)
        ff_result = {
            "synced": True,
            "source": str(ff_bundle_path),
            "target": str(ff_live),
            "backup": str(ff_backup) if ff_backup else None,
        }
    elif args.no_fastfetch:
        ff_result = {"synced": False, "detail": "skipped via --no-fastfetch"}

    reload_res = reload_kitty_instances() if args.reload else {"reloaded": False, "detail": "not requested"}
    return {
        "action": "apply",
        "dry_run": False,
        "theme_id": theme_id,
        "kitty_conf": str(kitty_conf),
        "backup": str(backup_path) if backup_path else None,
        "fastfetch_sync": ff_result,
        "stage_validation": stage_validation,
        "reload": reload_res,
        "audit_warnings": audit["warnings"],
    }


def _update_or_append_directive(text: str, key: str, value: str) -> str:
    """Update the final occurrence of `key` (respecting last-value-wins & CRLF), or append."""
    eol = "\r\n" if "\r\n" in text else "\n"
    raw_lines = text.splitlines(keepends=True)
    pat = re.compile(rf"^(\s*{re.escape(key)}\s+)[^\r\n]*")
    last_idx = -1
    for idx, line in enumerate(raw_lines):
        if pat.match(line):
            last_idx = idx
    if last_idx >= 0:
        line = raw_lines[last_idx]
        line_eol = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
        m = pat.match(line)
        assert m is not None
        raw_lines[last_idx] = f"{m.group(1)}{value}{line_eol}"
        return "".join(raw_lines)
    if raw_lines and not raw_lines[-1].endswith(("\n", "\r\n")):
        raw_lines[-1] = raw_lines[-1] + eol
    raw_lines.append(f"{key} {value}{eol}")
    return "".join(raw_lines)


def cmd_tune(args: argparse.Namespace) -> dict[str, Any]:
    config_dir = resolve_config_dir(args.config_dir)
    theme_id = validate_theme_id(args.theme_id)
    tpath = theme_path_for(config_dir, theme_id)
    if not tpath.is_file():
        raise ThemeError(f"Theme file not found: {tpath}")

    updates: dict[str, str] = {}
    if args.tint is not None:
        if not (0.0 <= args.tint <= 1.0):
            raise ThemeError(f"--tint must be between 0.0 and 1.0 (got {args.tint})")
        updates["background_tint"] = f"{args.tint:.2f}"
    if args.opacity is not None:
        if not (OPACITY_MIN <= args.opacity <= OPACITY_MAX):
            raise ThemeError(f"--opacity must be between {OPACITY_MIN} and {OPACITY_MAX} (got {args.opacity})")
        updates["background_opacity"] = f"{args.opacity:.2f}"
    if args.blur is not None:
        if not (BLUR_MIN <= args.blur <= BLUR_MAX):
            raise ThemeError(f"--blur must be between {BLUR_MIN} and {BLUR_MAX} (got {args.blur})")
        updates["background_blur"] = str(args.blur)
    if args.layout is not None:
        if args.layout not in ALLOWED_LAYOUTS:
            raise ThemeError(f"--layout must be one of {sorted(ALLOWED_LAYOUTS)}")
        updates["background_image_layout"] = args.layout
    if args.image is not None:
        if _has_control_chars(args.image):
            raise ThemeError("--image contains disallowed control or newline characters")
        cleaned_image = args.image.strip()
        if cleaned_image.lower() == "none":
            updates["background_image"] = "none"
        else:
            _, img_errors, _ = resolve_asset_file(
                cleaned_image,
                config_dir,
                "background_image",
                require_raster_ext=True,
                allow_external=args.allow_external_image,
            )
            if img_errors:
                raise ThemeError("; ".join(img_errors))
            updates["background_image"] = cleaned_image

    if not updates:
        raise ThemeError("Specify at least one setting to tune (--tint, --opacity, --blur, --layout, --image)")

    existing = _read_text_nofollow(tpath, "theme file")
    updated = existing
    for k, v in updates.items():
        updated = _update_or_append_directive(updated, k, v)

    # Enforce strict directive allowlist BEFORE calling Kitty parser
    _, allow_errors = _validate_theme_directives_allowlist(updated)
    if allow_errors:
        raise ThemeError(f"Refusing to tune theme with disallowed directives: {'; '.join(allow_errors)}")

    if shutil.which("kitty"):
        fd, tmp_stage = tempfile.mkstemp(prefix=".theme-stage-", suffix=".conf", dir=str(tpath.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(updated)
            stage_validation = validate_with_kitty(Path(tmp_stage), require_kitty=args.require_kitty)
        finally:
            try:
                os.unlink(tmp_stage)
            except OSError:
                pass
        if stage_validation["status"] == "failed":
            raise ThemeError(f"Tuned theme failed validation: {stage_validation['detail']}")
    else:
        if args.require_kitty:
            raise ThemeError("kitty binary not found in PATH")
        stage_validation = {"status": "skipped", "detail": "kitty binary not found in PATH"}

    if args.dry_run:
        return {
            "action": "tune",
            "dry_run": True,
            "theme_id": theme_id,
            "path": str(tpath),
            "updates": updates,
            "stage_validation": stage_validation,
        }

    backup_path = write_exclusive_backup(tpath, existing)
    atomic_write_text(tpath, updated)
    reload_res = reload_kitty_instances() if args.reload else {"reloaded": False, "detail": "not requested"}
    return {
        "action": "tune",
        "dry_run": False,
        "theme_id": theme_id,
        "path": str(tpath),
        "backup": str(backup_path),
        "updates": updates,
        "stage_validation": stage_validation,
        "reload": reload_res,
    }


def cmd_revert(args: argparse.Namespace) -> dict[str, Any]:
    config_dir = resolve_config_dir(args.config_dir)
    if not config_dir.is_dir():
        raise ThemeError(f"Kitty config directory not found: {config_dir}")
    kitty_conf = resolve_confined_file(config_dir, config_dir / "kitty.conf", "kitty.conf")

    if args.backup:
        if not BACKUP_NAME_RE.fullmatch(args.backup):
            raise ThemeError(
                f"Invalid backup filename {args.backup!r}. Must be a basename matching kitty.conf.bak-*"
            )
        chosen = resolve_confined_file(config_dir, config_dir / args.backup, "backup file")
        if not chosen.is_file():
            raise ThemeError(f"Backup not found: {chosen}")
    else:
        candidates = [
            p
            for p in config_dir.iterdir()
            if not _is_reparse_or_symlink(p) and p.is_file() and BACKUP_NAME_RE.fullmatch(p.name)
        ]
        if not candidates:
            raise ThemeError(f"No kitty.conf.bak-* backups found in {config_dir}")
        chosen = max(candidates, key=lambda p: _backup_sort_key(p, BACKUP_NAME_RE))

    backup_text = _read_text_nofollow(chosen, "kitty backup")
    if _kitty_conf_has_unsafe_directives(backup_text):
        stage_validation = {
            "status": "skipped",
            "detail": (
                "skipped Kitty parser validation: backup contains include/geninclude "
                "or continuation directives"
            ),
        }
    elif shutil.which("kitty"):
        fd_k, tmp_k_rev = tempfile.mkstemp(prefix=".kitty-rev-", suffix=".conf", dir=str(config_dir))
        try:
            with os.fdopen(fd_k, "w", encoding="utf-8") as fh:
                fh.write(backup_text)
            stage_validation = validate_with_kitty(Path(tmp_k_rev), require_kitty=args.require_kitty)
        finally:
            try:
                os.unlink(tmp_k_rev)
            except OSError:
                pass
    else:
        if args.require_kitty:
            raise ThemeError("kitty binary not found in PATH")
        stage_validation = {"status": "skipped", "detail": "kitty binary not found in PATH"}
    if stage_validation["status"] == "failed":
        raise ThemeError(f"Backup failed Kitty parser validation: {stage_validation['detail']}")

    ff_revert_plan: dict[str, Any] = {"enabled": False}
    ff_backup_text: str | None = None
    ff_live: Path | None = None
    if args.revert_fastfetch:
        ff_dir = resolve_fastfetch_dir(args.fastfetch_dir)
        ff_live = resolve_confined_file(ff_dir, ff_dir / "config.jsonc", "fastfetch config.jsonc")
        ff_candidates = (
            [
                p
                for p in ff_dir.iterdir()
                if not _is_reparse_or_symlink(p) and p.is_file() and FF_BACKUP_NAME_RE.fullmatch(p.name)
            ]
            if ff_dir.is_dir()
            else []
        )
        if not ff_candidates:
            raise ThemeError(f"No config.jsonc.bak-* backups found in {ff_dir}")
        ff_chosen = max(ff_candidates, key=lambda p: _backup_sort_key(p, FF_BACKUP_NAME_RE))
        ff_backup_text = _read_text_nofollow(ff_chosen, "fastfetch backup")
        ff_parsed = parse_jsonc(ff_backup_text)
        _, ff_errs, _ = validate_fastfetch_parsed_object(
            ff_parsed, config_dir, allow_external_logo=False
        )
        if ff_errs:
            raise ThemeError(f"Fastfetch backup failed safety check: {'; '.join(ff_errs)}")
        fd_ff, tmp_ff_rev = tempfile.mkstemp(prefix=".ff-rev-", suffix=".jsonc", dir=str(ff_dir))
        try:
            with os.fdopen(fd_ff, "w", encoding="utf-8") as fh:
                fh.write(ff_backup_text)
            ff_val = validate_with_fastfetch(Path(tmp_ff_rev))
        finally:
            try:
                os.unlink(tmp_ff_rev)
            except OSError:
                pass
        if ff_val["status"] == "failed":
            raise ThemeError(f"Fastfetch backup failed validation: {ff_val['detail']}")
        ff_revert_plan = {
            "enabled": True,
            "from_backup": str(ff_chosen),
            "to_config": str(ff_live),
            "validation": ff_val,
        }

    if args.dry_run:
        return {
            "action": "revert",
            "dry_run": True,
            "from_backup": str(chosen),
            "to_kitty_conf": str(kitty_conf),
            "fastfetch_revert": ff_revert_plan,
            "stage_validation": stage_validation,
        }

    pre_revert_backup: Path | None = None
    if kitty_conf.is_file():
        pre_revert_backup = write_exclusive_backup(
            kitty_conf, _read_text_nofollow(kitty_conf, "kitty.conf")
        )
    atomic_write_text(kitty_conf, backup_text)

    if ff_backup_text is not None and ff_live is not None:
        pre_ff_backup: Path | None = None
        if ff_live.is_file():
            pre_ff_backup = write_exclusive_backup(
                ff_live, _read_text_nofollow(ff_live, "fastfetch config.jsonc")
            )
        atomic_write_text(ff_live, ff_backup_text)
        ff_revert_plan["pre_revert_backup"] = str(pre_ff_backup) if pre_ff_backup else None

    reload_res = reload_kitty_instances() if args.reload else {"reloaded": False, "detail": "not requested"}
    return {
        "action": "revert",
        "dry_run": False,
        "from_backup": str(chosen),
        "to_kitty_conf": str(kitty_conf),
        "pre_revert_backup": str(pre_revert_backup) if pre_revert_backup else None,
        "fastfetch_revert": ff_revert_plan,
        "stage_validation": stage_validation,
        "reload": reload_res,
    }


def _print_human(command: str, data: dict[str, Any]) -> None:
    s = _sanitize_display
    if command == "list":
        print(f"Kitty config: {s(data['config_dir'])}")
        print(f"Active theme: {s(data['active_theme'] or '(none)')} (include: {s(data['active_include'] or 'none')})")
        if not data["themes"]:
            print("No themes found in themes/.")
            return
        for t in data["themes"]:
            mark = "*" if t["active"] else " "
            img = s(t["background_image"] or "none")
            ff = "yes" if t["has_fastfetch"] else "no"
            print(
                f" {mark} {s(t['id']):<20} bg={s(t['background'] or '?')}  opacity={s(t['background_opacity'] or '-')}  blur={s(t['background_blur'] or '-')}  fastfetch={ff:<3}  image={img}"
            )
    elif command == "current":
        print(f"Active theme: {s(data['active_theme'] or '(unmanaged)')}")
        print(f"Include:      {s(data['active_include'] or '(none)')}")
        ff = data["fastfetch"]
        print(
            f"Fastfetch:    synced={ff['synced_with_theme']} (bundle: {s(ff['paired_bundle'] or 'none')})"
        )
        for k, v in data["effective_surface"].items():
            print(f"  {s(k)}: {s(v)}")
    elif command == "check":
        verdict = "PASS" if data["passed"] else "FAIL"
        print(f"[{verdict}] {s(data['theme_id'])} ({s(data['path'])})")
        for k, v in data["contrasts"].items():
            if k in (
                "foreground_on_background",
                "selection",
                "active_tab",
                "inactive_tab",
                "color8_on_background",
                "url_on_background",
            ):
                print(f"  contrast {s(k)}: {v}:1")
        print(f"  kitty parser: {s(data['kitty_parser']['status'])}")
        ff = data["fastfetch"]
        if ff["present"]:
            print(
                f"  fastfetch:    {s(ff.get('fastfetch_parser', {}).get('status', 'checked'))} (logo: {s(ff.get('logo_source') or 'default')})"
            )
        else:
            print("  fastfetch:    not paired")
        for w in data["warnings"]:
            print(f"  WARN: {s(w)}")
        for e in data["errors"]:
            print(f"  ERROR: {s(e)}")
    else:
        print(json.dumps(_sanitize_json_value(data), indent=2, ensure_ascii=True))


def _add_global_flags(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    d_str: Any = argparse.SUPPRESS if suppress else None
    d_bool: Any = argparse.SUPPRESS if suppress else False
    parser.add_argument("--config-dir", default=d_str, help="Override Kitty config directory (default: ~/.config/kitty)")
    parser.add_argument("--fastfetch-dir", default=d_str, help="Override Fastfetch config directory (default: ~/.config/fastfetch)")
    parser.add_argument("--json", action="store_true", default=d_bool, help="Emit machine-readable JSON output")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Manage self-contained Kitty + Fastfetch terminal themes.",
    )
    _add_global_flags(p, suppress=False)
    sub = p.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List installed themes in themes/")
    p_cur = sub.add_parser("current", help="Show active theme, surface settings, and Fastfetch status")

    p_check = sub.add_parser("check", help="Validate theme colors, WCAG AA contrast, Kitty syntax, and Fastfetch bundle")
    p_check.add_argument("theme_id", help="Theme slug (e.g. midnight-slate)")
    p_check.add_argument("--require-kitty", action="store_true", help="Fail if kitty binary is unavailable")

    p_apply = sub.add_parser("apply", help="Switch active theme in kitty.conf and sync paired Fastfetch config")
    p_apply.add_argument("theme_id", help="Theme slug to activate")
    p_apply.add_argument("--no-fastfetch", action="store_true", help="Skip syncing paired Fastfetch config")
    p_apply.add_argument("--dry-run", action="store_true", help="Validate and preview without modifying files")
    p_apply.add_argument("--reload", action="store_true", help="Send SIGUSR1 to current user's Kitty windows")
    p_apply.add_argument("--require-kitty", action="store_true", help="Fail if kitty binary is unavailable")

    p_tune = sub.add_parser("tune", help="Adjust surface settings on a theme file")
    p_tune.add_argument("theme_id", help="Theme slug to tune")
    p_tune.add_argument("--tint", type=float, help="background_tint (0.0–1.0)")
    p_tune.add_argument("--opacity", type=float, help="background_opacity (0.1–1.0)")
    p_tune.add_argument("--blur", type=int, help="background_blur (0–64)")
    p_tune.add_argument("--layout", help="background_image_layout (cscaled|scaled|centered|clamped|tiled|mirror-tiled)")
    p_tune.add_argument("--image", help="background_image path or 'none'")
    p_tune.add_argument("--allow-external-image", action="store_true", help="Allow image outside themes/")
    p_tune.add_argument("--dry-run", action="store_true", help="Validate and preview without modifying files")
    p_tune.add_argument("--reload", action="store_true", help="Send SIGUSR1 to current user's Kitty windows")
    p_tune.add_argument("--require-kitty", action="store_true", help="Fail if kitty binary is unavailable")

    p_rev = sub.add_parser("revert", help="Restore a kitty.conf.bak-* backup (and optionally Fastfetch backup)")
    p_rev.add_argument("--backup", help="Specific Kitty backup basename (default: newest)")
    p_rev.add_argument("--revert-fastfetch", action="store_true", help="Also restore newest Fastfetch config.jsonc.bak-*")
    p_rev.add_argument("--dry-run", action="store_true", help="Preview restore without modifying files")
    p_rev.add_argument("--reload", action="store_true", help="Send SIGUSR1 to current user's Kitty windows")
    p_rev.add_argument("--require-kitty", action="store_true", help="Fail if kitty binary is unavailable")

    for sp in (p_list, p_cur, p_check, p_apply, p_tune, p_rev):
        _add_global_flags(sp, suppress=True)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "list": cmd_list,
        "current": cmd_current,
        "check": cmd_check,
        "apply": cmd_apply,
        "tune": cmd_tune,
        "revert": cmd_revert,
    }
    try:
        result = dispatch[args.command](args)
    except (ThemeError, OSError, UnicodeDecodeError) as exc:
        msg = _sanitize_display(exc)
        if args.json:
            print(json.dumps({"error": msg}, ensure_ascii=True), file=sys.stderr)
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(_sanitize_json_value(result), indent=2, ensure_ascii=True))
    else:
        _print_human(args.command, result)

    if args.command == "check" and not result.get("passed", False):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
