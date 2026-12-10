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
- T3 [S2] VPS directory, restricted authorized_keys line, per-machine key and timer enablement (user runs) — route: user — commit: n/a
- T4 [S1-S4] Independent verification (Risk items 2, 3) and native review — route: gentle-ai-verify — commit: n/a

## Log

- L1 (user, original request): "hace un tiempo me habias hablado de la posibilidad de para visualizar la cuota usada tanto en mi pc de escritorio como de mi notebook, conectar esa informacion a una vps no?" → then: "el gasto sumado de lso dos equipos" → transport: "SSH/rsync restringido (recomendado)" → "Implementalo".
- L2 (evidence): provider quota windows are per account (already identical on both machines); only local cost logs differ per machine. No prior memory of the earlier conversation was found.
- L3 (decision): `nan` cost is fetched from the NaN Cloud account usage API, identical on every machine; summing it would double-count, so it is excluded from merging.
- L4 (evidence, verifier task mxho1owd-1-bn1e): S1-S4 met; 31/31 byte-identical differential checks vs cb38a68 without snapshots; restricted key tested against a scratch sshd. Findings fixed in 7934e6e: local-shape merge crash -> unmerged fallback; SIGKILL orphan -> PR_SET_PDEATHSIG; trailing-newline host -> fullmatch; docs add `rrsync -munge -no-lock` and the server rsync patch-level note. Accepted as-is: remote per-kind token counts (input/output/cache) are not added when the local day lacks that field; totals are unaffected. Unverified: confinement on the VPS's own rrsync version (checked during T3).
