#!/usr/bin/env python3
"""theme_craft.cli — Standalone cross-platform multi-app theme generator & lifecycle manager.

Drives matched themes from one canonical palette.json across 20 targets including:
  - Antigravity Desktop App (global theme plugins + optional Home/Chat/chatColumn wallpapers)
  - Kitty terminal (self-contained .conf + optional wallpaper/tint/opacity/blur via kitty_ctl)
  - Fastfetch (paired Kitty-graphics config + Terminal.app / Windows-safe config)
  - Herdr Desktop & Herdr TUI
  - macOS Terminal.app (native .terminal plist + paired Fastfetch config)
  - Windows Terminal (settings.json merge + optional wallpaper/opacity + revert)
  - Notepad++ (strict comment-free XML theme)
  - VS Code, Vim, Joplin Desktop, Starship, KDE Plasma, btop, bat
  - Antigravity CLI (agy), Codex CLI, Claude Code, optional Obsidian CSS snippets
  - Device wallpapers (save-only to Downloads/Wallpaper/<slug>/)

Working folders & generated theme packs default to:
  - macOS / Linux: ~/Downloads/theme-craft/<slug>/
  - Windows:       %USERPROFILE%\\Downloads\\theme-craft\\<slug>\\
  (override via --output-dir / --out or THEME_CRAFT_OUTPUT_DIR)

Subcommands:
  discover  Auto-detect installed target apps on this host (read-only).
  targets   List all 20 registered targets and capabilities.
  generate  Render canonical palette.json (+ optional assets) into target files + guide note.
  validate  Full WCAG 2.1 AA/AAA + advisory ANSI audit, asset/SVG security, allowlist checks.
  import    Import Kitty .conf, Antigravity Desktop JSON, Herdr JSON, or agy color file.
  install   Dry-run by default; copy files, exclusive backups, update configs, sync Fastfetch, reload.
  list      List saved theme packs and installed local themes.
  current   Show active theme & surface settings across installed apps.
  tune      Safely tune Kitty surface settings and/or Antigravity Desktop wallpaper opacity.
  revert    Restore latest (or named) backup for Kitty, Fastfetch, Herdr, Joplin, Starship, or Windows Terminal.
  remove    Dry-run by default; remove exact slug files and optionally restore a backup.

Python 3.11+ stdlib only (plus optional macOS /usr/bin/swift and /usr/bin/plutil for .terminal profiles).
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import json
import math
import os
import pathlib
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
import io
from typing import Any

from . import kitty_ctl as kctl  # noqa: E402
from . import extra_targets as xt  # noqa: E402

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
HEX_OR_ALPHA_RE = re.compile(r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")
TITLE_PART_RE = re.compile(r"[^A-Za-z0-9]+")
TOML_HEADER_RE = re.compile(r"^\s*(\[\[?)(.+?)(\]\]?)\s*(?:#.*)?$")
ALLOWED_RESTORE_NAMES = frozenset({
    "settings.json",
    "config.toml",
    "kitty.conf",
    "config.jsonc",
    "terminal-app.jsonc",
    "userchrome.css",
    "userstyle.css",
    "starship.toml",
})

MAX_CONFIG_BYTES = 1 * 1024 * 1024  # 1 MiB cap for text/JSON/TOML/conf reads
MAX_SVG_BYTES = 512 * 1024  # 512 KiB cap for Antigravity Desktop SVG wallpapers
MAX_AGY_RASTER_BYTES = 4 * 1024 * 1024  # 4 MiB cap for Antigravity Desktop raster wallpapers
MAX_KITTY_RASTER_BYTES = 16 * 1024 * 1024  # 16 MiB hard cap for Kitty wallpapers
WARN_RASTER_BYTES = 4 * 1024 * 1024  # 4 MiB advisory warning

ALLOWED_RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
ALLOWED_AGY_ASSET_EXTS = ALLOWED_RASTER_EXTS | {".svg"}
ALLOWED_AGY_WALLPAPER_SURFACES = ("home", "chat", "chatColumn")
ALLOWED_AGY_RENDERING = frozenset({"auto", "pixelated"})
ALLOWED_TERMINAL_APP_LOGO_TYPES = frozenset({"small", "builtin", "none"})

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-Z\\-_])"
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SVG_EVENT_ATTR_RE = re.compile(r"^(?:on[a-z_]+)", re.IGNORECASE)
_SVG_ALLOWED_TAGS = frozenset({
    "svg", "g", "defs", "lineargradient", "radialgradient", "stop",
    "clippath", "mask", "pattern", "path", "rect", "circle", "ellipse",
    "line", "polyline", "polygon", "title", "desc",
})
_SVG_ALLOWED_STYLE_PROPS = frozenset({
    "fill", "stroke", "opacity", "stop-color", "stop-opacity",
    "fill-opacity", "stroke-opacity", "stroke-width",
})
_SVG_SAFE_STYLE_VAL_RE = re.compile(
    r"^(?:#[0-9A-Fa-f]{3,8}|none|transparent|currentColor|url\(#[A-Za-z0-9._-]+\)|[0-9]+(?:\.[0-9]+)?(?:px|%|em)?|[a-zA-Z]+)$"
)
_DANGEROUS_URI_RE = re.compile(
    r"(?:javascript|vbscript|data|file)\s*:|https?://|url\(\s*['\"]?(?!#)|(?:-webkit-)?image-set\s*\(|cross-fade\s*\(|^\s*//|@import",
    re.IGNORECASE,
)
_SAFE_THEME_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

ALL_CORE_TARGETS = (
    "antigravity-desktop",
    "kitty",
    "fastfetch",
    "herdr-desktop",
    "herdr-tui",
    "terminal-app",
    "codex",
    "claude-code",
)
ALL_KNOWN_TARGETS = ALL_CORE_TARGETS + (
    "obsidian",
    "agy",
    "device-wallpapers",
    "vscode",
    "kde-plasma",
    "vim",
    "joplin",
    "starship",
    "btop",
    "bat",
    "windows-terminal",
    "notepad-plus-plus",
)

_POSIX_ONLY_TARGETS = frozenset({
    "kitty",
    "herdr-desktop",
    "herdr-tui",
    "kde-plasma",
    "btop",
})

TARGET_REGISTRY: dict[str, dict[str, Any]] = {
    "antigravity-desktop": {
        "label": "Antigravity Desktop App",
        "core": True,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": True,
        "wallpaper_surfaces": ["home", "chat", "chatColumn"],
        "auto_apply": False,
        "config_path": "~/.gemini/config/plugins/<slug>/",
        "notes": "Plugin auto-installed (preserves assets/); click Apply under Plugins -> Installed -> Themes.",
    },
    "kitty": {
        "label": "Kitty Terminal",
        "core": True,
        "platforms": ["darwin", "linux"],
        "supports_wallpaper": True,
        "wallpaper_surfaces": ["kitty_bg"],
        "auto_apply": True,
        "config_path": "~/.config/kitty/themes/<slug>.conf + ~/.config/kitty/kitty.conf",
        "notes": "Managed include block swapped with exclusive backup and UID-scoped SIGUSR1 reload.",
    },
    "fastfetch": {
        "label": "Fastfetch (Kitty + macOS Terminal.app + Windows)",
        "core": True,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": True,
        "wallpaper_surfaces": ["fastfetch_logo"],
        "auto_apply": True,
        "config_path": "~/.config/fastfetch/config.jsonc (+ terminal-app.jsonc on macOS)",
        "notes": "Auto-synced on install with exclusive backups; Kitty-graphics logo for Kitty, small/ASCII logo for Terminal.app & Windows.",
    },
    "herdr-desktop": {
        "label": "Herdr Desktop (Herdr.app)",
        "core": True,
        "platforms": ["darwin", "linux"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": True,
        "config_path": "~/.config/herdr-app/themes/ + ~/.config/herdr-app/settings.json",
        "notes": "Theme JSON copied and settings.json theme key merged with exclusive backup.",
    },
    "herdr-tui": {
        "label": "Herdr TUI",
        "core": True,
        "platforms": ["darwin", "linux"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": True,
        "config_path": "~/.config/herdr/config.toml",
        "notes": "Replaces [theme*] sections safely with exclusive backup and runs herdr server reload-config.",
    },
    "terminal-app": {
        "label": "macOS Terminal.app",
        "core": True,
        "platforms": ["darwin"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "terminal-app/<Name>-<Mode>.terminal (+ paired ~/.config/fastfetch/terminal-app.jsonc)",
        "notes": "Native XML plist generated via Swift; double-click to import. Skipped cleanly on Linux/Windows.",
    },
    "codex": {
        "label": "Codex CLI",
        "core": True,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "~/.codex/themes/<slug>-<mode>.tmTheme",
        "notes": "Theme file copied; never edits ~/.codex/config.toml. Select via /theme.",
    },
    "claude-code": {
        "label": "Claude Code",
        "core": True,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "~/.claude/themes/<slug>-<mode>.json",
        "notes": "Theme file copied; never edits ~/.claude/settings.json. Select via /theme.",
    },
    "obsidian": {
        "label": "Obsidian CSS Snippet",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "obsidian/<slug>.css (copy to .obsidian/snippets/)",
        "notes": "Generate-only optional CSS snippet; enable in Settings -> Appearance -> CSS snippets.",
    },
    "agy": {
        "label": "Antigravity CLI (agy)",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "agy/<slug>-<mode>",
        "notes": "Key=value color file for `agy /theme import <path>`; never edits ~/.gemini/antigravity-cli/settings.json.",
    },
    "device-wallpapers": {
        "label": "Desktop & Phone Wallpapers (Home + Lock Screens)",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": True,
        "wallpaper_surfaces": ["desktop_home", "desktop_lock", "phone_home", "phone_lock"],
        "auto_apply": False,
        "config_path": "~/Downloads/Wallpaper/<slug>/ (%USERPROFILE%\\Downloads\\Wallpaper\\<slug>\\ on Windows)",
        "notes": "Save-only; NEVER sets OS or phone wallpapers automatically. Override with --wallpaper-dir.",
    },
    "vscode": {
        "label": "Visual Studio Code",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "~/.vscode/extensions/theme-craft-<slug>/",
        "notes": "Local theme extension auto-installed (never edits settings.json); select via Color Theme picker.",
    },
    "kde-plasma": {
        "label": "KDE Plasma Desktop",
        "core": False,
        "platforms": ["linux"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": True,
        "config_path": "~/.local/share/color-schemes/<Name>.colors",
        "notes": "Runs plasma-apply-colorscheme on Linux (unless --no-reload); skipped cleanly on macOS/Windows.",
    },
    "vim": {
        "label": "Vim",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "~/.vim/colors/<slug>.vim (%USERPROFILE%\\vimfiles\\colors\\<slug>.vim on Windows)",
        "notes": "Colorscheme copied (never edits ~/.vimrc); activate via :colorscheme <slug>.",
    },
    "joplin": {
        "label": "Joplin Desktop",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": True,
        "config_path": "~/.config/joplin-desktop/{userchrome.css,userstyle.css}",
        "notes": "Auto-applied with exclusive 0o600 backups; revertible via revert --target joplin-chrome/joplin-style.",
    },
    "starship": {
        "label": "Starship Prompt",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": True,
        "config_path": "~/.config/starship.toml",
        "notes": "TOML-validated merge of [palettes.<slug>] and palette = '<slug>' with exclusive 0o600 backup.",
    },
    "btop": {
        "label": "btop System Monitor",
        "core": False,
        "platforms": ["darwin", "linux"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "~/.config/btop/themes/<slug>.theme",
        "notes": "Theme copied; select in btop Options -> Color theme.",
    },
    "bat": {
        "label": "bat",
        "core": False,
        "platforms": ["darwin", "linux", "win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "~/.config/bat/themes/<slug>-<mode>.tmTheme (%APPDATA%\\bat\\themes\\ on Windows)",
        "notes": "Copies .tmTheme and runs `bat cache --build` (unless --no-reload).",
    },
    "windows-terminal": {
        "label": "Windows Terminal",
        "core": False,
        "platforms": ["win32"],
        "supports_wallpaper": True,
        "wallpaper_surfaces": ["wt_bg", "kitty_bg"],
        "auto_apply": True,
        "config_path": "%LOCALAPPDATA%\\Packages\\Microsoft.WindowsTerminal*\\LocalState\\settings.json",
        "notes": "Auto-discovers Stable/Preview/Unpackaged settings.json; merges schemes[] + optional wallpaper + opacity with exclusive backup.",
    },
    "notepad-plus-plus": {
        "label": "Notepad++",
        "core": False,
        "platforms": ["win32"],
        "supports_wallpaper": False,
        "wallpaper_surfaces": [],
        "auto_apply": False,
        "config_path": "%APPDATA%\\Notepad++\\themes\\<slug>.xml",
        "notes": "Strict XML-validated theme copied (never edits config.xml); select in Settings -> Style Configurator.",
    },
}

AGY_DESKTOP_SEED_KEYS = (
    "background",
    "foreground",
    "primary",
    "primaryForeground",
    "codeForeground",
    "sidebar",
    "card",
    "homeGlow",
    "border",
    "cardBorder",
    "link",
    "success",
    "warning",
    "error",
    "sidebarStrong",
    "cardStrong",
    "borderStrong",
    "cardBorderStrong",
)

AGY_DESKTOP_SYNTAX_KEYS = (
    "comment",
    "punctuation",
    "property",
    "deleted",
    "inserted",
    "tag",
    "constant",
    "number",
    "string",
    "attrName",
    "builtin",
    "operator",
    "variable",
    "attrValue",
    "keyword",
    "function",
    "className",
    "regex",
)

REQUIRED_UI_KEYS = (
    "background",
    "foreground",
    "sidebar_bg",
    "panel_bg",
    "active_row_bg",
    "surface0",
    "surface1",
    "surface_dim",
    "overlay0",
    "overlay1",
    "selection_bg",
    "selection_fg",
    "subtext0",
    "cursor",
    "cursor_text",
    "accent",
    "secondary_accent",
    "bold",
    "link",
    "peach",
    "diff_added",
    "diff_removed",
)

TERMINAL_ANSI_KEYS = (
    "ANSIBlackColor",
    "ANSIRedColor",
    "ANSIGreenColor",
    "ANSIYellowColor",
    "ANSIBlueColor",
    "ANSIMagentaColor",
    "ANSICyanColor",
    "ANSIWhiteColor",
    "ANSIBrightBlackColor",
    "ANSIBrightRedColor",
    "ANSIBrightGreenColor",
    "ANSIBrightYellowColor",
    "ANSIBrightBlueColor",
    "ANSIBrightMagentaColor",
    "ANSIBrightCyanColor",
    "ANSIBrightWhiteColor",
)

DEFAULT_SURFACE = {
    "background_image_layout": "cscaled",
    "background_tint": 0.55,
    "background_tint_gaps": 1.0,
    "background_opacity": 0.90,
    "background_blur": 24,
    "dynamic_background_opacity": True,
}

SWIFT_TERMINAL_GENERATOR = r"""
import AppKit
import Foundation

guard CommandLine.arguments.count >= 3 else {
    fputs("Usage: swift - <payload.json> <output.terminal>\n", stderr)
    exit(2)
}

let inputURL = URL(fileURLWithPath: CommandLine.arguments[1])
let outputURL = URL(fileURLWithPath: CommandLine.arguments[2])

struct Payload: Decodable {
    let name: String
    let background: String
    let foreground: String
    let bold: String
    let cursor: String
    let selection: String
    let ansi: [String]
}

func colorFromHex(_ hex: String) -> NSColor {
    let cleaned = hex.trimmingCharacters(in: CharacterSet(charactersIn: "#"))
    guard cleaned.count == 6, let val = UInt32(cleaned, radix: 16) else {
        fputs("Invalid hex color: \(hex)\n", stderr)
        exit(2)
    }
    let r = CGFloat((val >> 16) & 0xFF) / 255.0
    let g = CGFloat((val >> 8) & 0xFF) / 255.0
    let b = CGFloat(val & 0xFF) / 255.0
    return NSColor(srgbRed: r, green: g, blue: b, alpha: 1.0)
}

func archiveColor(_ hex: String) throws -> Data {
    let c = colorFromHex(hex)
    return try NSKeyedArchiver.archivedData(withRootObject: c, requiringSecureCoding: false)
}

let ansiKeys = [
    "ANSIBlackColor", "ANSIRedColor", "ANSIGreenColor", "ANSIYellowColor",
    "ANSIBlueColor", "ANSIMagentaColor", "ANSICyanColor", "ANSIWhiteColor",
    "ANSIBrightBlackColor", "ANSIBrightRedColor", "ANSIBrightGreenColor", "ANSIBrightYellowColor",
    "ANSIBrightBlueColor", "ANSIBrightMagentaColor", "ANSIBrightCyanColor", "ANSIBrightWhiteColor"
]

do {
    let raw = try Data(contentsOf: inputURL)
    let payload = try JSONDecoder().decode(Payload.self, from: raw)
    guard payload.ansi.count == 16 else {
        fputs("ANSI palette must have exactly 16 entries\n", stderr)
        exit(2)
    }

    var dict: [String: Any] = [
        "name": payload.name,
        "type": "Window Settings",
        "ProfileCurrentVersion": 2.07,
        "UseBrightBold": true,
        "FontAntialias": true,
        "BackgroundColor": try archiveColor(payload.background),
        "TextColor": try archiveColor(payload.foreground),
        "TextBoldColor": try archiveColor(payload.bold),
        "CursorColor": try archiveColor(payload.cursor),
        "SelectionColor": try archiveColor(payload.selection),
    ]

    for (idx, key) in ansiKeys.enumerated() {
        dict[key] = try archiveColor(payload.ansi[idx])
    }

    let plistData = try PropertyListSerialization.data(
        fromPropertyList: dict,
        format: .xml,
        options: 0
    )
    try plistData.write(to: outputURL, options: .atomic)
} catch {
    fputs("Terminal profile generation failed: \(error)\n", stderr)
    exit(1)
}
"""


# ---------------------------------------------------------------------------
# Safety, I/O, and display helpers
# ---------------------------------------------------------------------------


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


def _has_forbidden_chars(text: str) -> bool:
    return any(
        ord(ch) < 32 or ord(ch) == 127 or (0x80 <= ord(ch) <= 0x9F)
        or unicodedata.category(ch) == "Cf" or (0xE0000 <= ord(ch) <= 0xE007F)
        or ch in ("\u0085", "\u2028", "\u2029")
        for ch in text
    )


def _md_escape(text: str) -> str:
    s = _sanitize_display(text)
    for ch in ("`", "|", "<", ">", "[", "]"):
        s = s.replace(ch, f"\\{ch}")
    return s


def _minimal_subprocess_env() -> dict[str, str]:
    """Minimal environment stripping API keys/secrets before invoking external tools."""
    keep = ("PATH", "HOME", "TERM", "LANG", "LC_ALL", "LC_CTYPE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "TMPDIR")
    if _is_windows():
        keep = keep + ("SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    if not _is_windows():
        env.setdefault("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        env.setdefault("TERM", "xterm-256color")
    return env


def die(msg: str, code: int = 1) -> None:
    print(f"ERROR: {_sanitize_display(msg)}", file=sys.stderr)
    raise SystemExit(code)


def _emit_output(payload: dict[str, Any], human_lines: list[str], as_json: bool) -> None:
    if as_json:
        print(json.dumps(_sanitize_json_value(payload), indent=2, ensure_ascii=True))
    else:
        for line in human_lines:
            print(_sanitize_display(line))


def _read_bytes_nofollow(path: pathlib.Path, label: str, max_bytes: int = MAX_CONFIG_BYTES) -> bytes:
    """Read a regular file safely without following symlinks and enforcing a hard byte cap."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            die(f"Refusing symlink for {label}: {path}", 2)
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            die(f"Refusing non-regular file for {label}: {path}", 2)
        if st.st_size > max_bytes:
            die(f"{label} exceeds {max_bytes} byte safety limit: {path}", 2)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                die(f"{label} exceeds {max_bytes} byte safety limit: {path}", 2)
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_text_nofollow(path: pathlib.Path, label: str, max_bytes: int = MAX_CONFIG_BYTES) -> str:
    raw = _read_bytes_nofollow(path, label, max_bytes=max_bytes)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        die(f"{label} is not valid UTF-8 ({path}): {exc}", 2)
    return ""


def _existing_file_mode(target: pathlib.Path, default_mode: int = 0o600) -> int:
    try:
        st = os.lstat(target)
        if stat.S_ISREG(st.st_mode):
            return stat.S_IMODE(st.st_mode)
    except FileNotFoundError:
        pass
    return default_mode


