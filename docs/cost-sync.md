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

1. A systemd user timer runs `kodexbar-cost-sync` every 15 minutes.
2. It runs `codexbar-nan cost --provider <id> --format json --json-only` with `KODEXBAR_REMOTE_COST=off`, so it publishes **local-only** cost and never re-publishes merged data.
3. The snapshot keeps only daily totals and model breakdowns (`date`, `totalCost`, `totalTokens`, token kinds, `modelsUsed`, `modelBreakdowns`). Account email, organization and every other field are dropped.
4. It uploads `<host>.json` and downloads every other `*.json` into `~/.cache/kodexbar/remote-cost/`.
5. When the widget asks `codexbar-nan` for cost, the wrapper adds the other machines' daily entries inside the 30-day window to the local result: per-day totals, model breakdowns, today (`sessionCostUSD`, `sessionTokens`) and 30-day totals. The entry gains `remoteCostSources: [{host, generatedAt}]`. The widget's JSON contract is otherwise unchanged.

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

## Trust model

Every machine sharing the directory can overwrite any snapshot in it. Only enroll machines you control. Revoke a machine by deleting its line from `authorized_keys`, and stop counting it by deleting its `<host>.json` from the server and from each cache.
