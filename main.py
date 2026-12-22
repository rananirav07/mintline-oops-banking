"""Local desktop demo using a loopback HTTP server."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from dataclasses import asdict
import json
import secrets
import webbrowser
from bank import Bank, Customer, JsonStore

ROOT = Path(__file__).resolve().parent
bank = Bank(JsonStore(ROOT / "accounts.json"))
sessions: dict[str, str] = {}


def _parse_whole_amount(form: dict) -> int:
    try:
        return int(form["amount"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("Enter a whole-rupee amount.")


def handle(action: str, form: dict, token: str | None) -> dict:
    if action == "logout":
        sessions.pop(token, None)
        return {}
    if action == "create":
        customer = Customer(form["name"], form["mobile"], form["email"], int(form["age"]))
        number = bank.create(form["kind"], customer, form["pin"])
    elif action == "login":
        number = bank.authenticate(form["number"], form["pin"])
    else:
        number = sessions[token]

    account = bank.load(number)
    extra: dict = {}

    if action in ("login", "create"):
        sessions.pop(token, None)
        token = secrets.token_urlsafe()
        sessions[token] = number
    elif action in ("deposit", "withdraw"):
        operation = account.deposit if action == "deposit" else account.withdraw
        operation(_parse_whole_amount(form), form.get("note", ""))
        bank.save(account)
    elif action == "transfer":
        receiver = str(form.get("receiver", "")).strip()
        transfer_id = bank.transfer(number, receiver, _parse_whole_amount(form), form.get("note", ""))
        account = bank.load(number)
        extra["transfer_id"] = transfer_id
    elif action == "interest":
        extra["interest_earned"] = account.apply_interest()
        bank.save(account)
    elif action == "update":
        account.customer = Customer(
            form["name"], form["mobile"], form["email"], account.customer.age
        )
        bank.save(account, form.get("pin", ""))
    elif action == "close":
        bank.authenticate(number, form["pin"])
        account.close()
        bank.save(account)
        sessions.pop(token)
        return {}
    elif action == "settle":
        bank.authenticate(number, form["pin"])
        account.settle_and_close()
        bank.save(account)
        sessions.pop(token)
        return {}
    else:
        raise ValueError("Unknown operation.")

    rate_pct = f"{account.interest_rate * 100:g}" if account.interest_rate else "0"
    payload = dict(
        token=token,
        number=number,
        customer=asdict(account.customer),
        kind=type(account).__name__.removesuffix("Account"),
        balance=account.balance,
        money_in=account.total_in,
        money_out=account.total_out,
        limit=account.withdrawal_limit,
        minimum_balance=account.minimum_balance,
        overdraft_limit=account.overdraft_limit,
        available_overdraft=account.available_overdraft,
        interest_rate=rate_pct,
        history=[asdict(t) for t in reversed(account.history)],
    )
    payload.update(extra)
    return payload


class Handler(BaseHTTPRequestHandler):
    def reply(self, body: bytes, mime: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.reply((ROOT / "index.html").read_bytes(), "text/html")

    def do_POST(self) -> None:
        if self.headers.get("Origin") != origin or self.headers.get("Host") != origin[7:]:
            return self.send_error(403)
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = handle(self.path[1:], data, self.headers.get("X-Session"))
        except KeyError:
            result = {"error": "Please reload and sign in again."}
        except (OSError, json.JSONDecodeError):
            result = {"error": "Cannot access accounts.json. Check the file."}
        except ValueError as exc:
            result = {"error": str(exc)}
        self.reply(json.dumps(result).encode(), "application/json")


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8765), Handler) as server:
        origin = "http://127.0.0.1:8765"
        print("Open", origin, " - Press Ctrl+C to stop.")
        webbrowser.open(origin)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
