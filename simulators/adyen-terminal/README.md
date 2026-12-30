# Adyen terminal simulator

Offline stand-in for the Adyen Terminal API (cloud) used by `pos_adyen`.

| Part | What it replaces |
|---|---|
| `server.py` | `terminal-api-*.adyen.com` (`/async`, `/sync`), `pal-*.adyen.com` (`capture`, `adjustAuthorisation`) and the webhooks Adyen sends to Odoo |
| `static/index.html` (served at `/`) | The physical terminal: present a card, tip, decline, cancel, go offline |
| `pos_adyen_simulator` (in `../../addons/`) | Odoo addon that sends the `pos_adyen` traffic to the simulator |

Only the Python 3.9+ standard library is needed. Terminals, transactions, scenarios and the request log are saved
to `state.json` next to `server.py` (`--state-file ""` keeps them in memory only; **Reset state** clears them).

## Run

```bash
python3 server.py --port 8098          # --auto: outcome chosen by the amount (see below); --quiet: no request log on stdout
```

Open http://localhost:8098/ for the dashboard (or `/pos_adyen_simulator/` on the Odoo server when the addon is installed).

## Use it with Odoo POS

1. Start the server.
2. Add this repository's `addons` directory to `addons_path`.
3. Install **POS Adyen Simulator** (`pos_adyen_simulator`). Development databases only.
4. If Odoo can't reach `http://localhost:8098` (Docker...), set the system parameter `pos_adyen_simulator.url`.
5. Payment method: demo databases get an **Adyen Simulator** method on every shop. Otherwise create a bank payment
   method with *Integration: Terminal*, provider *Adyen*, and any API key, merchant account and terminal identifier.
   The terminal shows up on the dashboard on the first call.

The simulator must also reach Odoo to deliver the webhooks. The addon sends the database's base URL (`web.base.url`)
with each request; set **Odoo URL** on the dashboard if the simulator needs another address.
Without webhooks, the POS still gets the result by polling every 5 seconds.

## Terminal panel (manual mode)

While a payment waits, the terminal shows the amount and the outcome buttons. Refunds wait for a button too.
- **Card**: card type returned to Odoo. Tips can be adjusted after payment on Mastercard, Visa, Amex and Discover only.
- **Tip**: shown when *Ask Customers For Tip* is enabled on the shop.
- **Online** off: requests to this terminal are rejected.
- **Card inserted**: a cancel from the POS is acknowledged but ignored, so the payment can still be approved.
- The **Test** button of the payment method shows its image on the terminal.

## Failure scenarios

| Scenario | Effect |
|---|---|
| Wrong API key / Forbidden | 401 / 403 in plain text |
| Reject next N payments or refunds | `EventNotification: Reject` instead of `ok` |
| HTTP 500 / Drop connection / Delay | Server and network errors; Odoo gives up after 10 s |
| Refuse cancels from the POS | The abort is rejected |
| Status check: NotFound | The polling finds no transaction |
| Lose / send twice / delay result webhooks | Polling, duplicate and late results |
| Next result webhook | Invalid or missing HMAC, unexpected header, unknown terminal, missing response, terminal event |
| Captures fail / Tip adjustments fail | Webhook with `success=false` |

## Auto mode amounts

Turn on **Auto mode** (or `--auto`). The transaction ends after *Outcome after* seconds, depending on the amount's
last two digits (in minor units):

| Amount | Outcome |
|---|---|
| `x.00` and others | Approved |
| `x.01` | Declined |
| `x.02` | Customer cancels on the terminal |
| `x.03` | Never completes: cancel it from the POS |
| `x.04` | Terminal goes offline during the payment |
| `x.05` | Approved, webhook lost |
| `x.06` | Insufficient funds |
| `x.07` | Wrong PIN |
| `x.08` | Terminal error |
| `x.09` | No card presented |
| `x.10` | Approved with a 10% tip, if the POS asks for tips |
| `x.11` | Request rejected |
| `x.12` | Approved, webhook with an invalid HMAC |
| `x.13` | Approved, webhook sent twice |

[Adyen's own test amounts](https://docs.adyen.com/point-of-sale/testing-pos-payments/) also work, by the last three digits:
`x1.23` declined, `x1.24` not enough balance, `x1.25` card blocked, `x1.26` card expired, `x1.34` wrong PIN,
`x1.35` PIN tries exceeded.

## Test matrix

What the `pos_adyen` code is expected to do in each case.

| Flow | How | Expected in Odoo |
|---|---|---|
| Payment | Approve | Line done, card type and transaction id saved, then a capture |
| Payment with tip | Enable tips on the shop, enter a tip, approve | Tip line on the order, payment includes the tip |
| Declined / cancelled on terminal | Any other button | "Message from Adyen", line **Retry** |
| Cashier cancels | Cancel on the payment line | Line **Retry** |
| Cancel refused | Refuse cancels, then cancel | "Cancelling the payment failed", line **Retry** while the terminal still waits |
| Cancel too late | Card inserted, cancel, then approve | Line **Retry** although the customer paid |
| Page refresh | Reload the POS while waiting, then approve | Result matched to the pending line |
| Webhook lost or invalid | Matching scenario, then approve | Line done within about 5 s, by polling; the rejection is in the Odoo log |
| Transaction unknown | Status check: NotFound = 1 while waiting | Line **Retry** |
| Wrong API key | Wrong API key = 1 | "Authentication failed", line **Retry** |
| Rejected / terminal offline | Reject = 1, or Online off, then pay | "An unexpected error occurred", line **Retry** |
| Odoo can't reach Adyen | Drop connection = 1, or delay above 10000 | "Could not connect to the Odoo server", line **Retry** |
| Terminal busy | Pay from two shops on the same terminal | The second one fails |
| Refund | Refund an Adyen order | Line done, by polling (see below) |
| Refund above the payment, or unknown payment | Refund twice, or reset the state before refunding | Refund fails |
| Tip after payment | Restaurant with tips after payment | Adjustment, then a capture of the new amount |
| Capture or adjustment fails | Matching scenario | Webhook with `success=false` (see below) |
| Test display | **Test** on the payment method | Image on the terminal; an error if offline or unauthorized |

## Observed in the `pos_adyen` code

The simulator doesn't work around these:

- **Refund webhooks are rejected.** `controllers/main.py` reads `PaymentResponse` even for a `ReversalResponse`, so
  refunds are only confirmed by polling. The dashboard shows the webhook as not accepted.
- **Failed captures are not logged with JSON webhooks.** `controllers/payment_adyen.py` reads the event code from form
  parameters. Check **Capture webhooks as an HTTP form** to reach that code; `payment_adyen` then fails on the body
  because it expects JSON.
- **The webhook answer is not `[accepted]`.** `/pos_adyen/notification` is a JSON-RPC route, so Odoo answers
  `{"result": "<Response 12 bytes [200 OK]>"}`. The simulator counts any non-empty result as accepted.
- **Cancelling a refund** sends an abort for a `Payment`. The simulator ignores it because the category doesn't match.

## Limits

- The messages follow what `pos_adyen` reads and Adyen's public message format. They were not compared with a real
  terminal.
- Decline, balance, blocked, expired, PIN, shopper cancel, busy and offline errors use the codes and texts from Adyen's
  documentation. Messages starting with `Simulated:` are not documented there; only their `ErrorCondition` is.
- Ignoring the abort of a refund is an assumption: Adyen documents aborts for payments only.
- Webhooks are sent once. Use **Resend webhook** on a transaction to send its result again.
- Receipts, partial approvals and other Terminal API requests, which `pos_adyen` doesn't use, are not simulated.
