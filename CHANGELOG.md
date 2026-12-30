# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `pos_adyen_simulator` and `simulators/adyen-terminal`: an offline Adyen
  terminal that also sends the webhooks, with an **Adyen Simulator** payment
  method in demo databases.

### Changed

- The demo GIF now shows the repository's use case: a stock demo database,
  the install, then the same shop and restaurant set up by the addons, with
  an animated mascot. `docs/demo/` holds the scripts that regenerate it.

## [1.2.0] - 2026-11-29

First tagged release. Covers everything since the repository started.

### Added

- `pos_stripe_simulator` and `simulators/stripe-simulator`: an offline Stripe
  Terminal (API server and JS SDK stand-in) for testing `pos_stripe` without
  a reader.
- `pos_dpopay_simulator` and `simulators/dpo-terminal`: an offline DPO Pay
  terminal, with a **DPO Simulator** payment method in demo databases.
- `simulators/imin`: a mock iMin printer server.
- `l10n_de_pos_cert_demo`: German furniture shop and restaurant with Fiskaly
  registration through a local IAP endpoint.
- `pos_hr_extra_demo`: employees for each POS role on the main company's
  demo configurations.
- **Virtual Printer** debug menu in POS, self-order and preparation display,
  plus a Chrome extension for native split view.
- Receipt printer cash drawers, quick UrbanPiper test orders and fast payment
  in the furniture shop.
- Multi-currency cash payments (USD, EUR and the store currency) in the
  furniture shop.
- Dark mode enabled automatically in POS, and HTML rendering of receipts in
  the backend.
- `LICENSE` (LGPL-3.0), `CONTRIBUTING.md`, issue and pull request templates,
  and a CI workflow that compiles Python, parses XML and checks manifests.

### Changed

- Demo configuration consolidated into `pos_extra_demo` and
  `pos_restaurant_extra_demo`; localized addons reuse their POS
  configurations and preparation displays.
- UrbanPiper demo data follows the provider pricelist change.
- Marc Demo gets POS user access.
- Demo employees no longer have PINs.
- All addon manifests are now at version 1.2.0 (the simulator addons were at
  1.0).

### Fixed

- `pos_up_extra_demo` quick orders use product template IDs.
- `pos_l10n_in_extra_demo` dependencies and manifest license.
- Personal absolute paths removed from the Stripe simulator README.

[1.2.0]: https://github.com/parp-odoo/odoo-pos-dev-demo/releases/tag/v1.2.0
