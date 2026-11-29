# Contributing

Thanks for helping make POS demo databases more useful.

## How to help

1. **Fork and clone** the repository, then check out the branch that matches
   your Odoo version (`18.0`, `19.0`, `saas-19.x`, `20.0` or `master`):

   ```bash
   git clone -b master https://github.com/<you>/odoo-pos-dev-demo.git
   ```

2. **Make your change** on a new branch. Demo records go in the addon's
   `data/` or `demo/` XML; keep existing XML ids stable.

3. **Run the checks** (Python standard library only):

   ```bash
   python3 .github/scripts/check_addons.py
   ```

   Then install the addon you touched in a fresh demo database to see it
   load (needs Odoo Community and Enterprise on the same branch):

   ```bash
   odoo-bin --addons-path=<community>/addons,<enterprise>,<this repo>/addons \
       -d pos_demo_test --with-demo -i pos_restaurant_extra_demo --stop-after-init
   ```

4. **Open a pull request** against the branch matching your Odoo version.
   Describe what the demo database gains and fill in the PR template. CI runs
   the same checks on every push and pull request.

## Commit messages

Follow Odoo's style: `[TAG] addon: short description`, for example
`[IMP] pos_extra_demo: add a kitchen printer`. Tags: `[ADD]`, `[IMP]`,
`[FIX]`, `[REF]`, `[REM]`.

## Questions

Ask in [Discussions](https://github.com/parp-odoo/odoo-pos-dev-demo/discussions)
rather than opening an issue.
