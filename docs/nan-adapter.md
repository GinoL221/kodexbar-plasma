# NaN Cloud usage adapter (optional)

CodexBar has no `nan` provider, and this widget only consumes the CodexBar CLI. `scripts/codexbar-nan` is an **optional, external wrapper** that closes the gap without changing that boundary: it runs the real `codexbar`, then appends one `nan` entry to the `usage` JSON, shaped like any other provider entry. The widget renders it as a normal provider and never learns that NaN exists.

The entry is built from `GET https://api.nan.builders/v1/usage` (token counts per model and day). The API reports consumption only, so quotas are configuration, not data.

## What you see

One provider, **NaN Cloud**, with one bar per model. Bars are labeled with the model name (via the CLI contract's `rateWindowLabels`) and reset on the plan's renewal day. Default labels are short on purpose: the All overview sizes its label column for "Monthly" and elides anything longer, so "DeepSeek" reads "DeepS…". Change them in `nan.json` if you prefer longer ones.

| Behavior | Detail |
| --- | --- |
| Other commands | `--version`, text output, and any `--provider` other than `all`/`nan`/`grok` for `usage` (or other than `nan` / oversized `antigravity` histories for `cost`) are passed to the real `codexbar` untouched. |
| Cost breakdown | `cost --provider nan --json` aggregates 30 days of `GET /v1/usage` rows and estimates USD equivalence via built-in model list pricing (`source: "local"`). For `cost --provider antigravity`, when local Antigravity conversation `.db` files reach CodexBar's 500-database discovery cap, the adapter runs the real `codexbar` against an ephemeral `HOME` symlinking only recent databases (last 45 days, capped below 500) so cost history stays available without touching user files. |
| Grok fallback | When `codexbar` returns an error for Grok in JSON `usage`, the adapter tries the Grok CLI instead. See [Grok fallback](#grok-fallback). |
| Exit code | The real CLI's exit code is preserved, except that `--provider grok` exits `0` when the Grok fallback succeeds. With `--provider nan` the adapter exits `1` when the NaN request fails. |
| Failure isolation | Any NaN problem (missing key, HTTP error, timeout, bad config) becomes an `error` entry for `nan`; the other providers still render. |
| Secrets | The key is sent only as a bearer header and is never printed. |

## Install

You can install the adapter automatically with the root installer:

```sh
./install.sh
```

Or install it manually:

```sh
install -m 755 scripts/codexbar-nan ~/.local/bin/codexbar-nan
```

The widget automatically discovers `~/.local/bin/codexbar-nan` if the **CLI path** setting is empty. You can also set it explicitly in widget settings. The adapter finds the real CLI through `CODEXBAR_REAL`, then `codexbar` on `PATH`, then `~/.local/bin/codexbar`, `/usr/local/bin/codexbar`, `/usr/bin/codexbar`; it never calls itself.

## API key

Plasma does not inherit variables set with your shell (for example fish universal variables), so a key exported in a terminal is invisible to the widget. Use a key file:

```sh
mkdir -p ~/.config/codexbar
install -m 600 /dev/null ~/.config/codexbar/nan-api-key
# paste the key, then press Ctrl+D (input is not echoed to history):
cat > ~/.config/codexbar/nan-api-key
```

Resolution order: `NAN_API_KEY` environment variable, then `NAN_API_KEY_FILE`, then `~/.config/codexbar/nan-api-key`. A key file readable by group or others is refused with a `chmod 600` hint.

## Quotas and renewal day

Defaults match the **Gentle** plan (DeepSeek V4 Flash 1,000M tokens, GLM 5.3 Flash 500M tokens, renewal on day 3, UTC). Override them in `~/.config/codexbar/nan.json`:

```json
{
  "renewalDay": 3,
  "models": [
    { "id": "deepseek-v4-flash", "label": "DS V4", "quota": 1000000000 },
    { "id": "glm5.3-flash", "label": "GLM", "quota": 500000000 }
  ]
}
```

- Up to 3 models; the first is the primary bar, then secondary, then tertiary.
- `renewalDay` is clamped to short months (day 31 renews on the 30th in November).
- The period runs from the most recent renewal to the next one; only usage inside it is counted. The exact renewal time of day is not exposed by the API, so midnight UTC is assumed.
- Models returned by the API but absent from this file are ignored.

## Grok fallback

Grok Build CLI 2.x stores its session in a format that some `codexbar` builds cannot read, so Grok fails even though you are signed in. For JSON `usage` requests, the adapter then runs `grok usage --json` once and replaces the failed entry with its result (`source: "cli"`).

- **When it runs:** only after `codexbar` returned an error or timed out for Grok. Working entries never trigger it.
- **When it does not:** with `--source web`, `oauth` or `api`, or with `--account`, `--account-index` or `--all-accounts`. The Grok CLI only reports its active login, so it cannot stand in for another account.
- **If it fails:** the original `codexbar` error is kept, with no extra message.
- **Account email:** read from `~/.grok/auth.json`, then from `grok whoami` if the file has none. A working Grok entry without an email is completed from the file only.
- **Discovery:** `GROK_BIN`, then `grok` on `PATH`, then `~/.local/bin/grok`, `/usr/local/bin/grok`, `/usr/bin/grok`. Set `GROK_BIN` to an empty value to turn the fallback off.

Setting the Grok source to `web` in CodexBar's `config.json` does not turn the fallback off; only the `--source` option does.

## Environment knobs

| Variable | Default | Purpose |
| --- | --- | --- |
| `CODEXBAR_REAL` | discovered | Path to the real `codexbar`. |
| `NAN_API_BASE_URL` | `https://api.nan.builders` | API origin (used by the tests). |
| `NAN_TIMEOUT` | `8` | Request timeout in seconds. |
| `NAN_NOW` | current time | Fixed UTC time `YYYY-MM-DDTHH:MM:SSZ` (used by the tests). |
| `GROK_BIN` | discovered | Path to the Grok CLI; an empty value disables the fallback. |
| `GROK_CLI_TIMEOUT` | `10` | Timeout in seconds for `grok usage --json`. |
| `CODEXBAR_ANTIGRAVITY_DB_LIMIT` | `500` | Threshold of Antigravity `.db` files above which `cost --provider antigravity` runs with a pruned recent-DB view. |

## Remote cost summaries

With [cost sync](cost-sync.md) enabled, JSON cost requests for Claude, Codex and Antigravity merge other hosts' daily rows. A successful local `daily: []` with no usage may omit summaries. With at least one valid remote day, the adapter reconstructs today's and rolling 30-day amounts. A CLI failure, missing daily list or incomplete nonempty local summary is not evidence of zero usage.

`sessionCostStatus` and `last30DaysCostStatus` qualify each period independently. `costStatus` applies to a day or model. Without a marker the normal numeric contract applies. `partial` means the number is only a known subtotal; `unknown` means the price is omitted, not zero. Tokens remain available. An empty today in an otherwise populated window has zero tokens and zero cost. These markers describe merged output only; publication still disables merging.

Other hosts' snapshots are checked before summing. Local amounts are not bounded.

| Remote value | Result |
| --- | --- |
| Unreadable, invalid or too deeply nested file | File skipped. |
| Day `totalCost` absent or `null` | Tokens kept; price marked `unknown` or `partial`. |
| Day `totalCost` or `totalTokens` negative, non-numeric, non-finite or above 2^53 − 1 (`Number.MAX_SAFE_INTEGER`); `totalTokens` absent or `null` | Day skipped. |
| Model `cost` invalid or above the bound | Model price unknown. |
| Model `totalTokens` invalid or above the bound | Counted as 0. |
| Input, output or cache tokens invalid or above the bound | Not added. |

An explicit `null` `totalCost` in the local output is not a remote value: if a remote row lands on that day, the local output is returned unchanged.

## Partial Antigravity reads

`codexbar` skips Antigravity conversation databases that change while it reads them. It still exits `0`, with lower totals and `historyCoverageIsEstablished: false`. For JSON `cost --provider antigravity`, the adapter then runs `codexbar` again, up to two more times, and prints the last successful result. It does not retry when there are no local Antigravity databases, and it starts no new attempt once 10 seconds have passed. If Antigravity keeps writing, the total can stay low until the next refresh.

The flag is ignored for other providers: Claude and Codex also report `false` for complete histories.

## Verify

```sh
~/.local/bin/codexbar-nan usage --provider nan --format json --json-only
python3 -m unittest tests.test_codexbar_nan
```
