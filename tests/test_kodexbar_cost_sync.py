"""scripts/kodexbar-cost-sync publish/pull (odd/tasks/cost-sync-vps.md, T2)."""

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
SYNC = ROOT / "scripts" / "kodexbar-cost-sync"

CLAUDE_COST = {
    "provider": "claude",
    "source": "local",
    "sessionCostUSD": 1.5,
    "last30DaysTokens": 1000,
    "accountEmail": "someone@example.com",
    "accountOrganization": "Org",
    "remoteCostSources": [{"host": "desktop", "generatedAt": "x"}],
    "daily": [
        {
            "date": "2026-11-04",
            "totalCost": 1.5,
            "totalTokens": 1000,
            "inputTokens": 10,
            "modelsUsed": ["claude-opus-5-5"],
            "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 1.5, "totalTokens": 1000}],
            "unexpected": "dropped",
        }
    ],
}


@unittest.skipUnless(shutil.which("rsync"), "rsync is required")
class CostSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home = base / "home"
        self.home.mkdir()
        self.remote = base / "remote"
        self.remote.mkdir()
        self.cache = self.home / ".cache" / "kodexbar" / "remote-cost"
        self.calls = base / "calls.txt"
        self.codexbar = base / "codexbar-nan"

    def configure(self, target=None):
        config = self.home / ".config" / "kodexbar"
        config.mkdir(parents=True, exist_ok=True)
        (config / "cost-sync.json").write_text(json.dumps({"target": target or str(self.remote) + "/"}))

    def fake_codexbar(self, outputs):
        """outputs: provider -> (stdout, exit code)."""
        cases = "\n".join(
            f"  {provider}) cat <<'EOF'\n{stdout}\nEOF\n  exit {code};;"
            for provider, (stdout, code) in outputs.items()
        )
        self.codexbar.write_text(
            "#!/bin/sh\n"
            f'echo "KODEXBAR_REMOTE_COST=$KODEXBAR_REMOTE_COST $*" >> "{self.calls}"\n'
            'case "$3" in\n'
            f"{cases}\n"
            "  *) echo '[]'; exit 1;;\n"
            "esac\n"
        )
        self.codexbar.chmod(self.codexbar.stat().st_mode | stat.S_IXUSR)

    def run_sync(self, env_extra=None):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "KODEXBAR_HOST": "notebook",
            "KODEXBAR_CODEXBAR": str(self.codexbar),
            "KODEXBAR_NOW": "2026-11-04T12:00:00Z",
        }
        env.update(env_extra or {})
        return subprocess.run([str(SYNC)], env=env, capture_output=True, text=True, timeout=60)

    def test_publishes_local_only_snapshot_and_pulls_other_machines(self):
        self.configure()
        self.fake_codexbar(
            {
                "claude": (json.dumps([CLAUDE_COST]), 0),
                "codex": (json.dumps([{"provider": "codex", "error": {"message": "no logs"}}]), 1),
                "antigravity": ("not json", 0),
            }
        )
        desktop = {"schema": 1, "host": "desktop", "generatedAt": "t", "providers": {}}
        (self.remote / "desktop.json").write_text(json.dumps(desktop))
        (self.remote / "notebook.json").write_text("stale own snapshot")
        (self.remote / "notes.txt").write_text("not a snapshot")

        result = self.run_sync()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stderr,
            "kodexbar-cost-sync: codex: local cost unavailable; no previous entry to reuse\n"
            "kodexbar-cost-sync: antigravity: local cost unavailable; no previous entry to reuse\n",
        )
        published = json.loads((self.remote / "notebook.json").read_text())
        self.assertEqual(
            published,
            {
                "schema": 1,
                "host": "notebook",
                "generatedAt": "2026-11-04T12:00:00Z",
                "providers": {
                    "claude": {
                        "provider": "claude",
                        "daily": [
                            {
                                "date": "2026-11-04",
                                "totalCost": 1.5,
                                "totalTokens": 1000,
                                "inputTokens": 10,
                                "modelsUsed": ["claude-opus-5-5"],
                                "modelBreakdowns": [
                                    {"modelName": "claude-opus-5-5", "cost": 1.5, "totalTokens": 1000}
                                ],
                            }
                        ],
                    }
                },
            },
        )
        self.assertNotIn("someone@example.com", (self.remote / "notebook.json").read_text())
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), ["desktop.json"])
        self.assertEqual(json.loads((self.cache / "desktop.json").read_text()), desktop)
        calls = self.calls.read_text().splitlines()
        self.assertEqual(
            calls,
            [
                f"KODEXBAR_REMOTE_COST=off cost --provider {p} --format json --json-only"
                for p in ("claude", "codex", "antigravity")
            ],
        )
        self.assertEqual(stat.S_IMODE((self.remote / "notebook.json").stat().st_mode), 0o600)

    def test_failed_provider_republishes_previous_entry(self):
        self.configure()
        codex_cost = dict(CLAUDE_COST, provider="codex")
        ok = json.dumps([CLAUDE_COST])
        self.fake_codexbar(
            {
                "claude": (ok, 0),
                "codex": (json.dumps([codex_cost]), 0),
                "antigravity": ("[]", 1),
            }
        )
        first = self.run_sync()
        self.assertEqual(first.returncode, 0, first.stderr)
        first_published = json.loads((self.remote / "notebook.json").read_text())
        self.assertEqual(sorted(first_published["providers"]), ["claude", "codex"])

        self.fake_codexbar(
            {
                "claude": (ok, 0),
                "codex": ("not json", 1),
                "antigravity": ("[]", 1),
            }
        )
        second = self.run_sync({"KODEXBAR_NOW": "2026-11-04T13:00:00Z"})

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(
            second.stderr,
            "kodexbar-cost-sync: codex: local cost unavailable; republishing last published entry\n"
            "kodexbar-cost-sync: antigravity: local cost unavailable; no previous entry to reuse\n",
        )
        published = json.loads((self.remote / "notebook.json").read_text())
        self.assertEqual(published["generatedAt"], "2026-11-04T13:00:00Z")
        self.assertEqual(published["providers"], first_published["providers"])
        last = self.home / ".cache" / "kodexbar" / "cost-sync" / "last-published.json"
        self.assertEqual(stat.S_IMODE(last.stat().st_mode), 0o600)
        self.assertEqual(json.loads(last.read_text())["providers"], first_published["providers"])

    def publish_antigravity(self, days, established, with_db=True):
        conversations = self.home / ".gemini" / "antigravity-cli" / "conversations"
        shutil.rmtree(conversations, ignore_errors=True)
        if with_db:
            conversations.mkdir(parents=True)
            (conversations / "chat.db").write_text("db")
        daily = [{"date": date, "totalTokens": tokens} for date, tokens in days.items()]
        entry = {"provider": "antigravity", "daily": daily, "historyCoverageIsEstablished": established}
        self.fake_codexbar({"antigravity": (json.dumps([entry]), 0)})
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        published = json.loads((self.remote / "notebook.json").read_text())["providers"]["antigravity"]
        self.assertEqual(set(published), {"provider", "daily"})
        return {day["date"]: day["totalTokens"] for day in published["daily"]}, "incomplete" in result.stderr

    def test_partial_antigravity_read_never_lowers_published_days(self):
        self.configure()
        first = {"2026-11-02": 50, "2026-11-03": 70}
        self.assertEqual(self.publish_antigravity(first, True), (first, False))
        # Lost day kept, lower day kept, higher and new days published.
        self.assertEqual(
            self.publish_antigravity({"2026-11-03": 10, "2026-11-04": 5}, False),
            ({"2026-11-02": 50, "2026-11-03": 70, "2026-11-04": 5}, True),
        )
        self.assertEqual(
            self.publish_antigravity({"2026-11-02": 50, "2026-11-03": 80, "2026-11-04": 9}, False),
            ({"2026-11-02": 50, "2026-11-03": 80, "2026-11-04": 9}, False),
        )
        # A complete read is authoritative, even when it is lower.
        self.assertEqual(self.publish_antigravity({"2026-11-04": 1}, True), ({"2026-11-04": 1}, False))

    def test_partial_antigravity_read_drops_published_days_outside_the_window(self):
        self.configure()
        self.publish_antigravity({"2026-09-01": 5, "2026-10-06": 6}, True)
        self.assertEqual(self.publish_antigravity({}, False), ({"2026-10-06": 6}, True))

    def test_removed_antigravity_databases_clear_published_days(self):
        self.configure()
        self.publish_antigravity({"2026-11-03": 70}, True)
        # Without databases the flag is always false: nothing was skipped.
        self.assertEqual(self.publish_antigravity({}, False, with_db=False), ({}, False))

    def test_dangling_antigravity_database_link_is_not_a_database(self):
        self.configure()
        self.publish_antigravity({"2026-11-03": 70}, True)
        root = self.home / ".gemini" / "antigravity"
        root.mkdir(parents=True)
        (root / "gone.db").symlink_to(root / "missing.db")
        self.assertEqual(self.publish_antigravity({}, False, with_db=False), ({}, False))

    def test_partial_antigravity_read_without_history_is_published(self):
        self.configure()
        self.assertEqual(self.publish_antigravity({"2026-11-04": 5}, False), ({"2026-11-04": 5}, False))

    def test_coverage_flag_is_ignored_for_other_providers(self):
        self.configure()
        self.fake_codexbar({"claude": (json.dumps([CLAUDE_COST]), 0)})
        self.run_sync()
        lower = {"provider": "claude", "daily": [], "historyCoverageIsEstablished": False}
        self.fake_codexbar({"claude": (json.dumps([lower]), 0)})
        self.run_sync()
        published = json.loads((self.remote / "notebook.json").read_text())
        self.assertEqual(published["providers"]["claude"]["daily"], [])

    def test_all_providers_failing_without_history_uploads_nothing(self):
        self.configure()
        self.fake_codexbar(dict.fromkeys(("claude", "codex", "antigravity"), ("[]", 1)))
        (self.remote / "desktop.json").write_text("{}")
        self.cache.mkdir(parents=True)
        (self.cache / "desktop.json").write_text("previous")

        result = self.run_sync()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("kodexbar-cost-sync: no provider cost could be collected", result.stderr)
        for provider in ("claude", "codex", "antigravity"):
            self.assertIn(f"kodexbar-cost-sync: {provider}: local cost unavailable", result.stderr)
        self.assertEqual(sorted(p.name for p in self.remote.iterdir()), ["desktop.json"])
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), ["desktop.json"])
        self.assertEqual((self.cache / "desktop.json").read_text(), "previous")
        self.assertFalse((self.home / ".cache" / "kodexbar" / "cost-sync").exists())

    def test_without_config_exits_2_with_hint_and_runs_nothing(self):
        self.fake_codexbar({})

        result = self.run_sync()

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("cost-sync.json", result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertEqual(list(self.remote.iterdir()), [])

    def test_unreachable_target_exits_1_and_keeps_existing_cache(self):
        self.configure(target=str(Path(self.tmp.name) / "missing" / "dir") + "/")
        self.fake_codexbar({"claude": (json.dumps([CLAUDE_COST]), 0)})
        self.cache.mkdir(parents=True)
        (self.cache / "desktop.json").write_text("previous")

        result = self.run_sync()

        self.assertEqual(result.returncode, 1)
        self.assertIn("kodexbar-cost-sync: rsync", result.stderr)
        self.assertEqual((self.cache / "desktop.json").read_text(), "previous")

    def test_rejects_unsafe_host_names(self):
        self.configure()
        self.fake_codexbar({"claude": (json.dumps([CLAUDE_COST]), 0)})

        for host in ("../evil", "pc-a\n", "-rf", "a b"):
            with self.subTest(host=host):
                result = self.run_sync({"KODEXBAR_HOST": host})

                self.assertEqual(result.returncode, 2)
                self.assertIn("host name", result.stderr)
                self.assertEqual(list(self.remote.iterdir()), [])
                self.assertFalse(self.calls.exists())

    def test_unwritable_history_still_pulls_and_warns(self):
        self.configure()
        self.fake_codexbar({"claude": (json.dumps([CLAUDE_COST]), 0)})
        (self.remote / "desktop.json").write_text("{}")
        blocker = self.home / ".cache" / "kodexbar" / "cost-sync"
        blocker.parent.mkdir(parents=True)
        blocker.write_text("not a directory")

        result = self.run_sync()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("kodexbar-cost-sync: could not save last published snapshot", result.stderr)
        self.assertTrue((self.remote / "notebook.json").is_file())
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), ["desktop.json"])

    def test_pull_ignores_subdirectories_and_symlinks(self):
        self.configure()
        self.fake_codexbar({"claude": (json.dumps([CLAUDE_COST]), 0)})
        (self.remote / "desktop.json").write_text("{}")
        (self.remote / "sub").mkdir()
        (self.remote / "sub" / "nested.json").write_text("{}")
        (self.remote / "link.json").symlink_to("/etc/hostname")

        result = self.run_sync()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), ["desktop.json"])


if __name__ == "__main__":
    unittest.main()
