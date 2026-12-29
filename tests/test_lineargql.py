import hermetic  # first: no test sees the real home
import os, time, unittest
import linear_questions_kit as kit
import fc_delivery, fc_labels, fc_linear, fc_lineargql, fc_linearapi, fc_reconcile
from fc_lineargql import Unknown, parse, passes, shaped
os.environ["HERDR_ENV"] = ""

UUID = "3f2b8c1e-9d47-4e6a-8b15-000000000001"
IS = lambda name: {"name": {"eqIgnoreCase": name}}


def have(thing, name, arguments):
    if name not in thing:
        raise Unknown(name)
    return thing[name]


def names(tree):
    return [f.name for f in tree]


class Unknowns(unittest.TestCase):
    def unknown(self, word, fn, *args):
        with self.assertRaises(Unknown) as e:
            fn(*args)
        self.assertEqual(e.exception.word, word)
        self.assertIn(word, str(e.exception))


class Parse(Unknowns):
    def test_every_question_of_compose_is_read_and_costs_next_to_nothing(self):
        asked = [(text, given) for text in kit.questions() for given in kit.variables(text)]
        for text, variables in asked:
            with self.subTest(text[:90]):
                q = parse(text, variables)
                self.assertEqual(q.operation, "mutation" if text.startswith("mutation") else "query")
                self.assertTrue(q.field.tree)
        t0 = time.process_time()
        for text, variables in asked:
            parse(text, variables)
        self.assertLess(time.process_time() - t0, 0.1)

    def test_variables_go_in_at_any_depth_and_a_nested_argument_stays_with_its_field(self):
        q = parse(fc_linear.LINEAR_READY_ROOT, {"id": "ENG-1", "qa": "Skip QA"})
        self.assertEqual((q.field.name, q.field.arguments), ("issue", {"id": "ENG-1"}))
        [team] = [f for f in q.field.tree if f.name == "team"]
        self.assertEqual(team.tree[0].arguments, {"first": 5, "filter": {"or": [IS("Ready"), IS("Skip QA")]}})
        self.assertEqual(parse(fc_linear.LINEAR_READY_ROOT, {"id": "ENG-2", "qa": "x"}).field.arguments, {"id": "ENG-2"})

    def test_literals_and_enums(self):
        q = parse(fc_delivery.STAMP_QUERY, {"slug": "0b1c"})
        self.assertEqual(q.field.arguments, {"filter": {"slugId": {"eq": "0b1c"}}})
        self.assertEqual(q.field.tree[0].tree[0].arguments, {"first": 1, "orderBy": "updatedAt", "includeArchived": True})

    def test_a_fragments_fields_stand_where_it_was_spread(self):
        nodes = parse(fc_linear.LINEAR_READY_KIDS, {"ids": ["u"], "after": None}).field.tree[1]
        self.assertEqual(names(nodes.tree), ["id", "identifier", "title", "url", "description", "state", "labels", "inverseRelations", "parent"])

    def test_a_variable_not_given_is_left_out_and_a_needed_one_is_refused(self):
        self.assertEqual(parse(fc_linear.LINEAR_READY_GRANDCHILDREN, {"id": "u"}).field.arguments, {"first": 50, "filter": {"parent": {"parent": {"id": {"eq": "u"}}}}})
        self.assertIsNone(parse(fc_linear.LINEAR_READY_GRANDCHILDREN, {"id": "u", "after": None}).field.arguments["after"])
        self.unknown("$id", parse, fc_linear.LINEAR_READY_GRANDCHILDREN, {})

    def test_what_compose_does_not_use_is_refused_by_its_word(self):
        for word, text in {"subscription": "subscription { viewer { id } }", "teams": "{ viewer { id } teams { nodes { id } } }", ":": "{ me: viewer { id } }", "@": "{ viewer { id @skip(if: true) } }",
                           "before": '{ issues(before: "x") { nodes { id } } }', "Gone": "{ viewer { ...Gone } }", "id": "{ viewer { id id } }", "$x": "{ issue(id: $x) { id } }", "the end": "{ viewer { id }",
                           "=": 'query($a: String = "x") { viewer { id } }', "first": "{ issues(first: 1, first: 2) { nodes { id } } }", "eq": '{ issue(filter: {id: {eq: "a", eq: "b"}}) { id } }',
                           "Twice": "{ viewer { ...Twice } } fragment Twice on User { id } fragment Twice on User { name }", "Loop": "{ viewer { ...Loop } } fragment Loop on User { ...Loop }"}.items():
            with self.subTest(text):
                self.unknown(word, parse, text, {})


