#!/usr/bin/env python3
"""Adyen Terminal API (cloud) simulator.

A dependency-free mock of the endpoints used by Odoo's ``pos_adyen``:

    POST /<test|live>/async                                      Payment, Reversal, Abort
    POST /<test|live>/sync                                       TransactionStatus, Display
    POST /<test|live>/pal/servlet/Payment/v52/capture
    POST /<test|live>/pal/servlet/Payment/v52/adjustAuthorisation

plus what Adyen sends back to Odoo:

    /pos_adyen/notification       result of a payment or refund
    /payment/adyen/notification   result of a capture or tip adjustment

The dashboard at ``/`` plays the role of the physical terminal and injects API and webhook failures.

    python3 server.py --port 8098            # --auto: outcomes driven by the amount's cents

State is saved to state.json (see --state-file) and survives restarts.
"""

import argparse
import base64
import json
import re
import secrets
import socket
import string
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

STATIC_DIR = Path(__file__).resolve().parent / "static"
API_PATH = re.compile(r"^/(?P<env>test|live)/(?:(?P<terminal>async|sync)|pal/servlet/Payment/v52/(?P<pal>capture|adjustAuthorisation))$")
MAX_LOG = 300
ZERO_DECIMAL_CURRENCIES = {"CLP", "ISK", "JPY", "KRW", "PYG", "UGX", "VND", "XAF", "XOF", "XPF"}
THREE_DECIMAL_CURRENCIES = {"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"}

# Card types (`cardType` in AdditionalResponse); Odoo allows tip adjustment on the first four only.
CARDS = {
    "mc": "Mastercard", "visa": "Visa", "amex": "American Express", "discover": "Discover",
    "maestro": "Maestro", "bcmc": "Bancontact",
}

# Outcomes a transaction can end with; the dashboard buttons and the auto mode use these keys.
# `error` is Adyen's ErrorCondition; `message` and `reason` (refusalReason) go in AdditionalResponse.
# Sources: docs.adyen.com/point-of-sale/testing-pos-payments and /point-of-sale/error-scenarios.
OUTCOMES = {
    "approve": {"label": "Approve", "status": "approved"},
    "decline": {"label": "Decline", "status": "declined", "error": "Refusal", "message": "DECLINED", "reason": "214 Declined online"},
    "insufficient_funds": {"label": "Insufficient funds", "status": "declined", "error": "Refusal", "message": "NOT_ENOUGH_BALANCE", "reason": "210 Not enough balance"},
    "card_blocked": {"label": "Card blocked", "status": "declined", "error": "Refusal", "message": "BLOCK_CARD", "reason": "199 Card blocked"},
    "card_expired": {"label": "Card expired", "status": "declined", "error": "Refusal", "message": "CARD_EXPIRED", "reason": "228 Card expired"},
    "wrong_pin": {"label": "Wrong PIN", "status": "declined", "error": "WrongPIN", "message": "INVALID_PIN", "reason": "129 Invalid online PIN"},
    "pin_tries": {"label": "PIN tries exceeded", "status": "declined", "error": "Refusal", "message": "PIN_TRIES_EXCEEDED", "reason": "128 Online PIN tries exceeded"},
    "cancel_terminal": {"label": "Cancel on terminal", "status": "cancelled", "error": "Cancel", "message": "SHOPPER_CANCELLED", "reason": "Shopper Cancelled"},
    # Adyen documents the ErrorCondition of these two, but not their message.
    "timeout": {"label": "No card presented", "status": "cancelled", "error": "Cancel", "message": "Simulated: no card presented"},
    "error": {"label": "Terminal error", "status": "failed", "error": "DeviceOut", "message": "Simulated: terminal error"},
}
# Outcomes decided by the simulator itself. Only the message of "busy" is documented by Adyen.
INTERNAL_OUTCOMES = {
    "aborted": {"label": "Aborted by the POS", "status": "cancelled", "error": "Aborted", "message": "Simulated: cancelled by the POS"},
    "busy": {"label": "Terminal busy", "status": "failed", "error": "Busy", "message": "Forbidden Request, Service Dialogue PaymentRequest is in Progress"},
    "original_not_found": {"label": "Original payment not found", "status": "failed", "error": "NotFound", "message": "Simulated: original payment not found"},
    "over_refund": {"label": "Refund exceeds the payment", "status": "failed", "error": "Refusal", "message": "Simulated: refund exceeds the payment"},
}
ALL_OUTCOMES = {**OUTCOMES, **INTERNAL_OUTCOMES}

