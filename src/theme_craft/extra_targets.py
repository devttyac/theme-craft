#!/usr/bin/env python3
"""extra_targets.py — Stdlib builders for extended theme-craft targets.

Provides pure generators & cross-OS helpers for:
  - device-wallpapers: Desktop + Phone Home/Lock screen wallpapers (save-only)
  - vscode:            VS Code color + syntax theme extension
  - kde-plasma:        KDE Plasma .colors scheme (Linux)
  - vim:               Vim 24-bit + ANSI colorscheme
  - joplin:            Joplin Desktop userchrome.css + userstyle.css
  - starship:          Starship prompt palette TOML + safe section merge
  - btop:              btop system monitor .theme file
  (bat reuses theme_craft.build_tmtheme directly)

Python 3 stdlib only. Zero third-party dependencies.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import re
import stat
import sys
import tomllib
import unicodedata
import xml.etree.ElementTree as ET
from typing import Any, Callable

DEVICE_WALLPAPER_SURFACES = ("desktop_home", "desktop_lock", "phone_home", "phone_lock")
DEVICE_WALLPAPER_FILENAMES: dict[str, str] = {
    "desktop_home": "desktop-home",
    "desktop_lock": "desktop-lock",
    "phone_home": "phone-home",
    "phone_lock": "phone-lock",
}

_TOML_HEADER_RE = re.compile(r"^\s*(\[\[?)(.+?)(\]\]?)\s*(?:#.*)?$")
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-Z\\-_])"
)
_SAFE_COMMENT_STRIP = re.compile(r"[\r\n\x00-\x1f\x7f-\x9f]")
_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_STARSHIP_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_BTOP_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_BTOP_LINE_RE = re.compile(r'^theme\[([a-z][a-z0-9_]{0,31})\]="(#[0-9A-Fa-f]{6})"$')
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_FORBIDDEN_RE = re.compile(
    r"@import|url\s*\(|(?:-webkit-)?image-set\s*\(|cross-fade\s*\(|image\s*\(|src\s*\(|expression\s*\(|javascript\s*:|vbscript\s*:|data\s*:|file\s*:|https?://|//|behavior\s*:|-moz-binding\s*:",
    re.IGNORECASE,
)
_KDE_SAFE_NAME_RE = re.compile(r"^[^\\$`\";<>\r\n]+$")
_VIM_MODELINE_RE = re.compile(r"\b(?:vi|vim(?:(?:[<>]=?|=)\d+|\d+)?|ex)\s*:", re.IGNORECASE)
_VSCODE_THEME_ALLOWED_KEYS = frozenset({
    "name", "type", "colors", "tokenColors", "semanticHighlighting", "semanticTokenColors",
})
_VSCODE_CONTRIB_THEME_KEYS = frozenset({"label", "uiTheme", "path"})
_VSCODE_UI_THEMES = frozenset({"vs", "vs-dark", "hc-black", "hc-light"})


def _json_loads_no_dups(text: str) -> Any:
    def _hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f"Duplicate JSON key: {k!r}")
            obj[k] = v
        return obj

    def _bad_const(c: str) -> Any:
        raise ValueError(f"Disallowed JSON constant: {c}")

    return json.loads(text, object_pairs_hook=_hook, parse_constant=_bad_const)


def _scan_json_strings(val: Any, path: str, errors: list[str]) -> None:
    if isinstance(val, str):
        if _ANSI_ESCAPE_RE.search(val) or _has_forbidden_controls(val):
            errors.append(f"JSON string at {path} contains disallowed ANSI, control, or Unicode format characters")
    elif isinstance(val, list):
        for idx, item in enumerate(val):
            _scan_json_strings(item, f"{path}[{idx}]", errors)
    elif isinstance(val, dict):
        for k, v in val.items():
            if isinstance(k, str) and (_ANSI_ESCAPE_RE.search(k) or _has_forbidden_controls(k)):
                errors.append(f"JSON key at {path}.{k!r} contains disallowed ANSI, control, or Unicode format characters")
            _scan_json_strings(v, f"{path}.{k}", errors)
_VIM_HI_LINE_RE = re.compile(
    r"^hi\s+[A-Za-z_][A-Za-z0-9_]*(\s+(?:(?:guifg|guibg|guisp)=#[0-9A-Fa-f]{6}|gui=(?:NONE|bold|italic|underline|reverse)(?:,(?:bold|italic|underline|reverse))*|(?:ctermfg|ctermbg)=(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])))+$"
)
_KDE_ALLOWED_SECTIONS = frozenset({
    "General",
    "ColorEffects:Disabled",
    "ColorEffects:Inactive",
    "Colors:Window",
    "Colors:View",
    "Colors:Button",
    "Colors:Selection",
    "Colors:Tooltip",
    "Colors:Header",
    "WM",
})
_KDE_COLOR_KEYS = frozenset({
    "Color", "BackgroundAlternate", "BackgroundNormal", "DecorationFocus",
    "DecorationHover", "ForegroundActive", "ForegroundInactive", "ForegroundLink",
    "ForegroundNegative", "ForegroundNeutral", "ForegroundNormal", "ForegroundPositive",
    "ForegroundVisited", "activeBackground", "activeBlend", "activeForeground",
    "inactiveBackground", "inactiveBlend", "inactiveForeground",
})
_KDE_RGB_RE = re.compile(r"^(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])(?:,(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])){2}$")
_KDE_GENERAL_KEYS = frozenset({"ColorScheme", "Name", "shadeSortColumn"})
_KDE_EFFECT_NUM_KEYS = frozenset({"ColorAmount", "ColorEffect", "ContrastAmount", "ContrastEffect", "IntensityAmount", "IntensityEffect"})
_KDE_BOOL_KEYS = frozenset({"ChangeSelectionColor", "Enable", "shadeSortColumn"})
_VSCODE_ALLOWED_TOP_KEYS = frozenset({
    "name", "displayName", "description", "version", "publisher",
    "author", "engines", "categories", "contributes",
})
_VSCODE_FORBIDDEN_KEYS = frozenset({
    "main", "browser", "activationEvents", "scripts", "dependencies",
    "devDependencies", "peerDependencies", "extensionDependencies", "extensionPack",
})


def _has_forbidden_controls(text: str) -> bool:
    return any(
        ord(ch) < 32 or ord(ch) == 127 or (0x80 <= ord(ch) <= 0x9F)
        or unicodedata.category(ch) == "Cf" or (0xE0000 <= ord(ch) <= 0xE007F)
        or ch in ("\u0085", "\u2028", "\u2029")
        for ch in text
    )


def _strip_controls(text: str) -> str:
    s = _ANSI_ESCAPE_RE.sub("", str(text))
    s = _SAFE_COMMENT_STRIP.sub(" ", s)
    return "".join(
        ch for ch in s
        if (ord(ch) >= 32 or ch == "\n")
        and ord(ch) != 127
        and not (0x80 <= ord(ch) <= 0x9F)
        and unicodedata.category(ch) != "Cf"
        and not (0xE0000 <= ord(ch) <= 0xE007F)
        and ch not in ("\u0085", "\u2028", "\u2029")
    )


def _safe_comment(text: str) -> str:
    s = _strip_controls(text)
    return s.replace("/*", "/ *").replace("*/", "* /").replace('"', "'")


def _safe_css_comment(text: str) -> str:
    return _safe_comment(text)


def _safe_vim_str(text: str) -> str:
    return _strip_controls(text).replace("\\", "\\\\").replace('"', '\\"')


def _safe_ini_value(text: str) -> str:
    return _strip_controls(text).strip()


def _rgb_tuple_str(hex_str: str, hex_to_rgb_fn: Callable[[str], tuple[int, int, int]]) -> str:
    r, g, b = hex_to_rgb_fn(hex_str)
    return f"{r},{g},{b}"


_WIN_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _is_reparse_or_symlink(path: pathlib.Path, *, win32: bool | None = None) -> bool:
    """Return True if path is a symlink, NTFS directory junction, or win32 reparse point."""
    use_win = sys.platform.startswith("win") if win32 is None else win32
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(path, "is_junction", lambda: False)():
        return True
    if use_win:
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_flag and (getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    return False


_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _validate_win_drive_path(raw: str, label: str) -> None:
    if _ANSI_ESCAPE_RE.search(raw) or _has_forbidden_controls(raw):
        raise ValueError(f"{label} contains disallowed control, ANSI, or format characters")
    if raw.startswith(("\\\\", "//")):
        raise ValueError(f"{label} must not be a UNC or device path: {raw!r}")
    if not _WIN_DRIVE_ABS_RE.match(raw):
        raise ValueError(f"{label} must be an absolute local drive path: {raw!r}")
    if ":" in raw[2:]:
        raise ValueError(f"{label} must not contain alternate data stream (':'): {raw!r}")
    parts = pathlib.PureWindowsPath(raw).parts
    if ".." in parts:
        raise ValueError(f"{label} must not contain '..' traversal segments: {raw!r}")
    for part in parts[1:]:
        stem = part.split(".", 1)[0].rstrip(" ").upper()
        if stem in _WIN_RESERVED_NAMES:
            raise ValueError(f"{label} must not contain reserved Windows device name: {part!r}")


def default_output_dir(
    home: pathlib.Path,
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    prefer_home: bool = False,
) -> pathlib.Path:
    """Resolve default cross-OS Downloads/theme-craft working & output folder.

    Honors THEME_CRAFT_OUTPUT_DIR when set (validated fail-closed). Defaults to
    ~/Downloads/theme-craft on macOS/Linux and %USERPROFILE%\\Downloads\\theme-craft on Windows.
    """
    plat = (platform or sys.platform).lower()
    env_map = env if env is not None else os.environ
    override = env_map.get("THEME_CRAFT_OUTPUT_DIR") or ""
    if override and not prefer_home:
        if plat.startswith("win"):
            _validate_win_drive_path(override, "THEME_CRAFT_OUTPUT_DIR")
            p = pathlib.Path(override)
            if _is_reparse_or_symlink(p, win32=True):
                raise ValueError(f"Refusing symlink/reparse THEME_CRAFT_OUTPUT_DIR: {override!r}")
            return p
        if _ANSI_ESCAPE_RE.search(override) or _has_forbidden_controls(override):
            raise ValueError("THEME_CRAFT_OUTPUT_DIR contains disallowed control, ANSI, or format characters")
        p = pathlib.Path(override).expanduser()
        if not p.is_absolute():
            raise ValueError(f"THEME_CRAFT_OUTPUT_DIR must be an absolute path: {override!r}")
        if ".." in p.parts:
            raise ValueError(f"THEME_CRAFT_OUTPUT_DIR must not contain '..' traversal segments: {override!r}")
        if _is_reparse_or_symlink(p, win32=False):
            raise ValueError(f"Refusing symlink/reparse THEME_CRAFT_OUTPUT_DIR: {override!r}")
        return p
    if plat.startswith("win") and not prefer_home:
        user_profile = env_map.get("USERPROFILE") or ""
        if user_profile:
            _validate_win_drive_path(user_profile, "USERPROFILE")
            base = pathlib.Path(user_profile)
            if _is_reparse_or_symlink(base, win32=True):
                raise ValueError(f"Refusing symlink/reparse USERPROFILE: {user_profile!r}")
            return base / "Downloads" / "theme-craft"
        return home / "Downloads" / "theme-craft"
    return home / "Downloads" / "theme-craft"


def default_wallpaper_dir(
    home: pathlib.Path,
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    prefer_home: bool = False,
) -> pathlib.Path:
    """Resolve default cross-OS Downloads/Wallpaper folder (never auto-applies wallpapers)."""
    plat = (platform or sys.platform).lower()
    env_map = env if env is not None else os.environ
    if plat.startswith("win") and not prefer_home:
        user_profile = env_map.get("USERPROFILE") or ""
        if user_profile:
            _validate_win_drive_path(user_profile, "USERPROFILE")
            base = pathlib.Path(user_profile)
            if _is_reparse_or_symlink(base, win32=True):
                raise ValueError(f"Refusing symlink/reparse USERPROFILE: {user_profile!r}")
            return base / "Downloads" / "Wallpaper"
        return home / "Downloads" / "Wallpaper"
    return home / "Downloads" / "Wallpaper"


def kde_scheme_filename(name: str, slug: str) -> str:
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", name.strip()) if t]
    stem = "".join(t.capitalize() for t in tokens) if tokens else slug.replace("-", "")
    if not stem:
        stem = "ThemeCraft"
    return f"{stem}.colors"


# ---------------------------------------------------------------------------
# VS Code Theme Extension
# ---------------------------------------------------------------------------


def build_vscode_package_json(
    name: str,
    slug: str,
    author: str,
    variants: dict[str, Any],
) -> dict[str, Any]:
    themes: list[dict[str, str]] = []
    for mode in ("dark", "light"):
        if mode in variants:
            themes.append({
                "label": f"{name} ({mode.capitalize()})",
                "uiTheme": "vs-dark" if mode == "dark" else "vs",
                "path": f"./themes/{slug}-{mode}.json",
            })
    return {
        "name": f"theme-craft-{slug}",
        "displayName": f"{name} Theme",
        "description": f"{name} matched VS Code theme generated by theme-craft.",
        "version": "1.0.0",
        "publisher": "theme-craft",
        "author": {"name": author},
        "engines": {"vscode": "^1.80.0"},
        "categories": ["Themes"],
        "contributes": {"themes": themes},
    }


def build_vscode_theme_json(name: str, mode: str, v: dict[str, Any]) -> dict[str, Any]:
    a = v["ansi"]
    return {
        "name": f"{name} ({mode.capitalize()})",
        "type": mode,
        "colors": {
            "editor.background": v["background"],
            "editor.foreground": v["foreground"],
            "editorCursor.foreground": v["cursor"],
            "editor.selectionBackground": v["selection_bg"],
            "editor.lineHighlightBackground": v["panel_bg"],
            "editorLineNumber.foreground": v["overlay0"],
            "editorLineNumber.activeForeground": v["accent"],
            "sideBar.background": v["sidebar_bg"],
            "sideBar.foreground": v["foreground"],
            "sideBar.border": v["surface1"],
            "activityBar.background": v["surface_dim"],
            "activityBar.foreground": v["accent"],
            "activityBar.inactiveForeground": v["subtext0"],
            "statusBar.background": v["sidebar_bg"],
            "statusBar.foreground": v["foreground"],
            "titleBar.activeBackground": v["sidebar_bg"],
            "titleBar.activeForeground": v["foreground"],
            "panel.background": v["sidebar_bg"],
            "panel.border": v["surface1"],
            "tab.activeBackground": v["background"],
            "tab.activeForeground": v["foreground"],
            "tab.inactiveBackground": v["panel_bg"],
            "tab.inactiveForeground": v["subtext0"],
            "tab.activeBorderTop": v["accent"],
            "focusBorder": v["accent"],
            "list.activeSelectionBackground": v["selection_bg"],
            "list.activeSelectionForeground": v["selection_fg"],
            "list.hoverBackground": v["surface0"],
            "textLink.foreground": v["link"],
            "terminal.background": v["background"],
            "terminal.foreground": v["foreground"],
            "terminalCursor.foreground": v["cursor"],
            "terminal.selectionBackground": v["selection_bg"],
            "terminal.ansiBlack": a[0],
            "terminal.ansiRed": a[1],
            "terminal.ansiGreen": a[2],
            "terminal.ansiYellow": a[3],
            "terminal.ansiBlue": a[4],
            "terminal.ansiMagenta": a[5],
            "terminal.ansiCyan": a[6],
            "terminal.ansiWhite": a[7],
            "terminal.ansiBrightBlack": a[8],
            "terminal.ansiBrightRed": a[9],
            "terminal.ansiBrightGreen": a[10],
            "terminal.ansiBrightYellow": a[11],
            "terminal.ansiBrightBlue": a[12],
            "terminal.ansiBrightMagenta": a[13],
            "terminal.ansiBrightCyan": a[14],
            "terminal.ansiBrightWhite": a[15],
        },
        "tokenColors": [
            {"name": "Comments", "scope": ["comment", "punctuation.definition.comment"], "settings": {"foreground": v["subtext0"], "fontStyle": "italic"}},
            {"name": "Strings", "scope": ["string", "string.quoted"], "settings": {"foreground": a[2]}},
            {"name": "Numbers & Constants", "scope": ["constant.numeric", "constant.language", "support.constant"], "settings": {"foreground": a[3]}},
            {"name": "Keywords", "scope": ["keyword", "storage.type", "storage.modifier"], "settings": {"foreground": a[5]}},
            {"name": "Functions", "scope": ["entity.name.function", "support.function"], "settings": {"foreground": a[4]}},
            {"name": "Types & Classes", "scope": ["entity.name.type", "entity.name.class", "support.class"], "settings": {"foreground": a[6]}},
            {"name": "Variables", "scope": ["variable", "variable.parameter"], "settings": {"foreground": v["foreground"]}},
            {"name": "Properties & Attributes", "scope": ["entity.other.attribute-name", "variable.other.property"], "settings": {"foreground": a[11]}},
            {"name": "Operators & Punctuation", "scope": ["keyword.operator", "punctuation"], "settings": {"foreground": v["overlay1"]}},
            {"name": "Markup Heading", "scope": ["markup.heading"], "settings": {"foreground": v["accent"], "fontStyle": "bold"}},
            {"name": "Markup Link", "scope": ["markup.underline.link"], "settings": {"foreground": v["link"]}},
            {"name": "Invalid", "scope": ["invalid"], "settings": {"foreground": a[1]}},
        ],
    }


# ---------------------------------------------------------------------------
# KDE Plasma (.colors)
# ---------------------------------------------------------------------------


def build_kde_plasma_colors(
    name: str,
    slug: str,
    mode: str,
    v: dict[str, Any],
    hex_to_rgb_fn: Callable[[str], tuple[int, int, int]],
) -> str:
    a = v["ansi"]
    c = lambda h: _rgb_tuple_str(h, hex_to_rgb_fn)
    safe_name = _safe_ini_value(name)
    safe_scheme = _safe_ini_value(kde_scheme_filename(name, slug).removesuffix(".colors"))

    def section(title: str, bg: str, alt: str, fg: str) -> list[str]:
        return [
            f"[{title}]",
            f"BackgroundAlternate={c(alt)}",
            f"BackgroundNormal={c(bg)}",
            f"DecorationFocus={c(v['accent'])}",
            f"DecorationHover={c(v['secondary_accent'])}",
            f"ForegroundActive={c(v['accent'])}",
            f"ForegroundInactive={c(v['subtext0'])}",
            f"ForegroundLink={c(v['link'])}",
            f"ForegroundNegative={c(a[1])}",
            f"ForegroundNeutral={c(a[3])}",
            f"ForegroundNormal={c(fg)}",
            f"ForegroundPositive={c(a[2])}",
            f"ForegroundVisited={c(a[5])}",
            "",
        ]

    lines = [
        f"# theme-craft-slug: {_safe_ini_value(slug)}",
        "[General]",
        f"ColorScheme={safe_scheme}",
        f"Name={safe_name}",
        "shadeSortColumn=true",
        "",
        "[ColorEffects:Disabled]",
        "Color=56,56,56",
        "ColorAmount=0",
        "ColorEffect=0",
        "ContrastAmount=0.65",
        "ContrastEffect=1",
        "IntensityAmount=0.1",
        "IntensityEffect=2",
        "",
        "[ColorEffects:Inactive]",
        "ChangeSelectionColor=true",
        "Color=112,111,110",
        "ColorAmount=0.025",
        "ColorEffect=2",
        "ContrastAmount=0.1",
        "ContrastEffect=2",
        "Enable=false",
        "IntensityAmount=0",
        "IntensityEffect=0",
        "",
    ]
    lines.extend(section("Colors:Window", v["sidebar_bg"], v["panel_bg"], v["foreground"]))
    lines.extend(section("Colors:View", v["background"], v["panel_bg"], v["foreground"]))
    lines.extend(section("Colors:Button", v["panel_bg"], v["surface1"], v["foreground"]))
    lines.extend(section("Colors:Selection", v["selection_bg"], v["accent"], v["selection_fg"]))
    lines.extend(section("Colors:Tooltip", v["panel_bg"], v["surface1"], v["foreground"]))
    lines.extend(section("Colors:Header", v["sidebar_bg"], v["panel_bg"], v["foreground"]))
    lines.extend([
        "[WM]",
        f"activeBackground={c(v['sidebar_bg'])}",
        f"activeBlend={c(v['accent'])}",
        f"activeForeground={c(v['foreground'])}",
        f"inactiveBackground={c(v['surface_dim'])}",
        f"inactiveBlend={c(v['surface1'])}",
        f"inactiveForeground={c(v['subtext0'])}",
    ])
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Vim Colorscheme (.vim)
# ---------------------------------------------------------------------------


def build_vim_colorscheme(name: str, slug: str, mode: str, v: dict[str, Any]) -> str:
    a = v["ansi"]
    safe_name = _safe_comment(name)
    safe_slug = _safe_vim_str(slug)
    lines = [
        f'" {safe_name} ({mode}) — generated by theme-craft',
        "hi clear",
        'if exists("syntax_on")',
        "  syntax reset",
        "endif",
        f"set background={mode}",
        f'let g:colors_name = "{safe_slug}"',
        'if has("termguicolors")',
        "  set termguicolors",
        "endif",
        "",
        f"hi Normal       guifg={v['foreground']} guibg={v['background']} ctermfg=7 ctermbg=0",
        f"hi Comment      guifg={v['subtext0']} gui=italic ctermfg=8",
        f"hi Constant     guifg={a[3]} ctermfg=3",
        f"hi String       guifg={a[2]} ctermfg=2",
        f"hi Identifier   guifg={v['foreground']} ctermfg=7",
        f"hi Function     guifg={a[4]} ctermfg=4",
        f"hi Statement    guifg={a[5]} gui=bold ctermfg=5",
        f"hi Type         guifg={a[6]} ctermfg=6",
        f"hi Special      guifg={v['peach']} ctermfg=11",
        f"hi PreProc      guifg={v['accent']} ctermfg=12",
        f"hi Underlined   guifg={v['link']} gui=underline ctermfg=6",
        f"hi Visual       guifg={v['selection_fg']} guibg={v['selection_bg']} ctermfg=15 ctermbg=4",
        f"hi CursorLine   guibg={v['panel_bg']} gui=NONE ctermbg=8",
        f"hi LineNr       guifg={v['overlay0']} guibg={v['background']} ctermfg=8",
        f"hi CursorLineNr guifg={v['accent']} gui=bold ctermfg=12",
        f"hi StatusLine   guifg={v['foreground']} guibg={v['sidebar_bg']} gui=NONE ctermfg=15 ctermbg=0",
        f"hi StatusLineNC guifg={v['subtext0']} guibg={v['surface_dim']} gui=NONE ctermfg=8 ctermbg=0",
        f"hi Pmenu        guifg={v['foreground']} guibg={v['panel_bg']} ctermfg=7 ctermbg=0",
        f"hi PmenuSel     guifg={v['selection_fg']} guibg={v['selection_bg']} ctermfg=15 ctermbg=4",
        f"hi Search       guifg={v['background']} guibg={a[3]} ctermfg=0 ctermbg=3",
        f"hi ErrorMsg     guifg={a[1]} guibg={v['background']} gui=bold ctermfg=1",
        f"hi WarningMsg   guifg={a[3]} ctermfg=3",
        f"hi DiffAdd      guifg={a[2]} guibg={v['diff_added']} ctermfg=2",
        f"hi DiffDelete   guifg={a[1]} guibg={v['diff_removed']} ctermfg=1",
        f"hi VertSplit    guifg={v['surface1']} guibg={v['sidebar_bg']} ctermfg=8",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Joplin Desktop CSS (userchrome.css + userstyle.css)
# ---------------------------------------------------------------------------


def build_joplin_css(name: str, slug: str, v: dict[str, Any]) -> tuple[str, str]:
    a = v["ansi"]
    safe_name = _safe_css_comment(name)
    safe_slug = _safe_css_comment(slug)
    userchrome = f"""/* {safe_name} — Joplin UI Chrome (generated by theme-craft, slug: {safe_slug}) */
