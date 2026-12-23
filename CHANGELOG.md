# Changelog

All notable changes to `theme-craft` will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-23

### Added
- Standalone zero-dependency Python 3.11+ package (`theme-craft` CLI and `python -m theme_craft`).
- 20 registered cross-platform targets driven from one canonical `palette.json`:
  - Terminals: `kitty` (wallpaper, tint, opacity, blur, live reload), `windows-terminal` (JSONC merge, wallpaper/opacity, revert), `terminal-app` (macOS native `.terminal` plist).
  - Startup & Prompt: `fastfetch` (Kitty graphics AND Terminal.app/Windows-safe `small` profile), `starship`, `btop`, `bat`.
  - Editors & Notes: `vscode`, `vim`, `notepad-plus-plus` (strict comment-free XML), `joplin`, `obsidian` (optional CSS snippet).
  - Desktop & CLI Suites: `antigravity-desktop` (with Home/Chat/chatColumn wallpapers), `herdr-desktop`, `herdr-tui`, `kde-plasma`, `agy`, `codex`, `claude-code`.
  - Wallpapers: `device-wallpapers` (save-only Desktop/Phone Home & Lock rasters).
- Cross-OS default working folders (`~/Downloads/theme-craft/<slug>/` on macOS/Linux, `%USERPROFILE%\Downloads\theme-craft\<slug>\` on Windows, overridable via `--output-dir` / `--out` or `THEME_CRAFT_OUTPUT_DIR`) and save-only wallpaper folder (`Downloads/Wallpaper/<slug>/`).
- Auto-discovery (`discover`), declarative target registry (`targets`), WCAG 2.1 AA/AAA auditing (`validate --aaa`), importer (`import`), safe tuning (`tune`), exclusive backups (`revert`), and clean removal (`remove`).
- Portable harness-agnostic Agent Skill specification at `skill/theme-craft/SKILL.md`.
- Opt-in `visual-craft` integration guide (`docs/visual-craft-integration.md`) referencing `https://github.com/devttyac/visual-craft` without bundling it.
- New-target onboarding guide (`docs/onboarding-targets.md`) and starter `examples/midnight-slate/palette.json`.
- GitHub Actions cross-OS CI matrix (`ubuntu-latest`, `macos-latest`, `windows-latest`).
