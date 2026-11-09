# Edge residue from the Phase 0 spikes

Everything below was established read-only on 2026-10-21 (key last-write
times, `reg export`, file times, and the Phase 0 snapshots in
`spikes\phase0\state\containment\S*.json.gz`). Nothing in the registry was
changed while writing this document.

## 1. `HKCU\Software\Microsoft\Edge\PreferenceMACs\WatchTracker` (created by the spikes)

| | |
|---|---|
| Created | 2026-10-21 ~11:30Z (16:59–17:00 local), first `--profile-directory=WatchTracker` run; absent in snapshots S0–S4, present in S5 |
| Last written | 2026-10-21T11:31:55Z (last Phase 0 Edge test) |
| Contents | 20 string values (64-hex HMACs, one per protected Edge preference) and one subkey `extensions.settings` with 11 values |
| Owner | Edge itself: it stores preference MACs per *profile folder name* here. The project never writes it |
| Backup | `docs\phase0\evidence\edge-PreferenceMACs-WatchTracker.reg` |

**Phase 1 keeps this key**: the website launcher uses the same profile name
(`WatchTracker`, under `data\browser`), so Edge would recreate it at the next
launch anyway. It contains no project data.

### Safe cleanup (only if you stop using the website)

1. Close every Edge window the website opened (or run `.\Stop-Web.ps1`).
   Check that no Edge process uses the project profile:
   `Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object CommandLine -match 'MAS-CLI'`
   must print nothing.
2. Back it up: `reg export "HKCU\Software\Microsoft\Edge\PreferenceMACs\WatchTracker" WatchTracker-backup.reg /y`
3. Delete exactly this key (and its `extensions.settings` subkey):
   `reg delete "HKCU\Software\Microsoft\Edge\PreferenceMACs\WatchTracker" /f`
4. Optionally delete the project's browser profile folder (`data\browser`, and
   the spike profiles under `spikes\phase0\state\*\edge-profile`).

Do not touch the sibling keys (`Default`, `Profile 5`, `Profile 6`): they
belong to other Edge profiles.

## 2. `HKCU\Software\Microsoft\Edge\PreferenceMACs\Default` (overwritten, NOT restorable)

| | |
|---|---|
| Last written before the spikes | 2026-10-17T12:04:05Z (snapshots S0, S2) |
| Overwritten | 2026-10-21T11:24:51Z (16:54:51 local) by the unmitigated spike-3 Edge run (window S2→S3), which used the default profile folder name `Default` in the spike's own user-data directory |
| Value names (all 64-hex HMAC strings) | `extensions.install.initiallist`, `session.restore_on_startup`, `homepage_is_newtabpage`, `browser.show_home_button`, `homepage`, `extensions.install.initialprovidername`, `default_search_provider_data.template_url_data`, `safebrowsing.incidents_sent`, `media.storage_id_salt`, `media.cdm.origin_data`, `extensions.ui.developer_mode`, `session.startup_urls`, `enterprise_signin.policy_recovery_token`, `pinned_tabs`, `prefs.preference_reset_time`, `search_provider_overrides`, `schedule_to_flush_to_disk`, `edge.services.account_id`, `edge.services.last_username`, `google.services.last_signed_in_username`; plus 14 values under `Default\extensions.settings` |
| Current state | `docs\phase0\evidence\edge-PreferenceMACs-Default-current.reg` |

**Could not be restored:** all 20 values and the 14 `extensions.settings`
values. The snapshots recorded key metadata (value count, last-write time),
not value data, and no other copy exists, so it is not even known which of
the values actually changed. They will not be reconstructed.

**Impact assessment (evidence + one assumption):** there is no `Default`
profile folder in `%LOCALAPPDATA%\Microsoft\Edge\User Data` (only `Profile 5`
and `Profile 6`), so no existing Edge profile uses these MACs. *Assumption:*
if a `Default` profile is ever created again, Edge computes fresh MACs for it;
in the worst case Edge treats protected settings of a re-created `Default`
profile as changed and resets them to defaults.

## 3. Your real Edge profile (`Profile 5`) was opened for 8 seconds

Found while preparing this document; not detected in Phase 0.

| Evidence | |
|---|---|
| `PreferenceMACs\Profile 5` last write | 2026-10-19T11:26:13Z in every snapshot S0–S5, now **2026-10-21T11:31:56Z** (17:01:56 local) |
| `User Data\Local State`, `Last Browser`, `Last Version`, `Variations` | modified 17:01:56 |
| `User Data\Profile 5\…` | LevelDB `LOG`/`LOG.old` files, `Network\Cookies` + journal, `Cache\Cache_Data\data_3`, `DIPS-wal`, `EdgeCoupons\…\000003.log` modified 17:01:48–17:01:56 |
| Timing | exactly the lifetime of the `--inprivate` trial of `spikes\phase0\spike3_edge_close.py` (launched 17:01:48, closed 17:01:56); 5 `msedge.exe` processes outside the spike profile were seen right after it |
| Not caused by | the mitigated normal-mode run (snapshot window S4→S5 shows no change under `User Data` and the `Profile 5` key unchanged) |

~~**Conclusion:** launching Edge with `--inprivate` … started Edge on your
default user-data directory.~~ **Corrected 2026-10-21 (Phase 1 audit): this
attribution was wrong.** The writes happened at 17:01:48 *and* 17:01:56 - the
two moments the spike closed an Edge app window with WM_CLOSE (the "normal"
trial at 17:01:48, the "inprivate" trial at 17:01:56). The Phase 1 containment
audit reproduced it without `--inprivate`:

| Run | How Edge was closed | Your `Profile 5` touched? |
|---|---|---|
| Phase 0 spike 3 (unmitigated), snapshot S2-S3 | forced kill | no |
| Phase 0 spike 3 (mitigated), snapshot S4-S5 | forced kill | no |
| Phase 0 close test, "normal" trial | WM_CLOSE (like clicking X) | yes, 17:01:48 |
| Phase 0 close test, "inprivate" trial | WM_CLOSE | yes, 17:01:56 |
| Phase 1 audit session (`Start-Web`, project profile `data\browser`) | WM_CLOSE | **yes, 17:56:34** - `Preferences`, `Secure Preferences`, `Network\Cookies`, cache, `Sync Data`, `Session Storage`, `Local State`, `Last Browser`, `PreferenceMACs\Profile 5` |

**Current conclusion (evidence + one unconfirmed hypothesis):** when an Edge
window that uses a separate `--user-data-dir` is *closed normally*, an Edge
instance runs briefly on your **default** user-data directory and opens its
last-used profile (`Profile 5`). *Hypothesis, not verified:* Edge's
background/"startup boost" relaunch after the last window closes. Edge writes
these files itself, as when you open Edge for a few seconds; no project data
goes there and nothing was deleted. The writes cannot be undone; they need no
repair. Confirming the cause needs at least one more run that touches
`Profile 5` again, so it waits for your decision (see the Phase 1 report).
Your default browser is also Edge (`MSEdgeHTM`), so `Start-Web -Browser default`
opens the site in `Profile 5` directly.
