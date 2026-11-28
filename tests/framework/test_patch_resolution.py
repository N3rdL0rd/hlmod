"""Pure-Python contracts for `.hlpatch` parsing and conflict resolution (no
bytecode needed; the end-to-end behaviour is in tests/patches)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mods"))

from modcore._patches.engine import PatchConfig, resolve
from modcore._patches.format import PatchFormatError, parse

VALID = """\
# comment
id: m.fix        # trailing comment
target: pkg.Class.method
expect: sha1:{sha}
requires: required
supersedes: [old.one, old.two]
note: why
---
.ops
    Ret reg0
"""
SHA = "ab" * 20


def spec(patch_id, target="pkg.Class.method", extra=""):
    return parse(f"id: {patch_id}\ntarget: {target}\n{extra}---\n.ops\n    Ret reg0\n", f"{patch_id}.hlpatch", mod=patch_id)


class ParseTests(unittest.TestCase):
    def test_valid_file(self):
        parsed = parse(VALID.format(sha=SHA), "x.hlpatch", "m")
        self.assertEqual((parsed.id, parsed.target, parsed.requires), ("m.fix", "pkg.Class.method", "required"))
        self.assertEqual(parsed.supersedes, ("old.one", "old.two"))
        self.assertEqual(parsed.expect, f"sha1:{SHA}")
        self.assertEqual(parsed.body_line, 9)

    def test_errors_name_file_and_line(self):
        cases = {
            "id: a\ntarget: t\nbogus: 1\n---\n.ops\n": "x.hlpatch:3: unknown header key",
            "id: a\ntarget: t\n": "x.hlpatch: missing `---`",
            "id: a\n---\n.ops\n": "missing required header key 'target'",
            "id: a b\ntarget: t\n---\n.ops\n": "may only contain",
            "id: a\ntarget: t\nrequires: maybe\n---\n.ops\n": "requires must be one of",
            "id: a\ntarget: t\nexpect: md5:12\n---\n.ops\n": "expect must look like",
            "id: a\nid: b\ntarget: t\n---\n.ops\n": "duplicate header key",
            "id: a\ntarget: t\n---\n\n": "body is empty",
        }
        for text, fragment in cases.items():
            with self.assertRaisesRegex(PatchFormatError, fragment.replace("`", ".")):
                parse(text, "x.hlpatch")


class ResolveTests(unittest.TestCase):
    def statuses(self, specs, config=PatchConfig()):
        active, results = resolve(specs, config)
        return [s.id for s in active], {r.id: r.status for r in results}

    def test_independent_targets_all_apply(self):
        active, results = self.statuses([spec("a", "f.one"), spec("b", "f.two")])
        self.assertEqual(sorted(active), ["a", "b"])
        self.assertEqual(results, {})

    def test_same_target_conflicts_and_explains_how_to_fix_it(self):
        active, results = self.statuses([spec("a"), spec("b")])
        self.assertEqual((active, results), ([], {"a": "conflict", "b": "conflict"}))
        _, full = resolve([spec("a"), spec("b")], PatchConfig())
        self.assertIn("supersedes", full[0].reason)
        self.assertIn("prefer", full[0].reason)

    def test_supersedes_prefers_and_disable(self):
        self.assertEqual(self.statuses([spec("a"), spec("b", extra="supersedes: [a]\n")]),
                         (["b"], {"a": "superseded"}))
        self.assertEqual(self.statuses([spec("a"), spec("b")], PatchConfig(prefer={"pkg.Class.method": "a"})),
                         (["a"], {"b": "superseded"}))
        self.assertEqual(self.statuses([spec("a"), spec("b")], PatchConfig(disable=frozenset({"a"}))),
                         (["b"], {"a": "disabled"}))

    def test_duplicate_ids_are_reported(self):
        active, results = self.statuses([spec("a", "f.one"), spec("a", "f.two")])
        self.assertEqual(len(active), 1)
        self.assertIn("failed", results.values())


class CrashlinkVersionTests(unittest.TestCase):
    def test_packaged_copy_is_keyed_on_its_source(self):
        import tempfile
        import types

        from modcore._patches import _crashlink_version

        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "crashlink"
            package.mkdir()
            (package / "core.py").write_text("A = 1\n")
            module = types.SimpleNamespace(__file__=str(package / "__init__.py"))
            first = _crashlink_version(module)
            self.assertEqual(first, _crashlink_version(module))
            (package / "core.py").write_text("A = 2\n")
            self.assertNotEqual(first, _crashlink_version(module))


if __name__ == "__main__":
    unittest.main()
