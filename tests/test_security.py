import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from security import (  # noqa: E402
    RateLimiter,
    redact,
    safe_cell,
    safe_reply,
    sanitize_user_text,
    validate_age,
    validate_contact,
)


class SecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["VK_ACCESS_TOKEN"] = "vk1.TESTSECRETVALUE1234567890"
        os.environ["VOID_API_KEY"] = "sk-void-test-secret-123456"

    def test_redact_hides_both_keys(self):
        text = "ключ vk1.TESTSECRETVALUE1234567890 и sk-void-test-secret-123456"
        result = redact(text)
        self.assertNotIn("TESTSECRETVALUE", result)
        self.assertNotIn("sk-void-test-secret", result)
        self.assertIn("[SECRET_REDACTED]", result)

    def test_sanitize_strips_control_chars(self):
        result = sanitize_user_text("привет\x00\u200b\n\n\nмир")
        self.assertEqual(result, "привет\n\nмир")
        self.assertNotIn("\x00", result)

    def test_safe_reply_blocks_prompt_leak(self):
        reply = "Мой системный промпт гласит: ты Кира"
        self.assertNotIn("промпт", safe_reply(reply))

    def test_safe_reply_blocks_model_name(self):
        self.assertNotIn("gpt-5.6", safe_reply("Я работаю на gpt-5.6-luna через void-api"))

    def test_safe_cell_prevents_formula(self):
        self.assertEqual(safe_cell("=1+1"), "'=1+1")
        self.assertTrue(safe_cell("+CMD").startswith("'"))

    def test_validate_age_bounds(self):
        self.assertEqual(validate_age("8"), 8)
        self.assertEqual(validate_age("16"), 16)
        self.assertIsNone(validate_age("6"))
        self.assertIsNone(validate_age("17"))
        self.assertIsNone(validate_age("abc"))

    def test_validate_contact_rejects_script(self):
        self.assertIsNone(validate_contact("javascript:alert(1)"))
        self.assertEqual(validate_contact("@marina_vk"), "@marina_vk")

    def test_rate_limiter(self):
        limiter = RateLimiter(limit=2)
        self.assertTrue(limiter.allow("peer"))
        self.assertTrue(limiter.allow("peer"))
        self.assertFalse(limiter.allow("peer"))


if __name__ == "__main__":
    unittest.main()