# Auto mode: last two digits of the amount in minor units (e.g. 10.01 -> "01").
MAGIC_CENTS = {
    "00": ("approve", "Approve (also every amount not listed)"),
    "01": ("decline", "Decline"),
    "02": ("cancel_terminal", "Customer cancels on the terminal"),
    "03": (None, "Never completes: cancel it from the POS"),
    "04": ("offline", "Terminal goes offline during the payment"),
    "05": ("webhook_lost", "Approved, webhook lost: found by polling"),
    "06": ("insufficient_funds", "Insufficient funds"),
    "07": ("wrong_pin", "Wrong PIN"),
    "08": ("error", "Terminal error"),
    "09": ("timeout", "No card presented"),
    "10": ("tip", "Approve with a 10% tip (if the POS asks for tips)"),
    "11": ("reject", "Request rejected by Adyen"),
    "12": ("bad_hmac", "Approved, webhook with an invalid HMAC"),
    "13": ("webhook_duplicate", "Approved, webhook sent twice"),
}

# Adyen's own test amounts: last three digits in minor units (e.g. 41.23 -> "123").
ADYEN_TEST_AMOUNTS = {
    "123": "decline", "124": "insufficient_funds", "125": "card_blocked", "126": "card_expired",
    "134": "wrong_pin", "135": "pin_tries",
}

# One-shot alterations of the next webhook, one per check in pos_adyen's controller.
TAMPERS = {
    "": "Send it as is",
    "bad_hmac": "Invalid HMAC",
    "missing_hmac": "No HMAC",
    "wrong_header": "Unexpected header (protocol 2.0)",
    "unknown_terminal": "Terminal not registered in Odoo",
    "missing_response": "No Response section",
    "event": "Terminal event instead of a result",
}

DEFAULT_SETTINGS = {
    "auto_mode": False,
    "auto_delay": 3.0,          # seconds before the auto outcome
    "api_key": "",              # empty: any non-empty key is accepted
    "odoo_url": "",             # empty: the URL announced by pos_adyen_simulator
    "capture_form": False,      # capture/adjust webhooks as an HTTP POST form instead of JSON
}

DEFAULT_SCENARIOS = {
    "unauthorized_next": 0,     # next N calls answer 401
    "forbidden_next": 0,        # next N calls answer 403
    "reject_next": 0,           # next N payments/refunds are rejected (EventNotification)
    "http_500_next": 0,         # next N calls answer HTTP 500 (not JSON)
    "drop_connection_next": 0,  # next N calls close the socket without answering
    "status_not_found_next": 0,  # next N status checks answer NotFound
    "abort_refused": False,     # aborts are rejected
    "slow_ms": 0,               # delay before every answer (Odoo gives up after 10 s)
    "webhook_lost_next": 0,     # next N payment webhooks are never sent
    "webhook_duplicate_next": 0,  # next N payment webhooks are sent twice
    "webhook_delay_ms": 0,      # delay before every webhook
    "webhook_tamper": "",       # see TAMPERS, applies to the next payment webhook
    "capture_fails": False,     # CAPTURE webhook with success=false
    "adjust_fails": False,      # AUTHORISATION_ADJUSTMENT webhook with success=false
}


class ApiError(Exception):
    """Answer with an HTTP error; `payload` is JSON when it is a dict, plain text otherwise."""

    def __init__(self, status, payload):
        super().__init__(str(payload))
        self.status = status
        self.payload = payload


class DropConnection(Exception):
    pass


def sim_error(status, message):
    return ApiError(status, {"errorMessage": message})


def pal_error(status, code, message):
    return ApiError(status, {"status": status, "errorCode": code, "message": message, "errorType": "validation"})


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def adyen_time():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def psp_reference():
    return "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(16))


def currency_decimals(currency):
    if currency in ZERO_DECIMAL_CURRENCIES:
        return 0
    return 3 if currency in THREE_DECIMAL_CURRENCIES else 2


def to_minor(amount, currency):
    """Amounts are kept in minor units (integers); the Terminal API uses major units."""
    try:
        return int((Decimal(str(amount)) * 10 ** currency_decimals(currency)).to_integral_value())
    except (InvalidOperation, ValueError):
        raise ApiError(400, {"errorMessage": f"Invalid amount: {amount}"}) from None


def to_major(minor, currency):
    return float(Decimal(minor) / 10 ** currency_decimals(currency))


def rejection(header, message):
    return {
        "SaleToPOIRequest": {
            "MessageHeader": {
                "ProtocolVersion": "3.0", "MessageClass": "Event", "MessageCategory": "Event",
                "MessageType": "Notification", "SaleID": header.get("SaleID"), "POIID": header.get("POIID"),
                "DeviceID": secrets.token_hex(5),
            },
            "EventNotification": {
                "EventToNotify": "Reject",
                "EventDetails": urlencode({"message": message}),
                "TimeStamp": adyen_time(),
            },
        },
    }