class Passes(Unknowns):
    STORY = {"id": "uuid-1", "identifier": "ENG-7", "description": "Pay by Card", "project": {"id": "p1"}, "assignee": None, "state": {"name": "Ready for Dev", "type": "unstarted"},
             "labels": [{"name": "Story", "parent": {"name": "Type"}}, {"name": "Bug", "parent": None}], "parent": {"id": "uuid-2", "identifier": "ENG-2", "parent": None}}

    def yes(self, **f):
        self.assertTrue(passes(self.STORY, f), f)

    def no(self, **f):
        self.assertFalse(passes(self.STORY, f), f)

    def test_the_filters_written_in_the_questions(self):
        inventory = lambda project: parse(fc_reconcile.INVENTORY_QUERY, {"after": None, "project": project}).field.arguments["filter"]
        self.assertTrue(passes(self.STORY, inventory("p1")))
        self.assertFalse(passes(self.STORY, inventory("p2")))
        self.assertFalse(passes({**self.STORY, "state": {"type": "canceled"}}, inventory("p1")))
        self.assertFalse(passes(self.STORY, parse(fc_delivery.FEATURES_QUERY, {"p": "p1"}).field.arguments["filter"]))
        self.assertTrue(passes(self.STORY, None))

    def test_one_label_has_to_hold_the_name_and_the_group_together(self):
        self.yes(labels={"some": fc_labels.list_filter(["type > story"])})
        self.no(labels={"some": fc_labels.list_filter(["Type > Bug"])})
        self.yes(labels={"some": fc_labels.list_filter(["Type > Bug", "Bug"])})
        self.assertFalse(passes({**self.STORY, "labels": []}, {"labels": {"some": IS("story")}}))

    def test_case_counts_only_where_linear_counts_it(self):
        self.yes(state=IS("ready FOR dev"))
        self.yes(description={"contains": "Card"})
        self.no(description={"contains": "card"})
        self.no(labels={"some": {"name": {"in": ["bug"]}}})
        self.assertTrue(passes({"name": "Checkout"}, {"name": {"containsIgnoreCase": "CHECK"}}))

    def test_nothing_passes_no_comparator_and_a_name_the_thing_lacks_is_refused(self):
        self.no(assignee=fc_linearapi.user_filter("ann"))
        self.no(assignee={"isMe": {"eq": True}})
        self.no(parent={"parent": {"id": {"in": ["uuid-3"]}}})
        self.assertFalse(passes({"state": None}, {"state": {"type": {"nin": ["canceled"]}}}))
        self.unknown("cycle", passes, self.STORY, {"cycle": {"id": {"eq": "c"}}})

    def test_an_issues_id_is_also_its_identifier(self):
        self.yes(parent={"id": {"eq": "ENG-2"}})
        self.yes(id={"in": ["uuid-9", "ENG-7"]})
        self.no(id={"in": ["ENG-2"]})
        self.unknown("identifier", passes, {"parent": {"id": "uuid-2"}}, {"parent": {"id": {"eq": "ENG-2"}}})
        self.assertTrue(passes({"parent": {"id": UUID}}, {"parent": {"id": {"eq": UUID}}}))

    def test_a_search_finds_its_words_anywhere_in_any_case(self):
        thing = {"searchableContent": "The total of a Cart"}
        self.assertTrue(passes(thing, {"searchableContent": {"contains": "cart total"}}))
        self.assertFalse(passes(thing, {"searchableContent": {"contains": "cart refund"}}))

    def test_a_text_is_compared_with_a_text_only(self):
        self.unknown("contains", passes, {"description": 4711}, {"description": {"contains": "47"}})
        self.unknown("contains", passes, {"description": "4711"}, {"description": {"contains": 47}})
        self.unknown("contains", passes, {"searchableContent": 4711}, {"searchableContent": {"contains": "47"}})

    def test_a_comparator_compose_does_not_use_is_refused_even_where_nothing_would_meet_it(self):
        for word, f in {"startsWith": {"assignee": {"name": {"startsWith": "a"}}}, "null": {"assignee": {"null": True}}, "neq": {"and": [{"project": {"id": {"neq": "p1"}}}]},
                        "every": {"labels": {"every": IS("x")}}, "eq": {"project": {"id": {"eq": None}}}, "or": {"or": []}}.items():
            with self.subTest(word):
                self.unknown(word, passes, self.STORY, f)


