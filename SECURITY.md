# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `1.0.x` | Yes |

## Reporting a Vulnerability

Please report security vulnerabilities privately via GitHub Private Vulnerability Reporting on this repository (do **not** open a public issue for exploitable flaws).

When submitting a report, please include:
- A minimal synthetic reproduction (no real user configs, credentials, or personal paths).
- The affected OS, Python version, and `theme-craft` command/target.
- Expected vs. actual behavior and impact.

## Security Model & Safeguards

`theme-craft` is a local, single-user, zero-dependency Python 3.11+ CLI. It makes zero network requests, stores no credentials, and treats every input theme file, config, backup, SVG, raster image, and subprocess output as untrusted data.

- **Dry-run by default:** Mutating commands (`install`, `tune`, `revert`, `remove`) default to `--dry-run` and exit `2` if `--apply` is passed without `--confirm`.
- **Pre-execution allowlists:** Strict allowlists validate every generated or imported artifact *before* invoking external parsers or writing live configs:
  - Kitty `.conf` blocks `geninclude`, `include`, `globinclude`, `envinclude`, `shell`, `watcher`, `allow_remote_control`, `map`, and line continuations.
  - Fastfetch `.jsonc` blocks `command`, `command-raw`, `publicip`, `weather`, and `data` logos; recursively scans all keys/strings for ANSI escapes, C0/C1 controls, Unicode `Cf`, Tag-block (`U+E0000`–`U+E007F`), and `U+0085`/`U+2028`/`U+2029`.
  - Notepad++ XML rejects any `<!` declaration (`<!DOCTYPE`, `<!ENTITY`, `<!--`, `<![CDATA[`), extra processing instructions, unknown tags/attributes, non-whitespace text/tail content, control/`Cf` chars (including decoded numeric character references), and non-6-hex bare color values.
  - Windows Terminal scheme JSON rejects duplicate keys, `NaN`/`Infinity`, extra keys, duplicate names, oversized names, and foreign scheme names that do not match the pack's declared variants.
  - SVG wallpapers (`<= 512 KiB`) reject DTDs/entities, PIs, comments, `<script>`, `<foreignObject>`, `<use>`, `<animate>`, `<image>`, `on*` handlers, unsafe URI schemes, and external URLs.
  - CSS snippets (`joplin`, `obsidian`) use a string-aware comment lexer rejecting backslashes, `@import`, `url()`, `image-set()`, `cross-fade()`, `src()`, `expression()`, and remote/data/file URIs.
  - VS Code theme extensions and Antigravity Desktop plugins enforce theme-only file/key allowlists and store backups outside extension/plugin directories.
  - Starship (`[palettes.<slug>]`), Herdr TUI (`[theme]`), Vim colorschemes (passive highlights, modelines blocked), KDE Plasma `.colors` (no `[$e]`, ownership marker), and btop `.theme` (`theme[k]="#RRGGBB"`) enforce strict allowlists.
- **Filesystem, symlink & backup safety:**
  - Text/config reads use `O_RDONLY | O_NOFOLLOW | O_BINARY` (when present) with a `1 MiB` cap.
  - Reparse-point checks (`os.lstat`, `Path.is_junction()`, and `FILE_ATTRIBUTE_REPARSE_POINT` on Windows) guard roots, intermediate parent directories, and targets before reading or writing.
  - Windows env vars (`APPDATA`, `LOCALAPPDATA`, `USERPROFILE`, `THEME_CRAFT_OUTPUT_DIR`) reject relative paths, UNC/device prefixes, alternate data streams (`:`), reserved Windows device names, `..` traversal, and control/`Cf`/Tag-block characters.
  - Backups are created exclusively (`O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_BINARY`, mode `0o600` on POSIX) and validated before `revert` or `remove --restore-backup`.
- **Subprocess isolation:** External CLIs (`kitty`, `fastfetch`, `herdr`, `swift`, `plutil`, `plasma-apply-colorscheme`, `bat`) are called via explicit argument lists (never `shell=True`), explicit timeouts, and a minimal secret-stripped environment. Global reload/cache commands are skipped whenever `--home` differs from the real user home.
- **Core config preservation:** Never overwrites `~/.codex/config.toml`, `~/.claude/settings.json`, `~/.gemini/antigravity-cli/settings.json`, `~/.vimrc`, VS Code `settings.json`, or Notepad++ `config.xml`.

## Known Platform Caveats

- On Windows (`win32`), `os.O_NOFOLLOW` is unavailable and POSIX `0o600` mode bits do not apply NTFS ACLs; backups inherit parent profile-directory ACLs. `theme-craft` compensates with pre-open `os.lstat` / `is_junction` / `FILE_ATTRIBUTE_REPARSE_POINT` checks and `os.O_BINARY` for byte-exact reads/writes.
- Restoring a pre-existing user backup (`kitty.conf.bak-*`, `starship.toml.bak-*`, or Windows Terminal `settings.json.bak-*`) intentionally preserves the user's pre-install content (which may contain user-authored commands or `commandline` actions).

## Out of Scope

- `theme-craft` does not generate images itself or bundle `visual-craft`.
- `theme-craft` never auto-applies OS desktop or mobile phone wallpapers (`device-wallpapers` is save-only).
