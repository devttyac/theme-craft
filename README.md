# theme-craft

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![License MIT](https://img.shields.io/badge/license-MIT-E2A24B?style=flat-square)
![Zero Runtime Deps](https://img.shields.io/badge/deps-stdlib%20only-8DB573?style=flat-square)

Give your whole computer one cohesive Dark and Light look from a single color theme. Instead of editing 20 apps one by one, `theme-craft` styles your terminal, code editor, notes app, and AI tools — and saves matching desktop and phone wallpapers ready to set.

![theme-craft showcase of the Dune Arrakis theme across Kitty terminal, Fastfetch, VS Code, Dark and Light desktop cards, and matching wallpapers](assets/showcase-hero.png)

*Previews above and below show **Dune Arrakis**, a custom example look. The repository ships a clean starter theme called [midnight-slate](examples/midnight-slate/palette.json) you can try right away.*

## In Action

| Kitty Terminal + Fastfetch | VS Code Color Theme |
| --- | --- |
| ![Kitty terminal styled with the Dune Arrakis look, Fastfetch emblem, color swatches, and sample commands](assets/app-terminal-fastfetch.png) | ![VS Code running the Dune Arrakis Dark look with readable code highlighting and contrast check results](assets/app-editor-vscode.png) |

![Side-by-side Dune Arrakis Dark and Light comparison with color swatches and matching desktop and phone wallpaper previews](assets/app-desktop-light-dark.png)

## Why `theme-craft`?

- **One matching look everywhere:** Your terminal, editor, notes, AI tools, and wallpapers share the same Dark and Light colors with no clashing windows.
- **Finds your apps automatically:** Detects what is installed on Mac, Linux, or Windows and skips everything else — no hunting for hidden settings folders.
- **Easy on your eyes:** Checks text-versus-background readability before installing so you never get stuck with dim or unreadable text.
- **Risk-free to try, instant undo:** Previews every change first, leaves your personal app preferences untouched, and rolls back to your previous look in one step.
- **Private, offline, and wallpaper-ready:** Runs locally with nothing extra to install, no accounts, and no cloud calls. Optionally pair with [`visual-craft`](https://github.com/devttyac/visual-craft) (separate install, not bundled — see [`docs/visual-craft-integration.md`](docs/visual-craft-integration.md)) for custom or AI-generated wallpapers and terminal art.

> [!IMPORTANT]
> Wallpaper images for your desktop and phone home/lock screens are **save-only**. `theme-craft` places them in `Downloads/Wallpaper/<theme>/` and never changes your OS or phone background automatically.

## Quick Start

1. **Install** (Python 3.11+):
   ```bash
   git clone https://github.com/devttyac/theme-craft.git
   cd theme-craft
   python3 -m venv .venv && source .venv/bin/activate
   pip install -e .
   ```
   *Windows (PowerShell):* `py -m venv .venv; .venv\Scripts\Activate.ps1; pip install -e .`

2. **Discover installed apps & generate from the starter palette:**
   ```bash
   theme-craft discover
   theme-craft generate --palette examples/midnight-slate/palette.json --targets auto
   ```
   Outputs default to `~/Downloads/theme-craft/midnight-slate/` on macOS/Linux and `%USERPROFILE%\Downloads\theme-craft\midnight-slate\` on Windows.

3. **Validate, preview, and install:**
   ```bash
   theme-craft validate --dir ~/Downloads/theme-craft/midnight-slate
   theme-craft install --dir ~/Downloads/theme-craft/midnight-slate --targets auto --dry-run
   theme-craft install --dir ~/Downloads/theme-craft/midnight-slate --targets auto --apply --confirm
   ```

## Default Working Folders

| Purpose | macOS / Linux | Windows | Override |
| --- | --- | --- | --- |
| Theme packs & working outputs | `~/Downloads/theme-craft/<slug>/` | `%USERPROFILE%\Downloads\theme-craft\<slug>\` | `--output-dir`, `--out`, or `THEME_CRAFT_OUTPUT_DIR` |
| Save-only device wallpapers | `~/Downloads/Wallpaper/<slug>/` | `%USERPROFILE%\Downloads\Wallpaper\<slug>\` | `--wallpaper-dir` |

## Architecture & Lifecycle

```mermaid
flowchart LR
  accDescr: One palette.json feeds generate or import, passes WCAG and allowlist validation, pauses at dry-run confirmation, then installs with exclusive backups for tune, revert, or remove.
  P["palette.json<br/>(+ optional assets)"] --> G["generate"]
  I["Existing theme<br/>(.conf / .json / agy)"] --> IMP["import"] --> P
  G --> V["validate<br/>(WCAG + allowlists)"]
  V --> D["install --dry-run"]
  D --> A{"User confirms<br/>--apply --confirm"}
  A -->|Yes| L["Exclusive backups +<br/>atomic install / reload"]
  L --> T["tune / list / current"]
  L --> R["revert / remove"]
```

<details>
<summary><strong>All 20 Supported Targets</strong> (8 core + 12 optional)</summary>

Run `theme-craft targets --json` to inspect the live registry. Note: `--targets auto` selects every installed target except `obsidian` (pass `--targets obsidian` explicitly). `--targets all` selects the 8 core targets on `generate`/`install` (optional targets can be added by ID) and all 20 targets on `remove`.

| Target ID | OS | Wallpapers | Apply Mode | Destination |
| --- | --- | --- | --- | --- |
| `antigravity-desktop` | macOS / Linux / Win | `home`, `chat`, `chatColumn` | 1-click UI | `~/.gemini/config/plugins/<slug>/` |
| `kitty` | macOS / Linux | `kitty_bg` | Auto + reload | `~/.config/kitty/themes/<slug>.conf` |
| `fastfetch` | macOS / Linux / Win | `fastfetch_logo` | Auto-apply | `~/.config/fastfetch/config.jsonc` (+ `terminal-app.jsonc`) |
| `herdr-desktop` | macOS / Linux | Colors only | Auto-apply | `~/.config/herdr-app/` |
| `herdr-tui` | macOS / Linux | Colors only | Auto + reload | `~/.config/herdr/config.toml` |
| `terminal-app` | macOS | Colors only | Double-click | `terminal-app/*.terminal` |
| `windows-terminal` | Windows | `wt_bg` / `kitty_bg` | Auto-apply | `%LOCALAPPDATA%\Packages\Microsoft.WindowsTerminal*\LocalState\settings.json` |
| `notepad-plus-plus` | Windows | Colors only | 1-click UI | `%APPDATA%\Notepad++\themes\<slug>.xml` |
| `vscode` | macOS / Linux / Win | Colors only | 1-click UI | `~/.vscode/extensions/theme-craft-<slug>/` |
| `vim` | macOS / Linux / Win | Colors only | `:colorscheme` | `~/.vim/colors/<slug>.vim` (`vimfiles\colors\`) |
| `joplin` | macOS / Linux / Win | Colors only | Auto-apply | `~/.config/joplin-desktop/user{chrome,style}.css` |
| `starship` | macOS / Linux / Win | Colors only | Auto-apply | `~/.config/starship.toml` |
| `kde-plasma` | Linux | Colors only | Auto-apply | `~/.local/share/color-schemes/<Name>.colors` |
| `btop` | macOS / Linux | Colors only | 1-click UI | `~/.config/btop/themes/<slug>.theme` |
| `bat` | macOS / Linux / Win | Colors only | `bat cache --build` | `~/.config/bat/themes/` (`%APPDATA%\bat\themes\`) |
| `agy` | macOS / Linux / Win | Colors only | `/theme import` | `agy/<slug>-<mode>` |
| `codex` | macOS / Linux / Win | Colors only | `/theme` picker | `~/.codex/themes/<slug>-<mode>.tmTheme` |
| `claude-code` | macOS / Linux / Win | Colors only | `/theme` picker | `~/.claude/themes/<slug>-<mode>.json` |
| `obsidian` | macOS / Linux / Win | Colors only | CSS snippet | `obsidian/<slug>.css` |
| `device-wallpapers` | macOS / Linux / Win | Desktop + Phone Home/Lock | Save-only | `Downloads/Wallpaper/<slug>/` |

</details>

<details>
<summary><strong>CLI Reference & Security Safeguards</strong></summary>

- **Commands:** `discover`, `targets`, `generate`, `validate [--aaa]`, `import`, `install`, `list`, `current`, `tune`, `revert`, `remove`. Every command supports `--json`, `--home`, `--kitty-dir`, `--fastfetch-dir`, `--wallpaper-dir`, and `--output-dir`.
- **Portable Agent Skill:** Use [`skill/theme-craft/SKILL.md`](skill/theme-craft/SKILL.md) with any AI coding agent that can run shell commands.
- **Core config preservation:** Never overwrites `~/.codex/config.toml`, `~/.claude/settings.json`, `~/.gemini/antigravity-cli/settings.json`, `~/.vimrc`, VS Code `settings.json`, or Notepad++ `config.xml`.
- **Allowlists & safety:** Pre-execution allowlists cover Kitty, Fastfetch (recursive ANSI/control/`Cf`/Tag-block scanning), Notepad++ XML, Windows Terminal JSONC, SVG (`<= 512 KiB`), CSS lexing, VS Code, Antigravity Desktop, Starship, Herdr TUI, Vim, KDE Plasma, and btop. Uses `O_NOFOLLOW | O_BINARY`, NTFS junction / `FILE_ATTRIBUTE_REPARSE_POINT` checks, exclusive backups, and secret-stripped subprocess environments. Full details in [`SECURITY.md`](SECURITY.md).

</details>

## FAQ

- **Does `theme-craft` bundle `visual-craft` or call an AI API?** No. Install `visual-craft` separately from [github.com/devttyac/visual-craft](https://github.com/devttyac/visual-craft) only if you want closed-loop artwork QA; see [`docs/visual-craft-integration.md`](docs/visual-craft-integration.md).
- **Can I add another app?** Yes. Register it in `TARGET_REGISTRY` inside `src/theme_craft/cli.py` using the checklist in [`docs/onboarding-targets.md`](docs/onboarding-targets.md).
- **How do I roll back?** Run `theme-craft revert --target all --dry-run`, then re-run with `--apply --confirm`.

## Contributing & License

- **Tests:** `python3 -B -m unittest discover -s tests -v` (CI matrix: Ubuntu, macOS, Windows across Python 3.11–3.13).
- **Contributing:** See [`CONTRIBUTING.md`](CONTRIBUTING.md).
- **Security:** See [`SECURITY.md`](SECURITY.md).
- **Changelog:** See [`CHANGELOG.md`](CHANGELOG.md).
- **License:** [MIT](LICENSE).

<!-- readme-craft:style=product-gallery palette=slate-amber-parchment layout=showcase-split diagram=mermaid-lifecycle -->