def atomic_write_text(path: pathlib.Path, text: str, default_mode: int = 0o600) -> None:
    if _is_reparse_or_symlink(path):
        die(f"Refusing to overwrite symlink destination: {path}", 2)
    mode = _existing_file_mode(path, default_mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def atomic_write_bytes(path: pathlib.Path, data: bytes, default_mode: int = 0o600) -> None:
    if _is_reparse_or_symlink(path):
        die(f"Refusing to overwrite symlink destination: {path}", 2)
    mode = _existing_file_mode(path, default_mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def safe_copy_file(src: pathlib.Path, dst: pathlib.Path, max_bytes: int = MAX_KITTY_RASTER_BYTES) -> None:
    if _is_reparse_or_symlink(src):
        die(f"Refusing to copy from symlink source: {src}", 2)
    if _is_reparse_or_symlink(dst):
        die(f"Refusing to overwrite symlink destination: {dst}", 2)
    data = _read_bytes_nofollow(src, f"source {src.name}", max_bytes=max_bytes)
    mode = _existing_file_mode(dst, stat.S_IMODE(src.lstat().st_mode) & 0o777 or 0o600)
    atomic_write_bytes(dst, data, default_mode=mode)


def write_exclusive_backup(target: pathlib.Path, content: bytes | str) -> pathlib.Path:
    """Create a timestamped backup exclusively via O_CREAT | O_EXCL | O_NOFOLLOW (mode 0o600)."""
    payload = content.encode("utf-8") if isinstance(content, str) else content
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    target.parent.mkdir(parents=True, exist_ok=True)
    for idx in range(0, 1000):
        suffix = f"{stamp}" if idx == 0 else f"{stamp}-{idx}"
        candidate = target.with_name(f"{target.name}.bak-{suffix}")
        try:
            fd = os.open(str(candidate), flags, 0o600)
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                continue
            raise
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            return candidate
        except Exception:
            if candidate.exists() and not _is_reparse_or_symlink(candidate):
                candidate.unlink()
            raise
    die(f"Could not allocate unique backup filename for {target}", 1)


def next_backup_dir_path(target: pathlib.Path) -> pathlib.Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for idx in range(0, 1000):
        suffix = f"{stamp}" if idx == 0 else f"{stamp}-{idx}"
        candidate = target.with_name(f"{target.name}.bak-{suffix}")
        if not candidate.exists() and not _is_reparse_or_symlink(candidate):
            return candidate
    die(f"Could not allocate unique backup directory name for {target}", 1)


def _is_reparse_or_symlink(path: pathlib.Path) -> bool:
    """Return True if path is a symlink, NTFS directory junction, or win32 reparse point."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(path, "is_junction", lambda: False)():
        return True
    if _is_windows():
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_flag and (getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    return False


def ensure_contained_non_symlink(path: pathlib.Path, root: pathlib.Path, label: str) -> None:
    if _is_reparse_or_symlink(root):
        die(f"Refusing symlink/reparse {label} root: {root}", 2)
    root_resolved = root.resolve()
    try:
        rel = path.relative_to(root)
    except ValueError:
        die(f"Refusing {label} outside root {root_resolved}: {path}", 2)
    cur = root
    for part in rel.parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            die(f"Refusing symlink/reparse component in {label}: {cur}", 2)
    if not path.resolve().is_relative_to(root_resolved):
        die(f"Refusing {label} resolving outside root {root_resolved}: {path}", 2)


def reject_symlinks_in_tree(root: pathlib.Path, label: str) -> None:
    if _is_reparse_or_symlink(root):
        die(f"Refusing symlink/reparse {label}: {root}", 2)
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = pathlib.Path(dirpath)
        for name in dirnames:
            child = dp / name
            if _is_reparse_or_symlink(child):
                die(f"Refusing symlink/reparse directory inside {label}: {child}", 2)
        for name in filenames:
            child = dp / name
            if _is_reparse_or_symlink(child):
                die(f"Refusing symlink/reparse file inside {label}: {child}", 2)


# ---------------------------------------------------------------------------
# Color, target, and schema helpers
# ---------------------------------------------------------------------------


def validate_slug(slug: str) -> str:
    if not SLUG_RE.fullmatch(slug):
        die(f"Invalid slug '{slug}'. Use lowercase letters, digits, and hyphens (1-63 chars).", 2)
    return slug


def normalize_hex(value: str, label: str = "color") -> str:
    v = value.strip()
    if not v.startswith("#"):
        v = "#" + v
    if re.fullmatch(r"^#[0-9A-Fa-f]{3}$", v):
        v = "#" + "".join(ch * 2 for ch in v[1:])
    if not HEX_RE.fullmatch(v):
        die(f"Invalid hex color for {label}: '{value}' (expected #RRGGBB).", 2)
    return v.upper()


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = normalize_hex(hex_str).lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def rgb_to_hex(rgb: tuple[float, float, int] | tuple[float, float, float]) -> str:
    r, g, b = (max(0, min(255, round(c))) for c in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def blend_hex(c1: str, c2: str, t: float) -> str:
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    return rgb_to_hex((r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t))


def relative_luminance(hex_str: str) -> float:
    r, g, b = hex_to_rgb(hex_str)

    def ch(c: int) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def wcag_contrast(fg: str, bg: str) -> float:
    l1, l2 = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def wcag_grade(ratio: float) -> str:
    if ratio >= 7.0:
        return "AAA"
    if ratio >= 4.5:
        return "AA"
    if ratio >= 3.0:
        return "AA-Large"
    return "FAIL"


def title_filename_stem(name: str, mode: str) -> str:
    tokens = [t for t in TITLE_PART_RE.split(name.strip()) if t]
    if not tokens:
        die(f"Cannot derive filename stem from theme name '{name}'.", 2)
    return "-".join(tokens) + f"-{mode.capitalize()}"


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _validated_win_env_dir(var_name: str) -> pathlib.Path | None:
    raw = os.environ.get(var_name)
    if not raw:
        return None
    try:
        xt._validate_win_drive_path(raw, var_name)
    except ValueError as exc:
        die(str(exc), 2)
    p = pathlib.Path(raw)
    if _is_reparse_or_symlink(p):
        die(f"Refusing symlink/reparse {var_name}: {p}", 2)
    return p


def _appdata_roaming(home: pathlib.Path, custom_home: bool = False) -> pathlib.Path:
    if _is_windows() and not custom_home:
        env_p = _validated_win_env_dir("APPDATA")
        if env_p is not None:
            return env_p
    return home / "AppData/Roaming"


def _appdata_local(home: pathlib.Path, custom_home: bool = False) -> pathlib.Path:
    if _is_windows() and not custom_home:
        env_p = _validated_win_env_dir("LOCALAPPDATA")
        if env_p is not None:
            return env_p
    return home / "AppData/Local"


def _vim_colors_dir(home: pathlib.Path) -> pathlib.Path:
    return (home / "vimfiles/colors") if _is_windows() else (home / ".vim/colors")


def _bat_themes_dir(home: pathlib.Path, custom_home: bool = False) -> pathlib.Path:
    return (_appdata_roaming(home, custom_home) / "bat/themes") if _is_windows() else (home / ".config/bat/themes")


def _npp_themes_dir(home: pathlib.Path, custom_home: bool = False) -> pathlib.Path:
    return _appdata_roaming(home, custom_home) / "Notepad++/themes"


def _wt_settings_candidates(home: pathlib.Path, custom_home: bool = False) -> tuple[pathlib.Path, ...]:
    local_app = _appdata_local(home, custom_home)
    return (
        local_app / "Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe/LocalState/settings.json",
        local_app / "Packages/Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe/LocalState/settings.json",
        local_app / "Microsoft/Windows Terminal/settings.json",
    )


def _has_reparse_in_chain(root: pathlib.Path, target: pathlib.Path) -> bool:
    if _is_reparse_or_symlink(root):
        return True
    root_res = root.resolve()
    try:
        rel = target.relative_to(root)
        cur = root
    except ValueError:
        try:
            rel = target.relative_to(root_res)
            cur = root_res
        except ValueError:
            return _is_reparse_or_symlink(target)
    for part in rel.parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            return True
    return False


def _find_windows_terminal_settings(
    home: pathlib.Path,
    custom_home: bool = False,
    *,
    skip_reparse_parents: bool = False,
) -> pathlib.Path | None:
    local_app = _appdata_local(home, custom_home)
    for cand in _wt_settings_candidates(home, custom_home):
        if _is_reparse_or_symlink(cand):
            continue
        if skip_reparse_parents:
            base = home if cand.is_relative_to(home) else local_app
            if _has_reparse_in_chain(base, cand):
                continue
        if cand.is_file():
            return cand
    return None


def detect_installed_targets(
    home: pathlib.Path,
    kitty_dir: pathlib.Path,
    ff_dir: pathlib.Path,
    *,
    obsidian_dir: pathlib.Path | None = None,
    wallpaper_dir: pathlib.Path | None = None,
    custom_home: bool = False,
) -> dict[str, dict[str, Any]]:
    """Read-only probe detecting which registered apps are installed on this host."""
    def _dir_ok(p: pathlib.Path) -> bool:
        return p.is_dir() and not _is_reparse_or_symlink(p)

    def _app_ok(p: pathlib.Path) -> bool:
        return _is_macos() and p.exists()

    try:
        wp_dir = wallpaper_dir or xt.default_wallpaper_dir(home, prefer_home=custom_home)
    except ValueError as exc:
        die(str(exc), 2)
    probes: dict[str, list[str]] = {k: [] for k in ALL_KNOWN_TARGETS}
    if _dir_ok(home / ".gemini/config/plugins"):
        probes["antigravity-desktop"].append("config:~/.gemini/config/plugins")
    if _app_ok(pathlib.Path("/Applications/Antigravity.app")):
        probes["antigravity-desktop"].append("app:/Applications/Antigravity.app")
    if not _is_windows():
        if shutil.which("kitty"):
            probes["kitty"].append("bin:kitty")
        if _dir_ok(kitty_dir):
            probes["kitty"].append(f"config:{kitty_dir}")
    if shutil.which("fastfetch"):
        probes["fastfetch"].append("bin:fastfetch")
    if _dir_ok(ff_dir):
        probes["fastfetch"].append(f"config:{ff_dir}")
    if not _is_windows():
        if _dir_ok(home / ".config/herdr-app"):
            probes["herdr-desktop"].append("config:~/.config/herdr-app")
        if _app_ok(pathlib.Path("/Applications/Herdr.app")):
            probes["herdr-desktop"].append("app:/Applications/Herdr.app")
        if shutil.which("herdr"):
            probes["herdr-tui"].append("bin:herdr")
        if _dir_ok(home / ".config/herdr"):
            probes["herdr-tui"].append("config:~/.config/herdr")
    if _app_ok(pathlib.Path("/System/Applications/Utilities/Terminal.app")):
        probes["terminal-app"].append("app:/System/Applications/Utilities/Terminal.app")
    if shutil.which("codex"):
        probes["codex"].append("bin:codex")
    if _dir_ok(home / ".codex"):
        probes["codex"].append("config:~/.codex")
    if shutil.which("claude"):
        probes["claude-code"].append("bin:claude")
    if _dir_ok(home / ".claude"):
        probes["claude-code"].append("config:~/.claude")
    if shutil.which("agy"):
        probes["agy"].append("bin:agy")
    if _dir_ok(home / ".gemini/antigravity-cli"):
        probes["agy"].append("config:~/.gemini/antigravity-cli")
    if obsidian_dir is not None and _dir_ok(obsidian_dir / ".obsidian"):
        probes["obsidian"].append(f"vault:{obsidian_dir / '.obsidian'}")
    if _dir_ok(home / "Downloads"):
        probes["device-wallpapers"].append("dir:~/Downloads")
    if _dir_ok(wp_dir):
        probes["device-wallpapers"].append(f"dir:{wp_dir}")
    if shutil.which("code") or shutil.which("code.cmd"):
        probes["vscode"].append("bin:code")
    if _dir_ok(home / ".vscode"):
        probes["vscode"].append("config:~/.vscode")
    if _app_ok(pathlib.Path("/Applications/Visual Studio Code.app")):
        probes["vscode"].append("app:/Applications/Visual Studio Code.app")
    if _is_windows() and _dir_ok(_appdata_local(home, custom_home) / "Programs/Microsoft VS Code"):
        probes["vscode"].append("app:%LOCALAPPDATA%\\Programs\\Microsoft VS Code")
    if sys.platform.startswith("linux"):
        if shutil.which("plasma-apply-colorscheme"):
            probes["kde-plasma"].append("bin:plasma-apply-colorscheme")
        if _dir_ok(home / ".local/share/color-schemes"):
            probes["kde-plasma"].append("config:~/.local/share/color-schemes")
    if shutil.which("vim"):
        probes["vim"].append("bin:vim")
    if _dir_ok(_vim_colors_dir(home).parent):
        probes["vim"].append(f"config:{_vim_colors_dir(home).parent}")
    if _dir_ok(home / ".config/joplin-desktop"):
        probes["joplin"].append("config:~/.config/joplin-desktop")
    if _app_ok(pathlib.Path("/Applications/Joplin.app")):
        probes["joplin"].append("app:/Applications/Joplin.app")
    if shutil.which("starship"):
        probes["starship"].append("bin:starship")
    if (home / ".config/starship.toml").is_file() and not _is_reparse_or_symlink((home / ".config/starship.toml")):
        probes["starship"].append("config:~/.config/starship.toml")
    if not _is_windows():
        if shutil.which("btop"):
            probes["btop"].append("bin:btop")
        if _dir_ok(home / ".config/btop"):
            probes["btop"].append("config:~/.config/btop")
    if shutil.which("bat") or shutil.which("batcat"):
        probes["bat"].append("bin:bat")
    if _dir_ok(_bat_themes_dir(home, custom_home).parent):
        probes["bat"].append(f"config:{_bat_themes_dir(home, custom_home).parent}")
    if _is_windows():
        wt_cfg = _find_windows_terminal_settings(home, custom_home, skip_reparse_parents=True)
        if wt_cfg is not None:
            probes["windows-terminal"].append(f"config:{wt_cfg}")
        elif shutil.which("wt") or shutil.which("wt.exe"):
            probes["windows-terminal"].append("bin:wt")
        npp_dir = _appdata_roaming(home, custom_home) / "Notepad++"
        if _dir_ok(npp_dir):
            probes["notepad-plus-plus"].append(f"config:{npp_dir}")
        elif pathlib.Path("C:/Program Files/Notepad++/notepad++.exe").exists() or pathlib.Path("C:/Program Files (x86)/Notepad++/notepad++.exe").exists():
            probes["notepad-plus-plus"].append("app:Notepad++")

    out: dict[str, dict[str, Any]] = {}
    for key in ALL_KNOWN_TARGETS:
        reasons = probes.get(key, [])
        if key == "terminal-app" and not _is_macos():
            reasons = []
        if key == "kde-plasma" and not sys.platform.startswith("linux"):
            reasons = []
        if key in ("windows-terminal", "notepad-plus-plus") and not _is_windows():
            reasons = []
        if key in _POSIX_ONLY_TARGETS and _is_windows():
            reasons = []
        out[key] = {
            "detected": bool(reasons),
            "reasons": reasons,
            "core": TARGET_REGISTRY[key]["core"],
            "auto_apply": TARGET_REGISTRY[key]["auto_apply"],
            "supports_wallpaper": TARGET_REGISTRY[key]["supports_wallpaper"],
        }
    return out


def parse_targets(
    raw: str,
    *,
    for_generate: bool = False,
    for_remove: bool = False,
    auto_targets: list[str] | None = None,
) -> list[str]:
    items = [t.strip().lower() for t in raw.split(",") if t.strip()]
    if not items:
        die("No targets specified.", 2)
    result: list[str] = []
    for item in items:
        if item == "auto":
            if not auto_targets:
                die("No installed target apps auto-detected on this host. Pass --targets all or an explicit comma-separated list.", 2)
            for dt_key in auto_targets:
                if dt_key not in result:
                    result.append(dt_key)
        elif item == "all":
            pool = ALL_KNOWN_TARGETS if for_remove else ALL_CORE_TARGETS
            for core in pool:
                if core == "terminal-app" and not _is_macos() and not for_remove:
                    continue
                if core in _POSIX_ONLY_TARGETS and _is_windows() and not for_remove:
                    continue
                if core not in result:
                    result.append(core)
        elif item in ALL_KNOWN_TARGETS:
            if item not in result:
                result.append(item)
        else:
            die(
                f"Unknown target '{item}'. Allowed: auto, all, {', '.join(ALL_KNOWN_TARGETS)}.",
                2,
            )
    if for_generate and "agy" in result and len(result) == 1:
        return result
    return result


def _validate_relative_asset_ref(raw: str, label: str, allowed_exts: frozenset[str]) -> str:
    if not isinstance(raw, str) or not raw.strip():
        die(f"{label} must be a non-empty relative path string.", 2)
    s = raw.strip()
    if _has_forbidden_chars(s):
        die(f"{label} contains disallowed control or Unicode format characters.", 2)
    if s.startswith("/") or s.startswith("\\") or "://" in s or "\\" in s:
        die(f"{label} must be a relative asset path inside the pack (no absolute paths or URLs): '{s}'", 2)
    p = pathlib.PurePosixPath(s)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        die(f"{label} escapes asset root: '{s}'", 2)
    if p.suffix.lower() not in allowed_exts:
        die(f"{label} has unsupported extension '{p.suffix}'. Allowed: {', '.join(sorted(allowed_exts))}.", 2)
    return p.as_posix()


def validate_surface(raw: Any) -> dict[str, Any]:
    if raw is None:
        return dict(DEFAULT_SURFACE)
    if not isinstance(raw, dict):
        die("palette.json 'surface' must be an object.", 2)
    layout = str(raw.get("background_image_layout", DEFAULT_SURFACE["background_image_layout"])).strip()
    if layout not in kctl.ALLOWED_LAYOUTS:
        die(
            f"Invalid surface.background_image_layout '{layout}'. Allowed: {', '.join(sorted(kctl.ALLOWED_LAYOUTS))}.",
            2,
        )
    if "background_blur" in raw:
        raw_blur = raw["background_blur"]
        if isinstance(raw_blur, bool) or not isinstance(raw_blur, int):
            die("surface.background_blur must be an integer (not bool or float).", 2)
        blur = raw_blur
    else:
        blur = int(DEFAULT_SURFACE["background_blur"])
    raw_tint = raw.get("background_tint", DEFAULT_SURFACE["background_tint"])
    raw_tint_gaps = raw.get("background_tint_gaps", DEFAULT_SURFACE["background_tint_gaps"])
    raw_opacity = raw.get("background_opacity", DEFAULT_SURFACE["background_opacity"])
    for lbl, rv in (("background_tint", raw_tint), ("background_tint_gaps", raw_tint_gaps), ("background_opacity", raw_opacity)):
        if isinstance(rv, bool):
            die(f"surface.{lbl} must be a number, not a boolean.", 2)
    try:
        tint = float(raw_tint)
        tint_gaps = float(raw_tint_gaps)
        opacity = float(raw_opacity)
    except (TypeError, ValueError) as exc:
        die(f"Invalid numeric value in palette.json 'surface': {exc}", 2)
    if not (0.0 <= tint <= 1.0):
        die("surface.background_tint must be between 0.0 and 1.0.", 2)
    if not (0.0 <= tint_gaps <= 1.0):
        die("surface.background_tint_gaps must be between 0.0 and 1.0.", 2)
    if not (kctl.OPACITY_MIN <= opacity <= kctl.OPACITY_MAX):
        die(f"surface.background_opacity must be between {kctl.OPACITY_MIN} and {kctl.OPACITY_MAX}.", 2)
    if not (kctl.BLUR_MIN <= blur <= kctl.BLUR_MAX):
        die(f"surface.background_blur must be an integer between {kctl.BLUR_MIN} and {kctl.BLUR_MAX}.", 2)
    dyn = raw.get("dynamic_background_opacity", DEFAULT_SURFACE["dynamic_background_opacity"])
    if not isinstance(dyn, bool):
        die("surface.dynamic_background_opacity must be a boolean.", 2)
    return {
        "background_image_layout": layout,
        "background_tint": round(tint, 4),
        "background_tint_gaps": round(tint_gaps, 4),
        "background_opacity": round(opacity, 4),
        "background_blur": blur,
        "dynamic_background_opacity": dyn,
    }


def validate_wallpapers(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        die("palette.json 'wallpapers' must be an object.", 2)
    out: dict[str, Any] = {}
    for surf in ALLOWED_AGY_WALLPAPER_SURFACES:
        if surf not in raw or raw[surf] is None:
            continue
        val = raw[surf]
        if isinstance(val, str):
            src = _validate_relative_asset_ref(val, f"wallpapers.{surf}", ALLOWED_AGY_ASSET_EXTS)
            out[surf] = {"src": src, "rendering": "auto", "opacity": 1.0}
        elif isinstance(val, dict):
            src = _validate_relative_asset_ref(val.get("src", ""), f"wallpapers.{surf}.src", ALLOWED_AGY_ASSET_EXTS)
            rendering = str(val.get("rendering", "auto")).strip()
            if rendering not in ALLOWED_AGY_RENDERING:
                die(f"wallpapers.{surf}.rendering must be one of {sorted(ALLOWED_AGY_RENDERING)}.", 2)
            try:
                opacity = float(val.get("opacity", 1.0))
            except (TypeError, ValueError) as exc:
                die(f"wallpapers.{surf}.opacity must be a number: {exc}", 2)
            if not (0.0 < opacity <= 1.0):
                die(f"wallpapers.{surf}.opacity must be in (0.0, 1.0].", 2)
            out[surf] = {"src": src, "rendering": rendering, "opacity": round(opacity, 4)}
        else:
            die(f"wallpapers.{surf} must be a relative path string or object.", 2)

    if raw.get("kitty_bg") is not None:
        out["kitty_bg"] = _validate_relative_asset_ref(raw["kitty_bg"], "wallpapers.kitty_bg", ALLOWED_RASTER_EXTS)
    if raw.get("wt_bg") is not None:
        out["wt_bg"] = _validate_relative_asset_ref(raw["wt_bg"], "wallpapers.wt_bg", ALLOWED_RASTER_EXTS)
    if raw.get("fastfetch_logo") is not None:
        out["fastfetch_logo"] = _validate_relative_asset_ref(
            raw["fastfetch_logo"], "wallpapers.fastfetch_logo", ALLOWED_RASTER_EXTS
        )
    for dsurf in xt.DEVICE_WALLPAPER_SURFACES:
        if raw.get(dsurf) is not None:
            out[dsurf] = _validate_relative_asset_ref(
                raw[dsurf], f"wallpapers.{dsurf}", ALLOWED_RASTER_EXTS
            )
    if raw.get("terminal_app_logo_type") is not None:
        lt = str(raw["terminal_app_logo_type"]).strip().lower()
        if lt not in ALLOWED_TERMINAL_APP_LOGO_TYPES:
            die(
                f"wallpapers.terminal_app_logo_type must be one of {sorted(ALLOWED_TERMINAL_APP_LOGO_TYPES)}.",
                2,
            )
        out["terminal_app_logo_type"] = lt
    return out


def validate_palette(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        die("palette.json root must be a JSON object.", 2)
    name = str(data.get("name", "")).strip()
    if not name:
        die("palette.json requires a non-empty 'name'.", 2)
    if (
        "/" in name
        or "\\" in name
        or ".." in name
        or _has_forbidden_chars(name)
    ):
        die(
            f"Invalid theme name '{name}'. Path separators, '..', control, and format characters are forbidden.",
            2,
        )
    slug = validate_slug(str(data.get("slug", "")).strip())
    raw_author = data.get("author")
    author = "" if raw_author is None else str(raw_author).strip()
    if _has_forbidden_chars(author):
        die("Invalid 'author': control and Unicode format characters are forbidden.", 2)
    contrast_target = str(data.get("contrast_target", "aa")).strip().lower()
    if contrast_target not in ("aa", "aaa"):
        die(f"Invalid contrast_target '{contrast_target}'. Allowed: aa, aaa.", 2)

    variants = data.get("variants")
    if not isinstance(variants, dict) or not variants:
        die("palette.json requires a non-empty 'variants' object (dark and/or light).", 2)

    norm_variants: dict[str, dict[str, Any]] = {}
    for mode, v in variants.items():
        if mode not in ("dark", "light"):
            die(f"Invalid variant mode '{mode}'. Allowed: dark, light.", 2)
        if not isinstance(v, dict):
            die(f"Variant '{mode}' must be a JSON object.", 2)
        nv: dict[str, Any] = {}
        for k in REQUIRED_UI_KEYS:
            if k not in v:
                die(f"Variant '{mode}' is missing required color key '{k}'.", 2)
            nv[k] = normalize_hex(str(v[k]), f"{mode}.{k}")
        ansi = v.get("ansi")
        if not isinstance(ansi, list) or len(ansi) != 16:
            die(f"Variant '{mode}' requires 'ansi' list with exactly 16 hex colors.", 2)
        nv["ansi"] = [normalize_hex(str(c), f"{mode}.ansi[{i}]") for i, c in enumerate(ansi)]
        norm_variants[mode] = nv

    out: dict[str, Any] = {
        "name": name,
        "slug": slug,
        "author": author,
        "contrast_target": contrast_target,
        "variants": norm_variants,
    }
    if "surface" in data and data["surface"] is not None:
        out["surface"] = validate_surface(data["surface"])
    if "wallpapers" in data and data["wallpapers"] is not None:
        out["wallpapers"] = validate_wallpapers(data["wallpapers"])
    return out


# ---------------------------------------------------------------------------
# Asset & SVG validation
# ---------------------------------------------------------------------------


def _check_raster_magic(data: bytes, ext: str, label: str) -> None:
    if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        die(f"{label} does not have a valid PNG header.", 2)
    elif ext in (".jpg", ".jpeg") and not data.startswith(b"\xff\xd8\xff"):
        die(f"{label} does not have a valid JPEG header.", 2)
    elif ext == ".webp" and not (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        die(f"{label} does not have a valid WEBP header.", 2)


_APPLE_PLIST_DOCTYPE = (
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
)


_TERMINAL_COLOR_KEYS = (
    frozenset({"BackgroundColor", "TextColor", "TextBoldColor", "CursorColor", "SelectionColor"})
    | frozenset(TERMINAL_ANSI_KEYS)
)
_TERMINAL_META_KEYS = frozenset(
    {"name", "type", "ProfileCurrentVersion", "UseBrightBold", "FontAntialias"}
)


def validate_terminal_plist_bytes(raw_b: bytes, label: str) -> list[str]:
    """Strict allowlist validator for macOS Terminal.app .terminal XML plists (blocks DTD/comments/PIs/CDATA/exec keys/control chars)."""
    errors: list[str] = []
    try:
        text = raw_b.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"{label} is not valid UTF-8: {exc}"]
    if xt._ANSI_ESCAPE_RE.search(text) or xt._has_forbidden_controls(
        text.replace("\r", "").replace("\n", "").replace("\t", "")
    ):
        return [f"{label} contains disallowed ANSI escape, control, or Unicode format characters"]
    upper = text.upper()
    if "<!ENTITY" in upper:
        return [f"{label} contains forbidden <!ENTITY declaration"]
    doctype_matches = list(re.finditer(r"<!DOCTYPE[^>]*>", text, flags=re.IGNORECASE))
    if "<!DOCTYPE" in upper and not doctype_matches:
        return [f"{label} contains malformed <!DOCTYPE declaration"]
    for m in doctype_matches:
        if "[" in m.group(0) or m.group(0).strip() != _APPLE_PLIST_DOCTYPE:
            return [f"{label} contains disallowed <!DOCTYPE declaration"]
    without_std_doctype = re.sub(re.escape(_APPLE_PLIST_DOCTYPE), "", text)
    if "<!" in without_std_doctype:
        return [f"{label} contains disallowed XML declaration, comment, or CDATA"]
    if "<?" in text:
        pi_check = re.sub(
            r'^\s*<\?xml\s+version=["\']1\.[01]["\'](?:\s+encoding=["\']UTF-8["\'])?\s*\?>',
            "",
            text,
            count=1,
            flags=re.IGNORECASE,
        )
        if "<?" in pi_check:
            return [f"{label} contains forbidden XML processing instruction"]
    try:
        parsed = plistlib.loads(raw_b)
    except Exception as exc:
        return [f"{label} failed plistlib parsing: {exc}"]
    if not isinstance(parsed, dict):
        return [f"{label} plist root must be a dict"]
    allowed_keys = _TERMINAL_COLOR_KEYS | _TERMINAL_META_KEYS
    unknown_keys = sorted(str(k) for k in parsed.keys() if k not in allowed_keys)
    if unknown_keys:
        errors.append(f"{label} contains disallowed Terminal.app keys: {unknown_keys}")
    missing_colors = sorted(k for k in _TERMINAL_COLOR_KEYS if k not in parsed)
    if missing_colors:
        errors.append(f"{label} missing color keys: {missing_colors}")
    for ck in _TERMINAL_COLOR_KEYS:
        if ck in parsed and not isinstance(parsed[ck], bytes):
            errors.append(f"{label} color key '{ck}' must be plist <data> (bytes)")
    if not isinstance(parsed.get("name"), str) or not parsed["name"].strip():
        errors.append(f"{label} missing non-empty string 'name'")
    if parsed.get("type") != "Window Settings":
        errors.append(f"{label} 'type' must be 'Window Settings'")
    ver = parsed.get("ProfileCurrentVersion")
    if isinstance(ver, bool) or not isinstance(ver, (int, float)) or not math.isfinite(float(ver)):
        errors.append(f"{label} 'ProfileCurrentVersion' must be a finite number")
    for bk in ("UseBrightBold", "FontAntialias"):
        if bk in parsed and not isinstance(parsed[bk], bool):
            errors.append(f"{label} '{bk}' must be a boolean")
    str_node = {k: v for k, v in parsed.items() if isinstance(k, str) and isinstance(v, str)}
    xt._scan_json_strings(str_node, label, errors)
    return errors


def validate_tmtheme_plist_bytes(raw_b: bytes, label: str) -> list[str]:
    """Strict allowlist validator for .tmTheme XML plists (blocks entities, custom DTD, comments, extra PIs, CDATA, data/date, non-finite floats, control chars)."""
    errors: list[str] = []
    try:
        text = raw_b.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"{label} is not valid UTF-8: {exc}"]
    if xt._ANSI_ESCAPE_RE.search(text) or xt._has_forbidden_controls(
        text.replace("\r", "").replace("\n", "").replace("\t", "")
    ):
        return [f"{label} contains disallowed ANSI escape, control, or Unicode format characters"]
    upper = text.upper()
    if "<!ENTITY" in upper:
        return [f"{label} contains forbidden <!ENTITY declaration"]
    doctype_matches = list(re.finditer(r"<!DOCTYPE[^>]*>", text, flags=re.IGNORECASE))
    if "<!DOCTYPE" in upper and not doctype_matches:
        return [f"{label} contains malformed <!DOCTYPE declaration"]
    for m in doctype_matches:
        if "[" in m.group(0) or m.group(0).strip() != _APPLE_PLIST_DOCTYPE:
            return [f"{label} contains disallowed <!DOCTYPE declaration"]
    without_std_doctype = re.sub(re.escape(_APPLE_PLIST_DOCTYPE), "", text)
    if "<!" in without_std_doctype:
        return [f"{label} contains disallowed XML declaration, comment, or CDATA"]
    if "<?" in text:
        pi_check = re.sub(
            r'^\s*<\?xml\s+version=["\']1\.[01]["\'](?:\s+encoding=["\']UTF-8["\'])?\s*\?>',
            "",
            text,
            count=1,
            flags=re.IGNORECASE,
        )
        if "<?" in pi_check:
            return [f"{label} contains forbidden XML processing instruction"]
    try:
        parsed = plistlib.loads(raw_b)
    except Exception as exc:
        return [f"{label} failed plistlib parsing: {exc}"]
    if not isinstance(parsed, dict):
        return [f"{label} plist root must be a dict"]
    if not isinstance(parsed.get("name"), str) or not parsed["name"].strip():
        errors.append(f"{label} missing non-empty string 'name'")
    settings = parsed.get("settings")
    if not isinstance(settings, list) or not settings or not all(isinstance(item, dict) for item in settings):
        errors.append(f"{label} 'settings' must be a non-empty list of dicts")

    def _check_types(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if not isinstance(k, str):
                    errors.append(f"{label} non-string key at {path}")
                else:
                    _check_types(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _check_types(item, f"{path}[{idx}]")
        elif isinstance(node, float) and not math.isfinite(node):
            errors.append(f"{label} contains non-finite float value at {path}")
        elif not isinstance(node, (str, int, float, bool)):
            errors.append(f"{label} contains disallowed plist value type {type(node).__name__} at {path}")

    _check_types(parsed, label)
    xt._scan_json_strings(parsed, label, errors)
    return errors


def validate_svg_bytes(data: bytes, label: str) -> list[str]:
    """Strict allowlist SVG validator: <= 512 KiB, UTF-8, no DTD/CDATA/PI/comments, safe shapes only, no dangerous URIs."""
    errors: list[str] = []
    if len(data) > MAX_SVG_BYTES:
        errors.append(f"{label} exceeds {MAX_SVG_BYTES} byte SVG limit ({len(data)} bytes)")
        return errors
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"{label} is not valid UTF-8: {exc}")
        return errors
    if "<!" in text:
        errors.append(f"{label} contains forbidden declaration/comment/CDATA ('<!')")
        return errors
    if "<?" in text:
        # Allow only a leading XML declaration, reject <?xml-stylesheet?> or other PIs.
        pi_check = re.sub(r"^\s*<\?xml\s+version=[\"']1\.[01][\"'](?:\s+encoding=[\"']UTF-8[\"'])?\s*\?>", "", text, count=1, flags=re.IGNORECASE)
        if "<?" in pi_check:
            errors.append(f"{label} contains forbidden XML processing instruction")
            return errors
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        errors.append(f"{label} is malformed XML: {exc}")
        return errors
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        errors.append(f"{label} root element must be <svg xmlns=\"http://www.w3.org/2000/svg\"> (got {root.tag})")
    for elem in root.iter():
        if not elem.tag.startswith("{http://www.w3.org/2000/svg}"):
            errors.append(f"{label} contains element outside SVG namespace: {elem.tag}")
            continue
        local_tag = elem.tag.rsplit("}", 1)[-1].lower()
        if local_tag not in _SVG_ALLOWED_TAGS:
            errors.append(f"{label} contains disallowed SVG element '<{local_tag}>'")
        if elem.text is not None:
            if xt._ANSI_ESCAPE_RE.search(elem.text) or xt._has_forbidden_controls(
                elem.text.replace("\r", "").replace("\n", "").replace("\t", "")
            ):
                errors.append(f"{label} <{local_tag}> text contains disallowed ANSI/control/Cf characters")
        if elem.tail is not None:
            if xt._ANSI_ESCAPE_RE.search(elem.tail) or xt._has_forbidden_controls(
                elem.tail.replace("\r", "").replace("\n", "").replace("\t", "")
            ):
                errors.append(f"{label} <{local_tag}> tail contains disallowed ANSI/control/Cf characters")
        for attr, val in elem.attrib.items():
            local_attr = attr.rsplit("}", 1)[-1].lower()
            if xt._ANSI_ESCAPE_RE.search(val) or xt._has_forbidden_controls(
                val.replace("\r", "").replace("\n", "").replace("\t", "")
            ):
                errors.append(f"{label} attribute '{local_attr}' contains disallowed ANSI/control/Cf characters")
            if _SVG_EVENT_ATTR_RE.match(local_attr):
                errors.append(f"{label} contains forbidden event handler attribute '{local_attr}'")
            if "\\" in val or (local_attr == "style" and "@" in val):
                errors.append(f"{label} contains forbidden escape or @-rule in '{local_attr}'")
            if local_attr == "style":
                for decl in val.split(";"):
                    d = decl.strip()
                    if not d:
                        continue
                    if ":" not in d:
                        errors.append(f"{label} contains malformed CSS declaration in style attribute")
                        break
                    prop, pval = (part.strip() for part in d.split(":", 1))
                    if prop.lower() not in _SVG_ALLOWED_STYLE_PROPS or not _SVG_SAFE_STYLE_VAL_RE.fullmatch(pval):
                        errors.append(f"{label} contains disallowed style property/value '{prop}'")
            if _DANGEROUS_URI_RE.search(val):
                errors.append(f"{label} contains disallowed URI/import in '{local_attr}'")
            elif local_attr == "href" and not re.fullmatch(r"#[A-Za-z0-9._-]+", val.strip()):
                errors.append(f"{label} href must be a local fragment reference (#id), got '{val}'")
    return errors


def validate_asset_file(path: pathlib.Path, label: str, *, for_agy: bool) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if _is_reparse_or_symlink(path):
        return ([f"Refusing symlink asset for {label}: {path}"], warnings)
    if not path.is_file():
        return ([f"Missing asset file for {label}: {path}"], warnings)
    ext = path.suffix.lower()
    allowed = ALLOWED_AGY_ASSET_EXTS if for_agy else ALLOWED_RASTER_EXTS
    if ext not in allowed:
        return ([f"Unsupported asset extension '{ext}' for {label}: {path}"], warnings)
    max_bytes = (
        MAX_SVG_BYTES if ext == ".svg" else (MAX_AGY_RASTER_BYTES if for_agy else MAX_KITTY_RASTER_BYTES)
    )
    try:
        data = _read_bytes_nofollow(path, label, max_bytes=max_bytes)
    except SystemExit:
        return ([f"{label} exceeds {max_bytes} byte limit or failed safe read: {path}"], warnings)
    if ext == ".svg":
        errors.extend(validate_svg_bytes(data, label))
    else:
        try:
            _check_raster_magic(data, ext, label)
        except SystemExit:
            errors.append(f"{label} failed {ext} magic-byte validation: {path}")
        if len(data) > WARN_RASTER_BYTES and not for_agy:
            warnings.append(f"{label} is {len(data) / (1024 * 1024):.2f} MiB (> 4 MiB; may slow GPU upload)")
    return (errors, warnings)


# ---------------------------------------------------------------------------
# WCAG 2.1 Auditing
# ---------------------------------------------------------------------------


def audit_palette_wcag(palette: dict[str, Any], *, require_aaa: bool = False) -> dict[str, Any]:
    enforce_aaa = require_aaa or palette.get("contrast_target") == "aaa"
    hard_threshold = 7.0 if enforce_aaa else 4.5
    hard_label = "AAA" if enforce_aaa else "AA"
    errors: list[str] = []
    warnings: list[str] = []
    results: dict[str, Any] = {}

    for mode, v in palette["variants"].items():
        a = v["ansi"]
        hard_pairs = [
            ("foreground", v["foreground"], "background", v["background"]),
            ("selection_fg", v["selection_fg"], "selection_bg", v["selection_bg"]),
            ("cursor_text", v["cursor_text"], "cursor", v["cursor"]),
            ("foreground", v["foreground"], "panel_bg", v["panel_bg"]),
            ("foreground", v["foreground"], "sidebar_bg", v["sidebar_bg"]),
        ]
        advisory_pairs = [
            ("subtext0", v["subtext0"], "background", v["background"]),
            ("ansi[8]", a[8], "background", v["background"]),
            ("link", v["link"], "background", v["background"]),
        ]
        for idx in (*range(1, 7), *range(9, 15)):
            advisory_pairs.append((f"ansi[{idx}]", a[idx], "background", v["background"]))

        mode_hard: dict[str, Any] = {}
        for fg_name, fg_hex, bg_name, bg_hex in hard_pairs:
            ratio = round(wcag_contrast(fg_hex, bg_hex), 2)
            key = f"{fg_name}_on_{bg_name}"
            mode_hard[key] = {"fg": fg_hex, "bg": bg_hex, "ratio": ratio, "grade": wcag_grade(ratio)}
            if ratio < hard_threshold:
                errors.append(
                    f"WCAG {hard_label} failure ({mode}): {fg_name} ({fg_hex}) on {bg_name} ({bg_hex}) "
                    f"= {ratio:.2f}:1 (< {hard_threshold:.1f}:1)"
                )

        mode_adv: dict[str, Any] = {}
        for fg_name, fg_hex, bg_name, bg_hex in advisory_pairs:
            ratio = round(wcag_contrast(fg_hex, bg_hex), 2)
            key = f"{fg_name}_on_{bg_name}"
            mode_adv[key] = {"fg": fg_hex, "bg": bg_hex, "ratio": ratio, "grade": wcag_grade(ratio)}
            if ratio < 3.0:
                warnings.append(
                    f"Low legibility ({mode}): {fg_name} ({fg_hex}) on {bg_name} ({bg_hex}) = {ratio:.2f}:1 (< 3.0:1)"
                )

        results[mode] = {
            "primary_ratio": mode_hard["foreground_on_background"]["ratio"],
            "primary_grade": mode_hard["foreground_on_background"]["grade"],
            "hard": mode_hard,
            "advisory": mode_adv,
        }

    return {
        "threshold": hard_label,
        "min_ratio": hard_threshold,
        "modes": results,
        "errors": errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------


def build_tmtheme(name: str, author: str, mode: str, v: dict[str, Any]) -> bytes:
    a = v["ansi"]
    scopes = [
        ("Comments", "comment, punctuation.definition.comment", {"foreground": v["subtext0"], "fontStyle": "italic"}),
        ("Strings", "string, string.quoted, string.regexp", {"foreground": a[2]}),
        ("Numbers and Constants", "constant.numeric, constant.language, constant.character, support.constant", {"foreground": a[3]}),
        ("Keywords and Storage", "keyword, storage, storage.type, keyword.control", {"foreground": a[5]}),
        ("Functions and Methods", "entity.name.function, support.function, meta.function-call", {"foreground": a[4]}),
        ("Types and Classes", "entity.name.type, entity.name.class, support.class, support.type", {"foreground": a[6]}),
        ("Variables and Parameters", "variable, variable.parameter, meta.definition.variable", {"foreground": v["foreground"]}),
        ("Attributes and Properties", "entity.other.attribute-name, support.type.property-name, variable.other.property", {"foreground": a[11]}),
        ("Operators and Punctuation", "keyword.operator, punctuation", {"foreground": v["overlay1"]}),
        ("Invalid and Errors", "invalid, invalid.illegal", {"foreground": a[15] if mode == "dark" else v["background"], "background": a[1]}),
        ("Markdown Headings", "markup.heading, entity.name.section", {"foreground": v["accent"], "fontStyle": "bold"}),
        ("Markdown Bold", "markup.bold", {"foreground": v["bold"], "fontStyle": "bold"}),
        ("Markdown Italic", "markup.italic", {"foreground": v["secondary_accent"], "fontStyle": "italic"}),
        ("Markdown Inline Code", "markup.inline.raw, markup.fenced_code", {"foreground": a[6]}),
        ("Markdown Links", "markup.underline.link, string.other.link", {"foreground": v["link"], "fontStyle": "underline"}),
        ("Markdown Quotes", "markup.quote", {"foreground": v["subtext0"], "fontStyle": "italic"}),
        ("Diff Inserted", "markup.inserted, meta.diff.header.to-file", {"foreground": a[2], "background": v["diff_added"]}),
        ("Diff Deleted", "markup.deleted, meta.diff.header.from-file", {"foreground": a[1], "background": v["diff_removed"]}),
        ("Diff Changed", "markup.changed", {"foreground": a[3]}),
        ("Diff Header", "meta.diff, meta.diff.header, meta.diff.range", {"foreground": a[4]}),
    ]
    settings: list[dict[str, Any]] = [
        {
            "settings": {
                "background": v["background"],
                "foreground": v["foreground"],
                "caret": v["cursor"],
                "selection": v["selection_bg"],
                "lineHighlight": v["panel_bg"],
                "invisibles": v["overlay0"],
            }
        }
    ]
    for s_name, s_scope, s_style in scopes:
        settings.append({"name": s_name, "scope": s_scope, "settings": s_style})

    plist_obj = {"name": f"{name} {mode.capitalize()}", "author": author, "settings": settings}
    return plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=False)


def build_agy_desktop_theme(
    name: str,
    slug: str,
    mode: str,
    v: dict[str, Any],
    wallpapers_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    a = v["ansi"]
    if mode == "dark":
        code_fg = a[10]
        home_glow = f"{v['accent']}33"
        border = f"{v['surface1']}99"
        card_border = f"{v['surface1']}B3"
        sidebar_strong = blend_hex(v["sidebar_bg"], "#000000", 0.35)
        card_strong = blend_hex(v["panel_bg"], v["foreground"], 0.06)
        border_strong = f"{v['overlay0']}CC"
        card_border_strong = f"{v['overlay0']}D9"
    else:
        code_fg = v["accent"]
        home_glow = f"{v['accent']}24"
        border = f"{v['overlay0']}33"
        card_border = f"{v['overlay0']}40"
        sidebar_strong = blend_hex(v["sidebar_bg"], "#000000", 0.08)
        card_strong = "#FFFFFF"
        border_strong = f"{v['overlay0']}59"
        card_border_strong = f"{v['overlay0']}6B"

    theme: dict[str, Any] = {
        "id": f"{slug}-{mode}",
        "label": name,
        "mode": mode,
        "seeds": {
            "background": v["background"],
            "foreground": v["foreground"],
            "primary": v["accent"],
            "primaryForeground": v["cursor_text"],
            "codeForeground": code_fg,
            "sidebar": v["sidebar_bg"],
            "card": v["panel_bg"],
            "homeGlow": home_glow,
            "border": border,
            "cardBorder": card_border,
            "link": v["link"],
            "success": a[2],
            "warning": a[3],
            "error": a[1],
            "sidebarStrong": sidebar_strong,
            "cardStrong": card_strong,
            "borderStrong": border_strong,
            "cardBorderStrong": card_border_strong,
        },
        "syntax": {
            "comment": v["subtext0"],
            "punctuation": v["overlay1"],
            "property": a[6],
            "deleted": a[1],
            "inserted": a[2],
            "tag": v["accent"],
            "constant": a[11],
            "number": a[3],
            "string": a[10],
            "attrName": v["secondary_accent"],
            "builtin": a[14],
            "operator": v["overlay1"],
            "variable": v["foreground"],
            "attrValue": a[10],
            "keyword": a[5],
            "function": a[4],
            "className": a[12],
            "regex": a[9],
        },
    }
    if wallpapers_cfg:
        wp_block: dict[str, Any] = {}
        for surf in ALLOWED_AGY_WALLPAPER_SURFACES:
            if surf in wallpapers_cfg:
                entry = wallpapers_cfg[surf]
                wp_block[surf] = {
                    "src": f"assets/{pathlib.PurePosixPath(entry['src']).name}",
                    "rendering": entry["rendering"],
                    "opacity": entry["opacity"],
                }
        if wp_block:
            theme["wallpapers"] = wp_block
    return theme


def build_kitty_conf(
    name: str,
    slug: str,
    mode: str,
    v: dict[str, Any],
    surface: dict[str, Any],
    bg_filename: str | None = None,
) -> str:
    a = v["ansi"]
    safe_name = _sanitize_display(name).replace("\n", " ").replace("\r", " ")
    active_tab_fg = v["cursor_text"]
    if wcag_contrast(active_tab_fg, v["accent"]) < 4.5:
        active_tab_fg = "#FFFFFF" if wcag_contrast("#FFFFFF", v["accent"]) >= wcag_contrast("#000000", v["accent"]) else "#000000"
    inactive_tab_fg = v["subtext0"]
    inactive_tab_bg = v["panel_bg"]
    bg_directive = f"~/.config/kitty/themes/{bg_filename}" if bg_filename else "none"
    dyn_str = "yes" if surface["dynamic_background_opacity"] else "no"

    lines = [
        f"# {safe_name} ({mode}) — generated by theme-craft",
        "",
        "# Core Canvas & Text",
        f"background                {v['background']}",
        f"foreground                {v['foreground']}",
        f"selection_background      {v['selection_bg']}",
        f"selection_foreground      {v['selection_fg']}",
        "",
        "# Cursor & URLs",
        f"cursor                    {v['cursor']}",
        f"cursor_text_color         {v['cursor_text']}",
        f"url_color                 {v['link']}",
        "",
        "# Split Borders",
        f"active_border_color       {v['accent']}",
        f"inactive_border_color     {v['surface1']}",
        f"bell_border_color         {a[3]}",
        "",
        "# Tab Bar",
        f"tab_bar_background        {v['sidebar_bg']}",
        f"tab_bar_margin_color      {v['sidebar_bg']}",
        f"active_tab_foreground     {active_tab_fg}",
        f"active_tab_background     {v['accent']}",
        "active_tab_font_style     bold",
        f"inactive_tab_foreground   {inactive_tab_fg}",
        f"inactive_tab_background   {inactive_tab_bg}",
        "inactive_tab_font_style   normal",
        "",
        "# Search Marks",
        f"mark1_foreground          {v['background']}",
        f"mark1_background          {a[6]}",
        f"mark2_foreground          {v['background']}",
        f"mark2_background          {a[5]}",
        f"mark3_foreground          {v['background']}",
        f"mark3_background          {a[2]}",
        "",
        "# 16 ANSI Colors",
    ]
    for idx, c in enumerate(a):
        lines.append(f"color{idx:<2}                   {c}")
    lines.extend([
        "",
        "# Surface: Wallpaper, Tint, Opacity & Blur",
        f"background_image           {bg_directive}",
        f"background_image_layout    {surface['background_image_layout']}",
        f"background_tint            {surface['background_tint']:.2f}",
        f"background_tint_gaps       {surface['background_tint_gaps']:.2f}",
        f"background_opacity         {surface['background_opacity']:.2f}",
        f"dynamic_background_opacity {dyn_str}",
        f"background_blur            {surface['background_blur']}",
    ])
    return "\n".join(lines) + "\n"


def build_fastfetch_config(
    name: str,
    slug: str,
    *,
    mode_target: str,
    logo_filename: str | None = None,
    terminal_app_logo_type: str = "small",
) -> dict[str, Any]:
    """Build a passive, allowlist-clean Fastfetch profile (Kitty graphics or Terminal.app-safe)."""
    if mode_target == "kitty" and logo_filename:
        logo: dict[str, Any] = {
            "type": "kitty",
            "source": f"~/.config/kitty/themes/{logo_filename}",
            "width": 30,
            "height": 15,
            "padding": {"top": 1, "left": 2, "right": 3},
        }
    else:
        lt = terminal_app_logo_type if mode_target == "terminal-app" else "small"
        logo = {"type": lt, "padding": {"top": 1, "left": 2, "right": 3}}

    return {
        "$schema": "https://github.com/fastfetch-cli/fastfetch/raw/master/doc/json_schema.json",
        "logo": logo,
        "display": {
            "separator": " │ ",
            "key": {"width": 11},
            "color": {
                "title": "cyan",
                "keys": "blue",
                "output": "white",
                "separator": "bright_black",
            },
            "bar": {"char": {"elapsed": "━", "total": "─"}, "width": 10},
            "percent": {"type": 3},
        },
        "modules": [
            {"type": "title", "color": {"user": "cyan", "at": "bright_black", "host": "blue"}},
            {"type": "separator", "string": "─", "outputColor": "bright_black"},
            {"type": "os", "key": "OS    ", "keyColor": "blue"},
            {"type": "kernel", "key": "Kernel", "keyColor": "blue"},
            {"type": "uptime", "key": "Uptime", "keyColor": "blue"},
            {"type": "packages", "key": "Pkgs  ", "keyColor": "blue"},
            {"type": "shell", "key": "Shell ", "keyColor": "cyan"},
            {"type": "de", "key": "DE    ", "keyColor": "cyan"},
            {"type": "wm", "key": "WM    ", "keyColor": "cyan"},
            {"type": "terminal", "key": "Term  ", "keyColor": "magenta"},
            {"type": "terminalfont", "key": "Font  ", "keyColor": "magenta"},
            {"type": "cpu", "key": "CPU   ", "keyColor": "green"},
            {"type": "gpu", "key": "GPU   ", "keyColor": "green"},
            {"type": "memory", "key": "Memory", "keyColor": "yellow"},
            {"type": "disk", "key": "Disk  ", "keyColor": "yellow", "folders": "/"},
            "break",
            {"type": "colors", "paddingLeft": 2, "symbol": "circle"},
        ],
    }


def build_herdr_toml(palette: dict[str, Any]) -> str:
    variants = palette["variants"]
    has_dark = "dark" in variants
    has_light = "light" in variants

    def token_lines(v: dict[str, Any]) -> list[str]:
        a = v["ansi"]
        pairs = (
            ("sidebar_bg", v["sidebar_bg"]),
            ("panel_bg", v["panel_bg"]),
            ("active_row_bg", v["active_row_bg"]),
            ("selection_bg", v["selection_bg"]),
            ("accent", v["accent"]),
            ("surface0", v["surface0"]),
            ("surface1", v["surface1"]),
            ("surface_dim", v["surface_dim"]),
            ("overlay0", v["overlay0"]),
            ("overlay1", v["overlay1"]),
            ("text", v["foreground"]),
            ("subtext0", v["subtext0"]),
            ("mauve", a[5]),
            ("green", a[2]),
            ("yellow", a[3]),
            ("red", a[1]),
            ("blue", a[4]),
            ("teal", a[6]),
            ("peach", v["peach"]),
        )
        return [f'{k} = "{val}"' for k, val in pairs]

    lines: list[str] = ["[theme]"]
    if has_dark and has_light:
        lines.extend([
            'name = "dracula"',
            "auto_switch = true",
            'dark_name = "dracula"',
            'light_name = "catppuccin-latte"',
            "",
            "[theme.custom.dark]",
            *token_lines(variants["dark"]),
            "",
            "[theme.custom.light]",
            *token_lines(variants["light"]),
        ])
    elif has_dark:
        lines.extend([
            'name = "dracula"',
            "auto_switch = false",
            "",
            "[theme.custom]",
            *token_lines(variants["dark"]),
        ])
    else:
        lines.extend([
            'name = "catppuccin-latte"',
            "auto_switch = false",
            "",
            "[theme.custom]",
            *token_lines(variants["light"]),
        ])
    return "\n".join(lines) + "\n"


def build_agy_cli_theme(v: dict[str, Any]) -> str:
    """Self-contained key=value file accepted by `agy /theme import`."""
    lines = [
        f"background = {v['background']}",
        f"foreground = {v['foreground']}",
        f"cursor-color = {v['cursor']}",
        f"cursor-text = {v['cursor_text']}",
        f"selection-background = {v['selection_bg']}",
        f"selection-foreground = {v['selection_fg']}",
    ]
    for idx, c in enumerate(v["ansi"]):
        lines.append(f"palette = {idx}={c}")
    return "\n".join(lines) + "\n"


def build_obsidian_css(palette: dict[str, Any]) -> str:
    slug = palette["slug"]
    safe_name = (
        _sanitize_display(palette["name"])
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("*/", "* /")
        .replace("/*", "/ *")
    )
    blocks = [
        f"/* {safe_name} — Obsidian Theme Snippet (generated by theme-craft) */",
        f"/* Slug: {slug} */",
    ]
    for mode, v in palette["variants"].items():
        selector = ".theme-dark" if mode == "dark" else ".theme-light"
        a = v["ansi"]
        blocks.append(
            f"""
{selector} {{
  --background-primary: {v['background']};
  --background-secondary: {v['sidebar_bg']};
  --background-modifier-hover: {v['surface0']};
  --background-modifier-border: {v['surface1']};
  --text-normal: {v['foreground']};
  --text-muted: {v['subtext0']};
  --text-faint: {v['overlay0']};
  --text-accent: {v['accent']};
  --text-accent-hover: {v['link']};
  --interactive-accent: {v['accent']};
  --interactive-accent-hover: {a[10]};
  --text-selection: {v['selection_bg']};
  --color-red: {a[1]};
  --color-green: {a[2]};
  --color-yellow: {a[3]};
  --color-blue: {a[4]};
  --color-purple: {a[5]};
  --color-cyan: {a[6]};
  --color-orange: {v['peach']};
}}""".lstrip()
        )
    return "\n\n".join(blocks) + "\n"


def generate_terminal_profile(name: str, mode: str, v: dict[str, Any], out_path: pathlib.Path) -> None:
    swift_bin = "/usr/bin/swift" if pathlib.Path("/usr/bin/swift").exists() else shutil.which("swift")
    if not swift_bin:
        die("Swift is required to generate native macOS .terminal profiles.")
    payload = {
        "name": f"{name} {mode.capitalize()}",
        "background": v["background"],
        "foreground": v["foreground"],
        "bold": v["bold"],
        "cursor": v["cursor"],
        "selection": v["selection_bg"],
        "ansi": v["ansi"],
    }
    with tempfile.TemporaryDirectory(prefix="theme-craft-") as tmpdir:
        payload_path = pathlib.Path(tmpdir) / "payload.json"
        payload_path.write_text(json.dumps(payload), encoding="utf-8")
        proc = subprocess.run(
            [swift_bin, "-", str(payload_path), str(out_path)],
            input=SWIFT_TERMINAL_GENERATOR,
            text=True,
            capture_output=True,
            env=_minimal_subprocess_env(),
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            die(f"Swift .terminal generation failed for {out_path.name}: {proc.stderr.strip()}")


def build_guide_md(palette: dict[str, Any], targets: list[str], out_dir: pathlib.Path) -> str:
    today = dt.date.today().isoformat()
    name = palette["name"]
    slug = palette["slug"]
    variants = palette["variants"]
    wp = palette.get("wallpapers", {})

    lines = [
        "---",
        f"created: {today}",
        f"updated: {today}",
        "tags:",
        "  - tools/terminal",
        "  - design/theme",
        f"  - {slug}",
        "status: permanent",
        "---",
        "",
        f"# {_md_escape(name)} Theme Pack",
        "",
        f"Matched theme pack generated by `theme-craft` from canonical `palette.json` (`slug: {slug}`).",
        "",
        "## WCAG 2.1 Primary Contrast",
        "",
        "| Mode | Foreground | Background | Ratio | Grade |",
        "|---|---|---|---|---|",
    ]
    for mode, v in variants.items():
        cr = wcag_contrast(v["foreground"], v["background"])
        lines.append(
            f"| {mode.capitalize()} | `{v['foreground']}` | `{v['background']}` | {cr:.2f}:1 | {wcag_grade(cr)} |"
        )

    if wp:
        lines.extend(["", "## Configured Wallpapers & Logos", ""])
        for k, val in wp.items():
            if isinstance(val, dict):
                lines.append(
                    f"- `{_md_escape(str(k))}`: `{_md_escape(str(val['src']))}` "
                    f"(opacity `{_md_escape(str(val['opacity']))}`, rendering `{_md_escape(str(val['rendering']))}`)"
                )
            else:
                lines.append(f"- `{_md_escape(str(k))}`: `{_md_escape(str(val))}`")

    for mode, v in variants.items():
        lines.extend([
            "",
            f"## {mode.capitalize()} Palette",
            "",
            "| Token | Hex |",
            "|---|---|",
        ])
        for k in REQUIRED_UI_KEYS:
            lines.append(f"| `{k}` | `{v[k]}` |")
        lines.extend([
            "",
            f"### {mode.capitalize()} ANSI 0–15",
            "",
            "| Index | Hex |",
            "|---|---|",
        ])
        for idx, c in enumerate(v["ansi"]):
            lines.append(f"| `{idx}` | `{c}` |")

    lines.extend(["", "## Install & Activation", ""])
    if "antigravity-desktop" in targets:
        lines.extend([
            "### Antigravity Desktop App",
            f"- Copy `antigravity-desktop/{slug}/` to `~/.gemini/config/plugins/{slug}/` (preserving existing `assets/` when incoming pack has none).",
            "- Open **Plugins → Installed → Themes** and click **Apply** (or **Settings → Appearance → Preset**).",
            "",
        ])
    if "kitty" in targets:
        lines.extend([
            "### Kitty Terminal",
            f"- Copy `kitty/{slug}.conf` (+ optional `kitty/{slug}-bg.*`) to `~/.config/kitty/themes/`.",
            "- Managed include block in `~/.config/kitty/kitty.conf` (`# BEGIN_KITTY_THEME_SKILL` / `# END_KITTY_THEME_SKILL`) activates one theme cleanly.",
            "- Hot-reload with `Ctrl+Shift+F5` (or `--reload` on `install`/`tune`/`revert`).",
            "",
        ])
    if "fastfetch" in targets:
        lines.extend([
            "### Fastfetch (Kitty + macOS Terminal.app Parity)",
            f"- Kitty: `fastfetch/{slug}-fastfetch.jsonc` (+ optional `fastfetch/{slug}-logo.*`) syncs to `~/.config/fastfetch/config.jsonc`.",
            f"- macOS Terminal.app: `fastfetch/{slug}-terminal-app.jsonc` syncs to `~/.config/fastfetch/terminal-app.jsonc` (Terminal.app-safe logo, matched ANSI colors).",
            "",
        ])
    if "herdr-desktop" in targets:
        lines.extend([
            "### Herdr Desktop (`Herdr.app`)",
            f"- Copy `herdr-desktop/{slug}-*.json` to `~/.config/herdr-app/themes/`.",
            "- Merge `herdr-desktop/settings-snippet.json` into `~/.config/herdr-app/settings.json`.",
            "",
        ])
    if "herdr-tui" in targets:
        lines.extend([
            "### Herdr TUI",
            "- Merge `herdr/herdr-theme-snippet.toml` into `~/.config/herdr/config.toml`.",
            "- Reload live with `herdr server reload-config`.",
            "",
        ])
    if "terminal-app" in targets:
        lines.extend([
            "### macOS Terminal.app",
            "- Double-click or import files in `terminal-app/*.terminal`.",
            "- Paired Fastfetch launches via `fastfetch --config ~/.config/fastfetch/terminal-app.jsonc`.",
            "",
        ])
    if "agy" in targets:
        lines.append("### Antigravity CLI (`agy`)")
        for mode in variants:
            lines.append(f"- `/theme import {_md_escape(str(out_dir / 'agy' / f'{slug}-{mode}'))}`")
        lines.append("")
    if "codex" in targets:
        lines.extend([
            "### Codex CLI",
            f"- Copy `codex/{slug}-*.tmTheme` to `~/.codex/themes/` and select via `/theme`.",
            "",
        ])
    if "claude-code" in targets:
        lines.extend([
            "### Claude Code",
            f"- Copy `claude-code/{slug}-*.json` to `~/.claude/themes/` and select via `/theme` or `/config`.",
            "",
        ])
    if "obsidian" in targets:
        lines.extend([
            "### Obsidian",
            f"- Copy `obsidian/{slug}.css` to `.obsidian/snippets/` and enable it in Settings → Appearance → CSS snippets.",
            "",
        ])
    if "device-wallpapers" in targets:
        lines.extend([
            "### Desktop & Phone Wallpapers (Save-Only)",
            f"- Saved to `~/Downloads/Wallpaper/{slug}/` (`%USERPROFILE%\\Downloads\\Wallpaper\\{slug}\\` on Windows). Never auto-applied.",
            "- Set manually for Desktop Home/Lock Screen and Phone Home/Lock Screen.",
            "",
        ])
    if "vscode" in targets:
        lines.extend([
            "### VS Code",
            f"- Installed to `~/.vscode/extensions/theme-craft-{slug}/`; select via **Color Theme** picker.",
            "",
        ])
    if "kde-plasma" in targets:
        lines.extend([
            "### KDE Plasma (Linux)",
            f"- Installed to `~/.local/share/color-schemes/{xt.kde_scheme_filename(name, slug)}` and applied via `plasma-apply-colorscheme`.",
            "",
        ])
    if "vim" in targets:
        lines.extend([
            "### Vim",
            f"- Installed to `~/.vim/colors/{slug}.vim`; activate with `:colorscheme {slug}`.",
            "",
        ])
    if "joplin" in targets:
        lines.extend([
            "### Joplin Desktop",
            "- Installed to `~/.config/joplin-desktop/userchrome.css` and `userstyle.css` (with backups). Restart Joplin to refresh.",
            "",
        ])
    if "starship" in targets:
        lines.extend([
            "### Starship Prompt",
            f"- Merged `[palettes.{slug}]` and `palette = \"{slug}\"` into `~/.config/starship.toml` (with backup).",
            "",
        ])
    if "btop" in targets:
        lines.extend([
            "### btop",
            f"- Installed to `~/.config/btop/themes/{slug}.theme`; select in btop Options → Color theme.",
            "",
        ])
    if "bat" in targets:
        lines.extend([
            "### bat",
            f"- Installed to `~/.config/bat/themes/{slug}-*.tmTheme` (`%APPDATA%\\bat\\themes\\` on Windows) and rebuilt cache via `bat cache --build`.",
            "",
        ])
    if "windows-terminal" in targets:
        lines.extend([
            "### Windows Terminal (Windows)",
            f"- Merged `{slug}` color scheme(s) (+ optional wallpaper & opacity) into `%LOCALAPPDATA%\\Packages\\Microsoft.WindowsTerminal*\\LocalState\\settings.json` with exclusive backup.",
            f"- Revert anytime with `revert --target windows-terminal --apply --confirm`.",
            "",
        ])
    if "notepad-plus-plus" in targets:
        lines.extend([
            "### Notepad++ (Windows)",
            f"- Installed to `%APPDATA%\\Notepad++\\themes\\{slug}.xml` (strict XML, never edits `config.xml`). Select in Settings → Style Configurator.",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def _resolve_pack_asset_source(rel_ref: str, search_roots: list[pathlib.Path], label: str) -> pathlib.Path:
    for root in search_roots:
        candidate = root / rel_ref
        if _is_reparse_or_symlink(candidate):
            die(f"Refusing symlink asset for {label}: {candidate}", 2)
        if candidate.is_file():
            ensure_contained_non_symlink(candidate, root, label)
            return candidate
    die(f"Referenced asset not found for {label}: '{rel_ref}' (searched: {[str(r) for r in search_roots]})", 2)
    return search_roots[0]  # unreachable


# ---------------------------------------------------------------------------
# Subcommand: generate
# ---------------------------------------------------------------------------


def cmd_generate(args: argparse.Namespace) -> int:
    palette_path = pathlib.Path(args.palette).expanduser()
    if _is_reparse_or_symlink(palette_path):
        die(f"Refusing symlink palette file: {palette_path}", 2)
    palette_path = palette_path.resolve()
    if not palette_path.is_file():
        die(f"Palette file not found: {palette_path}", 2)
    try:
        raw = xt._json_loads_no_dups(_read_text_nofollow(palette_path, "palette.json"))
    except Exception as exc:
        die(f"Invalid JSON in palette.json ({palette_path}): {exc}", 2)
    palette = validate_palette(raw)
    auto_list: list[str] | None = None
    if "auto" in [t.strip().lower() for t in args.targets.split(",") if t.strip()]:
        home, kitty_dir, ff_dir = _resolve_dirs(args)
        wallpaper_dir = _resolve_wallpaper_dir(args, home)
        detected = detect_installed_targets(
            home, kitty_dir, ff_dir, wallpaper_dir=wallpaper_dir, custom_home=bool(getattr(args, "home", None))
        )
        auto_list = [k for k, info in detected.items() if info["detected"] and k != "obsidian"]
    targets = parse_targets(args.targets, for_generate=True, auto_targets=auto_list)
    if args.out:
        if _has_forbidden_chars(str(args.out)):
            die("--out contains disallowed control or format characters.", 2)
        out_dir = pathlib.Path(args.out).expanduser()
        if _is_reparse_or_symlink(out_dir):
            die(f"Refusing symlink output directory: {out_dir}", 2)
        out_dir = out_dir.resolve()
    else:
        home_g, _, _ = _resolve_dirs(args)
        out_base = _resolve_output_dir(args, home_g)
        out_dir = out_base / palette["slug"]
        if _is_reparse_or_symlink(out_dir):
            die(f"Refusing symlink output directory: {out_dir}", 2)
        _reject_symlink_chain(out_base, out_dir, "output directory")
        out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    search_roots = [palette_path.parent]
    if out_dir != palette_path.parent:
        search_roots.append(out_dir)

    name = palette["name"]
    slug = palette["slug"]
    author = palette["author"]
    variants = palette["variants"]
    surface = palette.get("surface") or dict(DEFAULT_SURFACE)
    wallpapers = palette.get("wallpapers") or {}
    primary_mode = "dark" if "dark" in variants else next(iter(variants))

    # Validate any referenced assets upfront before creating output files.
    resolved_assets: dict[str, pathlib.Path] = {}
    for surf in ALLOWED_AGY_WALLPAPER_SURFACES:
        if surf in wallpapers and "antigravity-desktop" in targets:
            src_p = _resolve_pack_asset_source(wallpapers[surf]["src"], search_roots, f"wallpapers.{surf}")
            errs, _ = validate_asset_file(src_p, f"wallpapers.{surf}", for_agy=True)
            if errs:
                die("; ".join(errs), 2)
            resolved_assets[surf] = src_p

    kitty_bg_src: pathlib.Path | None = None
    kitty_bg_name: str | None = None
    if wallpapers.get("kitty_bg") and "kitty" in targets:
        kitty_bg_src = _resolve_pack_asset_source(wallpapers["kitty_bg"], search_roots, "wallpapers.kitty_bg")
        errs, _ = validate_asset_file(kitty_bg_src, "wallpapers.kitty_bg", for_agy=False)
        if errs:
            die("; ".join(errs), 2)
        kitty_bg_name = f"{slug}-bg{kitty_bg_src.suffix.lower()}"

    ff_logo_src: pathlib.Path | None = None
    ff_logo_name: str | None = None
    if wallpapers.get("fastfetch_logo") and "fastfetch" in targets:
        ff_logo_src = _resolve_pack_asset_source(
            wallpapers["fastfetch_logo"], search_roots, "wallpapers.fastfetch_logo"
        )
        errs, _ = validate_asset_file(ff_logo_src, "wallpapers.fastfetch_logo", for_agy=False)
        if errs:
            die("; ".join(errs), 2)
        ff_logo_name = f"{slug}-logo{ff_logo_src.suffix.lower()}"

    wt_bg_src: pathlib.Path | None = None
    wt_bg_name: str | None = None
    wt_bg_ref = wallpapers.get("wt_bg") or wallpapers.get("kitty_bg")
    if wt_bg_ref and "windows-terminal" in targets:
        wt_bg_src = _resolve_pack_asset_source(wt_bg_ref, search_roots, "wallpapers.wt_bg")
        errs, _ = validate_asset_file(wt_bg_src, "wallpapers.wt_bg", for_agy=False)
        if errs:
            die("; ".join(errs), 2)
        wt_bg_name = f"{slug}-bg{wt_bg_src.suffix.lower()}"

    device_wp_srcs: dict[str, tuple[pathlib.Path, str]] = {}
    if "device-wallpapers" in targets:
        for dsurf in xt.DEVICE_WALLPAPER_SURFACES:
            if wallpapers.get(dsurf):
                dp = _resolve_pack_asset_source(wallpapers[dsurf], search_roots, f"wallpapers.{dsurf}")
                errs, _ = validate_asset_file(dp, f"wallpapers.{dsurf}", for_agy=False)
                if errs:
                    die("; ".join(errs), 2)
                fname = f"{slug}-{xt.DEVICE_WALLPAPER_FILENAMES[dsurf]}{dp.suffix.lower()}"
                device_wp_srcs[dsurf] = (dp, fname)

    dest_palette = (out_dir / "palette.json").resolve()
    if dest_palette != palette_path:
        atomic_write_text(dest_palette, json.dumps(palette, indent=2) + "\n", default_mode=0o644)

    created: list[pathlib.Path] = [dest_palette]
    skipped: list[str] = []

    if "antigravity-desktop" in targets:
        agy_root = out_dir / "antigravity-desktop" / slug
        agy_themes = agy_root / "themes"
        agy_themes.mkdir(parents=True, exist_ok=True)
        plugin_meta = {"name": slug, "description": f"{name} UI theme pack generated by theme-craft."}
        pj = agy_root / "plugin.json"
        atomic_write_text(pj, json.dumps(plugin_meta, indent=2) + "\n", default_mode=0o644)
        created.append(pj)
        if resolved_assets:
            assets_dst = agy_root / "assets"
            assets_dst.mkdir(parents=True, exist_ok=True)
            copied_by_name: dict[str, pathlib.Path] = {}
            for surf, src_p in resolved_assets.items():
                dst_p = assets_dst / src_p.name
                if dst_p.name in copied_by_name:
                    if copied_by_name[dst_p.name].resolve() != src_p.resolve():
                        die(
                            f"Asset basename collision for '{dst_p.name}' between {copied_by_name[dst_p.name]} and {src_p}. Use unique filenames.",
                            2,
                        )
                    continue
                if src_p.resolve() != dst_p.resolve():
                    safe_copy_file(src_p, dst_p, max_bytes=MAX_AGY_RASTER_BYTES)
                copied_by_name[dst_p.name] = src_p
                created.append(dst_p)
        agy_wp = {s: wallpapers[s] for s in ALLOWED_AGY_WALLPAPER_SURFACES if s in resolved_assets}
        for mode, v in variants.items():
            tf = agy_themes / f"{slug}-{mode}.json"
            atomic_write_text(
                tf,
                json.dumps(build_agy_desktop_theme(name, slug, mode, v, agy_wp or None), indent=2) + "\n",
                default_mode=0o644,
            )
            created.append(tf)

    if "kitty" in targets:
        k_dir = out_dir / "kitty"
        k_dir.mkdir(parents=True, exist_ok=True)
        if kitty_bg_src and kitty_bg_name:
            bg_dst = k_dir / kitty_bg_name
            if kitty_bg_src.resolve() != bg_dst.resolve():
                safe_copy_file(kitty_bg_src, bg_dst, max_bytes=MAX_KITTY_RASTER_BYTES)
            created.append(bg_dst)
        for mode, v in variants.items():
            conf_text = build_kitty_conf(name, slug, mode, v, surface, kitty_bg_name)
            kp = k_dir / f"{slug}-{mode}.conf"
            atomic_write_text(kp, conf_text, default_mode=0o644)
            created.append(kp)
        primary_conf = k_dir / f"{slug}.conf"
        atomic_write_text(
            primary_conf,
            build_kitty_conf(name, slug, primary_mode, variants[primary_mode], surface, kitty_bg_name),
            default_mode=0o644,
        )
        created.append(primary_conf)

    if "fastfetch" in targets:
        ff_dir = out_dir / "fastfetch"
        ff_dir.mkdir(parents=True, exist_ok=True)
        if ff_logo_src and ff_logo_name:
            logo_dst = ff_dir / ff_logo_name
            if ff_logo_src.resolve() != logo_dst.resolve():
                safe_copy_file(ff_logo_src, logo_dst, max_bytes=MAX_KITTY_RASTER_BYTES)
            created.append(logo_dst)
        ff_kitty_obj = build_fastfetch_config(name, slug, mode_target="kitty", logo_filename=ff_logo_name)
        ff_kitty_path = ff_dir / f"{slug}-fastfetch.jsonc"
        atomic_write_text(ff_kitty_path, json.dumps(ff_kitty_obj, indent=2) + "\n", default_mode=0o644)
        created.append(ff_kitty_path)

        term_logo_type = str(wallpapers.get("terminal_app_logo_type", "small"))
        ff_term_obj = build_fastfetch_config(
            name, slug, mode_target="terminal-app", terminal_app_logo_type=term_logo_type
        )
        ff_term_path = ff_dir / f"{slug}-terminal-app.jsonc"
        atomic_write_text(ff_term_path, json.dumps(ff_term_obj, indent=2) + "\n", default_mode=0o644)
        created.append(ff_term_path)

    if "herdr-desktop" in targets:
        hd_dir = out_dir / "herdr-desktop"
        hd_dir.mkdir(parents=True, exist_ok=True)
        for mode, v in variants.items():
            p = hd_dir / f"{slug}-{mode}.json"
            payload = {
                "background": v["background"],
                "foreground": v["foreground"],
                "selection": v["selection_bg"],
                "cursor": v["cursor"],
                "ansi": v["ansi"],
                "colors": {
                    "accent": v["accent"],
                    "surface": v["panel_bg"],
                    "border": v["surface1"],
                    "bold": v["bold"],
                },
            }
            atomic_write_text(p, json.dumps(payload, indent=2) + "\n", default_mode=0o644)
            created.append(p)
        snippet_theme: Any = (
            {m: f"{slug}-{m}" for m in ("dark", "light") if m in variants}
            if len(variants) == 2
            else f"{slug}-{next(iter(variants))}"
        )
        sp = hd_dir / "settings-snippet.json"
        atomic_write_text(sp, json.dumps({"theme": snippet_theme}, indent=2) + "\n", default_mode=0o644)
        created.append(sp)

    if "herdr-tui" in targets:
        ht_dir = out_dir / "herdr"
        ht_dir.mkdir(parents=True, exist_ok=True)
        tp = ht_dir / "herdr-theme-snippet.toml"
        atomic_write_text(tp, build_herdr_toml(palette), default_mode=0o644)
        created.append(tp)

    if "terminal-app" in targets:
        if not _is_macos():
            skipped.append("terminal-app (skipped on non-macOS host)")
        else:
            t_dir = out_dir / "terminal-app"
            t_dir.mkdir(parents=True, exist_ok=True)
            for mode, v in variants.items():
                tp = t_dir / f"{title_filename_stem(name, mode)}.terminal"
                generate_terminal_profile(name, mode, v, tp)
                created.append(tp)

    if "agy" in targets:
        a_dir = out_dir / "agy"
        a_dir.mkdir(parents=True, exist_ok=True)
        for mode, v in variants.items():
            ap = a_dir / f"{slug}-{mode}"
            atomic_write_text(ap, build_agy_cli_theme(v), default_mode=0o644)
            created.append(ap)

    if "codex" in targets:
        c_dir = out_dir / "codex"
        c_dir.mkdir(parents=True, exist_ok=True)
        for mode, v in variants.items():
            cp = c_dir / f"{slug}-{mode}.tmTheme"
            atomic_write_bytes(cp, build_tmtheme(name, author, mode, v), default_mode=0o644)
            created.append(cp)

    if "claude-code" in targets:
        cc_dir = out_dir / "claude-code"
        cc_dir.mkdir(parents=True, exist_ok=True)
        for mode, v in variants.items():
            a = v["ansi"]
            cc_payload = {
                "name": f"{name} {mode.capitalize()}",
                "base": mode,
                "overrides": {
                    "claude": v["accent"],
                    "error": a[1],
                    "success": a[2],
                    "warning": a[3],
                    "text": v["foreground"],
                    "secondaryText": v["subtext0"],
                    "permission": a[3],
                    "suggestion": a[6],
                    "diffAdded": v["diff_added"],
                    "diffRemoved": v["diff_removed"],
                    "bashBorder": a[6],
                },
            }
            ccp = cc_dir / f"{slug}-{mode}.json"
            atomic_write_text(ccp, json.dumps(cc_payload, indent=2) + "\n", default_mode=0o644)
            created.append(ccp)

    if "obsidian" in targets:
        o_dir = out_dir / "obsidian"
        o_dir.mkdir(parents=True, exist_ok=True)
        op = o_dir / f"{slug}.css"
        atomic_write_text(op, build_obsidian_css(palette), default_mode=0o644)
        created.append(op)

    if "device-wallpapers" in targets:
        if device_wp_srcs:
            dw_dir = out_dir / "device-wallpapers"
            dw_dir.mkdir(parents=True, exist_ok=True)
            for dsurf, (src_p, fname) in device_wp_srcs.items():
                dst_p = dw_dir / fname
                if src_p.resolve() != dst_p.resolve():
                    safe_copy_file(src_p, dst_p, max_bytes=MAX_KITTY_RASTER_BYTES)
                created.append(dst_p)
        else:
            skipped.append("device-wallpapers (no desktop_home/desktop_lock/phone_home/phone_lock configured)")

    if "vscode" in targets:
        vs_root = out_dir / "vscode" / f"theme-craft-{slug}"
        vs_themes = vs_root / "themes"
        vs_themes.mkdir(parents=True, exist_ok=True)
        pkg_p = vs_root / "package.json"
        atomic_write_text(
            pkg_p, json.dumps(xt.build_vscode_package_json(name, slug, author, variants), indent=2) + "\n", default_mode=0o644
        )
        created.append(pkg_p)
        for mode, v in variants.items():
            vt_p = vs_themes / f"{slug}-{mode}.json"
            atomic_write_text(
                vt_p, json.dumps(xt.build_vscode_theme_json(name, mode, v), indent=2) + "\n", default_mode=0o644
            )
            created.append(vt_p)

    if "kde-plasma" in targets:
        kp_dir = out_dir / "kde-plasma"
        kp_dir.mkdir(parents=True, exist_ok=True)
        kp_p = kp_dir / xt.kde_scheme_filename(name, slug)
        atomic_write_text(
            kp_p, xt.build_kde_plasma_colors(name, slug, primary_mode, variants[primary_mode], hex_to_rgb), default_mode=0o644
        )
        created.append(kp_p)

    if "vim" in targets:
        vm_dir = out_dir / "vim"
        vm_dir.mkdir(parents=True, exist_ok=True)
        vm_p = vm_dir / f"{slug}.vim"
        atomic_write_text(
            vm_p, xt.build_vim_colorscheme(name, slug, primary_mode, variants[primary_mode]), default_mode=0o644
        )
        created.append(vm_p)

    if "joplin" in targets:
        jp_dir = out_dir / "joplin"
        jp_dir.mkdir(parents=True, exist_ok=True)
        uc, us = xt.build_joplin_css(name, slug, variants[primary_mode])
        uc_p = jp_dir / "userchrome.css"
        us_p = jp_dir / "userstyle.css"
        atomic_write_text(uc_p, uc, default_mode=0o644)
        atomic_write_text(us_p, us, default_mode=0o644)
        created.extend([uc_p, us_p])

    if "starship" in targets:
        ss_dir = out_dir / "starship"
        ss_dir.mkdir(parents=True, exist_ok=True)
        ss_p = ss_dir / f"{slug}-palette.toml"
        atomic_write_text(ss_p, xt.build_starship_palette_toml(slug, variants[primary_mode]), default_mode=0o644)
        created.append(ss_p)

    if "btop" in targets:
        bt_dir = out_dir / "btop"
        bt_dir.mkdir(parents=True, exist_ok=True)
        bt_p = bt_dir / f"{slug}.theme"
        atomic_write_text(bt_p, xt.build_btop_theme(name, slug, variants[primary_mode]), default_mode=0o644)
        created.append(bt_p)

    if "bat" in targets:
        ba_dir = out_dir / "bat"
        ba_dir.mkdir(parents=True, exist_ok=True)
        for mode, v in variants.items():
            ba_p = ba_dir / f"{slug}-{mode}.tmTheme"
            atomic_write_bytes(ba_p, build_tmtheme(name, author, mode, v), default_mode=0o644)
            created.append(ba_p)

    if "windows-terminal" in targets:
        wt_dir = out_dir / "windows-terminal"
        wt_dir.mkdir(parents=True, exist_ok=True)
        wt_schemes = xt.build_windows_terminal_schemes(name, slug, variants)
        wt_scheme_p = wt_dir / f"{slug}-scheme.json"
        atomic_write_text(wt_scheme_p, json.dumps(wt_schemes, indent=2) + "\n", default_mode=0o644)
        created.append(wt_scheme_p)
        if wt_bg_src is not None and wt_bg_name is not None:
            wt_bg_dst = wt_dir / wt_bg_name
            if wt_bg_src.resolve() != wt_bg_dst.resolve():
                safe_copy_file(wt_bg_src, wt_bg_dst, max_bytes=MAX_KITTY_RASTER_BYTES)
            created.append(wt_bg_dst)

    if "notepad-plus-plus" in targets:
        npp_dir = out_dir / "notepad-plus-plus"
        npp_dir.mkdir(parents=True, exist_ok=True)
        npp_p = npp_dir / f"{slug}.xml"
        atomic_write_text(npp_p, xt.build_notepad_pp_xml(name, slug, variants[primary_mode]), default_mode=0o644)
        created.append(npp_p)

    guide_path = (out_dir / f"{name} Theme Pack.md").resolve()
    if not guide_path.is_relative_to(out_dir):
        die(f"Refusing to write guide outside output directory: {guide_path}", 2)
    atomic_write_text(guide_path, build_guide_md(palette, targets, out_dir), default_mode=0o644)
    created.append(guide_path)

    rel_files = [str(p.relative_to(out_dir)) for p in created]
    human = [f"Generated {len(created)} files in {out_dir}"]
    for p in created:
        human.append(f"  {p.relative_to(out_dir)} ({p.stat().st_size} B)")
    for s in skipped:
        human.append(f"  [SKIP] {s}")
    _emit_output(
        {"action": "generate", "out_dir": str(out_dir), "slug": slug, "targets": targets, "files": rel_files, "skipped": skipped},
        human,
        args.json,
    )
    return 0


# ---------------------------------------------------------------------------
# Subcommand: validate
# ---------------------------------------------------------------------------


def _extract_single_theme_asset_name(raw_ref: str, label: str) -> str | None:
    """For '~/.config/kitty/themes/<single_name>', return <single_name> strictly rejecting traversal/nesting."""
    prefix = "~/.config/kitty/themes/"
    if not raw_ref.startswith(prefix):
        return None
    rest = raw_ref[len(prefix):]
    if not rest or "/" in rest or "\\" in rest or ".." in rest or _has_forbidden_chars(rest):
        return ""
    if not _SAFE_THEME_ASSET_NAME_RE.fullmatch(rest):
        return ""
    return rest


def _validate_fastfetch_pack_file(
    ff_path: pathlib.Path, pack_dir: pathlib.Path, errors: list[str], warnings: list[str]
) -> None:
    text = _read_text_nofollow(ff_path, str(ff_path.name))
    try:
        parsed = kctl.parse_jsonc(text)
    except kctl.ThemeError as exc:
        errors.append(f"Fastfetch JSONC invalid ({ff_path.relative_to(pack_dir)}): {exc}")
        return
    if not isinstance(parsed, dict):
        errors.append(f"Fastfetch JSONC root must be an object ({ff_path.relative_to(pack_dir)})")
        return

    kctl._scan_json_strings(parsed, str(ff_path.name), errors)

    modules = parsed.get("modules")
    if modules is not None:
        if not isinstance(modules, list):
            errors.append(f"Fastfetch 'modules' must be a list ({ff_path.name})")
        else:
            for idx, mod in enumerate(modules):
                m_type = mod if isinstance(mod, str) else (mod.get("type") if isinstance(mod, dict) else None)
                if not isinstance(m_type, str) or m_type.lower() not in kctl.ALLOWED_FASTFETCH_MODULE_TYPES:
                    errors.append(f"Disallowed Fastfetch module[{idx}] '{m_type}' in {ff_path.name}")

    is_terminal_app = ff_path.name.endswith("-terminal-app.jsonc")
    logo = parsed.get("logo")
    if isinstance(logo, str):
        logo_s = logo.strip()
        if (
            _has_forbidden_chars(logo)
            or ".." in logo_s
            or "/" in logo_s
            or "\\" in logo_s
            or "://" in logo_s
            or logo_s.startswith("~")
            or "." in logo_s
            or (logo_s and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", logo_s))
        ):
            errors.append(f"Disallowed Fastfetch string logo path in {ff_path.name}: {logo}")
    elif isinstance(logo, dict):
        raw_type = logo.get("type", "")
        if not isinstance(raw_type, str):
            errors.append(f"Disallowed Fastfetch logo.type '{raw_type}' in {ff_path.name}")
            return
        l_type = raw_type.strip().lower()
        if l_type not in kctl.ALLOWED_FASTFETCH_LOGO_TYPES:
            errors.append(f"Disallowed Fastfetch logo.type '{l_type}' in {ff_path.name}")
        elif l_type in kctl.ASCII_LOGO_TYPES:
            errors.append(f"Fastfetch logo.type '{l_type}' is not supported in {ff_path.name}")
        if is_terminal_app and l_type not in ALLOWED_TERMINAL_APP_LOGO_TYPES:
            errors.append(
                f"Terminal.app Fastfetch {ff_path.name} must use logo.type in {sorted(ALLOWED_TERMINAL_APP_LOGO_TYPES)} (got '{l_type}')"
            )
        src = logo.get("source")
        if src is not None:
            if not isinstance(src, str):
                errors.append(f"Fastfetch logo.source must be a string in {ff_path.name}")
            elif src.strip():
                s_val = src.strip()
                if l_type in ("small", "builtin", "none"):
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s_val):
                        errors.append(f"Disallowed Fastfetch {l_type} logo.source in {ff_path.name}: {src}")
                elif (
                    l_type in kctl.RASTER_LOGO_TYPES
                    or "/" in s_val
                    or "\\" in s_val
                    or s_val.startswith("~")
                    or "." in s_val
                ):
                    single = _extract_single_theme_asset_name(s_val, f"{ff_path.name} logo.source")
                    if not single:
                        errors.append(
                            f"Fastfetch logo.source must be a single safe filename under ~/.config/kitty/themes/ in {ff_path.name}: {src}"
                        )
                    else:
                        expected = pack_dir / "fastfetch" / single
                        a_errs, a_warns = validate_asset_file(expected, f"{ff_path.name} logo.source", for_agy=False)
                        errors.extend(a_errs)
                        warnings.extend(a_warns)
                elif l_type in ("", "auto") and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s_val):
                    errors.append(f"Disallowed Fastfetch {l_type or 'auto'} logo.source in {ff_path.name}: {src}")


def validate_agy_desktop_plugin_tree(pdir: pathlib.Path) -> tuple[list[str], list[str]]:
    """Strict allowlist for theme-only Antigravity Desktop plugins (PI-ADV-R2-01).

    Permits only plugin.json (name/description only), themes/*.json, and assets/<allowed_ext>.
    Returns (errors, allowlisted_rel_files).
    """
    errors: list[str] = []
    rel_files: list[str] = []
    if _is_reparse_or_symlink(pdir) or not pdir.is_dir():
        return ([f"Refusing symlink/missing Antigravity Desktop plugin dir: {pdir.name}"], [])

    for dirpath, dirnames, filenames in os.walk(pdir, followlinks=False):
        dp = pathlib.Path(dirpath)
        rel_dp = dp.relative_to(pdir)
        keep_dirs: list[str] = []
        for dname in list(dirnames):
            child = dp / dname
            if _is_reparse_or_symlink(child):
                errors.append(f"Refusing symlink directory in plugin {pdir.name}: {child.relative_to(pdir)}")
            elif rel_dp != pathlib.Path(".") or dname not in ("themes", "assets"):
                errors.append(f"Disallowed directory in Antigravity Desktop theme plugin {pdir.name}: {child.relative_to(pdir)}")
            else:
                keep_dirs.append(dname)
        dirnames[:] = keep_dirs
        for fname in filenames:
            child = dp / fname
            rel_f = child.relative_to(pdir).as_posix()
            if _is_reparse_or_symlink(child):
                errors.append(f"Refusing symlink file in plugin {pdir.name}: {rel_f}")
            elif rel_f == "plugin.json":
                rel_files.append(rel_f)
            elif rel_dp == pathlib.Path("themes") and fname.lower().endswith(".json"):
                rel_files.append(rel_f)
            elif rel_dp == pathlib.Path("assets") and child.suffix.lower() in ALLOWED_AGY_ASSET_EXTS:
                rel_files.append(rel_f)
            else:
                errors.append(f"Disallowed non-theme file in Antigravity Desktop plugin {pdir.name}: {rel_f}")

    pj = pdir / "plugin.json"
    if _is_reparse_or_symlink(pj) or not pj.is_file():
        errors.append(f"Antigravity Desktop missing/symlink plugin.json in {pdir.name}")
        return (errors, [])
    try:
        meta = xt._json_loads_no_dups(_read_text_nofollow(pj, f"{pdir.name}/plugin.json"))
    except Exception as exc:
        errors.append(f"Antigravity Desktop plugin.json invalid JSON in {pdir.name}: {exc}")
        return (errors, [])
    if not isinstance(meta, dict):
        errors.append(f"Antigravity Desktop plugin.json root must be an object in {pdir.name}")
        return (errors, [])
    extra_keys = set(meta.keys()) - {"name", "description"}
    if extra_keys:
        errors.append(f"Antigravity Desktop plugin.json contains disallowed keys in {pdir.name}: {sorted(extra_keys)}")
    for req in ("name", "description"):
        val = meta.get(req)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"Antigravity Desktop plugin.json missing '{req}' in {pdir.name}")
        elif _has_forbidden_chars(val):
            errors.append(f"Antigravity Desktop plugin.json '{req}' contains forbidden control/Cf chars in {pdir.name}")
    theme_rels = [r for r in rel_files if r.startswith("themes/")]
    if not theme_rels:
        errors.append(f"Antigravity Desktop missing themes/*.json in {pdir.name}")
    for tf_rel in theme_rels:
        tf = pdir / tf_rel
        try:
            t_obj = xt._json_loads_no_dups(_read_text_nofollow(tf, f"{pdir.name}/{tf_rel}"))
        except Exception as exc:
            errors.append(f"Antigravity Desktop theme {tf_rel} invalid JSON: {exc}")
            continue
        if not isinstance(t_obj, dict):
            errors.append(f"Antigravity Desktop theme {tf_rel} root must be an object")
            continue
        xt._scan_json_strings(t_obj, tf_rel, errors)
    return (errors, sorted(rel_files))


def cmd_validate(args: argparse.Namespace) -> int:
    pack_dir_raw = pathlib.Path(args.dir).expanduser()
    if _is_reparse_or_symlink(pack_dir_raw):
        die(f"Refusing symlink pack directory: {pack_dir_raw}", 2)
    pack_dir = pack_dir_raw.resolve()
    if not pack_dir.is_dir():
        die(f"Directory not found: {pack_dir}", 2)

    errors: list[str] = []
    warnings: list[str] = []
    checks_run = 0
    wcag_report: dict[str, Any] = {}
    pal_slug: str | None = None
    pal_name: str | None = None
    pal_modes: tuple[str, ...] = ()

    palette_file = pack_dir / "palette.json"
    if not palette_file.is_file():
        errors.append("Missing required palette.json in pack directory")

    for p in sorted(pack_dir.rglob("*.json")):
        if _is_reparse_or_symlink(p):
            errors.append(f"Refusing symlink JSON file: {p.relative_to(pack_dir)}")
            continue
        checks_run += 1
        try:
            data = xt._json_loads_no_dups(_read_text_nofollow(p, str(p.relative_to(pack_dir))))
        except SystemExit:
            errors.append(f"JSON unsafe/oversized ({p.relative_to(pack_dir)})")
            continue
        except Exception as exc:
            errors.append(f"JSON invalid ({p.relative_to(pack_dir)}): {exc}")
            continue
        j_scan_errs: list[str] = []
        xt._scan_json_strings(data, str(p.relative_to(pack_dir)), j_scan_errs)
        errors.extend(j_scan_errs)
        if p.name == "palette.json":
            try:
                pal = validate_palette(data)
            except SystemExit:
                errors.append("palette.json failed schema validation")
                continue
            pal_slug = pal["slug"]
            pal_name = pal["name"]
            pal_modes = tuple(pal["variants"].keys())
            wcag_report = audit_palette_wcag(pal, require_aaa=bool(args.aaa))
            errors.extend(wcag_report["errors"])
            warnings.extend(wcag_report["warnings"])

    for p in sorted(pack_dir.rglob("*.toml")):
        if _is_reparse_or_symlink(p):
            errors.append(f"Refusing symlink TOML file: {p.relative_to(pack_dir)}")
            continue
        checks_run += 1
        try:
            tomllib.loads(_read_text_nofollow(p, str(p.relative_to(pack_dir))))
        except Exception as exc:
            errors.append(f"TOML invalid ({p.relative_to(pack_dir)}): {exc}")

    # Kitty .conf validation (allowlist + hex + WCAG + paired asset check)
    kitty_dir = pack_dir / "kitty"
    if kitty_dir.is_dir():
        for kp in sorted(x for x in kitty_dir.iterdir() if x.suffix == ".conf"):
            checks_run += 1
            if _is_reparse_or_symlink(kp):
                errors.append(f"Refusing symlink Kitty theme: {kp.relative_to(pack_dir)}")
                continue
            try:
                k_text = _read_text_nofollow(kp, str(kp.name))
                kv, allow_errs = kctl._validate_theme_directives_allowlist(k_text)
            except Exception as exc:
                errors.append(f"Kitty theme unreadable ({kp.name}): {exc}")
                continue
            errors.extend(f"{kp.name}: {e}" for e in allow_errs)
            for req in kctl.REQUIRED_COLOR_KEYS:
                val = kv.get(req)
                if not val or not kctl.HEX_COLOR_RE.fullmatch(val):
                    errors.append(f"Kitty theme {kp.name} missing/invalid '{req}': {val}")
            bg_img = kv.get("background_image", "none")
            if bg_img and bg_img.lower() != "none":
                single = _extract_single_theme_asset_name(bg_img, f"{kp.name} background_image")
                if not single:
                    errors.append(
                        f"Kitty theme {kp.name} background_image must be a single safe filename under ~/.config/kitty/themes/: {bg_img}"
                    )
                else:
                    local_bg = kitty_dir / single
                    a_errs, a_warns = validate_asset_file(local_bg, f"{kp.name} background_image", for_agy=False)
                    errors.extend(a_errs)
                    warnings.extend(a_warns)

    # Fastfetch .jsonc validation
    ff_dir = pack_dir / "fastfetch"
    if ff_dir.is_dir():
        for ffp in sorted(x for x in ff_dir.iterdir() if x.suffix == ".jsonc"):
            checks_run += 1
            if _is_reparse_or_symlink(ffp):
                errors.append(f"Refusing symlink Fastfetch config: {ffp.relative_to(pack_dir)}")
                continue
            _validate_fastfetch_pack_file(ffp, pack_dir, errors, warnings)

    # agy key=value file validation
    agy_cli_dir = pack_dir / "agy"
    if agy_cli_dir.is_dir():
        for p in sorted(x for x in agy_cli_dir.iterdir() if x.is_file()):
            checks_run += 1
            text = _read_text_nofollow(p, str(p.relative_to(pack_dir)))
            keys: dict[str, str] = {}
            palette_idxs: set[int] = set()
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                k, val = (s.strip() for s in stripped.split("=", 1))
                if k == "palette":
                    if "=" not in val:
                        errors.append(f"agy invalid palette line in {p.name}: {stripped}")
                        continue
                    idx_s, col = (s.strip() for s in val.split("=", 1))
                    if idx_s.isascii() and idx_s.isdigit() and HEX_RE.fullmatch(col):
                        palette_idxs.add(int(idx_s))
                    else:
                        errors.append(f"agy invalid palette line in {p.name}: {stripped}")
                else:
                    keys[k] = val
            for req in ("background", "foreground"):
                if req not in keys or not HEX_RE.fullmatch(keys[req]):
                    errors.append(f"agy missing/invalid {req} in {p.name}")
            if palette_idxs != set(range(16)):
                errors.append(f"agy palette indices incomplete in {p.name}: found {len(palette_idxs)}/16")

    # Plists (.terminal, .tmTheme)
    plist_files = sorted(
        p for p in pack_dir.rglob("*") if p.suffix.lower() in (".terminal", ".tmtheme")
    )
    plutil_bin = "/usr/bin/plutil" if pathlib.Path("/usr/bin/plutil").exists() else shutil.which("plutil")
    for p in plist_files:
        if _is_reparse_or_symlink(p):
            errors.append(f"Refusing symlink plist: {p.relative_to(pack_dir)}")
            continue
        if not p.is_file():
            continue
        checks_run += 1
        rel_p = str(p.relative_to(pack_dir))
        try:
            raw_b = _read_bytes_nofollow(p, rel_p, max_bytes=MAX_CONFIG_BYTES)
            if p.suffix.lower() == ".tmtheme":
                tm_errs = validate_tmtheme_plist_bytes(raw_b, rel_p)
                if tm_errs:
                    errors.extend(tm_errs)
                    continue
            elif p.suffix.lower() == ".terminal":
                term_errs = validate_terminal_plist_bytes(raw_b, rel_p)
                if term_errs:
                    errors.extend(term_errs)
                    continue
            parsed = plistlib.loads(raw_b)
        except Exception as exc:
            errors.append(f"plistlib failed ({rel_p}): {exc}")
            continue
        if plutil_bin:
            fd_pl, tmp_pl = tempfile.mkstemp(prefix=".plist-check-", suffix=p.suffix)
            try:
                with os.fdopen(fd_pl, "wb") as fh:
                    fh.write(raw_b)
                proc = subprocess.run(
                    [plutil_bin, "-lint", tmp_pl],
                    text=True,
                    capture_output=True,
                    env=_minimal_subprocess_env(),
                    timeout=15,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"plutil -lint failed ({rel_p}): {proc.stdout.strip()} {proc.stderr.strip()}")
            finally:
                try:
                    os.unlink(tmp_pl)
                except OSError:
                    pass

    # Antigravity Desktop plugin + wallpapers/assets validation
    agy_root = pack_dir / "antigravity-desktop"
    if agy_root.is_dir() and not _is_reparse_or_symlink(agy_root):
        plugin_dirs = sorted(d for d in agy_root.iterdir() if d.is_dir())
        if not plugin_dirs:
            errors.append("antigravity-desktop/ exists but contains no plugin directory")
        for pdir in plugin_dirs:
            if _is_reparse_or_symlink(pdir):
                errors.append(f"Refusing symlink plugin directory: {pdir.name}")
                continue
            p_errs, _ = validate_agy_desktop_plugin_tree(pdir)
            errors.extend(p_errs)
            assets_dir = pdir / "assets"
            if assets_dir.exists():
                if _is_reparse_or_symlink(assets_dir):
                    errors.append(f"Antigravity Desktop symlink assets/ forbidden in {pdir.name}")
                elif assets_dir.is_dir():
                    for af in sorted(assets_dir.iterdir()):
                        checks_run += 1
                        a_errs, a_warns = validate_asset_file(af, f"{pdir.name}/assets/{af.name}", for_agy=True)
                        errors.extend(a_errs)
                        warnings.extend(a_warns)

            tdir = pdir / "themes"
            tfiles = sorted(tdir.glob("*.json")) if tdir.is_dir() else []
            if not tfiles:
                errors.append(f"Antigravity Desktop missing themes/*.json in {pdir.name}")
            for tf in tfiles:
                checks_run += 1
                try:
                    t = xt._json_loads_no_dups(_read_text_nofollow(tf, tf.name))
                except Exception as exc:
                    errors.append(f"Antigravity Desktop theme {tf.name} invalid JSON: {exc}")
                    continue
                if not isinstance(t, dict):
                    errors.append(f"Antigravity Desktop theme {tf.name} root must be an object")
                    continue
                for req in ("id", "label", "mode"):
                    val = t.get(req)
                    if not isinstance(val, str) or not val.strip():
                        errors.append(f"Antigravity Desktop theme {tf.name} missing '{req}'")
                    elif _has_forbidden_chars(val):
                        errors.append(f"Antigravity Desktop theme {tf.name} '{req}' contains forbidden control/Cf chars")
                if t.get("mode") not in ("dark", "light"):
                    errors.append(f"Antigravity Desktop theme {tf.name} invalid mode '{t.get('mode')}'")
                seeds = t.get("seeds")
                if not isinstance(seeds, dict):
                    errors.append(f"Antigravity Desktop theme {tf.name} missing 'seeds' object")
                else:
                    for k in AGY_DESKTOP_SEED_KEYS:
                        val = seeds.get(k)
                        if not isinstance(val, str) or not HEX_OR_ALPHA_RE.fullmatch(val):
                            errors.append(f"Antigravity Desktop theme {tf.name} invalid seeds.{k}: {val}")
                syntax = t.get("syntax")
                if not isinstance(syntax, dict):
                    errors.append(f"Antigravity Desktop theme {tf.name} missing 'syntax' object")
                else:
                    for k in AGY_DESKTOP_SYNTAX_KEYS:
                        val = syntax.get(k)
                        if not isinstance(val, str) or not HEX_RE.fullmatch(val):
                            errors.append(f"Antigravity Desktop theme {tf.name} invalid syntax.{k}: {val}")
                wps = t.get("wallpapers")
                if isinstance(wps, dict):
                    for surf, entry in wps.items():
                        if surf not in ALLOWED_AGY_WALLPAPER_SURFACES:
                            errors.append(f"Antigravity Desktop theme {tf.name} unknown wallpaper surface '{surf}'")
                            continue
                        if not isinstance(entry, dict) or not isinstance(entry.get("src"), str):
                            errors.append(f"Antigravity Desktop theme {tf.name} invalid wallpapers.{surf}")
                            continue
                        wp_path = pdir / entry["src"]
                        try:
                            ensure_contained_non_symlink(wp_path, pdir, f"{tf.name} wallpapers.{surf}")
                        except SystemExit:
                            errors.append(f"Antigravity Desktop theme {tf.name} wallpapers.{surf} escapes plugin dir")
                            continue
                        a_errs, a_warns = validate_asset_file(wp_path, f"{tf.name} wallpapers.{surf}", for_agy=True)
                        errors.extend(a_errs)
                        warnings.extend(a_warns)

    # Device wallpapers validation (save-only rasters)
    dw_dir = pack_dir / "device-wallpapers"
    if dw_dir.is_dir():
        for dwf in sorted(dw_dir.iterdir()):
            if dwf.is_file() or _is_reparse_or_symlink(dwf):
                checks_run += 1
                a_errs, a_warns = validate_asset_file(dwf, f"device-wallpapers/{dwf.name}", for_agy=False)
                errors.extend(a_errs)
                warnings.extend(a_warns)

    # Reject symlinked top-level pack subdirectories before iterating (CR-R1 / CR-R2 suggestion).
    for top_sub in (
        "antigravity-desktop", "kitty", "fastfetch", "herdr-desktop", "herdr",
        "terminal-app", "agy", "codex", "claude-code", "obsidian",
        "device-wallpapers", "vscode", "kde-plasma", "vim", "joplin",
        "starship", "btop", "bat", "windows-terminal", "notepad-plus-plus",
    ):
        sub_p = pack_dir / top_sub
        if _is_reparse_or_symlink(sub_p):
            errors.append(f"Refusing symlink pack subdirectory: {top_sub}/")

    # VS Code extension metadata & themes strict theme-only allowlist (CR-002, CR-005, PI-ADV-02)
    vs_root = pack_dir / "vscode"
    if vs_root.is_dir() and not _is_reparse_or_symlink(vs_root):
        for ext_dir in sorted(d for d in vs_root.iterdir() if d.is_dir()):
            checks_run += 1
            vs_errs, _ = xt.validate_vscode_extension(
                ext_dir, _read_text_nofollow, ensure_contained_non_symlink
            )
            errors.extend(vs_errs)

    # Strict allowlists for extended text theme targets (CR-001, CR-003, CR-004, PI-ADV-01..10)
    for sub_name, exts, checker in (
        ("kde-plasma", (".colors",), lambda txt, _n: xt.validate_kde_plasma_colors(txt, slug=pal_slug)),
        ("vim", (".vim",), lambda txt, _n: xt.validate_vim_colorscheme(txt, slug=pal_slug)),
        ("joplin", (".css",), lambda txt, name: xt.validate_css_safe(txt, f"joplin/{name}")),
        ("obsidian", (".css",), lambda txt, name: xt.validate_css_safe(txt, f"obsidian/{name}")),
        ("btop", (".theme",), lambda txt, _n: xt.validate_btop_theme(txt)),
        ("notepad-plus-plus", (".xml",), lambda txt, _n: xt.validate_notepad_pp_xml(txt)),
    ):
        sub_dir = pack_dir / sub_name
        if sub_dir.is_dir() and not _is_reparse_or_symlink(sub_dir):
            for xf in sorted(sub_dir.iterdir()):
                if xf.suffix.lower() in exts or _is_reparse_or_symlink(xf):
                    checks_run += 1
                    if _is_reparse_or_symlink(xf):
                        errors.append(f"Refusing symlink {sub_name} file: {xf.name}")
                        continue
                    try:
                        txt = _read_text_nofollow(xf, f"{sub_name}/{xf.name}")
                    except SystemExit:
                        errors.append(f"{sub_name}/{xf.name} exceeds size limit or failed safe UTF-8 read")
                        continue
                    errors.extend(checker(txt, xf.name))

    # Windows Terminal scheme JSON + optional wallpaper validation
    wt_dir = pack_dir / "windows-terminal"
    if wt_dir.is_dir() and not _is_reparse_or_symlink(wt_dir):
        for wf in sorted(wt_dir.glob("*-scheme.json")):
            checks_run += 1
            if _is_reparse_or_symlink(wf):
                errors.append(f"Refusing symlink Windows Terminal scheme: {wf.name}")
                continue
            try:
                wt_txt = _read_text_nofollow(wf, f"windows-terminal/{wf.name}")
            except SystemExit:
                errors.append(f"windows-terminal/{wf.name} exceeds size limit or failed safe UTF-8 read")
                continue
            errors.extend(
                xt.validate_windows_terminal_schemes(
                    wt_txt,
                    expected_names=(
                        {f"{pal_name} ({m.capitalize()})" for m in pal_modes}
                        if pal_name and pal_modes
                        else None
                    ),
                )
            )
        for wbg in sorted(wt_dir.glob("*-bg.*")):
            if wbg.suffix.lower() in ALLOWED_RASTER_EXTS or _is_reparse_or_symlink(wbg):
                checks_run += 1
                a_errs, a_warns = validate_asset_file(wbg, f"windows-terminal/{wbg.name}", for_agy=False)
                errors.extend(a_errs)
                warnings.extend(a_warns)

    # Starship snippet strict allowlist (CR-001, PI-ADV-01)
    ss_dir = pack_dir / "starship"
    if ss_dir.is_dir() and not _is_reparse_or_symlink(ss_dir):
        for sf in sorted(ss_dir.glob("*-palette.toml")):
            checks_run += 1
            if _is_reparse_or_symlink(sf):
                errors.append(f"Refusing symlink starship snippet: {sf.name}")
                continue
            try:
                s_txt = _read_text_nofollow(sf, f"starship/{sf.name}")
                s_slug = sf.name.removesuffix("-palette.toml")
                xt.validate_starship_palette_toml(s_txt, s_slug)
            except Exception as exc:
                errors.append(f"starship/{sf.name} failed allowlist validation: {exc}")

    # Herdr TUI snippet strict allowlist (PI-ADV-06)
    ht_snip = pack_dir / "herdr/herdr-theme-snippet.toml"
    if ht_snip.is_file() or _is_reparse_or_symlink(ht_snip):
        checks_run += 1
        if _is_reparse_or_symlink(ht_snip):
            errors.append("Refusing symlink herdr/herdr-theme-snippet.toml")
        else:
            try:
                ht_txt = _read_text_nofollow(ht_snip, "herdr/herdr-theme-snippet.toml")
                validate_herdr_theme_snippet(ht_txt)
            except Exception as exc:
                errors.append(f"herdr/herdr-theme-snippet.toml failed allowlist validation: {exc}")

    passed = len(errors) == 0
    payload = {
        "action": "validate",
        "dir": str(pack_dir),
        "passed": passed,
        "checks_run": checks_run,
        "wcag": wcag_report,
        "errors": errors,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(_sanitize_json_value(payload), indent=2, ensure_ascii=True))
    else:
        for mode, info in wcag_report.get("modes", {}).items():
            print(f"WCAG {mode}: {info['primary_ratio']:.2f}:1 ({info['primary_grade']}) [threshold: {wcag_report['threshold']}]")
        for w in warnings:
            print(f"WARN: {_sanitize_display(w)}")
        for e in errors:
            print(f"FAIL: {_sanitize_display(e)}", file=sys.stderr)
        if passed:
            print(f"VALIDATE OK: {checks_run} checks passed in {_sanitize_display(pack_dir)}")
    return 0 if passed else 1


# ---------------------------------------------------------------------------
# Subcommand: import (Kitty .conf, Antigravity Desktop JSON, Herdr JSON, agy)
# ---------------------------------------------------------------------------


def parse_kitty_conf_source(path: pathlib.Path) -> dict[str, Any]:
    text = _read_text_nofollow(path, f"Kitty theme {path.name}")
    kv, _entries, errs = kctl.parse_kitty_conf_directives(text)
    if errs:
        die(f"Kitty theme parse errors in {path}: {'; '.join(errs)}", 2)
    for req in ("background", "foreground"):
        if req not in kv:
            die(f"Kitty theme missing '{req}': {path}", 2)
    ansi: list[str] = []
    for i in range(16):
        k = f"color{i}"
        if k not in kv:
            die(f"Kitty theme missing '{k}': {path}", 2)
        ansi.append(normalize_hex(kv[k], k))
    bg = normalize_hex(kv["background"], "background")
    fg = normalize_hex(kv["foreground"], "foreground")
    cursor_text_raw = kv.get("cursor_text_color", bg)
    if cursor_text_raw.lower() == "background":
        cursor_text_raw = bg
    sel_bg_raw = kv.get("selection_background", ansi[0])
    if sel_bg_raw.lower() == "none":
        sel_bg_raw = ansi[0]
    sel_fg_raw = kv.get("selection_foreground", fg)
    if sel_fg_raw.lower() == "none":
        sel_fg_raw = fg
    out: dict[str, Any] = {
        "background": bg,
        "foreground": fg,
        "cursor": normalize_hex(kv.get("cursor", ansi[6]), "cursor"),
        "cursor_text": normalize_hex(cursor_text_raw, "cursor_text_color"),
        "selection_bg": normalize_hex(sel_bg_raw, "selection_background"),
        "selection_fg": normalize_hex(sel_fg_raw, "selection_foreground"),
        "ansi": ansi,
    }
    if "active_tab_background" in kv and kctl.HEX_COLOR_RE.fullmatch(kv["active_tab_background"]):
        out["accent"] = normalize_hex(kv["active_tab_background"], "active_tab_background")
    if "url_color" in kv and kctl.HEX_COLOR_RE.fullmatch(kv["url_color"]):
        out["link"] = normalize_hex(kv["url_color"], "url_color")
    if "tab_bar_background" in kv and kctl.HEX_COLOR_RE.fullmatch(kv["tab_bar_background"]):
        out["sidebar_bg"] = normalize_hex(kv["tab_bar_background"], "tab_bar_background")
    if "inactive_tab_background" in kv and kctl.HEX_COLOR_RE.fullmatch(kv["inactive_tab_background"]):
        out["panel_bg"] = normalize_hex(kv["inactive_tab_background"], "inactive_tab_background")
    return out


def parse_agy_cli_source(path: pathlib.Path) -> dict[str, Any]:
    kv: dict[str, str] = {}
    ansi: dict[int, str] = {}
    for line in _read_text_nofollow(path, f"agy theme {path.name}").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, val = (part.strip() for part in s.split("=", 1))
        if k == "palette":
            if "=" not in val:
                die(f"agy theme invalid palette line: {s}", 2)
            idx_s, col = (part.strip() for part in val.split("=", 1))
            if not (idx_s.isascii() and idx_s.isdigit()):
                die(f"agy theme invalid palette index: {s}", 2)
            ansi[int(idx_s)] = normalize_hex(col, f"palette[{idx_s}]")
        else:
            kv[k] = val
    if "background" not in kv or "foreground" not in kv:
        die(f"agy theme missing background or foreground: {path}", 2)
    if len(ansi) != 16:
        die(f"agy theme must define palette 0..15 (found {len(ansi)}): {path}", 2)
    return {
        "background": normalize_hex(kv["background"], "background"),
        "foreground": normalize_hex(kv["foreground"], "foreground"),
        "cursor": normalize_hex(kv.get("cursor-color", ansi[2]), "cursor-color"),
        "cursor_text": normalize_hex(kv.get("cursor-text", kv["background"]), "cursor-text"),
        "selection_bg": normalize_hex(kv.get("selection-background", ansi[0]), "selection-background"),
        "selection_fg": normalize_hex(kv.get("selection-foreground", kv["foreground"]), "selection-foreground"),
        "ansi": [ansi[i] for i in range(16)],
    }


def strip_hex_rgb(value: str, label: str) -> str:
    v = value.strip()
    if not v.startswith("#"):
        v = "#" + v
    if HEX_RE.fullmatch(v):
        return v.upper()
    if HEX_OR_ALPHA_RE.fullmatch(v):
        return v[:7].upper()
    die(f"Invalid hex color for {label}: '{value}' (expected #RRGGBB or #RRGGBBAA).", 2)
    return ""


def parse_agy_desktop_json_source(data: dict[str, Any], expected_mode: str) -> dict[str, Any]:
    seeds = data.get("seeds")
    syntax = data.get("syntax")
    if not isinstance(seeds, dict) or not isinstance(syntax, dict):
        die("Antigravity Desktop theme JSON requires 'seeds' and 'syntax' objects.", 2)
    src_mode = data.get("mode", expected_mode)
    if src_mode not in ("dark", "light"):
        die(f"Antigravity Desktop theme JSON has invalid mode '{src_mode}'.", 2)
    if src_mode != expected_mode:
        die(f"Antigravity Desktop theme mode '{src_mode}' does not match --mode '{expected_mode}'.", 2)
    mode = src_mode
    for req_seed in ("background", "foreground", "primary"):
        if req_seed not in seeds:
            die(f"Antigravity Desktop theme JSON missing required seeds.{req_seed}.", 2)
    bg = strip_hex_rgb(str(seeds["background"]), "seeds.background")
    fg = strip_hex_rgb(str(seeds["foreground"]), "seeds.foreground")
    primary = strip_hex_rgb(str(seeds["primary"]), "seeds.primary")
    primary_fg = strip_hex_rgb(str(seeds.get("primaryForeground", bg)), "seeds.primaryForeground")
    sidebar = strip_hex_rgb(str(seeds.get("sidebar", bg)), "seeds.sidebar")
    card = strip_hex_rgb(str(seeds.get("card", bg)), "seeds.card")
    link = strip_hex_rgb(str(seeds.get("link", primary)), "seeds.link")
    success = strip_hex_rgb(str(seeds.get("success", primary)), "seeds.success")
    warning = strip_hex_rgb(str(seeds.get("warning", syntax.get("number", primary))), "seeds.warning")
    error = strip_hex_rgb(str(seeds.get("error", syntax.get("deleted", primary))), "seeds.error")

    comment = strip_hex_rgb(str(syntax.get("comment", blend_hex(bg, fg, 0.52))), "syntax.comment")
    punctuation = strip_hex_rgb(str(syntax.get("punctuation", comment)), "syntax.punctuation")
    prop = strip_hex_rgb(str(syntax.get("property", link)), "syntax.property")
    builtin = strip_hex_rgb(str(syntax.get("builtin", prop)), "syntax.builtin")
    constant = strip_hex_rgb(str(syntax.get("constant", warning)), "syntax.constant")
    string_c = strip_hex_rgb(str(syntax.get("string", success)), "syntax.string")
    keyword = strip_hex_rgb(str(syntax.get("keyword", primary)), "syntax.keyword")
    func = strip_hex_rgb(str(syntax.get("function", constant)), "syntax.function")
    class_c = strip_hex_rgb(str(syntax.get("className", builtin)), "syntax.className")
    regex = strip_hex_rgb(str(syntax.get("regex", error)), "syntax.regex")

    if mode == "dark":
        black = blend_hex(bg, fg, 0.05)
        white = blend_hex(fg, bg, 0.12)
        bright_white = blend_hex(fg, "#FFFFFF", 0.35)
        sel_bg = blend_hex(bg, primary, 0.24)
        sel_fg = bright_white
        blue = blend_hex(class_c, "#4F8FD6", 0.55)
        bright_blue = blend_hex(blue, "#FFFFFF", 0.22)
        magenta = blend_hex(keyword, "#A974E8", 0.65)
        bright_magenta = blend_hex(magenta, "#FFFFFF", 0.22)
    else:
        black = blend_hex(fg, "#000000", 0.05)
        white = blend_hex(bg, "#000000", 0.14)
        bright_white = blend_hex(bg, "#FFFFFF", 0.45)
        sel_bg = blend_hex(bg, primary, 0.18)
        sel_fg = fg
        blue = blend_hex(class_c, "#245B8A", 0.55)
        bright_blue = blend_hex(blue, "#245B8A", 0.25)
        magenta = blend_hex(keyword, "#6F3FA8", 0.65)
        bright_magenta = blend_hex(magenta, "#6F3FA8", 0.25)

    ansi = [
        black, error, success, warning, blue, magenta, prop, white,
        comment, regex, string_c, constant, bright_blue, bright_magenta, builtin, bright_white,
    ]
    return {
        "background": bg,
        "foreground": fg,
        "cursor": primary,
        "cursor_text": primary_fg,
        "selection_bg": sel_bg,
        "selection_fg": sel_fg,
        "ansi": ansi,
        "accent": primary,
        "bold": bright_white if mode == "dark" else fg,
        "link": link,
        "sidebar_bg": sidebar,
        "panel_bg": card,
        "subtext0": comment,
        "overlay1": punctuation,
        "secondary_accent": func if mode == "dark" else warning,
    }


def parse_herdr_json_source(path: pathlib.Path) -> dict[str, Any]:
    try:
        data = xt._json_loads_no_dups(_read_text_nofollow(path, f"Herdr theme {path.name}"))
    except Exception as exc:
        die(f"Invalid JSON in Herdr theme {path}: {exc}", 2)
    if not isinstance(data, dict):
        die(f"Herdr JSON theme root must be an object: {path}", 2)
    raw_ansi = data.get("ansi")
    if not isinstance(raw_ansi, list) or len(raw_ansi) != 16:
        die(f"Herdr JSON theme must have 16 ansi entries: {path}", 2)
    ansi = [normalize_hex(str(c), f"ansi[{i}]") for i, c in enumerate(raw_ansi)]
    if "background" not in data or "foreground" not in data:
        die(f"Herdr JSON theme missing background or foreground: {path}", 2)
    colors = data.get("colors", {}) if isinstance(data.get("colors"), dict) else {}
    bg = normalize_hex(str(data["background"]), "background")
    fg = normalize_hex(str(data["foreground"]), "foreground")
    return {
        "background": bg,
        "foreground": fg,
        "cursor": normalize_hex(data.get("cursor", ansi[2]), "cursor"),
        "cursor_text": bg,
        "selection_bg": normalize_hex(data.get("selection", ansi[0]), "selection"),
        "selection_fg": fg,
        "ansi": ansi,
        "accent": normalize_hex(colors["accent"], "colors.accent") if "accent" in colors else None,
        "bold": normalize_hex(colors["bold"], "colors.bold") if "bold" in colors else None,
    }


def derive_variant(base: dict[str, Any], mode: str) -> dict[str, Any]:
    bg = base["background"]
    fg = base["foreground"]
    a = base["ansi"]
    if mode == "dark":
        sidebar = blend_hex(bg, fg, 0.04)
        panel = blend_hex(bg, fg, 0.09)
        surface1 = blend_hex(bg, fg, 0.14)
        overlay0 = blend_hex(bg, fg, 0.34)
        overlay1 = blend_hex(bg, fg, 0.56)
        diff_added = blend_hex(bg, a[2], 0.20)
        diff_removed = blend_hex(bg, a[1], 0.22)
        bold = base.get("bold") or a[15]
    else:
        sidebar = blend_hex(bg, "#000000", 0.05)
        panel = blend_hex(bg, "#000000", 0.10)
        surface1 = blend_hex(bg, "#000000", 0.16)
        overlay0 = blend_hex(bg, fg, 0.48)
        overlay1 = blend_hex(bg, fg, 0.68)
        diff_added = blend_hex(bg, a[2], 0.18)
        diff_removed = blend_hex(bg, a[1], 0.16)
        bold = base.get("bold") or fg
    return {
        "background": bg,
        "foreground": fg,
        "sidebar_bg": base.get("sidebar_bg") or sidebar,
        "panel_bg": base.get("panel_bg") or panel,
        "active_row_bg": base.get("panel_bg") or panel,
        "surface0": base.get("panel_bg") or panel,
        "surface1": surface1,
        "surface_dim": base.get("sidebar_bg") or sidebar,
        "overlay0": overlay0,
        "overlay1": base.get("overlay1") or overlay1,
        "selection_bg": base["selection_bg"],
        "selection_fg": base["selection_fg"],
        "subtext0": base.get("subtext0") or overlay1,
        "cursor": base["cursor"],
        "cursor_text": base["cursor_text"],
        "accent": base.get("accent") or a[4],
        "secondary_accent": base.get("secondary_accent") or a[3],
        "bold": bold,
        "link": base.get("link") or a[6],
        "peach": blend_hex(a[1], a[3], 0.5),
        "diff_added": diff_added,
        "diff_removed": diff_removed,
        "ansi": a,
    }


def cmd_import(args: argparse.Namespace) -> int:
    src_raw = pathlib.Path(args.source).expanduser()
    if _is_reparse_or_symlink(src_raw):
        die(f"Refusing symlink source theme: {src_raw}", 2)
    src = src_raw.resolve()
    if not src.is_file():
        die(f"Source theme file not found: {src}", 2)
    slug = validate_slug(args.slug)
    mode = args.mode
    if src.suffix.lower() == ".conf":
        extracted = parse_kitty_conf_source(src)
        fmt = "kitty-conf"
    elif src.suffix.lower() == ".json":
        try:
            raw_json = xt._json_loads_no_dups(_read_text_nofollow(src, f"source {src.name}"))
        except Exception as exc:
            die(f"Invalid JSON in source theme {src}: {exc}", 2)
        if isinstance(raw_json, dict) and isinstance(raw_json.get("seeds"), dict) and isinstance(raw_json.get("syntax"), dict):
            extracted = parse_agy_desktop_json_source(raw_json, mode)
            fmt = "antigravity-desktop-json"
        else:
            extracted = parse_herdr_json_source(src)
            fmt = "herdr-desktop-json"
    else:
        extracted = parse_agy_cli_source(src)
        fmt = "agy-color-file"

    variant = derive_variant(extracted, mode)
    if _has_forbidden_chars(str(args.out)):
        die("--out contains disallowed control or format characters.", 2)
    out_path = pathlib.Path(args.out).expanduser()
    if _is_reparse_or_symlink(out_path):
        die(f"Refusing symlink output palette path: {out_path}", 2)
    out_path = out_path.resolve()
    if out_path.is_file():
        try:
            existing = xt._json_loads_no_dups(_read_text_nofollow(out_path, "existing palette.json"))
        except Exception as exc:
            die(f"Existing output palette is invalid JSON ({out_path}): {exc}", 2)
        if not isinstance(existing, dict):
            die(f"Existing output palette root must be a JSON object: {out_path}", 2)
        variants = existing.get("variants", {})
        if not isinstance(variants, dict):
            die(f"Existing output palette 'variants' must be a JSON object: {out_path}", 2)
    else:
        existing = {}
        variants = {}
    variants[mode] = variant
    merged: dict[str, Any] = {
        "name": args.name,
        "slug": slug,
        "author": existing.get("author", ""),
        "contrast_target": existing.get("contrast_target", "aa"),
        "variants": variants,
    }
    if "surface" in existing:
        merged["surface"] = existing["surface"]
    if "wallpapers" in existing:
        merged["wallpapers"] = existing["wallpapers"]
    validated = validate_palette(merged)
    atomic_write_text(out_path, json.dumps(validated, indent=2) + "\n", default_mode=0o644)
    _emit_output(
        {"action": "import", "format": fmt, "mode": mode, "out": str(out_path), "variants": list(validated["variants"].keys())},
        [f"Imported {fmt} ({mode}) -> {out_path} (variants: {', '.join(validated['variants'].keys())})"],
        args.json,
    )
    return 0


# ---------------------------------------------------------------------------
# TOML section replacement (Herdr TUI)
# ---------------------------------------------------------------------------


def _update_toml_multiline_state(line: str, in_delim: str | None) -> str | None:
    return xt._update_toml_multiline_state(line, in_delim)


def validate_herdr_theme_snippet(snippet_toml: str) -> None:
    """Ensure Herdr TUI snippet defines only [theme] with allowlisted scalar/color keys (PI-ADV-04, PI-ADV-06)."""
    if _ANSI_ESCAPE_RE.search(snippet_toml) or xt._has_forbidden_controls(snippet_toml.replace("\r", "").replace("\n", "")):
        raise ValueError("Herdr theme snippet contains disallowed ANSI, control, or Unicode format characters.")
    data = tomllib.loads(snippet_toml)
    if not isinstance(data, dict) or set(data.keys()) != {"theme"}:
        raise ValueError("Herdr theme snippet must contain only the [theme] table.")
    t = data["theme"]
    if not isinstance(t, dict):
        raise ValueError("Herdr [theme] must be a table.")
    allowed_scalar = {"name", "auto_switch", "dark_name", "light_name"}
    safe_name_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
    safe_key_re = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
    extra = set(t.keys()) - (allowed_scalar | {"custom"})
    if extra:
        raise ValueError(f"Disallowed Herdr [theme] keys: {sorted(extra)}")
    for k in allowed_scalar:
        if k in t:
            if k == "auto_switch" and not isinstance(t[k], bool):
                raise ValueError("Herdr theme.auto_switch must be boolean.")
            if k != "auto_switch" and (not isinstance(t[k], str) or not safe_name_re.fullmatch(t[k])):
                raise ValueError(f"Herdr theme.{k} must be a safe ASCII identifier.")
    custom = t.get("custom")
    if custom is not None:
        if not isinstance(custom, dict):
            raise ValueError("Herdr [theme.custom] must be a table.")
        if any(isinstance(v, dict) for v in custom.values()):
            if not set(custom.keys()).issubset({"dark", "light"}):
                raise ValueError("Herdr [theme.custom] subtables must be 'dark' and/or 'light'.")
            for m, sub in custom.items():
                if not isinstance(sub, dict):
                    raise ValueError(f"Herdr [theme.custom.{m}] must be a table.")
                for ck, cv in sub.items():
                    if not isinstance(ck, str) or not safe_key_re.fullmatch(ck):
                        raise ValueError(f"Herdr theme.custom.{m} invalid key: {ck!r}")
                    if not isinstance(cv, str) or not HEX_RE.fullmatch(cv):
                        raise ValueError(f"Herdr theme.custom.{m}.{ck} must be #RRGGBB.")
        else:
            for ck, cv in custom.items():
                if not isinstance(ck, str) or not safe_key_re.fullmatch(ck):
                    raise ValueError(f"Herdr theme.custom invalid key: {ck!r}")
                if not isinstance(cv, str) or not HEX_RE.fullmatch(cv):
                    raise ValueError(f"Herdr theme.custom.{ck} must be #RRGGBB.")


def _first_toml_key_segment(section: str) -> str:
    s = section.strip()
    if not s:
        return ""
    if s[0] in ('"', "'"):
        q = s[0]
        end = 1
        while end < len(s):
            if q == '"' and s[end] == "\\":
                end += 2
                continue
            if s[end] == q:
                return s[1:end]
            end += 1
        return s[1:]
    return s.split(".", 1)[0].strip()


def replace_herdr_theme_sections(existing_toml: str, snippet_toml: str) -> str:
    kept_lines: list[str] = []
    skipping = False
    in_multiline: str | None = None
    for line in existing_toml.splitlines():
        if in_multiline is None:
            m = TOML_HEADER_RE.match(line)
            if m and len(m.group(1)) == len(m.group(3)):
                is_array = len(m.group(1)) == 2
                first_key = _first_toml_key_segment(m.group(2))
                if not is_array and first_key == "theme":
                    skipping = True
                    continue
                skipping = False
        in_multiline = _update_toml_multiline_state(line, in_multiline)
        if not skipping:
            kept_lines.append(line)
    while kept_lines and not kept_lines[-1].strip():
        kept_lines.pop()
    snippet_clean = snippet_toml.strip()
    if not kept_lines:
        return snippet_clean + "\n"
    return "\n".join(kept_lines) + "\n\n" + snippet_clean + "\n"


# ---------------------------------------------------------------------------
# Path override helpers for home/kitty/fastfetch
# ---------------------------------------------------------------------------


def _reject_symlink_ancestors(path: pathlib.Path, label: str) -> None:
    """Reject symlinks inside path relative to the caller's resolved home/root (allows macOS /var -> /private/var)."""
    if _is_reparse_or_symlink(path):
        die(f"Refusing symlink component in {label}: {path}", 2)
    # Check relative chain from any resolved OS root (handles /var -> /private/var and /tmp -> /private/tmp).
    resolved = path.resolve()
    cur = resolved
    while cur != cur.parent:
        if _is_reparse_or_symlink(cur):
            die(f"Refusing symlink component in {label}: {cur}", 2)
        cur = cur.parent


def _reject_symlink_chain(root: pathlib.Path, target: pathlib.Path, label: str) -> None:
    """Reject any symlink or NTFS junction/reparse component on root through target (inclusive)."""
    if _is_reparse_or_symlink(root):
        die(f"Refusing symlink/reparse root for {label}: {root}", 2)
    root_res = root.resolve()
    try:
        rel = target.relative_to(root)
    except ValueError:
        try:
            rel = target.relative_to(root_res)
            cur = root_res
        except ValueError:
            if _is_reparse_or_symlink(target):
                die(f"Refusing symlink/reparse in {label}: {target}", 2)
            return
    else:
        cur = root
    for part in rel.parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            die(f"Refusing symlink/reparse component in {label}: {cur}", 2)


def _resolve_dirs(args: argparse.Namespace) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    def _checked(raw: str | None, default: pathlib.Path, label: str) -> pathlib.Path:
        if not raw:
            if _is_reparse_or_symlink(default):
                die(f"Refusing symlink {label}: {default}", 2)
            return default
        p = pathlib.Path(raw).expanduser()
        if _has_forbidden_chars(str(p)):
            die(f"{label} contains disallowed control or format characters.", 2)
        if _is_reparse_or_symlink(p):
            die(f"Refusing symlink {label}: {p}", 2)
        return p.resolve()

    home = _checked(getattr(args, "home", None), pathlib.Path.home(), "--home")
    kitty_dir = _checked(getattr(args, "kitty_dir", None), home / ".config/kitty", "--kitty-dir")
    ff_dir = _checked(getattr(args, "fastfetch_dir", None), home / ".config/fastfetch", "--fastfetch-dir")
    return home, kitty_dir, ff_dir


def _resolve_output_dir(args: argparse.Namespace, home: pathlib.Path) -> pathlib.Path:
    raw = getattr(args, "output_dir", None)
    if not raw:
        prefer_home = bool(getattr(args, "home", None))
        env_override = bool(os.environ.get("THEME_CRAFT_OUTPUT_DIR")) and not prefer_home
        try:
            out_base = xt.default_output_dir(home, prefer_home=prefer_home)
        except ValueError as exc:
            die(str(exc), 2)
        if _is_reparse_or_symlink(out_base):
            die(f"Refusing symlink/reparse output dir: {out_base}", 2)
        if not env_override and out_base.parent.name == "Downloads":
            _reject_symlink_chain(home, out_base, "output dir")
        return out_base.resolve()
    p = pathlib.Path(raw).expanduser()
    if _has_forbidden_chars(str(p)):
        die("--output-dir contains disallowed control or format characters.", 2)
    if _is_reparse_or_symlink(p):
        die(f"Refusing symlink/reparse --output-dir: {p}", 2)
    return p.resolve()


def _resolve_wallpaper_dir(args: argparse.Namespace, home: pathlib.Path) -> pathlib.Path:
    raw = getattr(args, "wallpaper_dir", None)
    if not raw:
        prefer_home = bool(getattr(args, "home", None))
        try:
            wp = xt.default_wallpaper_dir(home, prefer_home=prefer_home)
        except ValueError as exc:
            die(str(exc), 2)
        if _is_reparse_or_symlink(wp):
            die(f"Refusing symlink/reparse wallpaper dir: {wp}", 2)
        if wp.parent.name == "Downloads":
            _reject_symlink_chain(wp.parent.parent, wp, "wallpaper dir")
        return wp
    p = pathlib.Path(raw).expanduser()
    if _has_forbidden_chars(str(p)):
        die("--wallpaper-dir contains disallowed control or format characters.", 2)
    if _is_reparse_or_symlink(p):
        die(f"Refusing symlink --wallpaper-dir: {p}", 2)
    return p.resolve()


# ---------------------------------------------------------------------------
# Subcommand: install
# ---------------------------------------------------------------------------


def cmd_install(args: argparse.Namespace) -> int:
    if args.apply and not args.confirm:
        die("--apply requires --confirm for safety. Run with --dry-run first.", 2)

    pack_dir_raw = pathlib.Path(args.dir).expanduser()
    if _is_reparse_or_symlink(pack_dir_raw):
        die(f"Refusing symlink pack directory: {pack_dir_raw}", 2)
    pack_dir = pack_dir_raw.resolve()
    palette_file = pack_dir / "palette.json"
    ensure_contained_non_symlink(palette_file, pack_dir, "palette.json")
    if not palette_file.is_file():
        die(f"Missing palette.json in {pack_dir}", 2)
    try:
        palette_raw = xt._json_loads_no_dups(_read_text_nofollow(palette_file, "palette.json"))
    except Exception as exc:
        die(f"Invalid JSON in palette.json ({palette_file}): {exc}", 2)
    palette = validate_palette(palette_raw)
    slug = palette["slug"]
    variants = palette["variants"]
    home, kitty_dir, ff_dir = _resolve_dirs(args)
    custom_home = bool(getattr(args, "home", None))
    wallpaper_dir = _resolve_wallpaper_dir(args, home)
    auto_list: list[str] | None = None
    if "auto" in [t.strip().lower() for t in args.targets.split(",") if t.strip()]:
        detected = detect_installed_targets(
            home, kitty_dir, ff_dir, wallpaper_dir=wallpaper_dir, custom_home=custom_home
        )
        auto_list = [k for k, info in detected.items() if info["detected"] and k != "obsidian"]
    targets = parse_targets(args.targets, auto_targets=auto_list)

    actions: list[dict[str, str]] = []
    copy_ops: list[tuple[pathlib.Path, pathlib.Path, int]] = []
    agy_plugin_src: pathlib.Path | None = None
    agy_plugin_dst: pathlib.Path | None = None
    vscode_ext_src: pathlib.Path | None = None
    vscode_ext_dst: pathlib.Path | None = None
    herdr_desktop_modes: list[str] = []
    herdr_snippet_path: pathlib.Path | None = None
    starship_snippet_path: pathlib.Path | None = None
    joplin_chrome_src: pathlib.Path | None = None
    joplin_style_src: pathlib.Path | None = None
    wt_scheme_src: pathlib.Path | None = None
    wt_settings_path: pathlib.Path | None = None
    wt_bg_src: pathlib.Path | None = None
    wt_bg_dst: pathlib.Path | None = None
    npp_xml_src: pathlib.Path | None = None
    kde_scheme_name: str | None = None
    bat_installed = False
    kitty_conf_src: pathlib.Path | None = None
    kitty_ff_src: pathlib.Path | None = None
    term_ff_src: pathlib.Path | None = None
    backups: list[str] = []
    reload_info: dict[str, Any] = {}

    if "antigravity-desktop" in targets:
        src_plugin = pack_dir / "antigravity-desktop" / slug
        ensure_contained_non_symlink(src_plugin, pack_dir, "antigravity-desktop plugin source")
        if src_plugin.is_dir():
            agy_plugin_src = src_plugin
            agy_plugin_dst = home / ".gemini/config/plugins" / slug
            actions.append({
                "kind": "COPY_PLUGIN",
                "detail": f"{src_plugin} -> {agy_plugin_dst} (backs up existing & preserves assets/)",
            })

    if "kitty" in targets and not _is_windows():
        k_pack = pack_dir / "kitty"
        k_primary = k_pack / f"{slug}.conf"
        if k_primary.is_file():
            ensure_contained_non_symlink(k_primary, pack_dir, "kitty theme source")
            kitty_conf_src = k_primary
            k_themes_dst = kitty_dir / "themes"
            copy_ops.append((k_primary, k_themes_dst / f"{slug}.conf", MAX_CONFIG_BYTES))
            actions.append({"kind": "COPY", "detail": f"{k_primary} -> {k_themes_dst / f'{slug}.conf'}"})
            for bg_file in sorted(k_pack.glob(f"{slug}-bg.*")):
                if bg_file.suffix.lower() in ALLOWED_RASTER_EXTS:
                    ensure_contained_non_symlink(bg_file, pack_dir, "kitty wallpaper source")
                    copy_ops.append((bg_file, k_themes_dst / bg_file.name, MAX_KITTY_RASTER_BYTES))
                    actions.append({"kind": "COPY", "detail": f"{bg_file} -> {k_themes_dst / bg_file.name}"})
            actions.append({
                "kind": "UPDATE_KITTY_CONF",
                "detail": f"{kitty_dir / 'kitty.conf'} (swap managed include for {slug})",
            })

    if "fastfetch" in targets and not args.no_fastfetch:
        ff_pack = pack_dir / "fastfetch"
        if _is_windows():
            w_ff = ff_pack / f"{slug}-terminal-app.jsonc"
            if w_ff.is_file():
                ensure_contained_non_symlink(w_ff, pack_dir, "windows fastfetch source")
                kitty_ff_src = w_ff
                actions.append({"kind": "SYNC_FASTFETCH", "detail": f"{ff_dir / 'config.jsonc'} (Windows-safe small logo profile)"})
        else:
            k_ff = ff_pack / f"{slug}-fastfetch.jsonc"
            if k_ff.is_file():
                ensure_contained_non_symlink(k_ff, pack_dir, "kitty fastfetch source")
                kitty_ff_src = k_ff
                k_themes_dst = kitty_dir / "themes"
                copy_ops.append((k_ff, k_themes_dst / f"{slug}-fastfetch.jsonc", MAX_CONFIG_BYTES))
                actions.append({"kind": "COPY", "detail": f"{k_ff} -> {k_themes_dst / f'{slug}-fastfetch.jsonc'}"})
                for logo_file in sorted(ff_pack.glob(f"{slug}-logo.*")):
                    if logo_file.suffix.lower() in ALLOWED_RASTER_EXTS:
                        ensure_contained_non_symlink(logo_file, pack_dir, "fastfetch logo source")
                        copy_ops.append((logo_file, k_themes_dst / logo_file.name, MAX_KITTY_RASTER_BYTES))
                        actions.append({"kind": "COPY", "detail": f"{logo_file} -> {k_themes_dst / logo_file.name}"})
                actions.append({"kind": "SYNC_FASTFETCH", "detail": f"{ff_dir / 'config.jsonc'} (Kitty graphics profile)"})

    if ("fastfetch" in targets or "terminal-app" in targets) and _is_macos() and not args.no_fastfetch:
        t_ff = pack_dir / "fastfetch" / f"{slug}-terminal-app.jsonc"
        if t_ff.is_file():
            ensure_contained_non_symlink(t_ff, pack_dir, "terminal-app fastfetch source")
            term_ff_src = t_ff
            actions.append({
                "kind": "SYNC_FASTFETCH_TERM",
                "detail": f"{ff_dir / 'terminal-app.jsonc'} (macOS Terminal.app profile)",
            })

    if "herdr-desktop" in targets and not _is_windows():
        dest_dir = home / ".config/herdr-app/themes"
        for mode in variants:
            src = pack_dir / "herdr-desktop" / f"{slug}-{mode}.json"
            ensure_contained_non_symlink(src, pack_dir, "herdr-desktop theme source")
            if src.is_file():
                herdr_desktop_modes.append(mode)
                copy_ops.append((src, dest_dir / src.name, MAX_CONFIG_BYTES))
                actions.append({"kind": "COPY", "detail": f"{src} -> {dest_dir / src.name}"})
        if herdr_desktop_modes:
            actions.append({"kind": "UPDATE_JSON", "detail": f"{home / '.config/herdr-app/settings.json'} (merge 'theme' key)"})

    if "herdr-tui" in targets and not _is_windows():
        snippet = pack_dir / "herdr/herdr-theme-snippet.toml"
        ensure_contained_non_symlink(snippet, pack_dir, "herdr-tui snippet")
        if snippet.is_file():
            herdr_snippet_path = snippet
            actions.append({"kind": "UPDATE_TOML", "detail": f"{home / '.config/herdr/config.toml'} (replace [theme*])"})

    if "codex" in targets:
        dest_dir = home / ".codex/themes"
        for mode in variants:
            src = pack_dir / "codex" / f"{slug}-{mode}.tmTheme"
            ensure_contained_non_symlink(src, pack_dir, "codex theme source")
            if src.is_file():
                copy_ops.append((src, dest_dir / src.name, MAX_CONFIG_BYTES))
                actions.append({"kind": "COPY", "detail": f"{src} -> {dest_dir / src.name}"})

    if "claude-code" in targets:
        dest_dir = home / ".claude/themes"
        for mode in variants:
            src = pack_dir / "claude-code" / f"{slug}-{mode}.json"
            ensure_contained_non_symlink(src, pack_dir, "claude-code theme source")
            if src.is_file():
                copy_ops.append((src, dest_dir / src.name, MAX_CONFIG_BYTES))
                actions.append({"kind": "COPY", "detail": f"{src} -> {dest_dir / src.name}"})

    if "device-wallpapers" in targets:
        dw_pack = pack_dir / "device-wallpapers"
        if dw_pack.is_dir():
            ensure_contained_non_symlink(dw_pack, pack_dir, "device-wallpapers source dir")
            dw_dst = wallpaper_dir / slug
            dw_marker_dst = dw_dst / ".theme-craft-owner"
            dw_files = [
                dwf for dwf in sorted(dw_pack.iterdir())
                if dwf.is_file() and dwf.suffix.lower() in ALLOWED_RASTER_EXTS
            ]
            for dwf in dw_files:
                ensure_contained_non_symlink(dwf, pack_dir, f"device wallpaper {dwf.name}")
                copy_ops.append((dwf, dw_dst / dwf.name, MAX_KITTY_RASTER_BYTES))
                actions.append({"kind": "SAVE_WALLPAPER", "detail": f"{dwf} -> {dw_dst / dwf.name} (save-only, never auto-applied)"})
            if dw_files:
                actions.append({"kind": "WRITE_MARKER", "detail": f"{dw_marker_dst} (ownership marker for safe removal)"})

    if "vscode" in targets:
        vs_src = pack_dir / "vscode" / f"theme-craft-{slug}"
        if vs_src.is_dir():
            ensure_contained_non_symlink(vs_src, pack_dir, "vscode extension source")
            vscode_ext_src = vs_src
            vscode_ext_dst = home / ".vscode/extensions" / f"theme-craft-{slug}"
            actions.append({"kind": "COPY_EXTENSION", "detail": f"{vs_src} -> {vscode_ext_dst}"})

    if "kde-plasma" in targets and sys.platform.startswith("linux"):
        kp_name = xt.kde_scheme_filename(palette["name"], slug)
        kp_src = pack_dir / "kde-plasma" / kp_name
        if kp_src.is_file():
            ensure_contained_non_symlink(kp_src, pack_dir, "kde-plasma colors source")
            kde_scheme_name = kp_name.removesuffix(".colors")
            kp_dst = home / ".local/share/color-schemes" / kp_name
            copy_ops.append((kp_src, kp_dst, MAX_CONFIG_BYTES))
            actions.append({"kind": "COPY", "detail": f"{kp_src} -> {kp_dst} (+ plasma-apply-colorscheme)"})

    if "vim" in targets:
        vm_src = pack_dir / "vim" / f"{slug}.vim"
        if vm_src.is_file():
            ensure_contained_non_symlink(vm_src, pack_dir, "vim colorscheme source")
            vm_dst = _vim_colors_dir(home) / vm_src.name
            copy_ops.append((vm_src, vm_dst, MAX_CONFIG_BYTES))
            actions.append({"kind": "COPY", "detail": f"{vm_src} -> {vm_dst}"})

    if "joplin" in targets:
        uc_src = pack_dir / "joplin/userchrome.css"
        us_src = pack_dir / "joplin/userstyle.css"
        if uc_src.is_file():
            ensure_contained_non_symlink(uc_src, pack_dir, "joplin userchrome.css")
            joplin_chrome_src = uc_src
            actions.append({"kind": "UPDATE_CSS", "detail": f"{home / '.config/joplin-desktop/userchrome.css'}"})
        if us_src.is_file():
            ensure_contained_non_symlink(us_src, pack_dir, "joplin userstyle.css")
            joplin_style_src = us_src
            actions.append({"kind": "UPDATE_CSS", "detail": f"{home / '.config/joplin-desktop/userstyle.css'}"})

    if "starship" in targets:
        ss_src = pack_dir / "starship" / f"{slug}-palette.toml"
        if ss_src.is_file():
            ensure_contained_non_symlink(ss_src, pack_dir, "starship palette snippet")
            starship_snippet_path = ss_src
            actions.append({"kind": "UPDATE_TOML", "detail": f"{home / '.config/starship.toml'} (merge [palettes.{slug}])"})

    if "btop" in targets and not _is_windows():
        bt_src = pack_dir / "btop" / f"{slug}.theme"
        if bt_src.is_file():
            ensure_contained_non_symlink(bt_src, pack_dir, "btop theme source")
            bt_dst = home / ".config/btop/themes" / bt_src.name
            copy_ops.append((bt_src, bt_dst, MAX_CONFIG_BYTES))
            actions.append({"kind": "COPY", "detail": f"{bt_src} -> {bt_dst}"})

    if "bat" in targets:
        ba_dst_dir = _bat_themes_dir(home, custom_home)
        for mode in variants:
            ba_src = pack_dir / "bat" / f"{slug}-{mode}.tmTheme"
            if ba_src.is_file():
                ensure_contained_non_symlink(ba_src, pack_dir, "bat tmTheme source")
                ba_dst = ba_dst_dir / ba_src.name
                copy_ops.append((ba_src, ba_dst, MAX_CONFIG_BYTES))
                actions.append({"kind": "COPY", "detail": f"{ba_src} -> {ba_dst}"})
                bat_installed = True

    if "windows-terminal" in targets and _is_windows():
        wt_src = pack_dir / "windows-terminal" / f"{slug}-scheme.json"
        if wt_src.is_file():
            ensure_contained_non_symlink(wt_src, pack_dir, "windows-terminal scheme source")
            wt_cfg = _find_windows_terminal_settings(home, custom_home)
            if wt_cfg is None:
                wt_cfg = _wt_settings_candidates(home, custom_home)[0]
            wt_scheme_src = wt_src
            wt_settings_path = wt_cfg
            for wbg in sorted((pack_dir / "windows-terminal").glob(f"{slug}-bg.*")):
                if wbg.suffix.lower() in ALLOWED_RASTER_EXTS:
                    ensure_contained_non_symlink(wbg, pack_dir, "windows-terminal wallpaper source")
                    wt_bg_src = wbg
                    wt_bg_dst = wt_cfg.parent / "theme-craft-assets" / wbg.name
                    copy_ops.append((wt_bg_src, wt_bg_dst, MAX_KITTY_RASTER_BYTES))
                    actions.append({"kind": "COPY", "detail": f"{wt_bg_src} -> {wt_bg_dst}"})
                    break
            actions.append({"kind": "UPDATE_WT_JSON", "detail": f"{wt_cfg} (merge '{slug}' schemes + optional wallpaper)"})

    if "notepad-plus-plus" in targets and _is_windows():
        np_src = pack_dir / "notepad-plus-plus" / f"{slug}.xml"
        if np_src.is_file():
            ensure_contained_non_symlink(np_src, pack_dir, "notepad-plus-plus xml source")
            npp_xml_src = np_src
            np_dst = _npp_themes_dir(home, custom_home) / np_src.name
            copy_ops.append((np_src, np_dst, MAX_CONFIG_BYTES))
            actions.append({"kind": "COPY", "detail": f"{np_src} -> {np_dst}"})

    if args.apply:
        # Phase 1: pre-validate every source, destination, symlink/reparse chain, JSON, and TOML before reading live targets or mutating state.
        settings_path = home / ".config/herdr-app/settings.json"
        cfg_path = home / ".config/herdr/config.toml"
        starship_cfg_path = home / ".config/starship.toml"
        joplin_dir = home / ".config/joplin-desktop"

        all_dst_checks: list[tuple[pathlib.Path, pathlib.Path, str]] = []
        for _, dst, _ in copy_ops:
            if dst.is_relative_to(home):
                base = home
            elif dst.is_relative_to(wallpaper_dir):
                base = wallpaper_dir
            elif dst.is_relative_to(kitty_dir):
                base = kitty_dir
            elif dst.is_relative_to(_appdata_roaming(home, custom_home)):
                base = _appdata_roaming(home, custom_home)
            elif dst.is_relative_to(_appdata_local(home, custom_home)):
                base = _appdata_local(home, custom_home)
            else:
                base = ff_dir
            all_dst_checks.append((base, dst, f"destination {dst.name}"))
        if wt_settings_path is not None:
            wt_base = home if wt_settings_path.is_relative_to(home) else _appdata_local(home, custom_home)
            all_dst_checks.append((wt_base, wt_settings_path, "windows-terminal settings.json"))
        if kitty_conf_src is not None:
            k_base = home if (kitty_dir / "kitty.conf").is_relative_to(home) else kitty_dir
            all_dst_checks.append((k_base, kitty_dir / "kitty.conf", "kitty.conf"))
        if kitty_ff_src is not None:
            f_base = home if (ff_dir / "config.jsonc").is_relative_to(home) else ff_dir
            all_dst_checks.append((f_base, ff_dir / "config.jsonc", "fastfetch config.jsonc"))
        if term_ff_src is not None:
            t_base = home if (ff_dir / "terminal-app.jsonc").is_relative_to(home) else ff_dir
            all_dst_checks.append((t_base, ff_dir / "terminal-app.jsonc", "terminal-app.jsonc"))
        if agy_plugin_dst is not None:
            all_dst_checks.append((home, agy_plugin_dst, "antigravity-desktop plugin destination"))
        if vscode_ext_dst is not None:
            all_dst_checks.append((home, vscode_ext_dst, "vscode extension destination"))
        if joplin_chrome_src is not None:
            all_dst_checks.append((home, joplin_dir / "userchrome.css", "joplin userchrome.css"))
        if joplin_style_src is not None:
            all_dst_checks.append((home, joplin_dir / "userstyle.css", "joplin userstyle.css"))
        if starship_snippet_path is not None:
            all_dst_checks.append((home, starship_cfg_path, "starship.toml"))
        if herdr_desktop_modes:
            all_dst_checks.append((home, settings_path, "herdr-desktop settings.json"))
        if herdr_snippet_path is not None:
            all_dst_checks.append((home, cfg_path, "herdr-tui config.toml"))
        for base, dst, lbl in all_dst_checks:
            _reject_symlink_chain(base, dst, lbl)

        for src, dst, _ in copy_ops:
            if _is_reparse_or_symlink(src):
                die(f"Refusing to copy from symlink/reparse source: {src}", 2)
            if _is_reparse_or_symlink(dst):
                die(f"Refusing to overwrite symlink/reparse destination: {dst}", 2)

        agy_allowed_files: list[str] = []
        agy_bak_root = home / ".gemini/config/theme-craft-backups"
        if agy_plugin_src and agy_plugin_dst:
            reject_symlinks_in_tree(agy_plugin_src, "plugin source")
            if _is_reparse_or_symlink(agy_plugin_dst):
                die(f"Refusing symlink plugin destination: {agy_plugin_dst}", 2)
            if agy_plugin_dst.is_dir():
                reject_symlinks_in_tree(agy_plugin_dst, "existing plugin")
            # PI-ADV-R2-01 & TC-R3-03: strict theme-only tree allowlist + assets/SVGs + theme JSONs in Phase 1.
            p_errs, agy_allowed_files = validate_agy_desktop_plugin_tree(agy_plugin_src)
            if p_errs:
                die(f"Antigravity Desktop plugin allowlist validation failed: {'; '.join(p_errs)}", 2)
            _reject_symlink_chain(home, agy_bak_root, "antigravity-desktop backup root")
            assets_src_dir = agy_plugin_src / "assets"
            if assets_src_dir.is_dir():
                for af in sorted(assets_src_dir.iterdir()):
                    a_errs, _ = validate_asset_file(af, f"plugin asset {af.name}", for_agy=True)
                    if a_errs:
                        die(f"Antigravity Desktop plugin asset validation failed: {'; '.join(a_errs)}", 2)
            themes_src_dir = agy_plugin_src / "themes"
            for tf in sorted(themes_src_dir.glob("*.json")):
                try:
                    t_data = xt._json_loads_no_dups(_read_text_nofollow(tf, tf.name))
                except Exception as exc:
                    die(f"Antigravity Desktop theme {tf.name} invalid JSON: {exc}", 2)
                if not isinstance(t_data, dict):
                    die(f"Antigravity Desktop theme {tf.name} root must be an object.", 2)
                t_wps = t_data.get("wallpapers")
                if isinstance(t_wps, dict):
                    for surf, entry in t_wps.items():
                        if surf not in ALLOWED_AGY_WALLPAPER_SURFACES or not isinstance(entry, dict) or not isinstance(entry.get("src"), str):
                            die(f"Antigravity Desktop theme {tf.name} invalid wallpapers.{surf}.", 2)
                        wp_src = agy_plugin_src / entry["src"]
                        ensure_contained_non_symlink(wp_src, agy_plugin_src, f"{tf.name} wallpapers.{surf}")
                        w_errs, _ = validate_asset_file(wp_src, f"{tf.name} wallpapers.{surf}", for_agy=True)
                        if w_errs:
                            die(f"Antigravity Desktop wallpaper validation failed: {'; '.join(w_errs)}", 2)

        # TC-R3-03: validate copied raster/JSON/plist/text theme files in Phase 1 and cache audited bytes for Phase 2.
        validated_npp_xml_text: str | None = None
        validated_copy_bytes: dict[pathlib.Path, bytes] = {}
        for src, dst, max_b in copy_ops:
            if src.suffix.lower() in ALLOWED_RASTER_EXTS:
                r_errs, _ = validate_asset_file(src, f"raster {src.name}", for_agy=False)
                if r_errs:
                    die(f"Raster validation failed: {'; '.join(r_errs)}", 2)
                validated_copy_bytes[src] = _read_bytes_nofollow(src, f"raster {src.name}", max_bytes=max_b)
            elif src.suffix.lower() == ".json":
                try:
                    raw_j_text = _read_text_nofollow(src, src.name)
                    j_obj = xt._json_loads_no_dups(raw_j_text)
                    if not isinstance(j_obj, dict):
                        die(f"JSON theme root must be an object: {src.name}", 2)
                    j_errs: list[str] = []
                    xt._scan_json_strings(j_obj, src.name, j_errs)
                    if j_errs:
                        die(f"JSON theme validation failed ({src.name}): {'; '.join(j_errs)}", 2)
                    validated_copy_bytes[src] = raw_j_text.encode("utf-8")
                except SystemExit:
                    raise
                except Exception as exc:
                    die(f"Invalid JSON theme file {src.name}: {exc}", 2)
            elif src.suffix.lower() == ".tmtheme":
                try:
                    raw_tm = _read_bytes_nofollow(src, src.name, max_bytes=MAX_CONFIG_BYTES)
                    tm_errs = validate_tmtheme_plist_bytes(raw_tm, src.name)
                    if tm_errs:
                        die(f"tmTheme plist validation failed ({src.name}): {'; '.join(tm_errs)}", 2)
                    validated_copy_bytes[src] = raw_tm
                except SystemExit:
                    raise
                except Exception as exc:
                    die(f"Invalid plist theme file {src.name}: {exc}", 2)
            elif src.suffix.lower() == ".vim":
                raw_v_text = _read_text_nofollow(src, src.name)
                v_errs = xt.validate_vim_colorscheme(raw_v_text, slug=slug)
                if v_errs:
                    die(f"Vim colorscheme validation failed ({src.name}): {'; '.join(v_errs)}", 2)
                validated_copy_bytes[src] = raw_v_text.encode("utf-8")
            elif src.suffix.lower() == ".colors":
                raw_k_text = _read_text_nofollow(src, src.name)
                k_errs = xt.validate_kde_plasma_colors(raw_k_text, slug=slug)
                if k_errs:
                    die(f"KDE Plasma .colors validation failed ({src.name}): {'; '.join(k_errs)}", 2)
                validated_copy_bytes[src] = raw_k_text.encode("utf-8")
            elif src.suffix.lower() == ".theme":
                raw_b_text = _read_text_nofollow(src, src.name)
                b_errs = xt.validate_btop_theme(raw_b_text)
                if b_errs:
                    die(f"btop theme validation failed ({src.name}): {'; '.join(b_errs)}", 2)
                validated_copy_bytes[src] = raw_b_text.encode("utf-8")
            elif src.suffix.lower() == ".xml" and npp_xml_src is not None and src == npp_xml_src:
                validated_npp_xml_text = _read_text_nofollow(src, src.name)
                np_errs = xt.validate_notepad_pp_xml(validated_npp_xml_text)
                if np_errs:
                    die(f"Notepad++ XML validation failed ({src.name}): {'; '.join(np_errs)}", 2)
                validated_copy_bytes[src] = validated_npp_xml_text.encode("utf-8")

        new_settings_text: str | None = None
        if herdr_desktop_modes:
            if _is_reparse_or_symlink(settings_path):
                die(f"Refusing symlink destination: {settings_path}", 2)
            if settings_path.is_file():
                try:
                    settings_data = xt._json_loads_no_dups(_read_text_nofollow(settings_path, "herdr-app settings.json"))
                except Exception as exc:
                    die(f"Existing Herdr Desktop settings.json is invalid JSON: {exc}", 2)
                if not isinstance(settings_data, dict):
                    die("Existing Herdr Desktop settings.json root must be a JSON object.", 2)
            else:
                settings_data = {}
            settings_data["theme"] = (
                {m: f"{slug}-{m}" for m in ("dark", "light") if m in herdr_desktop_modes}
                if len(herdr_desktop_modes) == 2
                else f"{slug}-{herdr_desktop_modes[0]}"
            )
            new_settings_text = json.dumps(settings_data, indent=2) + "\n"

        new_toml_text: str | None = None
        if herdr_snippet_path is not None:
            if _is_reparse_or_symlink(cfg_path):
                die(f"Refusing symlink destination: {cfg_path}", 2)
            ht_snip_text = _read_text_nofollow(herdr_snippet_path, "herdr theme snippet")
            try:
                validate_herdr_theme_snippet(ht_snip_text)
            except Exception as exc:
                die(f"Herdr theme snippet failed allowlist validation: {exc}", 2)
            existing_text = _read_text_nofollow(cfg_path, "herdr config.toml") if cfg_path.is_file() else ""
            candidate_toml = replace_herdr_theme_sections(existing_text, ht_snip_text)
            try:
                tomllib.loads(candidate_toml)
            except Exception as exc:
                die(f"Generated Herdr TUI config.toml failed validation: {exc}", 2)
            new_toml_text = candidate_toml

        # Validate Kitty & Fastfetch configs in-memory before ANY live file mutation (TC-B01, TC-B06, TC-B10).
        default_kitty_dir = (pathlib.Path.home() / ".config/kitty").resolve()
        custom_kitty_prefix = f"{kitty_dir.resolve()}/themes/" if kitty_dir.resolve() != default_kitty_dir else None

        kitty_conf_text: str | None = None
        if kitty_conf_src is not None:
            raw_k_text = _read_text_nofollow(kitty_conf_src, "kitty theme")
            k_kv, k_allow_errs = kctl._validate_theme_directives_allowlist(raw_k_text)
            if k_allow_errs:
                die(f"Kitty theme failed allowlist validation: {'; '.join(k_allow_errs)}", 2)
            bg_val = k_kv.get("background_image", "none").strip()
            if bg_val and bg_val.lower() != "none":
                single_bg = _extract_single_theme_asset_name(bg_val, "background_image")
                if not single_bg:
                    die(f"Kitty theme background_image must be a single safe filename under ~/.config/kitty/themes/: {bg_val}", 2)
                bg_errs, _ = validate_asset_file(pack_dir / "kitty" / single_bg, "background_image", for_agy=False)
                if bg_errs:
                    die(f"Kitty theme background_image validation failed: {'; '.join(bg_errs)}", 2)
            if custom_kitty_prefix is not None:
                out_lines: list[str] = []
                for line in raw_k_text.splitlines():
                    m_bg = re.match(r"^(\s*background_image\s+)(.+)$", line)
                    if m_bg:
                        single = _extract_single_theme_asset_name(m_bg.group(2).strip(), "background_image")
                        if single:
                            line = f"{m_bg.group(1)}{custom_kitty_prefix}{single}"
                    out_lines.append(line)
                kitty_conf_text = "\n".join(out_lines) + ("\n" if raw_k_text.endswith("\n") else "")
            else:
                kitty_conf_text = raw_k_text

        kitty_ff_text: str | None = None
        if kitty_ff_src is not None:
            raw_ff_text = _read_text_nofollow(kitty_ff_src, "kitty fastfetch config")
            try:
                ff_parsed = kctl.parse_jsonc(raw_ff_text)
            except kctl.ThemeError as exc:
                die(f"Invalid Kitty Fastfetch JSONC: {exc}", 2)
            if not isinstance(ff_parsed, dict):
                die("Kitty Fastfetch JSONC root must be an object.", 2)
            # Validate allowlist strictly BEFORE touching live files (even when kitty target is omitted!).
            k_ff_check_errs: list[str] = []
            kctl._scan_json_strings(ff_parsed, "kitty fastfetch", k_ff_check_errs)
            ff_mods = ff_parsed.get("modules")
            if ff_mods is not None:
                if not isinstance(ff_mods, list):
                    k_ff_check_errs.append("modules must be a list")
                else:
                    for idx, mod in enumerate(ff_mods):
                        mt = mod if isinstance(mod, str) else (mod.get("type") if isinstance(mod, dict) else None)
                        if not isinstance(mt, str) or mt.lower() not in kctl.ALLOWED_FASTFETCH_MODULE_TYPES:
                            k_ff_check_errs.append(f"Disallowed Fastfetch module[{idx}] '{mt}'")
            ff_logo = ff_parsed.get("logo")
            if ff_logo is not None:
                if isinstance(ff_logo, str):
                    logo_s = ff_logo.strip()
                    if (
                        _has_forbidden_chars(ff_logo)
                        or ".." in logo_s
                        or "/" in logo_s
                        or "\\" in logo_s
                        or "://" in logo_s
                        or logo_s.startswith("~")
                        or "." in logo_s
                        or (logo_s and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", logo_s))
                    ):
                        k_ff_check_errs.append(f"Disallowed Fastfetch string logo path: {ff_logo}")
                elif isinstance(ff_logo, dict):
                    rt = ff_logo.get("type", "")
                    if not isinstance(rt, str):
                        k_ff_check_errs.append(f"Disallowed Fastfetch logo.type '{rt}' (must be string)")
                        ltype = ""
                    else:
                        ltype = rt.strip().lower()
                        if ltype not in kctl.ALLOWED_FASTFETCH_LOGO_TYPES:
                            k_ff_check_errs.append(f"Disallowed Fastfetch logo.type '{ltype}'")
                        elif ltype in kctl.ASCII_LOGO_TYPES:
                            k_ff_check_errs.append(
                                f"Fastfetch logo.type '{ltype}' is not supported for install"
                            )
                        elif _is_windows() and ltype not in ALLOWED_TERMINAL_APP_LOGO_TYPES:
                            k_ff_check_errs.append(
                                f"Windows Fastfetch logo.type '{ltype}' must be one of {sorted(ALLOWED_TERMINAL_APP_LOGO_TYPES)}"
                            )
                    lsrc = ff_logo.get("source")
                    if lsrc is not None:
                        if not isinstance(lsrc, str):
                            k_ff_check_errs.append("Fastfetch logo.source must be a string")
                        elif lsrc.strip():
                            s_val = lsrc.strip()
                            if ltype in ("small", "builtin", "none"):
                                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s_val):
                                    k_ff_check_errs.append(f"Disallowed Fastfetch {ltype} logo.source: {s_val}")
                            elif (
                                ltype in kctl.RASTER_LOGO_TYPES
                                or "/" in s_val
                                or "\\" in s_val
                                or s_val.startswith("~")
                                or "." in s_val
                            ):
                                single = _extract_single_theme_asset_name(s_val, "logo.source")
                                if not single:
                                    k_ff_check_errs.append(
                                        f"Fastfetch logo.source must be a single safe filename under ~/.config/kitty/themes/: {s_val}"
                                    )
                                else:
                                    cand_pack_logo = pack_dir / "fastfetch" / single
                                    a_errs, _ = validate_asset_file(cand_pack_logo, "fastfetch logo.source", for_agy=False)
                                    k_ff_check_errs.extend(a_errs)
                                    if custom_kitty_prefix is not None:
                                        ff_logo["source"] = f"{custom_kitty_prefix}{single}"
                            elif ltype in ("", "auto", "small", "builtin", "none") and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s_val):
                                k_ff_check_errs.append(f"Disallowed Fastfetch {ltype or 'auto'} logo.source: {s_val}")
                else:
                    k_ff_check_errs.append("Fastfetch logo must be a string or object")
            if k_ff_check_errs:
                die(f"Kitty Fastfetch failed allowlist validation: {'; '.join(k_ff_check_errs)}", 2)
            if custom_kitty_prefix is not None and isinstance(ff_logo, dict) and isinstance(ff_logo.get("source"), str):
                kitty_ff_text = json.dumps(ff_parsed, indent=2) + "\n"
            else:
                kitty_ff_text = raw_ff_text

        term_ff_text: str | None = None
        if term_ff_src is not None:
            term_ff_text = _read_text_nofollow(term_ff_src, "terminal-app fastfetch config")
            try:
                t_parsed = kctl.parse_jsonc(term_ff_text)
                if not isinstance(t_parsed, dict):
                    raise kctl.ThemeError("root must be object")
                _, t_errs, _ = kctl.validate_fastfetch_parsed_object(t_parsed, ff_dir)
                t_logo = t_parsed.get("logo")
                if isinstance(t_logo, dict):
                    t_ltype = str(t_logo.get("type", "")).strip().lower()
                    if t_ltype not in ALLOWED_TERMINAL_APP_LOGO_TYPES:
                        t_errs.append(
                            f"Terminal.app Fastfetch logo.type '{t_ltype}' must be one of {sorted(ALLOWED_TERMINAL_APP_LOGO_TYPES)}"
                        )
                if t_errs:
                    die(f"Terminal.app Fastfetch failed allowlist validation: {'; '.join(t_errs)}", 2)
            except kctl.ThemeError as exc:
                die(f"Invalid Terminal.app Fastfetch JSONC: {exc}", 2)

        # Reject symlinked intermediate parent directories for ALL write destinations (TC-R1-B03, TC-R2-S01).
        vscode_allowed_files: list[str] = []
        vscode_bak_root = home / ".vscode/theme-craft-backups"
        if vscode_ext_src and vscode_ext_dst:
            reject_symlinks_in_tree(vscode_ext_src, "vscode extension source")
            if _is_reparse_or_symlink(vscode_ext_dst):
                die(f"Refusing symlink vscode extension destination: {vscode_ext_dst}", 2)
            if vscode_ext_dst.is_dir():
                reject_symlinks_in_tree(vscode_ext_dst, "existing vscode extension")
            vs_errs, vscode_allowed_files = xt.validate_vscode_extension(
                vscode_ext_src, _read_text_nofollow, ensure_contained_non_symlink
            )
            if vs_errs:
                die(f"VS Code extension failed theme-only allowlist validation: {'; '.join(vs_errs)}", 2)
            _reject_symlink_chain(home, vscode_bak_root, "vscode backup root")

        new_starship_text: str | None = None
        if starship_snippet_path is not None:
            _reject_symlink_chain(home, starship_cfg_path, "starship config.toml")
            if _is_reparse_or_symlink(starship_cfg_path):
                die(f"Refusing symlink destination: {starship_cfg_path}", 2)
            existing_ss = _read_text_nofollow(starship_cfg_path, "starship.toml") if starship_cfg_path.is_file() else ""
            try:
                cand_ss = xt.merge_starship_toml(
                    existing_ss,
                    slug,
                    _read_text_nofollow(starship_snippet_path, "starship palette snippet"),
                )
                tomllib.loads(cand_ss)
            except Exception as exc:
                die(f"Starship palette snippet or merged starship.toml failed validation: {exc}", 2)
            new_starship_text = cand_ss

        joplin_chrome_text = _read_text_nofollow(joplin_chrome_src, "joplin userchrome.css") if joplin_chrome_src else None
        joplin_style_text = _read_text_nofollow(joplin_style_src, "joplin userstyle.css") if joplin_style_src else None
        if joplin_chrome_text is not None:
            jc_errs = xt.validate_css_safe(joplin_chrome_text, "joplin/userchrome.css")
            if jc_errs:
                die("; ".join(jc_errs), 2)
        if joplin_style_text is not None:
            js_errs = xt.validate_css_safe(joplin_style_text, "joplin/userstyle.css")
            if js_errs:
                die("; ".join(js_errs), 2)

        new_wt_settings_text: str | None = None
        if wt_scheme_src is not None and wt_settings_path is not None:
            wt_txt = _read_text_nofollow(wt_scheme_src, wt_scheme_src.name)
            wt_expected = {f"{palette['name']} ({m.capitalize()})" for m in palette["variants"].keys()}
            wt_errs = xt.validate_windows_terminal_schemes(wt_txt, expected_names=wt_expected)
            if wt_errs:
                die(f"Windows Terminal scheme validation failed: {'; '.join(wt_errs)}", 2)
            wt_schemes = xt._json_loads_no_dups(wt_txt)
            if _is_reparse_or_symlink(wt_settings_path):
                die(f"Refusing symlink/reparse destination: {wt_settings_path}", 2)
            if wt_settings_path.is_file():
                try:
                    raw_wt_cfg = _read_text_nofollow(wt_settings_path, "Windows Terminal settings.json")
                    existing_wt = kctl.parse_jsonc(raw_wt_cfg)
                except Exception as exc:
                    die(f"Existing Windows Terminal settings.json invalid JSONC: {exc}", 2)
                if not isinstance(existing_wt, dict):
                    die("Existing Windows Terminal settings.json root must be a JSON object.", 2)
            else:
                existing_wt = {}
            wp_opacity = None
            if wt_bg_dst is not None:
                surf = palette.get("surface") or DEFAULT_SURFACE
                wp_opacity = max(0.15, min(0.85, round(1.0 - float(surf.get("background_tint", 0.6)), 2)))
            merged_wt = xt.merge_windows_terminal_settings(
                existing_wt,
                wt_schemes,
                slug=slug,
                wallpaper_path=str(wt_bg_dst) if wt_bg_dst is not None else None,
                wallpaper_opacity=wp_opacity,
            )
            new_wt_settings_text = json.dumps(merged_wt, indent=2) + "\n"

        # TC-R3-04: stage and audit Kitty + Fastfetch bundle in a temp dir BEFORE mutating live dirs!
        if kitty_conf_src is not None or kitty_ff_src is not None:
            with tempfile.TemporaryDirectory(prefix="theme-craft-stage-") as stage_tmp:
                stage_dir = pathlib.Path(stage_tmp)
                stage_themes = stage_dir / "themes"
                stage_themes.mkdir(parents=True, exist_ok=True)
                for src, dst, max_b in copy_ops:
                    if dst.parent == kitty_dir / "themes" and src != kitty_conf_src and src != kitty_ff_src:
                        safe_copy_file(src, stage_themes / dst.name, max_bytes=max_b)
                if kitty_conf_src is not None:
                    staged_k_text = kitty_conf_text or ""
                    if custom_kitty_prefix is not None:
                        staged_k_text = staged_k_text.replace(custom_kitty_prefix, f"{stage_themes}/")
                    else:
                        staged_k_text = staged_k_text.replace("~/.config/kitty/themes/", f"{stage_themes}/")
                    atomic_write_text(stage_themes / f"{slug}.conf", staged_k_text, default_mode=0o600)
                if kitty_ff_src is not None:
                    staged_ff_text = kitty_ff_text or ""
                    staged_ff_text = staged_ff_text.replace(
                        custom_kitty_prefix or "~/.config/kitty/themes/", f"{stage_themes}/"
                    )
                    atomic_write_text(stage_themes / f"{slug}-fastfetch.jsonc", staged_ff_text, default_mode=0o600)
                if kitty_conf_src is not None:
                    k_audit = kctl.audit_theme_file(stage_dir, slug)
                    if not k_audit["passed"]:
                        die(f"Staged Kitty theme '{slug}' failed audit (no live files modified): {'; '.join(k_audit['errors'])}", 1)
                else:
                    ff_audit = kctl.audit_fastfetch_bundle(stage_dir, slug)
                    if ff_audit["errors"]:
                        die(f"Staged Fastfetch bundle '{slug}' failed audit (no live files modified): {'; '.join(ff_audit['errors'])}", 1)

        # Phase 2: apply validated writes atomically with exclusive backups (never re-read Phase 1 audited sources).
        for src, dst, max_b in copy_ops:
            if kitty_conf_src is not None and src == kitty_conf_src:
                atomic_write_text(dst, kitty_conf_text or "", default_mode=0o600)
            elif kitty_ff_src is not None and src == kitty_ff_src:
                atomic_write_text(dst, kitty_ff_text or "", default_mode=0o600)
            elif npp_xml_src is not None and src == npp_xml_src and validated_npp_xml_text is not None:
                atomic_write_text(dst, validated_npp_xml_text, default_mode=0o600)
            elif src in validated_copy_bytes:
                atomic_write_bytes(dst, validated_copy_bytes[src], default_mode=0o600)
            else:
                safe_copy_file(src, dst, max_bytes=max_b)

        if "device-wallpapers" in targets:
            dw_dst_m = wallpaper_dir / slug
            if any(dst.parent == dw_dst_m for _, dst, _ in copy_ops):
                atomic_write_text(dw_dst_m / ".theme-craft-owner", f"{slug}\n", default_mode=0o644)

        is_real_home = home.resolve() == pathlib.Path.home().resolve()
        is_real_kitty = is_real_home and kitty_dir.resolve() == (pathlib.Path.home() / ".config/kitty").resolve()

        if kitty_conf_src is not None:
            k_conf_path = kitty_dir / "kitty.conf"
            existing_k = _read_text_nofollow(k_conf_path, "kitty.conf") if k_conf_path.is_file() else ""
            if existing_k:
                bkp = write_exclusive_backup(k_conf_path, existing_k)
                backups.append(str(bkp))
            new_k = kctl.rewrite_kitty_conf_include(existing_k, slug)
            atomic_write_text(k_conf_path, new_k, default_mode=0o600)
            if not args.no_reload and is_real_kitty:
                reload_info["kitty"] = kctl.reload_kitty_instances()

        if kitty_ff_src is not None and kitty_ff_text is not None:
            ff_cfg_path = ff_dir / "config.jsonc"
            if ff_cfg_path.is_file():
                bkp = write_exclusive_backup(ff_cfg_path, _read_text_nofollow(ff_cfg_path, "fastfetch config.jsonc"))
                backups.append(str(bkp))
            atomic_write_text(ff_cfg_path, kitty_ff_text, default_mode=0o600)

        if term_ff_text is not None:
            term_ff_dst = ff_dir / "terminal-app.jsonc"
            if term_ff_dst.is_file():
                bkp = write_exclusive_backup(
                    term_ff_dst, _read_text_nofollow(term_ff_dst, "fastfetch terminal-app.jsonc")
                )
                backups.append(str(bkp))
            atomic_write_text(term_ff_dst, term_ff_text, default_mode=0o600)

        if agy_plugin_src and agy_plugin_dst:
            plugins_parent = agy_plugin_dst.parent
            plugins_parent.mkdir(parents=True, exist_ok=True)
            stage_root = pathlib.Path(tempfile.mkdtemp(prefix=f".{slug}.stage-", dir=str(plugins_parent)))
            staged_plugin = stage_root / slug
            old_aside: pathlib.Path | None = None
            try:
                staged_plugin.mkdir(parents=True, exist_ok=True)
                for rel_f in agy_allowed_files:
                    src_f = agy_plugin_src / rel_f
                    dst_f = staged_plugin / rel_f
                    dst_f.parent.mkdir(parents=True, exist_ok=True)
                    max_b = MAX_AGY_RASTER_BYTES if rel_f.startswith("assets/") else MAX_CONFIG_BYTES
                    safe_copy_file(src_f, dst_f, max_bytes=max_b)
                if agy_plugin_dst.is_dir():
                    existing_assets = agy_plugin_dst / "assets"
                    incoming_assets = staged_plugin / "assets"
                    if existing_assets.is_dir() and not incoming_assets.exists():
                        reject_symlinks_in_tree(existing_assets, "existing plugin assets")
                        shutil.copytree(existing_assets, incoming_assets, symlinks=False)
                    agy_bak_root.mkdir(parents=True, exist_ok=True)
                    bak = next_backup_dir_path(agy_bak_root / slug)
                    shutil.copytree(agy_plugin_dst, bak, symlinks=False)
                    backups.append(str(bak))
                    old_aside = pathlib.Path(tempfile.mkdtemp(prefix=f".{slug}.old-", dir=str(plugins_parent))) / slug
                    os.replace(agy_plugin_dst, old_aside)
                    try:
                        os.replace(staged_plugin, agy_plugin_dst)
                    except Exception:
                        os.replace(old_aside, agy_plugin_dst)
                        raise
                else:
                    os.replace(staged_plugin, agy_plugin_dst)
            finally:
                if stage_root.exists():
                    shutil.rmtree(stage_root, ignore_errors=True)
                if old_aside is not None and old_aside.parent.exists():
                    shutil.rmtree(old_aside.parent, ignore_errors=True)

        if new_settings_text is not None:
            if settings_path.is_file():
                bkp = write_exclusive_backup(settings_path, _read_text_nofollow(settings_path, "settings.json"))
                backups.append(str(bkp))
            atomic_write_text(settings_path, new_settings_text)

        if new_toml_text is not None:
            if cfg_path.is_file():
                bkp = write_exclusive_backup(cfg_path, _read_text_nofollow(cfg_path, "config.toml"))
                backups.append(str(bkp))
            atomic_write_text(cfg_path, new_toml_text)
            if not args.no_reload and is_real_home and shutil.which("herdr"):
                proc = subprocess.run(
                    ["herdr", "server", "reload-config"],
                    text=True,
                    capture_output=True,
                    env=_minimal_subprocess_env(),
                    timeout=10,
                    check=False,
                )
                reload_info["herdr"] = {
                    "reloaded": proc.returncode == 0,
                    "detail": _sanitize_display(proc.stdout.strip() or proc.stderr.strip())[:400],
                }

        if vscode_ext_src and vscode_ext_dst:
            ext_parent = vscode_ext_dst.parent
            ext_parent.mkdir(parents=True, exist_ok=True)
            vs_stage = pathlib.Path(tempfile.mkdtemp(prefix=f".{slug}.vs-stage-", dir=str(ext_parent)))
            vs_staged = vs_stage / vscode_ext_dst.name
            vs_old: pathlib.Path | None = None
            try:
                vs_staged.mkdir(parents=True, exist_ok=True)
                for rel_f in vscode_allowed_files:
                    src_f = vscode_ext_src / rel_f
                    dst_f = vs_staged / rel_f
                    dst_f.parent.mkdir(parents=True, exist_ok=True)
                    safe_copy_file(src_f, dst_f, max_bytes=MAX_CONFIG_BYTES)
                if vscode_ext_dst.is_dir():
                    vscode_bak_root.mkdir(parents=True, exist_ok=True)
                    bak = next_backup_dir_path(vscode_bak_root / vscode_ext_dst.name)
                    shutil.copytree(vscode_ext_dst, bak, symlinks=False)
                    backups.append(str(bak))
                    vs_old = pathlib.Path(tempfile.mkdtemp(prefix=f".{slug}.vs-old-", dir=str(ext_parent))) / vscode_ext_dst.name
                    os.replace(vscode_ext_dst, vs_old)
                    try:
                        os.replace(vs_staged, vscode_ext_dst)
                    except Exception:
                        os.replace(vs_old, vscode_ext_dst)
                        raise
                else:
                    os.replace(vs_staged, vscode_ext_dst)
            finally:
                if vs_stage.exists():
                    shutil.rmtree(vs_stage, ignore_errors=True)
                if vs_old is not None and vs_old.parent.exists():
                    shutil.rmtree(vs_old.parent, ignore_errors=True)

        if joplin_chrome_text is not None:
            jc_dst = joplin_dir / "userchrome.css"
            if jc_dst.is_file():
                bkp = write_exclusive_backup(jc_dst, _read_text_nofollow(jc_dst, "userchrome.css"))
                backups.append(str(bkp))
            atomic_write_text(jc_dst, joplin_chrome_text, default_mode=0o600)

        if joplin_style_text is not None:
            js_dst = joplin_dir / "userstyle.css"
            if js_dst.is_file():
                bkp = write_exclusive_backup(js_dst, _read_text_nofollow(js_dst, "userstyle.css"))
                backups.append(str(bkp))
            atomic_write_text(js_dst, joplin_style_text, default_mode=0o600)

        if new_starship_text is not None:
            if starship_cfg_path.is_file():
                bkp = write_exclusive_backup(starship_cfg_path, _read_text_nofollow(starship_cfg_path, "starship.toml"))
                backups.append(str(bkp))
            atomic_write_text(starship_cfg_path, new_starship_text, default_mode=0o600)

        if new_wt_settings_text is not None and wt_settings_path is not None:
            if wt_settings_path.is_file():
                bkp = write_exclusive_backup(
                    wt_settings_path, _read_text_nofollow(wt_settings_path, "Windows Terminal settings.json")
                )
                backups.append(str(bkp))
            atomic_write_text(wt_settings_path, new_wt_settings_text, default_mode=0o600)

        if kde_scheme_name and not args.no_reload and is_real_home and shutil.which("plasma-apply-colorscheme"):
            proc = subprocess.run(
                ["plasma-apply-colorscheme", kde_scheme_name],
                text=True,
                capture_output=True,
                env=_minimal_subprocess_env(),
                timeout=15,
                check=False,
            )
            reload_info["kde_plasma"] = {
                "reloaded": proc.returncode == 0,
                "detail": _sanitize_display(proc.stdout.strip() or proc.stderr.strip())[:400],
            }

        if bat_installed and not args.no_reload and is_real_home:
            bat_bin = shutil.which("bat") or shutil.which("batcat")
            if bat_bin:
                proc = subprocess.run(
                    [bat_bin, "cache", "--build"],
                    text=True,
                    capture_output=True,
                    env=_minimal_subprocess_env(),
                    timeout=15,
                    check=False,
                )
                reload_info["bat"] = {
                    "rebuilt": proc.returncode == 0,
                    "detail": _sanitize_display(proc.stdout.strip() or proc.stderr.strip())[:400],
                }

    mode_label = "APPLY" if args.apply else "DRY-RUN"
    human = [f"=== theme-craft install ({mode_label}) for '{slug}' ==="]
    for a in actions:
        human.append(f"  [{a['kind']}] {a['detail']}")
    for b in backups:
        human.append(f"  [BACKUP] {b}")
    if reload_info:
        for k, v in reload_info.items():
            human.append(f"  [RELOAD:{k}] {v}")
    finish_steps: list[str] = []
    if agy_plugin_dst:
        finish_steps.append(f"antigravity-desktop: open Plugins -> Installed -> Themes ({slug}) -> Apply")
    if vscode_ext_dst:
        finish_steps.append(f"vscode: open Color Theme picker and select '{palette['name']}'")
    if "vim" in targets and (pack_dir / "vim" / f"{slug}.vim").is_file():
        finish_steps.append(f"vim: run :colorscheme {slug}")
    if "btop" in targets and (pack_dir / "btop" / f"{slug}.theme").is_file():
        finish_steps.append(f"btop: select '{slug}' in Options -> Color theme")
    if joplin_chrome_src or joplin_style_src:
        finish_steps.append("joplin: restart Joplin Desktop to load updated userchrome.css / userstyle.css")
    if "device-wallpapers" in targets and (pack_dir / "device-wallpapers").is_dir():
        finish_steps.append(f"device-wallpapers: saved to {wallpaper_dir / slug} (never auto-applied; set manually)")
    if "kde-plasma" in targets and not sys.platform.startswith("linux"):
        finish_steps.append("kde-plasma: skipped on non-Linux host")
    if "windows-terminal" in targets and not _is_windows():
        finish_steps.append("windows-terminal: skipped on non-Windows host")
    if "notepad-plus-plus" in targets:
        if _is_windows() and npp_xml_src is not None:
            finish_steps.append(f"notepad-plus-plus: open Settings -> Style Configurator and select '{slug}'")
        elif not _is_windows():
            finish_steps.append("notepad-plus-plus: skipped on non-Windows host")
    for mode in variants:
        ap = pack_dir / "agy" / f"{slug}-{mode}"
        if ap.is_file():
            finish_steps.append(f"agy: /theme import {ap}")
    term_dir = pack_dir / "terminal-app"
    if term_dir.is_dir():
        for f in sorted(term_dir.glob("*.terminal")):
            finish_steps.append(f"terminal-app: open/double-click {f}")
    if finish_steps:
        human.append("\nManual / interactive finish steps:")
        human.extend(f"  {s}" for s in finish_steps)

    _emit_output(
        {
            "action": "install",
            "dry_run": not args.apply,
            "slug": slug,
            "actions": actions,
            "backups": backups,
            "reload": reload_info,
            "finish_steps": finish_steps,
        },
        human,
        args.json,
    )
    return 0


# ---------------------------------------------------------------------------
# Subcommand: list
# ---------------------------------------------------------------------------


def cmd_list(args: argparse.Namespace) -> int:
    home, kitty_dir, ff_dir = _resolve_dirs(args)
    custom_home = bool(getattr(args, "home", None))
    output_themes = _resolve_output_dir(args, home)
    saved_packs: list[dict[str, Any]] = []
    if output_themes.is_dir() and not _is_reparse_or_symlink(output_themes):
        for p in sorted(x for x in output_themes.iterdir() if x.is_dir() and not _is_reparse_or_symlink(x)):
            saved_packs.append({"slug": p.name, "has_palette": (p / "palette.json").is_file()})
    agy_plugins_dir = home / ".gemini/config/plugins"
    agy_plugins = (
        sorted(
            p.name
            for p in agy_plugins_dir.iterdir()
            if p.is_dir() and not _is_reparse_or_symlink(p) and (p / "plugin.json").is_file() and (p / "themes").is_dir()
        )
        if agy_plugins_dir.is_dir()
        else []
    )
    kitty_themes_dir = kitty_dir / "themes"
    kitty_themes = (
        sorted(p.stem for p in kitty_themes_dir.glob("*.conf") if p.is_file() and not _is_reparse_or_symlink(p))
        if kitty_themes_dir.is_dir()
        else []
    )
    local: dict[str, list[str]] = {
        "antigravity_desktop": agy_plugins,
        "kitty": kitty_themes,
        "fastfetch": sorted(
            p.name for p in ff_dir.glob("*.jsonc") if p.is_file() and not _is_reparse_or_symlink(p)
        )
        if ff_dir.is_dir()
        else [],
    }
    for key, path in (
        ("herdr_desktop", home / ".config/herdr-app/themes"),
        ("codex", home / ".codex/themes"),
        ("claude_code", home / ".claude/themes"),
        ("kde_plasma", home / ".local/share/color-schemes"),
        ("vim", _vim_colors_dir(home)),
        ("btop", home / ".config/btop/themes"),
        ("bat", _bat_themes_dir(home, custom_home)),
        ("notepad_plus_plus", _npp_themes_dir(home, custom_home)),
    ):
        local[key] = (
            sorted(p.name for p in path.iterdir() if p.is_file() and not _is_reparse_or_symlink(p))
            if path.is_dir()
            else []
        )
    vs_dir = home / ".vscode/extensions"
    local["vscode"] = (
        sorted(
            p.name
            for p in vs_dir.iterdir()
            if p.is_dir() and not _is_reparse_or_symlink(p) and p.name.startswith("theme-craft-") and ".bak-" not in p.name
        )
        if vs_dir.is_dir() and not _is_reparse_or_symlink(vs_dir)
        else []
    )
    wp_dir = _resolve_wallpaper_dir(args, home)
    local["device_wallpapers"] = (
        sorted(p.name for p in wp_dir.iterdir() if p.is_dir() and not _is_reparse_or_symlink(p))
        if wp_dir.is_dir()
        else []
    )
    wt_cfg = _find_windows_terminal_settings(home, custom_home, skip_reparse_parents=True)
    if wt_cfg is not None:
        try:
            wt_data = kctl.parse_jsonc(_read_text_nofollow(wt_cfg, "Windows Terminal settings.json"))
            schemes = wt_data.get("schemes", []) if isinstance(wt_data, dict) else []
            local["windows_terminal"] = sorted(
                s["name"] for s in schemes if isinstance(s, dict) and isinstance(s.get("name"), str)
            )
        except Exception:
            local["windows_terminal"] = []
    else:
        local["windows_terminal"] = []

    human = [f"=== Saved Theme Packs ({output_themes}) ==="]
    if not saved_packs:
        human.append("  (none)")
    for sp in saved_packs:
        human.append(f"  - {sp['slug']} ({'palette.json' if sp['has_palette'] else 'no palette.json'})")
    human.append("\n=== Installed Local Themes ===")
    for k, items in local.items():
        human.append(f"  {k}: {', '.join(items) if items else '(none)'}")

    _emit_output(
        {"action": "list", "output_dir": str(output_themes), "packs": saved_packs, "installed": local},
        human,
        args.json,
    )
    return 0


# ---------------------------------------------------------------------------
# Subcommand: current
# ---------------------------------------------------------------------------


def cmd_current(args: argparse.Namespace) -> int:
    home, kitty_dir, ff_dir = _resolve_dirs(args)
    state: dict[str, Any] = {}

    # Kitty + Fastfetch
    k_conf = kitty_dir / "kitty.conf"
    if k_conf.is_file() and not _is_reparse_or_symlink(k_conf):
        k_text = _read_text_nofollow(k_conf, "kitty.conf")
        active_info = kctl.find_active_theme(k_text)
        active_id = active_info.get("theme_id")
        surface: dict[str, Any] = {}
        if active_id:
            t_path = kitty_dir / "themes" / f"{active_id}.conf"
            if t_path.is_file() and not _is_reparse_or_symlink(t_path):
                kv = kctl.parse_kitty_conf_kv(_read_text_nofollow(t_path, t_path.name))
                surface = {
                    k: kv.get(k)
                    for k in (
                        "background_image",
                        "background_image_layout",
                        "background_tint",
                        "background_opacity",
                        "background_blur",
                    )
                    if k in kv
                }
        state["kitty"] = {"active_theme": active_id, "surface": surface}
    else:
        state["kitty"] = {"present": False, "active_theme": None}

    state["fastfetch"] = {
        "kitty_config_present": (ff_dir / "config.jsonc").is_file(),
        "terminal_app_config_present": (ff_dir / "terminal-app.jsonc").is_file(),
    }

    # Herdr Desktop
    hd_settings = home / ".config/herdr-app/settings.json"
    if hd_settings.is_file() and not _is_reparse_or_symlink(hd_settings):
        try:
            hd_data = xt._json_loads_no_dups(_read_text_nofollow(hd_settings, "herdr-app settings.json"))
            state["herdr_desktop"] = {"theme": hd_data.get("theme") if isinstance(hd_data, dict) else None}
        except Exception:
            state["herdr_desktop"] = {"theme": None, "error": "invalid json"}
    else:
        state["herdr_desktop"] = {"present": False}

    # Herdr TUI
    ht_cfg = home / ".config/herdr/config.toml"
    if ht_cfg.is_file() and not _is_reparse_or_symlink(ht_cfg):
        try:
            ht_data = tomllib.loads(_read_text_nofollow(ht_cfg, "herdr config.toml"))
            t_sec = ht_data.get("theme", {}) if isinstance(ht_data, dict) else {}
            state["herdr_tui"] = {
                "name": t_sec.get("name"),
                "auto_switch": t_sec.get("auto_switch"),
            }
        except Exception:
            state["herdr_tui"] = {"error": "invalid toml"}
    else:
        state["herdr_tui"] = {"present": False}

    # Antigravity Desktop installed theme plugins
    agy_dir = home / ".gemini/config/plugins"
    state["antigravity_desktop"] = {
        "plugins": sorted(
            p.name
            for p in agy_dir.iterdir()
            if p.is_dir() and not _is_reparse_or_symlink(p) and (p / "plugin.json").is_file() and (p / "themes").is_dir()
        )
        if agy_dir.is_dir()
        else []
    }

    # Starship prompt palette
    ss_cfg = home / ".config/starship.toml"
    if ss_cfg.is_file() and not _is_reparse_or_symlink(ss_cfg):
        try:
            ss_data = tomllib.loads(_read_text_nofollow(ss_cfg, "starship.toml"))
            state["starship"] = {"palette": ss_data.get("palette")}
        except Exception:
            state["starship"] = {"error": "invalid toml"}
    else:
        state["starship"] = {"present": False}

    # Joplin CSS presence
    jp_dir = home / ".config/joplin-desktop"
    state["joplin"] = {
        "userchrome_present": (jp_dir / "userchrome.css").is_file(),
        "userstyle_present": (jp_dir / "userstyle.css").is_file(),
    }

    # Windows Terminal active colorScheme
    wt_cfg = _find_windows_terminal_settings(home, bool(getattr(args, "home", None)), skip_reparse_parents=True)
    if wt_cfg is not None and not _is_reparse_or_symlink(wt_cfg):
        try:
            wt_data = kctl.parse_jsonc(_read_text_nofollow(wt_cfg, "Windows Terminal settings.json"))
            wt_defs = (
                wt_data.get("profiles", {}).get("defaults", {})
                if isinstance(wt_data, dict) and isinstance(wt_data.get("profiles"), dict)
                else {}
            )
            state["windows_terminal"] = {
                "settings_path": str(wt_cfg),
                "colorScheme": wt_defs.get("colorScheme") if isinstance(wt_defs, dict) else None,
                "backgroundImage": wt_defs.get("backgroundImage") if isinstance(wt_defs, dict) else None,
            }
        except Exception:
            state["windows_terminal"] = {"settings_path": str(wt_cfg), "error": "invalid jsonc"}
    else:
        state["windows_terminal"] = {"present": False}

    ss_display = (
        f"error ({state['starship']['error']})"
        if "error" in state["starship"]
        else (state["starship"].get("palette") or ("(not present)" if state["starship"].get("present") is False else "(default)"))
    )
    wt_display = (
        f"error ({state['windows_terminal']['error']})"
        if "error" in state["windows_terminal"]
        else (state["windows_terminal"].get("colorScheme") or ("(not present)" if state["windows_terminal"].get("present") is False else "(default)"))
    )
    human = [
        "=== Current Theme Status ===",
        f"  kitty: {state['kitty'].get('active_theme') or '(none)'} {state['kitty'].get('surface', '')}",
        f"  fastfetch: kitty={state['fastfetch']['kitty_config_present']} terminal-app={state['fastfetch']['terminal_app_config_present']}",
        f"  herdr-desktop: {state['herdr_desktop'].get('theme', '(not present)')}",
        f"  herdr-tui: {state['herdr_tui']}",
        f"  antigravity-desktop plugins: {', '.join(state['antigravity_desktop']['plugins']) or '(none)'}",
        f"  starship: {ss_display}",
        f"  joplin: userchrome={state['joplin']['userchrome_present']} userstyle={state['joplin']['userstyle_present']}",
        f"  windows-terminal: {wt_display}",
    ]
    _emit_output({"action": "current", "state": state}, human, args.json)
    return 0


# ---------------------------------------------------------------------------
# Subcommand: tune
# ---------------------------------------------------------------------------


def cmd_tune(args: argparse.Namespace) -> int:
    if args.apply and not args.confirm:
        die("--apply requires --confirm for safety. Run with --dry-run first.", 2)
    slug = validate_slug(args.slug)
    home, kitty_dir, ff_dir = _resolve_dirs(args)

    results: dict[str, Any] = {"action": "tune", "dry_run": not args.apply, "slug": slug, "updates": {}}
    human = [f"=== theme-craft tune ({'APPLY' if args.apply else 'DRY-RUN'}) for '{slug}' ==="]

    has_kitty_opts = any(
        getattr(args, opt) is not None
        for opt in ("tint", "opacity", "blur", "layout", "wallpaper")
    ) or bool(args.no_wallpaper)
    has_agy_opts = args.surface is not None or args.wallpaper_opacity is not None

    if not has_kitty_opts and not has_agy_opts:
        die("Nothing to tune. Provide Kitty options (--tint/--opacity/--blur/--layout/--wallpaper/--no-wallpaper) or Antigravity options (--surface + --wallpaper-opacity).", 2)

    if has_kitty_opts:
        k_argv: list[str] = [
            "--config-dir", str(kitty_dir),
            "--fastfetch-dir", str(ff_dir),
            "tune", slug, "--json",
        ]
        if args.tint is not None:
            k_argv.extend(["--tint", str(args.tint)])
        if args.opacity is not None:
            k_argv.extend(["--opacity", str(args.opacity)])
        if args.blur is not None:
            k_argv.extend(["--blur", str(args.blur)])
        if args.layout is not None:
            k_argv.extend(["--layout", args.layout])
        if args.wallpaper is not None:
            k_argv.extend(["--image", args.wallpaper])
        if args.no_wallpaper:
            k_argv.extend(["--image", "none"])
        if args.allow_external_image:
            k_argv.append("--allow-external-image")
        if args.require_kitty:
            k_argv.append("--require-kitty")
        if not args.apply:
            k_argv.append("--dry-run")
        is_real_home = home.resolve() == pathlib.Path.home().resolve()
        is_real_kitty = is_real_home and kitty_dir.resolve() == (pathlib.Path.home() / ".config/kitty").resolve()
        if args.reload and args.apply and is_real_kitty:
            k_argv.append("--reload")
        k_out, k_err = io.StringIO(), io.StringIO()
        with redirect_stdout(k_out), redirect_stderr(k_err):
            rc = kctl.main(k_argv)
        if rc != 0:
            if k_err.getvalue().strip():
                print(_sanitize_display(k_err.getvalue().strip()), file=sys.stderr)
            return rc
        try:
            k_payload = json.loads(k_out.getvalue())
        except json.JSONDecodeError:
            k_payload = {"raw": _sanitize_display(k_out.getvalue().strip())}
        results["updates"]["kitty"] = _sanitize_json_value(k_payload)
        human.append(f"  [KITTY] {'applied' if args.apply else 'preview validated'}")

    if has_agy_opts:
        if not args.surface or args.wallpaper_opacity is None:
            die("--surface and --wallpaper-opacity must be provided together.", 2)
        if args.surface not in ALLOWED_AGY_WALLPAPER_SURFACES:
            die(f"Invalid --surface '{args.surface}'. Allowed: {', '.join(ALLOWED_AGY_WALLPAPER_SURFACES)}.", 2)
        if not (0.0 < args.wallpaper_opacity <= 1.0):
            die("--wallpaper-opacity must be in (0.0, 1.0].", 2)
        tdir = home / ".gemini/config/plugins" / slug / "themes"
        _reject_symlink_chain(home, tdir, "antigravity-desktop theme dir")
        if not tdir.is_dir():
            die(f"Antigravity Desktop theme directory not found: {tdir}", 2)
        updated_files: list[str] = []
        for tf in sorted(tdir.glob("*.json")):
            _reject_symlink_chain(home, tf, f"antigravity-desktop theme {tf.name}")
            data = xt._json_loads_no_dups(_read_text_nofollow(tf, tf.name))
            wps = data.get("wallpapers")
            if not isinstance(wps, dict) or args.surface not in wps or not isinstance(wps[args.surface], dict):
                continue
            wps[args.surface]["opacity"] = round(float(args.wallpaper_opacity), 4)
            if args.apply:
                write_exclusive_backup(tf, _read_text_nofollow(tf, tf.name))
                atomic_write_text(tf, json.dumps(data, indent=2) + "\n")
            updated_files.append(str(tf))
            human.append(f"  [AGY-DESKTOP] {tf}: wallpapers.{args.surface}.opacity = {args.wallpaper_opacity:.4f}")
        results["updates"]["antigravity_desktop"] = updated_files

    if args.json:
        print(json.dumps(_sanitize_json_value(results), indent=2, ensure_ascii=True))
    else:
        for line in human:
            print(_sanitize_display(line))
    return 0


# ---------------------------------------------------------------------------
# Subcommand: revert
# ---------------------------------------------------------------------------


def _latest_backup_for(target: pathlib.Path) -> pathlib.Path | None:
    if not target.parent.is_dir():
        return None
    prefix = f"{target.name}.bak-"
    pat = re.compile(rf"^{re.escape(target.name)}\.bak-([A-Za-z0-9._-]+)$")
    cands = [
        p for p in target.parent.iterdir()
        if p.name.startswith(prefix) and p.is_file() and not _is_reparse_or_symlink(p)
    ]
    if not cands:
        return None
    cands.sort(key=lambda p: kctl._backup_sort_key(p, pat), reverse=True)
    return cands[0]


def _validate_backup_content(
    t_key: str,
    b_path: pathlib.Path,
    content: str,
    kitty_dir: pathlib.Path,
    ff_dir: pathlib.Path,
) -> None:
    if t_key in ("fastfetch", "terminal-app-fastfetch"):
        parsed = kctl.parse_jsonc(content)
        if not isinstance(parsed, dict):
            die(f"Backup {b_path.name} root must be a JSON object.", 2)
        # TC-R3-05: enforce themes/ confinement + recursive string scan by default on Fastfetch backup restores.
        anchor_dir = kitty_dir if t_key == "fastfetch" else ff_dir
        _, errs, _ = kctl.validate_fastfetch_parsed_object(
            parsed, anchor_dir, allow_external_logo=False
        )
        kctl._scan_json_strings(parsed, f"backup {b_path.name}", errs)
        if t_key == "terminal-app-fastfetch" or (_is_windows() and t_key == "fastfetch"):
            logo = parsed.get("logo")
            if isinstance(logo, dict):
                lt = str(logo.get("type", "")).strip().lower()
                if lt not in ALLOWED_TERMINAL_APP_LOGO_TYPES:
                    errs.append(f"Fastfetch backup logo.type '{lt}' not allowed")
        if errs:
            die(f"Backup {b_path.name} failed Fastfetch allowlist validation: {'; '.join(errs)}", 2)
    elif t_key == "herdr-desktop":
        data = xt._json_loads_no_dups(content)
        if not isinstance(data, dict):
            die(f"Backup {b_path.name} root must be a JSON object.", 2)
    elif t_key == "windows-terminal":
        data = kctl.parse_jsonc(content)
        if not isinstance(data, dict):
            die(f"Backup {b_path.name} root must be a JSON object.", 2)
    elif t_key in ("herdr-tui", "starship"):
        tomllib.loads(content)
    elif t_key in ("joplin-chrome", "joplin-style"):
        css_errs = xt.validate_css_safe(content, b_path.name)
        if css_errs:
            die(f"Backup {b_path.name} failed CSS safety validation: {'; '.join(css_errs)}", 2)


def cmd_revert(args: argparse.Namespace) -> int:
    if args.apply and not args.confirm:
        die("--apply requires --confirm for safety. Run with --dry-run first.", 2)
    home, kitty_dir, ff_dir = _resolve_dirs(args)
    custom_home = bool(getattr(args, "home", None))

    target_map = {
        "kitty": kitty_dir / "kitty.conf",
        "fastfetch": ff_dir / "config.jsonc",
        "terminal-app-fastfetch": ff_dir / "terminal-app.jsonc",
        "herdr-desktop": home / ".config/herdr-app/settings.json",
        "herdr-tui": home / ".config/herdr/config.toml",
        "joplin-chrome": home / ".config/joplin-desktop/userchrome.css",
        "joplin-style": home / ".config/joplin-desktop/userstyle.css",
        "starship": home / ".config/starship.toml",
    }
    wt_cfg_rv = _find_windows_terminal_settings(home, custom_home)
    if wt_cfg_rv is not None:
        target_map["windows-terminal"] = wt_cfg_rv
    selected = list(target_map.keys()) if args.target == "all" else [args.target]
    if args.target == "windows-terminal" and "windows-terminal" not in target_map:
        die("No Windows Terminal settings.json found to revert.", 1)
    if args.backup and len(selected) != 1:
        die("--backup requires a single specific --target.", 2)

    # Phase 1: resolve and pre-validate ALL selected backups BEFORE mutating any file (TC-B09, TC-R1-B01, TC-R1-B03).
    staged: list[tuple[str, pathlib.Path, pathlib.Path, str]] = []
    for t_key in selected:
        dst = target_map[t_key]
        base = (
            kitty_dir if t_key == "kitty"
            else (
                ff_dir if "fastfetch" in t_key
                else (
                    _appdata_local(home, custom_home) if (t_key == "windows-terminal" and not dst.is_relative_to(home))
                    else home
                )
            )
        )
        _reject_symlink_chain(base, dst, f"revert target {t_key}")
        if args.backup:
            b_raw = pathlib.Path(args.backup).expanduser()
            if _is_reparse_or_symlink(b_raw):
                die(f"--backup cannot be a symlink: {b_raw}", 2)
            b_path = b_raw.resolve()
            if b_path.parent != dst.parent.resolve() or not b_path.name.startswith(f"{dst.name}.bak-"):
                die(f"--backup must be a {dst.name}.bak-* file inside {dst.parent.resolve()}", 2)
        else:
            b_path = _latest_backup_for(dst)
        if b_path is None:
            if args.target == "all":
                continue
            die(f"No backup found for {t_key} ({dst})", 1)
        if _is_reparse_or_symlink(dst):
            die(f"Refusing to revert over symlink destination: {dst}", 2)
        content = _read_text_nofollow(b_path, f"backup {b_path.name}")
        try:
            _validate_backup_content(t_key, b_path, content, kitty_dir, ff_dir)
        except Exception as exc:
            die(f"Backup {b_path.name} failed validation for {t_key}: {exc}", 2)
        staged.append((t_key, b_path, dst, content))

    # Phase 2: apply validated restores atomically with exclusive pre-revert backups.
    is_real_home = home.resolve() == pathlib.Path.home().resolve()
    is_real_kitty = is_real_home and kitty_dir.resolve() == (pathlib.Path.home() / ".config/kitty").resolve()
    actions: list[dict[str, str]] = []
    for t_key, b_path, dst, content in staged:
        if args.apply:
            if dst.is_file():
                write_exclusive_backup(dst, _read_text_nofollow(dst, dst.name))
            atomic_write_text(dst, content)
            if t_key == "kitty" and args.reload and is_real_kitty:
                kctl.reload_kitty_instances()
            if t_key == "herdr-tui" and args.reload and is_real_home and shutil.which("herdr"):
                subprocess.run(
                    ["herdr", "server", "reload-config"],
                    capture_output=True,
                    env=_minimal_subprocess_env(),
                    timeout=10,
                    check=False,
                )
        actions.append({"target": t_key, "from_backup": str(b_path), "to": str(dst)})

    mode_label = "APPLY" if args.apply else "DRY-RUN"
    human = [f"=== theme-craft revert ({mode_label}) ==="]
    if not actions:
        human.append("  (no backups found)")
    for a in actions:
        human.append(f"  [RESTORE:{a['target']}] {a['from_backup']} -> {a['to']}")
    _emit_output({"action": "revert", "dry_run": not args.apply, "restored": actions}, human, args.json)
    return 0


# ---------------------------------------------------------------------------
# Subcommand: remove
# ---------------------------------------------------------------------------


def cmd_remove(args: argparse.Namespace) -> int:
    if args.apply and not args.confirm:
        die("--apply requires --confirm for safety. Run with --dry-run first.", 2)

    slug = validate_slug(args.slug)
    targets = parse_targets(args.targets, for_remove=True)
    home, kitty_dir, ff_dir = _resolve_dirs(args)
    custom_home = bool(getattr(args, "home", None))
    wallpaper_dir = _resolve_wallpaper_dir(args, home)

    candidates: list[pathlib.Path] = []
    dir_candidates: list[pathlib.Path] = []
    if "antigravity-desktop" in targets:
        pdir = home / ".gemini/config/plugins" / slug
        if _is_reparse_or_symlink(pdir):
            die(f"Refusing to remove symlink plugin path: {pdir}", 2)
        if pdir.is_dir():
            if (pdir / "plugin.json").is_file() and (pdir / "themes").is_dir():
                dir_candidates.append(pdir)
            else:
                die(f"Refusing to remove non-theme plugin directory: {pdir}", 2)

    if "vscode" in targets:
        vdir = home / ".vscode/extensions" / f"theme-craft-{slug}"
        _reject_symlink_chain(home, vdir, "vscode extension remove path")
        if vdir.is_dir() and (vdir / "package.json").is_file():
            dir_candidates.append(vdir)

    if "device-wallpapers" in targets:
        dw_dir = wallpaper_dir / slug
        if _is_reparse_or_symlink(dw_dir):
            die(f"Refusing to remove symlink wallpaper directory: {dw_dir}", 2)
        if dw_dir.is_dir():
            explicit_dw = "device-wallpapers" in [t.strip().lower() for t in args.targets.split(",") if t.strip()]
            marker = dw_dir / ".theme-craft-owner"
            marker_ok = (
                marker.is_file()
                and not _is_reparse_or_symlink(marker)
                and _read_text_nofollow(marker, "device-wallpapers ownership marker").strip() == slug
            )
            if explicit_dw or marker_ok:
                dir_candidates.append(dw_dir)

    if "kitty" in targets:
        k_themes = kitty_dir / "themes"
        if k_themes.is_dir():
            for p in sorted(k_themes.glob(f"{slug}*")):
                if p.name == f"{slug}.conf" or p.name.startswith(f"{slug}-bg.") or p.name.startswith(f"{slug}-fastfetch.") or p.name.startswith(f"{slug}-logo."):
                    if _is_reparse_or_symlink(p):
                        die(f"Refusing to remove symlink target: {p}", 2)
                    if p.is_file():
                        candidates.append(p)

    if "kde-plasma" in targets:
        kp_dir = home / ".local/share/color-schemes"
        _reject_symlink_chain(home, kp_dir, "kde-plasma color-schemes directory")
        if kp_dir.is_dir():
            for kp in sorted(kp_dir.glob("*.colors")):
                if _is_reparse_or_symlink(kp):
                    continue
                if kp.is_file():
                    try:
                        kp_txt = _read_text_nofollow(kp, f"kde-plasma/{kp.name}")
                    except SystemExit:
                        continue
                    if xt.extract_kde_theme_craft_slug(kp_txt) == slug:
                        candidates.append(kp)

    target_globs = (
        ("herdr-desktop", home / ".config/herdr-app/themes", (f"{slug}-dark.json", f"{slug}-light.json")),
        ("codex", home / ".codex/themes", (f"{slug}-dark.tmTheme", f"{slug}-light.tmTheme")),
        ("claude-code", home / ".claude/themes", (f"{slug}-dark.json", f"{slug}-light.json")),
        ("vim", _vim_colors_dir(home), (f"{slug}.vim",)),
        ("btop", home / ".config/btop/themes", (f"{slug}.theme",)),
        ("bat", _bat_themes_dir(home, custom_home), (f"{slug}-dark.tmTheme", f"{slug}-light.tmTheme")),
        ("notepad-plus-plus", _npp_themes_dir(home, custom_home), (f"{slug}.xml",)),
    )
    if "windows-terminal" in targets:
        wt_cfg_rm = _find_windows_terminal_settings(home, custom_home)
        if wt_cfg_rm is not None:
            wt_base_rm = home if wt_cfg_rm.is_relative_to(home) else _appdata_local(home, custom_home)
            _reject_symlink_chain(wt_base_rm, wt_cfg_rm, "windows-terminal settings.json")
            wt_assets = wt_cfg_rm.parent / "theme-craft-assets"
            if _is_reparse_or_symlink(wt_assets):
                die(f"Refusing symlink/reparse windows-terminal assets directory: {wt_assets}", 2)
            if wt_assets.is_dir():
                for wbg in sorted(wt_assets.glob(f"{slug}-bg.*")):
                    if _is_reparse_or_symlink(wbg):
                        die(f"Refusing to remove symlink/reparse windows-terminal wallpaper: {wbg}", 2)
                    if wbg.is_file():
                        candidates.append(wbg)
    for t_key, t_dir, names in target_globs:
        if t_key in targets:
            for fname in names:
                f = t_dir / fname
                if _is_reparse_or_symlink(f):
                    die(f"Refusing to remove symlink target: {f}", 2)
                if f.is_file():
                    candidates.append(f)

    restore_src: pathlib.Path | None = None
    restore_dst: pathlib.Path | None = None
    restore_content: str | None = None
    if args.restore_backup:
        rb_raw = pathlib.Path(args.restore_backup).expanduser()
        if _is_reparse_or_symlink(rb_raw):
            die(f"--restore-backup cannot be a symlink: {rb_raw}", 2)
        if ".bak-" not in rb_raw.name:
            die(f"--restore-backup must be an existing .bak-* file: {rb_raw}", 2)
        orig_name = rb_raw.name.split(".bak-", 1)[0]
        if orig_name not in ALLOWED_RESTORE_NAMES:
            die(
                f"--restore-backup target '{orig_name}' is not allowed (expected one of: {', '.join(sorted(ALLOWED_RESTORE_NAMES))}).",
                2,
            )
        unresolved_parents = {
            "settings.json": (home, home / ".config/herdr-app"),
            "config.toml": (home, home / ".config/herdr"),
            "kitty.conf": (home if kitty_dir.is_relative_to(home) else kitty_dir, kitty_dir),
            "config.jsonc": (home if ff_dir.is_relative_to(home) else ff_dir, ff_dir),
            "terminal-app.jsonc": (home if ff_dir.is_relative_to(home) else ff_dir, ff_dir),
            "userchrome.css": (home, home / ".config/joplin-desktop"),
            "userstyle.css": (home, home / ".config/joplin-desktop"),
            "starship.toml": (home, home / ".config"),
        }
        orig_to_key = {
            "settings.json": "herdr-desktop",
            "config.toml": "herdr-tui",
            "kitty.conf": "kitty",
            "config.jsonc": "fastfetch",
            "terminal-app.jsonc": "terminal-app-fastfetch",
            "userchrome.css": "joplin-chrome",
            "userstyle.css": "joplin-style",
            "starship.toml": "starship",
        }
        anchor_base, unresolved_parent = unresolved_parents[orig_name]
        unresolved_dst = unresolved_parent / orig_name
        # Check unresolved symlink chain BEFORE any .resolve() or read/write (TC-R2-B01).
        _reject_symlink_chain(anchor_base, unresolved_dst, f"restore target {orig_name}")
        _reject_symlink_chain(anchor_base, rb_raw, "restore backup")
        if rb_raw.parent.resolve() != unresolved_parent.resolve():
            die(f"--restore-backup for '{orig_name}' must be a direct child of {unresolved_parent}: {rb_raw}", 2)
        if _is_reparse_or_symlink(rb_raw.parent) or _is_reparse_or_symlink(unresolved_parent):
            die(f"Refusing symlink parent directory for --restore-backup: {unresolved_parent}", 2)
        if not rb_raw.is_file():
            die(f"--restore-backup must be an existing .bak-* file: {rb_raw}", 2)
        restore_src = rb_raw
        restore_dst = unresolved_dst
        if _is_reparse_or_symlink(restore_dst) or restore_dst.is_dir():
            die(f"Refusing to restore over symlink/directory destination: {restore_dst}", 2)
        restore_content = _read_text_nofollow(restore_src, f"restore backup {restore_src.name}")
        try:
            _validate_backup_content(orig_to_key[orig_name], restore_src, restore_content, kitty_dir, ff_dir)
        except Exception as exc:
            die(f"--restore-backup failed validation: {exc}", 2)

    if args.apply:
        for f in candidates:
            base = (
                home if f.is_relative_to(home)
                else (
                    kitty_dir if f.is_relative_to(kitty_dir)
                    else (
                        _appdata_roaming(home, custom_home) if f.is_relative_to(_appdata_roaming(home, custom_home))
                        else (_appdata_local(home, custom_home) if f.is_relative_to(_appdata_local(home, custom_home)) else ff_dir)
                    )
                )
            )
            _reject_symlink_chain(base, f, f"remove target {f.name}")
            f.unlink()
        for d in dir_candidates:
            r_base = home if d.is_relative_to(home) else (wallpaper_dir if d.is_relative_to(wallpaper_dir) else home)
            _reject_symlink_chain(r_base, d, f"remove dir {d.name}")
            shutil.rmtree(d)
        if restore_src and restore_dst and restore_content is not None:
            r_base = home if restore_dst.is_relative_to(home) else (kitty_dir if restore_dst.is_relative_to(kitty_dir) else ff_dir)
            _reject_symlink_chain(r_base, restore_dst, f"restore target {restore_dst.name}")
            if restore_dst.is_file():
                write_exclusive_backup(restore_dst, _read_text_nofollow(restore_dst, restore_dst.name))
            atomic_write_text(restore_dst, restore_content)

    mode_label = "APPLY" if args.apply else "DRY-RUN"
    human = [f"=== theme-craft remove ({mode_label}) for '{slug}' ==="]
    for f in candidates:
        human.append(f"  [DELETE] {f}")
    for d in dir_candidates:
        human.append(f"  [DELETE_PLUGIN] {d}")
    if not candidates and not dir_candidates:
        human.append("  (no matching installed theme files found)")
    if restore_src and restore_dst:
        human.append(f"  [RESTORE] {restore_src} -> {restore_dst}")
    _emit_output(
        {
            "action": "remove",
            "dry_run": not args.apply,
            "slug": slug,
            "deleted_files": [str(f) for f in candidates],
            "deleted_dirs": [str(d) for d in dir_candidates],
            "restored": str(restore_src) if restore_src else None,
        },
        human,
        args.json,
    )
    return 0


# ---------------------------------------------------------------------------
# CLI Parser
# ---------------------------------------------------------------------------


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    p.add_argument("--home", help="Override home directory (primarily for tests)")
    p.add_argument("--kitty-dir", help="Override Kitty config dir (default: ~/.config/kitty)")
    p.add_argument("--fastfetch-dir", help="Override Fastfetch config dir (default: ~/.config/fastfetch)")
    p.add_argument("--wallpaper-dir", help="Override Downloads/Wallpaper save-only dir for device-wallpapers")
    p.add_argument("--output-dir", help="Override Downloads/theme-craft default working/output dir")


def cmd_discover(args: argparse.Namespace) -> int:
    """Auto-discover installed target apps on this host (read-only)."""
    home, kitty_dir, ff_dir = _resolve_dirs(args)
    custom_home = bool(getattr(args, "home", None))
    wallpaper_dir = _resolve_wallpaper_dir(args, home)
    output_dir = _resolve_output_dir(args, home)
    obs_dir = pathlib.Path(args.obsidian_vault).expanduser().resolve() if getattr(args, "obsidian_vault", None) else None
    results = detect_installed_targets(
        home, kitty_dir, ff_dir, obsidian_dir=obs_dir, wallpaper_dir=wallpaper_dir, custom_home=custom_home
    )
    auto_targets = [k for k, info in results.items() if info["detected"] and k != "obsidian"]
    optional_detected = [k for k, info in results.items() if info["detected"] and k == "obsidian"]
    missing = [k for k, info in results.items() if not info["detected"]]
    human = ["=== Auto-Discovered theme-craft Targets ==="]
    human.append(f"  Auto-apply set (--targets auto): {', '.join(auto_targets) if auto_targets else '(none)'}")
    for k in auto_targets + optional_detected:
        tag = " (optional CSS)" if k == "obsidian" else ""
        human.append(f"  [FOUND] {k}{tag}: {', '.join(results[k]['reasons'])}")
    if missing:
        human.append(f"  [NOT FOUND] {', '.join(missing)}")
    _emit_output(
        {
            "action": "discover",
            "platform": sys.platform,
            "output_dir": str(output_dir),
            "wallpaper_dir": str(wallpaper_dir),
            "auto_targets": auto_targets,
            "optional_detected": optional_detected,
            "missing": missing,
            "details": results,
        },
        human,
        args.json,
    )
    return 0


def cmd_targets(args: argparse.Namespace) -> int:
    """List all registered theme targets and their capabilities (for users and new-app onboarding)."""
    items: list[dict[str, Any]] = []
    for key in ALL_KNOWN_TARGETS:
        meta = dict(TARGET_REGISTRY[key])
        meta["id"] = key
        items.append(meta)
    human = ["=== Registered theme-craft Targets ==="]
    for it in items:
        wp = f"wallpapers={','.join(it['wallpaper_surfaces'])}" if it["supports_wallpaper"] else "colors-only"
        apply_mode = "auto-apply" if it["auto_apply"] else "1-click/manual"
        plats = "/".join(it["platforms"])
        core_tag = "core" if it["core"] else "optional"
        human.append(f"  - {it['id']} ({it['label']}) [{core_tag}, {plats}, {wp}, {apply_mode}] -> {it['config_path']}")
    _emit_output({"action": "targets", "targets": items}, human, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="theme-craft",
        description="Cross-platform multi-app theme generator & lifecycle manager (theme-craft).",
    )
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("generate", help="Generate theme pack files from palette.json")
    g.add_argument("--palette", required=True, help="Path to palette.json")
    g.add_argument("--out", help="Output pack directory (default: <Downloads>/theme-craft/<slug>/)")
    g.add_argument("--targets", default="auto", help="Comma-separated targets, 'auto' (default), or 'all'")
    _add_common_flags(g)
    g.set_defaults(func=cmd_generate)

    v = sub.add_parser("validate", help="Validate generated files, assets, allowlists, and WCAG contrast")
    v.add_argument("--dir", required=True, help="Theme pack directory")
    v.add_argument("--aaa", action="store_true", help="Enforce WCAG 2.1 AAA (>= 7.0:1) on primary pairs")
    _add_common_flags(v)
    v.set_defaults(func=cmd_validate)

    imp = sub.add_parser("import", help="Import Kitty .conf, Antigravity Desktop JSON, Herdr JSON, or agy color file")
    imp.add_argument("--source", required=True, help="Source theme file path")
    imp.add_argument("--name", required=True, help="Human-readable theme name")
    imp.add_argument("--slug", required=True, help="Lowercase hyphenated theme slug")
    imp.add_argument("--mode", required=True, choices=("dark", "light"))
    imp.add_argument("--out", required=True, help="Output palette.json path (merges if file exists)")
    _add_common_flags(imp)
    imp.set_defaults(func=cmd_import)

    ins = sub.add_parser("install", help="Install theme pack files into local app configs")
    ins.add_argument("--dir", required=True, help="Theme pack directory")
    ins.add_argument("--targets", default="auto", help="Comma-separated targets, 'auto' (default), or 'all'")
    ins.add_argument("--dry-run", action="store_true", help="Show actions without modifying files (default)")
    ins.add_argument("--apply", action="store_true", help="Execute install (requires --confirm)")
    ins.add_argument("--confirm", action="store_true", help="Explicit approval gate for --apply")
    ins.add_argument("--no-reload", action="store_true", help="Skip live reload (Kitty SIGUSR1 / herdr)")
    ins.add_argument("--no-fastfetch", action="store_true", help="Skip Fastfetch config syncing")
    _add_common_flags(ins)
    ins.set_defaults(func=cmd_install)

    ls = sub.add_parser("list", help="List saved theme packs and installed local themes")
    _add_common_flags(ls)
    ls.set_defaults(func=cmd_list)

    tg = sub.add_parser("targets", help="List registered target apps and capabilities (onboarding contract)")
    _add_common_flags(tg)
    tg.set_defaults(func=cmd_targets)

    disc = sub.add_parser("discover", help="Auto-discover installed target apps on this host (read-only)")
    disc.add_argument("--obsidian-vault", help="Optional path to an Obsidian vault directory (.obsidian)")
    _add_common_flags(disc)
    disc.set_defaults(func=cmd_discover)

    cur = sub.add_parser("current", help="Show active theme and surface settings across apps")
    _add_common_flags(cur)
    cur.set_defaults(func=cmd_current)

    tn = sub.add_parser("tune", help="Tune Kitty surface settings and/or Antigravity Desktop wallpaper opacity")
    tn.add_argument("--slug", required=True, help="Theme slug to tune")
    tn.add_argument("--tint", type=float, help="Kitty background_tint (0.0-1.0)")
    tn.add_argument("--opacity", type=float, help=f"Kitty background_opacity ({kctl.OPACITY_MIN}-{kctl.OPACITY_MAX})")
    tn.add_argument("--blur", type=int, help=f"Kitty background_blur (integer {kctl.BLUR_MIN}-{kctl.BLUR_MAX})")
    tn.add_argument("--layout", help="Kitty background_image_layout (cscaled, scaled, etc.)")
    tn.add_argument("--wallpaper", help="Kitty background_image path")
    tn.add_argument("--no-wallpaper", action="store_true", help="Set Kitty background_image none")
    tn.add_argument("--allow-external-image", action="store_true", help="Allow external image path on Kitty tune")
    tn.add_argument("--require-kitty", action="store_true", help="Fail if kitty binary is missing")
    tn.add_argument("--surface", help="Antigravity Desktop wallpaper surface (home, chat, chatColumn)")
    tn.add_argument("--wallpaper-opacity", type=float, help="Antigravity Desktop wallpaper opacity (0.0-1.0]")
    tn.add_argument("--dry-run", action="store_true", help="Preview without modifying files (default)")
    tn.add_argument("--apply", action="store_true", help="Execute tune (requires --confirm)")
    tn.add_argument("--confirm", action="store_true", help="Explicit approval gate for --apply")
    tn.add_argument("--reload", action="store_true", help="Reload Kitty after apply")
    _add_common_flags(tn)
    tn.set_defaults(func=cmd_tune)

    rv = sub.add_parser("revert", help="Restore latest (or named) backup for Kitty, Fastfetch, or Herdr")
    rv.add_argument(
        "--target",
        default="kitty",
        choices=(
            "kitty",
            "fastfetch",
            "terminal-app-fastfetch",
            "herdr-desktop",
            "herdr-tui",
            "joplin-chrome",
            "joplin-style",
            "starship",
            "windows-terminal",
            "all",
        ),
    )
    rv.add_argument("--backup", help="Optional specific .bak-* file path")
    rv.add_argument("--dry-run", action="store_true", help="Preview without modifying files (default)")
    rv.add_argument("--apply", action="store_true", help="Execute revert (requires --confirm)")
    rv.add_argument("--confirm", action="store_true", help="Explicit approval gate for --apply")
    rv.add_argument("--reload", action="store_true", help="Reload Kitty / Herdr after revert")
    _add_common_flags(rv)
    rv.set_defaults(func=cmd_revert)

    rm = sub.add_parser("remove", help="Remove installed theme files and optionally restore backup")
    rm.add_argument("--slug", required=True, help="Theme slug to remove")
    rm.add_argument("--targets", default="all", help="Comma-separated targets or 'all'")
    rm.add_argument("--dry-run", action="store_true", help="Show actions without deleting (default)")
    rm.add_argument("--apply", action="store_true", help="Execute removal (requires --confirm)")
    rm.add_argument("--confirm", action="store_true", help="Explicit approval gate for --apply")
    rm.add_argument("--restore-backup", help="Optional .bak-* file inside allowed target config dir")
    _add_common_flags(rm)
    rm.set_defaults(func=cmd_remove)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
