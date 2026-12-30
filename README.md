# Odoo POS Extra Demo Data

Odoo addons that turn a demo database into a ready-to-test Point of Sale: printers, payment terminals, self-order and more.

[![checks](https://github.com/parp-odoo/odoo-pos-dev-demo/actions/workflows/checks.yml/badge.svg?branch=master)](https://github.com/parp-odoo/odoo-pos-dev-demo/actions/workflows/checks.yml)
[![release](https://img.shields.io/github/v/release/parp-odoo/odoo-pos-dev-demo)](https://github.com/parp-odoo/odoo-pos-dev-demo/releases/latest)
[![license: LGPL-3.0](https://img.shields.io/badge/license-LGPL--3.0-blue)](LICENSE)

<p align="center"><img src="docs/demo.gif" alt="Before and after: a stock Odoo demo database, installing the addons, then the same shop with multi-currency cash, online payment and a cash drawer, and restaurant self-ordering on a phone" width="800"></p>

```bash
git clone -b master https://github.com/parp-odoo/odoo-pos-dev-demo.git && pip install -r odoo-pos-dev-demo/requirements.txt
```

Use the branch matching your Odoo: `18.0`, `19.0`, `saas-19.1` through
`saas-19.4`, `20.0`, or `master`. The addons need Odoo Community and
Enterprise on the same branch.

## Setup

1. Install `requirements.txt` in the Python environment running Odoo.
2. Copy `.env.example` to `.env` and supply the credentials for the integrations you use.
3. Add this repository's `addons` directory to Odoo's addons path.
4. Install the relevant demo addons with demo data enabled. The addons also
   auto-install when their dependencies are installed.

Demo XML is loaded only in demo databases. Existing XML ids are preserved.
Demo loaders reuse localized POS configurations and preparation displays.

POS, self-order and preparation display debug menus include a **Virtual Printer**
link. Enable developer mode with `debug=1` to show the menus. For automatic native
browser split view, install the bundled
[Chrome extension](addons/pos_extra_demo/tools/virtual_printer_extension/README.md)
(Chrome 155+).

## Addons

| Addon | Demo setup |
| --- | --- |
| `pos_extra_demo` | Receipt printers and demo online payments; fast payment where supported. From 20.0, Furniture Shop cash payments also accept USD, EUR and the store currency. |
| `pos_restaurant_extra_demo` | Restaurant/bar preparation printers, mobile self-ordering, kiosk and preparation display links. |
| `pos_l10n_in_extra_demo` | Indian furniture shop, restaurant and kiosk, preparation display, Razorpay and Pine Labs terminals. |
| `pos_up_extra_demo` | US UrbanPiper stores/providers, optional webhook URL and a quick-order debug button. |
| `pos_up_in_extra_demo` | UrbanPiper credentials/providers for the Indian restaurant. |
| `pos_hr_extra_demo` | Employee login on the main company's demo configurations, with employees named after each supported role. |
| `pos_stripe_simulator` | Sends Stripe Terminal traffic to `simulators/stripe-simulator` (development only). |
| `pos_dpopay_simulator` | Sends DPO Pay terminal traffic to `simulators/dpo-terminal` (development only); demo databases get a **DPO Simulator** payment method. |
| `pos_adyen_simulator` | Sends Adyen terminal traffic to `simulators/adyen-terminal` (development only); demo databases get an **Adyen Simulator** payment method. |
| `l10n_de_pos_cert_demo` | German furniture shop and restaurant, Fiskaly registration via local IAP, preparation display and printers. |

UrbanPiper setup is skipped when the store identifier or credentials are missing.
An absent `NGROK_URL` leaves the existing base URL unchanged. Quick demo orders
require an open POS session and a configured product and delivery provider.

## Simulators

Local servers in `simulators/` that replace payment terminals and printers during development.
They are run on their own, outside Odoo. Their Python packages are in `requirements.txt`.

| Simulator | What it replaces | Run | Default URL |
| --- | --- | --- | --- |
| [DPO Pay terminal](simulators/dpo-terminal/README.md) | DPO Pay (N-Genius push) API and terminal, used with `pos_dpopay_simulator` | `python3 server.py --port 8000` | http://127.0.0.1:8000/ |
| [Stripe Terminal](simulators/stripe-simulator/README.md) | Stripe API and Terminal JS SDK, used with `pos_stripe_simulator` | `python3 server.py --port 8099` | http://127.0.0.1:8099/ |
| [Adyen terminal](simulators/adyen-terminal/README.md) | Adyen Terminal API, terminal and webhooks, used with `pos_adyen_simulator` | `python3 server.py --port 8098` | http://127.0.0.1:8098/ |
| [iMin printer](simulators/imin/README.md) | iMin printer integration: shows printed text, receipt images and WebSocket events | `python imin.py` | http://127.0.0.1:8000/ |
| [Local thermal printer](simulators/local-thermal-printer/README.md) | 80 mm network receipt printer: raw ESC/POS on port 9100, receipts rendered as images | `python3 server.py` | http://127.0.0.1:9100/ |

Run each command from the simulator's directory. The DPO and iMin simulators both use port 8000.
To run both, start DPO on another port, for example `--port 8001`. The iMin port is set in `imin.py`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Questions go to
[Discussions](https://github.com/parp-odoo/odoo-pos-dev-demo/discussions).
Release notes are in [CHANGELOG.md](CHANGELOG.md).

## License

[LGPL-3.0](LICENSE), like Odoo Community.
