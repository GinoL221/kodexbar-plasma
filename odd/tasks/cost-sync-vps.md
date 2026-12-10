# Cost sync across machines via the VPS

Sum local token cost (claude, codex, antigravity, nan) from pc-escritorio and goldendog-notebook in the widget.
Each machine publishes its `codexbar cost` snapshot to the HostGator VPS over SSH/rsync (tailnet only, rrsync-restricted key) and pulls the others; `codexbar-nan` merges them into `cost` output so QML stays untouched.

## Specs

- S1: "el gasto sumado de lso dos equipos" — the cost section (today and 30-day USD/tokens, daily histogram) shows the sum of every machine's local cost for the same provider. Applies to providers whose cost comes from per-machine local logs (`claude`, `codex`, `antigravity`); `nan` cost comes from the account API and is never summed (see L3).
- S2: Transport is "SSH/rsync restringido (recomendado)": a dedicated key bound to `rrsync` on one VPS directory, limited to tailnet source IPs (`100.64.0.0/10`) with `restrict`; no new VPS service.
- S3: The widget stays a CLI consumer: merging happens in `scripts/codexbar-nan`; QML/`CostModel.mjs` contract unchanged. Without remote snapshots, `cost` behaves exactly as before (passthrough).
- S4: A machine never counts its own published snapshot twice, and published snapshots contain only local cost (never already-merged data) and no account identity fields.

## Tasks

- T1 [S1,S3,S4] `codexbar-nan` merges cached remote cost snapshots into `cost --provider X --format json` — route: inline — commit: 350a88c (done; 9 tests incl. SIGTERM forwarding)
- T2 [S2,S4] `scripts/kodexbar-cost-sync` publish/pull + systemd user units + install.sh + docs — route: inline — commit: 884484b (done; 5 tests; full suite 123 OK; validate-package OK)
- T3 [S2] VPS directory, restricted authorized_keys line, per-machine key and timer enablement (user runs) — route: user — commit: n/a (VPS keys + both machines configured; notebook timer and PC reinstall of 471bde4 pending)
- T4 [S1-S4] Independent verification (Risk items 2, 3) and native review — route: gentle-ai-verify — commit: n/a (done; fixes 7934e6e; native review review-5bda590c4af101d2 approved)
- T5 [S1,S4] Address native-review advisories (see L5) — route: worker — commit: 25551eb, d50c293, next fix commit (done; 135 tests OK; validate-package OK; native review review-ef30996abd123c1d approved)

## Log

- L1 (user, original request): "hace un tiempo me habias hablado de la posibilidad de para visualizar la cuota usada tanto en mi pc de escritorio como de mi notebook, conectar esa informacion a una vps no?" → then: "el gasto sumado de lso dos equipos" → transport: "SSH/rsync restringido (recomendado)" → "Implementalo".
- L2 (evidence): provider quota windows are per account (already identical on both machines); only local cost logs differ per machine. No prior memory of the earlier conversation was found.
- L3 (decision): `nan` cost is fetched from the NaN Cloud account usage API, identical on every machine; summing it would double-count, so it is excluded from merging.
- L4 (evidence, verifier task mxho1owd-1-bn1e): S1-S4 met; 31/31 byte-identical differential checks vs cb38a68 without snapshots; restricted key tested against a scratch sshd. Findings fixed in 7934e6e: local-shape merge crash -> unmerged fallback; SIGKILL orphan -> PR_SET_PDEATHSIG; trailing-newline host -> fullmatch; docs add `rrsync -munge -no-lock` and the server rsync patch-level note. Accepted as-is: remote per-kind token counts (input/output/cache) are not added when the local day lacks that field; totals are unaffected. Unverified: confinement on the VPS's own rrsync version (checked during T3).
- L5 (native review review-5bda590c4af101d2, approved, advisory only). Scope of T5:
  - (a) R4/R3-001: a provider whose local cost call fails must not silently disappear from the published snapshot. Reuse that provider's entry from this machine's last successfully published snapshot (kept locally, e.g. `~/.cache/kodexbar/cost-sync/last-published.json`, mode 600). If no provider could be collected and there is no previous entry, do not upload; exit 1 with a `kodexbar-cost-sync:` stderr message. Any provider failure prints one stderr line naming it, without changing exit 0 when the upload succeeded.
  - (b) R1-001: reject non-finite numbers (Infinity/NaN) in remote snapshots (`_is_amount` with `math.isfinite`), and never emit non-standard JSON.
  - (c) R3-004: validate remote dates with `re.fullmatch`.
  - (d) R3-002: accept a snapshot only when its file name equals `<payload host>.json`.
  - (e) R3-007: `install.sh` runs `mkdir -p "$HOME/.local/bin"` before installing `kodexbar-cost-sync`.
  - Not in scope: R3-003 (antigravity capture test), R3-005, R3-006.
- L6 (native review review-ef30996abd123c1d, approved, advisory only): R4-001/R3-001 fixed (history save failure no longer aborts the pull; warns on stderr; temp file removed). Accepted as later work: R3-002 (non-finite breakdown values trigger the unmerged fallback; safe, untested), R3-003 (install mkdir test is source-order only).
- L7 (evidence, T3 live): VPS rsync 3.2.8, /usr/bin/rrsync; authorized_keys holds one restricted line per machine (goldendog-notebook, cachyos-xPC; a duplicate was removed). `ssh kodexbar-cost-sync uptime` is refused by rrsync on both machines. Both syncs exit 0 and each cache holds the other host's snapshot. Live 30-day totals on the notebook equal local + PC exactly: claude 121.28+436.26=557.54, codex 33.83+7.94=41.77, antigravity 205.45+304.77=510.22 USD. 471bde4 fixed a live finding: an unpriced remote day (antigravity gemini-4-argon-trial, no totalCost) used to be dropped, losing its tokens.
