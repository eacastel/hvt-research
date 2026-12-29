import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from trial import CAP, apply, connect, correct, mint, propose, review, set_window, settle, show, transfer


def prepare_case(db, key, giver="River"):
    apply(db, propose, key, giver, "Fictional lunch with one extra meal consumed.")
    for role in ("researcher", "reviewer"):
        apply(db, review, f"{key}-{role}", key, role, "supported", "One additional serving.")


class TrialTests(unittest.TestCase):
    def setUp(self):
        clock = patch("trial.now", return_value=datetime(2026, 12, 15, 12, tzinfo=timezone.utc))
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def advance(self, **elapsed):
        self.clock.return_value += timedelta(**elapsed)

    def issue(self, db, outcome):
        apply(db, mint, outcome)
        self.advance(days=30)
        return apply(db, settle, outcome)

    def test_exact_deadline_and_nonspendable_pool(self):
        db = self.db
        prepare_case(db, "one")
        reservation = apply(db, mint, "one")
        state = show(db)
        self.assertEqual(state["pool"], {"reserved": 1, "available": CAP - 1})
        self.assertEqual((state["balances"], state["trial_supply"], state["entries"]), ({}, 0, []))
        self.assertEqual(state["allocations"][0]["status"], "pending")
        self.assertEqual(reservation["review_days"], 30)
        self.advance(days=30, microseconds=-1)
        self.assertEqual(apply(db, mint, "one"), reservation)
        with self.assertRaisesRegex(ValueError, "pending"):
            apply(db, settle, "one")
        self.advance(microseconds=1)
        self.assertEqual(show(db)["allocations"][0]["status"], "ready")
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            apply(db, transfer, "early", "River", "Cook", 1)
        receipt = apply(db, settle, "one")
        self.assertEqual(apply(db, settle, "one"), receipt)
        self.assertEqual(apply(db, mint, "one"), receipt)
        state = show(db)
        self.assertEqual(state["pool"], {"reserved": 0, "available": CAP - 1})
        self.assertEqual(state["settlements"][0]["settled_at"], reservation["eligible_at"])
        self.assertEqual(state["balances"], {"River": 1})

    def test_config_changes_only_future_windows(self):
        db = self.db
        prepare_case(db, "first")
        prepare_case(db, "second")
        apply(db, mint, "first")
        for days in (0, -1, 0.5, True, 10**12):
            with self.assertRaises(ValueError):
                apply(db, set_window, days)
        self.assertEqual(show(db)["review_days"], 30)
        apply(db, set_window, 7)
        apply(db, mint, "second")
        self.advance(days=7)
        with self.assertRaisesRegex(ValueError, "pending"):
            apply(db, settle, "first")
        self.assertEqual(apply(db, settle, "second")["amount"], 1)
        self.assertEqual(show(db)["pool"], {"reserved": 1, "available": CAP - 2})

    def test_challenges_hold_past_deadline_and_clear_independently(self):
        db = self.db
        prepare_case(db, "dinner")
        apply(db, mint, "dinner")
        self.advance(days=29)
        apply(db, review, "a", "dinner", "researcher", "uncertain", "Where did the last plate go?")
        apply(db, review, "b", "dinner", "reviewer", "unsupported", "Already reserved.")
        self.advance(days=2)
        state = show(db)
        self.assertEqual(state["challenges"], [])
        self.assertEqual([r["reference"] for r in state["allocations"][0]["challenges"]], ["a", "b"])
        apply(db, review, "c", "dinner", "reviewer", "supported", "Another diner ate.")
        with self.assertRaisesRegex(ValueError, "challenged"):
            apply(db, settle, "dinner")
        self.assertEqual(show(db)["pool"]["reserved"], 1)
        apply(db, review, "d", "dinner", "researcher", "supported", "Confirmed.")
        self.assertEqual(apply(db, settle, "dinner")["research_review"], "d")

    def test_model_correction_requires_fresh_reviews_and_window(self):
        db = self.db
        prepare_case(db, "dinner")
        original = apply(db, mint, "dinner")
        self.advance(days=29)
        apply(db, set_window, 1)
        correction = ("v2", "dinner", "meal-v2", 1, "Count only the final additional diner.")
        revised = apply(db, correct, *correction)
        self.assertEqual(revised["review_days"], 30)
        self.advance(days=1)
        self.assertEqual(apply(db, correct, *correction), revised)
        with self.assertRaisesRegex(ValueError, "another decision"):
            apply(db, correct, *correction[:-1], "Different reason.")
        apply(db, review, "new1", "dinner", "researcher", "supported", "One more person ate.")
        with self.assertRaisesRegex(ValueError, "awaiting_reviews"):
            apply(db, settle, "dinner")
        apply(db, review, "new2", "dinner", "reviewer", "supported", "Checked the last plate.")
        with self.assertRaisesRegex(ValueError, "pending"):
            apply(db, settle, "dinner")
        self.advance(days=29)
        receipt = apply(db, settle, "dinner")
        self.assertEqual((receipt["rule"], receipt["independent_review"]), ("meal-v2", "new2"))
        with self.assertRaisesRegex(ValueError, "settled"):
            apply(db, correct, "void", "dinner", "meal-v2", 0, "Late challenge.")
        self.assertEqual(show(db)["allocation_history"], [original, revised])
        self.assertEqual(show(db)["settlements"][0]["allocation"], revised["reference"])

    def test_release_and_restore_respect_capacity(self):
        db = self.db
        for key in map(str, range(CAP)):
            prepare_case(db, key)
            apply(db, mint, key)
        for amount in (-1, 2, True, 0.5):
            with self.assertRaises(ValueError):
                apply(db, correct, "bad", "0", "meal-v2", amount, "Invalid.")
        release = apply(db, correct, "free", "0", "meal-v2", 0, "A shorter wait was counted as a meal.")
        self.assertIsNone(release["eligible_at"])
        self.assertEqual(apply(db, mint, "0"), release)
        self.assertEqual(show(db)["pool"]["available"], 1)
        prepare_case(db, "other")
        apply(db, mint, "other")
        with self.assertRaisesRegex(ValueError, "cap"):
            apply(db, correct, "restore", "0", "meal-v2", 1, "Another diner ate.")
        self.advance(days=30)
        with self.assertRaisesRegex(ValueError, "released"):
            apply(db, settle, "0")
        apply(db, correct, "void", "other", "meal-v2", 0, "Duplicate.")
        apply(db, correct, "restore", "0", "meal-v2", 1, "Another diner ate.")
        self.assertEqual(show(db)["pool"], {"reserved": CAP, "available": 0})
        with self.assertRaisesRegex(ValueError, "awaiting_reviews"):
            apply(db, settle, "0")

    def test_cli_restarts_do_not_bypass_the_window(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "trial.sqlite3"
            program = Path(__file__).with_name("trial.py")

            def cli(*args, error=None):
                result = subprocess.run([sys.executable, "-B", program, "--ledger", ledger, *args],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 1 if error else 0, result.stderr)
                if error:
                    self.assertIn(error, result.stderr)
                else:
                    return json.loads(result.stdout)

            cli("set-window", "0", error="positive")
            cli("set-window", "14")
            cli("propose", "dinner", "River", "Fictional dinner.")
            for role in ("researcher", "reviewer"):
                cli("review", role, "dinner", role, "supported", "One more person ate.")
            held = cli("reserve", "dinner")
            self.assertEqual(held["review_days"], 14)
            self.assertEqual(cli("mint", "dinner"), held)
            cli("settle", "dinner", error="pending")
            cli("transfer", "early", "River", "Cook", "1", error="Insufficient")
            cli("correct", "change", "dinner", "meal-v2", "0", "A serving was already reserved.")
            self.assertEqual(cli("show")["pool"], {"available": CAP, "reserved": 0})

    def test_unknown_correction_mint_retry_and_receipt(self):
        db = self.db
        apply(db, propose, "lunch", "River", "One meal delivered.")
        apply(db, review, "first", "lunch", "researcher", "uncertain", "Outcome unknown.")
        apply(db, review, "check", "lunch", "reviewer", "supported", "One additional serving.")
        with self.assertRaisesRegex(ValueError, "pending"):
            apply(db, mint, "lunch")
        apply(db, review, "update", "lunch", "researcher", "supported", "Outcome clarified.")
        receipt = self.issue(db, "lunch")
        apply(db, review, "challenge", "lunch", "reviewer", "uncertain", "New uncertainty.")
        self.assertEqual(receipt, apply(db, mint, "lunch"))
        self.assertEqual((receipt["research_review"], receipt["independent_review"]), ("update", "check"))
        self.assertEqual(show(db)["trial_supply"], 1)
        with self.assertRaisesRegex(ValueError, "already identifies"):
            apply(db, review, "check", "lunch", "reviewer", "uncertain", "Overwrite attempt.")

    def test_reserved_meal_challenge_after_issuance(self):
        db = self.db
        prepare_case(db, "dinner")
        receipt = self.issue(db, "dinner")
        apply(db, transfer, "thanks", "River", "Cook", 1)
        apply(db, propose, "pending", "River", "A second delivery.")
        apply(db, review, "open", "pending", "reviewer", "uncertain", "Checking.")
        self.assertEqual(show(db)["challenges"], [])

        apply(db, review, "check", "dinner", "reviewer", "uncertain", "Was a meal reserved?")
        apply(db, review, "held", "dinner", "reviewer", "unsupported", "A serving was reserved.")
        state = show(db)
        self.assertEqual([r["reference"] for r in state["challenges"]], ["held"])
        self.assertEqual(state["balances"], {"River": 0, "Cook": 1})
        self.assertEqual(apply(db, mint, "dinner"), receipt)

        apply(db, review, "extra", "dinner", "reviewer", "supported",
              "The reserved portion fed another diner who would have missed dinner.")
        self.assertEqual(show(db)["challenges"], [])
        self.assertEqual(show(db)["trial_supply"], 1)

    def test_transfers_caps_and_fairness(self):
        db = self.db
        for i in range(CAP + 1):
            prepare_case(db, f"meal-{i}")
            if i < CAP:
                apply(db, mint, f"meal-{i}")
        with self.assertRaisesRegex(ValueError, "cap"):
            apply(db, mint, f"meal-{CAP}")
        self.advance(days=30)
        for i in range(CAP):
            apply(db, settle, f"meal-{i}")
        with self.assertRaisesRegex(ValueError, "cap"):
            apply(db, mint, f"meal-{CAP}")
        receipt = apply(db, transfer, "tip", "River", "Gardener", 3)
        self.assertEqual(receipt, apply(db, transfer, "tip", "River", "Gardener", 3))
        with self.assertRaisesRegex(ValueError, "another transfer"):
            apply(db, transfer, "tip", "River", "Gardener", 4)
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            apply(db, transfer, "large", "Gardener", "River", 4)
        self.assertEqual(show(db)["balances"], {"Gardener": 3, "River": CAP - 3})
        self.assertEqual(show(db)["trial_supply"], CAP)

    def test_tipping_and_recipient_wealth_do_not_change_issuance(self):
        def world(tipped):
            db = connect(":memory:")
            try:
                owner = "Neighbor" if tipped else "SomeoneElse"
                for i in range(5):
                    prepare_case(db, f"prior-{i}", owner)
                    self.issue(db, f"prior-{i}")
                if tipped:
                    apply(db, transfer, "thanks", "Neighbor", "River", 5)
                prepare_case(db, "same-benefit")
                award = self.issue(db, "same-benefit")
                return award["amount"], show(db)["trial_supply"], show(db)["balances"]["River"]
            finally:
                db.close()
        self.assertEqual(world(False), (1, 6, 1))
        self.assertEqual(world(True), (1, 6, 6))

    def test_racing_writers_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "research.sqlite3"
            db = connect(path)
            prepare_case(db, "one")
            db.close()

            def execute(action, *args):
                other = connect(path)
                try:
                    return apply(other, action, *args)
                except ValueError as error:
                    return str(error)
                finally:
                    other.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                awards = list(pool.map(lambda _: execute(mint, "one"), range(2)))
                self.assertEqual(awards[0], awards[1])
                self.advance(days=30)
                receipts = list(pool.map(lambda _: execute(settle, "one"), range(2)))
                self.assertEqual(receipts[0], receipts[1])
                self.assertEqual(receipts[0]["amount"], 1)
                moves = list(pool.map(lambda who: execute(transfer, who, "River", who, 1), ("A", "B")))
                self.assertEqual(sum(isinstance(result, dict) for result in moves), 1)
            reopened = connect(path)
            try:
                state = show(reopened)
                self.assertEqual((state["trial_supply"], state["balances"]["River"], len(state["entries"])), (1, 0, 2))
            finally:
                reopened.close()


if __name__ == "__main__":
    unittest.main()
