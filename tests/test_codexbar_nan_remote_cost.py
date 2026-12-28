"""Remote cost merge in scripts/codexbar-nan (odd/tasks/cost-sync-vps.md, T1)."""

import json
import os
import signal
import subprocess
import time
import unittest
from pathlib import Path

from test_codexbar_nan import ADAPTER, AdapterTestCase, FakeNanServer

# NOW in the adapter tests is 2026-11-04T12:00:00Z; the 30-day window starts 2026-10-06.
LOCAL_CLAUDE = {
    "provider": "claude",
    "source": "local",
    "sessionCostUSD": 1.5,
    "sessionTokens": 1000,
    "last30DaysCostUSD": 4.0,
    "last30DaysTokens": 3000,
    "daily": [
        {
            "date": "2026-11-03",
            "totalCost": 2.5,
            "totalTokens": 2000,
            "modelsUsed": ["claude-opus-5-5"],
            "modelBreakdowns": [
                {"modelName": "claude-opus-5-5", "cost": 2.5, "totalTokens": 2000}
            ],
        },
        {
            "date": "2026-11-04",
            "totalCost": 1.5,
            "totalTokens": 1000,
            "modelsUsed": ["claude-opus-5-5"],
            "modelBreakdowns": [
                {"modelName": "claude-opus-5-5", "cost": 1.5, "totalTokens": 1000}
            ],
        },
    ],
}

REMOTE_CLAUDE = {
    "provider": "claude",
    "source": "local",
    "daily": [
        {
            # Outside the 30-day window: must be ignored.
            "date": "2026-09-01",
            "totalCost": 100.0,
            "totalTokens": 100000,
            "modelBreakdowns": [],
        },
        {
            "date": "2026-11-02",
            "totalCost": 0.5,
            "totalTokens": 400,
            "modelsUsed": ["claude-sonnet-5-5"],
            "modelBreakdowns": [
                {"modelName": "claude-sonnet-5-5", "cost": 0.5, "totalTokens": 400}
            ],
        },
        {
            "date": "2026-11-04",
            "totalCost": 1.0,
            "totalTokens": 600,
            "modelsUsed": ["claude-opus-5-5", "claude-sonnet-5-5"],
            "modelBreakdowns": [
                {"modelName": "claude-opus-5-5", "cost": 0.75, "totalTokens": 500},
                {"modelName": "claude-sonnet-5-5", "cost": 0.25, "totalTokens": 100},
            ],
        },
    ],
}


def snapshot(host, providers, generated_at="2026-11-04T11:00:00Z"):
    return {"schema": 1, "host": host, "generatedAt": generated_at, "providers": providers}


