"""Single-user banking simulation. All amounts are integer rupees."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import copy
import hashlib
import json
import re
import secrets

DEPOSIT_LIMIT = 10000
SAVINGS_WITHDRAWAL_LIMIT = 5000
SAVINGS_MIN_BALANCE = 500
SAVINGS_INTEREST_RATE = Decimal("0.04")
SAVINGS_INTEREST_ROUNDING = ROUND_HALF_UP
CURRENT_WITHDRAWAL_LIMIT = 20000
CURRENT_OVERDRAFT_LIMIT = 10000


@dataclass(frozen=True)
class Customer:
    """Immutable customer profile with basic domain validation."""

    name: str
    mobile: str
    email: str
    age: int

    def __post_init__(self) -> None:
        if not self.name.strip() or self.age < 18:
            raise ValueError("Enter a name and an age of at least 18.")
        if not re.fullmatch(r"[0-9]{10}", self.mobile):
            raise ValueError("Enter a 10-digit mobile number.")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", self.email):
            raise ValueError("Check your email address.")


@dataclass(frozen=True)
class Transaction:
    """Immutable ledger entry. Defaults preserve compatibility with older JSON logs."""

    amount: int
    time: str
    balance: int
    note: str = ""
    transaction_type: str = ""
    transfer_id: str = ""
    counterparty: str = ""

    def __post_init__(self) -> None:
        if not self.transaction_type:
            inferred = "deposit" if self.amount > 0 else "withdrawal"
            object.__setattr__(self, "transaction_type", inferred)


class Account(ABC):
    """Abstract bank account enforcing shared ledger invariants and debit hooks."""

    def __init__(
        self,
        number: str,
        customer: Customer,
        history: tuple[Transaction, ...] | list[Transaction] = (),
        closed: bool = False,
    ) -> None:
        self.number = number
        self.customer = customer
        self.__history = list(history)
        self.__closed = bool(closed)

    @property
    def history(self) -> tuple[Transaction, ...]:
        return tuple(self.__history)

    @property
    def balance(self) -> int:
        return self.__history[-1].balance if self.__history else 0

    @property
    def closed(self) -> bool:
        return self.__closed

    @property
    def total_in(self) -> int:
        return sum(t.amount for t in self.__history if t.amount > 0)

    @property
    def total_out(self) -> int:
        return sum(-t.amount for t in self.__history if t.amount < 0)

    @property
    def minimum_balance(self) -> int:
        return 0

    @property
    def overdraft_limit(self) -> int:
        return 0

    @property
    def available_overdraft(self) -> int:
        return max(0, self.overdraft_limit + min(0, self.balance))

    @property
    def interest_rate(self) -> Decimal:
        return Decimal("0")

    @property
    @abstractmethod
    def withdrawal_limit(self) -> int:
        """Maximum amount per debit operation in this simulation."""

    @abstractmethod
    def _validate_debit(self, amount: int) -> None:
        """Enforce account-type-specific balance, minimum balance, or overdraft rules."""

    @abstractmethod
    def _validate_closure(self) -> None:
        """Enforce account-type-specific closure preconditions."""

    def deposit(self, amount: int, note: str = "") -> None:
        if self.closed or type(amount) is not int or not 0 < amount <= DEPOSIT_LIMIT:
            raise ValueError(
                f"Use whole rupees between 1 and {DEPOSIT_LIMIT:,} on an active account."
            )
        self._append_transaction(amount, transaction_type="deposit", note=note)

    def withdraw(self, amount: int, note: str = "") -> None:
        if self.closed or type(amount) is not int or not 0 < amount <= self.withdrawal_limit:
            raise ValueError(
                f"Use whole rupees between 1 and {self.withdrawal_limit:,} on an active account."
            )
        self._validate_debit(amount)
        self._append_transaction(-amount, transaction_type="withdrawal", note=note)

    def apply_interest(self, year: int | None = None) -> int:
        raise ValueError("Interest does not apply to this account type.")

    def settle_and_close(self) -> int:
        raise ValueError("Settlement closure is only available for savings accounts.")

    def receive_transfer(
        self,
        sender_number: str,
        amount: int,
        transfer_id: str,
        note: str = "",
        timestamp: str = "",
    ) -> None:
        """Credit an incoming transfer without applying the cash deposit cap."""
        if self.closed:
            raise ValueError("Receiver account is closed.")
        if sender_number == self.number:
            raise ValueError("Cannot transfer to the same account.")
        if type(amount) is not int or amount <= 0:
            raise ValueError("Transfer amount must be a positive whole rupee.")
        if not transfer_id:
            raise ValueError("Transfer ID is required.")
        self._append_transaction(
            amount,
            transaction_type="transfer_in",
            note=note,
            transfer_id=transfer_id,
            counterparty=sender_number,
            timestamp=timestamp,
        )

    def transfer_to(self, receiver: "Account", amount: int, note: str = "") -> str:
        """Transfer whole rupees to another active Account using polymorphic debit checks."""
        if not isinstance(receiver, Account):
            raise ValueError("Receiver must be a valid account.")
        if receiver is self or receiver.number == self.number:
            raise ValueError("Cannot transfer to the same account.")
        if self.closed:
            raise ValueError("Sender account is closed.")
        if receiver.closed:
            raise ValueError("Receiver account is closed.")
        if type(amount) is not int or not 0 < amount <= self.withdrawal_limit:
            raise ValueError(
                f"Transfer whole rupees between 1 and {self.withdrawal_limit:,} on an active account."
            )
        self._validate_debit(amount)

        transfer_id = f"TXF-{secrets.token_hex(6).upper()}"
        timestamp = datetime.now().isoformat(timespec="seconds")

        # Record sender debit first, then invoke receiver's public API; roll back on failure.
        self._append_transaction(
            -amount,
            transaction_type="transfer_out",
            note=note,
            transfer_id=transfer_id,
            counterparty=receiver.number,
            timestamp=timestamp,
        )
        try:
            receiver.receive_transfer(
                self.number,
                amount,
                transfer_id,
                note=note,
                timestamp=timestamp,
            )
        except Exception:
            self.__history.pop()
            raise
        return transfer_id

    def close(self) -> None:
        if self.closed:
            raise ValueError("Account is already closed.")
        self._validate_closure()
        self.__closed = True

    def _mark_closed(self) -> None:
        self.__closed = True

    def _append_transaction(
        self,
        change: int,
        transaction_type: str,
        note: str = "",
        transfer_id: str = "",
        counterparty: str = "",
        timestamp: str = "",
    ) -> None:
        """Append a validated ledger entry. Only subclasses/Account methods should call this."""
        if self.closed:
            raise ValueError("Cannot record transactions on a closed account.")
        clean_note = " ".join(str(note).split())[:60]
        entry_time = timestamp or datetime.now().isoformat(timespec="seconds")
        new_balance = self.balance + change
        self.__history.append(
            Transaction(
                amount=change,
                time=entry_time,
                balance=new_balance,
                note=clean_note,
                transaction_type=transaction_type,
                transfer_id=transfer_id,
                counterparty=counterparty,
            )
        )


class SavingsAccount(Account):
    """Savings account with ₹5,000 debit cap, ₹500 minimum balance, and 4% annual interest."""

    @property
    def withdrawal_limit(self) -> int:
        return SAVINGS_WITHDRAWAL_LIMIT

    @property
    def minimum_balance(self) -> int:
        return SAVINGS_MIN_BALANCE

    @property
    def interest_rate(self) -> Decimal:
        return SAVINGS_INTEREST_RATE

    def _validate_debit(self, amount: int) -> None:
        if self.balance - amount < self.minimum_balance:
            raise ValueError(
                f"Savings accounts require a minimum balance of ₹{self.minimum_balance:,}."
            )

    def _validate_closure(self) -> None:
        if self.balance > 0:
            raise ValueError(
                "Use account settlement to release the remaining balance before closing."
            )

    def apply_interest(self, year: int | None = None) -> int:
        """Apply 4% annual interest on positive balances once per calendar year.

        Rounding policy: Decimal calculation rounded to the nearest whole rupee
        using ROUND_HALF_UP.
        """
        if self.closed:
            raise ValueError("Account is closed.")
        if self.balance <= 0:
            raise ValueError("Interest applies only to a positive balance.")
        now = datetime.now()
        target_year = now.year if year is None else year
        if any(
            t.transaction_type == "interest" and t.time.startswith(f"{target_year:04d}-")
            for t in self.history
        ):
            raise ValueError(f"Annual interest has already been applied for {target_year}.")

        raw_interest = Decimal(self.balance) * SAVINGS_INTEREST_RATE
        interest = int(raw_interest.quantize(Decimal("1"), rounding=SAVINGS_INTEREST_ROUNDING))
        if interest <= 0:
            raise ValueError("Balance is too small to earn at least ₹1 of interest.")

        if year is None:
            timestamp = now.isoformat(timespec="seconds")
        else:
            day = 28 if (now.month == 2 and now.day == 29) else now.day
            timestamp = now.replace(year=target_year, day=day).isoformat(timespec="seconds")

        self._append_transaction(
            interest,
            transaction_type="interest",
            note=f"Annual interest ({target_year})",
            timestamp=timestamp,
        )
        return interest

    def settle_and_close(self) -> int:
        """Release remaining balance (including the ₹500 minimum balance) and close the account."""
        if self.closed:
            raise ValueError("Account is already closed.")
        settled = self.balance
        if settled > 0:
            self._append_transaction(
                -settled,
                transaction_type="settlement",
                note="Account closure settlement",
            )
        self._mark_closed()
        return settled


class CurrentAccount(Account):
    """Current account with ₹20,000 debit cap, ₹10,000 overdraft, and no interest."""

    @property
    def withdrawal_limit(self) -> int:
        return CURRENT_WITHDRAWAL_LIMIT

    @property
    def overdraft_limit(self) -> int:
        return CURRENT_OVERDRAFT_LIMIT

    def _validate_debit(self, amount: int) -> None:
        if self.balance - amount < -self.overdraft_limit:
            raise ValueError(
                f"Insufficient funds. Exceeds the ₹{self.overdraft_limit:,} overdraft limit."
            )

    def _validate_closure(self) -> None:
        if self.balance < 0:
            raise ValueError("Repay the outstanding overdraft before closing.")
        if self.balance > 0:
            raise ValueError("Withdraw the remaining balance before closing.")


TYPES: dict[str, type[Account]] = {"Savings": SavingsAccount, "Current": CurrentAccount}


def pin_hash(pin: str, salt: str) -> str:
    if not re.fullmatch(r"[0-9]{4}", pin):
        raise ValueError("Enter exactly four PIN digits.")
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 600000).hex()


class AccountStore(ABC):
    """Abstract persistence contract for Bank (Dependency Inversion Principle)."""

    @abstractmethod
    def read(self) -> dict:
        pass

    @abstractmethod
    def write(self, records: dict) -> None:
        pass


class JsonStore(AccountStore):
    """Atomic JSON file persistence using temporary-file replacement."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def read(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf8"))

    def write(self, records: dict) -> None:
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(records, indent=2), encoding="utf8")
        temp.replace(self.path)


