"""Every key and item state the Python hub writes into its state is one the page's contract knows (ticket 242).

The TypeScript server checks each answer of sbhub.py against packages/contract/src/schemas.ts and only logs a
mismatch, so a key added in Python and not to the contract used to show only as log lines ("unknown key: GET
/api/state queue.items.70.fails.0.unity"), or as a board that drew nothing for an item. Here it fails the suite:

- `PythonKeysTest` reads the hub's modules (hub_*.py, sbhub.py) and lists each key they write onto a queue item, a
  failed try, the queue, a lock and an agent row, and each state they give an item; all must be in the contract.
- `BuiltStateTest` builds a state from the hub's own recorded answer (fixtures/state.json, written by
  test_contract_fixtures.py) with one item in every item state, each carrying every optional key, and a failed Unity
  stage as hub_unity.unity_failed marks it; the strict State schema must parse it with no fault and no unknown key.

They skip without node 24 or the contract's packages (pnpm --dir skills/sb/hub install), as test_hub_ts.py does.
"""
import ast
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import NODE

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "sb" / "scripts"
CONTRACT = ROOT / "skills" / "sb" / "hub" / "packages" / "contract"
sys.path.insert(0, str(SCRIPTS))

import hub_base  # noqa: E402
import hub_unity  # noqa: E402


