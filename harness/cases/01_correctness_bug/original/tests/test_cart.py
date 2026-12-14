import unittest

from cart import append_audit_entry, calculate_total


class TestCart(unittest.TestCase):
    def test_calculate_total_with_discount(self):
        items = [{"price": 10.0, "qty": 2}, {"price": 5.0, "qty": 1}]
        self.assertEqual(calculate_total(items, discount_pct=20.0), 20.0)

    def test_append_audit_entry_isolated_defaults(self):
        first = append_audit_entry("created")
        second = append_audit_entry("paid")
        self.assertEqual(first, ["created"])
        self.assertEqual(second, ["paid"])


if __name__ == "__main__":
    unittest.main()
