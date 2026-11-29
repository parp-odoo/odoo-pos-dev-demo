## What the demo database gains

<!-- One or two sentences: what is set up now that was not before, or what was fixed. -->

## Branch

<!-- The Odoo version this targets (master, 20.0, saas-19.4, ...). Forward-ports go in separate PRs. -->

## Checklist

- [ ] `python3 .github/scripts/check_addons.py` passes
- [ ] The touched addon installs in a fresh database with `--with-demo`
- [ ] No credentials or personal paths in the diff (use `.env`, see `.env.example`)
- [ ] README addon table updated if an addon was added or changed
