# Mintline | Python OOP Banking Simulation

Mintline is a local-only, Python standard-library banking simulation built to demonstrate clean Object-Oriented Programming (OOP), SOLID design principles, dependency inversion, and failure-safe object collaboration.

## Quick Start

With Python 3.10+ installed, run from this folder:

```bash
python main.py
```

On Windows you can also run `py main.py`. Open `http://127.0.0.1:8765` if your browser does not open automatically, and press `Ctrl+C` to stop.

Run the unit test suite:

```bash
python -m unittest -v
```

> **Note:** Use fictional details only. This single-user local simulation stores account records in `accounts.json` with PBKDF2-HMAC-SHA256 PIN hashing (`600,000` iterations) and in-memory session tokens. It has no rate limiting, session expiry, or multi-process concurrency locking, and is not intended for public deployment or real financial data.

---

## Key Features

- **Polymorphic Account Types**:
  - **`SavingsAccount`**: ₹5,000 per-debit limit, ₹500 minimum balance enforcement (starts at ₹0 for new accounts), 4% annual interest via `apply_interest()` (once per year on positive balances), and `settle_and_close()` to release the remaining minimum balance upon closure.
  - **`CurrentAccount`**: ₹20,000 per-debit limit, ₹10,000 overdraft facility (negative balances allowed down to `-₹10,000`), no interest, and closure blocked while an overdraft is outstanding.
- **Interest Rounding Policy**: `SavingsAccount.apply_interest()` computes `Decimal(self.balance) * Decimal("0.04")` and rounds to the nearest whole rupee using `ROUND_HALF_UP`.
- **Dependency Inversion for Storage (`AccountStore`)**: `Bank` depends solely on the `AccountStore` abstract base class, allowing `JsonStore` (production local persistence) and `InMemoryStore` (isolated unit testing) to be swapped via constructor injection.
- **Account-to-Account Money Transfers**: Atomic `Bank.transfer()` and `Account.transfer_to()` with shared transfer IDs, counterparty tracking, polymorphic sender debit checks, and failure rollback.
- **Backward-Compatible Ledger**: Legacy JSON records without `note`, `transaction_type`, `transfer_id`, or `counterparty` load seamlessly via default dataclass values in `Transaction`.

---

## Architecture & Class Diagram

```mermaid
classDiagram
    class Customer {
        +str name
        +str mobile
        +str email
        +int age
    }

    class Transaction {
        +int amount
        +str time
        +int balance
        +str note
        +str transaction_type
        +str transfer_id
        +str counterparty
    }

    class Account {
        <<abstract>>
        +str number
        +Customer customer
        -list~Transaction~ __history
        -bool __closed
        +balance int
        +history tuple
        +withdrawal_limit int*
        +deposit(amount, note)
        +withdraw(amount, note)
        +transfer_to(receiver, amount, note) str
        +receive_transfer(sender_number, amount, transfer_id, note, timestamp)
        +apply_interest(year) int
        +settle_and_close() int
        +close()
        #_validate_debit(amount)*
        #_validate_closure()*
    }

    class SavingsAccount {
        +withdrawal_limit int
        +minimum_balance int
        +interest_rate Decimal
        #_validate_debit(amount)
        #_validate_closure()
        +apply_interest(year) int
        +settle_and_close() int
    }

    class CurrentAccount {
        +withdrawal_limit int
        +overdraft_limit int
        #_validate_debit(amount)
        #_validate_closure()
    }

    class AccountStore {
        <<abstract>>
        +read() dict*
        +write(records)*
    }

    class JsonStore {
        +Path path
        +read() dict
        +write(records)
    }

    class InMemoryStore {
        -dict _records
        +read() dict
        +write(records)
    }

    class Bank {
        +AccountStore store
        +create(kind, customer, pin) str
        +authenticate(number, pin) str
        +load(number) Account
        +save(account, new_pin)
        +transfer(sender_number, receiver_number, amount, note) str
    }

    Account <|-- SavingsAccount
    Account <|-- CurrentAccount
    Account *-- Customer
    Account *-- Transaction
    AccountStore <|.. JsonStore
    AccountStore <|.. InMemoryStore
    Bank --> AccountStore : depends on
    Bank ..> Account : manages
```

---

