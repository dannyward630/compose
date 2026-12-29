import hermetic  # first: no test sees the real home
import json, os, unittest
import linear_questions_kit as kit
os.environ["HERDR_ENV"] = ""


class KeyRequests(unittest.TestCase):
    def test_a_pasted_key_sends_every_question_exactly_as_recorded(self):
        recorded, again = {}, "if that is meant, run: python3 tests/linear_questions_kit.py"
        for r in json.loads(kit.RECORD.read_text()):
            recorded.setdefault(json.loads(r["body"])["query"], []).append(r)
        asked = kit.questions()
        self.assertEqual([where for text, where in asked.items() if text not in recorded], [], f"questions without a record; {again}")
        self.assertEqual([text for text in recorded if text not in asked], [], f"recorded questions nothing asks; {again}")
        for text, where in asked.items():
            with self.subTest(where):
                self.assertEqual(kit.requests(text), recorded[text], again)

    def test_a_question_is_found_by_its_call_however_it_is_built_or_named_with_its_place(self):
        for code, texts in {'root = "issue"\n    linear_gql("query { %s { id } }" % root, {})': ["query { issue { id } }"], 'linear_gql("# why\\n" + "{ issue { id } }", {})': ["# why\n{ issue { id } }"],
                            'linear_gql("{ x { id } }".replace("x", "teams" if a else "users"), {})': ["{ teams { id } }", "{ users { id } }"]}.items():
            with self.subTest(code):
                self.assertEqual(list(kit.asked_in({"fc_new": f"def f(a):\n    {code}\n"})), texts)
        for code in ('linear_gql(f"{{ {a} }}", {})', 'linear_gql("{ %s }".format(a), {})', 'linear_gql(" ".join(["{ viewer", "}"]), {})', 'q = "{ issue"\n    q += " }"\n    linear_gql(q, {})', "linear_gql(a, {})", "linear_gql(query=a)",
                     "ask = linear_gql", "for q in a: linear_gql(q, {})", "linear_gql(*a)", "linear_gql(GONE, {})", "fc_signlinear.post(a.key, a.q, {})", "retry(linear_gql, a)"):
            with self.subTest(code), self.assertRaisesRegex(AssertionError, r"^bin/fc_new\.py:[2-4]: "):
                kit.asked_in({"fc_new": f"def f(a):\n    {code}\n"})


if __name__ == "__main__":
    unittest.main()
