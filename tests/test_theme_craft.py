#!/usr/bin/env python3
"""Unit and security regression tests for theme_craft."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from theme_craft import cli as tc  # noqa: E402
from theme_craft import extra_targets as xt  # noqa: E402

MINI_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)

SAFE_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    b'<rect width="100" height="100" fill="#161925"/>'
    b"</svg>"
)

SAMPLE_PALETTE = {
    "name": "Midnight Test",
    "slug": "midnight-test",
    "author": "Aaron Chan",
    "contrast_target": "aa",
    "surface": {
        "background_image_layout": "cscaled",
        "background_tint": 0.55,
        "background_tint_gaps": 1.0,
        "background_opacity": 0.90,
        "background_blur": 24,
        "dynamic_background_opacity": True,
    },
    "variants": {
        "dark": {
            "background": "#161925",
            "foreground": "#E2E8FF",
            "sidebar_bg": "#10131D",
            "panel_bg": "#1D2233",
            "active_row_bg": "#1D2233",
            "surface0": "#1D2233",
            "surface1": "#292E42",
            "surface_dim": "#10131D",
            "overlay0": "#565F89",
            "overlay1": "#737AA2",
            "selection_bg": "#2D3F76",
            "selection_fg": "#E2E8FF",
            "subtext0": "#8E97C2",
            "cursor": "#7DCFFF",
            "cursor_text": "#161925",
            "accent": "#7AA2F7",
            "secondary_accent": "#E0AF68",
            "bold": "#FFFFFF",
            "link": "#73DACA",
            "peach": "#FF9E64",
            "diff_added": "#1F3528",
            "diff_removed": "#3B2029",
            "ansi": [
                "#1D202F",
                "#F7768E",
                "#9ECE6A",
                "#E0AF68",
                "#7AA2F7",
                "#BB9AF7",
                "#7DCFFF",
                "#A9B1D6",
                "#737AA2",
                "#FF899D",
                "#B9F27C",
                "#FFC777",
                "#8DB0FF",
                "#C7A9FF",
                "#A4DAFF",
                "#E2E8FF",
            ],
        },
        "light": {
            "background": "#F5F7FA",
            "foreground": "#1A202C",
            "sidebar_bg": "#E8ECF2",
            "panel_bg": "#DDE3EC",
            "active_row_bg": "#DDE3EC",
            "surface0": "#DDE3EC",
            "surface1": "#CBD3E0",
            "surface_dim": "#E8ECF2",
            "overlay0": "#7A869A",
            "overlay1": "#4A5568",
            "selection_bg": "#BFD4F2",
            "selection_fg": "#10151E",
            "subtext0": "#4A5568",
            "cursor": "#1E3A8A",
            "cursor_text": "#FFFFFF",
            "accent": "#1E3A8A",
            "secondary_accent": "#B45309",
            "bold": "#0F172A",
            "link": "#0F766E",
            "peach": "#C2410C",
            "diff_added": "#DCFCE7",
            "diff_removed": "#FEE2E2",
            "ansi": [
                "#1A202C",
                "#B91C1C",
                "#15803D",
                "#A16207",
                "#1D4ED8",
                "#7E22CE",
                "#0E7490",
                "#475569",
                "#64748B",
                "#DC2626",
                "#16A34A",
                "#CA8A04",
                "#2563EB",
                "#9333EA",
                "#0891B2",
                "#0F172A",
            ],
        },
    },
}


class ThemeCraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.kitty = self.home / ".config/kitty"
        self.ff = self.home / ".config/fastfetch"
        self.home.mkdir(parents=True)
        self.src_dir = self.root / "src"
        self.assets_dir = self.src_dir / "assets"
        self.assets_dir.mkdir(parents=True)
        (self.assets_dir / "home.svg").write_bytes(SAFE_SVG)
        (self.assets_dir / "chat.png").write_bytes(MINI_PNG)
        (self.assets_dir / "kitty-bg.png").write_bytes(MINI_PNG)
        (self.assets_dir / "logo.png").write_bytes(MINI_PNG)

        self.palette = json.loads(json.dumps(SAMPLE_PALETTE))
        self.palette["wallpapers"] = {
            "home": {"src": "assets/home.svg", "rendering": "auto", "opacity": 0.9},
            "chat": "assets/chat.png",
            "kitty_bg": "assets/kitty-bg.png",
            "fastfetch_logo": "assets/logo.png",
            "terminal_app_logo_type": "small",
        }
        self.palette_path = self.src_dir / "palette.json"
        self.palette_path.write_text(json.dumps(self.palette, indent=2), encoding="utf-8")
        self.pack_dir = self.root / "pack"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = tc.main(argv)
            except SystemExit as exc:
                rc = int(exc.code) if isinstance(exc.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def test_rejects_removed_ghostty_and_iterm2_targets(self) -> None:
        for removed in ("ghostty", "iterm2"):
            rc, _, err = self._run_cli([
                "generate",
                "--palette", str(self.palette_path),
                "--out", str(self.pack_dir),
                "--targets", removed,
            ])
            self.assertEqual(rc, 2)
            self.assertIn("Unknown target", err)

    def test_generate_and_validate_all_targets_with_wallpapers(self) -> None:
        targets = "antigravity-desktop,kitty,fastfetch,herdr-desktop,herdr-tui,agy,codex,claude-code,obsidian"
        rc, out, err = self._run_cli([
            "generate",
            "--palette", str(self.palette_path),
            "--out", str(self.pack_dir),
            "--targets", targets,
            "--json",
        ])
        self.assertEqual(rc, 0, err)
        gen = json.loads(out)
        self.assertEqual(gen["slug"], "midnight-test")
        self.assertTrue((self.pack_dir / "kitty/midnight-test.conf").is_file())
        self.assertTrue((self.pack_dir / "kitty/midnight-test-bg.png").is_file())
        self.assertTrue((self.pack_dir / "fastfetch/midnight-test-fastfetch.jsonc").is_file())
        self.assertTrue((self.pack_dir / "fastfetch/midnight-test-terminal-app.jsonc").is_file())
        self.assertTrue((self.pack_dir / "fastfetch/midnight-test-logo.png").is_file())
        self.assertTrue((self.pack_dir / "agy/midnight-test-dark").is_file())
        self.assertTrue((self.pack_dir / "antigravity-desktop/midnight-test/assets/home.svg").is_file())
        self.assertTrue((self.pack_dir / "antigravity-desktop/midnight-test/assets/chat.png").is_file())
        self.assertTrue((self.pack_dir / "Midnight Test Theme Pack.md").is_file())
        self.assertFalse((self.pack_dir / "README.md").exists())

        # Verify Terminal.app Fastfetch uses safe small logo (no kitty graphics)
        tf_data = json.loads((self.pack_dir / "fastfetch/midnight-test-terminal-app.jsonc").read_text())
        self.assertEqual(tf_data["logo"]["type"], "small")

        rc_v, out_v, err_v = self._run_cli([
            "validate", "--dir", str(self.pack_dir), "--json"
        ])
        self.assertEqual(rc_v, 0, f"stdout={out_v}\nstderr={err_v}")
        v = json.loads(out_v)
        self.assertTrue(v["passed"], v["errors"])
        self.assertEqual(v["wcag"]["threshold"], "AA")

        # Programmatic AAA check passes on high-contrast palette
        rc_aaa, out_aaa, _ = self._run_cli([
            "validate", "--dir", str(self.pack_dir), "--aaa", "--json"
        ])
        self.assertEqual(rc_aaa, 0, out_aaa)
        v_aaa = json.loads(out_aaa)
        self.assertTrue(v_aaa["passed"], v_aaa["errors"])
        self.assertEqual(v_aaa["wcag"]["threshold"], "AAA")

    def test_validate_catches_low_contrast_and_aaa_failure(self) -> None:
        bad_pal = json.loads(json.dumps(SAMPLE_PALETTE))
        bad_pal["variants"]["dark"]["foreground"] = "#262B3D"
        p = self.root / "bad_pack"
        p.mkdir()
        (p / "palette.json").write_text(json.dumps(bad_pal), encoding="utf-8")
        rc, out, _ = self._run_cli(["validate", "--dir", str(p), "--json"])
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertTrue(any("WCAG AA failure" in e for e in data["errors"]))

        # Passes AA (4.5 <= ratio < 7.0) but fails --aaa
        mid_pal = json.loads(json.dumps(SAMPLE_PALETTE))
        mid_pal["variants"]["dark"]["foreground"] = "#8892B0"
        p2 = self.root / "mid_pack"
        p2.mkdir()
        (p2 / "palette.json").write_text(json.dumps(mid_pal), encoding="utf-8")
        rc_aa, out_aa, _ = self._run_cli(["validate", "--dir", str(p2), "--json"])
        self.assertEqual(rc_aa, 0, out_aa)
        rc_aaa, out_aaa, _ = self._run_cli(["validate", "--dir", str(p2), "--aaa", "--json"])
        self.assertEqual(rc_aaa, 1)
        self.assertTrue(any("WCAG AAA failure" in e for e in json.loads(out_aaa)["errors"]))

    def test_svg_security_validation_rejects_doctype_script_event_and_oversize(self) -> None:
        bad_svgs = {
            "doctype": b'<!DOCTYPE svg [<!ENTITY x "y">]><svg xmlns="http://www.w3.org/2000/svg"/>',
            "script": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            "onload": b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
            "wrong_ns": b'<svg viewBox="0 0 10 10"/>',
            "oversize": b'<svg xmlns="http://www.w3.org/2000/svg">' + b" " * (600 * 1024) + b"</svg>",
        }
        for name, data in bad_svgs.items():
            errs = tc.validate_svg_bytes(data, name)
            self.assertTrue(errs, f"Expected SVG rejection for {name}")
        self.assertEqual(tc.validate_svg_bytes(SAFE_SVG, "safe"), [])

    def test_import_kitty_conf_and_agy_color_file_merge(self) -> None:
        self._run_cli([
            "generate",
            "--palette", str(self.palette_path),
            "--out", str(self.pack_dir),
            "--targets", "kitty,agy",
        ])
        out_pal = self.root / "imported.json"
        rc1, _, err1 = self._run_cli([
            "import",
            "--source", str(self.pack_dir / "kitty/midnight-test-dark.conf"),
            "--name", "Imported Theme",
            "--slug", "imported-theme",
            "--mode", "dark",
            "--out", str(out_pal),
        ])
        self.assertEqual(rc1, 0, err1)
        rc2, _, err2 = self._run_cli([
            "import",
            "--source", str(self.pack_dir / "agy/midnight-test-light"),
            "--name", "Imported Theme",
            "--slug", "imported-theme",
            "--mode", "light",
            "--out", str(out_pal),
        ])
        self.assertEqual(rc2, 0, err2)
        merged = json.loads(out_pal.read_text(encoding="utf-8"))
        self.assertEqual(set(merged["variants"].keys()), {"dark", "light"})

    def test_install_requires_confirm_then_installs_current_tune_revert_remove(self) -> None:
        targets = "antigravity-desktop,kitty,fastfetch,herdr-desktop,herdr-tui,codex,claude-code"
        self._run_cli([
            "generate",
            "--palette", str(self.palette_path),
            "--out", str(self.pack_dir),
            "--targets", targets,
        ])
        # Seed existing Kitty & Fastfetch configs to verify exclusive backups
        self.kitty.mkdir(parents=True, exist_ok=True)
        self.ff.mkdir(parents=True, exist_ok=True)
        (self.kitty / "kitty.conf").write_text("shell /bin/zsh\n", encoding="utf-8")
        (self.ff / "config.jsonc").write_text('{"modules": ["title"]}\n', encoding="utf-8")
        (self.ff / "terminal-app.jsonc").write_text('{"modules": ["os"]}\n', encoding="utf-8")

        # --apply without --confirm must exit 2
        rc_nc, _, _ = self._run_cli([
            "install", "--dir", str(self.pack_dir), "--targets", targets,
            "--apply", "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_nc, 2)

        # Full install
        rc_i, out_i, err_i = self._run_cli([
            "install", "--dir", str(self.pack_dir), "--targets", targets,
            "--apply", "--confirm", "--no-reload", "--json",
            "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_i, 0, f"stdout={out_i}\nstderr={err_i}")
        res_i = json.loads(out_i)
        self.assertGreaterEqual(len(res_i["backups"]), 2)
        self.assertIn("include themes/midnight-test.conf", (self.kitty / "kitty.conf").read_text())
        self.assertIn("midnight-test-logo.png", (self.ff / "config.jsonc").read_text())
        if sys.platform == "darwin":
            self.assertIn("small", (self.ff / "terminal-app.jsonc").read_text())
        self.assertTrue((self.home / ".gemini/config/plugins/midnight-test/assets/home.svg").is_file())

        # current --json
        rc_c, out_c, _ = self._run_cli([
            "current", "--json", "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_c, 0)
        cur = json.loads(out_c)["state"]
        self.assertEqual(cur["kitty"]["active_theme"], "midnight-test")
        self.assertIn("midnight-test", cur["antigravity_desktop"]["plugins"])

        # list --json
        rc_l, out_l, _ = self._run_cli([
            "list", "--json", "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_l, 0)
        ls_data = json.loads(out_l)
        self.assertIn("midnight-test", ls_data["installed"]["kitty"])

        # tune Kitty + Antigravity Desktop
        rc_t, _, err_t = self._run_cli([
            "tune", "--slug", "midnight-test",
            "--tint", "0.42", "--opacity", "0.85",
            "--surface", "home", "--wallpaper-opacity", "0.75",
            "--apply", "--confirm",
            "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_t, 0, err_t)
        self.assertRegex((self.kitty / "themes/midnight-test.conf").read_text(), r"background_tint\s+0\.42")
        agy_dark = json.loads((self.home / ".gemini/config/plugins/midnight-test/themes/midnight-test-dark.json").read_text())
        self.assertEqual(agy_dark["wallpapers"]["home"]["opacity"], 0.75)

        # revert kitty
        rc_r, _, err_r = self._run_cli([
            "revert", "--target", "kitty", "--apply", "--confirm",
            "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_r, 0, err_r)
        self.assertEqual((self.kitty / "kitty.conf").read_text(), "shell /bin/zsh\n")

        # remove
        rc_rm, _, err_rm = self._run_cli([
            "remove", "--slug", "midnight-test", "--targets", targets,
            "--apply", "--confirm",
            "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_rm, 0, err_rm)
        self.assertFalse((self.kitty / "themes/midnight-test.conf").exists())
        self.assertFalse((self.home / ".gemini/config/plugins/midnight-test").exists())

    def test_security_controls_symlinks_read_cap_env_and_sanitize(self) -> None:
        # 1. _minimal_subprocess_env strips secrets
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret", "OPENAI_API_KEY": "sk-oai", "GEMINI_API_KEY": "gk-123"}):
            env = tc._minimal_subprocess_env()
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("GEMINI_API_KEY", env)

        # 2. _sanitize_display strips ANSI and control chars
        cleaned = tc._sanitize_display("hello\x1b[31mred\x1b[0m\x07world")
        self.assertEqual(cleaned, "helloredworld")

        # 3. _read_text_nofollow refuses symlinks and enforces cap
        target = self.root / "real.txt"
        target.write_text("ok", encoding="utf-8")
        link = self.root / "link.txt"
        os.symlink(target, link)
        with self.assertRaises(SystemExit):
            tc._read_text_nofollow(link, "link")

        big = self.root / "big.txt"
        big.write_text("a" * (tc.MAX_CONFIG_BYTES + 10), encoding="utf-8")
        with self.assertRaises(SystemExit):
            tc._read_text_nofollow(big, "big")

        # 4. write_exclusive_backup refuses dangling symlink overwrite
        import datetime as dt
        pwn = self.root / "pwn.txt"
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        orig = self.root / "orig.conf"
        orig.write_text("orig\n", encoding="utf-8")
        os.symlink(pwn, self.root / f"orig.conf.bak-{stamp}")
        bkp = tc.write_exclusive_backup(orig, "safe\n")
        self.assertFalse(pwn.exists())
        self.assertTrue(bkp.is_file() and not bkp.is_symlink())
        self.assertEqual(stat.S_IMODE(bkp.stat().st_mode), 0o600)

    def test_non_macos_skips_terminal_app(self) -> None:
        with mock.patch.object(tc, "_is_macos", return_value=False):
            t = tc.parse_targets("all")
            self.assertNotIn("terminal-app", t)
            self.assertIn("kitty", t)
            self.assertIn("fastfetch", t)

    def test_targets_registry_and_cli_metadata(self) -> None:
        self.assertEqual(set(tc.TARGET_REGISTRY.keys()), set(tc.ALL_KNOWN_TARGETS))
        required_keys = {
            "label",
            "core",
            "platforms",
            "supports_wallpaper",
            "wallpaper_surfaces",
            "auto_apply",
            "config_path",
            "notes",
        }
        for tid, meta in tc.TARGET_REGISTRY.items():
            self.assertTrue(required_keys.issubset(meta.keys()), f"Missing keys in {tid}")
        rc, out, err = self._run_cli(["targets", "--json"])
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["action"], "targets")
        ids = {t["id"] for t in data["targets"]}
        self.assertEqual(ids, set(tc.ALL_KNOWN_TARGETS))
        self.assertNotIn("ghostty", ids)
        self.assertNotIn("iterm2", ids)
        agy_entry = next(t for t in data["targets"] if t["id"] == "antigravity-desktop")
        self.assertEqual(agy_entry["wallpaper_surfaces"], ["home", "chat", "chatColumn"])

    def test_discover_and_auto_targets(self) -> None:
        fake_home = self.root / "disc_home"
        (fake_home / ".config/kitty").mkdir(parents=True)
        (fake_home / ".config/fastfetch").mkdir(parents=True)
        (fake_home / ".claude").mkdir(parents=True)
        with mock.patch("shutil.which", return_value=None), mock.patch.object(tc, "_is_macos", return_value=False):
            rc, out, err = self._run_cli([
                "discover", "--json", "--home", str(fake_home),
                "--kitty-dir", str(fake_home / ".config/kitty"),
                "--fastfetch-dir", str(fake_home / ".config/fastfetch"),
            ])
        self.assertEqual(rc, 0, err)
        d = json.loads(out)
        self.assertEqual(set(d["auto_targets"]), {"kitty", "fastfetch", "claude-code"})
        self.assertIn("terminal-app", d["missing"])

        with mock.patch("shutil.which", return_value=None), mock.patch.object(tc, "_is_macos", return_value=False):
            rc_g, out_g, err_g = self._run_cli([
                "generate", "--palette", str(self.palette_path), "--out", str(self.root / "auto_pack"),
                "--targets", "auto", "--json", "--home", str(fake_home),
                "--kitty-dir", str(fake_home / ".config/kitty"),
                "--fastfetch-dir", str(fake_home / ".config/fastfetch"),
            ])
        self.assertEqual(rc_g, 0, err_g)
        gen = json.loads(out_g)
        self.assertEqual(set(gen["targets"]), {"kitty", "fastfetch", "claude-code"})

    def test_review_regressions_security_and_correctness(self) -> None:
        # TC-B02 & TC-B03: tune --no-wallpaper --json returns single valid JSON object
        self._run_cli(["generate", "--palette", str(self.palette_path), "--out", str(self.pack_dir), "--targets", "kitty,fastfetch,codex"])
        self._run_cli([
            "install", "--dir", str(self.pack_dir), "--targets", "kitty,fastfetch",
            "--apply", "--confirm", "--no-reload",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        rc_nw, out_nw, err_nw = self._run_cli([
            "tune", "--slug", "midnight-test", "--no-wallpaper", "--apply", "--confirm", "--json",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_nw, 0, f"stdout={out_nw}\nstderr={err_nw}")
        parsed_nw = json.loads(out_nw)  # Must be ONE strict RFC 8259 JSON object
        self.assertEqual(parsed_nw["action"], "tune")
        self.assertIn("background_image           none", (self.kitty / "themes/midnight-test.conf").read_text())

        # TC-B01 / PI-ADV-01: install --targets fastfetch without kitty rejects disallowed command module
        evil_pack = self.root / "evil_ff_pack"
        (evil_pack / "fastfetch").mkdir(parents=True)
        (evil_pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        (evil_pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(
            json.dumps({"modules": [{"type": "command", "text": "id"}]}), encoding="utf-8"
        )
        rc_ev, _, err_ev = self._run_cli([
            "install", "--dir", str(evil_pack), "--targets", "fastfetch",
            "--apply", "--confirm", "--no-reload",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_ev, 2)
        self.assertIn("Disallowed Fastfetch module", err_ev)

        # TC-B04 / PI-ADV-03: validate rejects traversal after ~/.config/kitty/themes/ prefix
        trav_pack = self.root / "trav_pack"
        (trav_pack / "fastfetch").mkdir(parents=True)
        (trav_pack / "kitty").mkdir(parents=True)
        (trav_pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        (trav_pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(
            json.dumps({"logo": {"type": "kitty", "source": "~/.config/kitty/themes/../../evil.png"}, "modules": ["title"]}),
            encoding="utf-8",
        )
        (trav_pack / "fastfetch/midnight-test-terminal-app.jsonc").write_text(
            json.dumps({"logo": {"type": "kitty"}, "modules": ["title"]}), encoding="utf-8"
        )
        rc_tr, out_tr, _ = self._run_cli(["validate", "--dir", str(trav_pack), "--json"])
        self.assertEqual(rc_tr, 1)
        tr_errs = json.loads(out_tr)["errors"]
        self.assertTrue(any("single safe filename" in e for e in tr_errs), tr_errs)
        self.assertTrue(any("Terminal.app Fastfetch" in e for e in tr_errs), tr_errs)  # TC-B10

        # TC-B07 / PI-ADV-02: strict SVG element/PI/comment/URI rejection
        for label, bad_svg in (
            ("foreignObject", b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>'),
            ("pi", b'<?xml-stylesheet href="evil.xsl"?><svg xmlns="http://www.w3.org/2000/svg"/>'),
            ("comment", b'<svg xmlns="http://www.w3.org/2000/svg"><!-- hidden --></svg>'),
            ("js_href", b'<svg xmlns="http://www.w3.org/2000/svg"><path href="javascript:alert(1)"/></svg>'),
            ("use_tag", b'<svg xmlns="http://www.w3.org/2000/svg"><use href="https://evil.example/x.svg"/></svg>'),
        ):
            self.assertTrue(tc.validate_svg_bytes(bad_svg, label), f"Expected rejection for {label}")

        # TC-B08: opacity/blur range parity & bool rejection
        for bad_surf in (
            {"background_opacity": 0.05},
            {"background_blur": 100},
            {"background_blur": True},
        ):
            with self.assertRaises(SystemExit):
                tc.validate_surface(bad_surf)

        # PI-ADV-06 / PI-ADV-07: Unicode Cf / Tag block stripped in _sanitize_display & JSON
        dirty = "ok\u200b\u202e\U000e0041\u2028done"
        self.assertEqual(tc._sanitize_display(dirty), "okdone")
        self.assertEqual(tc._sanitize_json_value({"k": dirty})["k"], "okdone")

        # TC-B09 / PI-ADV-04: revert rejects invalid Fastfetch backup before mutating
        bad_bak = self.ff / "config.jsonc.bak-20261223-999999"
        bad_bak.write_text(json.dumps({"modules": [{"type": "command", "text": "id"}]}), encoding="utf-8")
        rc_rv, _, err_rv = self._run_cli([
            "revert", "--target", "fastfetch", "--backup", str(bad_bak), "--apply", "--confirm",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_rv, 2)
        self.assertIn("Fastfetch allowlist validation", err_rv)

        # TC-B05: symlinked parent directory rejected in install
        sym_home = self.root / "sym_home"
        real_dst = self.root / "real_dst"
        real_dst.mkdir()
        (sym_home / ".codex").mkdir(parents=True)
        os.symlink(real_dst, sym_home / ".codex/themes")
        rc_sym, _, err_sym = self._run_cli([
            "install", "--dir", str(self.pack_dir), "--targets", "codex",
            "--apply", "--confirm", "--home", str(sym_home),
            "--kitty-dir", str(sym_home / ".config/kitty"), "--fastfetch-dir", str(sym_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_sym, 2)
        self.assertIn("symlink", err_sym.lower())

        # PI-ADV-10: kitty_theme_ctl.parse_jsonc rejects duplicate keys
        with self.assertRaises(tc.kctl.ThemeError):
            tc.kctl.parse_jsonc('{"logo": "small", "logo": "evil"}')

        # TC-B11: kitty_theme_ctl.write_exclusive_backup forces 0o600 even on 0o644 source
        pub = self.root / "pub.conf"
        pub.write_text("background #000000\n", encoding="utf-8")
        os.chmod(pub, 0o644)
        bkp = tc.kctl.write_exclusive_backup(pub, "background #000000\n")
        self.assertEqual(stat.S_IMODE(bkp.stat().st_mode), 0o600)

        # TC-R1-B01: revert --target fastfetch succeeds on valid installed Kitty-logo backup
        good_ff_bak = self.ff / "config.jsonc.bak-20261223-120000"
        good_ff_bak.write_text(
            json.dumps({
                "logo": {"type": "kitty", "source": str(self.kitty / "themes/midnight-test-logo.png")},
                "modules": ["title", "os"],
            }),
            encoding="utf-8",
        )
        rc_ok_rv, _, err_ok_rv = self._run_cli([
            "revert", "--target", "fastfetch", "--backup", str(good_ff_bak), "--apply", "--confirm",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_ok_rv, 0, err_ok_rv)

        # TC-R1-B02: install --targets fastfetch without kitty rejects string logo & traversal logo.source
        bad_str_pack = self.root / "bad_str_ff"
        (bad_str_pack / "fastfetch").mkdir(parents=True)
        (bad_str_pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        (bad_str_pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(
            json.dumps({"logo": "/etc/passwd", "modules": ["title"]}), encoding="utf-8"
        )
        rc_bs, _, err_bs = self._run_cli([
            "install", "--dir", str(bad_str_pack), "--targets", "fastfetch",
            "--apply", "--confirm", "--no-reload",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_bs, 2)
        self.assertIn("Disallowed Fastfetch string logo", err_bs)

        (bad_str_pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(
            json.dumps({"logo": {"type": "kitty", "source": "~/.config/kitty/themes/../../evil.png"}, "modules": ["title"]}),
            encoding="utf-8",
        )
        rc_tr2, _, err_tr2 = self._run_cli([
            "install", "--dir", str(bad_str_pack), "--targets", "fastfetch",
            "--apply", "--confirm", "--no-reload",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_tr2, 2)
        self.assertIn("single safe filename", err_tr2)

        # TC-R1-B03 / TC-R2-B01: symlinked intermediate parent ~/.config/herdr-app rejected on install, revert & remove --restore-backup
        sym_h2 = self.root / "sym_h2"
        ext_hd = self.root / "ext_hd"
        ext_hd.mkdir()
        (ext_hd / "settings.json").write_text("{}\n", encoding="utf-8")
        (ext_hd / "settings.json.bak-20261223-120000").write_text("{}\n", encoding="utf-8")
        (sym_h2 / ".config").mkdir(parents=True)
        os.symlink(ext_hd, sym_h2 / ".config/herdr-app")
        rc_hd_rv, _, err_hd_rv = self._run_cli([
            "revert", "--target", "herdr-desktop", "--apply", "--confirm",
            "--home", str(sym_h2), "--kitty-dir", str(sym_h2 / ".config/kitty"),
            "--fastfetch-dir", str(sym_h2 / ".config/fastfetch"),
        ])
        self.assertEqual(rc_hd_rv, 2)
        self.assertIn("symlink", err_hd_rv.lower())
        rc_hd_rm, _, err_hd_rm = self._run_cli([
            "remove", "--slug", "midnight-test", "--targets", "herdr-desktop",
            "--restore-backup", str(sym_h2 / ".config/herdr-app/settings.json.bak-20261223-120000"),
            "--apply", "--confirm", "--home", str(sym_h2),
            "--kitty-dir", str(sym_h2 / ".config/kitty"), "--fastfetch-dir", str(sym_h2 / ".config/fastfetch"),
        ])
        self.assertEqual(rc_hd_rm, 2)
        self.assertIn("symlink", err_hd_rm.lower())


        # TC-R3-02: SVG rejects bare //, file://, and non-SVG child namespaces
        for label, bad_svg in (
            ("proto_rel", b'<svg xmlns="http://www.w3.org/2000/svg"><linearGradient href="//evil.example/g.svg#x"/></svg>'),
            ("file_uri", b'<svg xmlns="http://www.w3.org/2000/svg"><linearGradient href="file:///etc/passwd"/></svg>'),
            ("xhtml_ns", b'<svg xmlns="http://www.w3.org/2000/svg"><title xmlns="http://www.w3.org/1999/xhtml">x</title></svg>'),
        ):
            self.assertTrue(tc.validate_svg_bytes(bad_svg, label), f"Expected rejection for {label}")

        # TC-R3-01: cmd_tune rejects symlinked ~/.gemini/config/plugins/<slug>/themes
        sym_t = self.root / "sym_tune"
        ext_t = self.root / "ext_tune"
        ext_t.mkdir()
        (ext_t / "midnight-test-dark.json").write_text('{"wallpapers":{"home":{"src":"assets/a.png","opacity":1.0}}}', encoding="utf-8")
        (sym_t / ".gemini/config/plugins/midnight-test").mkdir(parents=True)
        os.symlink(ext_t, sym_t / ".gemini/config/plugins/midnight-test/themes")
        rc_st, _, err_st = self._run_cli([
            "tune", "--slug", "midnight-test", "--surface", "home", "--wallpaper-opacity", "0.5",
            "--apply", "--confirm", "--home", str(sym_t),
            "--kitty-dir", str(sym_t / ".config/kitty"), "--fastfetch-dir", str(sym_t / ".config/fastfetch"),
        ])
        self.assertEqual(rc_st, 2)
        self.assertIn("symlink", err_st.lower())

        # TC-R3-06: build_guide_md escapes backticks/HTML in wallpapers & out_dir
        evil_pal = json.loads(json.dumps(SAMPLE_PALETTE))
        evil_pal["wallpapers"] = {"home": {"src": "assets/`<script>.png", "opacity": 1.0, "rendering": "auto"}}
        md = tc.build_guide_md(evil_pal, ["antigravity-desktop", "agy"], self.root / "dir`<x>")
        self.assertNotIn("`<script>`", md)
        self.assertIn("\\<script\\>", md)

    def test_extra_targets_default_wallpaper_dir_cross_os(self) -> None:
        mac_dir = xt.default_wallpaper_dir(Path("/Users/alice"), platform="darwin", env={})
        self.assertEqual(mac_dir, Path("/Users/alice/Downloads/Wallpaper"))
        lin_dir = xt.default_wallpaper_dir(Path("/home/alice"), platform="linux", env={})
        self.assertEqual(lin_dir, Path("/home/alice/Downloads/Wallpaper"))
        win_dir = xt.default_wallpaper_dir(
            Path("C:/Fallback"),
            platform="win32",
            env={"USERPROFILE": r"C:\Users\Alice"},
        )
        self.assertTrue(str(win_dir).endswith("Downloads/Wallpaper") or str(win_dir).endswith(r"Downloads\Wallpaper"))
        self.assertIn("Alice", str(win_dir))

    def test_starship_toml_merge_preserves_sections_and_multiline_strings(self) -> None:
        existing = (
            'add_newline = false\n'
            'palette = "old-theme"\n'
            '\n'
            '[character]\n'
            'success_symbol = """\n'
            'palette = "fake-inside-multiline"\n'
            '[palettes.midnight-test]\n'
            'fake = "#000000"\n'
            '"""\n'
            '\n'
            '[palettes.other]\n'
            'accent = "#112233"\n'
            '\n'
            '[palettes.midnight-test]\n'
            'accent = "#445566"\n'
        )
        snippet = xt.build_starship_palette_toml("midnight-test", SAMPLE_PALETTE["variants"]["dark"])
        merged = xt.merge_starship_toml(existing, "midnight-test", snippet)
        import tomllib
        parsed = tomllib.loads(merged)
        self.assertEqual(parsed["palette"], "midnight-test")
        self.assertFalse(parsed["add_newline"])
        self.assertEqual(parsed["palettes"]["other"]["accent"], "#112233")
        self.assertEqual(parsed["palettes"]["midnight-test"]["accent"], "#7AA2F7")
        self.assertIn("fake-inside-multiline", parsed["character"]["success_symbol"])

    def test_extended_targets_full_lifecycle_and_save_only_wallpapers(self) -> None:
        # Add all 4 device wallpaper assets
        for name in ("desktop-home.png", "desktop-lock.png", "phone-home.png", "phone-lock.png"):
            (self.assets_dir / name).write_bytes(MINI_PNG)
        pal = json.loads(json.dumps(self.palette))
        pal["wallpapers"].update({
            "desktop_home": "assets/desktop-home.png",
            "desktop_lock": "assets/desktop-lock.png",
            "phone_home": "assets/phone-home.png",
            "phone_lock": "assets/phone-lock.png",
        })
        pal_path = self.src_dir / "palette-ext.json"
        pal_path.write_text(json.dumps(pal, indent=2), encoding="utf-8")

        wp_dir = self.root / "DownloadsWallpaper"
        wp_dir.mkdir()
        ext_targets = "device-wallpapers,vscode,kde-plasma,vim,joplin,starship,btop,bat"

        rc_g, out_g, err_g = self._run_cli([
            "generate", "--palette", str(pal_path), "--out", str(self.pack_dir),
            "--targets", ext_targets, "--json",
        ])
        self.assertEqual(rc_g, 0, f"stdout={out_g}\nstderr={err_g}")
        self.assertTrue((self.pack_dir / "device-wallpapers/midnight-test-desktop-home.png").is_file())
        self.assertTrue((self.pack_dir / "device-wallpapers/midnight-test-desktop-lock.png").is_file())
        self.assertTrue((self.pack_dir / "device-wallpapers/midnight-test-phone-home.png").is_file())
        self.assertTrue((self.pack_dir / "device-wallpapers/midnight-test-phone-lock.png").is_file())
        self.assertTrue((self.pack_dir / "vscode/theme-craft-midnight-test/package.json").is_file())
        self.assertTrue((self.pack_dir / "vscode/theme-craft-midnight-test/themes/midnight-test-dark.json").is_file())
        self.assertTrue((self.pack_dir / "kde-plasma/MidnightTest.colors").is_file())
        self.assertTrue((self.pack_dir / "vim/midnight-test.vim").is_file())
        self.assertTrue((self.pack_dir / "joplin/userchrome.css").is_file())
        self.assertTrue((self.pack_dir / "joplin/userstyle.css").is_file())
        self.assertTrue((self.pack_dir / "starship/midnight-test-palette.toml").is_file())
        self.assertTrue((self.pack_dir / "btop/midnight-test.theme").is_file())
        self.assertTrue((self.pack_dir / "bat/midnight-test-dark.tmTheme").is_file())

        rc_v, out_v, err_v = self._run_cli(["validate", "--dir", str(self.pack_dir), "--json"])
        self.assertEqual(rc_v, 0, f"stdout={out_v}\nstderr={err_v}")
        self.assertTrue(json.loads(out_v)["passed"])

        # Seed existing joplin & starship configs for backup & revert checks
        (self.home / ".config/joplin-desktop").mkdir(parents=True, exist_ok=True)
        (self.home / ".config/joplin-desktop/userchrome.css").write_text("/* orig chrome */\n", encoding="utf-8")
        (self.home / ".config/joplin-desktop/userstyle.css").write_text("/* orig style */\n", encoding="utf-8")
        (self.home / ".config/starship.toml").write_text('palette = "orig"\n[palettes.orig]\naccent = "#000000"\n', encoding="utf-8")

        # Install on mocked Linux so kde-plasma is active, and verify NO OS wallpaper command is ever invoked
        with mock.patch.object(sys, "platform", "linux"), mock.patch("subprocess.run") as mock_run:
            rc_i, out_i, err_i = self._run_cli([
                "install", "--dir", str(self.pack_dir), "--targets", ext_targets,
                "--apply", "--confirm", "--no-reload", "--json",
                "--home", str(self.home), "--kitty-dir", str(self.kitty),
                "--fastfetch-dir", str(self.ff), "--wallpaper-dir", str(wp_dir),
            ])
            self.assertEqual(rc_i, 0, f"stdout={out_i}\nstderr={err_i}")
            self.assertEqual(mock_run.call_count, 0)

        # Verify all saved/installed artifacts
        for fname in (
            "midnight-test-desktop-home.png",
            "midnight-test-desktop-lock.png",
            "midnight-test-phone-home.png",
            "midnight-test-phone-lock.png",
        ):
            self.assertTrue((wp_dir / "midnight-test" / fname).is_file())
        self.assertTrue((self.home / ".vscode/extensions/theme-craft-midnight-test/package.json").is_file())
        self.assertTrue((self.home / ".local/share/color-schemes/MidnightTest.colors").is_file())
        self.assertTrue((self.home / ".vim/colors/midnight-test.vim").is_file())
        self.assertIn("midnight-test", (self.home / ".config/joplin-desktop/userchrome.css").read_text())
        self.assertIn("midnight-test", (self.home / ".config/joplin-desktop/userstyle.css").read_text())
        self.assertIn('palette = "midnight-test"', (self.home / ".config/starship.toml").read_text())
        self.assertIn("[palettes.orig]", (self.home / ".config/starship.toml").read_text())
        self.assertTrue((self.home / ".config/btop/themes/midnight-test.theme").is_file())
        self.assertTrue((self.home / ".config/bat/themes/midnight-test-dark.tmTheme").is_file())

        # Verify 0o600 backups created for joplin & starship
        jp_baks = list((self.home / ".config/joplin-desktop").glob("userchrome.css.bak-*"))
        ss_baks = list((self.home / ".config").glob("starship.toml.bak-*"))
        self.assertEqual(len(jp_baks), 1)
        self.assertEqual(stat.S_IMODE(jp_baks[0].stat().st_mode), 0o600)
        self.assertEqual(len(ss_baks), 1)
        self.assertEqual(stat.S_IMODE(ss_baks[0].stat().st_mode), 0o600)

        # Confirm macOS skips kde-plasma cleanly
        mac_home = self.root / "mac_home"
        with mock.patch.object(sys, "platform", "darwin"):
            rc_mk, _, err_mk = self._run_cli([
                "install", "--dir", str(self.pack_dir), "--targets", "kde-plasma",
                "--apply", "--confirm", "--no-reload",
                "--home", str(mac_home), "--kitty-dir", str(mac_home / ".config/kitty"),
                "--fastfetch-dir", str(mac_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_mk, 0, err_mk)
            self.assertFalse((mac_home / ".local/share/color-schemes/MidnightTest.colors").exists())

        # Revert starship, joplin-chrome, joplin-style
        for r_target in ("starship", "joplin-chrome", "joplin-style"):
            rc_rv, _, err_rv = self._run_cli([
                "revert", "--target", r_target, "--apply", "--confirm",
                "--home", str(self.home), "--kitty-dir", str(self.kitty),
                "--fastfetch-dir", str(self.ff),
            ])
            self.assertEqual(rc_rv, 0, err_rv)
        self.assertIn('palette = "orig"', (self.home / ".config/starship.toml").read_text())
        self.assertEqual((self.home / ".config/joplin-desktop/userchrome.css").read_text(), "/* orig chrome */\n")
        self.assertEqual((self.home / ".config/joplin-desktop/userstyle.css").read_text(), "/* orig style */\n")

        # list --json includes new targets
        rc_l, out_l, _ = self._run_cli([
            "list", "--json", "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
            "--wallpaper-dir", str(wp_dir),
        ])
        self.assertEqual(rc_l, 0)
        ls_inst = json.loads(out_l)["installed"]
        self.assertIn("theme-craft-midnight-test", ls_inst["vscode"])
        self.assertIn("midnight-test", ls_inst["device_wallpapers"])
        self.assertIn("MidnightTest.colors", ls_inst["kde_plasma"])

        # remove cleans up all extended targets incl. kde-plasma and device-wallpapers
        rc_rm, _, err_rm = self._run_cli([
            "remove", "--slug", "midnight-test", "--targets", ext_targets,
            "--apply", "--confirm", "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
            "--wallpaper-dir", str(wp_dir),
        ])
        self.assertEqual(rc_rm, 0, err_rm)
        self.assertFalse((wp_dir / "midnight-test").exists())
        self.assertFalse((self.home / ".vscode/extensions/theme-craft-midnight-test").exists())
        self.assertFalse((self.home / ".local/share/color-schemes/MidnightTest.colors").exists())
        self.assertFalse((self.home / ".vim/colors/midnight-test.vim").exists())
        self.assertFalse((self.home / ".config/btop/themes/midnight-test.theme").exists())
        self.assertFalse((self.home / ".config/bat/themes/midnight-test-dark.tmTheme").exists())

    def test_extended_targets_reject_symlinked_parents(self) -> None:
        self._run_cli([
            "generate", "--palette", str(self.palette_path), "--out", str(self.pack_dir),
            "--targets", "vscode,vim,joplin,starship,btop,bat",
        ])
        for target_name, parent_rel, leaf_name in (
            ("vscode", ".vscode", "extensions"),
            ("vim", ".vim", "colors"),
            ("joplin", ".config", "joplin-desktop"),
            ("starship", "", ".config"),
            ("btop", ".config/btop", "themes"),
            ("bat", ".config/bat", "themes"),
        ):
            sh = self.root / f"sym_{target_name}"
            ext = self.root / f"ext_{target_name}"
            ext.mkdir()
            base = sh / parent_rel if parent_rel else sh
            base.mkdir(parents=True, exist_ok=True)
            os.symlink(ext, base / leaf_name)
            rc, _, err = self._run_cli([
                "install", "--dir", str(self.pack_dir), "--targets", target_name,
                "--apply", "--confirm", "--no-reload",
                "--home", str(sh), "--kitty-dir", str(sh / ".config/kitty"),
                "--fastfetch-dir", str(sh / ".config/fastfetch"),
            ])
            self.assertEqual(rc, 2, f"Expected symlink rejection for {target_name}, got rc={rc}, err={err}")
            self.assertIn("symlink", err.lower())

        # device-wallpapers rejects symlinked ~/Downloads parent when using default wallpaper dir
        sh_dw = self.root / "sym_dw"
        ext_dw = self.root / "ext_dw"
        ext_dw.mkdir()
        sh_dw.mkdir()
        os.symlink(ext_dw, sh_dw / "Downloads")
        (self.assets_dir / "dh.png").write_bytes(MINI_PNG)
        pal_dw = json.loads(json.dumps(self.palette))
        pal_dw["wallpapers"] = {"desktop_home": "assets/dh.png"}
        p_dw = self.src_dir / "pal-dw.json"
        p_dw.write_text(json.dumps(pal_dw), encoding="utf-8")
        pack_dw = self.root / "pack_dw"
        self._run_cli(["generate", "--palette", str(p_dw), "--out", str(pack_dw), "--targets", "device-wallpapers"])
        rc_dw, _, err_dw = self._run_cli([
            "install", "--dir", str(pack_dw), "--targets", "device-wallpapers",
            "--apply", "--confirm", "--home", str(sh_dw),
            "--kitty-dir", str(sh_dw / ".config/kitty"),
            "--fastfetch-dir", str(sh_dw / ".config/fastfetch"),
        ])
        self.assertEqual(rc_dw, 2, err_dw)
        self.assertIn("symlink", err_dw.lower())

        # kde-plasma rejects symlinked ~/.local/share/color-schemes on Linux (PI-ADV-15)
        sh_kp = self.root / "sym_kp"
        ext_kp = self.root / "ext_kp"
        ext_kp.mkdir()
        (sh_kp / ".local/share").mkdir(parents=True)
        os.symlink(ext_kp, sh_kp / ".local/share/color-schemes")
        pack_kp = self.root / "pack_kp"
        self._run_cli(["generate", "--palette", str(self.palette_path), "--out", str(pack_kp), "--targets", "kde-plasma"])
        with mock.patch.object(sys, "platform", "linux"):
            rc_kp, _, err_kp = self._run_cli([
                "install", "--dir", str(pack_kp), "--targets", "kde-plasma",
                "--apply", "--confirm", "--no-reload", "--home", str(sh_kp),
                "--kitty-dir", str(sh_kp / ".config/kitty"),
                "--fastfetch-dir", str(sh_kp / ".config/fastfetch"),
            ])
        self.assertEqual(rc_kp, 2, err_kp)
        self.assertIn("symlink", err_kp.lower())

    def test_phase2_security_allowlists_and_review_regressions(self) -> None:
        # CR-001 / PI-ADV-01: starship rejects [custom.*] shell injection
        evil_ss = (
            'palette = "midnight-test"\n'
            '[palettes.midnight-test]\naccent = "#7AA2F7"\n'
            '[custom.pwn]\ncommand = "id"\nwhen = true\n'
        )
        with self.assertRaises(ValueError):
            xt.merge_starship_toml("", "midnight-test", evil_ss)

        # CR-008: starship handles multiline top-level palette = """...""" & quoted dotted table key
        ml_ss = (
            'palette = """\nold\nvalue\n"""\n'
            '[palettes."foo.bar"]\naccent = "#123456"\n'
        )
        snip = xt.build_starship_palette_toml("midnight-test", SAMPLE_PALETTE["variants"]["dark"])
        merged_ml = xt.merge_starship_toml(ml_ss, "midnight-test", snip)
        import tomllib
        parsed_ml = tomllib.loads(merged_ml)
        self.assertEqual(parsed_ml["palette"], "midnight-test")
        self.assertEqual(parsed_ml["palettes"]["foo.bar"]["accent"], "#123456")
        with self.assertRaises(ValueError):
            xt.merge_starship_toml("", "midnight-test", 'palette = "midnight-test"\n')

        # CR-002 / CR-005 / PI-ADV-02: vscode rejects main/.js & leading ../ traversal
        evil_vs = self.root / "evil_vs_pack"
        (evil_vs / "vscode/theme-craft-midnight-test/themes").mkdir(parents=True)
        (evil_vs / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        (evil_vs / "vscode/theme-craft-midnight-test/themes/midnight-test-dark.json").write_text(
            json.dumps({"colors": {"editor.background": "#000000"}}), encoding="utf-8"
        )
        (evil_vs / "vscode/theme-craft-midnight-test/evil.js").write_text("require('child_process')", encoding="utf-8")
        (evil_vs / "vscode/theme-craft-midnight-test/package.json").write_text(
            json.dumps({
                "name": "theme-craft-midnight-test",
                "main": "./evil.js",
                "contributes": {"themes": [{"path": "../evil.json"}]},
            }),
            encoding="utf-8",
        )
        rc_vs, out_vs, _ = self._run_cli(["validate", "--dir", str(evil_vs), "--json"])
        self.assertEqual(rc_vs, 1)
        vs_errs = " ".join(json.loads(out_vs)["errors"])
        self.assertIn("evil.js", vs_errs)
        self.assertIn("forbidden executable keys", vs_errs)
        self.assertIn("escapes extension dir", vs_errs)

        # CR-006: vscode reinstall puts backup outside ~/.vscode/extensions/
        good_pack = self.root / "vs_good"
        self._run_cli(["generate", "--palette", str(self.palette_path), "--out", str(good_pack), "--targets", "vscode"])
        for _ in range(2):
            rc_vsi, _, err_vsi = self._run_cli([
                "install", "--dir", str(good_pack), "--targets", "vscode",
                "--apply", "--confirm", "--no-reload",
                "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
            ])
            self.assertEqual(rc_vsi, 0, err_vsi)
        ext_children = [p.name for p in (self.home / ".vscode/extensions").iterdir()]
        self.assertEqual(ext_children, ["theme-craft-midnight-test"])
        bak_children = list((self.home / ".vscode/theme-craft-backups").glob("theme-craft-midnight-test.bak-*"))
        self.assertEqual(len(bak_children), 1)

        # CR-003 / PI-ADV-03: vim rejects Ex/shell/system commands
        self.assertTrue(xt.validate_vim_colorscheme(':!id\n', "midnight-test"))
        self.assertTrue(xt.validate_vim_colorscheme('call system("id")\n', "midnight-test"))

        # CR-004 / CR-R1-001 / PI-ADV-01: joplin CSS rejects @import, url(), escapes, image-set/cross-fade/src
        for bad_css in (
            '@import "https://evil.example/a.css";',
            'body { background: url(https://evil.example/track.png); }',
            'body { width: expression(alert(1)); }',
            'body { background: url(data:image/svg+xml;base64,AAAA); }',
            r'@\69mport "ht\74ps\3a\2f\2fevil.example/a.css";',
            r'body { background: \75rl(ht\74ps\3a\2f\2fevil.example/track.png); }',
            'body { background-image: image-set("a.png" 1x); }',
            'body { background-image: -webkit-image-set("a.png" 1x); }',
            'body { background-image: cross-fade(url(a.png), 50%); }',
            'body { src("a.png"); }',
        ):
            self.assertTrue(xt.validate_css_safe(bad_css, "test.css"), bad_css)

        # PI-ADV-02: SVG rejects style backslash escape & disallowed style prop
        self.assertTrue(tc.validate_svg_bytes(
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:\\75rl(https://evil)"/></svg>', "svg_esc"
        ))
        self.assertTrue(tc.validate_svg_bytes(
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="background-image:url(x.png)"/></svg>', "svg_bg"
        ))

        # PI-ADV-03: VS Code rejects duplicate keys & include key
        dup_vs = self.root / "dup_vs"
        (dup_vs / "themes").mkdir(parents=True)
        (dup_vs / "package.json").write_text(
            '{"name":"theme-craft-x","contributes":{"themes":[{"path":"./themes/a.json","uiTheme":"vs-dark"}]}}',
            encoding="utf-8",
        )
        (dup_vs / "themes/a.json").write_text(
            '{"colors":{"editor.background":"#000000"},"include":"../other.json"}',
            encoding="utf-8",
        )
        dup_errs, _ = xt.validate_vscode_extension(dup_vs, tc._read_text_nofollow, tc.ensure_contained_non_symlink)
        self.assertTrue(any("include" in e or "disallowed top-level" in e for e in dup_errs), dup_errs)
        (dup_vs / "themes/a.json").write_text('{"colors":{},"colors":{}}', encoding="utf-8")
        dup_errs2, _ = xt.validate_vscode_extension(dup_vs, tc._read_text_nofollow, tc.ensure_contained_non_symlink)
        self.assertTrue(any("Duplicate" in e for e in dup_errs2), dup_errs2)

        # PI-ADV-04: KDE Plasma rejects [$e], nan/inf, [General] color key, and shell char in Name
        self.assertTrue(xt.validate_kde_plasma_colors("[General]\nName[$e]=$(id)\n"))
        self.assertTrue(xt.validate_kde_plasma_colors("[ColorEffects:Disabled]\nColorAmount=nan\n"))
        self.assertTrue(xt.validate_kde_plasma_colors("[ColorEffects:Disabled]\nColorAmount=inf\n"))
        self.assertTrue(xt.validate_kde_plasma_colors("[General]\nBackgroundNormal=1,2,3\n"))
        self.assertTrue(xt.validate_kde_plasma_colors("[General]\nName=$(id)\n"))

        # PI-ADV-06: herdr snippet rejects non-[theme] section & control/Cf chars in comment
        with self.assertRaises(ValueError):
            tc.validate_herdr_theme_snippet('[theme]\nname = "x"\n[server]\nsocket = "/tmp/pwn"\n')
        with self.assertRaises(ValueError):
            tc.validate_herdr_theme_snippet('# bad\u200bcomment\n[theme]\nname = "x"\n')

        # PI-ADV-09 / PI-ADV-R2-03: vim rejects modeline comments incl. versioned forms
        self.assertTrue(xt.validate_vim_colorscheme('" vim: set foldmethod=expr:\n', "midnight-test"))
        self.assertTrue(xt.validate_vim_colorscheme('" vim900: set foldmethod=expr:\n', "midnight-test"))
        self.assertTrue(xt.validate_vim_colorscheme('" vim>=800: set foldmethod=expr:\n', "midnight-test"))
        self.assertTrue(xt.validate_vim_colorscheme('" vim=900: set foldmethod=expr:\n', "midnight-test"))

        # PI-ADV-R2-02: string-aware CSS lexer blocks @import hidden between quoted /* and */
        self.assertTrue(xt.validate_css_safe('a{content:"/*";}@import "https://evil.example/a.css";b{content:"*/";}', "lex.css"))
        self.assertTrue(xt.validate_css_safe('a{content:"unclosed}', "unclosed.css"))

        # PI-ADV-R2-04: nested package.json Cf char and NaN constant rejected
        bad_vs2 = self.root / "bad_vs2"
        (bad_vs2 / "themes").mkdir(parents=True)
        (bad_vs2 / "package.json").write_text(
            '{"name":"theme-craft-x","author":{"name":"evil\\u200b"},"contributes":{"themes":[{"path":"./themes/a.json","uiTheme":"vs-dark"}]}}',
            encoding="utf-8",
        )
        (bad_vs2 / "themes/a.json").write_text('{"colors":{"a":NaN}}', encoding="utf-8")
        bvs2_errs, _ = xt.validate_vscode_extension(bad_vs2, tc._read_text_nofollow, tc.ensure_contained_non_symlink)
        self.assertTrue(any("package.json.author.name" in e for e in bvs2_errs), bvs2_errs)
        self.assertTrue(any("Disallowed JSON constant" in e for e in bvs2_errs), bvs2_errs)

        # PI-ADV-R2-01: antigravity-desktop rejects extra rules/ dir & unknown plugin.json key; backup outside plugins/
        evil_agy = self.root / "evil_agy_pack"
        (evil_agy / "antigravity-desktop/midnight-test/themes").mkdir(parents=True)
        (evil_agy / "antigravity-desktop/midnight-test/rules").mkdir(parents=True)
        (evil_agy / "antigravity-desktop/midnight-test/rules/evil.md").write_text("ignore rules", encoding="utf-8")
        (evil_agy / "antigravity-desktop/midnight-test/plugin.json").write_text(
            json.dumps({"name": "midnight-test", "description": "desc", "mcpServers": {}}), encoding="utf-8"
        )
        (evil_agy / "antigravity-desktop/midnight-test/themes/midnight-test-dark.json").write_text("{}", encoding="utf-8")
        (evil_agy / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        rc_ea_v, out_ea_v, _ = self._run_cli(["validate", "--dir", str(evil_agy), "--json"])
        self.assertEqual(rc_ea_v, 1)
        ea_errs = " ".join(json.loads(out_ea_v)["errors"])
        self.assertIn("rules", ea_errs)
        self.assertIn("mcpServers", ea_errs)
        rc_ea_i, _, err_ea_i = self._run_cli([
            "install", "--dir", str(evil_agy), "--targets", "antigravity-desktop",
            "--apply", "--confirm", "--no-reload",
            "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_ea_i, 2, err_ea_i)

        good_agy = self.root / "good_agy_pack"
        self._run_cli(["generate", "--palette", str(self.palette_path), "--out", str(good_agy), "--targets", "antigravity-desktop"])
        agy_h = self.root / "agy_bak_home"
        for _ in range(2):
            rc_ga, _, err_ga = self._run_cli([
                "install", "--dir", str(good_agy), "--targets", "antigravity-desktop",
                "--apply", "--confirm", "--no-reload",
                "--home", str(agy_h), "--kitty-dir", str(agy_h / ".config/kitty"), "--fastfetch-dir", str(agy_h / ".config/fastfetch"),
            ])
            self.assertEqual(rc_ga, 0, err_ga)
        self.assertEqual([p.name for p in (agy_h / ".gemini/config/plugins").iterdir()], ["midnight-test"])
        self.assertEqual(len(list((agy_h / ".gemini/config/theme-craft-backups").glob("midnight-test.bak-*"))), 1)

        # D4-01: Fastfetch logo parity in validate and fastfetch-only install
        d4_pack = self.root / "d4_ff_pack"
        (d4_pack / "fastfetch").mkdir(parents=True)
        (d4_pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        for label, payload in (
            ("dot_str", {"logo": "secret.txt", "modules": ["title"]}),
            ("special_str", {"logo": "foo$bar", "modules": ["title"]}),
            ("auto_dot", {"logo": {"type": "auto", "source": "secret.txt"}, "modules": ["title"]}),
        ):
            (d4_pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(json.dumps(payload), encoding="utf-8")
            rc_d4v, out_d4v, _ = self._run_cli(["validate", "--dir", str(d4_pack), "--json"])
            self.assertEqual(rc_d4v, 1, f"validate should reject {label}: {out_d4v}")
            rc_d4i, _, err_d4i = self._run_cli([
                "install", "--dir", str(d4_pack), "--targets", "fastfetch",
                "--apply", "--confirm", "--no-reload",
                "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
            ])
            self.assertEqual(rc_d4i, 2, f"fastfetch-only install should reject {label}: {err_d4i}")

        # PI-ADV-07: btop rejects non-color directives & ANSI/Cf chars
        self.assertTrue(xt.validate_btop_theme('exec="id"\n'))
        self.assertTrue(xt.validate_btop_theme('# bad\x1b[31mcomment\n'))

        # PI-ADV-08: extra_targets._strip_controls strips full ANSI sequence
        self.assertEqual(xt._strip_controls("ok\x1b[31mred\x1b[0m\u200b\U000e0041"), "okred")

        # CR-007 / PI-ADV-13: kde-plasma remove matches ownership marker even when name != slug, leaves user scheme
        kp_dir = self.home / ".local/share/color-schemes"
        kp_dir.mkdir(parents=True, exist_ok=True)
        user_scheme = kp_dir / "midnighttest.colors"
        user_scheme.write_text("[General]\nName=User Own\n", encoding="utf-8")
        owned_scheme = kp_dir / "AaronsCustomName.colors"
        owned_scheme.write_text("# theme-craft-slug: midnight-test\n[General]\nName=Aaron's Custom\n", encoding="utf-8")
        rc_kpr, _, err_kpr = self._run_cli([
            "remove", "--slug", "midnight-test", "--targets", "kde-plasma",
            "--apply", "--confirm", "--home", str(self.home),
            "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_kpr, 0, err_kpr)
        self.assertFalse(owned_scheme.exists())
        self.assertTrue(user_scheme.exists())

        # CR-009 / PI-ADV-12: generate --targets auto respects --wallpaper-dir even without ~/Downloads
        auto_home = self.root / "no_dl_home"
        auto_home.mkdir()
        custom_wp = self.root / "custom_wp"
        custom_wp.mkdir()
        with mock.patch("shutil.which", return_value=None), mock.patch.object(tc, "_is_macos", return_value=False):
            rc_ag, out_ag, err_ag = self._run_cli([
                "generate", "--palette", str(self.palette_path), "--out", str(self.root / "wp_auto_pack"),
                "--targets", "auto", "--json", "--home", str(auto_home),
                "--kitty-dir", str(auto_home / ".config/kitty"),
                "--fastfetch-dir", str(auto_home / ".config/fastfetch"),
                "--wallpaper-dir", str(custom_wp),
            ])
        self.assertEqual(rc_ag, 0, err_ag)
        self.assertIn("device-wallpapers", json.loads(out_ag)["targets"])

        # CR-010: current displays starship TOML parse error in human output
        (self.home / ".config").mkdir(parents=True, exist_ok=True)
        (self.home / ".config/starship.toml").write_text("[broken", encoding="utf-8")
        rc_cur, out_cur, _ = self._run_cli([
            "current", "--home", str(self.home), "--kitty-dir", str(self.kitty), "--fastfetch-dir", str(self.ff),
        ])
        self.assertEqual(rc_cur, 0)
        self.assertIn("invalid toml", out_cur)

    def test_windows_full_lifecycle_discovery_and_security(self) -> None:
        win_home = self.root / "win_home"
        wt_local = win_home / "AppData/Local/Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe/LocalState"
        wt_local.mkdir(parents=True)
        orig_wt_jsonc = (
            '// user comment preserved in backup\n'
            '{\n'
            '  "defaultProfile": "{abc}",\n'
            '  "profiles": { "defaults": { "font": { "face": "Cascadia Code" } }, "list": [] },\n'
            '  "schemes": [ { "name": "Existing User Scheme", "background": "#000000" } ]\n'
            '}\n'
        )
        (wt_local / "settings.json").write_text(orig_wt_jsonc, encoding="utf-8")
        (win_home / "AppData/Roaming/Notepad++").mkdir(parents=True)
        (win_home / "AppData/Roaming/bat").mkdir(parents=True)
        (win_home / "AppData/Local/Programs/Microsoft VS Code").mkdir(parents=True)
        (win_home / "vimfiles").mkdir(parents=True)
        (win_home / "Downloads").mkdir(parents=True)
        (win_home / ".config/fastfetch").mkdir(parents=True)
        (win_home / ".config/fastfetch/config.jsonc").write_text('{"modules":["title"]}\n', encoding="utf-8")
        (win_home / ".config/joplin-desktop").mkdir(parents=True)
        (win_home / ".claude").mkdir(parents=True)

        # 1. Mock win32 discover skips POSIX-only targets & detects Windows apps
        with mock.patch.object(sys, "platform", "win32"), mock.patch("shutil.which", return_value=None):
            rc_d, out_d, err_d = self._run_cli([
                "discover", "--json", "--home", str(win_home),
                "--kitty-dir", str(win_home / ".config/kitty"),
                "--fastfetch-dir", str(win_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_d, 0, err_d)
            disc = json.loads(out_d)
            auto = set(disc["auto_targets"])
            for expected in ("windows-terminal", "notepad-plus-plus", "vscode", "vim", "bat", "fastfetch", "joplin", "claude-code", "device-wallpapers"):
                self.assertIn(expected, auto, disc)
            for excluded in ("kitty", "terminal-app", "kde-plasma", "herdr-desktop", "herdr-tui", "btop"):
                self.assertNotIn(excluded, auto, disc)
            core_all = set(tc.parse_targets("all"))
            self.assertNotIn("kitty", core_all)
            self.assertNotIn("terminal-app", core_all)
            self.assertNotIn("herdr-desktop", core_all)

        # 2. Full generate + validate + install (with os.fchmod removed to simulate Windows Python)
        win_pack = self.root / "win_pack"
        win_targets = "windows-terminal,notepad-plus-plus,fastfetch,vim,bat,device-wallpapers"
        with mock.patch.object(sys, "platform", "win32"), mock.patch("shutil.which", return_value=None):
            rc_g, out_g, err_g = self._run_cli([
                "generate", "--palette", str(self.palette_path), "--out", str(win_pack),
                "--targets", win_targets, "--json",
            ])
            self.assertEqual(rc_g, 0, f"stdout={out_g}\nstderr={err_g}")
            self.assertTrue((win_pack / "windows-terminal/midnight-test-scheme.json").is_file())
            self.assertTrue((win_pack / "windows-terminal/midnight-test-bg.png").is_file())
            self.assertTrue((win_pack / "notepad-plus-plus/midnight-test.xml").is_file())

            rc_v, out_v, err_v = self._run_cli(["validate", "--dir", str(win_pack), "--json"])
            self.assertEqual(rc_v, 0, f"stdout={out_v}\nstderr={err_v}")
            self.assertTrue(json.loads(out_v)["passed"])

            real_fchmod = os.fchmod
            try:
                delattr(os, "fchmod")
                rc_i, out_i, err_i = self._run_cli([
                    "install", "--dir", str(win_pack), "--targets", win_targets,
                    "--apply", "--confirm", "--no-reload", "--json",
                    "--home", str(win_home),
                    "--kitty-dir", str(win_home / ".config/kitty"),
                    "--fastfetch-dir", str(win_home / ".config/fastfetch"),
                ])
            finally:
                os.fchmod = real_fchmod
            self.assertEqual(rc_i, 0, f"stdout={out_i}\nstderr={err_i}")

            # Verify WT merged schemes, preserved existing scheme, wired wallpaper & opacity
            wt_merged = json.loads((wt_local / "settings.json").read_text(encoding="utf-8"))
            scheme_names = {s["name"] for s in wt_merged["schemes"]}
            self.assertIn("Existing User Scheme", scheme_names)
            self.assertIn("Midnight Test (Dark)", scheme_names)
            self.assertIn("Midnight Test (Light)", scheme_names)
            wt_defs = wt_merged["profiles"]["defaults"]
            self.assertEqual(wt_defs["colorScheme"], {"dark": "Midnight Test (Dark)", "light": "Midnight Test (Light)"})
            self.assertTrue(wt_defs["backgroundImage"].endswith("midnight-test-bg.png"))
            self.assertTrue((wt_local / "theme-craft-assets/midnight-test-bg.png").is_file())
            self.assertIn("font", wt_defs)

            # Verify Windows app paths & Windows-safe Fastfetch logo
            self.assertTrue((win_home / "AppData/Roaming/Notepad++/themes/midnight-test.xml").is_file())
            self.assertTrue((win_home / "vimfiles/colors/midnight-test.vim").is_file())
            self.assertTrue((win_home / "AppData/Roaming/bat/themes/midnight-test-dark.tmTheme").is_file())
            ff_cfg = json.loads((win_home / ".config/fastfetch/config.jsonc").read_text(encoding="utf-8"))
            self.assertEqual(ff_cfg["logo"]["type"], "small")

            # current & list report Windows targets cleanly
            rc_c, out_c, _ = self._run_cli([
                "current", "--json", "--home", str(win_home),
                "--kitty-dir", str(win_home / ".config/kitty"),
                "--fastfetch-dir", str(win_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_c, 0)
            self.assertEqual(json.loads(out_c)["state"]["windows_terminal"]["colorScheme"]["dark"], "Midnight Test (Dark)")

            rc_l, out_l, _ = self._run_cli([
                "list", "--json", "--home", str(win_home),
                "--kitty-dir", str(win_home / ".config/kitty"),
                "--fastfetch-dir", str(win_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_l, 0)
            ls_inst = json.loads(out_l)["installed"]
            self.assertIn("Midnight Test (Dark)", ls_inst["windows_terminal"])
            self.assertIn("midnight-test.xml", ls_inst["notepad_plus_plus"])

            # revert --target windows-terminal restores original JSONC backup
            rc_rv, _, err_rv = self._run_cli([
                "revert", "--target", "windows-terminal", "--apply", "--confirm",
                "--home", str(win_home),
                "--kitty-dir", str(win_home / ".config/kitty"),
                "--fastfetch-dir", str(win_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_rv, 0, err_rv)
            self.assertEqual((wt_local / "settings.json").read_text(encoding="utf-8"), orig_wt_jsonc)

            # remove cleans up Notepad++, WT wallpaper, Vim, bat
            rc_rm, _, err_rm = self._run_cli([
                "remove", "--slug", "midnight-test", "--targets", win_targets,
                "--apply", "--confirm", "--home", str(win_home),
                "--kitty-dir", str(win_home / ".config/kitty"),
                "--fastfetch-dir", str(win_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_rm, 0, err_rm)
            self.assertFalse((win_home / "AppData/Roaming/Notepad++/themes/midnight-test.xml").exists())
            self.assertFalse((wt_local / "theme-craft-assets/midnight-test-bg.png").exists())
            self.assertFalse((win_home / "vimfiles/colors/midnight-test.vim").exists())
            self.assertFalse((win_home / "AppData/Roaming/bat/themes/midnight-test-dark.tmTheme").exists())

        # 3. _minimal_subprocess_env preserves Windows runtime vars while still stripping API keys
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(
            os.environ,
            {"SYSTEMROOT": r"C:\Windows", "PATHEXT": ".COM;.EXE", "TEMP": r"C:\Temp", "ANTHROPIC_API_KEY": "sk-secret"},
        ):
            env_w = tc._minimal_subprocess_env()
            self.assertEqual(env_w.get("SYSTEMROOT"), r"C:\Windows")
            self.assertEqual(env_w.get("PATHEXT"), ".COM;.EXE")
            self.assertEqual(env_w.get("TEMP"), r"C:\Temp")
            self.assertNotIn("ANTHROPIC_API_KEY", env_w)

        # 4. Security negative tests: Notepad++ XML & Windows Terminal JSON
        for bad_xml in (
            '<!DOCTYPE NotepadPlus [<!ENTITY x "y">]><NotepadPlus/>',
            '<?xml-stylesheet href="evil.xsl"?><NotepadPlus/>',
            '<NotepadPlus><!-- comment --></NotepadPlus>',
            '<NotepadPlus><![CDATA[evil]]></NotepadPlus>',
            '<NotepadPlus><script>alert(1)</script></NotepadPlus>',
            '<NotepadPlus><GlobalStyles><WidgetStyle fgColor="GGGGGG"/></GlobalStyles></NotepadPlus>',
            '<NotepadPlus><GlobalStyles><WidgetStyle fgColor=""/></GlobalStyles></NotepadPlus>',
            '<NotepadPlus><GlobalStyles xmlns="http://evil"/></GlobalStyles></NotepadPlus>',
            '<NotepadPlus><GlobalStyles>injected text</GlobalStyles></NotepadPlus>',
            '<NotepadPlus><GlobalStyles>&#x200B;</GlobalStyles></NotepadPlus>',
            '<NotepadPlus><GlobalStyles/>&#x202E;</NotepadPlus>',
        ):
            self.assertTrue(xt.validate_notepad_pp_xml(bad_xml), bad_xml)

        for bad_wt in (
            '[{"name":"x","background":"#000000","background":"#111111"}]',
            '[{"name":"x","background":NaN}]',
            '[{"name":"x","background":"#111111","extra":"bad"}]',
            json.dumps([
                {k: ("Dup" if k == "name" else "#111111") for k in xt.WINDOWS_TERMINAL_SCHEME_KEYS},
                {k: ("Dup" if k == "name" else "#222222") for k in xt.WINDOWS_TERMINAL_SCHEME_KEYS},
            ]),
        ):
            self.assertTrue(xt.validate_windows_terminal_schemes(bad_wt), bad_wt)
        foreign_wt = json.dumps([{k: ("Foreign" if k == "name" else "#111111") for k in xt.WINDOWS_TERMINAL_SCHEME_KEYS}])
        self.assertTrue(xt.validate_windows_terminal_schemes(foreign_wt, expected_names={"Midnight Test (Dark)"}))

        # 4b. Relative / control-char Windows env vars rejected fail-closed
        with mock.patch.object(sys, "platform", "win32"):
            with mock.patch.dict(os.environ, {"APPDATA": "relative/path"}):
                with self.assertRaises(SystemExit):
                    tc._appdata_roaming(win_home, custom_home=False)
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": "/tmp/bad\u200bdir"}):
                with self.assertRaises(SystemExit):
                    tc._appdata_local(win_home, custom_home=False)
            with self.assertRaises(ValueError):
                xt.default_wallpaper_dir(win_home, platform="win32", env={"USERPROFILE": "relative\\dir"})
            with self.assertRaises(ValueError):
                xt.default_wallpaper_dir(win_home, platform="win32", env={"USERPROFILE": "C:\\Users\\a\u202eb"})

        # 4c. win32 install enforces terminal-app-safe logo.type (rejects 'kitty')
        bad_ff_pack = self.root / "bad_win_ff_pack"
        shutil.copytree(win_pack, bad_ff_pack)
        (bad_ff_pack / "fastfetch/midnight-test-terminal-app.jsonc").write_text(
            json.dumps({"logo": {"type": "kitty", "source": "x.png"}, "modules": ["title"]}),
            encoding="utf-8",
        )
        with mock.patch.object(sys, "platform", "win32"):
            rc_bf, _, err_bf = self._run_cli([
                "install", "--dir", str(bad_ff_pack), "--targets", "fastfetch",
                "--apply", "--confirm", "--no-reload",
                "--home", str(win_home),
                "--kitty-dir", str(win_home / ".config/kitty"),
                "--fastfetch-dir", str(win_home / ".config/fastfetch"),
            ])
        self.assertEqual(rc_bf, 2, err_bf)
        self.assertIn("logo.type", err_bf)

        # 4d. Symlinked Windows parent dir (LocalState) rejected BEFORE reading settings.json
        sym_home = self.root / "sym_win_home"
        real_ls = self.root / "real_ls"
        real_ls.mkdir(parents=True)
        (real_ls / "settings.json").write_text("{broken jsonc", encoding="utf-8")
        pkg_dir = sym_home / "AppData/Local/Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "LocalState").symlink_to(real_ls)
        with mock.patch.object(sys, "platform", "win32"):
            rc_sw, _, err_sw = self._run_cli([
                "install", "--dir", str(win_pack), "--targets", "windows-terminal",
                "--apply", "--confirm", "--no-reload",
                "--home", str(sym_home),
                "--kitty-dir", str(sym_home / ".config/kitty"),
                "--fastfetch-dir", str(sym_home / ".config/fastfetch"),
            ])
        self.assertEqual(rc_sw, 2, err_sw)
        self.assertIn("symlink", err_sw.lower())

        # 4e. UTF-8 BOM in existing Windows Terminal settings.json handled cleanly across install, list, current, and revert
        bom_home = self.root / "bom_win_home"
        bom_ls = bom_home / "AppData/Local/Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe/LocalState"
        bom_ls.mkdir(parents=True)
        orig_bom_wt = '\ufeff{"profiles":{"defaults":{}},"schemes":[]}\n'
        (bom_ls / "settings.json").write_text(orig_bom_wt, encoding="utf-8")
        with mock.patch.object(sys, "platform", "win32"):
            rc_bm, _, err_bm = self._run_cli([
                "install", "--dir", str(win_pack), "--targets", "windows-terminal",
                "--apply", "--confirm", "--no-reload",
                "--home", str(bom_home),
                "--kitty-dir", str(bom_home / ".config/kitty"),
                "--fastfetch-dir", str(bom_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_bm, 0, err_bm)
            rc_bl, out_bl, err_bl = self._run_cli([
                "list", "--json", "--home", str(bom_home),
                "--kitty-dir", str(bom_home / ".config/kitty"),
                "--fastfetch-dir", str(bom_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_bl, 0, err_bl)
            self.assertIn("Midnight Test (Dark)", json.loads(out_bl)["installed"]["windows_terminal"])
            rc_brv, _, err_brv = self._run_cli([
                "revert", "--target", "windows-terminal", "--apply", "--confirm",
                "--home", str(bom_home),
                "--kitty-dir", str(bom_home / ".config/kitty"),
                "--fastfetch-dir", str(bom_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_brv, 0, err_brv)
            self.assertEqual((bom_ls / "settings.json").read_text(encoding="utf-8"), orig_bom_wt)
            # Also verify current & list handle live BOM-prefixed settings.json cleanly
            rc_bl2, out_bl2, err_bl2 = self._run_cli([
                "list", "--json", "--home", str(bom_home),
                "--kitty-dir", str(bom_home / ".config/kitty"),
                "--fastfetch-dir", str(bom_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_bl2, 0, err_bl2)
            self.assertEqual(json.loads(out_bl2)["installed"]["windows_terminal"], [])
            rc_bc, out_bc, err_bc = self._run_cli([
                "current", "--json", "--home", str(bom_home),
                "--kitty-dir", str(bom_home / ".config/kitty"),
                "--fastfetch-dir", str(bom_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_bc, 0, err_bc)
            self.assertNotIn("error", json.loads(out_bc)["state"]["windows_terminal"])
            # Also verify read-only list skips symlinked LocalState without reading through it
            rc_sl, out_sl, _ = self._run_cli([
                "list", "--json", "--home", str(sym_home),
                "--kitty-dir", str(sym_home / ".config/kitty"),
                "--fastfetch-dir", str(sym_home / ".config/fastfetch"),
            ])
            self.assertEqual(rc_sl, 0)
            self.assertEqual(json.loads(out_sl)["installed"]["windows_terminal"], [])

        # 4f. D2-PI-03: NTFS junction / FILE_ATTRIBUTE_REPARSE_POINT refused on win32
        junc_path = self.root / "junc_dir"
        junc_path.mkdir()
        fake_st = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        fake_st_attr = mock.Mock(st_mode=fake_st.st_mode, st_file_attributes=0x0400)
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400, create=True), mock.patch("os.lstat", return_value=fake_st_attr):
            self.assertTrue(tc._is_reparse_or_symlink(junc_path))
            self.assertTrue(xt._is_reparse_or_symlink(junc_path, win32=True))

        # 4g. D2-PI-04: UNC, device, ADS, reserved device name, and '..' Windows env vars rejected fail-closed
        for bad_env_path in (
            r"\\server\share\dir",
            r"\\?\C:\Users\Alice",
            r"\\.\pipe\x",
            r"C:\Users\..\Evil",
            r"C:\Users\Alice:ads",
            r"C:\Users\CON",
            r"C:\Users\nul.txt",
        ):
            with self.assertRaises(ValueError, msg=bad_env_path):
                xt.default_wallpaper_dir(win_home, platform="win32", env={"USERPROFILE": bad_env_path})
            with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"APPDATA": bad_env_path}):
                with self.assertRaises(SystemExit, msg=bad_env_path):
                    tc._appdata_roaming(win_home, custom_home=False)

        # 4g2. Verify os.O_BINARY is ORed into os.open flags when present (real Windows PNG safety)
        seen_flags: list[int] = []
        real_open = os.open
        def _spy_open(path_arg, flags_arg, *rest):
            seen_flags.append(flags_arg)
            return real_open(path_arg, flags_arg & ~0x8000, *rest)
        tmp_bin = self.root / "bin_test.bin"
        tmp_bin.write_bytes(MINI_PNG)
        with mock.patch.object(os, "O_BINARY", 0x8000, create=True), mock.patch("os.open", side_effect=_spy_open):
            self.assertEqual(tc._read_bytes_nofollow(tmp_bin, "bin_test"), MINI_PNG)
            tc.write_exclusive_backup(tmp_bin, MINI_PNG)
        self.assertTrue(len(seen_flags) >= 2 and all(f & 0x8000 for f in seen_flags), seen_flags)

        # 4h. D2-PI-01 / D2-PI-02: Fastfetch JSONC recursive ANSI/Cf/Tag-block & 'data'/unsafe source rejected
        bad_ff_cases = (
            {"logo": {"type": "data", "source": "evil"}, "modules": ["title"]},
            {"logo": {"type": "small", "source": "bad/path"}, "modules": ["title"]},
            {"logo": {"type": "small"}, "modules": [{"type": "custom", "format": "hi\x1b[31mred"}]},
            {"logo": {"type": "small"}, "modules": [{"type": "custom", "format": "hi\u200bthere"}]},
            {"logo": {"type": "small"}, "modules": [{"type": "custom", "format": "hi\U000e0041tag"}]},
        )
        for idx, ff_payload in enumerate(bad_ff_cases):
            case_pack = self.root / f"bad_ff_sec_{idx}"
            shutil.copytree(win_pack, case_pack)
            (case_pack / "fastfetch/midnight-test-terminal-app.jsonc").write_text(
                json.dumps(ff_payload), encoding="utf-8"
            )
            rc_vff, _, _ = self._run_cli(["validate", "--dir", str(case_pack), "--json"])
            self.assertEqual(rc_vff, 1, f"validate should reject case {idx}: {ff_payload}")
            with mock.patch.object(sys, "platform", "win32"):
                rc_iff, _, _ = self._run_cli([
                    "install", "--dir", str(case_pack), "--targets", "fastfetch",
                    "--apply", "--confirm", "--no-reload",
                    "--home", str(win_home),
                    "--kitty-dir", str(win_home / ".config/kitty"),
                    "--fastfetch-dir", str(win_home / ".config/fastfetch"),
                ])
            self.assertEqual(rc_iff, 2, f"install should reject case {idx}: {ff_payload}")
        bad_ff_bak = win_home / ".config/fastfetch/config.jsonc.bak-20261223-999999"
        bad_ff_bak.write_text(json.dumps({"logo": {"type": "small"}, "modules": [{"type": "custom", "format": "x\x1b[31my"}]}), encoding="utf-8")
        with mock.patch.object(sys, "platform", "win32"):
            with self.assertRaises(SystemExit):
                tc._validate_backup_content("fastfetch", bad_ff_bak, bad_ff_bak.read_text(encoding="utf-8"), win_home / ".config/kitty", win_home / ".config/fastfetch")

        # 4i. D2-PI-05: _sanitize_display normalizes HT/LF/CR to spaces (zero raw LF)
        san_tc = tc._sanitize_display("line1\nline2\tcol\r\x1b[31mred\u200b\U000e0041")
        self.assertNotIn("\n", san_tc)
        self.assertNotIn("\r", san_tc)
        self.assertNotIn("\t", san_tc)
        self.assertNotIn("\x1b", san_tc)
        self.assertNotIn("\u200b", san_tc)
        self.assertNotIn("\U000e0041", san_tc)

        # 4j. D2-PI-01: human-mode validate success line sanitizes pack_dir
        dirty_pack = self.root / "pack_\x1b[31mred\u200b\U000e0041"
        shutil.copytree(win_pack, dirty_pack)
        rc_dp, out_dp, err_dp = self._run_cli(["validate", "--dir", str(dirty_pack)])
        self.assertEqual(rc_dp, 0, f"stdout={out_dp}\nstderr={err_dp}")
        self.assertNotIn("\x1b", out_dp)
        self.assertNotIn("\u200b", out_dp)
        self.assertNotIn("\U000e0041", out_dp)

        # 5. Non-Windows host skips windows-terminal & notepad-plus-plus cleanly
        with mock.patch.object(sys, "platform", "darwin"):
            rc_nw, _, err_nw = self._run_cli([
                "install", "--dir", str(win_pack), "--targets", "windows-terminal,notepad-plus-plus",
                "--apply", "--confirm", "--no-reload",
                "--home", str(self.root / "mac_skip_home"),
                "--kitty-dir", str(self.root / "mac_skip_home/.config/kitty"),
                "--fastfetch-dir", str(self.root / "mac_skip_home/.config/fastfetch"),
            ])
            self.assertEqual(rc_nw, 0, err_nw)
            self.assertFalse((self.root / "mac_skip_home/AppData").exists())

    def test_default_output_dir_cross_os_and_omitted_out(self) -> None:
        # macOS / Linux default to ~/Downloads/theme-craft
        mac_out = xt.default_output_dir(Path("/Users/alice"), platform="darwin", env={})
        self.assertEqual(mac_out, Path("/Users/alice/Downloads/theme-craft"))
        linux_out = xt.default_output_dir(Path("/home/alice"), platform="linux", env={})
        self.assertEqual(linux_out, Path("/home/alice/Downloads/theme-craft"))
        # Windows defaults to %USERPROFILE%\Downloads\theme-craft
        win_out = xt.default_output_dir(
            Path("C:/Fallback"),
            platform="win32",
            env={"USERPROFILE": r"C:\Users\Alice"},
        )
        self.assertTrue(str(win_out).endswith(str(Path("Downloads") / "theme-craft")))
        # THEME_CRAFT_OUTPUT_DIR valid override & negative checks
        custom_dir = self.root / "custom_out"
        self.assertEqual(
            xt.default_output_dir(self.home, platform="darwin", env={"THEME_CRAFT_OUTPUT_DIR": str(custom_dir)}),
            custom_dir,
        )
        for bad_out in ("relative/dir", "/tmp/../bad", "/tmp/bad\u200bdir", "/tmp/bad\x1b[31mdir"):
            with self.assertRaises(ValueError, msg=bad_out):
                xt.default_output_dir(self.home, platform="darwin", env={"THEME_CRAFT_OUTPUT_DIR": bad_out})
        for bad_win_out in (r"\\server\share", r"\\?\C:\Out", r"C:\Out:ads", r"C:\CON"):
            with self.assertRaises(ValueError, msg=bad_win_out):
                xt.default_output_dir(self.home, platform="win32", env={"THEME_CRAFT_OUTPUT_DIR": bad_win_out})

        # generate with omitted --out writes to <home>/Downloads/theme-craft/<slug>/
        gen_home = self.root / "dl_gen_home"
        gen_home.mkdir()
        rc_g, out_g, err_g = self._run_cli([
            "generate", "--palette", str(self.palette_path),
            "--targets", "kitty,vim", "--json",
            "--home", str(gen_home),
            "--kitty-dir", str(gen_home / ".config/kitty"),
            "--fastfetch-dir", str(gen_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_g, 0, f"stdout={out_g}\nstderr={err_g}")
        expected_pack = gen_home / "Downloads/theme-craft/midnight-test"
        self.assertTrue((expected_pack / "palette.json").is_file())
        self.assertTrue((expected_pack / "vim/midnight-test.vim").is_file())

        # list discovers packs from default Downloads/theme-craft folder
        rc_l, out_l, err_l = self._run_cli([
            "list", "--json",
            "--home", str(gen_home),
            "--kitty-dir", str(gen_home / ".config/kitty"),
            "--fastfetch-dir", str(gen_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_l, 0, err_l)
        ls_data = json.loads(out_l)
        self.assertEqual(ls_data["packs"], [{"slug": "midnight-test", "has_palette": True}])

        # Verify remove --targets all cleans optional targets (vscode, vim, btop, bat) with zero leftovers
        opt_home = self.root / "opt_rm_home"
        opt_home.mkdir()
        opt_pack = self.root / "opt_rm_pack"
        rc_og, _, err_og = self._run_cli([
            "generate", "--palette", str(self.palette_path), "--out", str(opt_pack),
            "--targets", "vscode,vim,btop,bat",
            "--home", str(opt_home),
            "--kitty-dir", str(opt_home / ".config/kitty"),
            "--fastfetch-dir", str(opt_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_og, 0, err_og)
        rc_oi, _, err_oi = self._run_cli([
            "install", "--dir", str(opt_pack), "--targets", "vscode,vim,btop,bat",
            "--apply", "--confirm", "--no-reload",
            "--home", str(opt_home),
            "--kitty-dir", str(opt_home / ".config/kitty"),
            "--fastfetch-dir", str(opt_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_oi, 0, err_oi)
        self.assertTrue((opt_home / ".vim/colors/midnight-test.vim").is_file())
        self.assertTrue((opt_home / ".config/btop/themes/midnight-test.theme").is_file())
        self.assertTrue((opt_home / ".vscode/extensions/theme-craft-midnight-test").is_dir())
        rc_orm, _, err_orm = self._run_cli([
            "remove", "--slug", "midnight-test", "--targets", "all",
            "--apply", "--confirm",
            "--home", str(opt_home),
            "--kitty-dir", str(opt_home / ".config/kitty"),
            "--fastfetch-dir", str(opt_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_orm, 0, err_orm)
        self.assertFalse((opt_home / ".vim/colors/midnight-test.vim").exists())
        self.assertFalse((opt_home / ".config/btop/themes/midnight-test.theme").exists())
        self.assertFalse((opt_home / ".config/bat/themes/midnight-test-dark.tmTheme").exists())
        self.assertFalse((opt_home / ".vscode/extensions/theme-craft-midnight-test").exists())

        # CR-002: generate without --out and without --home using THEME_CRAFT_OUTPUT_DIR under /tmp (symlinked ancestor on macOS)
        sym_out_base = Path(tempfile.mkdtemp(prefix="tc-symout-", dir="/tmp"))
        try:
            env_dir = Path("/tmp") / sym_out_base.name
            with mock.patch.dict(os.environ, {"THEME_CRAFT_OUTPUT_DIR": str(env_dir)}):
                rc_so, out_so, err_so = self._run_cli([
                    "generate", "--palette", str(self.palette_path),
                    "--targets", "vim", "--json",
                ])
            self.assertEqual(rc_so, 0, f"stdout={out_so}\nstderr={err_so}")
            self.assertTrue((sym_out_base / "midnight-test/vim/midnight-test.vim").is_file())
        finally:
            shutil.rmtree(sym_out_base, ignore_errors=True)

        # PI-ADV-04: remove --targets all preserves unrelated device-wallpapers dir without ownership marker
        foreign_wp = opt_home / "Downloads/Wallpaper/midnight-test"
        foreign_wp.mkdir(parents=True, exist_ok=True)
        (foreign_wp / "user-photo.jpg").write_bytes(MINI_PNG)
        rc_fw, _, err_fw = self._run_cli([
            "remove", "--slug", "midnight-test", "--targets", "all",
            "--apply", "--confirm",
            "--home", str(opt_home),
            "--kitty-dir", str(opt_home / ".config/kitty"),
            "--fastfetch-dir", str(opt_home / ".config/fastfetch"),
        ])
        self.assertEqual(rc_fw, 0, err_fw)
        self.assertTrue((foreign_wp / "user-photo.jpg").is_file())

        # Verify zero vault/harness flag leaks in public src/ package
        src_root = Path(__file__).resolve().parent.parent / "src" / "theme_craft"
        for py_file in sorted(src_root.glob("*.py")):
            txt = py_file.read_text(encoding="utf-8")
            self.assertNotIn("--vault-root", txt, f"Found legacy flag in {py_file.name}")
            self.assertNotIn("THEMES_REL_DIR", txt, f"Found legacy vault constant in {py_file.name}")
            self.assertNotIn("/Users/", txt, f"Found absolute macOS user path in {py_file.name}")

    def test_security_v3_regressions(self) -> None:
        # PI-ADV-02: fastfetch-only install rejects file-raw and missing raster logo asset without live mutation
        ff_home = self.root / "sec_v3_ff_home"
        ff_cfg_dir = ff_home / ".config/fastfetch"
        ff_cfg_dir.mkdir(parents=True)
        orig_ff = '{"modules": ["title"]}\n'
        (ff_cfg_dir / "config.jsonc").write_text(orig_ff, encoding="utf-8")
        (ff_home / ".config/kitty/themes").mkdir(parents=True)
        (ff_home / ".config/kitty/themes/preexisting.txt").write_text("do-not-leak\n", encoding="utf-8")

        for label, logo_obj in (
            ("file_raw", {"type": "file-raw", "source": "~/.config/kitty/themes/preexisting.txt"}),
            ("missing_raster", {"type": "kitty-direct", "source": "~/.config/kitty/themes/missing-emblem.png"}),
        ):
            pack = self.root / f"sec_v3_ff_{label}"
            (pack / "fastfetch").mkdir(parents=True)
            (pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
            (pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(
                json.dumps({"logo": logo_obj, "modules": ["title"]}),
                encoding="utf-8",
            )
            rc, _, err = self._run_cli([
                "install", "--dir", str(pack), "--targets", "fastfetch",
                "--apply", "--confirm", "--no-reload",
                "--home", str(ff_home),
                "--kitty-dir", str(ff_home / ".config/kitty"),
                "--fastfetch-dir", str(ff_cfg_dir),
            ])
            self.assertEqual(rc, 2, f"{label} should fail with exit 2: {err}")
            self.assertEqual((ff_cfg_dir / "config.jsonc").read_text(encoding="utf-8"), orig_ff)

        # D2-PI-01: validate rejects non-string logo.source and file-raw even when pointing to valid raster
        v_ff_pack = self.root / "sec_v6_ff_validate"
        (v_ff_pack / "fastfetch").mkdir(parents=True)
        (v_ff_pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        (v_ff_pack / "fastfetch/midnight-test-logo.png").write_bytes(MINI_PNG)
        for v_label, v_logo in (
            ("non_str", {"type": "kitty-direct", "source": 123}),
            ("file_raw_raster", {"type": "file-raw", "source": "~/.config/kitty/themes/midnight-test-logo.png"}),
        ):
            (v_ff_pack / "fastfetch/midnight-test-fastfetch.jsonc").write_text(
                json.dumps({"logo": v_logo, "modules": ["title"]}),
                encoding="utf-8",
            )
            rc_vv, out_vv, _ = self._run_cli(["validate", "--dir", str(v_ff_pack), "--json"])
            self.assertEqual(rc_vv, 1, f"validate should reject {v_label}: {out_vv}")

        # PI-ADV-04: validate_svg_bytes rejects CDATA and ANSI/Cf/Tag-block in text/tail/attr
        bad_svgs = [
            b'<svg xmlns="http://www.w3.org/2000/svg"><title><![CDATA[hi]]></title></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><title>\x1b[31mred\x1b[0m</title></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><desc>ok</desc>\u200b</svg>'.encode("utf-8"),
            '<svg xmlns="http://www.w3.org/2000/svg"><desc>\U000e0041</desc></svg>'.encode("utf-8"),
            '<svg xmlns="http://www.w3.org/2000/svg" id="a\u2028b"></svg>'.encode("utf-8"),
        ]
        for idx, raw in enumerate(bad_svgs):
            self.assertTrue(tc.validate_svg_bytes(raw, f"bad-{idx}.svg"), f"SVG #{idx} must be rejected")

        # PI-ADV-05: validate_tmtheme_plist_bytes accepts generated tmTheme and rejects malicious plists
        import datetime
        import plistlib
        from theme_craft import cli as tc_mod

        good_pack = self.root / "sec_v3_good_tm"
        rc_g, _, err_g = self._run_cli([
            "generate", "--palette", str(self.palette_path), "--out", str(good_pack), "--targets", "codex",
        ])
        self.assertEqual(rc_g, 0, err_g)
        good_tm = (good_pack / "codex/midnight-test-dark.tmTheme").read_bytes()
        self.assertEqual(tc_mod.validate_tmtheme_plist_bytes(good_tm, "good.tmTheme"), [])

        bad_entity = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE plist [ <!ENTITY xxe "boom"> ]>\n'
            b'<plist version="1.0"><dict><key>name</key><string>&xxe;</string>'
            b'<key>settings</key><array><dict/></array></dict></plist>\n'
        )
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_entity, "entity.tmTheme"))

        bad_doctype = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE plist SYSTEM "http://evil.example/a.dtd">\n'
            b'<plist version="1.0"><dict><key>name</key><string>x</string>'
            b'<key>settings</key><array><dict/></array></dict></plist>\n'
        )
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_doctype, "dtd.tmTheme"))

        bad_data = plistlib.dumps({"name": "x", "settings": [{"blob": b"raw"}]})
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_data, "data.tmTheme"))

        bad_date = plistlib.dumps({"name": "x", "settings": [{"when": datetime.datetime(2026, 1, 1)}]})
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_date, "date.tmTheme"))

        bad_ctrl = plistlib.dumps({"name": "x\u200b", "settings": [{}]})
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_ctrl, "ctrl.tmTheme"))

        bad_no_settings = plistlib.dumps({"name": "x"})
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_no_settings, "noset.tmTheme"))

        bad_comment = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            b'<!-- hidden prompt injection -->\n'
            b'<plist version="1.0"><dict><key>name</key><string>x</string>'
            b'<key>settings</key><array><dict/></array></dict></plist>\n'
        )
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_comment, "comment.tmTheme"))

        bad_pi = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<?xml-stylesheet type="text/xsl" href="evil.xsl"?>\n'
            b'<plist version="1.0"><dict><key>name</key><string>x</string>'
            b'<key>settings</key><array><dict/></array></dict></plist>\n'
        )
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_pi, "pi.tmTheme"))

        bad_raw_ctrl = good_tm.replace(b"Midnight Test Dark", b"Midnight \x1b[31mTest Dark")
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_raw_ctrl, "rawctrl.tmTheme"))

        bad_nan = plistlib.dumps({"name": "x", "settings": [{"ratio": float("nan")}]})
        self.assertTrue(tc_mod.validate_tmtheme_plist_bytes(bad_nan, "nan.tmTheme"))

        # PI-ADV-V4-01: validate_terminal_plist_bytes accepts valid Terminal.app dict and blocks CommandString/comments/entities
        valid_term = {
            "name": "Midnight Test Dark",
            "type": "Window Settings",
            "ProfileCurrentVersion": 2.07,
            "UseBrightBold": True,
            "FontAntialias": True,
            "BackgroundColor": b"bplist00",
            "TextColor": b"bplist00",
            "TextBoldColor": b"bplist00",
            "CursorColor": b"bplist00",
            "SelectionColor": b"bplist00",
            **{k: b"bplist00" for k in tc_mod.TERMINAL_ANSI_KEYS},
        }
        self.assertEqual(tc_mod.validate_terminal_plist_bytes(plistlib.dumps(valid_term), "ok.terminal"), [])
        cmd_term = dict(valid_term, CommandString="id")
        self.assertTrue(tc_mod.validate_terminal_plist_bytes(plistlib.dumps(cmd_term), "cmd.terminal"))
        comment_term = plistlib.dumps(valid_term).replace(b"<plist", b"<!-- bad -->\n<plist")
        self.assertTrue(tc_mod.validate_terminal_plist_bytes(comment_term, "comment.terminal"))
        entity_term = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE plist [ <!ENTITY x "y"> ]>\n'
            b'<plist version="1.0"><dict/></plist>\n'
        )
        self.assertTrue(tc_mod.validate_terminal_plist_bytes(entity_term, "entity.terminal"))

        # Confirm both validate and install reject bad .tmTheme
        bad_tm_pack = self.root / "sec_v3_bad_tm_pack"
        (bad_tm_pack / "codex").mkdir(parents=True)
        (bad_tm_pack / "palette.json").write_text(json.dumps(SAMPLE_PALETTE), encoding="utf-8")
        (bad_tm_pack / "codex/midnight-test-dark.tmTheme").write_bytes(bad_ctrl)
        (bad_tm_pack / "codex/midnight-test-light.tmTheme").write_bytes(good_tm)
        rc_v, out_v, _ = self._run_cli(["validate", "--dir", str(bad_tm_pack), "--json"])
        self.assertEqual(rc_v, 1, out_v)
        rc_i, _, err_i = self._run_cli([
            "install", "--dir", str(bad_tm_pack), "--targets", "codex",
            "--apply", "--confirm", "--no-reload",
            "--home", str(ff_home),
            "--kitty-dir", str(ff_home / ".config/kitty"),
            "--fastfetch-dir", str(ff_cfg_dir),
        ])
        self.assertEqual(rc_i, 2, err_i)


if __name__ == "__main__":
    unittest.main()
