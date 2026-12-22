import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bank import (
    Account,
    AccountStore,
    Bank,
    CurrentAccount,
    Customer,
    InMemoryStore,
    JsonStore,
    SavingsAccount,
)


class FailingWriteStore(InMemoryStore):
    """Test double that fails on write after initial setup to verify transfer atomicity."""

    def __init__(self, initial_records=None):
        super().__init__(initial_records)
        self.fail_next_write = False

    def write(self, records):
        if self.fail_next_write:
            raise OSError("Simulated disk failure")
        super().write(records)


class BankTests(unittest.TestCase):
    def setUp(self):
        self.owner = Customer("Demo", "0123456789", "demo@example.org", 21)
        self.other = Customer("Alex", "9876543210", "alex@example.org", 25)
        self.account = SavingsAccount("101", self.owner)
        self.current = CurrentAccount("102", self.other)

    # --- Existing core invariants & limits ---

    def test_abstract(self):
        with self.assertRaises(TypeError):
            Account("101", self.owner)

    def test_limits(self):
        for account in [self.account, self.current]:
            account.deposit(10000)
        with self.assertRaises(ValueError):
            self.account.withdraw(6000)
        self.current.withdraw(6000)
        self.assertEqual(self.current.balance, 4000)

    def test_invalid(self):
        for method in [self.account.deposit, self.account.withdraw]:
            for value in [-100, 0, 1.5, 10001]:
                with self.assertRaises(ValueError):
                    method(value)
        self.assertFalse(self.account.history)

    def test_overdraw(self):
        with self.assertRaises(ValueError):
            self.account.withdraw(1)

    def test_read_only(self):
        with self.assertRaises(AttributeError):
            self.account.balance = 500

    # --- Inheritance and Runtime Polymorphism ---

    def test_savings_starts_zero_and_enforces_minimum_balance(self):
        self.assertEqual(self.account.balance, 0)
        self.account.deposit(1000)
        # Withdrawal leaving exactly ₹500 succeeds
        self.account.withdraw(500)
        self.assertEqual(self.account.balance, 500)
        # Withdrawal below ₹500 minimum balance fails
        with self.assertRaises(ValueError):
            self.account.withdraw(1)
        self.assertEqual(self.account.balance, 500)

    def test_savings_interest_calculation_and_rounding(self):
        with self.assertRaises(ValueError):
            self.account.apply_interest(2026)

        self.account.deposit(513)  # 513 * 0.04 = 20.52 -> rounds half-up to 21
        earned = self.account.apply_interest(2026)
        self.assertEqual(earned, 21)
        self.assertEqual(self.account.balance, 534)
        self.assertEqual(self.account.history[-1].transaction_type, "interest")

    def test_savings_duplicate_interest_same_year_prevented(self):
        self.account.deposit(1000)
        self.assertEqual(self.account.apply_interest(2026), 40)
        with self.assertRaises(ValueError):
            self.account.apply_interest(2026)
        # Applying for a subsequent year succeeds
        earned_next = self.account.apply_interest(2027)
        self.assertEqual(earned_next, 42)  # 1040 * 0.04 = 41.60 -> 42

    def test_current_account_overdraft_limits(self):
        self.current.deposit(2000)
        # Reach exact overdraft limit (-10,000)
        self.current.withdraw(12000)
        self.assertEqual(self.current.balance, -10000)
        self.assertEqual(self.current.available_overdraft, 0)
        # Exceeding overdraft limit fails
        with self.assertRaises(ValueError):
            self.current.withdraw(1)
        self.assertEqual(self.current.balance, -10000)

    def test_polymorphic_behavior_across_account_types(self):
        accounts = [SavingsAccount("201", self.owner), CurrentAccount("202", self.other)]
        for acc in accounts:
            acc.deposit(1000)

        # Same operation: withdraw ₹1,000 -> Savings blocked by ₹500 min balance, Current succeeds
        with self.assertRaises(ValueError):
            accounts[0].withdraw(1000)
        accounts[1].withdraw(1000)
        self.assertEqual(accounts[0].balance, 1000)
        self.assertEqual(accounts[1].balance, 0)

        # Same operation: apply_interest -> Savings earns 4%, Current rejects
        self.assertEqual(accounts[0].apply_interest(2026), 40)
        with self.assertRaises(ValueError):
            accounts[1].apply_interest(2026)

    def test_close_and_savings_settlement(self):
        # Empty savings account can close directly
        empty_savings = SavingsAccount("301", self.owner)
        empty_savings.close()
        self.assertTrue(empty_savings.closed)
        with self.assertRaises(ValueError):
            empty_savings.deposit(100)

        # Funded savings requires settlement to release remaining minimum balance
        self.account.deposit(1000)
        self.account.withdraw(500)
        with self.assertRaises(ValueError):
            self.account.close()

        settled = self.account.settle_and_close()
        self.assertEqual(settled, 500)
        self.assertEqual(self.account.balance, 0)
        self.assertTrue(self.account.closed)
        self.assertEqual(self.account.history[-1].transaction_type, "settlement")
        with self.assertRaises(ValueError):
            self.account.deposit(1)

    def test_current_close_with_outstanding_overdraft(self):
        self.current.withdraw(1000)
        self.assertEqual(self.current.balance, -1000)
        with self.assertRaises(ValueError):
            self.current.close()
        self.current.deposit(1000)
        self.current.close()
        self.assertTrue(self.current.closed)

    # --- Dependency Inversion Principle (DIP) ---

    def test_account_store_is_abstract(self):
        with self.assertRaises(TypeError):
            AccountStore()

    def test_bank_requires_account_store_contract(self):
        with self.assertRaises(TypeError):
            Bank(object())

    def test_in_memory_store_prevents_reference_mutation(self):
        store = InMemoryStore()
        bank = Bank(store)
        number = bank.create("Savings", self.owner, "1234")
        leaked = store.read()
        leaked[number]["kind"] = "Current"
        leaked[number]["history"].append({"amount": 99999, "time": "2026-01-01T00:00:00", "balance": 99999})

        fresh = bank.load(number)
        self.assertIsInstance(fresh, SavingsAccount)
        self.assertEqual(fresh.balance, 0)

    def test_both_stores_follow_same_contract(self):
        self.assertTrue(issubclass(JsonStore, AccountStore))
        self.assertTrue(issubclass(InMemoryStore, AccountStore))
        with tempfile.TemporaryDirectory() as folder:
            stores = [InMemoryStore(), JsonStore(Path(folder) / "contract.json")]
            for store in stores:
                bank = Bank(store)
                num = bank.create("Current", self.owner, "4321")
                acc = bank.load(num)
                acc.deposit(2500, "Initial")
                bank.save(acc)
                reloaded = bank.load(num)
                self.assertEqual(reloaded.balance, 2500)
                self.assertEqual(reloaded.history[0].note, "Initial")

    def test_restart_json_persistence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.json"
            bank = Bank(JsonStore(path))
            number = bank.create("Savings", self.owner, "0123")
            account = bank.load(number)
            account.deposit(1000)
            bank.save(account)
            reopened = Bank(JsonStore(path))
            self.assertEqual(reopened.authenticate(number, "0123"), number)
            self.assertEqual(reopened.load(number).balance, 1000)
            with self.assertRaises(ValueError):
                reopened.authenticate(number, "9999")

    def test_notes_totals_and_legacy_history_compatibility(self):
        self.account.deposit(10000, "  Opening   deposit  ")
        self.account.withdraw(2500, "Groceries")
        self.account.withdraw(1500)
        self.assertEqual(self.account.total_in, 10000)
        self.assertEqual(self.account.total_out, 4000)
        self.assertEqual(self.account.balance, 6000)
        self.assertEqual(self.account.history[0].note, "Opening deposit")
        self.assertEqual(self.account.history[1].transaction_type, "withdrawal")

        store = InMemoryStore()
        bank = Bank(store)
        number = bank.create("Savings", self.owner, "1234")
        records = store.read()
        records[number]["history"] = [
            {"amount": 2500, "time": "2026-12-22T19:50:12", "balance": 2500}
        ]
        store.write(records)
        loaded = bank.load(number)
        self.assertEqual(loaded.balance, 2500)
        self.assertEqual(loaded.history[0].note, "")
        self.assertEqual(loaded.history[0].transaction_type, "deposit")

    # --- Object Collaboration & Atomic Money Transfers ---

    def _bank_with_pair(self):
        bank = Bank(InMemoryStore())
        s_num = bank.create("Savings", self.owner, "1111")
        c_num = bank.create("Current", self.other, "2222")
        s_acc = bank.load(s_num)
        s_acc.deposit(5000)
        bank.save(s_acc)
        c_acc = bank.load(c_num)
        c_acc.deposit(10000)
        c_acc.deposit(10000)
        bank.save(c_acc)
        return bank, s_num, c_num

    def test_savings_to_current_and_current_to_savings_transfers(self):
        bank, s_num, c_num = self._bank_with_pair()
        total_before = bank.load(s_num).balance + bank.load(c_num).balance

        # Savings -> Current (leaves >= ₹500)
        tx1 = bank.transfer(s_num, c_num, 2000, "Rent share")
        s_after = bank.load(s_num)
        c_after = bank.load(c_num)
        self.assertEqual(s_after.balance, 3000)
        self.assertEqual(c_after.balance, 22000)
        self.assertEqual(s_after.balance + c_after.balance, total_before)
        self.assertEqual(s_after.history[-1].transfer_id, tx1)
        self.assertEqual(c_after.history[-1].transfer_id, tx1)
        self.assertEqual(s_after.history[-1].transaction_type, "transfer_out")
        self.assertEqual(c_after.history[-1].transaction_type, "transfer_in")
        self.assertEqual(s_after.history[-1].counterparty, c_num)
        self.assertEqual(c_after.history[-1].counterparty, s_num)

        # Current -> Savings exceeding ₹10,000 cash deposit limit succeeds (up to ₹20,000)
        tx2 = bank.transfer(c_num, s_num, 15000, "Big transfer")
        s_final = bank.load(s_num)
        c_final = bank.load(c_num)
        self.assertEqual(s_final.balance, 18000)
        self.assertEqual(c_final.balance, 7000)
        self.assertEqual(s_final.balance + c_final.balance, total_before)
        self.assertEqual(s_final.history[-1].transfer_id, tx2)
        self.assertEqual(c_final.history[-1].transfer_id, tx2)

    def test_transfer_validation_failures(self):
        bank, s_num, c_num = self._bank_with_pair()

        # Invalid receiver
        with self.assertRaises(ValueError):
            bank.transfer(s_num, "99999999", 500)

        # Self-transfer
        with self.assertRaises(ValueError):
            bank.transfer(s_num, s_num, 500)
        with self.assertRaises(ValueError):
            self.account.transfer_to(self.account, 500)

        # Zero, negative, and non-integer amounts
        for bad in [0, -100, 12.5]:
            with self.assertRaises(ValueError):
                bank.transfer(s_num, c_num, bad)

        # Closed receiver
        closed_num = bank.create("Current", self.other, "3333")
        closed_acc = bank.load(closed_num)
        closed_acc.close()
        bank.save(closed_acc)
        with self.assertRaises(ValueError):
            bank.transfer(s_num, closed_num, 500)

        # Savings minimum balance violation during transfer (5000 -> 4600 fails)
        with self.assertRaises(ValueError):
            bank.transfer(s_num, c_num, 4600)

        # Balances remain unchanged after all failed transfers
        self.assertEqual(bank.load(s_num).balance, 5000)
        self.assertEqual(bank.load(c_num).balance, 20000)

    def test_transfer_overdraft_usage_and_limit_violation(self):
        bank = Bank(InMemoryStore())
        c_num = bank.create("Current", self.other, "2222")
        s_num = bank.create("Savings", self.owner, "1111")

        # Current starts at 0, can transfer up to ₹10,000 overdraft
        bank.transfer(c_num, s_num, 10000, "Overdraft transfer")
        self.assertEqual(bank.load(c_num).balance, -10000)
        self.assertEqual(bank.load(s_num).balance, 10000)

        # Exceeding overdraft limit fails cleanly
        with self.assertRaises(ValueError):
            bank.transfer(c_num, s_num, 1)
        self.assertEqual(bank.load(c_num).balance, -10000)
        self.assertEqual(bank.load(s_num).balance, 10000)

    def test_transfer_failure_during_account_processing_leaves_both_unchanged(self):
        self.account.deposit(3000)
        self.current.deposit(1000)
        with patch.object(self.current, "receive_transfer", side_effect=RuntimeError("Boom")):
            with self.assertRaises(RuntimeError):
                self.account.transfer_to(self.current, 1000)
        self.assertEqual(self.account.balance, 3000)
        self.assertEqual(self.current.balance, 1000)
        self.assertEqual(len(self.account.history), 1)
        self.assertEqual(len(self.current.history), 1)

    def test_transfer_storage_write_failure_leaves_both_unchanged(self):
        store = FailingWriteStore()
        bank = Bank(store)
        s_num = bank.create("Savings", self.owner, "1111")
        c_num = bank.create("Current", self.other, "2222")
        s_acc = bank.load(s_num)
        s_acc.deposit(4000)
        bank.save(s_acc)

        store.fail_next_write = True
        with self.assertRaises(OSError):
            bank.transfer(s_num, c_num, 1500, "Will fail write")

        store.fail_next_write = False
        self.assertEqual(bank.load(s_num).balance, 4000)
        self.assertEqual(bank.load(c_num).balance, 0)
        self.assertEqual(len(bank.load(s_num).history), 1)
        self.assertEqual(len(bank.load(c_num).history), 0)

    def test_transfer_persists_after_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "transfer.json"
            bank1 = Bank(JsonStore(path))
            s_num = bank1.create("Savings", self.owner, "1111")
            c_num = bank1.create("Current", self.other, "2222")
            s_acc = bank1.load(s_num)
            s_acc.deposit(3000)
            bank1.save(s_acc)

            tx_id = bank1.transfer(s_num, c_num, 1200, "Persisted")

            bank2 = Bank(JsonStore(path))
            s_reloaded = bank2.load(s_num)
            c_reloaded = bank2.load(c_num)
            self.assertEqual(s_reloaded.balance, 1800)
            self.assertEqual(c_reloaded.balance, 1200)
            self.assertEqual(s_reloaded.history[-1].transfer_id, tx_id)
            self.assertEqual(c_reloaded.history[-1].transfer_id, tx_id)