:root {{
  --joplin-background-color: {v['background']};
  --joplin-background-color-hover3: {v['surface0']};
  --joplin-background-color2: {v['sidebar_bg']};
  --joplin-background-color3: {v['panel_bg']};
  --joplin-background-color4: {v['surface1']};
  --joplin-color: {v['foreground']};
  --joplin-color-faded: {v['subtext0']};
  --joplin-color-bright: {v['bold']};
  --joplin-url-color: {v['link']};
  --joplin-selected-color: {v['selection_bg']};
  --joplin-divider-color: {v['surface1']};
  --joplin-highlighted-color: {a[3]};
}}
body, .rli-root, .rli-editor {{
  background-color: {v['background']} !important;
  color: {v['foreground']} !important;
}}
.rli-sideBar, .side-bar {{
  background-color: {v['sidebar_bg']} !important;
}}
.rli-noteList {{
  background-color: {v['panel_bg']} !important;
}}
a {{
  color: {v['link']} !important;
}}
"""
    userstyle = f"""/* {safe_name} — Joplin Rendered Note Style (generated by theme-craft, slug: {safe_slug}) */
body, #rendered-md {{
  background-color: {v['background']};
  color: {v['foreground']};
}}
h1, h2, h3, h4, h5, h6 {{
  color: {v['accent']};
}}
a {{
  color: {v['link']};
}}
blockquote {{
  border-left: 3px solid {v['secondary_accent']};
  color: {v['subtext0']};
}}
code, pre, .inline-code {{
  background-color: {v['panel_bg']};
  color: {a[6]};
}}
hr {{
  border-color: {v['surface1']};
}}
table, th, td {{
  border-color: {v['surface1']};
}}
th {{
  background-color: {v['panel_bg']};
  color: {v['bold']};
}}
::selection {{
  background-color: {v['selection_bg']};
  color: {v['selection_fg']};
}}
"""
    return userchrome, userstyle


# ---------------------------------------------------------------------------
# Starship Prompt Palette TOML + Safe Merge
# ---------------------------------------------------------------------------


def build_starship_palette_toml(slug: str, v: dict[str, Any]) -> str:
    a = v["ansi"]
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "-", slug)
    lines = [
        f'palette = "{safe_key}"',
        "",
        f"[palettes.{safe_key}]",
        f'background = "{v["background"]}"',
        f'foreground = "{v["foreground"]}"',
        f'surface = "{v["panel_bg"]}"',
        f'overlay = "{v["subtext0"]}"',
        f'accent = "{v["accent"]}"',
        f'secondary = "{v["secondary_accent"]}"',
        f'red = "{a[1]}"',
        f'green = "{a[2]}"',
        f'yellow = "{a[3]}"',
        f'blue = "{a[4]}"',
        f'purple = "{a[5]}"',
        f'cyan = "{a[6]}"',
        f'orange = "{v["peach"]}"',
    ]
    return "\n".join(lines) + "\n"


def _parse_toml_header_parts(section: str) -> list[str]:
    """Parse TOML dotted table header respecting single/double quotes and backslash escapes."""
    parts: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(section)
    while i < n:
        ch = section[i]
        if ch in (" ", "\t"):
            i += 1
            continue
        if ch == ".":
            if cur:
                parts.append("".join(cur))
                cur = []
            i += 1
            continue
        if ch == '"':
            i += 1
            while i < n and section[i] != '"':
                if section[i] == "\\" and i + 1 < n:
                    cur.append(section[i + 1])
                    i += 2
                    continue
                cur.append(section[i])
                i += 1
            i += 1
            continue
        if ch == "'":
            i += 1
            while i < n and section[i] != "'":
                cur.append(section[i])
                i += 1
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur))
    return parts


def _update_toml_multiline_state(line: str, in_delim: str | None) -> str | None:
    i = 0
    n = len(line)
    in_single = False
    in_double = False
    while i < n:
        if in_delim is not None:
            if line.startswith(in_delim, i):
                if in_delim == '"""':
                    bs = 0
                    j = i - 1
                    while j >= 0 and line[j] == "\\":
                        bs += 1
                        j -= 1
                    if bs % 2 == 1:
                        i += 1
                        continue
                in_delim = None
                i += 3
                continue
            i += 1
            continue
        ch = line[i]
        if in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if ch == "#":
            break
        if line.startswith('"""', i):
            in_delim = '"""'
            i += 3
            continue
        if line.startswith("'''", i):
            in_delim = "'''"
            i += 3
            continue
        if ch == '"':
            in_double = True
        elif ch == "'":
            in_single = True
        i += 1
    return in_delim


