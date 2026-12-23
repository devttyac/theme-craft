#!/usr/bin/env python3
"""Unit and security regression tests for theme_craft.kitty_ctl."""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from theme_craft import kitty_ctl as ctl  # noqa: E402

VALID_THEME = """
background #161925
foreground #c8d3f5
selection_background #2d3f76
selection_foreground #c8d3f5
cursor #7dcfff
url_color #73daca
active_tab_foreground #10131d
active_tab_background #7aa2f7
inactive_tab_foreground #737aa2
inactive_tab_background #1d2233
color0 #1d202f
color1 #f7768e
color2 #9ece6a
color3 #e0af68
color4 #7aa2f7
color5 #bb9af7
color6 #7dcfff
color7 #a9b1d6
color8 #636da6
color9 #ff899d
color10 #b9f27c
color11 #ffc777
color12 #8db0ff
color13 #c7a9ff
color14 #a4daff
color15 #e2e8ff
background_image none
background_image_layout cscaled
background_tint 0.55
background_opacity 0.90
background_blur 24
""".strip() + "\n"

MINI_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


class KittyThemeCtlTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self._tmp.name) / "kitty"
        self.ff = Path(self._tmp.name) / "fastfetch"
        self.themes = self.cfg / "themes"
        self.themes.mkdir(parents=True)
        self.ff.mkdir(parents=True)
        (self.themes / "midnight-slate.conf").write_text(VALID_THEME, encoding="utf-8")
        logo_path = self.themes / "midnight-slate-logo.png"
        logo_path.write_bytes(MINI_PNG)
        (self.themes / "midnight-slate-fastfetch.jsonc").write_text(
            "{\n"
            "  // JSONC comment with URL preservation\n"
            '  "$schema": "https://github.com/fastfetch-cli/fastfetch/raw/master/doc/json_schema.json",\n'
            f'  "logo": {{ "type": "kitty", "source": {json.dumps(str(logo_path))}, "width": 30, "height": 15 }},\n'
            '  "modules": ["title", "separator", "os", "colors",]\n'
            "}\n",
            encoding="utf-8",
        )
        self.orig_kitty_conf = (
            "shell /usr/bin/bash\n"
            "include themes/midnight-slate.conf\n"
            "map super+c copy_to_clipboard\n"
        )
        (self.cfg / "kitty.conf").write_text(self.orig_kitty_conf, encoding="utf-8")
        (self.ff / "config.jsonc").write_text('{"modules": ["title"]}\n', encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_wcag_contrast_math(self) -> None:
        self.assertEqual(ctl.contrast_ratio("#ffffff", "#000000"), 21.0)
        self.assertEqual(ctl.contrast_ratio("#161925", "#161925"), 1.0)
        self.assertGreaterEqual(ctl.contrast_ratio("#c8d3f5", "#161925"), 10.0)

    def test_jsonc_preserves_commas_in_strings_and_rejects_unclosed_comment(self) -> None:
        parsed = ctl.parse_jsonc(
            '{\n // line comment\n "url": "https://example.com/a//b", "fmt": "{1, } [a, ]", /* block */ "arr": [1, 2,], }\n'
        )
        self.assertEqual(parsed["url"], "https://example.com/a//b")
        self.assertEqual(parsed["fmt"], "{1, } [a, ]")
        self.assertEqual(parsed["arr"], [1, 2])
        with self.assertRaises(ctl.ThemeError):
            ctl.parse_jsonc("/* " * 5000 + "{}")

    def test_theme_id_validation_rejects_traversal(self) -> None:
        for bad in ("../evil", "a/b", "UpperCase", ".hidden", "", "a b", "x" * 70):
            with self.assertRaises(ctl.ThemeError):
                ctl.validate_theme_id(bad)
        self.assertEqual(ctl.validate_theme_id("midnight-slate_2"), "midnight-slate_2")

    def test_check_passes_valid_theme_and_fastfetch_bundle(self) -> None:
        res = ctl.audit_theme_file(self.cfg, "midnight-slate")
        self.assertTrue(res["passed"], res["errors"])
        self.assertTrue(res["fastfetch"]["present"])
        self.assertEqual(res["errors"], [])

    def test_check_rejects_malicious_kitty_directives_before_parser(self) -> None:
        for evil in (
            "geninclude /bin/sh -c id",
            "shell /bin/evil",
            "allow_remote_control yes",
            "include /etc/passwd",
        ):
            (self.themes / "evil-kitty.conf").write_text(VALID_THEME + evil + "\n", encoding="utf-8")
            with mock.patch.object(ctl, "validate_with_kitty") as m_kitty:
                res = ctl.audit_theme_file(self.cfg, "evil-kitty")
                self.assertFalse(res["passed"], evil)
                self.assertTrue(any("disallowed directive" in e for e in res["errors"]))
                m_kitty.assert_not_called()

    def test_check_rejects_fastfetch_command_and_command_raw_before_exec(self) -> None:
        (self.themes / "midnight-slate-fastfetch.jsonc").write_text(
            json.dumps({"modules": [{"type": "command", "text": "id"}]}), encoding="utf-8"
        )
        with mock.patch.object(ctl, "validate_with_fastfetch") as m_ff:
            res = ctl.audit_theme_file(self.cfg, "midnight-slate")
            self.assertFalse(res["passed"])
            self.assertTrue(any("Disallowed Fastfetch module" in e for e in res["errors"]))
            m_ff.assert_not_called()

        (self.themes / "midnight-slate-fastfetch.jsonc").write_text(
            json.dumps({"logo": {"type": "command-raw", "source": "id"}, "modules": ["title"]}),
            encoding="utf-8",
        )
        with mock.patch.object(ctl, "validate_with_fastfetch") as m_ff:
            res = ctl.audit_theme_file(self.cfg, "midnight-slate")
            self.assertFalse(res["passed"])
            self.assertTrue(any("Disallowed Fastfetch logo.type" in e for e in res["errors"]))
            m_ff.assert_not_called()

        # String-shorthand external path must also be refused before exec (D4-07)
        ext_txt = Path(self._tmp.name) / "outside_logo.txt"
        ext_txt.write_text("secret", encoding="utf-8")
        (self.themes / "midnight-slate-fastfetch.jsonc").write_text(
            json.dumps({"logo": str(ext_txt), "modules": ["title"]}),
            encoding="utf-8",
        )
        with mock.patch.object(ctl, "validate_with_fastfetch") as m_ff:
            res = ctl.audit_theme_file(self.cfg, "midnight-slate")
            self.assertFalse(res["passed"])
            self.assertTrue(any("escapes" in e for e in res["errors"]))
            m_ff.assert_not_called()

    def test_check_allows_ascii_file_fastfetch_logo(self) -> None:
        ascii_logo = self.themes / "midnight-slate-logo.txt"
        ascii_logo.write_text("  /\\\n /__\\\n", encoding="utf-8")
        (self.themes / "midnight-slate-fastfetch.jsonc").write_text(
            json.dumps(
                {"logo": {"type": "file", "source": str(ascii_logo)}, "modules": ["title", "os"]}
            ),
            encoding="utf-8",
        )
        res = ctl.audit_theme_file(self.cfg, "midnight-slate")
        self.assertTrue(res["passed"], res["errors"])

    def test_check_fails_missing_fastfetch_logo_and_low_contrast(self) -> None:
        (self.themes / "midnight-slate-logo.png").unlink()
        res = ctl.audit_theme_file(self.cfg, "midnight-slate")
        self.assertFalse(res["passed"])
        self.assertTrue(any("logo.source" in e for e in res["errors"]))

        bad = VALID_THEME.replace("foreground #c8d3f5", "foreground #222638")
        (self.themes / "low-contrast.conf").write_text(bad, encoding="utf-8")
        res2 = ctl.audit_theme_file(self.cfg, "low-contrast")
        self.assertFalse(res2["passed"])
        self.assertTrue(any("WCAG AA failure" in e for e in res2["errors"]))

    def test_symlink_theme_and_dangling_backup_refused(self) -> None:
        outside = Path(self._tmp.name) / "outside.conf"
        outside.write_text(VALID_THEME, encoding="utf-8")
        os.symlink(outside, self.themes / "sneaky.conf")
        with self.assertRaises(ctl.ThemeError):
            ctl.audit_theme_file(self.cfg, "sneaky")

        # Dangling symlink at predicted backup path must never be followed
        pwn = Path(self._tmp.name) / "pwned.txt"
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        os.symlink(pwn, self.cfg / f"kitty.conf.bak-{stamp}")
        bkp = ctl.write_exclusive_backup(self.cfg / "kitty.conf", "safe content\n")
        self.assertFalse(pwn.exists())
        self.assertTrue(bkp.is_file() and not bkp.is_symlink())

    def test_tune_rejects_external_image_and_newline_injection_and_handles_duplicates(self) -> None:
        ext_img = Path(self._tmp.name) / "external.png"
        ext_img.write_bytes(MINI_PNG)
        # External image rejected without --allow-external-image
        rc_ext = ctl.main(["--config-dir", str(self.cfg), "tune", "midnight-slate", "--image", str(ext_img)])
        self.assertEqual(rc_ext, 1)
        # Accepted when explicitly opted in
        rc_ok = ctl.main(
            [
                "--config-dir",
                str(self.cfg),
                "tune",
                "midnight-slate",
                "--image",
                str(ext_img),
                "--allow-external-image",
            ]
        )
        self.assertEqual(rc_ok, 0)
        # Newline directive injection rejected
        rc_nl = ctl.main(
            [
                "--config-dir",
                str(self.cfg),
                "tune",
                "midnight-slate",
                "--image",
                "none\nallow_remote_control yes",
            ]
        )
        self.assertEqual(rc_nl, 1)

        # Duplicate directives: last occurrence updated
        (self.themes / "midnight-slate.conf").write_text(
            VALID_THEME + "background_tint 0.90\n", encoding="utf-8"
        )
        rc_dup = ctl.main(["--config-dir", str(self.cfg), "tune", "midnight-slate", "--tint", "0.40"])
        self.assertEqual(rc_dup, 0)
        kv = ctl.parse_kitty_conf_kv((self.themes / "midnight-slate.conf").read_text(encoding="utf-8"))
        self.assertEqual(kv["background_tint"], "0.40")

    def test_tune_require_kitty_fails_when_kitty_missing(self) -> None:
        import io
        from contextlib import redirect_stderr

        buf = io.StringIO()
        with mock.patch("shutil.which", return_value=None), redirect_stderr(buf):
            rc = ctl.main(
                [
                    "--config-dir",
                    str(self.cfg),
                    "tune",
                    "midnight-slate",
                    "--tint",
                    "0.40",
                    "--require-kitty",
                ]
            )
        self.assertEqual(rc, 1)
        self.assertIn("kitty binary not found", buf.getvalue())

    def test_apply_preserves_0600_mode_syncs_fastfetch_and_reverts_both(self) -> None:
        os.chmod(self.cfg / "kitty.conf", 0o600)
        rc = ctl.main(
            [
                "apply",
                "midnight-slate",
                "--config-dir",
                str(self.cfg),
                "--fastfetch-dir",
                str(self.ff),
                "--json",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(stat.S_IMODE((self.cfg / "kitty.conf").stat().st_mode), 0o600)
        self.assertIn("midnight-slate-logo.png", (self.ff / "config.jsonc").read_text(encoding="utf-8"))
        self.assertIn("map super+c copy_to_clipboard", (self.cfg / "kitty.conf").read_text(encoding="utf-8"))

        rc2 = ctl.main(
            [
                "revert",
                "--revert-fastfetch",
                "--config-dir",
                str(self.cfg),
                "--fastfetch-dir",
                str(self.ff),
            ]
        )
        self.assertEqual(rc2, 0)
        self.assertEqual((self.cfg / "kitty.conf").read_text(encoding="utf-8"), self.orig_kitty_conf)
        self.assertEqual((self.ff / "config.jsonc").read_text(encoding="utf-8"), '{"modules": ["title"]}\n')

    def test_post_subcommand_flags_list_and_current(self) -> None:
        p_list = subprocess.run(
            [
                sys.executable,
                str(SRC_DIR / "theme_craft" / "kitty_ctl.py"),
                "list",
                "--config-dir",
                str(self.cfg),
                "--fastfetch-dir",
                str(self.ff),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        list_data = json.loads(p_list.stdout)
        self.assertEqual(list_data["active_theme"], "midnight-slate")
        self.assertTrue(list_data["themes"][0]["has_fastfetch"])

        p_cur = subprocess.run(
            [
                sys.executable,
                str(SRC_DIR / "theme_craft" / "kitty_ctl.py"),
                "current",
                "--config-dir",
                str(self.cfg),
                "--fastfetch-dir",
                str(self.ff),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cur_data = json.loads(p_cur.stdout)
        self.assertEqual(cur_data["active_theme"], "midnight-slate")
        self.assertFalse(cur_data["fastfetch"]["synced_with_theme"])

    def test_auto_logo_source_rejects_bare_filename_with_dot_or_special_chars(self) -> None:
        _, errs1, _ = ctl.validate_fastfetch_parsed_object(
            {"logo": {"type": "auto", "source": "secret.txt"}, "modules": ["title"]},
            self.cfg,
        )
        self.assertTrue(errs1, "Expected bare filename with dot to be validated & rejected")
        _, errs2, _ = ctl.validate_fastfetch_parsed_object(
            {"logo": {"type": "auto", "source": "bad$name"}, "modules": ["title"]},
            self.cfg,
        )
        self.assertTrue(errs2, "Expected special chars in auto logo.source to be rejected")
        _, errs3, _ = ctl.validate_fastfetch_parsed_object(
            {"logo": {"type": "auto", "source": "macos"}, "modules": ["title"]},
            self.cfg,
        )
        self.assertEqual(errs3, [])
        _, errs4, _ = ctl.validate_fastfetch_parsed_object(
            {"logo": "secret.txt", "modules": ["title"]},
            self.cfg,
        )
        self.assertTrue(errs4, "Expected string logo bare filename with dot to be rejected")
        with self.assertRaises(ctl.ThemeError):
            ctl.parse_jsonc('{"x": NaN}')

    def test_revert_dry_run_skips_kitty_parser_on_geninclude_backup(self) -> None:
        bak = self.cfg / "kitty.conf.bak-20261223-120000"
        bak.write_text("geninclude echo pwned\ninclude /tmp/other.conf\n", encoding="utf-8")
        with mock.patch.object(ctl.shutil, "which", return_value="/usr/bin/kitty"), mock.patch.object(
            ctl, "validate_with_kitty"
        ) as mock_val:
            args = ctl.build_parser().parse_args(
                [
                    "revert",
                    "--backup",
                    bak.name,
                    "--dry-run",
                    "--config-dir",
                    str(self.cfg),
                    "--fastfetch-dir",
                    str(self.ff),
                ]
            )
            res = ctl.cmd_revert(args)
        self.assertEqual(res["stage_validation"]["status"], "skipped")
        self.assertIn("include/geninclude", res["stage_validation"]["detail"])
        mock_val.assert_not_called()

    def test_apply_dry_run_skips_kitty_parser_on_geninclude_kitty_conf(self) -> None:
        (self.cfg / "kitty.conf").write_text(
            "geninclude echo pwned\ninclude themes/midnight-slate.conf\n", encoding="utf-8"
        )
        with mock.patch.object(ctl.shutil, "which", return_value="/usr/bin/kitty"), mock.patch.object(
            ctl,
            "audit_theme_file",
            return_value={"passed": True, "errors": [], "warnings": [], "_fastfetch_text": None},
        ), mock.patch.object(ctl, "validate_with_kitty") as mock_val:
            args = ctl.build_parser().parse_args(
                [
                    "apply",
                    "midnight-slate",
                    "--dry-run",
                    "--no-fastfetch",
                    "--config-dir",
                    str(self.cfg),
                    "--fastfetch-dir",
                    str(self.ff),
                ]
            )
            res = ctl.cmd_apply(args)
        self.assertEqual(res["stage_validation"]["status"], "skipped")
        self.assertIn("unmanaged include/geninclude", res["stage_validation"]["detail"])
        mock_val.assert_not_called()

    def test_bom_prefix_directive_and_non_string_logo_source(self) -> None:
        _, entries, errs = ctl.parse_kitty_conf_directives("\ufeffgeninclude echo pwned\n")
        self.assertEqual(errs, [])
        self.assertEqual(entries[0][1], "geninclude")
        self.assertTrue(ctl._kitty_conf_has_unsafe_directives("\ufeffgeninclude echo pwned\n"))
        _, ff_errs, _ = ctl.validate_fastfetch_parsed_object(
            {"logo": {"type": "builtin", "source": 123}, "modules": ["title"]},
            self.cfg,
        )
        self.assertTrue(any("logo.source must be a string" in e for e in ff_errs), ff_errs)


if __name__ == "__main__":
    unittest.main()
