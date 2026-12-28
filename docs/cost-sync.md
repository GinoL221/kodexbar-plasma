# Cost Sync Across Machines

Optional. Sums the **local** token-cost estimate of several machines (for example a desktop and a notebook) so each widget shows the combined spend.

## What is summed

| Provider | Summed | Why |
|----------|--------|-----|
| `claude`, `codex`, `antigravity` | Yes | `codexbar cost` reads each machine's own local logs, so every machine sees only its own usage. |
| `nan` | No | NaN Cloud cost comes from the account usage API and is already identical on every machine. |

Quota windows (session, weekly, monthly) are per account and already match across machines; they are not synced.

## How it works

```text
machine A                        rsync target (e.g. VPS dir)             machine B
kodexbar-cost-sync ──upload──►   A.json  B.json   ◄──upload── kodexbar-cost-sync
                   ◄─download──                    ──download─►
~/.cache/kodexbar/remote-cost/B.json            ~/.cache/kodexbar/remote-cost/A.json
        │                                                │
codexbar-nan cost --provider X  ── sums local + remote daily entries ──► widget
```

1. A systemd user calendar timer schedules `kodexbar-cost-sync` at each quarter hour, with a randomized delay of up to 60 seconds (and systemd timer accuracy may add further delay). With `Persistent=true`, if one or more scheduled times were missed while the timer was inactive, systemd coalesces them into one catch-up activation when the timer becomes active; the randomized delay also applies to that activation.
2. It runs `codexbar-nan cost --provider <id> --format json --json-only` with `KODEXBAR_REMOTE_COST=off`, so it publishes **local-only** cost and never re-publishes merged data.
3. The snapshot keeps only daily totals and model breakdowns (`date`, `totalCost`, `totalTokens`, token kinds, `modelsUsed`, `modelBreakdowns`). Account email, organization and every other field are dropped.
4. It uploads `<host>.json` and downloads every other `*.json` into `~/.cache/kodexbar/remote-cost/`.
5. When the widget asks `codexbar-nan` for cost, the wrapper adds the other machines' daily entries inside the 30-day window to the local result: per-day totals, model breakdowns, today (`sessionCostUSD`, `sessionTokens`) and 30-day totals. The entry gains `remoteCostSources: [{host, generatedAt}]`. See [price completeness](nan-adapter.md#remote-cost-summaries) for the optional merged-output fields. An empty local history no longer hides valid remote days. `—` means no known price; `≥` marks a known subtotal. Missing visible providers that support cost reporting also make the overview incomplete. An explicit day total is authoritative even when the CLI omits an individual model price; the model remains unpriced. Hover or keyboard-focus the primary model to inspect model prices and token counts. The histogram uses tokens across the visible window when any displayed day has an incomplete price.

Without snapshots in the cache, `cost` behaves exactly as before. A snapshot from the machine's own host name is ignored. Malformed snapshots are skipped: a snapshot is accepted only when its file name equals `<payload host>.json`, dates are strict `YYYY-MM-DD`, and amounts must be finite non-negative numbers (`Infinity`/`NaN` are rejected). `codexbar-nan` never emits non-standard JSON. If the local `cost` call fails, its output is returned untouched.

## Setup

The recommended target is a directory on a server reached only through a private network (for example Tailscale), using a dedicated SSH key restricted with `rrsync`.

### 1. Server (once)

```bash
mkdir -p ~/kodexbar-cost && chmod 700 ~/kodexbar-cost
command -v rrsync    # shipped with rsync >= 3.2.4 (Ubuntu 24.04: /usr/bin/rrsync)
```

### 2. Each machine

Create a dedicated key without a passphrase. The timer cannot unlock one, and the server-side restriction below limits what the key can do:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519_kodexbar_cost -C "$(hostname) kodexbar-cost-sync"
```

Append the public key to the server user's `~/.ssh/authorized_keys` on **one line**, prefixed with the restriction:

```text
restrict,from="100.64.0.0/10,fd7a:115c:a1e0::/48",command="rrsync -munge -no-del -no-lock /home/<user>/kodexbar-cost" ssh-ed25519 AAAA... <host> kodexbar-cost-sync
```

- `restrict` disables shell, PTY and every kind of forwarding.
- `from=` accepts the key only from Tailscale addresses. Adjust it if you use another private network.
- `rrsync` confines the key to that one directory. `-munge` neutralizes symlinks, `-no-del` forbids deletions, and `-no-lock` lets two machines sync at the same time; by default rrsync allows one run at a time.
- The confinement is only as good as the server's rsync. Keep its security updates applied (`rsync --version`, distribution security updates): recent rsync releases fixed directory-escape issues in restricted mode.

Add an SSH alias to `~/.ssh/config`:

```text
Host kodexbar-cost-sync
    HostName <server private-network name>
    Port <ssh port>
    User <user>
    IdentityFile ~/.ssh/id_ed25519_kodexbar_cost
    IdentitiesOnly yes