class State:
    def __init__(self, path, auto_mode):
        self.path = Path(path) if path else None
        self.lock = threading.RLock()
        self.data = self._load()
        if auto_mode:
            self.data["settings"]["auto_mode"] = True

    def _empty(self):
        return {
            "settings": deepcopy(DEFAULT_SETTINGS),
            "scenarios": deepcopy(DEFAULT_SCENARIOS),
            "terminals": {},
            "transactions": {},
            "images": {},
            "log": [],
        }

    def _load(self):
        data = self._empty()
        if self.path and self.path.exists() and self.path.stat().st_size:
            try:
                stored = json.loads(self.path.read_text())
                for key, value in stored.items():
                    if key in ("settings", "scenarios"):
                        data[key].update(value)
                    else:
                        data[key] = value
            except (OSError, ValueError) as error:
                print(f"Ignoring unreadable state file {self.path}: {error}")
        return data

    def save(self):
        if not self.path:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        tmp.replace(self.path)

    def reset(self):
        settings = self.data["settings"]
        self.data = self._empty()
        self.data["settings"] = settings

    def terminal(self, poi_id):
        return self.data["terminals"].setdefault(poi_id, {
            "poi_id": poi_id, "online": True, "card_inserted": False, "card": "mc",
            "current": None, "image_time": None, "created": now_iso(),
        })

    def log(self, entry):
        self.data["log"].insert(0, {"time": now_iso(), **entry})
        del self.data["log"][MAX_LOG:]

    def consume(self, key):
        scenarios = self.data["scenarios"]
        if scenarios[key] > 0:
            scenarios[key] -= 1
            return True
        return False


# -------------------------------------------------------------------------------------------
# Calls from the simulator to Odoo
# -------------------------------------------------------------------------------------------

class Webhooks:
    def __init__(self, state):
        self.state = state

    def send(self, txn, path, payload, *, form=False, times=1):
        """Post `payload` to Odoo from a thread, so that the current API call is answered first."""
        base_url = (self.state.data["settings"]["odoo_url"] or txn["odoo_url"] or "").rstrip("/")
        if not base_url:
            txn["history"].append([now_iso(), "webhook not sent: Odoo URL unknown"])
            return
        # Never answer Odoo and call it back at the very same time: the POS must see the "ok" first.
        delay = 0.3 + self.state.data["scenarios"]["webhook_delay_ms"] / 1000
        threading.Thread(
            target=self._post, args=(txn, base_url + path, deepcopy(payload), form, times, delay), daemon=True,
        ).start()

    def _post(self, txn, url, payload, form, times, delay):
        time.sleep(delay)
        body = (urlencode(payload) if form else json.dumps(payload)).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
        if txn["db"]:
            headers["X-Odoo-Database"] = txn["db"]
        for _ in range(times):
            started = time.time()
            try:
                with urlopen(Request(url, data=body, headers=headers), timeout=20) as response:
                    status, answer = response.status, response.read(2000).decode(errors="replace")
            except HTTPError as error:
                status, answer = error.code, error.read(2000).decode(errors="replace")
            except (OSError, ValueError) as error:
                status, answer = 0, str(error)
            accepted = status == 200 and self._is_accepted(answer)
            with self.state.lock:
                verdict = "accepted by Odoo" if accepted else f"NOT accepted by Odoo (HTTP {status or 'unreachable'})"
                txn["history"].append([now_iso(), f"webhook {urlsplit(url).path}: {verdict}"])
                self.state.log({
                    "endpoint": f"→ {urlsplit(url).path}", "poi_id": txn["poi_id"], "reference": txn["service_id"],
                    "request": payload, "status": status, "accepted": accepted, "response": answer,
                    "ms": int((time.time() - started) * 1000),
                })
                self.state.save()

    @staticmethod
    def _is_accepted(answer):
        """Odoo answers "[accepted]", wrapped in a JSON-RPC result by /pos_adyen/notification (null if ignored)."""
        try:
            answer = json.loads(answer)
        except ValueError:
            return "[accepted]" in answer
        return bool(answer.get("result")) if isinstance(answer, dict) else answer == "[accepted]"

    def send_result(self, txn, *, faults=True):
        """Notify the payment or refund result; `faults` applies the webhook scenarios."""
        scenarios = self.state.data["scenarios"]
        payload = {"SaleToPOIResponse": deepcopy(txn["response"])}
        times = 1
        if faults:
            if self.state.consume("webhook_lost_next"):
                txn["history"].append([now_iso(), "webhook lost"])
                return
            times += self.state.consume("webhook_duplicate_next")
            tamper, scenarios["webhook_tamper"] = scenarios["webhook_tamper"], ""
            if tamper:
                txn["history"].append([now_iso(), f"webhook altered: {TAMPERS[tamper]}"])
                payload = self._tamper(payload, tamper)
        self.send(txn, "/pos_adyen/notification", payload, times=times)

    @staticmethod
    def _tamper(payload, tamper):
        message = payload["SaleToPOIResponse"]
        header = message["MessageHeader"]
        body = message[f"{header['MessageCategory']}Response"]
        if tamper in ("bad_hmac", "missing_hmac"):
            additional = dict(parse_qsl(body["Response"]["AdditionalResponse"]))
            additional.pop("metadata.pos_hmac", None)
            if tamper == "bad_hmac":
                additional["metadata.pos_hmac"] = "0" * 64
            body["Response"]["AdditionalResponse"] = urlencode(additional)
        elif tamper == "wrong_header":
            header["ProtocolVersion"] = "2.0"
        elif tamper == "unknown_terminal":
            header["POIID"] = "UNKNOWN-000000000"
        elif tamper == "missing_response":
            del body["Response"]
        elif tamper == "event":
            return rejection(header, "Terminal event")
        return payload

    def send_modification(self, txn, event_code, reference, psp, amount, success, reason=""):
        """Standard Adyen webhook sent after a capture or an authorisation adjustment."""
        item = {
            "eventCode": event_code,
            "success": "true" if success else "false",
            "reason": reason,
            "pspReference": psp,
            "originalReference": reference,
            "merchantReference": txn["transaction_id"],
            "merchantAccountCode": txn["merchant_account"] or "",
            "eventDate": adyen_time(),
        }
        if self.state.data["settings"]["capture_form"]:
            payload = {**item, "value": amount["value"], "currency": amount["currency"], "live": "false"}
            self.send(txn, "/payment/adyen/notification", payload, form=True)
            return
        payload = {"live": "false", "notificationItems": [{"NotificationRequestItem": {**item, "amount": amount}}]}
        self.send(txn, "/payment/adyen/notification", payload)