class RemoteCostMergeTest(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.remote_dir = Path(self.tmp.name) / "remote-cost"
        self.remote_dir.mkdir()

    def write_snapshot(self, name, payload):
        path = self.remote_dir / name
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload))
        return path

    def run_cost(self, provider, local_entries, env_extra=None, exit_code=0):
        real = self.fake_codexbar(json.dumps(local_entries), exit_code=exit_code)
        env = {
            "KODEXBAR_REMOTE_COST_DIR": str(self.remote_dir),
            "KODEXBAR_HOST": "notebook",
            "TZ": "UTC",
        }
        env.update(env_extra or {})
        with FakeNanServer() as server:
            return self.run_adapter(
                ["cost", "--provider", provider, "--format", "json", "--json-only"],
                server,
                real,
                env_extra=env,
            )

    def merged(self, provider, days, **local):
        self.write_snapshot("desktop.json", snapshot("desktop", {provider: {"daily": days}}))
        result = self.run_cost(provider, [dict({"provider": provider, "daily": []}, **local)])
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return json.loads(result.stdout)[0]

    def merged_with_bad_host(self, bad_day):
        self.write_snapshot("bad.json", snapshot("bad", {"codex": {"daily": [bad_day]}}))
        return self.merged("codex", [REMOTE_CLAUDE["daily"][-1]])

    def test_malformed_optional_arrays_keep_tokens_and_other_hosts(self):
        for key, value in (("modelBreakdowns", 5), ("modelsUsed", True)):
            with self.subTest(key=key):
                result = self.merged_with_bad_host(
                    {"date": "2026-11-04", "totalTokens": 7, "totalCost": 0.5, key: value})
                self.assertEqual((result["sessionTokens"], result["sessionCostUSD"]), (607, 1.5))
                self.assertEqual(result["daily"][0]["totalTokens"], 607)
                self.assertEqual(result["daily"][0]["modelsUsed"],
                                 REMOTE_CLAUDE["daily"][-1]["modelsUsed"])

    def test_overflowing_remote_numbers_are_rejected_per_value(self):
        day = {"date": "2026-11-04", "totalTokens": 7, "totalCost": 0.5}
        for key in ("totalTokens", "totalCost"):
            with self.subTest(key=key):
                result = self.merged_with_bad_host(dict(day, **{key: 10 ** 400}))
                self.assertEqual((result["sessionTokens"], result["sessionCostUSD"]), (600, 1.0))
        huge = {"modelName": "huge", "totalTokens": 10 ** 400, "cost": 10 ** 400}
        result = self.merged_with_bad_host(dict(day, modelBreakdowns=[huge]))
        self.assertEqual(result["sessionTokens"], 607)
        self.assertIn({"modelName": "huge", "totalTokens": 0, "costStatus": "unknown"},
                      result["daily"][0]["modelBreakdowns"])

    def merged_in_both_orders(self, bad_payload):
        """Merge one bad file that sorts before, then after, the good host."""
        results = []
        for host in ("aaa", "zzz"):
            path = self.write_snapshot(host + ".json", bad_payload(host))
            results.append(self.merged("codex", [REMOTE_CLAUDE["daily"][-1]]))
            path.unlink()
        return results

    def test_deeply_nested_snapshot_is_ignored(self):
        nested = "[" * 100_000 + "]" * 100_000
        for result in self.merged_in_both_orders(lambda host: nested):
            self.assertEqual((result["sessionTokens"], result["sessionCostUSD"]), (600, 1.0))
            self.assertEqual([src["host"] for src in result["remoteCostSources"]], ["desktop"])

    def test_huge_finite_numbers_from_one_host_do_not_hide_the_good_host(self):
        day = {"date": "2026-11-04", "totalTokens": 7, "totalCost": 0.5}
        for huge in (10 ** 308, 1e308):
            for keys, tokens, cost in ((("totalCost",), 600, 1.0), (("totalTokens",), 600, 1.0),
                                       (("totalCost", "totalTokens"), 600, 1.0)):
                with self.subTest(huge=type(huge).__name__, keys=keys):
                    bad = dict(day, **{key: huge for key in keys})
                    for result in self.merged_in_both_orders(
                            lambda host: snapshot(host, {"codex": {"daily": [bad, bad]}})):
                        self.assertEqual((result["sessionTokens"], result["sessionCostUSD"]),
                                         (tokens, cost))
                        self.assertEqual((result["last30DaysTokens"], result["last30DaysCostUSD"]),
                                         (tokens, cost))

    def test_huge_model_numbers_are_unknown_and_stay_finite(self):
        model = {"modelName": "huge", "totalTokens": 1e308, "cost": 1e308}
        day = {"date": "2026-11-04", "totalTokens": 7, "totalCost": 0.5, "modelBreakdowns": [model, model]}
        for result in self.merged_in_both_orders(lambda host: snapshot(host, {"codex": {"daily": [day]}})):
            self.assertEqual((result["sessionTokens"], result["sessionCostUSD"]), (607, 1.5))
            self.assertIn({"modelName": "huge", "totalTokens": 0, "costStatus": "unknown"},
                          result["daily"][0]["modelBreakdowns"])

    def test_remote_numbers_are_bounded_at_the_js_safe_integer(self):
        safe = 2 ** 53 - 1
        for value, accepted in ((safe, True), (safe + 1, False)):
            for key in ("totalTokens", "totalCost"):
                with self.subTest(value=value, key=key):
                    day = dict({"date": "2026-11-04", "totalTokens": 7, "totalCost": 0}, **{key: value})
                    result = self.merged("codex", [day])
                    self.assertEqual(bool(result["daily"]), accepted)
                    if accepted:
                        self.assertEqual(result["daily"][0][key], value)

    def test_huge_remote_token_counters_leave_local_counters_alone(self):
        keys = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheCreationTokens")
        local = {"date": "2026-11-04", "totalTokens": 5, "totalCost": 1, **{key: 2 ** 60 for key in keys}}
        remote = {"date": "2026-11-04", "totalTokens": 7, "totalCost": 0.5, **{key: 1e308 for key in keys}}
        self.write_snapshot("desktop.json", snapshot("desktop", {"codex": {"daily": [remote, remote]}}))

        merged = json.loads(self.run_cost("codex", [{"provider": "codex", "daily": [local]}]).stdout)[0]

        self.assertEqual(merged["daily"][0]["totalTokens"], 19)
        for key in keys:
            self.assertEqual(merged["daily"][0][key], 2 ** 60)

    def test_null_remote_day_cost_is_unavailable_like_an_absent_one(self):
        day = {"date": "2026-11-04", "totalTokens": 9}
        priced = dict(day, totalCost=2)
        for days, status, cost in (([day], "unknown", None), ([priced, day], "partial", 2)):
            with self.subTest(status=status):
                absent = self.merged("codex", days)
                null = self.merged("codex", [dict(item, totalCost=item.get("totalCost")) for item in days])
                self.assertEqual(null, absent)
                self.assertEqual(null["sessionTokens"], 9 * len(days))
                self.assertEqual(null["sessionCostStatus"], status)
                self.assertEqual(null["daily"][0]["costStatus"], status)
                self.assertEqual(null["daily"][0].get("totalCost"), cost)

    def test_explicit_null_local_cost_falls_back_for_null_remote_cost(self):
        local = dict(LOCAL_CLAUDE, daily=[{"date": "2026-11-04", "totalCost": None, "totalTokens": 5}])
        remote = {"date": "2026-11-04", "totalCost": None, "totalTokens": 7}
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": {"daily": [remote]}}))

        result = self.run_cost("claude", [local])

        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.strip(), json.dumps([local]))

    def test_null_local_model_cost_is_unknown_not_zero(self):
        models = [{"modelName": name, "cost": None, "totalTokens": 5}
                  for name in ("claude-opus-5-5", "local-only")]
        models.append({"modelName": "free", "cost": 0, "totalTokens": 5})
        day = {"date": "2026-11-04", "totalCost": 1.5, "totalTokens": 15, "modelBreakdowns": models}
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [dict(LOCAL_CLAUDE, daily=[day])])

        merged = json.loads(result.stdout)[0]
        self.assertIn("remoteCostSources", merged)
        breakdowns = {item["modelName"]: item for item in merged["daily"][-1]["modelBreakdowns"]}
        self.assertEqual(breakdowns["claude-opus-5-5"],
                         {"modelName": "claude-opus-5-5", "cost": 0.75, "costStatus": "partial",
                          "totalTokens": 505})
        self.assertEqual(breakdowns["local-only"],
                         {"modelName": "local-only", "costStatus": "unknown", "totalTokens": 5})
        self.assertEqual(breakdowns["free"], {"modelName": "free", "cost": 0, "totalTokens": 5})

    def test_missing_summaries_with_22_remote_days(self):
        days = [{"date": f"2026-10-{i:02}", "totalTokens": 100, "totalCost": 0.25}
                for i in range(6, 27)] + [REMOTE_CLAUDE["daily"][-1]]
        for provider in ("codex", "claude", "antigravity"):
            with self.subTest(provider=provider):
                result = self.merged(provider, days)
                self.assertEqual(len(result["daily"]), 22)
                self.assertEqual(result["daily"][-1], days[-1])
                self.assertEqual(result["sessionTokens"], 600)
                self.assertEqual(result["sessionCostUSD"], 1)
                self.assertEqual(result["last30DaysTokens"], 2700)
                self.assertEqual(result["last30DaysCostUSD"], 6.25)

    def test_any_missing_local_summary_keeps_remote_merge(self):
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))
        totals = {"sessionTokens": 1600, "sessionCostUSD": 2.5,
                  "last30DaysTokens": 4000, "last30DaysCostUSD": 5.5}
        remote = {"sessionCostUSD": 1.0, "last30DaysCostUSD": 1.5}
        for missing in [[key] for key in totals] + [list(totals)]:
            with self.subTest(missing=missing):
                local = {k: v for k, v in LOCAL_CLAUDE.items() if k not in missing}
                merged = json.loads(self.run_cost("claude", [local]).stdout)[0]
                self.assertEqual(len(merged["daily"]), 3)
                self.assertIn("remoteCostSources", merged)
                for key, total in totals.items():
                    expected = remote.get(key) if key in missing else total
                    self.assertEqual(merged.get(key), expected, key)
                for key in remote:
                    status = "partial" if key in missing else None
                    self.assertEqual(merged.get(key[:-3] + "Status"), status, key)

    def test_empty_or_invalid_days_do_not_create_summaries(self):
        for days in ([], [{"date": "2026-10-32", "totalTokens": 5}], [{}]):
            self.assertEqual(self.merged("codex", days), {"provider": "codex", "daily": []})

    def test_unpriced_history_does_not_hide_known_empty_today(self):
        day = {"date": "2026-10-06", "totalTokens": 9}
        result = self.merged("codex", [day])
        self.assertEqual((result["sessionTokens"], result["sessionCostUSD"]), (0, 0))
        self.assertEqual(result["last30DaysTokens"], 9)
        self.assertNotIn("last30DaysCostUSD", result)
        self.assertEqual(result["last30DaysCostStatus"], "unknown")
        self.assertEqual(result["daily"][0]["costStatus"], "unknown")

    def test_zero_price_and_unpriced_model_on_same_day(self):
        model = {"modelName": "test", "totalTokens": 9}
        day = {"date": "2026-11-04", "totalTokens": 9, "modelBreakdowns": [model]}
        priced = dict(day, totalCost=0, modelBreakdowns=[dict(model, cost=0)])
        result = self.merged("codex", [day, priced])
        self.assertEqual(result["sessionCostStatus"], "partial")
        self.assertEqual(result["sessionCostUSD"], 0)
        self.assertEqual(result["daily"][0]["costStatus"], "partial")
        self.assertEqual(result["daily"][0]["modelBreakdowns"],
                         [dict(model, totalTokens=18, cost=0, costStatus="partial")])

    def test_sums_remote_machine_cost_into_local_cost(self):
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        entries = json.loads(result.stdout)
        self.assertEqual(len(entries), 1)
        merged = entries[0]
        self.assertEqual(merged["provider"], "claude")
        self.assertAlmostEqual(merged["sessionCostUSD"], 2.5)
        self.assertEqual(merged["sessionTokens"], 1600)
        self.assertAlmostEqual(merged["last30DaysCostUSD"], 5.5)
        self.assertEqual(merged["last30DaysTokens"], 4000)
        self.assertEqual([day["date"] for day in merged["daily"]], ["2026-11-02", "2026-11-03", "2026-11-04"])
        today = merged["daily"][-1]
        self.assertAlmostEqual(today["totalCost"], 2.5)
        self.assertEqual(today["totalTokens"], 1600)
        self.assertEqual(today["modelsUsed"], ["claude-opus-5-5", "claude-sonnet-5-5"])
        breakdowns = {item["modelName"]: item for item in today["modelBreakdowns"]}
        self.assertAlmostEqual(breakdowns["claude-opus-5-5"]["cost"], 2.25)
        self.assertEqual(breakdowns["claude-opus-5-5"]["totalTokens"], 1500)
        self.assertAlmostEqual(breakdowns["claude-sonnet-5-5"]["cost"], 0.25)
        self.assertEqual(merged["daily"][0]["totalTokens"], 400)
        self.assertEqual(
            merged["remoteCostSources"],
            [{"host": "desktop", "generatedAt": "2026-11-04T11:00:00Z"}],
        )

    def test_without_remote_snapshots_output_is_passed_through_unchanged(self):
        raw = json.dumps([LOCAL_CLAUDE])

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), raw)
        self.assertEqual(self.real_calls(), ["cost --provider claude --format json --json-only"])

    def test_own_host_snapshot_is_never_counted(self):
        self.write_snapshot("notebook.json", snapshot("notebook", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        self.assertEqual(result.stdout.strip(), json.dumps([LOCAL_CLAUDE]))

    def test_remote_merge_can_be_disabled_for_publishing_local_only_cost(self):
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [LOCAL_CLAUDE], env_extra={"KODEXBAR_REMOTE_COST": "off"})

        self.assertEqual(result.stdout.strip(), json.dumps([LOCAL_CLAUDE]))

    def test_nan_account_cost_is_never_summed(self):
        self.write_snapshot(
            "desktop.json",
            snapshot("desktop", {"nan": {"provider": "nan", "daily": REMOTE_CLAUDE["daily"]}}),
        )

        result = self.run_cost("nan", [])

        nan = json.loads(result.stdout)[0]
        self.assertEqual(nan["provider"], "nan")
        self.assertNotIn("remoteCostSources", nan)
        self.assertFalse(any(day["date"] == "2026-11-02" for day in nan["daily"]))

    def test_malformed_snapshots_are_ignored(self):
        self.write_snapshot("broken.json", "{not json")
        self.write_snapshot("wrong.json", snapshot("other", {"claude": {"daily": "nope"}}))
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        self.assertEqual(result.returncode, 0, result.stderr)
        merged = json.loads(result.stdout)[0]
        self.assertAlmostEqual(merged["last30DaysCostUSD"], 5.5)
        self.assertEqual([src["host"] for src in merged["remoteCostSources"]], ["desktop"])

    def test_non_finite_remote_numbers_are_rejected_and_output_is_standard_json(self):
        for literal in ("Infinity", "NaN", "-Infinity"):
            with self.subTest(literal=literal):
                bad = json.dumps(snapshot("evil", {"claude": REMOTE_CLAUDE})).replace(
                    '"totalCost": 0.5', '"totalCost": ' + literal
                )
                self.assertIn(literal, bad)
                self.write_snapshot("evil.json", bad)
                self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

                result = self.run_cost("claude", [LOCAL_CLAUDE])

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                for token in ("Infinity", "NaN"):
                    self.assertNotIn(token, result.stdout)
                merged = json.loads(result.stdout)[0]
                self.assertAlmostEqual(merged["last30DaysCostUSD"], 4.0 + 1.5 + 1.0)
                self.assertEqual(merged["last30DaysTokens"], 3000 + 1000 + 600)

    def test_remote_dates_with_trailing_newline_are_rejected(self):
        remote = {"provider": "claude", "daily": [
            {"date": "2026-11-03\n", "totalCost": 9.0, "totalTokens": 9000, "modelBreakdowns": []},
        ]}
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": remote}))

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        merged = json.loads(result.stdout)[0]
        self.assertEqual([day["date"] for day in merged["daily"]], ["2026-11-03", "2026-11-04"])
        self.assertAlmostEqual(merged["last30DaysCostUSD"], 4.0)

    def test_snapshot_file_name_must_match_payload_host(self):
        self.write_snapshot("laptop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), json.dumps([LOCAL_CLAUDE]))

        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))
        result = self.run_cost("claude", [LOCAL_CLAUDE])
        merged = json.loads(result.stdout)[0]
        self.assertEqual([src["host"] for src in merged["remoteCostSources"]], ["desktop"])
        self.assertAlmostEqual(merged["last30DaysCostUSD"], 5.5)

    def test_local_error_output_is_kept_unchanged(self):
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))
        error_entries = [{"provider": "claude", "error": {"message": "no logs"}}]

        result = self.run_cost("claude", error_entries, exit_code=2)

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout.strip(), json.dumps(error_entries))

    def test_remote_only_days_are_added_when_local_has_no_daily(self):
        self.write_snapshot("desktop.json", snapshot("desktop", {"codex": dict(REMOTE_CLAUDE, provider="codex")}))
        local = {
            "provider": "codex",
            "sessionCostUSD": 0,
            "sessionTokens": 0,
            "last30DaysCostUSD": 0,
            "last30DaysTokens": 0,
            "daily": [],
        }

        result = self.run_cost("codex", [local])

        merged = json.loads(result.stdout)[0]
        self.assertAlmostEqual(merged["sessionCostUSD"], 1.0)
        self.assertAlmostEqual(merged["last30DaysCostUSD"], 1.5)
        self.assertEqual(merged["last30DaysTokens"], 1000)
        self.assertEqual([day["date"] for day in merged["daily"]], ["2026-11-02", "2026-11-04"])

    def test_invalid_future_and_out_of_window_remote_days_are_ignored(self):
        bad = {
            "provider": "claude",
            "daily": [
                {"date": "2026-11-05", "totalCost": 9, "totalTokens": 9},
                {"date": "2026-10-05", "totalCost": 9, "totalTokens": 9},
                {"date": "2026-11-4", "totalCost": 9, "totalTokens": 9},
                {"date": "2026-11-03", "totalCost": -1, "totalTokens": 9},
                {"date": "2026-11-03", "totalCost": True, "totalTokens": 9},
                {"date": "2026-11-03", "totalCost": 1, "totalTokens": "9"},
            ],
        }
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": bad}))

        merged = json.loads(self.run_cost("claude", [LOCAL_CLAUDE]).stdout)[0]

        self.assertAlmostEqual(merged["last30DaysCostUSD"], 4.0)
        self.assertEqual(merged["sessionTokens"], 1000)
        self.assertEqual(merged["daily"], LOCAL_CLAUDE["daily"])

    def test_remote_day_without_cost_still_adds_its_tokens(self):
        unpriced = {
            "provider": "claude",
            "daily": [
                {
                    "date": "2026-11-02",
                    "totalTokens": 700,
                    "modelBreakdowns": [{"modelName": "unpriced-model", "totalTokens": 700}],
                },
                {"date": "2026-11-04", "totalTokens": 300},
            ],
        }
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": unpriced}))

        result = self.run_cost("claude", [LOCAL_CLAUDE])

        self.assertEqual(result.returncode, 0, result.stderr)
        merged = json.loads(result.stdout)[0]
        self.assertAlmostEqual(merged["last30DaysCostUSD"], 4.0)
        self.assertEqual(merged["last30DaysTokens"], 4000)
        self.assertAlmostEqual(merged["sessionCostUSD"], 1.5)
        self.assertEqual(merged["sessionTokens"], 1300)
        self.assertEqual(
            merged["daily"][0],
            {
                "date": "2026-11-02",
                "totalTokens": 700,
                "costStatus": "unknown",
                "modelBreakdowns": [{"modelName": "unpriced-model", "costStatus": "unknown", "totalTokens": 700}],
            },
        )
        self.assertAlmostEqual(merged["daily"][-1]["totalCost"], 1.5)
        self.assertEqual(merged["daily"][-1]["totalTokens"], 1300)
        self.assertEqual(merged["last30DaysCostStatus"], "partial")
        self.assertEqual(merged["sessionCostStatus"], "partial")

    def test_unsupported_provider_ignores_snapshots(self):
        entry = dict(LOCAL_CLAUDE, provider="grok")
        self.write_snapshot("desktop.json", snapshot("desktop", {"grok": REMOTE_CLAUDE}))

        result = self.run_cost("grok", [entry])

        self.assertEqual(result.stdout.strip(), json.dumps([entry]))

    def test_unexpected_local_values_fall_back_to_local_output(self):
        local = dict(LOCAL_CLAUDE, daily=[{"date": "2026-11-04", "totalCost": None, "totalTokens": 5}])
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))

        result = self.run_cost("claude", [local])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.strip(), json.dumps([local]))

    def test_killing_the_wrapper_with_sigkill_also_stops_codexbar(self):
        self.assert_child_stops_when_wrapper_gets(signal.SIGKILL, -signal.SIGKILL)

    def test_terminating_the_wrapper_while_merging_also_stops_codexbar(self):
        self.assert_child_stops_when_wrapper_gets(signal.SIGTERM, 128 + signal.SIGTERM)

    def assert_child_stops_when_wrapper_gets(self, signum, expected_returncode):
        self.write_snapshot("desktop.json", snapshot("desktop", {"claude": REMOTE_CLAUDE}))
        pid_file = Path(self.tmp.name) / "child.pid"
        real = Path(self.tmp.name) / "slow-codexbar"
        real.write_text(f'#!/bin/sh\necho $$ > "{pid_file}"\nexec sleep 30\n')
        real.chmod(0o755)
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "CODEXBAR_REAL": str(real),
            "KODEXBAR_REMOTE_COST_DIR": str(self.remote_dir),
            "KODEXBAR_HOST": "notebook",
        }
        proc = subprocess.Popen(
            [str(ADAPTER), "cost", "--provider", "claude", "--format", "json", "--json-only"],
            env=env,
            stdout=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while not (pid_file.exists() and pid_file.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        child_pid = int(pid_file.read_text())

        proc.send_signal(signum)
        self.assertEqual(proc.wait(timeout=10), expected_returncode)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            os.kill(child_pid, signal.SIGKILL)
            self.fail(f"codexbar child survived the wrapper's signal {signum}")


if __name__ == "__main__":
    unittest.main()
