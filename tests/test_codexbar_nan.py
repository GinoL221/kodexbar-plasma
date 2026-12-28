from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest import mock


ROOT = Path(__file__).parents[1]
ADAPTER = ROOT / "scripts" / "codexbar-nan"

NOW = "2026-11-04T12:00:00Z"
API_KEY = "test-key-do-not-leak"
CLAUDE_ENTRY = {"provider": "claude", "source": "oauth", "usage": {"primary": {"usedPercent": 7}}}

USAGE_REPORT = {
    "object": "usage.report",
    "data": [
        {"date": "2026-11-03", "model": "deepseek-v4-flash", "total_tokens": 150_000_000},
        {"date": "2026-11-04", "model": "deepseek-v4-flash", "total_tokens": 100_000_000},
        {"date": "2026-11-04", "model": "glm5.3-flash", "total_tokens": 50_000_000},
        {"date": "2026-11-04", "model": "unplanned-model", "total_tokens": 9},
    ],
}


class FakeNanServer:
    def __init__(self, status=200, body=None, required_token=None):
        self.requests = []
        outer = self
        payload = USAGE_REPORT if body is None else body

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                auth = self.headers.get("Authorization")
                outer.requests.append({"path": self.path, "auth": auth})
                if required_token is not None and auth != "Bearer " + required_token:
                    resp_status = 401
                    resp_payload = {"error": {"message": "Invalid authentication credentials"}}
                else:
                    resp_status = status
                    resp_payload = payload
                data = json.dumps(resp_payload).encode()
                self.send_response(resp_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )

    @property
    def url(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class AdapterTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.calls = Path(self.tmp.name) / "calls.txt"

    def fake_codexbar(self, stdout, exit_code=0):
        script = Path(self.tmp.name) / "codexbar"
        script.write_text(
            f"#!/bin/sh\n"
            f'echo "$@" >> "{self.calls}"\n'
            f"cat <<'EOF'\n{stdout}\nEOF\n"
            f"exit {exit_code}\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        return script

    def real_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def run_adapter(self, args, server, real, env_extra=None, drop_key=False):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "CODEXBAR_REAL": str(real),
            "NAN_API_BASE_URL": server.url,
            "NAN_NOW": NOW,
        }
        if not drop_key:
            env["NAN_API_KEY"] = API_KEY
        env.update(env_extra or {})
        return subprocess.run(
            [str(ADAPTER)] + args, env=env, capture_output=True, text=True, timeout=30
        )


class UsageMergeTest(AdapterTestCase):
    def test_non_usage_commands_pass_through_untouched(self):
        real = self.fake_codexbar("COST OUTPUT", exit_code=3)
        with FakeNanServer() as server:
            result = self.run_adapter(["cost", "--provider", "claude"], server, real)

        self.assertEqual(result.stdout.strip(), "COST OUTPUT")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.real_calls(), ["cost --provider claude"])
        self.assertEqual(server.requests, [])

    def test_text_format_usage_passes_through_without_calling_nan(self):
        real = self.fake_codexbar("plain text usage")
        with FakeNanServer() as server:
            result = self.run_adapter(["usage"], server, real)

        self.assertEqual(result.stdout.strip(), "plain text usage")
        self.assertEqual(server.requests, [])

    def test_json_usage_appends_nan_entry_after_real_entries(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        self.assertEqual([entry["provider"] for entry in entries], ["claude", "nan"])
        self.assertEqual(entries[0], CLAUDE_ENTRY)

        nan = entries[1]
        self.assertEqual(nan["source"], "api")
        self.assertEqual(nan["rateWindowLabels"], {"primary": "DS V4", "secondary": "GLM"})
        self.assertAlmostEqual(nan["usage"]["primary"]["usedPercent"], 25.0)
        self.assertAlmostEqual(nan["usage"]["secondary"]["usedPercent"], 10.0)
        self.assertEqual(nan["usage"]["primary"]["resetsAt"], "2026-12-03T00:00:00Z")
        self.assertEqual(nan["usage"]["primary"]["resetDescription"], "Dec 3")
        self.assertEqual(nan["usage"]["primary"]["windowMinutes"], 30 * 24 * 60)

    def test_nan_is_queried_with_bearer_key_and_period_start(self):
        real = self.fake_codexbar(json.dumps([]))
        with FakeNanServer() as server:
            self.run_adapter(["usage", "--format", "json"], server, real)

        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.requests[0]["path"], "/v1/usage?start_date=2026-11-03")
        self.assertEqual(server.requests[0]["auth"], "Bearer " + API_KEY)

    def test_only_period_rows_are_counted(self):
        real = self.fake_codexbar(json.dumps([]))
        body = {"data": [
            {"date": "2026-11-02", "model": "deepseek-v4-flash", "total_tokens": 900_000_000},
            {"date": "2026-11-03", "model": "deepseek-v4-flash", "total_tokens": 10_000_000},
        ]}
        with FakeNanServer(body=body) as server:
            result = self.run_adapter(["usage", "--json"], server, real)

        nan = json.loads(result.stdout)[-1]
        self.assertAlmostEqual(nan["usage"]["primary"]["usedPercent"], 1.0)

    def test_provider_nan_skips_the_real_cli(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "nan", "--format", "json", "--json-only"], server, real
            )

        entries = json.loads(result.stdout)
        self.assertEqual([entry["provider"] for entry in entries], ["nan"])
        self.assertEqual(self.real_calls(), [])

    def test_provider_all_merges_nan(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "all", "--format", "json", "--json-only"], server, real
            )

        self.assertEqual([entry["provider"] for entry in json.loads(result.stdout)], ["claude", "nan"])
        self.assertEqual(self.real_calls(), ["usage --provider all --format json --json-only"])

    def test_other_provider_passes_through_without_calling_nan(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "claude", "--format", "json"], server, real
            )

        self.assertEqual(json.loads(result.stdout), [CLAUDE_ENTRY])
        self.assertEqual(server.requests, [])

    def test_non_array_real_output_passes_through(self):
        real = self.fake_codexbar("not json at all")
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json"], server, real)

        self.assertEqual(result.stdout.strip(), "not json at all")

    def test_real_exit_code_is_preserved_when_merging(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json"], server, real)

        self.assertEqual(result.returncode, 1)
        self.assertEqual([entry["provider"] for entry in json.loads(result.stdout)], ["claude", "nan"])

    def write_claude_setup(self, expires_at):
        claude_dir = self.home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        (claude_dir / ".credentials.json").write_text(json.dumps({
            "claudeAiOauth": {"refreshToken": "rt", "expiresAt": expires_at}
        }))
        claude_calls = Path(self.tmp.name) / "claude_calls.txt"
        claude_bin = Path(self.tmp.name) / "claude"
        claude_bin.write_text(f'#!/bin/sh\necho "$@" >> "{claude_calls}"\n')
        claude_bin.chmod(claude_bin.stat().st_mode | stat.S_IXUSR)
        return claude_bin, claude_calls

    def test_expired_claude_oauth_triggers_claude_auth_status_before_real_cli(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        claude_bin, claude_calls = self.write_claude_setup(expires_at=1000)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"CLAUDE_BIN": str(claude_bin)},
            )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(claude_calls.read_text().splitlines(), ["auth status"])

    def test_valid_claude_oauth_does_not_invoke_claude_cli(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        claude_bin, claude_calls = self.write_claude_setup(expires_at=9999999999999)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"CLAUDE_BIN": str(claude_bin)},
            )

        self.assertEqual(result.returncode, 0)
        self.assertFalse(claude_calls.exists())

    def test_antigravity_entry_is_enriched_with_active_cli_proxy_email(self):
        proxy_dir = self.home / ".cli-proxy-api"
        proxy_dir.mkdir(parents=True, exist_ok=True)
        (proxy_dir / "antigravity-1.json").write_text(json.dumps({"email": "inactive@example.com", "disabled": True}))
        (proxy_dir / "antigravity-2.json").write_text(json.dumps({"email": "active@example.com", "disabled": False}))
        antigravity_entry = {
            "provider": "antigravity",
            "source": "cli",
            "usage": {"identity": {"providerID": "antigravity"}},
        }
        real = self.fake_codexbar(json.dumps([antigravity_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        ag = [entry for entry in entries if entry.get("provider") == "antigravity"][0]
        self.assertEqual(ag["usage"]["accountEmail"], "active@example.com")
        self.assertEqual(ag["usage"]["identity"]["accountEmail"], "active@example.com")

    def test_antigravity_entry_is_enriched_with_agy_oauth_token_email(self):
        agy_dir = self.home / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True, exist_ok=True)
        (agy_dir / "antigravity-oauth-token").write_text(json.dumps({
            "id_token_email": "agy-user@example.com",
            "auth_method": "oauth-personal",
        }))
        antigravity_entry = {
            "provider": "antigravity",
            "source": "cli",
            "usage": {"identity": {"providerID": "antigravity"}},
        }
        real = self.fake_codexbar(json.dumps([antigravity_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        ag = [entry for entry in entries if entry.get("provider") == "antigravity"][0]
        self.assertEqual(ag["usage"]["accountEmail"], "agy-user@example.com")
        self.assertEqual(ag["usage"]["identity"]["accountEmail"], "agy-user@example.com")

    def test_antigravity_entry_falls_back_to_cli_proxy_when_agy_token_lacks_email(self):
        agy_dir = self.home / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True, exist_ok=True)
        (agy_dir / "antigravity-oauth-token").write_text(json.dumps({"auth_method": "oauth-personal"}))
        proxy_dir = self.home / ".cli-proxy-api"
        proxy_dir.mkdir(parents=True, exist_ok=True)
        (proxy_dir / "antigravity-1.json").write_text(json.dumps({"email": "proxy@example.com", "disabled": False}))
        antigravity_entry = {
            "provider": "antigravity",
            "source": "cli",
            "usage": {"identity": {"providerID": "antigravity"}},
        }
        real = self.fake_codexbar(json.dumps([antigravity_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        ag = [entry for entry in entries if entry.get("provider") == "antigravity"][0]
        self.assertEqual(ag["usage"]["accountEmail"], "proxy@example.com")
        self.assertEqual(ag["usage"]["identity"]["accountEmail"], "proxy@example.com")

    def test_antigravity_entry_prefers_agy_cli_log_email_over_stale_oauth_token(self):
        agy_dir = self.home / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True, exist_ok=True)
        (agy_dir / "antigravity-oauth-token").write_text(json.dumps({
            "id_token_email": "stale@example.com",
            "auth_method": "oauth-personal",
        }))
        (agy_dir / "cli.log").write_text(
            "I1116 18:17:03.460811 1 auth.go:157] ChainedAuth: authenticated via keyring\n"
            "I1116 18:17:03.460830 1 server_oauth.go:221] applyAuthResult: email=active-cli@example.com, authMethod=consumer, quotaProject=\n"
        )
        antigravity_entry = {
            "provider": "antigravity",
            "source": "cli",
            "usage": {"identity": {"providerID": "antigravity"}},
        }
        real = self.fake_codexbar(json.dumps([antigravity_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        ag = [entry for entry in entries if entry.get("provider") == "antigravity"][0]
        self.assertEqual(ag["usage"]["accountEmail"], "active-cli@example.com")
        self.assertEqual(ag["usage"]["identity"]["accountEmail"], "active-cli@example.com")

    def test_antigravity_entry_falls_back_to_recent_cli_logs_when_cli_log_has_no_auth_line(self):
        agy_dir = self.home / ".gemini" / "antigravity-cli"
        log_dir = agy_dir / "log"
        log_dir.mkdir(parents=True, exist_ok=True)
        (agy_dir / "cli.log").write_text("I1116 18:18:00.000000 1 main.go:1] no auth here\n")
        (log_dir / "cli-20261116_181600.log").write_text(
            "I1116 18:16:00.000000 1 server_oauth.go:221] applyAuthResult: email=older@example.com, authMethod=consumer\n"
        )
        (log_dir / "cli-20261116_181702.log").write_text(
            "I1116 18:17:03.000000 1 server_oauth.go:221] applyAuthResult: email=recent-log@example.com, authMethod=consumer\n"
        )
        antigravity_entry = {
            "provider": "antigravity",
            "source": "cli",
            "usage": {"identity": {"providerID": "antigravity"}},
        }
        real = self.fake_codexbar(json.dumps([antigravity_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        ag = [entry for entry in entries if entry.get("provider") == "antigravity"][0]
        self.assertEqual(ag["usage"]["accountEmail"], "recent-log@example.com")
        self.assertEqual(ag["usage"]["identity"]["accountEmail"], "recent-log@example.com")

    def test_claude_entry_is_enriched_with_claude_json_email(self):
        (self.home / ".claude.json").write_text(json.dumps({
            "oauthAccount": {"emailAddress": "claude-user@example.com"}
        }))
        claude_entry = {
            "provider": "claude",
            "source": "oauth",
            "usage": {"identity": {"providerID": "claude", "loginMethod": "Claude Pro"}},
        }
        real = self.fake_codexbar(json.dumps([claude_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        claude = [entry for entry in entries if entry.get("provider") == "claude"][0]
        self.assertEqual(claude["usage"]["accountEmail"], "claude-user@example.com")
        self.assertEqual(claude["usage"]["identity"]["accountEmail"], "claude-user@example.com")

    def test_claude_entry_preserves_existing_account_email(self):
        (self.home / ".claude.json").write_text(json.dumps({
            "oauthAccount": {"emailAddress": "fallback@example.com"}
        }))
        claude_entry = {
            "provider": "claude",
            "source": "oauth",
            "usage": {
                "accountEmail": "native@example.com",
                "identity": {"providerID": "claude", "accountEmail": "native@example.com"},
            },
        }
        real = self.fake_codexbar(json.dumps([claude_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        claude = [entry for entry in entries if entry.get("provider") == "claude"][0]
        self.assertEqual(claude["usage"]["accountEmail"], "native@example.com")
        self.assertEqual(claude["usage"]["identity"]["accountEmail"], "native@example.com")

    def test_logged_out_codex_usage_entry_is_converted_to_error_when_auth_json_missing(self):
        codex_entry = {
            "provider": "codex",
            "source": "auto",
            "usage": {"primary": {"usedPercent": 15}},
        }
        real = self.fake_codexbar(json.dumps([codex_entry, CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        codex = [entry for entry in entries if entry.get("provider") == "codex"][0]
        self.assertNotIn("usage", codex)
        self.assertIn("error", codex)
        self.assertEqual(codex["error"]["kind"], "provider")
        claude = [entry for entry in entries if entry.get("provider") == "claude"][0]
        self.assertEqual(claude, CLAUDE_ENTRY)

    def test_active_codex_auth_json_preserves_codex_usage_entry(self):
        codex_dir = self.home / ".codex"
        codex_dir.mkdir(parents=True, exist_ok=True)
        (codex_dir / "auth.json").write_text(json.dumps({
            "tokens": {"access_token": "tok-123", "refresh_token": "ref-123"}
        }))
        codex_entry = {
            "provider": "codex",
            "source": "auto",
            "usage": {"primary": {"usedPercent": 15}},
        }
        real = self.fake_codexbar(json.dumps([codex_entry, CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        codex = [entry for entry in entries if entry.get("provider") == "codex"][0]
        self.assertEqual(codex, codex_entry)

    def test_hung_codexbar_cli_falls_back_to_per_provider_queries_and_isolates_timeout(self):
        self.write_claude_setup(expires_at=9999999999999)
        agy_dir = self.home / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True, exist_ok=True)
        (agy_dir / "antigravity-oauth-token").write_text(json.dumps({"auth_method": "oauth-personal"}))
        cfg_dir = self.home / ".config" / "codexbar"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(json.dumps({
            "providers": [
                {"id": "codex", "enabled": True},
                {"id": "claude", "enabled": True, "source": "oauth"},
                {"id": "antigravity", "enabled": True},
            ]
        }))
        claude_payload = json.dumps([CLAUDE_ENTRY])
        script = Path(self.tmp.name) / "codexbar"
        script.write_text(
            f"#!/bin/sh\n"
            f'echo "$@" >> "{self.calls}"\n'
            f'case "$*" in\n'
            f'  *"--provider claude"*)\n'
            f"    cat <<'EOF'\n{claude_payload}\nEOF\n"
            f"    exit 0\n"
            f"    ;;\n"
            f'  *"--provider antigravity"*)\n'
            f"    sleep 5\n"
            f"    exit 0\n"
            f"    ;;\n"
            f"  *)\n"
            f"    sleep 5\n"
            f"    exit 0\n"
            f"    ;;\n"
            f"esac\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--format", "json", "--json-only"],
                server,
                script,
                env_extra={
                    "CODEXBAR_CLI_TIMEOUT": "0.05",
                    "CODEXBAR_PROVIDER_TIMEOUT": "0.05",
                },
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        by_provider = {entry["provider"]: entry for entry in entries}
        self.assertIn("claude", by_provider)
        self.assertEqual(by_provider["claude"]["usage"]["primary"]["usedPercent"], 7)
        self.assertIn("nan", by_provider)
        self.assertIn("usage", by_provider["nan"])
        self.assertIn("codex", by_provider)
        self.assertNotIn("usage", by_provider["codex"])
        self.assertIn("error", by_provider["codex"])
        self.assertIn("antigravity", by_provider)
        self.assertNotIn("usage", by_provider["antigravity"])
        self.assertIn("error", by_provider["antigravity"])

    def test_local_session_checks_short_circuit_logged_out_cli_providers_without_spawning_cli(self):
        cfg_dir = self.home / ".config" / "codexbar"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(json.dumps({
            "providers": [
                {"id": "codex", "enabled": True},
                {"id": "claude", "enabled": True},
                {"id": "antigravity", "enabled": True},
                {"id": "copilot", "enabled": True},
            ]
        }))
        copilot_entry = {
            "provider": "copilot",
            "source": "auto",
            "usage": {"primary": {"usedPercent": 42}},
        }
        real = self.fake_codexbar(json.dumps([copilot_entry]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.real_calls(),
            ["usage --format json --json-only --provider copilot"],
        )
        entries = json.loads(result.stdout)
        by_provider = {entry["provider"]: entry for entry in entries}
        for logged_out_id in ("codex", "claude", "antigravity"):
            self.assertIn(logged_out_id, by_provider)
            self.assertNotIn("usage", by_provider[logged_out_id])
            self.assertEqual(by_provider[logged_out_id]["error"]["kind"], "provider")
        self.assertEqual(by_provider["copilot"]["usage"]["primary"]["usedPercent"], 42)
        self.assertIn("usage", by_provider["nan"])

    def test_logged_out_claude_and_antigravity_state_dirs_sanitize_stale_cookie_usage(self):
        (self.home / ".claude").mkdir(parents=True, exist_ok=True)
        (self.home / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
        stale_entries = [
            CLAUDE_ENTRY,
            {
                "provider": "antigravity",
                "source": "auto",
                "usage": {"primary": {"usedPercent": 10}},
            },
        ]
        real = self.fake_codexbar(json.dumps(stale_entries))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--format", "json", "--json-only"], server, real)

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        by_provider = {entry["provider"]: entry for entry in entries}
        self.assertNotIn("usage", by_provider["claude"])
        self.assertIn("error", by_provider["claude"])
        self.assertNotIn("usage", by_provider["antigravity"])
        self.assertIn("error", by_provider["antigravity"])

    def write_pi_auth(self, key_value):
        pi_dir = self.home / ".pi" / "agent"
        pi_dir.mkdir(parents=True, exist_ok=True)
        (pi_dir / "auth.json").write_text(json.dumps({"nan": {"type": "api_key", "key": key_value}}))

    def test_pi_auth_json_key_is_used_when_primary_key_returns_401(self):
        self.write_pi_auth(API_KEY)
        real = self.fake_codexbar("[]")
        with FakeNanServer(required_token=API_KEY) as server:
            result = self.run_adapter(
                ["usage", "--provider", "nan", "--json"],
                server,
                real,
                env_extra={"NAN_API_KEY": "stale-key"},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        nan = json.loads(result.stdout)[0]
        self.assertAlmostEqual(nan["usage"]["primary"]["usedPercent"], 25.0)
        self.assertEqual([req["auth"] for req in server.requests], ["Bearer stale-key", "Bearer " + API_KEY])

    def test_pi_auth_json_key_is_used_when_no_env_or_key_file_exists(self):
        self.write_pi_auth(API_KEY)
        real = self.fake_codexbar("[]")
        with FakeNanServer(required_token=API_KEY) as server:
            result = self.run_adapter(
                ["usage", "--provider", "nan", "--json"],
                server,
                real,
                drop_key=True,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        nan = json.loads(result.stdout)[0]
        self.assertAlmostEqual(nan["usage"]["primary"]["usedPercent"], 25.0)
        self.assertEqual([req["auth"] for req in server.requests], ["Bearer " + API_KEY])

    def test_cost_provider_nan_returns_normalized_cost_payload(self):
        cost_body = {
            "object": "usage.report",
            "data": [
                {
                    "date": "2026-11-03",
                    "model": "deepseek-v4-flash",
                    "prompt_tokens": 140_000_000,
                    "cached_tokens": 100_000_000,
                    "completion_tokens": 10_000_000,
                    "total_tokens": 150_000_000,
                    "credits": 0,
                },
                {
                    "date": "2026-11-04",
                    "model": "deepseek-v4-flash",
                    "prompt_tokens": 90_000_000,
                    "cached_tokens": 40_000_000,
                    "completion_tokens": 10_000_000,
                    "total_tokens": 100_000_000,
                    "credits": 0,
                },
                {
                    "date": "2026-11-04",
                    "model": "glm5.3-flash",
                    "prompt_tokens": 45_000_000,
                    "cached_tokens": 20_000_000,
                    "completion_tokens": 5_000_000,
                    "total_tokens": 50_000_000,
                    "credits": 0,
                },
            ],
        }
        real = self.fake_codexbar("[]")
        with FakeNanServer(body=cost_body) as server:
            result = self.run_adapter(
                ["cost", "--provider", "nan", "--format", "json", "--json-only"], server, real
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.real_calls(), [])
        entries = json.loads(result.stdout)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["provider"], "nan")
        self.assertEqual(entry["source"], "local")
        self.assertEqual(entry["last30DaysTokens"], 300_000_000)
        self.assertEqual(entry["sessionTokens"], 150_000_000)
        self.assertGreater(entry["last30DaysCostUSD"], 0)
        self.assertGreater(entry["sessionCostUSD"], 0)
        self.assertEqual(len(entry["daily"]), 2)
        self.assertEqual(entry["daily"][0]["date"], "2026-11-03")
        self.assertEqual(entry["daily"][1]["date"], "2026-11-04")
        self.assertEqual(
            [m["modelName"] for m in entry["daily"][1]["modelBreakdowns"]],
            ["deepseek-v4-flash", "glm5.3-flash"],
        )

    def fake_antigravity_cost_cli(self, limit=5):
        state_file = Path(self.tmp.name) / "agy_seen.json"
        script = Path(self.tmp.name) / "codexbar"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            f"LIMIT = {limit}\n"
            f"STATE = {str(state_file)!r}\n"
            'home = os.environ["HOME"]\n'
            'roots = [\n'
            '    os.path.join(home, ".gemini", "antigravity-cli", "conversations"),\n'
            '    os.path.join(home, ".gemini", "antigravity"),\n'
            '    os.path.join(home, ".gemini", "antigravity", "conversations"),\n'
            ']\n'
            'dbs = []\n'
            'sidecars = []\n'
            'for root in roots:\n'
            '    if not os.path.isdir(root):\n'
            '        continue\n'
            '    for name in sorted(os.listdir(root)):\n'
            '        if name.startswith("."):\n'
            '            continue\n'
            '        if name.lower().endswith(".db"):\n'
            '            dbs.append(name)\n'
            '        elif name.lower().endswith((".db-wal", ".db-shm")):\n'
            '            sidecars.append(name)\n'
            'with open(STATE, "w", encoding="utf-8") as handle:\n'
            '    json.dump({\n'
            '        "home": home,\n'
            '        "args": sys.argv[1:],\n'
            '        "dbs": dbs,\n'
            '        "sidecars": sidecars,\n'
            '        "has_config": os.path.exists(os.path.join(home, ".config", "codexbar", "config.json")),\n'
            '    }, handle)\n'
            'if len(dbs) >= LIMIT:\n'
            '    print(json.dumps([{"provider": "antigravity", "daily": [], "historyCoverageIsEstablished": False}]))\n'
            'else:\n'
            '    print(json.dumps([{\n'
            '        "provider": "antigravity",\n'
            '        "source": "local",\n'
            '        "sessionCostUSD": 1.25,\n'
            '        "sessionTokens": 1000,\n'
            '        "last30DaysCostUSD": 5.5,\n'
            '        "last30DaysTokens": 5000,\n'
            '        "daily": [{"date": "2026-11-04", "totalCost": 1.25, "totalTokens": 1000}],\n'
            '        "historyCoverageIsEstablished": True,\n'
            '    }]))\n'
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        return script, state_file

    def _touch_with_mtime(self, path, epoch):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("db")
        os.utime(path, (epoch, epoch))

    def run_antigravity_sequence(
        self, outputs, provider="antigravity", with_db=True, args=None, exit_code=0, retry_exit_code=0
    ):
        """Each codexbar call prints the next output; the last one repeats."""
        if with_db:
            self._touch_with_mtime(
                self.home / ".gemini" / "antigravity-cli" / "conversations" / "chat.db", 1793793600
            )
        base = Path(self.tmp.name)
        for index, output in enumerate(outputs, 1):
            (base / f"out-{index}").write_text(output)
        script = base / "codexbar"
        script.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> "{self.calls}"\n'
            f'n=$(wc -l < "{self.calls}")\n'
            f'[ "$n" -gt {len(outputs)} ] && n={len(outputs)}\n'
            f'cat "{base}/out-$n"\n'
            f'[ "$n" -gt 1 ] && exit {retry_exit_code}\n'
            f"exit {exit_code}\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        with FakeNanServer() as server:
            return self.run_adapter(
                args or ["cost", "--provider", provider, "--format", "json", "--json-only"], server, script
            )

    @staticmethod
    def coverage(established, tokens, provider="antigravity"):
        return json.dumps(
            [{"provider": provider, "last30DaysTokens": tokens, "daily": [], "historyCoverageIsEstablished": established}]
        )

    def test_antigravity_partial_read_is_retried_until_complete(self):
        complete = self.coverage(True, 900)
        for partials in (1, 2):
            with self.subTest(partials=partials):
                self.calls.unlink(missing_ok=True)
                result = self.run_antigravity_sequence([self.coverage(False, 5)] * partials + [complete])
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, complete, ""))
                self.assertEqual(len(self.real_calls()), partials + 1)

    def test_antigravity_partial_read_gives_up_after_two_retries(self):
        partial = self.coverage(False, 5)
        result = self.run_antigravity_sequence([partial])
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, partial, ""))
        self.assertEqual(len(self.real_calls()), 3)

    def test_antigravity_failed_retry_keeps_the_partial_read(self):
        partial = self.coverage(False, 5)
        error = '[{"provider": "antigravity", "error": {"message": "locked"}}]'
        for output, code in (("oops", 0), (error, 0), (error, 1), (self.coverage(True, 9), 3), ("", 1)):
            with self.subTest(output=output, code=code):
                self.calls.unlink(missing_ok=True)
                result = self.run_antigravity_sequence([partial, output], retry_exit_code=code)
                self.assertEqual((result.returncode, result.stdout), (0, partial))
                self.assertEqual(len(self.real_calls()), 2)

    def antigravity_read_starts(self, seconds, overrun=0.0):
        """Start times of partial reads that take `seconds`, with pauses running `overrun` late."""
        run = runpy.run_path(str(ADAPTER))["run_antigravity_cost"]
        partial = (0, self.coverage(False, 5))
        clock = mock.Mock(now=0.0)
        starts = []

        def read(*_args, **_kwargs):
            starts.append(clock.now)
            clock.now += seconds
            return partial

        def pause(duration):
            clock.now += duration + overrun

        fakes = {
            "time": mock.Mock(monotonic=lambda: clock.now, sleep=pause),
            "run_antigravity_cost_with_pruned_home": read,
            "_collect_antigravity_dbs": lambda _home: ["chat.db"],
        }
        with mock.patch.dict(run.__globals__, fakes):
            self.assertEqual(run("codexbar", []), partial)
        return starts

    def test_antigravity_retry_never_starts_after_the_budget(self):
        cases = (((1,), 3), ((9.4,), 2), ((9.8,), 1), ((11,), 1), ((9, 0.4), 2), ((9, 3), 1))
        for arguments, expected in cases:
            with self.subTest(arguments):
                starts = self.antigravity_read_starts(*arguments)
                self.assertEqual(len(starts), expected)
                self.assertLessEqual(starts[-1], 10)

    def test_reads_that_are_not_partial_antigravity_run_once(self):
        json_args = ["cost", "--provider", "antigravity", "--format", "json", "--json-only"]
        cases = {
            "complete": {"outputs": [self.coverage(True, 9)]},
            "flag absent": {"outputs": ['[{"provider": "antigravity", "daily": []}]']},
            "no local history": {"outputs": [self.coverage(False, 0)], "with_db": False},
            "claude": {"outputs": [self.coverage(False, 9, "claude")], "provider": "claude"},
            "failure": {"outputs": [self.coverage(False, 9)], "exit_code": 3},
            "not json": {"outputs": ["oops"]},
            "text format": {"outputs": ["plain"], "args": json_args[:3]},
        }
        for name, case in cases.items():
            with self.subTest(name):
                self.calls.unlink(missing_ok=True)
                shutil.rmtree(self.home / ".gemini", ignore_errors=True)
                result = self.run_antigravity_sequence(**case)
                self.assertEqual(result.stdout, case["outputs"][0])
                self.assertEqual(result.returncode, case.get("exit_code", 0))
                self.assertEqual(len(self.real_calls()), 1)

    def test_cost_provider_antigravity_under_db_limit_passes_through_original_home(self):
        # 2026-11-04T12:00:00Z = 1793793600
        now_ts = 1793793600
        conv_dir = self.home / ".gemini" / "antigravity-cli" / "conversations"
        for i in range(3):
            self._touch_with_mtime(conv_dir / f"chat-{i}.db", now_ts - i * 3600)

        real, state_file = self.fake_antigravity_cost_cli(limit=5)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["cost", "--provider", "antigravity", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"CODEXBAR_ANTIGRAVITY_DB_LIMIT": "5"},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(state_file.read_text())
        self.assertEqual(seen["home"], str(self.home))
        self.assertEqual(len(seen["dbs"]), 3)
        self.assertTrue(json.loads(result.stdout)[0]["historyCoverageIsEstablished"])

    def test_cost_provider_antigravity_prunes_old_dbs_and_keeps_recent_wal_when_over_limit(self):
        now_ts = 1793793600
        old_ts = now_ts - 60 * 86400
        recent_ts = now_ts - 2 * 86400

        cfg_dir = self.home / ".config" / "codexbar"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(json.dumps({"providers": []}))

        conv_dir = self.home / ".gemini" / "antigravity-cli" / "conversations"
        for i in range(4):
            self._touch_with_mtime(conv_dir / f"old-{i}.db", old_ts - i * 100)
        # Main .db is recent with sidecars
        self._touch_with_mtime(conv_dir / "recent.db", recent_ts)
        self._touch_with_mtime(conv_dir / "recent.db-wal", recent_ts)
        self._touch_with_mtime(conv_dir / "recent.db-shm", recent_ts)
        # Main .db is old, but its -wal was updated recently
        self._touch_with_mtime(conv_dir / "wal-active.db", old_ts)
        self._touch_with_mtime(conv_dir / "wal-active.db-wal", recent_ts + 60)

        real, state_file = self.fake_antigravity_cost_cli(limit=5)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["cost", "--provider", "antigravity", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"CODEXBAR_ANTIGRAVITY_DB_LIMIT": "5"},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(state_file.read_text())
        self.assertNotEqual(seen["home"], str(self.home))
        self.assertFalse(Path(seen["home"]).exists(), "ephemeral HOME must be cleaned up")
        self.assertTrue(seen["has_config"])
        self.assertEqual(seen["dbs"], ["recent.db", "wal-active.db"])
        self.assertIn("recent.db-wal", seen["sidecars"])
        self.assertIn("recent.db-shm", seen["sidecars"])
        self.assertIn("wal-active.db-wal", seen["sidecars"])
        payload = json.loads(result.stdout)[0]
        self.assertTrue(payload["historyCoverageIsEstablished"])
        self.assertEqual(payload["sessionCostUSD"], 1.25)

    def test_cost_provider_antigravity_caps_recent_dbs_strictly_below_limit(self):
        now_ts = 1793793600
        conv_dir = self.home / ".gemini" / "antigravity-cli" / "conversations"
        for i in range(7):
            self._touch_with_mtime(conv_dir / f"chat-{i}.db", now_ts - (6 - i) * 60)

        real, state_file = self.fake_antigravity_cost_cli(limit=5)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["cost", "--provider", "antigravity", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"CODEXBAR_ANTIGRAVITY_DB_LIMIT": "5"},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(state_file.read_text())
        self.assertEqual(len(seen["dbs"]), 4)
        self.assertEqual(seen["dbs"], ["chat-3.db", "chat-4.db", "chat-5.db", "chat-6.db"])
        self.assertFalse(Path(seen["home"]).exists())


def load_adapter_module():
    loader = importlib.machinery.SourceFileLoader("codexbar_nan", str(ADAPTER))
    spec = importlib.util.spec_from_loader("codexbar_nan", loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PeriodTest(unittest.TestCase):
    def period(self, now, day):
        from datetime import UTC, datetime

        adapter = load_adapter_module()
        parsed = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        start, end = adapter.billing_period(parsed, day)
        return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")

    def test_after_renewal_day_starts_this_month(self):
        self.assertEqual(self.period("2026-11-04T12:00:00Z", 3), ("2026-11-03", "2026-12-03"))

    def test_before_renewal_day_starts_previous_month(self):
        self.assertEqual(self.period("2026-11-02T12:00:00Z", 3), ("2026-10-03", "2026-11-03"))

    def test_renewal_day_itself_starts_the_new_period(self):
        self.assertEqual(self.period("2026-11-03T00:00:00Z", 3), ("2026-11-03", "2026-12-03"))

    def test_year_boundaries(self):
        self.assertEqual(self.period("2026-01-02T00:00:00Z", 3), ("2025-12-03", "2026-01-03"))
        self.assertEqual(self.period("2026-12-20T00:00:00Z", 3), ("2026-12-03", "2027-01-03"))

    def test_renewal_day_is_clamped_to_short_months(self):
        self.assertEqual(self.period("2026-11-15T00:00:00Z", 31), ("2026-10-31", "2026-11-30"))


class FailureAndConfigTest(AdapterTestCase):
    def config_dir(self):
        path = self.home / ".config" / "codexbar"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def nan_entry(self, result):
        return json.loads(result.stdout)[-1]

    def assert_error_entry(self, result, kind, fragment):
        entry = self.nan_entry(result)
        self.assertEqual(entry["provider"], "nan")
        self.assertEqual(entry["source"], "api")
        self.assertEqual(entry["error"]["kind"], kind)
        self.assertEqual(entry["error"]["code"], 1)
        self.assertIn(fragment, entry["error"]["message"])
        self.assertNotIn("usage", entry)

    def test_key_file_is_used_when_env_is_missing(self):
        key_file = self.config_dir() / "nan-api-key"
        key_file.write_text("file-key\n")
        key_file.chmod(0o600)
        real = self.fake_codexbar("[]")
        with FakeNanServer() as server:
            self.run_adapter(["usage", "--json"], server, real, drop_key=True)

        self.assertEqual(server.requests[0]["auth"], "Bearer file-key")

    def test_env_key_wins_over_key_file(self):
        key_file = self.config_dir() / "nan-api-key"
        key_file.write_text("file-key")
        key_file.chmod(0o600)
        real = self.fake_codexbar("[]")
        with FakeNanServer() as server:
            self.run_adapter(["usage", "--json"], server, real)

        self.assertEqual(server.requests[0]["auth"], "Bearer " + API_KEY)

    def test_key_file_readable_by_others_is_refused(self):
        key_file = self.config_dir() / "nan-api-key"
        key_file.write_text("file-key")
        key_file.chmod(0o644)
        real = self.fake_codexbar("[]")
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--json"], server, real, drop_key=True)

        self.assert_error_entry(result, "config", "chmod 600")
        self.assertEqual(server.requests, [])
        self.assertNotIn("file-key", result.stdout + result.stderr)

    def test_missing_key_yields_config_error_entry(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--json"], server, real, drop_key=True)

        self.assert_error_entry(result, "config", "NAN_API_KEY")
        self.assertEqual(json.loads(result.stdout)[0], CLAUDE_ENTRY)
        self.assertEqual(server.requests, [])
        self.assertEqual(result.returncode, 0)

    def test_http_error_yields_provider_error_without_leaking_the_key(self):
        real = self.fake_codexbar("[]")
        with FakeNanServer(status=401, body={"error": {"message": "nope"}}) as server:
            result = self.run_adapter(["usage", "--json"], server, real)

        self.assert_error_entry(result, "provider", "401")
        self.assertNotIn(API_KEY, result.stdout + result.stderr)

    def test_unreachable_api_yields_error_entry(self):
        real = self.fake_codexbar("[]")
        with FakeNanServer() as server:
            dead_url = server.url
        result = self.run_adapter(
            ["usage", "--json"], FakeUrl(dead_url), real, env_extra={"NAN_TIMEOUT": "2"}
        )

        self.assert_error_entry(result, "runtime", "NaN")
        self.assertNotIn(API_KEY, result.stdout + result.stderr)

    def test_provider_nan_error_exits_non_zero(self):
        real = self.fake_codexbar("[]")
        with FakeNanServer(status=500, body={}) as server:
            result = self.run_adapter(["usage", "--provider", "nan", "--json"], server, real)

        self.assertEqual(result.returncode, 1)
        self.assert_error_entry(result, "provider", "500")

    def test_config_file_overrides_models_and_renewal_day(self):
        (self.config_dir() / "nan.json").write_text(json.dumps({
            "renewalDay": 10,
            "models": [{"id": "glm5.3-flash", "label": "GLM", "quota": 100_000_000}],
        }))
        real = self.fake_codexbar("[]")
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--json"], server, real)

        self.assertEqual(server.requests[0]["path"], "/v1/usage?start_date=2026-10-10")
        nan = self.nan_entry(result)
        self.assertEqual(nan["rateWindowLabels"], {"primary": "GLM"})
        self.assertAlmostEqual(nan["usage"]["primary"]["usedPercent"], 50.0)
        self.assertNotIn("secondary", nan["usage"])

    def test_invalid_config_file_yields_config_error_entry(self):
        (self.config_dir() / "nan.json").write_text("{not json")
        real = self.fake_codexbar("[]")
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--json"], server, real)

        self.assert_error_entry(result, "config", "nan.json")
        self.assertEqual(server.requests, [])


    def test_malformed_report_rows_are_ignored(self):
        real = self.fake_codexbar("[]")
        body = {"data": ["junk", 7, None, {"date": "2026-11-04", "model": "glm5.3-flash", "total_tokens": 50_000_000}]}
        with FakeNanServer(body=body) as server:
            result = self.run_adapter(["usage", "--json"], server, real)

        nan = self.nan_entry(result)
        self.assertAlmostEqual(nan["usage"]["primary"]["usedPercent"], 0.0)
        self.assertAlmostEqual(nan["usage"]["secondary"]["usedPercent"], 10.0)

    def test_unexpected_failure_still_yields_an_error_entry(self):
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--json"], server, real, env_extra={"NAN_TIMEOUT": "abc"}
            )

        self.assert_error_entry(result, "runtime", "NaN")
        self.assertEqual(json.loads(result.stdout)[0], CLAUDE_ENTRY)


class GrokCliFallbackTest(AdapterTestCase):
    GROK_ERROR_ENTRY = {
        "provider": "grok",
        "source": "auto",
        "error": {
            "kind": "provider",
            "code": 1,
            "message": "Grok auth.json exists but contains no access tokens.",
        },
    }

    GROK_USAGE_JSON = {
        "status": "ok",
        "plan": "Plus",
        "period": "weekly",
        "usedPercent": 24.326923,
        "resetsAt": "2026-12-16T04:25:26Z",
        "payAsYouGo": {"mode": "unlimited", "usedCents": 0},
        "partialFailure": None,
    }

    def fake_grok_cli(self, usage_stdout=None, usage_exit=0, whoami_stdout="✓ Logged in as user@example.com", whoami_exit=0):
        grok_calls = Path(self.tmp.name) / "grok_calls.txt"
        grok_bin = Path(self.tmp.name) / "grok"
        usage_body = json.dumps(self.GROK_USAGE_JSON) if usage_stdout is None else usage_stdout
        grok_bin.write_text(
            f"#!/bin/sh\n"
            f'echo "$@" >> "{grok_calls}"\n'
            f'case "$1" in\n'
            f"  usage)\n"
            f"    cat <<'EOF'\n{usage_body}\nEOF\n"
            f"    exit {usage_exit}\n"
            f"    ;;\n"
            f"  whoami)\n"
            f"    cat <<'EOF'\n{whoami_stdout}\nEOF\n"
            f"    exit {whoami_exit}\n"
            f"    ;;\n"
            f"esac\n"
            f"exit 1\n"
        )
        grok_bin.chmod(grok_bin.stat().st_mode | stat.S_IXUSR)
        return grok_bin, grok_calls

    def test_multi_provider_grok_error_falls_back_to_grok_cli(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        real = self.fake_codexbar(json.dumps([CLAUDE_ENTRY, self.GROK_ERROR_ENTRY]))
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(grok_bin)},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        by_provider = {entry["provider"]: entry for entry in entries}
        grok = by_provider["grok"]
        self.assertEqual(grok["source"], "cli")
        self.assertEqual(grok["usage"]["secondary"]["usedPercent"], 24.33)
        self.assertEqual(grok["usage"]["secondary"]["windowMinutes"], 10080)
        self.assertEqual(grok["usage"]["secondary"]["resetsAt"], "2026-12-16T04:25:26Z")
        self.assertEqual(grok["usage"]["loginMethod"], "Plus")
        self.assertEqual(grok["usage"]["accountEmail"], "user@example.com")
        self.assertEqual(
            grok["usage"]["identity"],
            {
                "providerID": "grok",
                "loginMethod": "Plus",
                "accountEmail": "user@example.com",
            },
        )
        self.assertEqual(grok_calls.read_text().splitlines(), ["usage --json", "whoami"])

    def test_single_provider_grok_error_falls_back_and_exits_zero(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "grok", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(grok_bin)},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["provider"], "grok")
        self.assertEqual(entries[0]["source"], "cli")
        self.assertEqual(entries[0]["usage"]["secondary"]["usedPercent"], 24.33)
        self.assertEqual(grok_calls.read_text().splitlines(), ["usage --json", "whoami"])

    def test_upstream_grok_usage_does_not_invoke_grok_cli_fallback(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        upstream_grok = {
            "provider": "grok",
            "source": "grok-web",
            "usage": {"primary": {"usedPercent": 91}},
        }
        real = self.fake_codexbar(json.dumps([upstream_grok]))
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(grok_bin)},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        grok = [entry for entry in entries if entry.get("provider") == "grok"][0]
        self.assertEqual(grok, upstream_grok)
        self.assertFalse(grok_calls.exists())

    def test_grok_fallback_failures_preserve_original_error_and_exit_code(self):
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            missing_result = self.run_adapter(
                ["usage", "--provider", "grok", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": ""},
            )

            err_bin, _ = self.fake_grok_cli(usage_stdout=json.dumps({"status": "error"}), usage_exit=0)
            status_err_result = self.run_adapter(
                ["usage", "--provider", "grok", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(err_bin)},
            )

            bad_json_bin, _ = self.fake_grok_cli(usage_stdout="not-json", usage_exit=0)
            bad_json_result = self.run_adapter(
                ["usage", "--provider", "grok", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(bad_json_bin)},
            )

            nonzero_bin, _ = self.fake_grok_cli(usage_exit=2)
            nonzero_result = self.run_adapter(
                ["usage", "--provider", "grok", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(nonzero_bin)},
            )

        for res in (missing_result, status_err_result, bad_json_result, nonzero_result):
            self.assertEqual(res.returncode, 1)
            self.assertEqual(json.loads(res.stdout), [self.GROK_ERROR_ENTRY])

    def test_explicit_non_cli_source_failure_is_not_replaced(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        upstream = json.dumps([self.GROK_ERROR_ENTRY], indent=2)
        real = self.fake_codexbar(upstream, exit_code=1)
        with FakeNanServer() as server:
            for source_args in (
                ["--source", "web"], ["--source=web"], ["--source", "oauth"], ["--source", "api"],
            ):
                with self.subTest(source=source_args):
                    args = ["usage", "--provider", "grok", "--json"] + source_args
                    result = self.run_adapter(args, server, real, env_extra={"GROK_BIN": str(grok_bin)})
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout.rstrip("\n"), upstream)
            merged = self.run_adapter(
                ["usage", "--json", "--source", "web"], server, real, env_extra={"GROK_BIN": str(grok_bin)}
            )
        self.assertEqual(json.loads(merged.stdout)[0], self.GROK_ERROR_ENTRY)
        self.assertFalse(grok_calls.exists())

    def test_explicit_account_selection_is_not_replaced(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            for extra in (
                ["--account", "work"], ["--account=work"], ["--account-index", "1"],
                ["--account-index=1"], ["--all-accounts"],
            ):
                with self.subTest(extra=extra):
                    args = ["usage", "--provider", "grok", "--json"] + extra
                    result = self.run_adapter(args, server, real, env_extra={"GROK_BIN": str(grok_bin)})
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(json.loads(result.stdout), [self.GROK_ERROR_ENTRY])
        self.assertFalse(grok_calls.exists())

    def test_auto_and_cli_sources_still_use_the_fallback(self):
        grok_bin, _ = self.fake_grok_cli()
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            for source in ("auto", "cli"):
                with self.subTest(source=source):
                    args = ["usage", "--provider", "grok", "--json", "--source", source]
                    result = self.run_adapter(args, server, real, env_extra={"GROK_BIN": str(grok_bin)})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)[0]["source"], "cli")

    def test_successful_grok_only_output_passes_through_unchanged(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        upstream_grok = {"provider": "grok", "source": "grok-web", "usage": {"loginMethod": "Básico"}}
        upstream = json.dumps([upstream_grok], indent=2, ensure_ascii=False)
        real = self.fake_codexbar(upstream)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "grok", "--json", "--pretty"],
                server,
                real,
                env_extra={"GROK_BIN": str(grok_bin)},
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.rstrip("\n"), upstream)
        self.assertFalse(grok_calls.exists())

    def test_pretty_is_honored_when_the_fallback_rewrites_output(self):
        grok_bin, _ = self.fake_grok_cli()
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "grok", "--json", "--pretty"],
                server,
                real,
                env_extra={"GROK_BIN": str(grok_bin)},
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        self.assertEqual(entries[0]["source"], "cli")
        self.assertEqual(result.stdout, json.dumps(entries, indent=2) + "\n")

    def test_period_mapping_and_auth_json_email_skip_whoami(self):
        from datetime import UTC, datetime

        adapter = load_adapter_module()
        now = datetime.strptime(NOW, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)

        weekly = adapter.build_grok_cli_entry({"status": "ok", "period": "weekly", "usedPercent": 12.5}, now)
        self.assertEqual(weekly["usage"]["secondary"]["windowMinutes"], 10080)
        self.assertEqual(weekly["usage"]["secondary"]["usedPercent"], 12.5)

        monthly = adapter.build_grok_cli_entry({"status": "ok", "period": "monthly", "usedPercent": 33.333}, now)
        self.assertEqual(monthly["usage"]["tertiary"]["windowMinutes"], 43200)
        self.assertEqual(monthly["usage"]["tertiary"]["usedPercent"], 33.33)

        daily = adapter.build_grok_cli_entry({"status": "ok", "period": "daily", "usedPercent": 5}, now)
        self.assertEqual(daily["usage"]["primary"]["windowMinutes"], 1440)

        unknown = adapter.build_grok_cli_entry({"status": "ok", "period": "burst", "usedPercent": 8}, now)
        self.assertIn("primary", unknown["usage"])
        self.assertNotIn("windowMinutes", unknown["usage"]["primary"])

        grok_dir = self.home / ".grok"
        grok_dir.mkdir(parents=True, exist_ok=True)
        (grok_dir / "auth.json").write_text(json.dumps({"cursor::session": {"email": "auth@example.com"}}))
        grok_bin, grok_calls = self.fake_grok_cli()
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--provider", "grok", "--format", "json", "--json-only"],
                server,
                real,
                env_extra={"GROK_BIN": str(grok_bin)},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        self.assertEqual(entries[0]["usage"]["accountEmail"], "auth@example.com")
        self.assertEqual(grok_calls.read_text().splitlines(), ["usage --json"])

    def test_non_list_upstream_output_passes_through_without_fallback(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        with FakeNanServer() as server:
            for upstream in ("plain text failure", '{"error": "boom"}'):
                with self.subTest(upstream=upstream):
                    real = self.fake_codexbar(upstream, exit_code=3)
                    result = self.run_adapter(["usage", "--json"], server, real, env_extra={"GROK_BIN": str(grok_bin)})
                    self.assertEqual((result.returncode, result.stdout.strip()), (3, upstream))
        self.assertFalse(grok_calls.exists())

    def run_per_provider_grok(self, real, grok_bin, env_extra=None):
        cfg_dir = self.home / ".config" / "codexbar"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(json.dumps({"providers": [{"id": "grok", "enabled": True}]}))
        env = {"GROK_BIN": str(grok_bin), **(env_extra or {})}
        with FakeNanServer() as server:
            result = self.run_adapter(["usage", "--json"], server, real, env_extra=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [entry for entry in json.loads(result.stdout) if entry["provider"] == "grok"]

    def test_per_provider_mode_tries_a_failing_grok_cli_only_once(self):
        grok_bin, grok_calls = self.fake_grok_cli(usage_exit=2)
        real = self.fake_codexbar(json.dumps([self.GROK_ERROR_ENTRY]), exit_code=1)
        self.assertEqual(self.run_per_provider_grok(real, grok_bin), [self.GROK_ERROR_ENTRY])
        self.assertEqual(grok_calls.read_text().splitlines(), ["usage --json"])

    def test_per_provider_mode_still_falls_back_when_upstream_times_out(self):
        grok_bin, grok_calls = self.fake_grok_cli()
        real = Path(self.tmp.name) / "slow-codexbar"
        real.write_text("#!/bin/sh\nexec sleep 10\n")
        real.chmod(real.stat().st_mode | stat.S_IXUSR)
        entries = self.run_per_provider_grok(real, grok_bin, {"CODEXBAR_PROVIDER_TIMEOUT": "0.5"})
        self.assertEqual([entry["source"] for entry in entries], ["cli"])
        self.assertEqual(grok_calls.read_text().splitlines(), ["usage --json", "whoami"])

    def test_per_provider_parallel_mode_applies_grok_cli_fallback(self):
        cfg_dir = self.home / ".config" / "codexbar"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "config.json").write_text(json.dumps({
            "providers": [
                {"id": "claude", "enabled": True, "source": "oauth"},
                {"id": "grok", "enabled": True},
            ]
        }))
        claude_dir = self.home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        (claude_dir / ".credentials.json").write_text(json.dumps({
            "claudeAiOauth": {"refreshToken": "rt", "expiresAt": 9999999999999}
        }))
        grok_bin, grok_calls = self.fake_grok_cli()

        claude_payload = json.dumps([CLAUDE_ENTRY])
        grok_err_payload = json.dumps([self.GROK_ERROR_ENTRY])
        script = Path(self.tmp.name) / "codexbar"
        script.write_text(
            f"#!/bin/sh\n"
            f'echo "$@" >> "{self.calls}"\n'
            f'case "$*" in\n'
            f'  *"--provider claude"*)\n'
            f"    cat <<'EOF'\n{claude_payload}\nEOF\n"
            f"    exit 0\n"
            f"    ;;\n"
            f'  *"--provider grok"*)\n'
            f"    cat <<'EOF'\n{grok_err_payload}\nEOF\n"
            f"    exit 1\n"
            f"    ;;\n"
            f"esac\n"
            f"exit 1\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

        with FakeNanServer() as server:
            result = self.run_adapter(
                ["usage", "--format", "json", "--json-only"],
                server,
                script,
                env_extra={"GROK_BIN": str(grok_bin)},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        entries = json.loads(result.stdout)
        by_provider = {entry["provider"]: entry for entry in entries}
        self.assertEqual(by_provider["claude"], CLAUDE_ENTRY)
        self.assertEqual(by_provider["grok"]["source"], "cli")
        self.assertEqual(by_provider["grok"]["usage"]["secondary"]["usedPercent"], 24.33)
        self.assertEqual(by_provider["grok"]["usage"]["accountEmail"], "user@example.com")
        self.assertIn("usage", by_provider["nan"])
        self.assertEqual(grok_calls.read_text().splitlines(), ["usage --json", "whoami"])


class FakeUrl:
    def __init__(self, url):
        self.url = url


if __name__ == "__main__":
    unittest.main()
