import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import looks_like_confirmation  # noqa: E402


class ConfirmationGuardTests(unittest.TestCase):
    def test_fake_confirmation_detected(self):
        self.assertTrue(looks_like_confirmation("Спасибо, контакт получила. Заявка: среда 17:00"))
        self.assertTrue(looks_like_confirmation("Передаю данные администратору"))
        self.assertTrue(looks_like_confirmation("Среда, 17:00 МСК — подходит ✅"))

    def test_normal_question_not_blocked(self):
        self.assertFalse(looks_like_confirmation("Сколько лет ребёнку?"))
        self.assertFalse(looks_like_confirmation("Какое время удобно? Среда 17:00, пятница 18:30"))


if __name__ == "__main__":
    unittest.main()
