# Browser recovery repair — 2026-12-15

## Scope and evidence

Base: `9756e2ee5139ddb114eb1578e2463eb510737ae3` (`main` at incident review).
Two production repairs are consolidated from the reviewed deployment utilities:

* Browser lifecycle: 120-second entry grace period, session-specific first-price
  check, tracked/cancelled entry task, 90-second entry timeout, three-relaunch
  recovery budget and manual intervention when exhausted.
* Asset selection: exact observed test identifiers, strict spot EUR/USD text
  (including U+200E before the payout and icon-font glyphs), popup-scoped rows,
  page-scoped confirmation, expected route checks, post-selection label check.
  No order interaction or access-control bypass is part of this repair.

Production evidence (UTC): last accepted price approximately 05:02; recovery
relaunch #154 at 09:35; lifecycle deployed 09:46; manual opening of the asset
menu followed by automatic spot selection and first tick at 09:53:51; 21/21
fresh-price and 20/20 advancing AI timestamp checks through 10:03:58. V2 deployed
11:34:43; first tick 11:35:09; fresh feed at 11:38:31. These are operator-provided
observations, not CI results. V2 did not emit its verified-selection message
in that startup, so recovery from an incorrect asset is not proven live.

## Offline verification

From a clean checkout, with Python 3.12+:

```sh
python tests/test_browser_recovery_regression.py
# With Playwright and its Chromium already installed:
EO_RUN_OFFLINE_CHROMIUM=1 python tests/test_browser_recovery_regression.py
```

Optionally set `EO_TEST_CHROMIUM_PATH` to an existing Chromium executable.
The test extracts the actual repository functions rather than importing broker.
The browser fixture uses synthetic HTML, intercepts requests, and simulates
route changes. It checks 16 scenarios, including the observed Unicode and
outside-popup confirmation; it does not access the provider or account.
The lifecycle tests use mocks, not a real browser relaunch.
Run the repository's existing offline suite separately before merge.

## Deployment and rollback

This branch is for review, not an instruction to deploy or merge. The VM
already runs both patches. Its `broker.py` contains separate local shadow-export
changes, and untracked files also exist. Do not overwrite it with this branch,
run `git reset --hard`, or blindly pull/checkout on the VM. The committed clean
base does not include those local changes; this branch deliberately excludes them.
Reconcile those separately and review the exact production diff before deployment.
The production file fingerprints (different from the clean repository branch):

- Original: `8c5377ecc0fc8cb7a9563414a469f763f6522f55b18e27cc511d580a80966725`
- Lifecycle only: `17e86023e2d09a9b5e546dee4c1d88d453a7f4924e4963e3826e856f2937278a`
- Both patches: `31e9c418b19e5440f805614e021f543a715351956887a720ad7fe4295360d5e1`

Production rollback copies are under `~/.eo-broker-recovery/`:
`broker.py.pre-recovery-8c5377ecc0fc.bak` and
`broker.py.pre-asset-selector-17e86023e2d0.bak`. Verify the current and backup
hashes, preserve the current file separately, and require owner approval before
restoring a backup atomically and performing a controlled service restart.
The latter backup retains lifecycle repair. Do not roll back the original
10,000-relaunch limit casually. Leave models, datasets, profile and signal gate
untouched. Daily 00:00 UTC and Sunday 20:00 UTC cron schedules remain unchanged.

## Open issues / acceptance gates

- Original 05:02 interruption cause not established.
- Full live wrong-asset recovery and scheduled restart still unverified; do not
  intentionally disrupt the production feed to force the test.
- Initial waiting path can continue asset-selection attempts; recovery budget
  resets on each accepted tick, so intermittent ticks can renew the budget.
- UI label is not a positive binding between instrument and WebSocket asset ID;
  price-range auto selection remains a heuristic.
- No search fallback if spot EUR/USD is missing, no proof all future DOM layouts
  match, and the old popup-handling logic is not redesigned here.
- No model performance claim: temporal validation, retraining and convergence
  remain independent work. Keep strict signal gate unchanged.
