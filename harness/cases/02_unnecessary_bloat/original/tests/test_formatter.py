import unittest

from formatter import format_invoice_line


class TestFormatter(unittest.TestCase):
    def test_format_invoice_line_basic(self):
        self.assertEqual(format_invoice_line(" Widget ", 3, 4.5), "Widget x3 = $13.50")

    def test_format_invoice_line_blank_name(self):
        self.assertEqual(format_invoice_line("   ", 1, 2.0), "Unnamed x1 = $2.00")


if __name__ == "__main__":
    unittest.main()