def validate_starship_palette_toml(palette_toml: str, slug: str) -> dict[str, str]:
    """Strictly parse and allowlist a theme-craft starship palette snippet (no arbitrary sections)."""
    if _ANSI_ESCAPE_RE.search(palette_toml) or _has_forbidden_controls(palette_toml.replace("\r", "").replace("\n", "")):
        raise ValueError("Starship palette snippet contains disallowed ANSI, control, or Unicode format characters.")
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "-", slug)
    if not _SLUG_RE.fullmatch(safe_key):
        raise ValueError(f"Invalid starship palette key: {safe_key}")
    data = tomllib.loads(palette_toml)
    if not isinstance(data, dict):
        raise ValueError("Starship palette snippet root must be a table.")
    extra_top = set(data.keys()) - {"palette", "palettes"}
    if extra_top:
        raise ValueError(f"Disallowed top-level starship snippet keys: {sorted(extra_top)}")
    if "palette" in data and data["palette"] != safe_key:
        raise ValueError(f"Starship snippet 'palette' must match '{safe_key}' (got {data['palette']!r}).")
    palettes = data.get("palettes")
    if not isinstance(palettes, dict) or set(palettes.keys()) != {safe_key}:
        raise ValueError(f"Starship snippet must define exactly [palettes.{safe_key}].")
    table = palettes[safe_key]
    if not isinstance(table, dict) or not table:
        raise ValueError(f"Starship snippet [palettes.{safe_key}] must be a non-empty color table.")
    validated: dict[str, str] = {}
    for k, v in table.items():
        if not isinstance(k, str) or not _STARSHIP_KEY_RE.fullmatch(k):
            raise ValueError(f"Disallowed starship palette color key: {k!r}")
        if not isinstance(v, str) or not _HEX_RE.fullmatch(v):
            raise ValueError(f"Starship palette color '{k}' must be #RRGGBB (got {v!r}).")
        validated[k] = v.upper()
    return validated