def node_ready():
    try:
        out = subprocess.run([NODE, "--version"], capture_output=True, text=True, timeout=10).stdout
        major = int(out.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return major >= 24 and (CONTRACT / "node_modules" / "zod" / "package.json").is_file()


READY = node_ready()
WHY = "needs node 24 and `pnpm --dir skills/sb/hub install`"
INDEX = (CONTRACT / "src" / "index.ts").as_uri()

# The contract's key lists, read off the zod schemas themselves.
DUMP = """
import * as c from %s;
const keys = (s) => Object.keys(s.shape).sort();
console.log(JSON.stringify({
  item: [...new Set([...keys(c.TicketItem), ...keys(c.JobItem)])].sort(),
  ticket: keys(c.TicketItem), job: keys(c.JobItem),
  fail: keys(c.Fail), queue: keys(c.Queue), lock: keys(c.Lock), agent: keys(c.AgentRow),
  bundle: keys(c.TicketItem.shape.bundle.unwrap()), landing: keys(c.Landing), timer: keys(c.TimerRow),
  itemState: c.ItemState.options, agentState: c.AgentState.options,
}));
""" % json.dumps(INDEX)

# A state answer on stdin, read with the strict schema as the server reads it: every fault, unknown keys included.
PARSE = """
import * as c from %s;
let raw = "";
for await (const chunk of process.stdin) raw += chunk;
const bare = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
const r = c.State.safeParse(c.addLinks("GET /api/state", JSON.parse(raw), bare));
console.log(JSON.stringify(r.success ? [] : r.error.issues.map((i) =>
  i.path.join(".") + ": " + i.message + (i.keys ? " " + i.keys.join(",") : ""))));
""" % json.dumps(INDEX)


def node(script, stdin=""):
    r = subprocess.run([NODE, "--input-type=module", "-e", script], input=stdin, capture_output=True, text=True,
                       timeout=60, cwd=CONTRACT)
    if r.returncode != 0:
        raise AssertionError("node failed:\n" + r.stderr[-2000:])
    return json.loads(r.stdout)


# ---- what the Python writes, read off its source

# Calls that hand back a queue item, and the supervisor's `_update`/`_end` that write onto one.
ITEM_CALLS = ("_item", "_single", "_asking_item", "_find", "_member_item")
NOT_FIELDS = ("front", "drop")  # _update's own parameters
ITEM_NAMES = ("item", "it")  # a name the hub only ever gives a queue item, when the function never binds it
QUEUE_NAMES = ("q",)
# A dict literal with all of these is a queue item being made (a job queued, a ticket's row)
ITEM_LITERAL = {"key", "kind", "state", "tries"}


def _text(node):
    return ast.unparse(node)


def _returns_item(fn):
    """True when `fn`'s return annotation names a single QueueItem (not a list/tuple/dict of them)."""
    if fn.returns is None:
        return False
    ann = _text(fn.returns)
    return "QueueItem" in ann and not any(c in ann for c in ("list[", "tuple[", "dict[", "Sequence[", "Iterable["))


def _kind_of_value(value, item_calls=ITEM_CALLS, lists=(), known=None):
    """What a name bound to `value` holds: item, fail, queue, lock, agent, or None for anything else."""
    if isinstance(value, ast.IfExp):
        return _kind_of_value(value.body, item_calls, lists, known) \
            or _kind_of_value(value.orelse, item_calls, lists, known)
    if isinstance(value, ast.BoolOp):
        for v in value.values:
            k = _kind_of_value(v, item_calls, lists, known)
            if k is not None:
                return k
        return None
    if isinstance(value, ast.Call):
        if isinstance(value.func, ast.Attribute) and value.func.attr in item_calls:
            return "item"
        if isinstance(value.func, ast.Name) and value.func.id in item_calls:
            return "item"
        if isinstance(value.func, ast.Name) and value.func.id == "next" and value.args \
                and isinstance(value.args[0], ast.GeneratorExp):
            if any(_is_item_list(g.iter, lists) for g in value.args[0].generators):
                return "item"
        if isinstance(value.func, ast.Name) and value.func.id == "dict" and len(value.args) == 1:
            k = _kind_of_value(value.args[0], item_calls, lists, known)
            if k is not None:
                return k
        if isinstance(value.func, ast.Attribute) and value.func.attr in ("deepcopy", "loads") and len(value.args) == 1:
            inner = value.args[0]
            if value.func.attr == "loads" and isinstance(inner, ast.Call) \
                    and isinstance(inner.func, ast.Attribute) and inner.func.attr == "dumps" and len(inner.args) == 1:
                inner = inner.args[0]
            k = _kind_of_value(inner, item_calls, lists, known)
            if k is not None:
                return k
    if isinstance(value, ast.Dict):
        keys = {_str(k) for k in value.keys if k is not None}
        if ITEM_LITERAL <= keys:
            return "item"
        for k, v in zip(value.keys, value.values):
            if k is None and _kind_of_value(v, item_calls, lists, known) == "item":
                return "item"
    if isinstance(value, ast.Subscript) and not isinstance(value.slice, ast.Slice) and _is_item_list(value.value, lists):
        return "item"
    if isinstance(value, ast.Name) and known is not None and known.get(value.id) is not None:
        return known[value.id]
    t = _text(value)
    if any(t.endswith(s) for s in ('["queue"]', "['queue']")):
        return "queue"
    if '"fails"' in t or "'fails'" in t:
        return "fail"
    if '"agents"' in t or "'agents'" in t:
        return "agent"
    if '"locks"' in t or "'locks'" in t:
        return "lock"
    if ('"items"' in t or "'items'" in t) and not t.endswith(('["items"]', "['items']")):
        return "item"  # one item taken out of a queue's items (next(...), a for loop's target)
    return None


def _is_item_list(value, lists=()):
    """A list of queue items: q["items"], a night's or the queue's cleared items, a local `items`, a slice of one, a
    list made of one's items ([i for i in q["items"] if ...]), or a local name in `lists` bound to one."""
    if isinstance(value, ast.IfExp):
        return _is_item_list(value.body, lists) or _is_item_list(value.orelse, lists)
    if isinstance(value, ast.BoolOp):
        return any(_is_item_list(v, lists) for v in value.values)
    if isinstance(value, (ast.ListComp, ast.GeneratorExp)):
        g = value.generators[0]
        return isinstance(value.elt, ast.Name) and isinstance(g.target, ast.Name) and value.elt.id == g.target.id \
            and _is_item_list(g.iter, lists)
    while isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Slice):
        value = value.value
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in ("list", "reversed", "sorted"):
        return bool(value.args) and _is_item_list(value.args[0], lists)
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "get" \
            and value.args and _str(value.args[0]) in ("items", "cleared"):
        return True
    if isinstance(value, ast.Name):
        return value.id in ("items", "queued", "cleared") or value.id in lists
    return isinstance(value, ast.Subscript) and _str(value.slice) in ("items", "cleared")


def _str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _states(node):
    """The constant strings an item's state is set to by `node` (a constant, or a conditional of them)."""
    if _str(node) is not None:
        return [_str(node)]
    if isinstance(node, ast.IfExp):
        return _states(node.body) + _states(node.orelse)
    return []


