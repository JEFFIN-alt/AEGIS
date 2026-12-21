"""Targeted regression tests for Project Health scanners and audit fixes."""
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.guardian import Policy
from aegis.guardian_v2 import GuardianV2
from aegis.tasks.engine import TaskEngine
from aegis.tasks.store import TaskStore
from aegis.workflows import project_health


ROOT = Path(__file__).resolve().parents[1]

# Build synthetic dummy credentials at runtime so static scanners do not treat
# the test source itself as holding literal credentials.
FAKE_GH_HIGH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
FAKE_SK_HIGH = "sk-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz123456"
FAKE_SK_SHORT = "sk-" + "short12345678"
FAKE_GOOGLE_HIGH = "AIza" + "SyB1c2D3e4F5g6H7i8J9k0L1m2N3o4P5q6R"
FAKE_PEM_HEADER = "-----BEGIN " + "RSA PRIVATE KEY-----"
FAKE_PASSWORD_HIGH = "S3cur3!" + "P@ssw0rd#2026"
FAKE_TOKEN_HIGH = "t0k3n_" + "X9y8Z7w6V5u4T3s2!"


class TestSecretScannerAccuracy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()

    def test_detects_high_confidence_dummy_credentials_and_redacts_values(self):
        cfg = self.root / "app_config.py"
        cfg.write_text(
            "\n".join([
                f'GH = "{FAKE_GH_HIGH}"',
                f'OPENAI = "{FAKE_SK_HIGH}"',
                f'MAPS = "{FAKE_GOOGLE_HIGH}"',
                f'KEY = "{FAKE_PEM_HEADER}"',
                f'db_password = "{FAKE_PASSWORD_HIGH}"',
                f'api_token = "{FAKE_TOKEN_HIGH}"',
            ]) + "\n",
            encoding="utf-8",
        )
        result = project_health.scan_secrets(self.root)
        evidence = result["evidence"]
        self.assertEqual(result["status"], "warning")
        self.assertGreaterEqual(evidence["high_confidence_count"], 6)
        self.assertEqual(evidence["test_fixture_count"], 0)
        pattern_ids = {m["pattern_id"] for m in evidence["high_confidence_matches"]}
        self.assertTrue(
            {"GITHUB_PAT", "SK_PREFIX", "GOOGLE_API", "PRIVATE_KEY",
             "PASSWORD_ASSIGNMENT", "TOKEN_ASSIGNMENT"}.issubset(pattern_ids)
        )
        for item in evidence["matches"]:
            self.assertTrue(set(item) <= {"path", "line", "pattern_id"})

        json_report = project_health.build_report_json("ws", "t1", [result])
        txt_report = project_health.build_report_text("ws", "t1", [result])
        for blob in (str(evidence), result["message"], json_report, txt_report):
            for secret in (
                FAKE_GH_HIGH, FAKE_SK_HIGH, FAKE_GOOGLE_HIGH,
                FAKE_PEM_HEADER, FAKE_PASSWORD_HIGH, FAKE_TOKEN_HIGH,
            ):
                self.assertNotIn(secret, blob)

    def test_ignores_harmless_env_access_placeholders_and_non_secret_prefixes(self):
        code = self.root / "settings.py"
        code.write_text(
            "\n".join([
                "import os",
                'token = os.getenv("AEGIS_TOKEN")',
                'api_token = os.environ.get("API_TOKEN", "")',
                'password = os.environ["DB_PASSWORD"]',
                'db_password = ""',
                "auth_token = None",
                'token = request.headers.get("Authorization")',
                'password = input("Enter password: ")',
                'token = "<your-token-here>"',
                'password = "${DB_PASSWORD}"',
                'api_token = "{{ secret_token }}"',
                'password = "changeme"',
                'token = "your-token-here"',
                'token = "placeholder"',
                'token = "xxxxxxxxxxxxxxxx"',
                'note = "task-123 disk-456 risk-assessment ask-question"',
            ]) + "\n",
            encoding="utf-8",
        )
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"]["count"], 0)
        self.assertEqual(result["evidence"]["matches"], [])

    def test_placeholder_prefix_words_do_not_hide_real_credentials(self):
        code = self.root / "prod.py"
        code.write_text(
            "\n".join([
                'db_password = "mySecretProductionPassword123"',
                'api_token = "exampleCorpLiveToken99887766"',
                'password = "yourOrgRealPassword9911"',
                'password = "noneShallPass2026"',
                'password = "nullbyte987654321"',
                'api_token = "sample1234567890abcd"',
            ]) + "\n",
            encoding="utf-8",
        )
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["count"], 6)
        self.assertGreaterEqual(result["evidence"]["high_confidence_count"], 4)

    def test_same_line_re_compile_does_not_bypass_secret_detection(self):
        code = self.root / "bypass.py"
        code.write_text(
            "\n".join([
                f'x = re.compile(r"a"); TOKEN = "{FAKE_GH_HIGH}"',
                f'SECRET_TOKEN = "{FAKE_GH_HIGH}"  # re.compile(',
            ]) + "\n",
            encoding="utf-8",
        )
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["high_confidence_count"], 2)
        self.assertNotIn(FAKE_GH_HIGH, str(result["evidence"]))

    def test_avoids_scanner_implementation_self_matches(self):
        src = ROOT / "aegis" / "workflows" / "project_health.py"
        target_dir = self.root / "aegis" / "workflows"
        target_dir.mkdir(parents=True)
        shutil.copy2(src, target_dir / "project_health.py")
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"]["count"], 0)
        self.assertEqual(result["evidence"]["scan_warnings"], [])

    def test_oversized_file_chunked_scan_and_size_cap_warning(self):
        pad = ("# padding line 1234567890\n" * 2800)  # > 64 KiB
        big = self.root / "big.py"
        big.write_text(pad + f'PROD = "{FAKE_GH_HIGH}"\n', encoding="utf-8")
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["high_confidence_count"], 1)
        expected_line = pad.count("\n") + 1
        self.assertEqual(result["evidence"]["high_confidence_matches"][0]["line"], expected_line)

        # Exceeding MAX_SECRET_SCAN_BYTES must emit a size_cap warning.
        with patch.object(project_health, "MAX_SECRET_SCAN_BYTES", 4096):
            capped = project_health.scan_secrets(self.root)
        self.assertTrue(
            any(w["reason"] == "size_cap" and w["path"] == "big.py"
                for w in capped["evidence"]["scan_warnings"])
        )

    def test_production_file_named_test_runner_is_not_downgraded(self):
        src_dir = self.root / "src"
        src_dir.mkdir()
        (src_dir / "test_runner.py").write_text(
            f'API = "{FAKE_GH_HIGH}"\n', encoding="utf-8"
        )
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["high_confidence_count"], 1)
        self.assertEqual(result["evidence"]["test_fixture_count"], 0)

    def test_test_fixtures_downgraded_to_heuristic_not_ignored(self):
        tests_dir = self.root / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_auth.py").write_text(
            f'DUMMY = "{FAKE_GH_HIGH}"\n', encoding="utf-8"
        )
        result = project_health.scan_secrets(self.root)
        evidence = result["evidence"]
        self.assertEqual(result["status"], "info")
        self.assertEqual(evidence["count"], 1)
        self.assertEqual(evidence["high_confidence_count"], 0)
        self.assertEqual(evidence["heuristic_count"], 1)
        self.assertEqual(evidence["test_fixture_count"], 1)
        self.assertNotIn(FAKE_GH_HIGH, str(evidence))

    def test_match_cap_prioritizes_high_confidence_over_test_fixtures(self):
        tests_dir = self.root / "tests"
        tests_dir.mkdir()
        for idx in range(205):
            (tests_dir / f"test_{idx:03d}.py").write_text(
                f'X = "{FAKE_GH_HIGH}"\n', encoding="utf-8"
            )
        prod_dir = self.root / "z_prod"
        prod_dir.mkdir()
        (prod_dir / "prod.py").write_text(
            f'PROD = "{FAKE_GH_HIGH}"\n', encoding="utf-8"
        )
        result = project_health.scan_secrets(self.root)
        ev = result["evidence"]
        self.assertEqual(result["status"], "warning")
        self.assertEqual(ev["high_confidence_count"], 1)
        self.assertEqual(ev["matches"][0]["path"], "z_prod/prod.py")
        self.assertTrue(ev["truncated"])
        self.assertTrue(
            any(w["reason"] == "heuristic_match_cap" for w in ev["scan_warnings"])
        )

    def test_heuristic_prefix_does_not_suppress_password_on_same_line(self):
        (self.root / "app.py").write_text(
            f'a = "{FAKE_SK_SHORT}"; db_password = "{FAKE_PASSWORD_HIGH}"\n',
            encoding="utf-8",
        )
        result = project_health.scan_secrets(self.root)
        pids = {m["pattern_id"] for m in result["evidence"]["matches"]}
        self.assertIn("SK_PREFIX", pids)
        self.assertIn("PASSWORD_ASSIGNMENT", pids)
        self.assertEqual(result["evidence"]["high_confidence_count"], 1)

    def test_unquoted_env_assignments_detected_and_redacted(self):
        (self.root / "deploy.sh").write_text(
            f"DB_PASSWORD={FAKE_PASSWORD_HIGH}\n"
            f"export API_TOKEN={FAKE_TOKEN_HIGH}\n"
            "API_TOKEN=$EXISTING_TOKEN\n",
            encoding="utf-8",
        )
        result = project_health.scan_secrets(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["high_confidence_count"], 2)
        self.assertNotIn(FAKE_PASSWORD_HIGH, str(result["evidence"]))
        self.assertNotIn(FAKE_TOKEN_HIGH, str(result["evidence"]))

    def test_sensitive_file_exclusions_and_example_template_still_scanned(self):
        for name in (".env.local", ".env.production", "id_ed25519", "id_ecdsa", "secrets.json"):
            (self.root / name).write_text(f'TOKEN = "{FAKE_GH_HIGH}"\n', encoding="utf-8")
        (self.root / ".env.example").write_text(f'API_TOKEN={FAKE_TOKEN_HIGH}\n', encoding="utf-8")

        result = project_health.scan_secrets(self.root)
        ev = result["evidence"]
        match_paths = {m["path"] for m in ev["matches"]}
        self.assertEqual(match_paths, {".env.example"})
        for excluded in (".env.local", ".env.production", "id_ed25519", "id_ecdsa", "secrets.json"):
            self.assertIn(excluded, ev["excluded_sensitive_files"])
        self.assertNotIn(FAKE_GH_HIGH, str(ev))
        self.assertNotIn(FAKE_TOKEN_HIGH, str(ev))

    def test_utf16_scanned_and_invalid_encoding_warns(self):
        (self.root / "cfg.ini").write_bytes(f'db_password = "{FAKE_PASSWORD_HIGH}"\n'.encode("utf-16"))
        (self.root / "bad.txt").write_bytes(b"\x80\x81\x82notutf8")
        result = project_health.scan_secrets(self.root)
        self.assertTrue(any(m["path"] == "cfg.ini" for m in result["evidence"]["matches"]))
        self.assertTrue(
            any(w["path"] == "bad.txt" and w["reason"] == "decode_failed"
                for w in result["evidence"]["scan_warnings"])
        )

    def test_text_file_cap_emits_warning(self):
        for idx in range(4):
            (self.root / f"f{idx}.txt").write_text("clean\n", encoding="utf-8")
        with patch.object(project_health, "MAX_TEXT_FILES", 2):
            result = project_health.scan_secrets(self.root)
        self.assertTrue(result["evidence"]["truncated"])
        self.assertTrue(
            any(w["reason"] == "text_file_cap" for w in result["evidence"]["scan_warnings"])
        )

    def test_utf8_multibyte_split_at_64k_boundary_preserves_scanning(self):
        target = self.root / "utf8_split.txt"
        content = ("a" * 65535) + "é" + "\n" + f'KEY = "{FAKE_GH_HIGH}"\n'
        target.write_bytes(content.encode("utf-8"))
        result = project_health.scan_secrets(self.root)
        ev = result["evidence"]
        self.assertEqual(result["status"], "warning")
        self.assertEqual(ev["high_confidence_count"], 1)
        self.assertEqual(ev["high_confidence_matches"][0]["line"], 2)
        self.assertFalse(any(w["reason"] == "decode_failed" for w in ev["scan_warnings"]))

    def test_chunk_spanning_token_promoted_from_heuristic_to_high_confidence(self):
        for offset in (20, 30):
            with self.subTest(offset=offset):
                target = self.root / f"span_{offset}.txt"
                target.write_bytes((b"a" * (65536 - offset)) + b" " + FAKE_GH_HIGH.encode("utf-8") + b"\n")
                result = project_health.scan_secrets(self.root)
                target.unlink()
                ev = result["evidence"]
                self.assertEqual(ev["high_confidence_count"], 1)
                self.assertEqual(ev["heuristic_count"], 0)
                self.assertEqual(ev["count"], 1)
                self.assertEqual(ev["high_confidence_matches"][0]["line"], 1)

    def test_heuristic_cap_warning_deduplicated_and_does_not_crowd_out_size_cap(self):
        tests_dir = self.root / "tests"
        tests_dir.mkdir()
        for idx in range(250):
            (tests_dir / f"test_{idx:03d}.py").write_text(f'X = "{FAKE_GH_HIGH}"\n', encoding="utf-8")
        (self.root / "z_large.txt").write_text(("x" * 1024) + "\n", encoding="utf-8")
        with patch.object(project_health, "MAX_SECRET_SCAN_BYTES", 512):
            result = project_health.scan_secrets(self.root)
        warns = result["evidence"]["scan_warnings"]
        cap_warns = [w for w in warns if w["reason"] == "heuristic_match_cap"]
        self.assertEqual(len(cap_warns), 1)
        self.assertTrue(any(w["reason"] == "size_cap" and w["path"] == "z_large.txt" for w in warns))

    def test_credentials_source_files_scanned_while_stores_excluded(self):
        src_dir = self.root / "src"
        src_dir.mkdir()
        for name in ("credentials_manager.py", "credentials.py", "credentials_service.ts", "credentials.go"):
            (src_dir / name).write_text(f'KEY = "{FAKE_GH_HIGH}"\n', encoding="utf-8")
        for store_name in ("credentials", "credentials.json", "credentials.yaml", ".env.local", ".env.production", "id_ed25519", "id_ecdsa", "secrets.json"):
            (self.root / store_name).write_text(f'KEY = "{FAKE_GH_HIGH}"\n', encoding="utf-8")
        (self.root / ".env.example").write_text(f'API_TOKEN={FAKE_TOKEN_HIGH}\n', encoding="utf-8")

        result = project_health.scan_secrets(self.root)
        ev = result["evidence"]
        match_paths = {m["path"] for m in ev["matches"]}
        for expected in (
            "src/credentials_manager.py",
            "src/credentials.py",
            "src/credentials_service.ts",
            "src/credentials.go",
            ".env.example",
        ):
            self.assertIn(expected, match_paths)
        for excluded in ("credentials", "credentials.json", "credentials.yaml", ".env.local", ".env.production", "id_ed25519", "id_ecdsa", "secrets.json"):
            self.assertIn(excluded, ev["excluded_sensitive_files"])
            self.assertNotIn(excluded, match_paths)
        self.assertNotIn(FAKE_GH_HIGH, str(ev))
        self.assertNotIn(FAKE_TOKEN_HIGH, str(ev))


