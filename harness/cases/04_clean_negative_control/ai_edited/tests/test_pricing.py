import unittest

from pricing import apply_coupon, calculate_subtotal


class TestPricing(unittest.TestCase):
    def test_calculate_subtotal(self):
        self.assertEqual(calculate_subtotal([12.5, 7.5]), 20.0)

    def test_calculate_subtotal_rejects_negative(self):
        with self.assertRaises(ValueError):
            calculate_subtotal([10.0, -1.0])

    def test_apply_coupon_valid(self):
        self.assertEqual(apply_coupon(50.0, 10.0), 45.0)

    def test_apply_coupon_rejects_invalid_percent(self):
        with self.assertRaises(ValueError):
            apply_coupon(50.0, 120.0)


if __name__ == "__main__":
    unittest.main()