class Scan:
    """The keys the hub's modules write, by what they write onto, with the first place each is written."""

    def __init__(self, files):
        self.keys = {k: {} for k in ("item", "fail", "queue", "lock", "agent", "bundle", "landing")}
        self.states = {}
        trees = [(path.name, ast.parse(path.read_text(encoding="utf-8"))) for path in files]
        self.item_calls = set(ITEM_CALLS)
        for _, tree in trees:
            for fn in ast.walk(tree):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _returns_item(fn):
                    self.item_calls.add(fn.name)
        for fname, tree in trees:
            for fn in ast.walk(tree):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self._function(fn, fname)
            self._constants(tree, fname)

    def add(self, kind, key, where):
        if kind in self.keys and isinstance(key, str):
            self.keys[kind].setdefault(key, where)

    def _constants(self, tree, name):
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                if n.targets[0].id == "AGENT_FIELDS":  # hub_state's report copies each of these onto the agent row
                    for e in n.value.elts:
                        self.add("agent", _str(e), "{}:{}".format(name, n.lineno))

    def _nested(self, fn, name):
        """Keys written onto an item's bundle (a name bound from ...["bundle"] / .get("bundle")) and onto a landing
        (a name `landing`, or `bundle_landing`, given a dict literal or a subscript write)."""
        bundles = {a.arg for a in fn.args.args if a.arg == "b" and "bundle" in fn.name}  # def _fan_out(self, item, run, b)
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and ('["bundle"]' in _text(n.value) or '"bundle"' in _text(n.value) and ".get(" in _text(n.value)):
                bundles.add(n.targets[0].id)
        for n in ast.walk(fn):
            where = "{}:{}".format(name, getattr(n, "lineno", 0))
            if isinstance(n, ast.Assign) and len(n.targets) == 1:
                t, v = n.targets[0], n.value
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name):
                    kind = "bundle" if t.value.id in bundles else "landing" if t.value.id in (
                        "landing", "bundle_landing") else None
                    if kind and _str(t.slice) is not None:
                        self.add(kind, _str(t.slice), where)
                if isinstance(t, ast.Name) and t.id in ("landing", "bundle_landing") and isinstance(v, ast.Dict) \
                        and None not in v.keys:  # a spread is a local copy for the undo, not the lock's landing
                    for k in v.keys:
                        self.add("landing", _str(k) if k is not None else None, where)
                if isinstance(t, ast.Subscript) and _str(t.slice) == "bundle" and isinstance(v, ast.Dict):
                    for k in v.keys:
                        self.add("bundle", _str(k) if k is not None else None, where)

    def _function(self, fn, name):
        self._nested(fn, name)
        binds = {}  # name -> [(line, kind)]
        dicts = {}  # a local dict's name -> the keys it was given (fields = {...}; fields["x"] = ...)
        known = {}  # latest non-None kind by name, in source order, for simple aliases (old -> item)
        for a in [*fn.args.args, *fn.args.kwonlyargs]:
            if a.annotation is not None and "QueueItem" in _text(a.annotation) \
                    and not any(c in _text(a.annotation) for c in ("list[", "tuple[", "dict[", "Sequence[", "Iterable[")):
                binds.setdefault(a.arg, []).append((fn.lineno, "item"))
                known[a.arg] = "item"
        lists = set()  # local names bound to a list of queue items
        for n in sorted((n for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AnnAssign))), key=lambda n: n.lineno):
            t = n.targets[0] if isinstance(n, ast.Assign) and len(n.targets) == 1 else (
                n.target if isinstance(n, ast.AnnAssign) else None)
            if isinstance(t, ast.Name) and n.value is not None and _is_item_list(n.value, lists):
                lists.add(t.id)
        for n in sorted(ast.walk(fn), key=lambda x: getattr(x, "lineno", 0)):
            target, value, ann = None, None, None
            if isinstance(n, ast.Assign) and len(n.targets) == 1:
                target, value = n.targets[0], n.value
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                target, value, ann = n.target, n.value, n.annotation
            elif isinstance(n, (ast.For, ast.comprehension)):
                target, value = n.target, n.iter
            elif isinstance(n, ast.NamedExpr):
                target, value = n.target, n.value
            if isinstance(target, ast.Tuple):
                # for k, v in out["agents"].items(): v is an agent/lock row; otherwise none of the tuple is known
                val_kind = None
                if isinstance(n, (ast.For, ast.comprehension)) and len(target.elts) == 2 \
                        and isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) \
                        and value.func.attr == "items":
                    ok = _kind_of_value(value.func.value, self.item_calls, lists, known)
                    if ok in ("agent", "lock"):
                        val_kind = ok
                for idx, e in enumerate(target.elts):
                    if isinstance(e, ast.Name):
                        ek = val_kind if idx == 1 else None
                        binds.setdefault(e.id, []).append((getattr(n, "lineno", fn.lineno), ek))
                        if ek is not None:
                            known[e.id] = ek
            elif isinstance(target, ast.Name) and value is not None:
                k = _kind_of_value(value, self.item_calls, lists, known)
                if k is None and ann is not None and "QueueItem" in _text(ann) \
                        and not any(c in _text(ann) for c in ("list[", "tuple[", "dict[", "Sequence[", "Iterable[")):
                    k = "item"
                if isinstance(n, (ast.For, ast.comprehension)) and k is None and _is_item_list(value, lists):
                    k = "item"
                binds.setdefault(target.id, []).append((getattr(n, "lineno", None) or value.lineno, k))
                if k is not None:
                    known[target.id] = k
                if isinstance(n, (ast.Assign, ast.AnnAssign)):
                    dicts.setdefault(target.id, []).extend(self._dict_keys(value, {}))

        def kind(node, line):
            if not isinstance(node, ast.Name):
                return _kind_of_value(node, self.item_calls, lists, known)
            before = [k for ln, k in sorted(binds.get(node.id, []), key=lambda b: b[0]) if ln <= line]
            if before:
                return before[-1]
            if binds.get(node.id):
                return binds[node.id][0][1]
            return "item" if node.id in ITEM_NAMES else "queue" if node.id in QUEUE_NAMES else None

        # local dicts first, so `item.update(fields)`, `_update(key, **fields)` and `_end(key, state, **fields)` see every key
        for n in ast.walk(fn):
            for target in self._targets(n):
                if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) \
                        and kind(target.value, n.lineno) is None and _str(target.slice) is not None:
                    dicts.setdefault(target.value.id, []).append(_str(target.slice))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "update" \
                    and isinstance(n.func.value, ast.Name) and kind(n.func.value, n.lineno) is None:
                dicts.setdefault(n.func.value.id, []).extend(self._call_keys(n, dicts))

        where = lambda n: "{}:{}".format(name, n.lineno)  # noqa: E731
        for n in ast.walk(fn):
            for target in self._targets(n):
                if not isinstance(target, ast.Subscript):
                    continue
                k = kind(target.value, n.lineno)
                key = _str(target.slice)
                if k is not None and key is not None:
                    self.add(k, key, where(n))
                    if k == "item" and key == "state" and isinstance(n, ast.Assign):
                        for s in _states(n.value):
                            self.states.setdefault(s, where(n))
                # a whole row put in: self._data["locks"][key] = {...}, self._data["agents"][name] = {...}
                outer = _kind_of_value(target.value, self.item_calls, lists, known)
                if outer in ("lock", "agent") and isinstance(n, ast.Assign) and _str(target.slice) is None:
                    for key2 in self._dict_keys(n.value, dicts):
                        self.add(outer, key2, where(n))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                meth, on = n.func.attr, n.func.value
                if meth in ("update", "setdefault") and kind(on, n.lineno) is not None:
                    k = kind(on, n.lineno)
                    keys = self._call_keys(n, dicts) if meth == "update" else [_str(n.args[0])] if n.args else []
                    for key in keys:
                        self.add(k, key, where(n))
                    if k == "item" and meth == "update":
                        for kw in n.keywords:
                            if kw.arg == "state":
                                for s in _states(kw.value):
                                    self.states.setdefault(s, where(n))
                if meth == "append" and kind(on, n.lineno) == "fail" and n.args:
                    for key in self._dict_keys(n.args[0], dicts):
                        self.add("fail", key, where(n))
                if meth in ("_update", "_end"):  # Supervisor._update/_end: fields go onto the item
                    for key in self._call_keys(n, dicts):
                        if key not in NOT_FIELDS:
                            self.add("item", key, where(n))
                    if meth == "_end" and len(n.args) >= 2:
                        for s in _states(n.args[1]):
                            self.states.setdefault(s, where(n))
                    for kw in n.keywords:
                        if kw.arg == "state":
                            for s in _states(kw.value):
                                self.states.setdefault(s, where(n))
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add) \
                    and (_kind_of_value(n.left, self.item_calls, lists, known) == "fail"
                         or _kind_of_value(n.right, self.item_calls, lists, known) == "fail"):
                for side in (n.left, n.right):
                    if isinstance(side, ast.List):
                        for elt in side.elts:
                            for key in self._dict_keys(elt, dicts):
                                self.add("fail", key, where(n))
            if isinstance(n, ast.Dict):
                keys = {_str(k) for k in n.keys if k is not None}
                spreads_item = any(k is None and kind(v, n.lineno) == "item" for k, v in zip(n.keys, n.values))
                if ITEM_LITERAL <= keys or spreads_item:
                    for key in self._dict_keys(n, dicts):
                        self.add("item", key, where(n))
                    for k2, v in zip(n.keys, n.values):
                        if k2 is not None and _str(k2) == "state":
                            for s in _states(v):
                                self.states.setdefault(s, where(n))

    @staticmethod
    def _targets(n):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                yield from (t.elts if isinstance(t, ast.Tuple) else [t])
        elif isinstance(n, ast.AugAssign):
            yield n.target

    def _call_keys(self, call, dicts):
        out = [kw.arg for kw in call.keywords if kw.arg]
        for kw in call.keywords:
            if kw.arg is None:
                out += self._dict_keys(kw.value, dicts)
        for a in call.args:
            out += self._dict_keys(a, dicts)
        return out

    def _dict_keys(self, node, dicts):
        """The string keys a dict-valued expression carries: a literal, dict(...), a conditional, a local dict."""
        if isinstance(node, ast.Dict):
            out = []
            for k, v in zip(node.keys, node.values):
                out += self._dict_keys(v, dicts) if k is None else [_str(k)] if _str(k) is not None else []
            return out
        if isinstance(node, ast.IfExp):
            return self._dict_keys(node.body, dicts) + self._dict_keys(node.orelse, dicts)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
            return self._call_keys(node, dicts)
        if isinstance(node, ast.Name):
            return dicts.get(node.id, [])
        return []