class Shaped(Unknowns):
    def answer(self, text, data, **variables):
        return shaped((parse(text, variables).field,), data, have)

    def test_the_answer_has_exactly_the_shape_asked_in_the_order_asked(self):
        issue = {"title": "T", "identifier": "ENG-1", "description": None, "state": {"type": "started", "name": "Doing", "color": "red"}, "parent": None, "labels": [{"name": "Story", "id": "l"}],
                 "inverseRelations": [{"type": "blocks", "id": "r", "issue": {"identifier": "ENG-2", "state": {"name": "Done", "type": "completed"}, "labels": []}}]}
        got = self.answer(fc_linear.LINEAR_FEATURE, {"issue": issue}, id="ENG-1")
        self.assertEqual(got, {"issue": {
            "identifier": "ENG-1", "title": "T", "description": None, "state": {"name": "Doing", "type": "started"}, "parent": None, "labels": {"nodes": [{"name": "Story"}]},
            "inverseRelations": {"nodes": [{"type": "blocks", "issue": {"identifier": "ENG-2", "state": {"name": "Done", "type": "completed"}, "labels": {"nodes": []}}}]}}})
        self.assertEqual(list(got["issue"])[:3], ["identifier", "title", "description"])
        self.assertEqual(self.answer(fc_linear.LINEAR_FEATURE, {"issue": None}, id="ENG-1"), {"issue": None})

    def test_pages_follow_each_other_though_the_list_changes_between_them(self):
        docs = [{"id": n, "title": "t", "url": "u"} for n in range(120)]
        seen, after, sizes = [], None, []
        while True:
            page = self.answer(fc_linear.LINEAR_PROJECT_DOCS, {"project": {"documents": docs}}, id="p", after=after)["project"]["documents"]
            seen += [d["id"] for d in page["nodes"]]
            sizes.append(len(page["nodes"]))
            docs = docs[1:]
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
        self.assertEqual((seen, sizes), (list(range(120)), [50, 50, 20]))
        self.unknown("elsewhere", lambda: self.answer(fc_linear.LINEAR_PROJECT_DOCS, {"project": {"documents": docs}}, id="p", after="elsewhere"))

    def test_an_empty_page_has_no_cursor_and_a_connection_without_first_holds_linears_fifty(self):
        self.assertEqual(self.answer(fc_linear.LINEAR_PROJECT_DOCS, {"project": {"documents": []}}, id="p"),
                         {"project": {"documents": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}}})
        [last] = [self.answer(fc_linear.LINEAR_PROJECT_DOCS, {"project": {"documents": [{"id": 1, "title": "t", "url": "u"}]}}, id="p")["project"]["documents"]["pageInfo"]]
        self.assertEqual(last, {"hasNextPage": False, "endCursor": None})
        rel = {"id": "r", "type": "blocks", "issue": {"id": "u", "identifier": "ENG-2"}}
        self.assertEqual(len(self.answer(fc_linear.LINEAR_BLOCKERS, {"issue": {"inverseRelations": [rel] * 60}}, id="u")["issue"]["inverseRelations"]["nodes"]), 50)

    def test_a_cursor_continues_only_the_list_it_came_from(self):
        docs = {"project": {"documents": [{"id": n, "title": "t", "url": "u"} for n in range(60)]}}
        cursor = lambda: self.answer(fc_linear.LINEAR_PROJECT_DOCS, docs, id="p")["project"]["documents"]["pageInfo"]["endCursor"]
        mine = cursor()
        self.unknown(mine, lambda: self.answer(fc_linear.LINEAR_PROJECT_DOCS, docs, id="another", after=mine))
        self.unknown(mine, lambda: self.answer(fc_linear.LINEAR_CHILDREN, {"issue": {"children": []}}, id="p", after=mine))
        self.assertEqual(len(self.answer(fc_linear.LINEAR_PROJECT_DOCS, docs, id="p", after=mine)["project"]["documents"]["nodes"]), 10)
        for _ in range(fc_lineargql.CURSORS):
            cursor()
        self.unknown(mine, lambda: self.answer(fc_linear.LINEAR_PROJECT_DOCS, docs, id="p", after=mine))

    def test_a_page_size_is_a_whole_number(self):
        for size, word in (("-1", "first"), ('"2"', "first"), ("true", "first"), ("null", "first")):
            with self.subTest(size):
                self.unknown(word, self.answer, "{ teams(first: %s) { nodes { id } } }" % size, {"teams": []})
        self.assertEqual(self.answer("{ teams(first: 0) { nodes { id } } }", {"teams": [{"id": 1}]}), {"teams": {"nodes": []}})

    def test_a_field_or_a_list_that_is_not_there_is_never_a_silent_gap(self):
        self.unknown("url", self.answer, "{ viewer { id url } }", {"viewer": {"id": "u"}})
        self.unknown("teams", self.answer, "{ viewer { teams { nodes { id } } } }", {"viewer": {"teams": None}})
        self.unknown("organization", self.answer, "{ viewer { organization } }", {"viewer": {"organization": {"name": "n"}}})
        self.unknown("nodes", self.answer, "{ viewer { teams { nodes } } }", {"viewer": {"teams": []}})
        self.unknown("totalCount", self.answer, "{ viewer { teams { nodes { id } totalCount } } }", {"viewer": {"teams": []}})


if __name__ == "__main__":
    unittest.main()