def merge_starship_toml(existing_toml: str, slug: str, palette_toml: str) -> str:
    """Safely set top-level `palette = "<slug>"` and replace `[palettes.<slug>]` preserving all other sections."""
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "-", slug)
    validated_colors = validate_starship_palette_toml(palette_toml, safe_key)
    pal_block = "\n".join(
        [f"[palettes.{safe_key}]"] + [f'{k} = "{v}"' for k, v in validated_colors.items()]
    )

    kept: list[str] = []
    seen_header = False
    skipping_pal = False
    skipping_top_palette_multiline = False
    palette_line_written = False
    in_multiline: str | None = None
    for line in existing_toml.splitlines():
        if skipping_top_palette_multiline:
            in_multiline = _update_toml_multiline_state(line, in_multiline)
            if in_multiline is None:
                skipping_top_palette_multiline = False
            continue
        if in_multiline is None:
            m = _TOML_HEADER_RE.match(line)
            if m and len(m.group(1)) == len(m.group(3)):
                if not seen_header and not palette_line_written:
                    kept.append(f'palette = "{safe_key}"')
                    kept.append("")
                    palette_line_written = True
                seen_header = True
                parts = _parse_toml_header_parts(m.group(2))
                if len(m.group(1)) == 1 and parts == ["palettes", safe_key]:
                    skipping_pal = True
                    in_multiline = _update_toml_multiline_state(line, in_multiline)
                    continue
                skipping_pal = False
            elif not seen_header and re.match(r"^\s*palette\s*=", line):
                if not palette_line_written:
                    kept.append(f'palette = "{safe_key}"')
                    palette_line_written = True
                in_multiline = _update_toml_multiline_state(line, in_multiline)
                if in_multiline is not None:
                    skipping_top_palette_multiline = True
                continue
        in_multiline = _update_toml_multiline_state(line, in_multiline)
        if not skipping_pal:
            kept.append(line)

    if not palette_line_written:
        kept.insert(0, f'palette = "{safe_key}"')
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept) + "\n\n" + pal_block + "\n"


# ---------------------------------------------------------------------------
# Strict Validators for Extended Targets
# ---------------------------------------------------------------------------