def hub_files():
    return sorted(SCRIPTS.glob("hub_*.py")) + [SCRIPTS / "sbhub.py"]


@unittest.skipUnless(READY, WHY)
class PythonKeysTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = node(DUMP)
        cls.scan = Scan(hub_files())

    def test_the_scan_finds_the_keys_it_should(self):
        # a scan that finds nothing passes every check below: these are keys each kind is known to be written with
        self.assertLessEqual(
            {"state", "note", "fails", "check", "review_run", "orphaned_from", "resume", "spend",
             "asks", "look", "media", "result"},
            set(self.scan.keys["item"]))
        self.assertLessEqual({"model", "why", "commit", "unity"}, set(self.scan.keys["fail"]))
        self.assertLessEqual({"stall", "hub_update", "unity_down", "version"}, set(self.scan.keys["queue"]))
        self.assertLessEqual({"by", "at", "landing"}, set(self.scan.keys["lock"]))
        self.assertLessEqual({"pre_done", "commits"}, set(self.scan.keys["bundle"]))
        self.assertLessEqual({"key", "only", "unplayed_before"}, set(self.scan.keys["landing"]))
        self.assertLessEqual({"state", "note", "at", "since", "ref", "agent", "in_charge", "stuck"},
                             set(self.scan.keys["agent"]))
        self.assertLessEqual({"queued", "running", "checking", "recheck", "skipped", "done", "failed"},
                             set(self.scan.states))

    def test_scan_follows_conditional_or_spread_end_fail_and_agent_bindings(self):
        snippet = """
class Dummy:
    def _asking_item(self, key: str) -> QueueItem | None: ...
    def _afresh(self, item: QueueItem | None) -> QueueItem | None: ...
    def _after_stop(self, key: str, fresh: QueueItem) -> QueueItem: ...
    def probe(self, agent, worker, k, have, fresh, out):
        item = self._asking_item(agent) if worker else None
        if item is not None:
            item["zz_cond"] = 1
        item2 = self._afresh(have.get(k)) or self._after_stop(k, fresh(k))
        item2["zz_or"] = 1
        it = {**self._item(k), "zz_spread": 1}
        it["zz_spread_mut"] = 1
        self._end(k, "zz_state", zz_end=1)
        fails: list[FailRecord] = list(item2.get("fails") or []) + [{"zz_fail": 1}]
        for _, v in out["agents"].items():
            v["zz_agent"] = 1
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "probe.py"
            p.write_text(snippet, encoding="utf-8")
            s = Scan([p])
        self.assertLessEqual({"zz_cond", "zz_or", "zz_spread", "zz_spread_mut", "zz_end"}, set(s.keys["item"]))
        self.assertIn("zz_fail", s.keys["fail"])
        self.assertIn("zz_agent", s.keys["agent"])
        self.assertIn("zz_state", s.states)

    def test_every_key_python_writes_is_in_the_contract(self):
        missing = []
        for kind, found in sorted(self.scan.keys.items()):
            known = set(self.contract[kind])
            for key, where in sorted(found.items()):
                if key not in known:
                    missing.append("{} key {!r} (written at {})".format(kind, key, where))
        self.assertEqual(missing, [], "add each to skills/sb/hub/packages/contract/src/schemas.ts, or stop writing it")

    def test_every_item_state_python_writes_is_in_the_contract(self):
        import hub_base
        import sbqueue
        states = dict(self.scan.states)
        for name, group in (("sbqueue.LIVE", sbqueue.LIVE), ("sbqueue.OFF_LAYER", sbqueue.OFF_LAYER),
                            ("hub_base.QUEUE_HOLDS", hub_base.QUEUE_HOLDS)):
            for s in group:
                states.setdefault(s, name)
        missing = ["{!r} (at {})".format(s, w) for s, w in sorted(states.items()) if s not in self.contract["itemState"]]
        self.assertEqual(missing, [], "add each to ItemState in skills/sb/hub/packages/contract/src/schemas.ts")


# ---- a state built from the hub's own answer

# A value for each optional item key no recorded answer carries, shaped as the hub writes it (the comment names where).
SAMPLES = {
    "wave": ["repo/one#1", "repo/one#2"],  # hub_supervisor: the queued tickets of one chain, landing together (ticket 275)
    "wave_held": True,  # hub_run: its checks passed, it waits for the wave's last ticket
    # hub_supervisor: true once its own review found its work clean, null until then; the null put a night's update back
    # on the previous build (2026-12-24)
    "wave_clean": None,
    "wave_look": {"look": "- It works.: look", "lines": ["- It works.: look"]},  # hub_supervisor: kept for its resolve
    "wave_after": "/tmp/hub/worktrees/repo-one-001",  # hub_supervisor: the worktree of the ticket before it
    "recheck_due": True,  # hub_state fire_timer: its recheck timer fired
    "review_due": True,  # hub_state fire_timer: its review timer fired
    "fails": [{"model": "sonnet", "why": "check failed: pnpm test", "commit": None}],  # hub_run again()
    "resume": None,  # hub_run: queued again with nothing to go on with
    "retry": "partly",
    "fell": "its pinned account was at its limit",  # hub_supervisor: started off its pinned account
    "not_on": ["main"],  # hub_supervisor: its last try on main left its work unsaved (ticket 270)
    "unreviewed": "the review could not start: no agent",  # hub_cli: landed, review could not start
    "result": "failed",
    "stops": 1,
    "digested": True,  # hub_supervisor: its report was read
    "already": True,  # hub_outcomes.stamp: the commit that counts is an earlier try's (ticket 056)
    "held": "repo",
    "unity_down": "/repo/one",
    "unity_hangs": 1,  # hub_supervisor._apply: its own Unity stage left Unity not answering (2026-12-07)
    "fix_build": "/repo/one",
    "look": {"lines": ["- plays the level"], "note": None},
    # hub_supervisor._apply, a Unity stage's landing (ticket 257): the compile and the play apart, each with its commit
    "unplayed": "no integrator played it: its agent cx (codex) cannot run an integrator",
    "compiled": {"sha": "a" * 40, "at": 1_800_000_000.0},
    "played": {"sha": "b" * 40, "at": 1_800_000_000.0, "by": "integrator", "report": "/tmp/1-integrate.md"},
    "redo": {"commit": None, "verdict": "partly", "findings": ["- not met"], "review": None, "base": None,
             "unity_pass": True, "finish": True},
    "review_run": {"pid": 4242, "pid_start": "Thu Dec  3 06:00:00 2026", "agent": "review-repo-one-1", "log": "/tmp/r.log",
                   "start": 0, "limit": 1800, "fit": None, "at": 1_800_000_000.0, "tree": None, "repo": "/repo/one",
                   "unit": "repo/one#1"},  # judged alone on a map set gate=feature (ticket 375)
    "orphaned_from": ["chat-a"],
    "from_chat": True,
    "from_bundle": "pair",
    "land_n": 1,  # hub_state.queue_land: queued only to land its finished branch (ticket 345)
    "finish": True,  # hub_state.queue_finish: the owner sent it on, one try (ticket 352)
    "chat_back": "check failed",
    "chat_back_at": 1_800_000_000.0,
    "media": ["/tmp/a.png"],
    # hub_supervisor._apply (ticket 268): the run's Done when changed, as hub_base.done_when_change writes it
    "done_when_changed": hub_base.done_when_change(hub_base.done_when_lock("1. Command: pytest passes"),
                                                   "1. Command: pytest collects", 1_800_000_000.0),
    "close_off": True,
    "hub": True,
}
# Keys the TypeScript server adds itself (links.ts), never the Python.
SERVER_KEYS = {"links"}


def recorded(name):
    return json.loads((CONTRACT / "fixtures" / name).read_text(encoding="utf-8"))


def recorded_items():
    """Every queue item in the hub's recorded answers (fixtures/**), the hub's real output."""
    out = []

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("items"), list):
                out.extend(i for i in x["items"] if isinstance(i, dict) and "tries" in i and "kind" in i)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for f in sorted((CONTRACT / "fixtures").rglob("*.json")):
        walk(json.loads(f.read_text(encoding="utf-8")))
    return out


@unittest.skipUnless(READY, WHY)
class BuiltStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = node(DUMP)

    def build(self):
        """The recorded state with one ticket and one job in each item state, each with every optional key."""
        state = copy.deepcopy(recorded("state.json")["body"])
        items = recorded_items()
        seen = {}  # each key's first recorded value, by kind; a key both kinds share, from either
        for i in items:
            for k, v in i.items():
                seen.setdefault((i["kind"], k), v)
                seen.setdefault(("any", k), v)
        failed = hub_unity.unity_failed({"fails": [dict(SAMPLES["fails"][0])]})  # the hub's own Unity mark
        built = []
        for kind in ("ticket", "job"):
            base = copy.deepcopy(next(i for i in items if i["kind"] == kind))
            for k in self.contract[kind]:
                if k in SERVER_KEYS or k in base:
                    continue
                base[k] = copy.deepcopy(SAMPLES[k] if k in SAMPLES else seen.get((kind, k), seen.get(("any", k))))
            base["fails"] = failed["fails"]
            for n, s in enumerate(self.contract["itemState"]):
                built.append({**copy.deepcopy(base), "key": "{}/built#{}".format(kind, n), "state": s})
        state["queue"]["items"] = built
        return state

    def test_every_optional_key_has_a_value(self):
        recorded_keys = {(i["kind"], k) for i in recorded_items() for k in i}
        shared = {k for _, k in recorded_keys} & set(self.contract["ticket"]) & set(self.contract["job"])
        for kind in ("ticket", "job"):
            bare = [k for k in self.contract[kind]
                    if k not in SERVER_KEYS and k not in SAMPLES and (kind, k) not in recorded_keys and k not in shared]
            self.assertEqual(bare, [], "a {} key no recorded answer carries: add a value to SAMPLES".format(kind))

    def test_parses_with_no_fault_and_no_unknown_key(self):
        state = self.build()
        self.assertEqual(len(state["queue"]["items"]), 2 * len(self.contract["itemState"]))
        self.assertTrue(all(f.get("unity") is True for f in state["queue"]["items"][0]["fails"]))
        self.assertEqual(node(PARSE, json.dumps(state)), [])

    def test_refuses_a_key_the_contract_does_not_know(self):
        state = self.build()
        state["queue"]["items"][0]["fails"][0]["brand_new"] = 1
        state["queue"]["items"][1]["brand_new"] = 1
        faults = node(PARSE, json.dumps(state))
        self.assertIn("queue.items.0.fails.0: Unrecognized key: \"brand_new\" brand_new", faults)
        self.assertIn("queue.items.1: Unrecognized key: \"brand_new\" brand_new", faults)


if __name__ == "__main__":
    unittest.main()
