import unittest

from users import register_user
from utils import slugify_title


class TestUsers(unittest.TestCase):
    def test_register_user_normalizes_email(self):
        record = register_user("  Alice@Example.COM ")
        self.assertEqual(record, {"email": "alice@example.com", "status": "active"})

    def test_slugify_title(self):
        self.assertEqual(slugify_title("  Hello   World "), "hello-world")


if __name__ == "__main__":
    unittest.main()