class TestDependencyScannerAccuracy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / ".github" / "workflows").mkdir(parents=True)

    def test_broad_manifest_with_clean_lockfile_used_by_ci(self):
        (self.root / "requirements.txt").write_text(
            "fastapi>=0.115,<1\npydantic>=2,<3\n# comment\n",
            encoding="utf-8",
        )
        (self.root / "requirements.lock").write_text(
            "fastapi==0.168.0 \\\n    --hash=sha256:deadbeef\npydantic==2.14.4\n",
            encoding="utf-8",
        )
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - run: python -m pip install -r requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        ev = result["evidence"]
        self.assertEqual(result["status"], "ok")
        self.assertTrue(ev["has_lockfile"])
        self.assertEqual(ev["requirements_files"], ["requirements.txt"])
        self.assertEqual(ev["lockfiles"], ["requirements.lock"])
        self.assertEqual(ev["ci_installed_files"], ["requirements.lock"])
        self.assertTrue(ev["ci_uses_lockfile"])
        self.assertEqual(ev["exact_pin_count"], 0)
        self.assertEqual(ev["broad_range_count"], 2)
        self.assertEqual(ev["lockfile_exact_pin_count"], 2)
        self.assertEqual(ev["lockfile_broad_range_count"], 0)
        self.assertEqual(ev["advisory_unpinned"], [])
        self.assertIn("does not guarantee vulnerability-free", result["message"].lower())

    def test_empty_lockfile_is_warning_not_ok(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("# empty\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  test:\n    steps:\n      - run: pip install -r requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertFalse(result["evidence"]["ci_uses_lockfile"])
        self.assertEqual(result["evidence"]["empty_lockfiles"], ["requirements.lock"])

    def test_echo_pip_install_does_not_claim_lockfile_used(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  test:\n    steps:\n      - run: echo pip install -r requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertFalse(result["evidence"]["ci_uses_lockfile"])
        self.assertEqual(result["evidence"]["ci_installed_files"], [])

    def test_extra_unpinned_package_alongside_lockfile_warns(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  test:\n    steps:\n"
            "      - run: pip install -r requirements.lock && pip install requests\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertFalse(result["evidence"]["ci_uses_lockfile"])
        self.assertTrue(result["evidence"]["ci_non_lockfile_installs"])

    def test_multiple_workflows_with_pip_install_dot_warns(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  t:\n    steps:\n      - run: pip install -r requirements.lock\n",
            encoding="utf-8",
        )
        (self.root / ".github" / "workflows" / "release.yml").write_text(
            "name: Rel\njobs:\n  r:\n    steps:\n      - run: pip install .\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertFalse(result["evidence"]["ci_uses_lockfile"])
        self.assertTrue(result["evidence"]["ci_non_lockfile_installs"])

    def test_disabled_step_does_not_claim_lockfile_used(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  t:\n    steps:\n"
            "      - if: false\n        run: pip install -r requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertFalse(result["evidence"]["ci_uses_lockfile"])

    def test_multiline_pip_install_recognized(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  t:\n    steps:\n"
            "      - name: Install\n"
            "        run: |\n"
            "          pip install \\\n"
            "            -r requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["evidence"]["ci_uses_lockfile"])

    def test_constraint_flag_recorded_separately(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  t:\n    steps:\n"
            "      - run: pip install -r requirements.txt -c requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        ev = result["evidence"]
        self.assertEqual(ev["ci_constraint_files"], ["requirements.lock"])
        self.assertFalse(ev["ci_uses_lockfile"])
        self.assertEqual(result["status"], "warning")

    def test_unsupported_dependency_formats_do_not_report_ok(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\ndependencies = ["fastapi>=0.115"]\n', encoding="utf-8"
        )
        (self.root / "poetry.lock").write_text("[[package]]\nname = 'fastapi'\n", encoding="utf-8")
        (self.root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        result = project_health.scan_dependencies(self.root)
        self.assertEqual(result["status"], "info")
        self.assertIn("pyproject.toml", result["evidence"]["unsupported_formats"])
        self.assertIn("poetry.lock", result["evidence"]["unsupported_formats"])
        self.assertIn("uv.lock", result["evidence"]["unsupported_formats"])
        self.assertIn("not checked", result["message"].lower())

    def test_ci_bypass_wrappers_and_alt_package_managers_fail_conservatively(self):
        bypass_commands = [
            'pip install -r requirements.lock && bash -c "pip install requests"',
            "pip install -r requirements.lock && if true; then pip install requests; fi",
            "pip install -r requirements.lock && (pip install requests)",
            "pip install -r requirements.lock && sudo pip install requests",
            "pip install -r requirements.lock && uv pip install requests",
            "pip install -r requirements.lock && poetry install",
            "pip install -r requirements.lock && npm install",
            "pip install -r requirements.lock && env PIP_NO_CACHE_DIR=1 pip install requests",
            "pip install -r requirements.lock && exec pip install requests",
            "pip install -r requirements.lock && command pip install requests",
            "pip install -r requirements.lock && /usr/bin/pip install requests",
            "pip install -r requirements.lock && /usr/bin/pip3 install requests",
            "pip install -r requirements.lock && python -u -m pip install requests",
            "pip install -r requirements.lock && if ! pip install requests; then echo fail; fi",
            'pip install -r requirements.lock && bash -c "$DYNAMIC_CMD"',
        ]
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        for cmd in bypass_commands:
            with self.subTest(cmd=cmd):
                (self.root / ".github" / "workflows" / "ci.yml").write_text(
                    "name: CI\njobs:\n  t:\n    steps:\n"
                    f"      - run: {cmd}\n",
                    encoding="utf-8",
                )
                result = project_health.scan_dependencies(self.root)
                self.assertEqual(result["status"], "warning", cmd)
                self.assertFalse(result["evidence"]["ci_uses_lockfile"], cmd)
                if "$DYNAMIC_CMD" in cmd:
                    self.assertTrue(result["evidence"]["ci_incomplete_analysis"])

    def test_ci_valid_lockfile_install_forms_recognized(self):
        valid_commands = [
            "pip install --upgrade pip && pip install -r requirements.lock",
            "pip install -rrequirements.lock",
            "PIP_NO_CACHE_DIR=1 pip install -r requirements.lock",
            "env PIP_NO_CACHE_DIR=1 pip install -r requirements.lock",
            "exec pip install -r requirements.lock",
            "command pip install -r requirements.lock",
            "/usr/bin/pip install -r requirements.lock",
            "python -u -m pip install -r requirements.lock",
            "sudo pip install -r requirements.lock",
        ]
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        for cmd in valid_commands:
            with self.subTest(cmd=cmd):
                (self.root / ".github" / "workflows" / "ci.yml").write_text(
                    "name: CI\njobs:\n  t:\n    steps:\n"
                    f"      - run: {cmd}\n",
                    encoding="utf-8",
                )
                result = project_health.scan_dependencies(self.root)
                self.assertEqual(result["status"], "ok", cmd)
                self.assertTrue(result["evidence"]["ci_uses_lockfile"], cmd)

    def test_unchecked_unsupported_format_mentioned_alongside_supported_files(self):
        (self.root / "requirements.txt").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / "poetry.lock").write_text("[[package]]\nname = 'fastapi'\n", encoding="utf-8")
        result = project_health.scan_dependencies(self.root)
        self.assertIn("poetry.lock", result["evidence"]["unsupported_formats"])
        self.assertIn("poetry.lock", result["message"])
        self.assertIn("unchecked", result["message"].lower())

    def test_lockfile_exists_but_ci_installs_broad_manifest_warns(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115,<1\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - run: pip install -r requirements.txt\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        ev = result["evidence"]
        self.assertEqual(result["status"], "warning")
        self.assertTrue(ev["has_lockfile"])
        self.assertEqual(ev["ci_installed_files"], ["requirements.txt"])
        self.assertFalse(ev["ci_uses_lockfile"])
        self.assertEqual(len(ev["advisory_unpinned"]), 1)

    def test_lockfile_with_broad_range_warns(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text(
            "fastapi==0.168.0\npydantic>=2,<3\n", encoding="utf-8"
        )
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - run: pip install -r requirements.lock\n",
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        ev = result["evidence"]
        self.assertEqual(result["status"], "warning")
        self.assertEqual(ev["lockfile_exact_pin_count"], 1)
        self.assertEqual(ev["lockfile_broad_range_count"], 1)

    def test_symlinked_lockfile_is_excluded(self):
        (self.root / "requirements.txt").write_text("fastapi>=0.115\n", encoding="utf-8")
        (self.root / "requirements.lock").write_text("fastapi==0.168.0\n", encoding="utf-8")
        with patch.object(Path, "is_symlink", autospec=True,
                          side_effect=lambda p: p.name == "requirements.lock"):
            result = project_health.scan_dependencies(self.root)
        self.assertFalse(result["evidence"]["has_lockfile"])
        self.assertEqual(result["status"], "warning")
        self.assertTrue(
            any(w["reason"] == "linked_or_escape" for w in result["evidence"]["walk_warnings"])
        )

    def test_valid_package_json_via_public_scan_dependencies(self):
        (self.root / "package.json").write_text(
            '{"name": "demo", "dependencies": {"lodash": "^4.17.21"}, '
            '"devDependencies": {"eslint": "^9.0.0", "vitest": "^2.0.0"}}\n',
            encoding="utf-8",
        )
        result = project_health.scan_dependencies(self.root)
        ev = result["evidence"]
        self.assertEqual(result["status"], "info")
        self.assertIn("package.json", ev["unsupported_formats"])
        self.assertIn("package.json", ev["manifests"])
        self.assertEqual(ev["count"], 3)
        self.assertFalse(ev["ci_uses_lockfile"])
        self.assertIn("not checked", result["message"].lower())
        entry = next(item for item in ev["by_file"] if item["path"] == "package.json")
        self.assertEqual(entry["kind"], "manifest_unsupported")
        self.assertEqual(entry["requirement_count"], 3)
        self.assertEqual(entry["exact_pin_count"], 0)
        self.assertEqual(entry["broad_range_count"], 0)

    def test_malformed_and_unexpected_shape_package_json_do_not_crash(self):
        cases = (
            ("invalid_syntax", "{not valid json"),
            ("empty_file", ""),
            ("top_level_array", '["lodash"]'),
            ("top_level_null", "null"),
            ("null_dep_sections", '{"dependencies": null, "devDependencies": null}'),
            ("non_mapping_dep_sections", '{"dependencies": ["lodash"], "devDependencies": 42}'),
        )
        for label, payload in cases:
            with self.subTest(case=label):
                case_root = Path(self.tmp.name) / f"pkg_{label}"
                case_root.mkdir()
                (case_root / "package.json").write_text(payload, encoding="utf-8")
                result = project_health.scan_dependencies(case_root)
                ev = result["evidence"]
                self.assertEqual(result["status"], "info")
                self.assertIn("package.json", ev["unsupported_formats"])
                self.assertEqual(ev["count"], 0)
                self.assertIn("not checked", result["message"].lower())
                entry = next(item for item in ev["by_file"] if item["path"] == "package.json")
                self.assertEqual(entry["kind"], "manifest_unsupported")
                self.assertEqual(entry["requirement_count"], 0)


class TestCIPermissionsScannerAccuracy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.wf_dir = self.root / ".github" / "workflows"
        self.wf_dir.mkdir(parents=True)

    def _write_wf(self, name: str, content: str) -> None:
        (self.wf_dir / name).write_text(content, encoding="utf-8")

    def test_workflow_level_read_all_covers_jobs_without_own_permissions(self):
        self._write_wf(
            "ci.yml",
            "name: CI\non: [push]\npermissions: read-all\n"
            "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v6\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "ok")
        detail = result["evidence"]["workflow_details"][0]
        self.assertEqual(detail["status"], "read_only")
        self.assertEqual(detail["jobs"]["test"]["effective_classification"], "read_only")
        self.assertEqual(detail["jobs"]["test"]["source"], "workflow")

    def test_job_level_read_only_without_workflow_level_is_ok(self):
        self._write_wf(
            "ci.yml",
            "name: CI\non:\n  push:\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    permissions:\n      contents: read\n      pull-requests: none\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"]["read_only_workflows"], ["ci.yml"])
        self.assertEqual(result["evidence"]["missing_permissions"], [])

    def test_empty_mapping_permissions_is_read_only(self):
        self._write_wf(
            "ci.yml",
            "name: CI\npermissions: {}\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"]["workflow_details"][0]["status"], "read_only")

    def test_malformed_indented_content_after_scalar_permissions_rejected(self):
        self._write_wf(
            "bad.yml",
            "permissions: read-all\n  extra\njobs:\n  a:\n    runs-on: ubuntu-latest\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["invalid_permissions"], ["bad.yml"])
        self.assertEqual(result["evidence"]["read_only_workflows"], [])

    def test_block_scalar_permissions_rejected(self):
        for indicator in ("|", "|-", "|+", ">", ">-"):
            with self.subTest(indicator=indicator):
                name = "bs.yml"
                self._write_wf(
                    name,
                    f"permissions: {indicator}\n  read-all\njobs:\n  a:\n    runs-on: ubuntu-latest\n",
                )
                result = project_health.scan_ci(self.root)
                self.assertEqual(result["status"], "warning")
                self.assertEqual(result["evidence"]["invalid_permissions"], [name])
                self.assertEqual(result["evidence"]["read_only_workflows"], [])
                self.assertIsNotNone(result["evidence"]["workflow_details"][0]["parse_error"])

    def test_malformed_indented_content_after_plain_scalar_rejected(self):
        self._write_wf(
            "bad_name.yml",
            "name: Foo\n  bar\npermissions: read-all\njobs:\n  a:\n    runs-on: ubuntu-latest\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["invalid_permissions"], ["bad_name.yml"])
        self.assertEqual(result["evidence"]["read_only_workflows"], [])

    def test_multi_document_yaml_rejected(self):
        self._write_wf(
            "multi.yml",
            "---\nname: First\n---\npermissions: read-all\njobs:\n  a:\n    runs-on: ubuntu-latest\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["invalid_permissions"], ["multi.yml"])
        self.assertIn("multi-document", result["evidence"]["workflow_details"][0]["parse_error"])

    def test_sequence_block_scalar_preserves_sibling_keys(self):
        parsed = project_health._parse_safe_workflow_yaml(
            "permissions: read-all\n"
            "jobs:\n"
            "  a:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - run: |\n"
            "          echo hi\n"
            "        env:\n"
            "          FOO: bar\n"
        )
        step = parsed["jobs"]["a"]["steps"][0]
        self.assertEqual(step["run"], "echo hi")
        self.assertEqual(step["env"], {"FOO": "bar"})

    def test_unquoted_glob_patterns_and_multiline_flow_mapping_supported(self):
        self._write_wf(
            "glob.yml",
            "---\n"
            "on:\n  push:\n    paths:\n      - *.py\n      - **/*.yml\n"
            "permissions: {\n  contents: read,\n  actions: read\n}\n"
            "jobs:\n  test:\n    runs-on: ubuntu-latest\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"]["read_only_workflows"], ["glob.yml"])

    def test_write_enabled_workflow_and_job_override(self):
        self._write_wf(
            "release.yml",
            "name: Release\npermissions: write-all\n"
            "jobs:\n  read_job:\n    runs-on: ubuntu-latest\n"
            "    permissions: { contents: read }\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["write_enabled_workflows"], ["release.yml"])
        detail = result["evidence"]["workflow_details"][0]
        self.assertEqual(detail["workflow_permissions"]["classification"], "write_enabled")
        self.assertEqual(detail["jobs"]["read_job"]["effective_classification"], "read_only")

    def test_missing_on_one_job_flags_workflow(self):
        self._write_wf(
            "mixed.yml",
            "name: Mixed\njobs:\n  safe:\n    runs-on: ubuntu-latest\n"
            "    permissions: { contents: read }\n  open:\n    runs-on: ubuntu-latest\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["missing_permissions"], ["mixed.yml"])
        jobs = result["evidence"]["workflow_details"][0]["jobs"]
        self.assertEqual(jobs["safe"]["effective_classification"], "read_only")
        self.assertEqual(jobs["open"]["effective_classification"], "missing")

    def test_invalid_permissions_and_malformed_yaml(self):
        cases = {
            "bad_scalar.yml": "name: X\npermissions: read\n",
            "bad_scope.yml": "name: X\npermissions:\n  unicorn: read\n",
            "bad_level.yml": "name: X\npermissions:\n  contents: admin\n",
            "tabs.yml": "name: X\npermissions:\n\tcontents: read\n",
            "dup.yml": "name: X\npermissions: read-all\npermissions: write-all\n",
            "tag.yml": "name: X\npermissions: !custom read-all\n",
            "alias.yml": "name: X\npermissions: *ref\n",
        }
        for name, content in cases.items():
            with self.subTest(name=name):
                wf_tmp = tempfile.TemporaryDirectory()
                self.addCleanup(wf_tmp.cleanup)
                wf_root = Path(wf_tmp.name)
                (wf_root / ".github" / "workflows").mkdir(parents=True)
                (wf_root / ".github" / "workflows" / name).write_text(content, encoding="utf-8")
                result = project_health.scan_ci(wf_root)
                self.assertEqual(result["status"], "warning")
                self.assertEqual(result["evidence"]["invalid_permissions"], [name])

    def test_permissions_text_inside_run_block_or_comment_is_not_counted(self):
        self._write_wf(
            "decoy.yml",
            "name: Decoy\n# permissions: read-all\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - name: Print\n        run: |\n          echo permissions: write-all\n",
        )
        result = project_health.scan_ci(self.root)
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["evidence"]["missing_permissions"], ["decoy.yml"])
        self.assertEqual(result["evidence"]["write_enabled_workflows"], [])

    def test_current_aegis_ci_workflow(self):
        result = project_health.scan_ci(ROOT)
        self.assertIn("ci.yml", result["evidence"]["workflows"])
        detail = next(d for d in result["evidence"]["workflow_details"] if d["workflow"] == "ci.yml")
        self.assertIsNone(detail["parse_error"])
        self.assertEqual(detail["workflow_permissions"]["classification"], "read_only")
        self.assertEqual(detail["workflow_permissions"]["value"], {"contents": "read"})
        self.assertIn("test", detail["jobs"])
        self.assertEqual(detail["jobs"]["test"]["effective_classification"], "read_only")
        self.assertEqual(detail["jobs"]["test"]["source"], "workflow")
        self.assertEqual(result["status"], "ok")


class TestSafeWalkAndSnapshotRobustness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()

    def test_depth_cap_files_only_no_warning_and_subdirs_warns(self):
        files_only = self.root / "a" / "b"
        files_only.mkdir(parents=True)
        (files_only / "leaf.txt").write_text("ok", encoding="utf-8")
        with patch.object(project_health, "MAX_DEPTH", 2):
            files, warnings = project_health.safe_walk(self.root)
        self.assertEqual([f.name for f in files], ["leaf.txt"])
        self.assertFalse(any(w["reason"] == "depth_cap" for w in warnings))

        deep = self.root / "x" / "y" / "z"
        deep.mkdir(parents=True)
        (deep / "hidden.txt").write_text("hidden", encoding="utf-8")
        with patch.object(project_health, "MAX_DEPTH", 2):
            files, warnings = project_health.safe_walk(self.root)
        self.assertFalse(any(f.name == "hidden.txt" for f in files))
        self.assertTrue(
            any(w["reason"] == "depth_cap" and w["path"] == "x/y" for w in warnings)
        )

    def test_unreadable_directory_reports_walk_error_warning(self):
        sub = self.root / "locked"
        sub.mkdir()

        def fake_walk(top, followlinks=False, onerror=None):
            if onerror is not None:
                onerror(PermissionError(13, "Access denied", str(sub)))
            yield str(top), [], []

        with patch.object(project_health.os, "walk", side_effect=fake_walk):
            _files, warnings = project_health.safe_walk(self.root)
        self.assertTrue(
            any(w["reason"] == "walk_error" and w["error"] == "PermissionError" for w in warnings)
        )

    def test_open_regular_file_rejects_non_regular_mode(self):
        target = self.root / "file.txt"
        target.write_text("hello", encoding="utf-8")
        fake_stat = os.stat_result((stat.S_IFIFO | 0o600, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        with patch.object(project_health.os, "fstat", return_value=fake_stat):
            with self.assertRaises(OSError):
                project_health._bounded_read(target)

    def test_start_project_health_uses_single_safe_walk_snapshot(self):
        base = Path(self.tmp.name)
        appdata = base / "appdata"
        env = patch.dict(os.environ, {"AEGIS_DATA_DIR": str(appdata)})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "README.md").write_text("# Demo\n", encoding="utf-8")
        store = TaskStore(base / "tasks.sqlite3")
        self.addCleanup(store.close)
        engine = TaskEngine(store)
        guardian = GuardianV2(store, Policy(self.root), workspace_resolver=lambda _id: self.root)

        with patch.object(
            project_health, "safe_walk", wraps=project_health.safe_walk
        ) as walk_mock:
            result = project_health.start_project_health(
                engine, store, guardian, "demo", self.root
            )
        self.assertEqual(walk_mock.call_count, 1)
        self.assertEqual(result["task"].status, "awaiting_approval")


if __name__ == "__main__":
    unittest.main()