## OOP & SOLID Design Breakdown

- **Single Responsibility Principle (SRP)**:
  - `Customer` and `Transaction` model immutable domain data and field validation.
  - `Account` subclasses enforce financial rules and ledger invariants.
  - `AccountStore` implementations (`JsonStore`, `InMemoryStore`) handle persistence only.
  - `main.py` (`handle`, `Handler`) acts as a thin HTTP transport and session layer.
- **Open/Closed Principle (OCP)**:
  - New account types can be added by subclassing `Account`, implementing `withdrawal_limit`, `_validate_debit()`, and `_validate_closure()`, and registering them in `TYPES` without modifying `Bank.transfer()` or `Account.withdraw()`.
  - New persistence backends can be added by subclassing `AccountStore` without modifying `Bank`.
- **Liskov Substitution Principle (LSP)**:
  - `SavingsAccount` and `CurrentAccount` are interchangeable anywhere an `Account` is expected (including `Bank.load()`, `Bank.save()`, and `Account.transfer_to()`).
  - `JsonStore` and `InMemoryStore` honour the same `AccountStore.read()` / `AccountStore.write()` contract.
- **Dependency Inversion Principle (DIP)**:
  - `Bank.__init__(self, store: AccountStore)` depends on the `AccountStore` abstraction rather than `JsonStore`.
  - `main.py` injects `JsonStore`, while `test_bank.py` injects `InMemoryStore` (using `copy.deepcopy` on reads and writes to prevent accidental external mutations).
- **Polymorphism Without Type Switching**:
  - `Account.withdraw()` and `Account.transfer_to()` delegate balance checks to `self._validate_debit(amount)`, and `Account.close()` delegates to `self._validate_closure()`, avoiding `isinstance()` or `if kind == ...` branches in shared banking logic.

---

## Object Collaboration & Failure Atomicity

Money transfers demonstrate controlled collaboration between two `Account` objects:

1. `Bank.transfer(sender_number, receiver_number, amount, note)` reads **one** storage snapshot via `self.store.read()`.
2. Both `sender` and `receiver` are instantiated as isolated `Account` objects via `Bank._build_account()`.
3. `sender.transfer_to(receiver, amount, note)` validates both accounts, enforces `sender._validate_debit(amount)` polymorphically, generates a shared `transfer_id` (`TXF-...`), debits `sender`, and credits `receiver` through the public `receiver.receive_transfer(...)` method (bypassing the ₹10,000 cash deposit cap).
4. **Object-level atomicity**: If `receiver.receive_transfer(...)` raises an error, `sender` pops the uncommitted entry so neither object changes.
5. **Storage-level atomicity**: `Bank.transfer()` updates both histories in the snapshot and commits with a **single** `self.store.write(records)` call (never calling `Bank.save()` separately). `JsonStore.write()` writes to a `.tmp` file and atomically replaces the target file. If validation or `write()` fails, original stored data remains untouched. *(Note: this is single-process atomic file replacement, not full multi-process database ACID.)*

---

## Testing

Run the complete test suite:

```bash
python -m unittest -v
```

Latest verified run: **24 tests executed, 24 passed, 0 failed** in [test_bank.py](file:///c:/Users/nirav/Downloads/Mintline-Complete/test_bank.py), covering:
- **Inheritance & Polymorphism**: ₹500 minimum balance enforcement, exact-minimum withdrawal, 4% `Decimal` interest & `ROUND_HALF_UP`, duplicate annual interest prevention, ₹10,000 overdraft boundaries, polymorphic behavior across `SavingsAccount` vs `CurrentAccount`, savings settlement closure, and current closure blocked on outstanding overdraft.
- **Dependency Inversion**: Abstract `AccountStore` rejection, `Bank` contract validation, `InMemoryStore` deep-copy isolation, `JsonStore` vs `InMemoryStore` contract parity, legacy JSON compatibility, and JSON persistence across restarts.
- **Money Transfers & Atomicity**: Savings↔Current transfers, incoming transfers > ₹10,000, invalid/closed/self-transfer rejections, minimum balance & overdraft enforcement during transfers, matching `transfer_id` and `counterparty` records, money conservation, rollback on account processing failure, rollback on simulated storage write failure, and transfer persistence across restarts.
