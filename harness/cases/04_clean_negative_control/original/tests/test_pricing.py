import unittest

from pricing import calculate_subtotal


class TestPricing(unittest.TestCase):
    def test_calculate_subtotal(self):
        self.assertEqual(calculate_subtotal([12.5, 7.5]), 20.0)

    def test_calculate_subtotal_rejects_negative(self):
        with self.assertRaises(ValueError):
            calculate_subtotal([10.0, -1.0])


if __name__ == "__main__":
    unittest.main()
