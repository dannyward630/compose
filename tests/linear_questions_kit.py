"""Every question the CLI asks Linear, found in the code of bin/ itself, and the request each one makes with a pasted key.
`python3 tests/linear_questions_kit.py` writes the record of those requests again: run it only when a question is meant to change."""
import hermetic  # first: no key and no config of the real home
import ast, importlib, io, itertools, json, os, re, sys, urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "tests" / "linear_agent" / "key-requests.json"
sys.path.insert(0, str(ROOT / "bin"))
import fc_config, fc_linearapi  # noqa: E402

QUESTION = re.compile(r"\s*(?:(?:query|mutation)\b[^{]*\{\s*(\w+)|\{\s*(\w+)\s*\{)")
GITHUB = {"repository", "addPullRequestReviewThreadReply", "resolveReviewThread"}  # root fields of the questions that go to GitHub
UUID = "3f2b8c1e-9d47-4e6a-8b15-00000000000{}".format
NAMED = lambda name: {"name": {"eqIgnoreCase": name}}
VALUES = {  # a value for each type a question declares; the filters are the ones the callers build
    "String!": 'Zoë\'s "text"\n- a line', "String": None, "ID!": UUID(1), "ID": UUID(1), "[ID!]": [UUID(1), "ENG-2"], "[String!]!": [UUID(3), UUID(4)],
    "IssueFilter": {"project": {"id": {"eq": UUID(1)}}, "assignee": fc_linearapi.user_filter("ann"), "parent": {"id": {"eq": "ENG-9"}}, "searchableContent": {"contains": "cart total"},
                    "state": {"or": [NAMED("Todo"), NAMED("Ready for Dev")]}, "labels": {"some": {"or": [{"name": {"in": ["Bug"]}}, {"and": [NAMED("Story"), {"parent": NAMED("Type")}]}]}}},
    "UserFilter": fc_linearapi.user_filter("ann"), "ProjectFilter": {"or": [{"slugId": {"eq": "0b1c"}}, NAMED("Checkout")]},
    "IssueCreateInput!": {"teamId": UUID(5), "title": "A ticket", "description": "Text", "labelIds": [UUID(3)], "priority": 2},
    "IssueUpdateInput!": {"title": "A ticket", "description": "Text", "assigneeId": None, "addedLabelIds": [UUID(3)]},
    "IssueLabelCreateInput!": {"name": "Ready", "teamId": UUID(5)}, "ProjectUpdateInput!": {"content": "Text"}, "DocumentUpdateInput!": {"content": "Text"},
    "DocumentCreateInput!": {"title": "A doc", "content": "Text", "projectId": UUID(1)},
    "WorkflowStateCreateInput!": {"teamId": UUID(5), "name": "Planning", "type": "unstarted", "color": "#bb87fc", "position": 1.5}}


class Source:
    """One file of bin/, able to say every text an expression in it can be."""
    all = {}

    def __init__(self, path):
        self.name, self.tree = path.stem, ast.parse(path.read_text())
        self.up = {c: n for n in ast.walk(self.tree) for c in ast.iter_child_nodes(n)}

    def function(self, node):
        while node and not isinstance(node, ast.FunctionDef):
            node = self.up.get(node)
        return node

    def assigned(self, name):
        """The values the function around `name` gives it."""
        fn = self.function(name)
        return [n.value for n in ast.walk(fn) if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name) and t.id == name.id] if fn else []

    def texts(self, node):
        if isinstance(node, ast.Constant):
            return [node.value]
        if isinstance(node, ast.IfExp):
            return self.texts(node.body) + self.texts(node.orelse)
        if isinstance(node, ast.Tuple):
            return list(itertools.product(*map(self.texts, node.elts)))
        if isinstance(node, ast.BinOp):
            join = {ast.Mod: str.__mod__, ast.Add: str.__add__}[type(node.op)]
            return [join(a, b) for a in self.texts(node.left) for b in self.texts(node.right)]
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "replace":
            return [a.replace(*b) for a in self.texts(node.func.value) for b in itertools.product(*map(self.texts, node.args))]
        if isinstance(node, ast.Attribute):
            return [getattr(importlib.import_module(node.value.id), node.attr)]
        if isinstance(node, ast.Name):
            fn = self.function(node)
            args = [a.arg for a in fn.args.args] if fn else []
            if node.id in args:
                return self.passed(fn, args.index(node.id))
            return [t for v in self.assigned(node) for t in self.texts(v)] or [getattr(importlib.import_module(self.name), node.id)]
        raise AssertionError(f"bin/{self.name}.py:{node.lineno}: a question is built in a way tests/linear_questions_kit.py cannot follow: {ast.unparse(node)}")

    def passed(self, fn, i):
        """What the callers of `fn` give its argument number `i`, its default where one gives none."""
        out = []
        for s in self.all.values():
            for c in ast.walk(s.tree):
                if isinstance(c, ast.Call) and fn.name == getattr(c.func, "attr", getattr(c.func, "id", None)):
                    given = c.args[i] if i < len(c.args) else next((k.value for k in c.keywords if k.arg == fn.args.args[i].arg), None)
                    out += s.texts(given) if given else self.texts(fn.args.defaults[i - len(fn.args.args)])
        return out

    def questions(self):
        """(line, text) of each question to Linear, those made from another by a replace included."""
        asks = lambda n: isinstance(n, ast.Constant) and isinstance(n.value, str) and (m := QUESTION.match(n.value)) and (m.group(1) or m.group(2)) not in GITHUB
        for n in ast.walk(self.tree):
            made = isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "replace" and isinstance(n.func.value, ast.Name) and any(map(asks, self.assigned(n.func.value)))
            if made or asks(n):
                line = n.lineno
                while isinstance(self.up[n], (ast.BinOp, ast.JoinedStr, ast.Attribute)) or getattr(self.up[n], "func", None) is n:
                    n = self.up[n]
                yield from ((line, t) for t in self.texts(n))


def questions():
    """{the text of a question: the first place that asks it}, for every question of the CLI."""
    Source.all = {p.stem: Source(p) for p in sorted((ROOT / "bin").glob("*.py"))}
    out = {}
    for s in Source.all.values():
        for line, text in s.questions():
            out.setdefault(text, f"bin/{s.name}.py:{line}")
    return out


def variables(text):
    return {name: VALUES[kind] for name, kind in re.findall(r"\$(\w+): ([\w\[\]!]+)", text.split("{", 1)[0])}


def request(text):
    """The whole request `linear_gql` makes of a question with a pasted key, the key itself left out."""
    sent = []
    def urlopen(req, timeout=None):
        sent.append(req)
        return io.BytesIO(b'{"data": {}}')
    with mock.patch.object(urllib.request, "urlopen", urlopen), mock.patch.object(fc_config, "LINEAR_KEY", "lin_api_pasted"), mock.patch.dict(os.environ, {"COMPOSE_NO_PACE": "1", "LINEAR_URL": ""}):
        fc_linearapi.linear_gql(text, variables(text))
    [req] = sent
    return {"url": req.full_url, "method": req.get_method(), "headers": {k: v.replace("lin_api_pasted", "<key>") for k, v in sorted(req.header_items())}, "body": req.data.decode()}


def requests():
    return {text: request(text) for text in questions()}


if __name__ == "__main__":
    made = requests()
    RECORD.write_text("[\n" + ",\n".join(sorted(json.dumps(r) for r in made.values())) + "\n]\n")
    print(f"{len(made)} requests written to {RECORD.relative_to(ROOT)}")