def validate_vscode_extension(
    ext_dir: pathlib.Path,
    read_text_fn: Callable[[pathlib.Path, str], str],
    ensure_contained_fn: Callable[[pathlib.Path, pathlib.Path, str], None],
) -> tuple[list[str], list[str]]:
    """Strict allowlist for theme-only VS Code extensions. Returns (errors, allowlisted_rel_files)."""
    errors: list[str] = []
    rel_files: list[str] = []
    if _is_reparse_or_symlink(ext_dir) or not ext_dir.is_dir():
        return ([f"Refusing symlink/reparse/missing VS Code extension dir: {ext_dir.name}"], [])

    # Reject unexpected files, nested dirs, or symlinks/reparse points anywhere in the extension tree.
    for dirpath, dirnames, filenames in os.walk(ext_dir, followlinks=False):
        dp = pathlib.Path(dirpath)
        rel_dp = dp.relative_to(ext_dir)
        keep_dirs: list[str] = []
        for dname in list(dirnames):
            child = dp / dname
            if _is_reparse_or_symlink(child):
                errors.append(f"Refusing symlink/reparse directory in VS Code extension: {child.relative_to(ext_dir)}")
            elif rel_dp != pathlib.Path(".") or dname != "themes":
                errors.append(f"Disallowed directory in VS Code theme extension: {child.relative_to(ext_dir)}")
            else:
                keep_dirs.append(dname)
        dirnames[:] = keep_dirs
        for fname in filenames:
            child = dp / fname
            rel_f = child.relative_to(ext_dir).as_posix()
            if _is_reparse_or_symlink(child):
                errors.append(f"Refusing symlink/reparse file in VS Code extension: {rel_f}")
            elif rel_f == "package.json":
                continue
            elif rel_dp == pathlib.Path("themes") and fname.lower().endswith(".json"):
                continue
            else:
                errors.append(f"Disallowed non-theme file in VS Code extension: {rel_f}")

    pkg = ext_dir / "package.json"
    if _is_reparse_or_symlink(pkg) or not pkg.is_file():
        errors.append(f"VS Code extension missing/symlink package.json: {ext_dir.name}")
        return (errors, [])
    try:
        meta = _json_loads_no_dups(read_text_fn(pkg, f"{ext_dir.name}/package.json"))
    except Exception as exc:
        errors.append(f"VS Code extension package.json invalid JSON in {ext_dir.name}: {exc}")
        return (errors, [])
    if not isinstance(meta, dict):
        errors.append(f"VS Code extension package.json root must be an object in {ext_dir.name}")
        return (errors, [])
    _scan_json_strings(meta, "package.json", errors)
    forbidden = set(meta.keys()) & _VSCODE_FORBIDDEN_KEYS
    if forbidden:
        errors.append(f"VS Code extension package.json contains forbidden executable keys: {sorted(forbidden)}")
    extra_top = set(meta.keys()) - _VSCODE_ALLOWED_TOP_KEYS
    if extra_top:
        errors.append(f"VS Code extension package.json contains disallowed keys: {sorted(extra_top)}")
    contribs = meta.get("contributes")
    if not isinstance(contribs, dict) or set(contribs.keys()) != {"themes"}:
        errors.append(f"VS Code extension contributes must contain only 'themes' in {ext_dir.name}")
        return (errors, [])
    vs_themes = contribs.get("themes")
    if not isinstance(vs_themes, list) or not vs_themes:
        errors.append(f"VS Code extension package.json missing non-empty contributes.themes in {ext_dir.name}")
        return (errors, [])

    rel_files.append("package.json")
    for idx, entry in enumerate(vs_themes):
        if not isinstance(entry, dict):
            errors.append(f"VS Code contributes.themes[{idx}] must be an object")
            continue
        extra_ek = set(entry.keys()) - _VSCODE_CONTRIB_THEME_KEYS
        if extra_ek:
            errors.append(f"VS Code contributes.themes[{idx}] has disallowed keys: {sorted(extra_ek)}")
        if "uiTheme" in entry and entry["uiTheme"] not in _VSCODE_UI_THEMES:
            errors.append(f"VS Code contributes.themes[{idx}] has invalid uiTheme: {entry['uiTheme']!r}")
        if isinstance(entry.get("label"), str) and (_ANSI_ESCAPE_RE.search(entry["label"]) or _has_forbidden_controls(entry["label"])):
            errors.append(f"VS Code contributes.themes[{idx}].label contains disallowed control/ANSI/Cf characters")
        tpath_rel = entry.get("path")
        if not isinstance(tpath_rel, str) or not tpath_rel.strip():
            errors.append(f"VS Code contributes.themes[{idx}] missing path")
            continue
        if _has_forbidden_controls(tpath_rel) or "\\" in tpath_rel:
            errors.append(f"VS Code theme path contains forbidden characters: {tpath_rel!r}")
            continue
        raw_posix = pathlib.PurePosixPath(tpath_rel)
        if raw_posix.is_absolute() or tpath_rel.startswith("/") or ".." in raw_posix.parts:
            errors.append(f"VS Code theme path escapes extension dir: {tpath_rel}")
            continue
        rel_clean = tpath_rel[2:] if tpath_rel.startswith("./") else tpath_rel
        clean_posix = pathlib.PurePosixPath(rel_clean)
        if len(clean_posix.parts) != 2 or clean_posix.parts[0] != "themes" or not clean_posix.name.lower().endswith(".json"):
            errors.append(f"VS Code theme path must be ./themes/<file>.json: {tpath_rel}")
            continue
        tp = ext_dir / clean_posix.parts[0] / clean_posix.parts[1]
        try:
            ensure_contained_fn(tp, ext_dir, f"vscode theme {rel_clean}")
        except SystemExit:
            errors.append(f"VS Code theme path escapes or traverses symlink: {tpath_rel}")
            continue
        if not tp.is_file():
            errors.append(f"VS Code theme file missing: {tpath_rel}")
            continue
        try:
            t_obj = _json_loads_no_dups(read_text_fn(tp, f"{ext_dir.name}/{rel_clean}"))
        except Exception as exc:
            errors.append(f"VS Code theme {rel_clean} invalid JSON: {exc}")
            continue
        if not isinstance(t_obj, dict) or not isinstance(t_obj.get("colors"), dict):
            errors.append(f"VS Code theme {rel_clean} missing 'colors' object")
            continue
        _scan_json_strings(t_obj, rel_clean, errors)
        extra_tk = set(t_obj.keys()) - _VSCODE_THEME_ALLOWED_KEYS
        if extra_tk:
            errors.append(f"VS Code theme {rel_clean} contains disallowed top-level keys (e.g. include): {sorted(extra_tk)}")
        canon = clean_posix.as_posix()
        if canon not in rel_files:
            rel_files.append(canon)
    return (errors, rel_files)


def validate_vim_colorscheme(text: str, slug: str | None = None) -> list[str]:
    """Strict allowlist for passive Vim colorscheme files (no Ex/shell/lua/python execution)."""
    errors: list[str] = []
    if _ANSI_ESCAPE_RE.search(text) or _has_forbidden_controls(text.replace("\r", "").replace("\n", "")):
        return ["Vim colorscheme contains disallowed ANSI escape, control, or Unicode format characters"]
    allowed_exact = {
        "hi clear",
        'if exists("syntax_on")',
        "syntax reset",
        "endif",
        'if has("termguicolors")',
        "set termguicolors",
        "set background=dark",
        "set background=light",
    }
    colors_name_re = re.compile(r'^let g:colors_name = "([a-z0-9][a-z0-9-]{0,62})"$')
    for lineno, raw in enumerate(text.splitlines(), start=1):
        s = raw.strip()
        if not s:
            continue
        if raw.lstrip().startswith('"'):
            if _VIM_MODELINE_RE.search(raw):
                errors.append(f"Vim line {lineno}: disallowed modeline in comment")
            continue
        if s in allowed_exact:
            continue
        m_name = colors_name_re.fullmatch(s)
        if m_name:
            if slug and m_name.group(1) != slug:
                errors.append(f"Vim line {lineno}: g:colors_name '{m_name.group(1)}' does not match slug '{slug}'")
            continue
        if _VIM_HI_LINE_RE.fullmatch(s):
            continue
        errors.append(f"Vim line {lineno}: disallowed Vimscript statement: {s[:80]}")
    return errors