class InMemoryStore(AccountStore):
    """Isolated in-memory storage using deep copies to prevent reference mutation."""

    def __init__(self, initial_records: dict | None = None) -> None:
        self._records: dict = copy.deepcopy(initial_records) if initial_records is not None else {}

    def read(self) -> dict:
        return copy.deepcopy(self._records)

    def write(self, records: dict) -> None:
        self._records = copy.deepcopy(records)


class Bank:
    """Application service coordinating accounts through the AccountStore abstraction."""

    def __init__(self, store: AccountStore) -> None:
        if not isinstance(store, AccountStore):
            raise TypeError("store must implement AccountStore.")
        self.store = store

    def _build_account(self, number: str, row: dict) -> Account:
        if row["closed"]:
            raise ValueError("Account closed.")
        account_cls = TYPES.get(row["kind"])
        if account_cls is None:
            raise ValueError("Unknown account type.")
        return account_cls(
            number,
            Customer(**row["customer"]),
            [Transaction(**t) for t in row["history"]],
            closed=row["closed"],
        )

    def create(self, kind: str, customer: Customer, pin: str) -> str:
        records = self.store.read()
        number = str(secrets.randbelow(90000000) + 10000000)
        while number in records:
            number = str(secrets.randbelow(90000000) + 10000000)
        salt = secrets.token_hex(16)
        if kind not in TYPES:
            raise ValueError("Unknown account type.")
        records[number] = dict(
            kind=kind,
            customer=asdict(customer),
            history=[],
            closed=False,
            salt=salt,
            digest=pin_hash(pin, salt),
        )
        self.store.write(records)
        return number

    def authenticate(self, number: str, pin: str) -> str:
        row = self.store.read().get(number)
        if not row or row["closed"] or not secrets.compare_digest(
            row["digest"], pin_hash(pin, row["salt"])
        ):
            raise ValueError("Check the account number and PIN.")
        return number

    def load(self, number: str) -> Account:
        records = self.store.read()
        if number not in records:
            raise ValueError("Account not found.")
        return self._build_account(number, records[number])

    def save(self, account: Account, new_pin: str = "") -> None:
        rows = self.store.read()
        row = rows[account.number]
        if row["closed"]:
            raise ValueError("Account closed.")
        row.update(
            customer=asdict(account.customer),
            closed=account.closed,
            history=[asdict(t) for t in account.history],
        )
        if new_pin:
            row["salt"] = secrets.token_hex(16)
            row["digest"] = pin_hash(new_pin, row["salt"])
        self.store.write(rows)

    def transfer(
        self, sender_number: str, receiver_number: str, amount: int, note: str = ""
    ) -> str:
        """Atomically transfer funds between two accounts in a single storage write."""
        if sender_number == receiver_number:
            raise ValueError("Cannot transfer to the same account.")
        records = self.store.read()
        if sender_number not in records:
            raise ValueError("Sender account not found.")
        if receiver_number not in records:
            raise ValueError("Receiver account not found.")

        sender = self._build_account(sender_number, records[sender_number])
        receiver = self._build_account(receiver_number, records[receiver_number])

        transfer_id = sender.transfer_to(receiver, amount, note=note)

        records[sender_number]["history"] = [asdict(t) for t in sender.history]
        records[receiver_number]["history"] = [asdict(t) for t in receiver.history]
        self.store.write(records)
        return transfer_id
