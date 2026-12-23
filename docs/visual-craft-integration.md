# Optional `visual-craft` Integration

`theme-craft` works standalone with zero dependencies — colors, frosted-glass surface tuning, Fastfetch profiles, and existing local wallpapers all work out of the box.

`visual-craft` is **not bundled** inside `theme-craft`. If you want closed-loop artwork QA (deterministic raster perception checks, perceptual dHash anti-reuse tracking, and independent visual critique) for AI-generated or custom wallpapers and Fastfetch emblems, install `visual-craft` separately from its own repository:

- **Repository:** https://github.com/devttyac/visual-craft

## Step 1: Install `visual-craft` Separately

Follow the installation instructions in https://github.com/devttyac/visual-craft:

```bash
git clone https://github.com/devttyac/visual-craft.git
cd visual-craft
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
```

## Step 2: Generate & QA Cohesive Artwork

Use `visual-craft` with a shared theme family key (for example `brand_family: theme-craft-<slug>`) so every surface within one theme shares one visual world while different themes stay visually distinct.

Recommended surface briefs (include your exact `palette.json` hex anchors):

| `palette.json` Key | Aspect | Purpose & Legibility Rules |
| --- | --- | --- |
| `wallpapers.kitty_bg` | `16:9` | Calm upper-left / center-left canvas behind monospace text; focal depth anchored lower-right; no text or watermarks (`<= 4 MiB` recommended). |
| `wallpapers.wt_bg` | `16:9` | Windows Terminal background (optional — defaults to `kitty_bg` when omitted). |
| `wallpapers.home` | `16:9` | Antigravity Desktop Home surface fading smoothly into `background` hex. |
| `wallpapers.chat` | `16:9` | Antigravity Desktop Chat canvas tolerant to wide-to-narrow `object-cover` cropping; graded dark/light enough for prose legibility. |
| `wallpapers.chatColumn` | `16:9` | Reading-column anchor behind code blocks and prose (`<= 4 MiB` raster or `<= 512 KiB` safe SVG). |
| `wallpapers.fastfetch_logo` | `1:1` | Crisp emblem silhouette legible at `30x15` terminal cells fading cleanly into `background` hex; no text. |
| `wallpapers.desktop_home` | `16:9` | Save-only desktop wallpaper with calm left icon lane and clean dock area. |
| `wallpapers.desktop_lock` | `16:9` | Save-only desktop lock screen with generous calm upper-center band for clock/date. |
| `wallpapers.phone_home` | `9:19.5` | Save-only mobile home wallpaper keeping app-icon rows uncluttered. |
| `wallpapers.phone_lock` | `9:19.5` | Save-only mobile lock wallpaper with generous calm upper third for clock/widgets. |

## Step 3: Wire Approved Assets into `palette.json`

1. Copy the verified regular (non-symlink) `.png` / `.jpg` / `.webp` (or safe `<= 512 KiB` `.svg` for Antigravity Desktop) files into your theme folder's `assets/` directory, for example:
   - macOS / Linux: `~/Downloads/theme-craft/<slug>/assets/`
   - Windows: `%USERPROFILE%\Downloads\theme-craft\<slug>\assets\`
2. Reference them relative to `palette.json`:

```json
{
  "wallpapers": {
    "home": { "src": "assets/home.jpg", "rendering": "auto", "opacity": 1.0 },
    "chat": { "src": "assets/chat.jpg", "rendering": "auto", "opacity": 0.35 },
    "chatColumn": { "src": "assets/chat-column.jpg", "rendering": "auto", "opacity": 0.28 },
    "kitty_bg": "assets/kitty-bg.jpg",
    "wt_bg": "assets/kitty-bg.jpg",
    "fastfetch_logo": "assets/logo.jpg",
    "terminal_app_logo_type": "small",
    "desktop_home": "assets/desktop-home.jpg",
    "desktop_lock": "assets/desktop-lock.jpg",
    "phone_home": "assets/phone-home.jpg",
    "phone_lock": "assets/phone-lock.jpg"
  }
}
```

3. Generate, validate, preview, and install with `theme-craft`:

```bash
theme-craft generate --palette ~/Downloads/theme-craft/<slug>/palette.json --targets auto
theme-craft validate --dir ~/Downloads/theme-craft/<slug>
theme-craft install --dir ~/Downloads/theme-craft/<slug> --targets auto --dry-run
theme-craft install --dir ~/Downloads/theme-craft/<slug> --targets auto --apply --confirm
```

> `theme-craft` treats all images and SVGs strictly as untrusted data and never imports or depends on `visual-craft` at runtime.