def extract_kde_theme_craft_slug(text: str) -> str | None:
    for line in text.splitlines()[:5]:
        m = re.fullmatch(r"#\s*theme-craft-slug:\s*([a-z0-9][a-z0-9-]{0,62})", line.strip())
        if m:
            return m.group(1)
    return None


def validate_kde_plasma_colors(text: str, slug: str | None = None) -> list[str]:
    """Strict allowlist for KDE Plasma .colors files (blocks [$e] expansion, non-finite floats, unknown keys)."""
    errors: list[str] = []
    if _ANSI_ESCAPE_RE.search(text) or _has_forbidden_controls(text.replace("\r", "").replace("\n", "")):
        return ["KDE Plasma .colors contains disallowed ANSI escape, control, or Unicode format characters"]
    if "[$" in text:
        errors.append("KDE Plasma .colors contains forbidden [$...] dynamic expansion marker")
    marker_slug = extract_kde_theme_craft_slug(text)
    if slug is not None and marker_slug is not None and marker_slug != slug:
        errors.append(f"KDE Plasma .colors marker slug '{marker_slug}' does not match expected '{slug}'")
    cur_section: str | None = None
    for lineno, raw in enumerate(text.splitlines(), start=1):
        s = raw.strip()
        if not s:
            continue
        if s.startswith("#"):
            if not re.fullmatch(r"#\s*theme-craft-slug:\s*[a-z0-9][a-z0-9-]{0,62}", s):
                errors.append(f"KDE .colors line {lineno}: disallowed comment")
            continue
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
            if sec not in _KDE_ALLOWED_SECTIONS:
                errors.append(f"KDE .colors line {lineno}: disallowed section '[{sec}]'")
                cur_section = None
            else:
                cur_section = sec
            continue
        if cur_section is None or "=" not in s:
            errors.append(f"KDE .colors line {lineno}: unexpected line outside allowed section")
            continue
        k, v = (part.strip() for part in s.split("=", 1))
        if cur_section == "General" and k in _KDE_GENERAL_KEYS:
            if k == "shadeSortColumn":
                if v not in ("true", "false"):
                    errors.append(f"KDE .colors line {lineno}: invalid bool for {k}")
            elif not v or not _KDE_SAFE_NAME_RE.fullmatch(v):
                errors.append(f"KDE .colors line {lineno}: invalid characters in {k}: {v!r}")
        elif (cur_section.startswith("Colors:") or cur_section.startswith("ColorEffects:") or cur_section == "WM") and k in _KDE_COLOR_KEYS:
            if not _KDE_RGB_RE.fullmatch(v):
                errors.append(f"KDE .colors line {lineno}: invalid RGB triple for {k}: {v!r}")
        elif cur_section.startswith("ColorEffects:") and k in _KDE_EFFECT_NUM_KEYS:
            try:
                num = float(v)
            except ValueError:
                errors.append(f"KDE .colors line {lineno}: invalid number for {k}: {v!r}")
            else:
                if not math.isfinite(num):
                    errors.append(f"KDE .colors line {lineno}: non-finite number for {k}: {v!r}")
        elif cur_section.startswith("ColorEffects:") and k in _KDE_BOOL_KEYS:
            if v not in ("true", "false"):
                errors.append(f"KDE .colors line {lineno}: invalid bool for {k}")
        else:
            errors.append(f"KDE .colors line {lineno}: disallowed key '{k}' in [{cur_section}]")
    return errors


def _strip_css_comments_string_aware(text: str) -> tuple[str, list[str]]:
    """Single-pass CSS lexer tracking quoted strings and /* ... */ comments; fails closed if unclosed."""
    out: list[str] = []
    errors: list[str] = []
    i = 0
    n = len(text)
    in_quote: str | None = None
    while i < n:
        ch = text[i]
        if in_quote is not None:
            if ch == "\\":
                out.append(ch)
                if i + 1 < n:
                    out.append(text[i + 1])
                    i += 2
                    continue
                i += 1
                continue
            out.append(ch)
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                errors.append("unclosed CSS comment")
                break
            out.append(" ")
            i = end + 2
            continue
        if ch == "*" and i + 1 < n and text[i + 1] == "/":
            errors.append("unmatched CSS comment close '*/'")
            i += 2
            continue
        out.append(ch)
        i += 1
    if in_quote is not None:
        errors.append("unclosed CSS string literal")
    return ("".join(out), errors)


def validate_css_safe(text: str, label: str) -> list[str]:
    """Reject dangerous CSS constructs (backslashes, @import, url/image-set/cross-fade/src/expression, remote/data/file URIs, controls)."""
    errors: list[str] = []
    if _ANSI_ESCAPE_RE.search(text) or _has_forbidden_controls(text.replace("\r", "").replace("\n", "")):
        return [f"{label} contains disallowed ANSI escape, control, or Unicode format characters"]
    stripped, lex_errs = _strip_css_comments_string_aware(text)
    for le in lex_errs:
        errors.append(f"{label} contains {le}")
    if "\\" in stripped:
        errors.append(f"{label} contains forbidden CSS backslash escape sequence")
    if _CSS_FORBIDDEN_RE.search(stripped):
        errors.append(f"{label} contains forbidden CSS directive or URI (@import/url/image-set/cross-fade/src/expression/remote/data/file)")
    return errors