# -------------------------------------------------------------------------------------------
# Adyen API
# -------------------------------------------------------------------------------------------

class AdyenApi:
    def __init__(self, state):
        self.state = state
        self.webhooks = Webhooks(state)

    @property
    def data(self):
        return self.state.data

    def handle(self, match, query, headers, payload):
        if self.state.consume("drop_connection_next"):
            raise DropConnection()
        if self.state.consume("http_500_next"):
            raise ApiError(500, "Internal Server Error")
        api_key = headers.get("x-api-key")
        expected_key = self.data["settings"]["api_key"]
        if self.state.consume("unauthorized_next") or not api_key or (expected_key and api_key != expected_key):
            raise ApiError(401, "Unauthorized")
        if self.state.consume("forbidden_next"):
            raise ApiError(403, "Forbidden")
        if match["pal"]:
            return self._modification(match["pal"], payload)

        request = payload.get("SaleToPOIRequest")
        header = request.get("MessageHeader") if isinstance(request, dict) else None
        if not isinstance(header, dict) or not header.get("POIID") or not header.get("ServiceID"):
            raise ApiError(400, {"errorMessage": "Invalid SaleToPOIRequest"})
        category = header.get("MessageCategory")
        handler = {
            ("async", "Payment"): self._payment,
            ("async", "Reversal"): self._reversal,
            ("async", "Abort"): self._abort,
            ("sync", "TransactionStatus"): self._transaction_status,
            ("sync", "Display"): self._display,
        }.get((match["terminal"], category))
        if not handler or f"{category}Request" not in request:
            raise ApiError(400, {"errorMessage": f"{category} is not simulated on /{match['terminal']}"})
        terminal = self.state.terminal(header["POIID"])
        if not terminal["online"]:
            return rejection(header, "Did not receive a response from the POI.")
        return handler(terminal, header, request[f"{category}Request"], {**query, "env": match["env"]})

    # ----- payments and refunds -----------------------------------------------------------

    def _new_transaction(self, header, sale_data, amount, currency, query):
        acquirer_data = parse_qs(sale_data.get("SaleToAcquirerData") or "")
        txn = {
            "id": f"{header['POIID']}:{header['ServiceID']}",
            "type": header["MessageCategory"],
            "header": header,
            "poi_id": header["POIID"],
            "service_id": header["ServiceID"],
            "sale_transaction": sale_data.get("SaleTransactionID") or {},
            "transaction_id": (sale_data.get("SaleTransactionID") or {}).get("TransactionID"),
            "metadata": {key: values[0] for key, values in acquirer_data.items() if key.startswith("metadata.")},
            "ask_tip": acquirer_data.get("tenderOption") == ["AskGratuity"],
            "pre_auth": acquirer_data.get("authorisationType") == ["PreAuth"],
            "amount": amount,
            "currency": currency,
            "decimals": currency_decimals(currency),
            "tip": 0,
            "authorized": 0,
            "captured": None,
            "refunded": 0,
            "original": None,
            "busy_with": None,
            "merchant_account": None,
            "status": "pending",
            "outcome": None,
            "auto": None,
            "psp": None,
            "poi_transaction_id": None,
            "response": None,
            "env": query["env"],
            "odoo_url": query.get("odoo_url", ""),
            "db": query.get("db", ""),
            "created": now_iso(),
            "history": [[now_iso(), "received"]],
        }
        self.data["transactions"][txn["id"]] = txn
        return txn

    def _is_duplicate(self, header):
        return f"{header['POIID']}:{header['ServiceID']}" in self.data["transactions"]

    def _magic(self, amount):
        if not self.data["settings"]["auto_mode"]:
            return None
        if outcome := ADYEN_TEST_AMOUNTS.get(f"{amount % 1000:03d}"):
            return outcome
        return MAGIC_CENTS.get(f"{amount % 100:02d}", MAGIC_CENTS["00"])[0]

    def _payment(self, terminal, header, request, query):
        requested = request["PaymentTransaction"]["AmountsReq"]
        amount = to_minor(requested["RequestedAmount"], requested["Currency"])
        return self._start(terminal, header, request["SaleData"], amount, requested["Currency"], query)

    def _reversal(self, terminal, header, request, query):
        sale_data = request["SaleData"]
        currency = parse_qs(sale_data.get("SaleToAcquirerData") or "").get("currency", ["EUR"])[0]
        amount = to_minor(request["ReversedAmount"], currency)
        reference = request["OriginalPOITransaction"]["POITransactionID"]["TransactionID"]
        return self._start(terminal, header, sale_data, amount, currency, query, reference)

    def _start(self, terminal, header, sale_data, amount, currency, query, original_reference=None):
        magic = self._magic(amount)
        if self.state.consume("reject_next") or magic == "reject":
            return rejection(header, f"Unknown POIID {header['POIID']}")
        if self._is_duplicate(header):
            return rejection(header, "Duplicate ServiceID")
        txn = self._new_transaction(header, sale_data, amount, currency, query)
        current = self.data["transactions"].get(terminal["current"] or "")
        if current and current["status"] == "pending":
            txn["busy_with"] = current["service_id"]
            self.finish(txn, "busy")
            return "ok"
        if header["MessageCategory"] == "Reversal":
            original = self._find_payment(original_reference)
            if not original:
                self.finish(txn, "original_not_found")
                return "ok"
            txn["original"] = original["id"]
            if amount > original["authorized"] - original["refunded"]:
                self.finish(txn, "over_refund")
                return "ok"
        terminal["current"] = txn["id"]
        terminal["image_time"] = None
        if self.data["settings"]["auto_mode"]:
            txn["auto"] = magic
            if magic:
                timer = threading.Timer(self.data["settings"]["auto_delay"], self._apply_auto, args=(txn,))
                timer.daemon = True
                timer.start()
        return "ok"

    def _apply_auto(self, txn):
        with self.state.lock:
            # The state may have been reset, or the transaction ended, in the meantime.
            if self.data["transactions"].get(txn["id"]) is not txn or txn["status"] != "pending":
                return
            action = txn["auto"]
            scenarios = self.data["scenarios"]
            if action == "offline":
                txn["auto"] = None
                self.state.terminal(txn["poi_id"])["online"] = False
                txn["history"].append([now_iso(), "terminal went offline"])
            elif action == "tip":
                self.finish(txn, "approve", tip=txn["amount"] // 10)
            elif action in ("webhook_lost", "webhook_duplicate"):
                scenarios[f"{action}_next"] += 1
                self.finish(txn, "approve")
            elif action == "bad_hmac":
                scenarios["webhook_tamper"] = "bad_hmac"
                self.finish(txn, "approve")
            else:
                self.finish(txn, action)
            self.state.save()

    def _find_payment(self, reference):
        """Match a POITransactionID ("<tender reference>.<PSP reference>") or a PSP reference."""
        psp = str(reference or "").rsplit(".", 1)[-1]
        return next((
            txn for txn in self.data["transactions"].values()
            if psp and txn["psp"] == psp and txn["type"] == "Payment" and txn["status"] == "approved"
        ), None)

    def finish(self, txn, outcome_key, tip=0):
        """End a pending transaction the way the terminal would, then notify Odoo."""
        if txn["status"] != "pending":
            raise sim_error(400, f"Transaction is already {txn['status']}")
        outcome = ALL_OUTCOMES[outcome_key]
        terminal = self.state.terminal(txn["poi_id"])
        approved = outcome["status"] == "approved"
        txn["status"] = outcome["status"]
        txn["outcome"] = outcome_key
        txn["history"].append([now_iso(), outcome["label"]])
        txn["psp"] = psp_reference()
        txn["poi_transaction_id"] = f"{secrets.token_hex(2)}00{int(time.time() * 1000)}.{txn['psp']}"
        if approved:
            txn["tip"] = max(int(tip), 0) if txn["ask_tip"] else 0
            txn["authorized"] = txn["amount"] + txn["tip"]
            if original := self.data["transactions"].get(txn["original"] or ""):
                original["refunded"] += txn["amount"]
        txn["response"] = self._result_message(txn, outcome, terminal["card"])
        if terminal["current"] == txn["id"]:
            terminal["current"] = None
            terminal["card_inserted"] = False
        self.webhooks.send_result(txn)

    def _result_message(self, txn, outcome, card):
        approved = outcome["status"] == "approved"
        additional = {"pspReference": txn["psp"], "tid": txn["poi_id"].rsplit("-", 1)[-1]}
        response = {"Result": "Success" if approved else "Failure"}
        if not approved:
            response["ErrorCondition"] = outcome["error"]
            additional["message"] = outcome["message"]
            if outcome.get("reason"):
                additional["refusalReason"] = outcome["reason"]
            if txn["busy_with"]:
                additional["serviceId"] = txn["busy_with"]
        elif txn["type"] == "Payment":
            additional.update(cardType=card, cardHolderName="J. DOE", cardSummary="9999", expiryDate="3/2030")
        response["AdditionalResponse"] = urlencode({**additional, **txn["metadata"]})

        poi_transaction = {"TransactionID": txn["poi_transaction_id"], "TimeStamp": adyen_time()}
        body = {
            "POIData": {"POITransactionID": poi_transaction, "POIReconciliationID": "1000"},
            "SaleData": {"SaleTransactionID": txn["sale_transaction"]},
            "PaymentReceipt": [],
            "Response": response,
        }
        if txn["type"] == "Reversal":
            body["ReversedAmount"] = to_major(txn["amount"], txn["currency"])
        else:
            amounts = {}
            if approved:
                amounts = {"Currency": txn["currency"], "AuthorizedAmount": to_major(txn["authorized"], txn["currency"])}
                if txn["tip"]:
                    amounts["TipAmount"] = to_major(txn["tip"], txn["currency"])
            body["PaymentResult"] = {
                "OnlineFlag": True,
                "AmountsResp": amounts,
                "PaymentInstrumentData": {
                    "PaymentInstrumentType": "Card",
                    "CardData": {"PaymentBrand": card, "MaskedPan": "541333 **** 9999", "EntryMode": ["Contactless"]},
                },
            }
        return {
            "MessageHeader": {**txn["header"], "MessageType": "Response"},
            f"{txn['type']}Response": body,
        }

    # ----- abort, status and display --------------------------------------------------------

    def _abort(self, terminal, header, request, query):
        if self.data["scenarios"]["abort_refused"]:
            return rejection(header, "Abort refused")
        reference = request["MessageReference"]
        txn = self.data["transactions"].get(f"{header['POIID']}:{reference['ServiceID']}")
        # An abort is always acknowledged with "ok", even when it comes too late or matches nothing.
        if txn and txn["status"] == "pending":
            if txn["type"] != reference["MessageCategory"]:
                txn["history"].append([now_iso(), f"abort ignored: it targets a {reference['MessageCategory']}"])
            elif terminal["card_inserted"]:
                txn["history"].append([now_iso(), "abort ignored: the card is being processed"])
            else:
                self.finish(txn, "aborted")
        return "ok"

    def _sync_response(self, header, name, content):
        return {"SaleToPOIResponse": {"MessageHeader": {**header, "MessageType": "Response"}, name: content}}

    def _transaction_status(self, terminal, header, request, query):
        reference = request["MessageReference"]
        txn = self.data["transactions"].get(f"{header['POIID']}:{reference['ServiceID']}")
        if self.state.consume("status_not_found_next") or not txn or txn["type"] != reference["MessageCategory"]:
            response = {"Result": "Failure", "ErrorCondition": "NotFound", "AdditionalResponse": "message=Transaction+not+found"}
            return self._sync_response(header, "TransactionStatusResponse", {"Response": response})
        if txn["status"] == "pending":
            response = {"Result": "Failure", "ErrorCondition": "InProgress", "AdditionalResponse": "message=Transaction+in+progress"}
            return self._sync_response(header, "TransactionStatusResponse", {"Response": response})
        txn["history"].append([now_iso(), "result read by polling"])
        message = deepcopy(txn["response"])
        return self._sync_response(header, "TransactionStatusResponse", {
            "MessageReference": reference,
            "Response": {"Result": "Success"},
            "RepeatedMessageResponse": {
                "MessageHeader": message.pop("MessageHeader"),
                "RepeatedResponseMessageBody": message,
            },
        })

    def _display(self, terminal, header, request, query):
        results = []
        for output in request["DisplayOutput"]:
            if output["OutputContent"].get("PredefinedContent", {}).get("ReferenceID") == "Image":
                self.data["images"][terminal["poi_id"]] = output["OutputContent"]["OutputText"][0]["Text"]
                terminal["image_time"] = time.time()
            results.append({
                "Device": output.get("Device"), "InfoQualify": output.get("InfoQualify"),
                "Response": {"Result": "Success"},
            })
        return self._sync_response(header, "DisplayResponse", {"OutputResult": results})

    # ----- capture and tip adjustment -----------------------------------------------------

    def _modification(self, operation, payload):
        reference = payload.get("originalReference")
        amount = payload.get("modificationAmount") or {}
        txn = self._find_payment(reference)
        if not payload.get("merchantAccount"):
            raise pal_error(403, "901", "Invalid Merchant Account")
        if not txn:
            raise pal_error(422, "167", "Original pspReference required for this operation")
        if not isinstance(amount.get("value"), int) or amount["value"] <= 0:
            raise pal_error(422, "137", "Invalid amount specified")
        txn["merchant_account"] = payload["merchantAccount"]
        psp = psp_reference()
        capture = operation == "capture"
        reason = ""
        if self.data["scenarios"]["capture_fails" if capture else "adjust_fails"]:
            reason = "Refused by the simulator"
        elif capture and txn["captured"] is not None:
            reason = "Payment already captured"
        elif capture and amount["value"] > txn["authorized"]:
            reason = "Insufficient balance on payment"
        label = "capture" if capture else "adjustment"
        if reason:
            txn["history"].append([now_iso(), f"{label} of {amount['value']} failed: {reason}"])
        else:
            txn["captured" if capture else "authorized"] = amount["value"]
            txn["history"].append([now_iso(), f"{label}: {amount['value']} (minor units)"])
        event_code = "CAPTURE" if capture else "AUTHORISATION_ADJUSTMENT"
        self.webhooks.send_modification(txn, event_code, reference, psp, amount, not reason, reason)
        return {"pspReference": psp, "response": f"[{operation}-received]"}


# -------------------------------------------------------------------------------------------
# Dashboard API (/sim/...)
# -------------------------------------------------------------------------------------------

def sim_route(state, api, method, path, body):
    data = state.data
    if method == "GET" and path == "/sim/state":
        return {
            **{key: data[key] for key in ("settings", "scenarios", "terminals", "log")},
            "transactions": list(reversed(data["transactions"].values()))[:100],
            "outcomes": {key: value["label"] for key, value in OUTCOMES.items()},
            "all_outcomes": {key: value["label"] for key, value in ALL_OUTCOMES.items()},
            "cards": CARDS,
            "tampers": TAMPERS,
            "magic_amounts": {
                **{f"x.{cents}": label for cents, (_key, label) in MAGIC_CENTS.items()},
                **{f"x{end[0]}.{end[1:]}": f"{OUTCOMES[key]['label']} (Adyen test amount)" for end, key in ADYEN_TEST_AMOUNTS.items()},
            },
        }
    if method != "POST":
        raise sim_error(405, "Method not allowed")
    if path == "/sim/reset":
        state.reset()
        return {"ok": True}
    for name, defaults in (("settings", DEFAULT_SETTINGS), ("scenarios", DEFAULT_SCENARIOS)):
        if path == f"/sim/{name}":
            if body.get("webhook_tamper", "") not in TAMPERS:
                raise sim_error(400, "Unknown webhook alteration")
            try:
                values = {key: type(defaults[key])(value) for key, value in body.items() if key in defaults}
            except (TypeError, ValueError):
                raise sim_error(400, "Invalid value") from None
            if any(isinstance(value, (int, float)) and value < 0 for value in values.values()):
                raise sim_error(400, "Negative value")
            data[name].update(values)
            return data[name]
    parts = [unquote(part) for part in path.split("/")[2:]]
    if parts[0] == "terminals" and len(parts) == 2:
        if body.get("card", "mc") not in CARDS:
            raise sim_error(400, "Unknown card")
        terminal = state.terminal(parts[1])
        terminal.update({key: bool(body[key]) for key in ("online", "card_inserted") if key in body})
        terminal["card"] = body.get("card", terminal["card"])
        return terminal
    if parts[0] == "terminals" and len(parts) == 3 and parts[2] == "delete":
        data["terminals"].pop(parts[1], None)
        data["images"].pop(parts[1], None)
        return {"ok": True}
    if parts[0] == "transactions" and len(parts) == 3:
        txn = data["transactions"].get(parts[1])
        if not txn:
            raise sim_error(404, "Transaction not found")
        if parts[2] == "resend":
            if not txn["response"]:
                raise sim_error(400, "Transaction in progress")
            api.webhooks.send_result(txn, faults=False)
        elif parts[2] in OUTCOMES:
            api.finish(txn, parts[2], tip=to_minor(body.get("tip") or 0, txn["currency"]))
        else:
            raise sim_error(400, "Unknown outcome")
        return txn
    raise sim_error(404, "Not found")


class Handler(BaseHTTPRequestHandler):
    server_version = "AdyenSimulator/1.0"
    state = None
    api = None
    quiet = False

    def log_message(self, fmt, *args):
        if not self.quiet:
            super().log_message(fmt, *args)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _send(self, status, payload):
        """JSON for dicts, plain text for strings (Adyen's "ok" and its authentication errors)."""
        if isinstance(payload, str):
            self._send_bytes(status, payload.encode(), "text/plain; charset=utf-8")
        else:
            self._send_bytes(status, json.dumps(payload).encode(), "application/json")

    def _send_bytes(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise ApiError(400, {"errorMessage": "Invalid JSON body"}) from None
        return body if isinstance(body, dict) else {}

    def _dispatch(self, method):
        url = urlsplit(self.path)
        path = url.path
        state, api = self.state, self.api
        if method == "GET" and path in ("/", "/index.html"):
            return self._send_bytes(200, (STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        if method == "GET" and (image := re.fullmatch(r"/sim/terminals/([^/]+)/image", path)):
            content = state.data["images"].get(unquote(image[1]))
            if not content:
                return self._send(404, {"errorMessage": "No image"})
            return self._send_bytes(200, base64.b64decode(content), "image/png")

        started = time.time()
        status, response, body = 200, None, {}
        match = API_PATH.match(path) if method == "POST" else None
        try:
            body = self._read_json() if method == "POST" else {}
            if match and state.data["scenarios"]["slow_ms"]:
                time.sleep(state.data["scenarios"]["slow_ms"] / 1000)
            with state.lock:
                if match:
                    response = api.handle(match, dict(parse_qsl(url.query)), self.headers, body)
                elif path.startswith("/sim/"):
                    response = sim_route(state, api, method, path, body)
                else:
                    raise ApiError(404, {"errorMessage": "Not found"})
                # Serialized under the lock: `response` may be a live transaction.
                response = json.loads(json.dumps(response))
        except ApiError as error:
            status, response = error.status, error.payload
        except DropConnection:
            status, response = 0, "connection dropped"
        except (KeyError, TypeError, AttributeError, IndexError) as error:
            status, response = 400, {"errorMessage": f"Malformed request: {error!r}"}
        if match:
            self._log_call(match, body, status, response, started)
        elif method == "POST":
            with state.lock:
                state.save()
        if status == 0:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.close_connection = True
            return None
        return self._send(status, response)

    def _log_call(self, match, body, status, response, started):
        request = body.get("SaleToPOIRequest")
        header = request.get("MessageHeader") if isinstance(request, dict) else None
        header = header if isinstance(header, dict) else {}
        category = header.get("MessageCategory")
        if category == "Display":
            body = {"SaleToPOIRequest": {"MessageHeader": header, "DisplayRequest": "(image)"}}
        with self.state.lock:
            self.state.log({
                "endpoint": f"{match['env']} {match['terminal'] or match['pal']}{f' · {category}' if category else ''}",
                "poi_id": header.get("POIID", ""),
                "reference": header.get("ServiceID") or body.get("originalReference") or "",
                "request": body, "status": status, "response": response,
                "ms": int((time.time() - started) * 1000),
            })
            self.state.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8098)
    parser.add_argument("--state-file", default=str(Path(__file__).resolve().parent / "state.json"),
                        help='where to persist the state ("" keeps it in memory only)')
    parser.add_argument("--auto", action="store_true", help="start with auto mode on (outcome from the amount's cents)")
    parser.add_argument("--quiet", action="store_true", help="don't log every request")
    args = parser.parse_args()

    state = State(args.state_file, args.auto)
    Handler.state = state
    Handler.api = AdyenApi(state)
    Handler.quiet = args.quiet
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Adyen simulator on http://localhost:{args.port}/ (auto mode: {state.data['settings']['auto_mode']})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
