"""Multi-section `.hlpatch` files: parsing, identity, atomic groups, conflicts,
cache keys, split/merge (pure Python; the compiled-bytecode scenarios are in tests/patches)."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mods"))

from modcore import _patches
from modcore._patches import cache, convert, engine
from modcore._patches.engine import PatchConfig, PatchResult, apply_groups, describe_failures, resolve
from modcore._patches.format import PatchFormatError, parse, parse_sections

SHA = "cd" * 20
BODY = ".ops\n    Ret reg0\n"
EDIT = "match: Int $r, 10\nreplace operand 1 with 100\n"

MULTI = f"""\
# shared story
id: m.fix        # trailing comment
note: why
requires: required
supersedes: [old.one]

=== target: pkg.A.one
name: one
aka: [m.fix-one]
expect: sha1:{SHA}
---
{BODY}
=== target: pkg.A.two
requires: optional
note: own note
---
{BODY}"""


def sections(text, name="m.hlpatch", mod="m"):
    return list(parse_sections(text, name, mod))


def multi_file(file_id, *targets, extra=""):
    text = f"id: {file_id}\n{extra}"
    for target in targets:
        text += f"=== target: {target}\n---\n{BODY}"
    return text


def single(patch_id, target="pkg.A.one", extra=""):
    return parse(f"id: {patch_id}\ntarget: {target}\n{extra}---\n{BODY}", f"{patch_id}.hlpatch", patch_id)


class ParseTests(unittest.TestCase):
    def test_single_file_form_is_unchanged(self):
        (spec,) = sections(f"id: a.b\ntarget: t.X.y\n---\n{BODY}")
        self.assertEqual((spec.id, spec.file_id, spec.index, spec.multi, spec.names), ("a.b", "a.b", 0, False, ("a.b",)))

    def test_multi_sections_inherit_and_override(self):
        one, two = sections(MULTI)
        self.assertEqual((one.id, two.id), ("m.fix#1", "m.fix#2"))
        self.assertEqual((one.file_id, one.target, two.target), ("m.fix", "pkg.A.one", "pkg.A.two"))
        self.assertEqual((one.requires, two.requires), ("required", "optional"))
        self.assertEqual((one.note, two.note), ("why", "own note"))
        self.assertEqual(one.supersedes, ("old.one",))
        self.assertTrue(one.atomic and two.atomic)  # the default for multi-section files
        self.assertEqual(one.expect, f"sha1:{SHA}")
        self.assertEqual(one.raw, two.raw)  # the cache hashes the whole file
        self.assertEqual(one.comments[0], "# shared story")

    def test_names_address_a_section_several_ways(self):
        one, two = sections(MULTI)
        self.assertEqual(set(one.names), {"m.fix", "m.fix#1", "m.fix#one", "m.fix:pkg.A.one", "m.fix-one"})
        self.assertEqual(set(two.names), {"m.fix", "m.fix#2", "m.fix:pkg.A.two"})

    def test_body_lines_point_into_the_file(self):
        one, two = sections(MULTI)
        lines = MULTI.splitlines()
        self.assertEqual(lines[one.body_line - 1], ".ops")
        self.assertEqual(lines[two.body_line - 1], ".ops")
        self.assertNotIn("===", one.body)

    def test_atomic_false_and_edit_priority_default(self):
        text = ("id: m.e\natomic: false\npriority: 5\n=== target: a.B.c\nmode: edit\n---\n" + EDIT +
                f"=== target: a.B.d\nmode: edit\npriority: 2\n---\n{EDIT}=== target: a.B.e\n---\n{BODY}")
        one, two, three = sections(text)
        self.assertFalse(one.atomic)
        self.assertEqual((one.priority, two.priority, three.priority), (5, 2, 0))  # replace sections ignore it
        self.assertEqual(len(one.steps), 1)
        self.assertEqual(one.mode, "edit")

    def test_errors_name_file_and_line(self):
        cases = {
            f"id: a\n=== target: t\nbogus: 1\n---\n{BODY}": "x.hlpatch:3: unknown header key",
            f"id: a\n=== target: t\n{BODY}": "x.hlpatch:2: section is missing its `---`",
            f"id: a\n=== target: t\n---\n\n": "x.hlpatch:2: the hlasm body is empty",
            f"id: a\n=== requires: required\n---\n{BODY}": "x.hlpatch:2: missing required header key 'target'",
            f"=== target: t\n---\n{BODY}": "missing required header key 'id'",
            f"id: a\natomic: maybe\n=== target: t\n---\n{BODY}": "x.hlpatch:2: atomic must be",
            f"id: a\ntarget: t\n=== target: t\n---\n{BODY}": "x.hlpatch:2: unknown header key 'target'",
            f"id: a\n=== target: t\nname: 7\n---\n{BODY}": "x.hlpatch:2: name '7'",
            f"id: a\n=== target: t\nname: n\n---\n{BODY}=== target: u\nname: n\n---\n{BODY}": "x.hlpatch:7: section name 'n'",
            f"id: a\n=== target: t\nexpect: md5:1\n---\n{BODY}": "x.hlpatch:2: expect must look like",
            f"id: a\n=== target: t\nrequires: maybe\n---\n{BODY}": "x.hlpatch:2: requires must be one of",
            f"id: a\n=== target: t\npriority: 1\n---\n{BODY}": "x.hlpatch:2: `priority:` only applies",
        }
        for text, fragment in cases.items():
            with self.assertRaisesRegex(PatchFormatError, fragment.replace("`", ".")):
                parse_sections(text, "x.hlpatch")

    def test_single_file_keys_do_not_leak_into_multi(self):
        with self.assertRaisesRegex(PatchFormatError, "unknown header key 'atomic'"):
            parse(f"id: a\ntarget: t\natomic: true\n---\n{BODY}", "x.hlpatch")

    def test_parse_refuses_multi_files(self):
        with self.assertRaisesRegex(PatchFormatError, "parse_sections"):
            parse(MULTI, "x.hlpatch")

    def test_marker_inside_a_single_body_is_not_a_section(self):
        (spec,) = sections(f"id: a\ntarget: t\n---\n.ops\n    Ret reg0\n=== not a section\n")
        self.assertFalse(spec.multi)


def statuses(specs, config=PatchConfig()):
    active, results = resolve(specs, config)
    return sorted(s.id for s in active), {r.id: r.status for r in results}


class ResolveTests(unittest.TestCase):
    def test_disable_and_supersedes_forms(self):
        a = sections(multi_file("a", "p.X.one", "p.X.two"))
        other = sections(multi_file("b", "p.Y.one"), "b.hlpatch")
        # whole file / a section by number, name, target, legacy id
        self.assertEqual(statuses(a, PatchConfig(disable=frozenset({"a"}))), ([], {"a#1": "disabled", "a#2": "disabled"}))
        self.assertEqual(statuses(a, PatchConfig(disable=frozenset({"a#2"}))), (["a#1"], {"a#2": "disabled"}))
        self.assertEqual(statuses(a, PatchConfig(disable=frozenset({"a:p.X.one"}))), (["a#2"], {"a#1": "disabled"}))
        aliased = sections(MULTI)
        self.assertEqual(statuses(aliased, PatchConfig(disable=frozenset({"m.fix#one"})))[1], {"m.fix#1": "disabled"})
        self.assertEqual(statuses(aliased, PatchConfig(disable=frozenset({"m.fix-one"})))[1], {"m.fix#1": "disabled"})
        # `supersedes:` on a whole file, and on a section of another file
        winner = sections(multi_file("w", "p.Z.z", extra="supersedes: [a]\n"), "w.hlpatch")
        self.assertEqual(statuses(a + winner)[1], {"a#1": "superseded", "a#2": "superseded"})
        winner = sections(multi_file("w", "p.Z.z", extra="supersedes: [a#2]\n"), "w.hlpatch")
        self.assertEqual(statuses(a + winner), (["a#1", "w#1"], {"a#2": "superseded"}))
        winner = [single("w", "p.Z.z", "supersedes: [a:p.X.one]\n")]
        self.assertEqual(statuses(a + winner), (["a#2", "w"], {"a#1": "superseded"}))
        self.assertEqual(statuses(a + other)[1], {})

    def test_a_file_never_supersedes_itself(self):
        text = multi_file("a", "p.X.one", "p.X.two", extra="supersedes: [a#2]\n")
        self.assertEqual(statuses(sections(text))[0], ["a#1", "a#2"])

    def test_whole_function_sections_conflict_per_section_and_reject_atomic_file(self):
        a = sections(multi_file("a", "p.X.one", "p.X.two", "p.X.three"), "a.hlpatch")
        b = [single("b", "p.X.two")]
        active, results = statuses(a + b)
        self.assertEqual(active, [])
        self.assertEqual(results["a#2"], "conflict")
        self.assertEqual(results["b"], "conflict")
        self.assertEqual((results["a#1"], results["a#3"]), ("skipped", "skipped"))

    def test_conflict_in_a_non_atomic_file_rejects_only_that_section(self):
        a = sections(multi_file("a", "p.X.one", "p.X.two", extra="atomic: false\n"), "a.hlpatch")
        active, results = statuses(a + [single("b", "p.X.two")])
        self.assertEqual(active, ["a#1"])
        self.assertEqual(results, {"a#2": "conflict", "b": "conflict"})

    def test_prefer_matches_section_names_and_leaves_the_rest(self):
        a = sections(multi_file("a", "p.X.one", "p.X.two"), "a.hlpatch")
        b = [single("b", "p.X.one")]
        active, results = statuses(a + b, PatchConfig(prefer={"p.X.one": "a#1"}))
        self.assertEqual(active, ["a#1", "a#2"])
        self.assertEqual(results, {"b": "superseded"})

    def test_edit_sections_follow_region_rules(self):
        a = sections(f"id: e\n=== target: p.X.one\nmode: edit\n---\n{EDIT}=== target: p.X.two\n---\n{BODY}")
        b = [parse(f"id: b\ntarget: p.X.one\nmode: edit\n---\n{EDIT}", "b.hlpatch")]
        # edit sections on one function are decided when applied (region overlap), not here
        self.assertEqual(statuses(a + b), (["b", "e#1", "e#2"], {}))
        # ...but a whole-function section on the same function conflicts with them
        c = [single("c", "p.X.one")]
        active, results = statuses(a + c)
        self.assertEqual((results["e#1"], results["c"]), ("conflict", "conflict"))
        self.assertEqual(results["e#2"], "skipped")

    def test_duplicate_file_ids_fail_the_second_file(self):
        a = sections(multi_file("a", "p.X.one"), "a.hlpatch")
        b = sections(multi_file("a", "p.Y.one"), "other.hlpatch")
        active, results = resolve(a + b, PatchConfig())
        self.assertEqual([s.source for s in active], ["a.hlpatch"])
        self.assertIn("failed", [r.status for r in results])


def fake_apply(outcomes):
    """An `engine.apply` that reports `outcomes[spec.target]` (default: applied) and records the specs it saw."""
    calls = []

    def apply(code, specs, diffs=False):
        calls.append([s.id for s in specs])
        out = []
        for spec in specs:
            status = outcomes.get(spec.target, "applied")
            out.append(engine._result(spec, status, "" if status == "applied" else f"{spec.target} is broken"))
        return out
    return apply, calls


class AtomicTests(unittest.TestCase):
    def run_groups(self, specs, outcomes):
        apply, calls = fake_apply(outcomes)
        with mock.patch.object(engine, "apply", apply):
            code, results = apply_groups(lambda: object(), specs)
        return {r.id: r for r in results}, calls

    def test_atomic_failure_rolls_back_every_section_and_reports_all_failures(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two", "p.X.three"), "a.hlpatch")
        results, calls = self.run_groups(specs, {"p.X.one": "failed", "p.X.three": "failed"})
        self.assertEqual({k: v.status for k, v in results.items()}, {"a#1": "failed", "a#2": "skipped", "a#3": "failed"})
        self.assertEqual(len(calls), 1)  # nothing left to apply
        report = describe_failures(list(results.values()))
        self.assertEqual(len(report), 1)  # ONE entry for the file
        self.assertIn("p.X.one", report[0])
        self.assertIn("p.X.three", report[0])
        self.assertIn("a#2", report[0])

    def test_non_atomic_failure_keeps_the_other_sections(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two", extra="atomic: false\n"), "a.hlpatch")
        results, calls = self.run_groups(specs, {"p.X.one": "failed"})
        self.assertEqual({k: v.status for k, v in results.items()}, {"a#1": "failed", "a#2": "applied"})
        self.assertEqual(len(calls), 1)

    def test_other_files_survive_an_atomic_rollback(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two"), "a.hlpatch") + [single("b", "p.Y.y")]
        results, calls = self.run_groups(specs, {"p.X.two": "failed"})
        self.assertEqual({k: v.status for k, v in results.items()},
                         {"a#1": "skipped", "a#2": "failed", "b": "applied"})
        self.assertEqual(calls[1], ["b"])  # patched again from a fresh copy without the file

    def test_a_rejected_conflict_partner_stays_rejected(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two"), "a.hlpatch") + [single("b", "p.X.two")]
        results, calls = self.run_groups(specs, {"p.X.two": "conflict"})
        self.assertEqual(results["b"].status, "conflict")
        self.assertEqual(len(calls), 1)  # b is not re-applied alone

    def test_all_good_is_one_pass(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two"), "a.hlpatch")
        results, calls = self.run_groups(specs, {})
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(r.ok for r in results.values()))

    def test_required_failure_of_one_section_names_the_whole_file(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two", extra="requires: required\n"), "a.hlpatch")
        results, _ = self.run_groups(specs, {"p.X.one": "failed"})
        with self.assertRaises(_patches.PatchAbort) as raised:
            _patches._raise_if_required_failed(list(results.values()))
        self.assertIn("p.X.one", str(raised.exception))
        self.assertIn("a#2", str(raised.exception))


class CacheTests(unittest.TestCase):
    def key(self, *files):
        hashes = sorted({(s.file_id, _patches._hash(s.raw)) for s in files})
        return cache.cache_key("sha", hashes, PatchConfig(), "v")

    def test_any_section_change_changes_the_key(self):
        base = multi_file("a", "p.X.one", "p.X.two")
        one = sections(base, "a.hlpatch")
        edited = sections(base.replace("Ret reg0\n", "Ret reg1\n", 1).replace(" reg0\n", " reg1\n", 1), "a.hlpatch")
        last = base.rstrip("\n") + "\n    # tweak\n"  # only the LAST section's body changed
        self.assertNotEqual(self.key(*one), self.key(*edited))
        self.assertNotEqual(self.key(*one), self.key(*sections(last, "a.hlpatch")))
        self.assertEqual(self.key(*one), self.key(*sections(base, "a.hlpatch")))  # stable; sections are not double counted

    def test_quarantine_unit_is_the_file(self):
        specs = sections(multi_file("a", "p.X.one", "p.X.two"), "a.hlpatch") + [single("b", "p.Y.y")]
        ids = list(dict.fromkeys(s.file_id for s in specs))
        self.assertEqual(ids, ["a", "b"])


class ConvertTests(unittest.TestCase):
    def test_split_then_merge_round_trips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "m.hlpatch"
            source.write_text(MULTI, encoding="utf-8")
            written = convert.split(source, root / "out")
            self.assertEqual([p.name for p in written], ["fix-one.hlpatch", "fix-2.hlpatch"])
            first = parse(written[0].read_text(encoding="utf-8"), "f")
            self.assertEqual((first.id, first.target, first.expect, first.requires), ("m.fix-one", "pkg.A.one", f"sha1:{SHA}", "required"))
            second = parse(written[1].read_text(encoding="utf-8"), "g")
            self.assertEqual((second.id, second.requires, second.note), ("m.fix-2", "optional", "own note"))
            merged = convert.merge(written, "m.merged", root / "merged.hlpatch")
            back = parse_sections(merged.read_text(encoding="utf-8"), str(merged))
            self.assertEqual([s.target for s in back], ["pkg.A.one", "pkg.A.two"])
            self.assertEqual([s.alias for s in back], ["one", "two"])
            self.assertEqual([s.requires for s in back], ["required", "optional"])
            self.assertEqual([s.body.strip() for s in back], [BODY.strip()] * 2)
            self.assertIn("m.fix-one", back[0].aka)  # old ids keep naming their section
            self.assertTrue(all(s.atomic for s in back))
            # a second split restores the very ids the single files had
            again = convert.split(merged, root / "again")
            self.assertEqual([parse(p.read_text(encoding="utf-8"), "x").id for p in again], ["m.fix-one", "m.fix-2"])

    def test_merge_refuses_bad_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.hlpatch").write_text(f"id: a\ntarget: p.X.one\n---\n{BODY}", encoding="utf-8")
            (root / "b.hlpatch").write_text(f"id: b\ntarget: p.X.two\n---\n{BODY}", encoding="utf-8")
            (root / "m.hlpatch").write_text(MULTI, encoding="utf-8")
            with self.assertRaisesRegex(PatchFormatError, "already a multi-section"):
                convert.merge([root / "a.hlpatch", root / "m.hlpatch"], "x", root / "o.hlpatch")
            with self.assertRaisesRegex(PatchFormatError, "at least two"):
                convert.merge([root / "a.hlpatch"], "x", root / "o.hlpatch")
            convert.merge([root / "a.hlpatch", root / "b.hlpatch"], "x", root / "o.hlpatch", atomic=False)
            self.assertFalse(sections((root / "o.hlpatch").read_text(encoding="utf-8"))[0].atomic)
            with self.assertRaisesRegex(PatchFormatError, "already exists"):
                convert.merge([root / "a.hlpatch", root / "b.hlpatch"], "x", root / "o.hlpatch")
            with self.assertRaisesRegex(PatchFormatError, "already a single-target"):
                convert.split(root / "a.hlpatch")


class AppliedTests(unittest.TestCase):
    def test_applied_accepts_file_section_and_legacy_names(self):
        specs = sections(MULTI)
        results = [engine._result(s, "applied").as_dict() for s in specs]
        with mock.patch.dict(_patches._state, {"report": {"results": results}}):
            for name in ("m.fix", "m.fix#1", "m.fix#one", "m.fix:pkg.A.two", "m.fix-one"):
                self.assertTrue(_patches.applied(name), name)
            self.assertFalse(_patches.applied("m.fix#3"))
        results[1]["status"] = "failed"
        with mock.patch.dict(_patches._state, {"report": {"results": results}}):
            self.assertFalse(_patches.applied("m.fix"))
            self.assertTrue(_patches.applied("m.fix#one"))


if __name__ == "__main__":
    unittest.main()