```

Point the sync at it, run it once, then enable the timer:

```bash
mkdir -p ~/.config/kodexbar
printf '{"target": "kodexbar-cost-sync:"}\n' > ~/.config/kodexbar/cost-sync.json
kodexbar-cost-sync && ls ~/.cache/kodexbar/remote-cost/
systemctl --user enable --now kodexbar-cost-sync.timer
```

`install.sh` installs `~/.local/bin/kodexbar-cost-sync` and the user units, but it never enables them.

## Configuration and exit codes

| Setting | Meaning |
|---------|---------|
| `~/.config/kodexbar/cost-sync.json` `target` | rsync destination ending in `:` or `/` (an SSH alias or a local directory). |
| `KODEXBAR_HOST` | Overrides the host name used for `<host>.json` (default: system host name). Must match `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`. |
| `KODEXBAR_REMOTE_COST=off` | Makes `codexbar-nan` ignore remote snapshots. |
| `KODEXBAR_REMOTE_COST_DIR` | Overrides the cache directory `codexbar-nan` reads. |

If the local `cost` output has an unexpected shape, `codexbar-nan` prints it unmerged rather than hiding the Cost section. While merging, `codexbar` runs as a child of `codexbar-nan` and is terminated with it, even on `SIGKILL` (Linux parent-death signal).

`kodexbar-cost-sync` exits `0` on success, `2` when it is not configured (or the host name or `codexbar-nan` is invalid), and `1` when an rsync upload or download fails, or when no provider cost could be collected and there is no previous entry (nothing is uploaded). On failure the existing cache is kept, so the last pulled figures stay in use.

If a provider's local `cost` call fails, the entry from this machine's last successfully published snapshot (`~/.cache/kodexbar/cost-sync/last-published.json`, mode `600`) is republished instead of dropping the provider, so a transient failure does not erase this machine's spend on the other machines. Each such provider prints one stderr line `kodexbar-cost-sync: <provider>: local cost unavailable; ...` (reusing the previous entry, or noting there is none); the exit code stays `0` when the upload succeeds.

If the Antigravity read is still [partial](nan-adapter.md#partial-antigravity-reads) after the retries, the sync compares it with this machine's last published snapshot and keeps, for each of the last 30 days, the one with more tokens. When that restores any day, it prints `kodexbar-cost-sync: antigravity: local cost incomplete; keeping higher published days`; no message does not mean the read was complete. The next complete read replaces everything, even if it is lower. So does any read once no local Antigravity database is left.

## Safe rollout after a reinstall

Use this checklist **before** following the timer instructions above. These are operator steps, not part of installation. Do not use a sync run as a read-only check: it uploads first.

1. Keep the replacement desktop timer disabled. Check `systemctl --user is-enabled kodexbar-cost-sync.timer` and `systemctl --user is-active kodexbar-cost-sync.timer` on both machines. Record the existing state; coordinate a quiet interval with no scheduled uploads. Verify distinct logical host names, matching time zones, the same CLI version and the same approved revision (`git rev-parse HEAD`). After explicit installation approval, run `./install.sh` from that revision on each machine. Check the widget uses the installed wrapper and reload Plasma only with permission. Do not change SSH settings.
2. Even with the timer disabled, the widget can double-count a locally rediscovered session when reading the retired host's cached history. Do not rely on the displayed total until the comparison passes. Before **any** desktop upload, compare local-only Codex dates with the retired host's history using disposable copies, no network, and an isolated HOME/cache. Compare 2026-12-04 by token categories, models, amounts and, where available, original session/event identities. Include other session sources in the audit, not just native Codex. Never refresh the live cache. Matching daily totals are a warning, not identity proof. Retain all unique history and the already corrected Claude records; never restore an unfiltered backup.
3. If overlapping events are confirmed, choose one authoritative source per duplicated event. Prefer retaining the retired host's historical contribution and excluding imported duplicates from the new publisher's input. This tool has **no session-level exclusion or deduplication**. If sources cannot be separated safely, stop and plan a separately approved migration; do not edit snapshots or discard a whole day with unique events. For this particular date, 2027-01-03 is the first local date outside the inclusive 30-day window. Waiting is a window-only mitigation: recheck actual local summaries, daily rows and other dates before enabling publication.
4. Compare a frozen server inventory obtained by an authorized read-only export with each machine's cache. In fish, run `sha256sum ~/.cache/kodexbar/remote-cost/*.json` on each machine. Compare by basename and hash against the **same** export, excluding that machine's own file. For three hosts, each active machine should see its peer plus the retired host. Check payload host, schema, generation time and provider coverage; a fresh timestamp alone does not rule out a reused provider. Stop on missing, stale or extra files. Do not compare the two directory hashes directly.
5. With permission and only after resolving overlap, perform one controlled manual publication per active host (`kodexbar-cost-sync`). Recheck the inventory; the first publisher may need a subsequent pull. Each new publication changes timestamps, so compare provider payloads when comparing different generations. At a common local date, compare each provider's daily token and USD sums, model breakdowns, today and the inclusive last 30 days, not calendar-month totals. Compare only these fields, never raw account output. Count each host once, including the local CLI instead of its own snapshot; do not sum account-level NaN across machines. Investigate any mismatch or fallback warning.
6. On both widgets check selected-provider amounts, model tooltip, histogram and All totals with the same enabled providers. Check unknown vs partial prices and a genuinely zero day. Only after both machines agree, duplicate risk is cleared and activation is approved, run `systemctl --user enable --now kodexbar-cost-sync.timer` on the desktop. Verify `systemctl --user list-timers kodexbar-cost-sync.timer` and repeat the comparison after the first scheduled run. If duplicates appear, stop further publication with `systemctl --user disable --now kodexbar-cost-sync.timer` and investigate without restoring archived snapshots.

## Trust model

Every machine sharing the directory can overwrite any snapshot in it. Only enroll machines you control. Revoke a machine by deleting its line from `authorized_keys`, and stop counting it by deleting its `<host>.json` from the server and from each cache.
