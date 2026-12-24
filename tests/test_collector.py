import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from security import safe_reply
from collector import extract_fields, missing_field  # noqa: E402


class CollectorTests(unittest.TestCase):
    def test_full_lead_from_one_message(self):
        fields = extract_fields(
            "Меня зовут Марина, сыну 8 лет. Суббота 11:00 удобно. Напомните в ВК: @marina",
            {},
        )
        self.assertEqual(fields.get("name"), "Марина")
        self.assertEqual(fields.get("age"), 8)
        self.assertEqual(fields.get("day"), "Суббота")
        self.assertEqual(fields.get("time"), "11:00")
        self.assertEqual(fields.get("channel"), "ВК")
        self.assertEqual(fields.get("contact"), "@marina")
        self.assertIsNone(missing_field(fields))

    def test_bare_hour_is_parsed_as_time(self):
        fields = extract_fields("На 17", {"day": "Среда", "age": 12})
        self.assertEqual(fields.get("time"), "17:00")
        self.assertNotIn("age", fields)  # «12» из возраста не превращается во время

    def test_age_with_v_preposition_is_not_a_time(self):
        fields = extract_fields("ребёнку 12 лет", {})
        self.assertEqual(fields.get("age"), 12)
        self.assertNotIn("time", fields)

    def test_taken_slot_is_rejected(self):
        fields = extract_fields("Вторник 18:00, возраст 12", {})
        self.assertTrue(fields.get("slot_rejected"))
        self.assertNotIn("day", fields)

    def test_age_out_of_range_ignored(self):
        fields = extract_fields("Ребёнку 17 лет", {})
        self.assertNotIn("age", fields)

    def test_missing_field_order(self):
        self.assertEqual(missing_field({}), "name")
        self.assertEqual(missing_field({"name": "Аня"}), "age")
        self.assertEqual(missing_field({"name": "Аня", "age": 12}), "slot")
        self.assertEqual(
            missing_field({"name": "Аня", "age": 12, "day": "Среда", "time": "17:00"}),
            "contact",
        )

    def test_greeting_is_not_a_name(self):
        for text in ("Привет", "Здравствуйте", "Спасибо", "Суббота", "это дорого?"):
            self.assertNotIn("name", extract_fields(text, {}), text)

    def test_name_forms(self):
        self.assertEqual(extract_fields("меня зовут анна", {}).get("name"), "анна")
        self.assertEqual(extract_fields("Это Марина", {}).get("name"), "Марина")

    def test_question_is_not_a_contact(self):
        for text in ("вк, а сколько стоит?", "а в телеграм можно?"):
            self.assertNotIn("contact", extract_fields(text, {}), text)

    def test_nick_after_channel(self):
        fields = extract_fields("телеграм marina_k", {})
        self.assertEqual(fields.get("contact"), "marina_k")

    def test_step_by_step(self):
        known = {}
        known.update(extract_fields("Марина", known))
        known.update(extract_fields("сыну 8", known))
        known.update(extract_fields("пятница 17:00", known))
        known.update(extract_fields("вк", known))
        known.update(extract_fields("@marina", known))
        self.assertIsNone(missing_field(known))



class VkFormattingTests(unittest.TestCase):
    def test_vk_mention_keeps_nick(self):
        found = extract_fields("Телеграмм [id48262811|@anna_test]", {})
        self.assertEqual(found.get("contact"), "@anna_test")
        self.assertEqual(found.get("channel"), "Мессенджер")

    def test_markdown_bold_removed(self):
        self.assertEqual(safe_reply("Курс стоит **15 900 ₽**."), "Курс стоит 15 900 ₽.")


if __name__ == "__main__":
    unittest.main()
