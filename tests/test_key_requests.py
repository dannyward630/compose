import hermetic  # first: no test sees the real home
import json, os, unittest
import linear_questions_kit as kit
os.environ["HERDR_ENV"] = ""


class KeyRequests(unittest.TestCase):
    def test_a_pasted_key_sends_every_question_exactly_as_recorded(self):
        recorded = {json.loads(r["body"])["query"]: r for r in json.loads(kit.RECORD.read_text())}
        asked, again = kit.questions(), "if that is meant, run: python3 tests/linear_questions_kit.py"
        self.assertEqual([where for text, where in asked.items() if text not in recorded], [], f"questions without a record; {again}")
        self.assertEqual([text for text in recorded if text not in asked], [], f"recorded questions nothing asks; {again}")
        for text, where in asked.items():
            with self.subTest(where):
                self.assertEqual(kit.request(text), recorded[text], again)


if __name__ == "__main__":
    unittest.main()