def validate_btop_theme(text: str) -> list[str]:
    """Strict allowlist for passive btop .theme files."""
    errors: list[str] = []
    if _ANSI_ESCAPE_RE.search(text) or _has_forbidden_controls(text.replace("\r", "").replace("\n", "")):
        return ["btop theme contains disallowed ANSI escape, control, or Unicode format characters"]
    for lineno, raw in enumerate(text.splitlines(), start=1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        m = _BTOP_LINE_RE.fullmatch(s)
        if not m:
            errors.append(f"btop theme line {lineno}: disallowed directive: {s[:80]}")
    return errors


# ---------------------------------------------------------------------------
# btop Theme (.theme)
# ---------------------------------------------------------------------------


def build_btop_theme(name: str, slug: str, v: dict[str, Any]) -> str:
    a = v["ansi"]
    safe_name = _safe_comment(name)
    safe_slug = _safe_comment(slug)
    lines = [
        f"# {safe_name} — btop theme (generated by theme-craft, slug: {safe_slug})",
        f'theme[main_bg]="{v["background"]}"',
        f'theme[main_fg]="{v["foreground"]}"',
        f'theme[title]="{v["bold"]}"',
        f'theme[hi_fg]="{v["accent"]}"',
        f'theme[selected_bg]="{v["selection_bg"]}"',
        f'theme[selected_fg]="{v["selection_fg"]}"',
        f'theme[inactive_fg]="{v["subtext0"]}"',
        f'theme[graph_text]="{v["overlay1"]}"',
        f'theme[meter_bg]="{v["panel_bg"]}"',
        f'theme[proc_misc]="{a[6]}"',
        f'theme[cpu_box]="{v["accent"]}"',
        f'theme[mem_box]="{a[2]}"',
        f'theme[net_box]="{a[5]}"',
        f'theme[proc_box]="{a[6]}"',
        f'theme[div_line]="{v["surface1"]}"',
        f'theme[temp_start]="{a[2]}"',
        f'theme[temp_mid]="{a[3]}"',
        f'theme[temp_end]="{a[1]}"',
        f'theme[cpu_start]="{a[6]}"',
        f'theme[cpu_mid]="{a[4]}"',
        f'theme[cpu_end]="{a[5]}"',
        f'theme[free_start]="{a[2]}"',
        f'theme[free_mid]="{a[10]}"',
        f'theme[free_end]="{a[6]}"',
        f'theme[cached_start]="{a[4]}"',
        f'theme[cached_mid]="{a[12]}"',
        f'theme[cached_end]="{a[5]}"',
        f'theme[available_start]="{a[3]}"',
        f'theme[available_mid]="{a[11]}"',
        f'theme[available_end]="{v["peach"]}"',
        f'theme[used_start]="{a[1]}"',
        f'theme[used_mid]="{a[9]}"',
        f'theme[used_end]="{v["peach"]}"',
        f'theme[download_start]="{a[4]}"',
        f'theme[download_mid]="{a[6]}"',
        f'theme[download_end]="{a[2]}"',
        f'theme[upload_start]="{a[5]}"',
        f'theme[upload_mid]="{a[13]}"',
        f'theme[upload_end]="{a[1]}"',
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Windows Terminal (JSON schemes + settings.json merge + wallpaper)
# ---------------------------------------------------------------------------

WINDOWS_TERMINAL_SCHEME_KEYS = frozenset({
    "name",
    "background",
    "foreground",
    "cursorColor",
    "selectionBackground",
    "black",
    "red",
    "green",
    "yellow",
    "blue",
    "purple",
    "cyan",
    "white",
    "brightBlack",
    "brightRed",
    "brightGreen",
    "brightYellow",
    "brightBlue",
    "brightPurple",
    "brightCyan",
    "brightWhite",
})
_WT_ANSI_KEY_MAP = (
    "black", "red", "green", "yellow", "blue", "purple", "cyan", "white",
    "brightBlack", "brightRed", "brightGreen", "brightYellow",
    "brightBlue", "brightPurple", "brightCyan", "brightWhite",
)


def build_windows_terminal_schemes(
    name: str,
    slug: str,
    variants: dict[str, Any],
) -> list[dict[str, str]]:
    """Build Windows Terminal color scheme objects (dark and/or light) from canonical variants."""
    schemes: list[dict[str, str]] = []
    safe_name = _strip_controls(name).strip() or slug
    for mode in ("dark", "light"):
        if mode not in variants:
            continue
        v = variants[mode]
        a = v["ansi"]
        scheme: dict[str, str] = {
            "name": f"{safe_name} ({mode.capitalize()})",
            "background": v["background"],
            "foreground": v["foreground"],
            "cursorColor": v["cursor"],
            "selectionBackground": v["selection_bg"],
        }
        for idx, wt_key in enumerate(_WT_ANSI_KEY_MAP):
            scheme[wt_key] = a[idx]
        schemes.append(scheme)
    return schemes


_WT_MAX_NAME_LEN = 80


def validate_windows_terminal_schemes(
    text: str,
    *,
    expected_names: set[str] | None = None,
) -> list[str]:
    """Strictly validate Windows Terminal scheme JSON list (no dup keys, NaN/Inf, extra keys, dup/foreign names, or bad hex)."""
    errors: list[str] = []
    try:
        data = _json_loads_no_dups(text)
    except Exception as exc:
        return [f"Windows Terminal scheme JSON invalid: {exc}"]
    _scan_json_strings(data, "windows-terminal", errors)
    if not isinstance(data, list) or not data:
        return errors + ["Windows Terminal scheme file must be a non-empty JSON array of scheme objects"]
    seen_names: set[str] = set()
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            errors.append(f"Windows Terminal scheme[{idx}] must be an object")
            continue
        extra = set(item.keys()) - WINDOWS_TERMINAL_SCHEME_KEYS
        if extra:
            errors.append(f"Windows Terminal scheme[{idx}] has disallowed keys: {sorted(extra)}")
        missing = WINDOWS_TERMINAL_SCHEME_KEYS - set(item.keys())
        if missing:
            errors.append(f"Windows Terminal scheme[{idx}] missing required keys: {sorted(missing)}")
        s_name = item.get("name")
        if not isinstance(s_name, str) or not s_name.strip():
            errors.append(f"Windows Terminal scheme[{idx}].name must be a non-empty string")
        else:
            if len(s_name) > _WT_MAX_NAME_LEN:
                errors.append(f"Windows Terminal scheme[{idx}].name exceeds {_WT_MAX_NAME_LEN} chars")
            if s_name in seen_names:
                errors.append(f"Windows Terminal duplicate scheme name: {s_name!r}")
            seen_names.add(s_name)
            if expected_names is not None and s_name not in expected_names:
                errors.append(
                    f"Windows Terminal scheme[{idx}].name {s_name!r} does not match expected pack names {sorted(expected_names)}"
                )
        for k in WINDOWS_TERMINAL_SCHEME_KEYS - {"name"}:
            val = item.get(k)
            if k in item and (not isinstance(val, str) or not _HEX_RE.fullmatch(val)):
                errors.append(f"Windows Terminal scheme[{idx}].{k} must be #RRGGBB (got {val!r})")
    return errors


def merge_windows_terminal_settings(
    existing_data: dict[str, Any],
    schemes: list[dict[str, str]],
    *,
    slug: str,
    wallpaper_path: str | None = None,
    wallpaper_opacity: float | None = None,
) -> dict[str, Any]:
    """Merge theme-craft schemes + optional terminal wallpaper into Windows Terminal settings.json."""
    out = dict(existing_data)
    existing_schemes = out.get("schemes")
    if not isinstance(existing_schemes, list):
        existing_schemes = []
    incoming_names = {s["name"] for s in schemes}
    kept = [s for s in existing_schemes if not (isinstance(s, dict) and s.get("name") in incoming_names)]
    out["schemes"] = kept + [dict(s) for s in schemes]

    profiles = out.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}
    else:
        profiles = dict(profiles)
    defaults = profiles.get("defaults")
    if not isinstance(defaults, dict):
        defaults = {}
    else:
        defaults = dict(defaults)

    dark_name = next((s["name"] for s in schemes if s["name"].endswith("(Dark)")), None)
    light_name = next((s["name"] for s in schemes if s["name"].endswith("(Light)")), None)
    if dark_name and light_name:
        defaults["colorScheme"] = {"dark": dark_name, "light": light_name}
    else:
        defaults["colorScheme"] = dark_name or light_name or schemes[0]["name"]

    if wallpaper_path is not None:
        safe_wp = _strip_controls(wallpaper_path).strip()
        defaults["backgroundImage"] = safe_wp
        raw_op = 0.35 if wallpaper_opacity is None else float(wallpaper_opacity)
        defaults["backgroundImageOpacity"] = round(max(0.15, min(0.85, raw_op)), 2)
        defaults["backgroundImageStretchMode"] = "uniformToFill"

    profiles["defaults"] = defaults
    out["profiles"] = profiles
    return out


# ---------------------------------------------------------------------------
# Notepad++ Theme (.xml)
# ---------------------------------------------------------------------------

_NPP_ALLOWED_TAGS = frozenset({
    "NotepadPlus",
    "GlobalStyles",
    "WidgetStyle",
    "LexerStyles",
    "LexerType",
    "WordsStyle",
})
_NPP_TAG_ATTRS: dict[str, frozenset[str]] = {
    "NotepadPlus": frozenset(),
    "GlobalStyles": frozenset(),
    "LexerStyles": frozenset(),
    "WidgetStyle": frozenset({"name", "styleID", "fgColor", "bgColor", "fontName", "fontStyle", "fontSize"}),
    "LexerType": frozenset({"name", "desc", "ext"}),
    "WordsStyle": frozenset({"name", "styleID", "fgColor", "bgColor", "fontName", "fontStyle", "fontSize"}),
}
_NPP_HEX6_RE = re.compile(r"^[0-9A-Fa-f]{6}$")
_NPP_DIGITS_RE = re.compile(r"^[0-9]{1,6}$")
_NPP_SAFE_TEXT_RE = re.compile(r"^[A-Za-z0-9 _.-]{0,64}$")


def _npp_hex(color: str) -> str:
    return color.lstrip("#").upper()


def build_notepad_pp_xml(name: str, slug: str, v: dict[str, Any]) -> str:
    """Build a strict, comment-free Notepad++ theme XML file from canonical palette variant."""
    a = v["ansi"]
    bg = _npp_hex(v["background"])
    fg = _npp_hex(v["foreground"])
    panel = _npp_hex(v["panel_bg"])
    sidebar = _npp_hex(v["sidebar_bg"])
    sel_bg = _npp_hex(v["selection_bg"])
    accent = _npp_hex(v["accent"])
    sub = _npp_hex(v["subtext0"])
    ov0 = _npp_hex(v["overlay0"])
    link = _npp_hex(v["link"])
    cursor = _npp_hex(v["cursor"])
    peach = _npp_hex(v["peach"])

    root = ET.Element("NotepadPlus")
    gs = ET.SubElement(root, "GlobalStyles")
    global_styles = (
        ("Global override", "0", fg, bg),
        ("Default Style", "32", fg, bg),
        ("Indent guideline style", "37", ov0, bg),
        ("Brace highlight style", "34", accent, panel),
        ("Bad brace colour", "35", _npp_hex(a[1]), bg),
        ("Current line background colour", "0", fg, panel),
        ("Selected text colour", "0", _npp_hex(v["selection_fg"]), sel_bg),
        ("Caret colour", "2069", cursor, bg),
        ("Edge colour", "0", _npp_hex(v["surface1"]), bg),
        ("Line number margin", "33", ov0, sidebar),
        ("Fold", "0", sub, sidebar),
        ("Fold active", "0", accent, sidebar),
        ("Fold margin", "0", sidebar, sidebar),
        ("White space symbol", "0", _npp_hex(v["surface1"]), bg),
        ("Find Mark Style", "31", bg, _npp_hex(a[3])),
        ("URL hovered", "0", link, bg),
    )
    for g_name, style_id, g_fg, g_bg in global_styles:
        ET.SubElement(
            gs,
            "WidgetStyle",
            {
                "name": g_name,
                "styleID": style_id,
                "fgColor": g_fg,
                "bgColor": g_bg,
                "fontName": "",
                "fontStyle": "0",
                "fontSize": "",
            },
        )

    ls = ET.SubElement(root, "LexerStyles")
    lexers: list[tuple[str, str, str, list[tuple[str, str, str, str]]]] = [
        (
            "python",
            "Python",
            "py pyw",
            [
                ("DEFAULT", "0", fg, "0"),
                ("COMMENTLINE", "1", sub, "2"),
                ("NUMBER", "2", _npp_hex(a[3]), "0"),
                ("STRING", "3", _npp_hex(a[2]), "0"),
                ("CHARACTER", "4", _npp_hex(a[2]), "0"),
                ("KEYWORDS", "5", _npp_hex(a[5]), "1"),
                ("TRIPLE", "6", _npp_hex(a[2]), "0"),
                ("CLASSNAME", "8", _npp_hex(a[6]), "1"),
                ("DEFNAME", "9", _npp_hex(a[4]), "1"),
                ("OPERATOR", "10", _npp_hex(v["overlay1"]), "0"),
                ("IDENTIFIER", "11", fg, "0"),
                ("DECORATOR", "15", peach, "0"),
            ],
        ),
        (
            "javascript",
            "JavaScript",
            "js mjs cjs jsx",
            [
                ("DEFAULT", "41", fg, "0"),
                ("COMMENT", "42", sub, "2"),
                ("COMMENTLINE", "43", sub, "2"),
                ("NUMBER", "45", _npp_hex(a[3]), "0"),
                ("WORD", "46", _npp_hex(a[5]), "1"),
                ("STRING", "48", _npp_hex(a[2]), "0"),
                ("OPERATOR", "50", _npp_hex(v["overlay1"]), "0"),
                ("IDENTIFIER", "44", fg, "0"),
            ],
        ),
        (
            "json",
            "JSON",
            "json",
            [
                ("DEFAULT", "0", fg, "0"),
                ("NUMBER", "1", _npp_hex(a[3]), "0"),
                ("STRING", "2", _npp_hex(a[2]), "0"),
                ("PROPERTYNAME", "4", _npp_hex(a[6]), "0"),
                ("OPERATOR", "6", _npp_hex(v["overlay1"]), "0"),
                ("KEYWORD", "11", _npp_hex(a[5]), "1"),
            ],
        ),
        (
            "markdown",
            "Markdown",
            "md markdown",
            [
                ("DEFAULT", "0", fg, "0"),
                ("STRONG", "2", _npp_hex(v["bold"]), "1"),
                ("EM1", "3", _npp_hex(v["secondary_accent"]), "2"),
                ("HEADER1", "6", accent, "1"),
                ("HEADER2", "7", accent, "1"),
                ("LINK", "18", link, "0"),
                ("CODE", "19", _npp_hex(a[6]), "0"),
            ],
        ),
    ]
    for l_name, l_desc, l_ext, words in lexers:
        lt = ET.SubElement(ls, "LexerType", {"name": l_name, "desc": l_desc, "ext": l_ext})
        for w_name, w_id, w_fg, w_style in words:
            ET.SubElement(
                lt,
                "WordsStyle",
                {
                    "name": w_name,
                    "styleID": w_id,
                    "fgColor": w_fg,
                    "bgColor": bg,
                    "fontName": "",
                    "fontStyle": w_style,
                    "fontSize": "",
                },
            )

    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def validate_notepad_pp_xml(text: str) -> list[str]:
    """Strict allowlist validator for Notepad++ XML themes (no DTD/ENTITY/CDATA/PI/comments/unknown tags or attrs)."""
    errors: list[str] = []
    if _ANSI_ESCAPE_RE.search(text) or _has_forbidden_controls(text.replace("\r", "").replace("\n", "")):
        return ["Notepad++ XML contains disallowed ANSI escape, control, or Unicode format characters"]
    if "<!" in text:
        return ["Notepad++ XML contains forbidden declaration/comment/CDATA ('<!')"]
    if "<?" in text:
        pi_check = re.sub(
            r'^\s*<\?xml\s+version=["\']1\.[01]["\'](?:\s+encoding=["\']UTF-8["\'])?\s*\?>',
            "",
            text,
            count=1,
            flags=re.IGNORECASE,
        )
        if "<?" in pi_check:
            return ["Notepad++ XML contains forbidden processing instruction"]
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [f"Notepad++ XML malformed: {exc}"]
    if root.tag != "NotepadPlus":
        errors.append(f"Notepad++ XML root must be <NotepadPlus> (got {root.tag})")
    for elem in root.iter():
        allowed_attrs = _NPP_TAG_ATTRS.get(elem.tag)
        if allowed_attrs is None:
            errors.append(f"Notepad++ XML contains disallowed tag '<{elem.tag}>'")
            continue
        if elem.text is not None:
            if _ANSI_ESCAPE_RE.search(elem.text) or _has_forbidden_controls(elem.text.replace("\r", "").replace("\n", "")):
                errors.append(f"Notepad++ XML <{elem.tag}> text contains disallowed control/ANSI/Cf characters")
            elif elem.text.strip():
                errors.append(f"Notepad++ XML <{elem.tag}> contains disallowed non-whitespace text content")
        if elem.tail is not None:
            if _ANSI_ESCAPE_RE.search(elem.tail) or _has_forbidden_controls(elem.tail.replace("\r", "").replace("\n", "")):
                errors.append(f"Notepad++ XML <{elem.tag}> tail contains disallowed control/ANSI/Cf characters")
            elif elem.tail.strip():
                errors.append(f"Notepad++ XML <{elem.tag}> contains disallowed non-whitespace tail content")
        disallowed_attrs = set(elem.attrib.keys()) - allowed_attrs
        if disallowed_attrs:
            errors.append(f"Notepad++ XML <{elem.tag}> has disallowed attributes: {sorted(disallowed_attrs)}")
        for attr in ("fgColor", "bgColor"):
            if attr in elem.attrib:
                val = elem.attrib[attr]
                if not _NPP_HEX6_RE.fullmatch(val):
                    errors.append(f"Notepad++ XML <{elem.tag}> invalid {attr}={val!r} (expected 6 hex digits)")
        for attr in ("styleID", "fontStyle"):
            if attr in elem.attrib and not _NPP_DIGITS_RE.fullmatch(elem.attrib[attr]):
                errors.append(f"Notepad++ XML <{elem.tag}> invalid {attr}={elem.attrib[attr]!r} (expected digits)")
        if "fontSize" in elem.attrib and elem.attrib["fontSize"] != "" and not _NPP_DIGITS_RE.fullmatch(elem.attrib["fontSize"]):
            errors.append(f"Notepad++ XML <{elem.tag}> invalid fontSize={elem.attrib['fontSize']!r}")
        for attr in ("name", "desc", "ext", "fontName"):
            if attr in elem.attrib and not _NPP_SAFE_TEXT_RE.fullmatch(elem.attrib[attr]):
                errors.append(f"Notepad++ XML <{elem.tag}> invalid {attr}={elem.attrib[attr]!r}")
        for ak, av in elem.attrib.items():
            if _ANSI_ESCAPE_RE.search(av) or _has_forbidden_controls(av):
                errors.append(f"Notepad++ XML attribute '{ak}' contains disallowed control/ANSI/Cf characters")
    return errors
