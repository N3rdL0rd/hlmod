"""Pure-Python contracts for op-level (`mode: edit`) patches: the step parser,
pattern matching and occurrence selectors, jump/label consistency under
insert/delete (random edit sequences), `expect-ops` hashing and the overlap
rules. Runs on synthetic hlasm text, no bytecode; the end-to-end behaviour is
in tests/patches."""

from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mods"))
sys.path.insert(0, str(ROOT / "vendor" / "crashlink"))

from modcore._patches import edits
from modcore._patches.engine import PatchConfig, resolve
from modcore._patches.format import PatchFormatError, parse

FUNCTION = """\
.f@7  # pkg.Class.method
    .type t@1
    .regs t@3 t@3 t@7 t@0 t@4
    .assigns
        "a" 0
        "flag" 2
    .ops
        Int reg1, 5  @1:10
        .label L1
        Label
        Add reg0, reg0, reg1  @1:11
        Call1 reg3, f@20, reg0
        JSLt reg0, reg1, L1
        Bool reg2, true  @1:12
        JFalse reg2, L8
        Call1 reg3, f@21, reg0  @1:13
        .label L8
        Ret reg0  @1:14
"""


class Context(edits.EditContext):
    KINDS = {"t@3": "i32", "t@7": "bool", "t@0": "void", "t@4": "obj"}

    def type_kind(self, token):
        return self.KINDS.get(token, "?")


def patch(body, header="", id="p"):
    return parse(f"id: {id}\ntarget: pkg.Class.method\nmode: edit\n{header}---\n{body}", f"{id}.hlpatch")


def run(body, header="", text=FUNCTION):
    model = edits.FunctionModel.parse(text)
    outcome = edits.run_patch(model, patch(body, header), Context())
    return model, outcome


def failure(body, header=""):
    with unittest.TestCase().assertRaises(edits.EditError) as caught:
        run(body, header)
    return caught.exception


def ops_of(model):
    return [op.text() for op in model.ops]


class ParserTests(unittest.TestCase):
    def test_every_step_form(self):
        steps = edits.parse_steps("""\
reg $t @prim(i32)
match nth 2: Int $r, 5
replace operand 1 with 7
match all:
    Add _, $a, _
    Ret *
delete
insert at entry:
    Bool $t, true
insert before every Ret $v:
    Nop
match last: Call1 _, f@20, *
insert after:
    Nop
retarget call all @fn(a.b) -> @fn(c.d)
skip call first @fn(a.b) result true
match: Int _, 1
replace:
    Int _, 2
""", "x.hlpatch", 10)
        self.assertEqual([s.kind for s in steps],
                         ["reg", "match", "match", "entry", "every", "match", "retarget", "skip", "match"])
        self.assertEqual(steps[1].selector, edits.Selector("nth", 2))
        self.assertEqual(steps[1].args, ("0", "1", "7"))
        self.assertEqual(steps[2].pattern, ("Add _, $a, _", "Ret *"))
        self.assertEqual((steps[4].action, steps[4].pattern), ("insert-before", ("Ret $v",)))
        self.assertEqual(steps[5].action, "insert-after")
        self.assertEqual(steps[7].args, ("@fn(a.b)", "true"))
        self.assertEqual(steps[2].line, 13)

    def test_errors_name_the_line(self):
        cases = {
            "delete\n": "x.hlpatch:1: `delete` needs a `match` step",
            "match: Ret\n": "x.hlpatch:1: `match` needs an action",
            "match: Ret\nfrobnicate\n": "x.hlpatch:2: expected an action",
            "# c\nwhat is this\n": "x.hlpatch:2: not an edit step",
            "match: Ret\n    Ret\ndelete\n": "x.hlpatch:1: a `match` is either one op",
            "match:\ndelete\n": "x.hlpatch:1: `match` needs an op pattern",
            "match: Ret\nreplace operand 0 with 1\n    Nop\n": "takes no body",
        }
        for text, fragment in cases.items():
            with self.assertRaises(PatchFormatError) as caught:
                edits.parse_steps(text, "x.hlpatch")
            self.assertIn(fragment, str(caught.exception), text)

    def test_header_validation(self):
        with self.assertRaisesRegex(PatchFormatError, "only applies to `mode: edit`"):
            parse(f"id: a\ntarget: t\nexpect-ops: [sha1:{'a' * 40}]\n---\n.ops\n    Ret reg0\n", "x.hlpatch")
        with self.assertRaisesRegex(PatchFormatError, "mode must be"):
            parse("id: a\ntarget: t\nmode: fancy\n---\nx\n", "x.hlpatch")
        with self.assertRaisesRegex(PatchFormatError, "expect-ops entries"):
            parse("id: a\ntarget: t\nmode: edit\nexpect-ops: [nope]\n---\nmatch: Ret\ndelete\n", "x.hlpatch")
        spec = patch("match: Ret\ndelete\n", f"expect-ops: [sha1:{'a' * 40}, sha1:{'b' * 40}]\npriority: -2\n")
        self.assertEqual((spec.mode, len(spec.expect_ops), spec.priority, len(spec.steps)), ("edit", 2, -2, 1))
        # a replace-mode file is untouched by all of this
        plain = parse("id: a\ntarget: t\n---\n.ops\n    Ret reg0\n", "x.hlpatch")
        self.assertEqual((plain.mode, plain.steps, plain.expect_ops), ("replace", (), ()))


class MatchingTests(unittest.TestCase):
    def test_capture_wildcards_and_globs(self):
        model, _ = run("match: Call* $d, f@20, *\nreplace:\n    Call1 $d, f@99, reg0\n")
        self.assertIn("Call1 reg3, f@99, reg0", ops_of(model))
        self.assertNotIn("Call1 reg3, f@20, reg0", ops_of(model))
        # the same variable twice must be the same operand
        model, _ = run("match: Add $x, $x, _\nreplace:\n    Nop\n", text=FUNCTION.replace("Add reg0, reg0, reg1", "Add reg0, reg0, reg1"))
        self.assertIn("Nop", ops_of(model))
        self.assertIn("not found", str(failure("match: Add $x, $x, $x\ndelete\n")))
        model, _ = run("match: Int $r, 5\nreplace operand 1 with 7\n")
        self.assertEqual(ops_of(model)[0], "Int reg1, 7")

    def test_numbers_compare_by_value(self):
        model, _ = run("match: Int _, 0x5\ndelete\n")
        self.assertNotIn("Int reg1, 5", ops_of(model))

    def test_selectors(self):
        calls = "match {sel}: Call1 _, _, _\ndelete\n"
        error = failure(calls.format(sel="one"))
        self.assertIn("matched 2 times", str(error))
        self.assertEqual(error.step.index, 1)
        self.assertEqual(ops_of(run(calls.format(sel="first"))[0]).count("Call1 reg3, f@21, reg0"), 1)
        self.assertEqual(ops_of(run(calls.format(sel="last"))[0]).count("Call1 reg3, f@20, reg0"), 1)
        self.assertEqual(ops_of(run(calls.format(sel="nth 2"))[0]).count("Call1 reg3, f@21, reg0"), 0)
        self.assertEqual([t for t in ops_of(run(calls.format(sel="all"))[0]) if t.startswith("Call1")], [])
        self.assertIn("fewer than the requested nth 3", str(failure(calls.format(sel="nth 3"))))

    def test_not_found_lists_near_misses(self):
        message = str(failure("match: Call1 reg3, f@22, reg0\ndelete\n"))
        self.assertIn("not found", message)
        self.assertIn("Closest ops", message)
        self.assertIn("Call1 reg3, f@20, reg0", message)

    def test_windows(self):
        model, outcome = run("match:\n    Bool $f, true\n    JFalse $f, _\nreplace:\n    Nop\n")
        self.assertEqual(ops_of(model)[5:7], ["Nop", "Call1 reg3, f@21, reg0"])
        self.assertEqual(len(outcome.windows[0]), 2)

    def test_replace_operand_rejects_jump_operands_and_bad_indices(self):
        self.assertIn("jump target", str(failure("match: JFalse _, _\nreplace operand 1 with L1\n")))
        self.assertIn("has 2 operand", str(failure("match: JFalse _, _\nreplace operand 5 with reg1\n")))


class EditTests(unittest.TestCase):
    def test_insert_before_every_ret_uses_a_new_register(self):
        model, _ = run("reg $tmp t@3\ninsert before every Ret $v:\n    Int $tmp, 1\n    Add $v, $v, $tmp\n")
        self.assertEqual(ops_of(model)[-3:], ["Int reg5, 1", "Add reg0, reg0, reg5", "Ret reg0"])
        self.assertEqual(len(model.regs), 6)
        self.assertIn(".regs t@3 t@3 t@7 t@0 t@4 t@", model.to_text())

    def test_insert_before_takes_the_jumps_that_went_to_the_op(self):
        model, _ = run("insert before every Ret:\n    Nop\n")
        positions = model.label_positions()
        self.assertEqual(model.ops[positions["L8"]].text(), "Nop")  # the JFalse still reaches the inserted code
        model, _ = run("match: Ret _\ninsert after:\n    Nop\n")
        self.assertEqual(ops_of(model)[-2:], ["Ret reg0", "Nop"])

    def test_insert_at_entry_is_not_a_loop_target(self):
        model, _ = run("insert at entry:\n    Nop\n")
        self.assertEqual(model.ops[0].text(), "Nop")
        self.assertEqual(model.ops[0].pos, "1:10")
        self.assertEqual(model.label_positions()["L1"], 2)

    def test_body_labels_are_renamed_and_may_jump_to_function_labels(self):
        body = "insert before every Ret:\n    JTrue reg2, skip\n    Nop\n    .label skip\n    JAlways L8\n"
        model, _ = run(body.replace("insert before every Ret", "match: Call1 _, f@21, _\ninsert before"))
        self.assertTrue(any(label.startswith("E1.") for op in model.ops for label in op.labels))
        # two occurrences get two distinct labels
        model, _ = run(body)
        labels = [label for op in model.ops for label in op.labels if label.startswith("E")]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertEqual(len(labels), 1)

    def test_unknown_label_and_variable_are_errors(self):
        self.assertIn("not a label", str(failure("match: Ret _\ninsert before:\n    JAlways nowhere\n")))
        self.assertIn("unknown variable $zzz", str(failure("match: Ret _\ninsert before:\n    Ret $zzz\n")))
        self.assertIn("takes 1 operand", str(failure("match: Ret _\ninsert before:\n    Ret reg0, reg1\n")))
        self.assertIn("unknown opcode", str(failure("match: Ret _\ninsert before:\n    Retx reg0\n")))

    def test_interior_jump_target_refused(self):
        model, _ = run("match:\n    Label\n    Add _, _, _\ndelete\n")  # the label is on the FIRST op: fine
        self.assertEqual(model.ops[model.label_positions()["L1"]].text(), "Call1 reg3, f@20, reg0")
        error = str(failure("match:\n    Int _, 5\n    Label\ndelete\n"))
        self.assertIn("inside the matched window", error)

    def test_delete_moves_labels_to_the_next_op(self):
        model, _ = run("match: Label\ndelete\n")
        self.assertEqual(model.ops[model.label_positions()["L1"]].text(), "Add reg0, reg0, reg1")

    def test_skip_call_defaults_by_result_type(self):
        text = FUNCTION.replace("Call1 reg3, f@20, reg0", "Call1 reg1, f@20, reg0")  # reg1 is an i32
        self.assertIn("Int reg1, 9", ops_of(run("skip call first f@20 result 9\n", text=text)[0]))
        self.assertIn("Int reg1, 0", ops_of(run("skip call first f@20\n", text=text)[0]))
        self.assertIn("returns void", str(self._raises(FUNCTION, "skip call first f@20 result 9\n")))
        self.assertNotIn("Call1 reg3, f@20, reg0", ops_of(run("skip call first f@20\n")[0]))  # reg3 is void: removed
        text = FUNCTION.replace("Call1 reg3, f@20, reg0", "Call1 reg2, f@20, reg0")  # reg2 is bool
        self.assertIn("Bool reg2, false", ops_of(run("skip call f@20\n", text=text)[0]))
        text = FUNCTION.replace("Call1 reg3, f@20, reg0", "Call1 reg4, f@20, reg0")  # reg4 is an object
        self.assertIn("Null reg4", ops_of(run("skip call f@20\n", text=text)[0]))
        self.assertIn("only `result null`", str(self._raises(text, "skip call f@20 result 3\n")))

    def _raises(self, text, body):
        with self.assertRaises(edits.EditError) as caught:
            run(body, text=text)
        return caught.exception

    def test_retarget_call(self):
        model, _ = run("retarget call all f@20 -> f@50\n")
        self.assertIn("Call1 reg3, f@50, reg0", ops_of(model))
        self.assertIn("no op refers to", str(failure("retarget call f@77 -> f@50\n")))

    def test_failing_step_names_its_number(self):
        error = failure("match: Int _, 5\ndelete\nmatch: Nop\ndelete\n")
        self.assertEqual(error.step.index, 2)

    def test_debug_positions_follow_inserted_ops(self):
        model, _ = run("match: Bool _, true\ninsert before:\n    Nop\n")
        text = model.to_text()
        self.assertIn("Nop  @1:12", text)  # takes the anchor's position
        self.assertTrue(text.count("@1:12") == 1)  # and the next op needs no repeat

    def test_assigns_follow_their_ops(self):
        model, _ = run("insert at entry:\n    Nop\n")
        self.assertIn('"flag" 3', model.to_text())  # the assigning op moved from index 1.. down by one
        self.assertIn('"a" 0', model.to_text())


class RoundTripAndLabelProperties(unittest.TestCase):
    def test_text_round_trips(self):
        self.assertEqual(edits.FunctionModel.parse(FUNCTION).to_text(), FUNCTION)

    def test_random_edits_keep_jumps_consistent(self):
        """After any sequence of inserts/deletes/replacements every jump still reaches its original
        target op (or what follows it when deleted), only ever through ops that were inserted."""
        rng = random.Random(1234)
        for _ in range(300):
            model = edits.FunctionModel.parse(FUNCTION)
            original = {op.uid: op for op in model.ops}
            targets = {}  # jump op uid -> uid of the op it targets
            labels = model.label_positions()
            for op in model.ops:
                for slot in edits.jump_slots(op):
                    targets[op.uid] = model.ops[labels[op.operands[slot]]].uid
            for step in range(rng.randint(1, 6)):
                index = rng.randrange(len(model.ops))
                new = [edits.Op("Nop", [], model.ops[index].pos, model.next_uid + k, "p") for k in range(rng.randint(0, 2))]
                model.next_uid += len(new)
                kind = rng.choice(["before", "after", "delete", "replace", "entry"])
                try:
                    if kind == "before":
                        model.insert_before(index, new)
                    elif kind == "after":
                        model.insert_at(index + 1, new)
                    elif kind == "entry":
                        model.insert_at(0, new)
                    elif kind == "delete":
                        if model.ops[index].uid in targets:
                            continue  # deleting a jump op is the author's problem; its landing is checked below
                        model.replace_window(index, index + 1, [])
                    else:
                        model.replace_window(index, index + 1, new)
                except edits.EditError:
                    continue
                model.check_labels()
            # round trip through text
            again = edits.FunctionModel.parse(model.to_text())
            self.assertEqual([op.text() for op in again.ops], [op.text() for op in model.ops])
            self.assertEqual(again.label_positions(), model.label_positions())
            labels = model.label_positions()
            alive = {op.uid: i for i, op in enumerate(model.ops)}
            for jump_uid, target_uid in targets.items():
                if jump_uid not in alive:
                    continue
                op = model.ops[alive[jump_uid]]
                landing = labels[op.operands[edits.jump_slots(op)[0]]]
                if target_uid in alive:
                    self.assertLessEqual(landing, alive[target_uid])
                    between = model.ops[landing:alive[target_uid]]
                    self.assertTrue(all(o.uid >= len(original) or o.owner for o in between), (landing, between))
                else:
                    # the target was replaced or deleted: landing is at or before the next surviving original op
                    later = [alive[u] for u in alive if u > target_uid and u < len(original)]
                    self.assertTrue(not later or landing <= min(later))


class ExpectOpsTests(unittest.TestCase):
    BODY = "match: Call1 $d, f@20, *\nreplace operand 1 with f@50\n"

    def test_hash_pins_the_matched_region_only(self):
        _, outcome = run(self.BODY)
        pin = f"expect-ops: [{outcome.hashes[0]}]\n"
        run(self.BODY, pin)  # same function: fine
        # an unrelated op elsewhere changes: still applies
        changed = FUNCTION.replace("Bool reg2, true  @1:12", "Bool reg2, false  @1:12")
        run(self.BODY, pin, text=changed)
        # ops inserted before the window shift jump offsets, not the hash
        shifted = FUNCTION.replace("        Int reg1, 5  @1:10\n", "        Nop  @1:10\n        Int reg1, 5\n")
        run(self.BODY, pin, text=shifted)
        # the matched region itself changed (a wildcard still matches)
        altered = FUNCTION.replace("Call1 reg3, f@20, reg0", "Call1 reg3, f@20, reg1")
        error = str(self._fail(self.BODY, pin, altered))
        self.assertIn("matched region changed", error)
        self.assertIn(outcome.hashes[0], error)

    def test_pattern_not_found_is_a_different_message(self):
        _, outcome = run(self.BODY)
        message = str(self._fail("match: Call1 _, f@99, *\ndelete\n", f"expect-ops: [{outcome.hashes[0]}]\n", FUNCTION))
        self.assertIn("not found", message)

    def test_count_must_match_the_match_steps(self):
        message = str(self._fail(self.BODY, f"expect-ops: [sha1:{'0' * 40}, sha1:{'1' * 40}]\n", FUNCTION))
        self.assertIn("lists 2 hash(es) but the patch has 1", message)

    def _fail(self, body, header, text):
        with self.assertRaises(edits.EditError) as caught:
            run(body, header, text)
        return caught.exception


class OverlapTests(unittest.TestCase):
    def claims(self, body):
        return run(body)[1]

    def test_overlap_needs_a_writer(self):
        write_a = self.claims("match: Call1 _, f@20, *\nreplace operand 1 with f@50\n")
        write_b = self.claims("match: Call1 _, f@21, *\nreplace operand 1 with f@51\n")
        self.assertEqual(edits.overlaps(write_a, write_b), [])
        both = self.claims("match all: Call1 _, _, *\nreplace operand 1 with f@52\n")
        self.assertEqual(len(edits.overlaps(write_a, both)), 1)
        # two insertions at the same op share it; context reads do not conflict with each other
        ins_a = self.claims("insert before every Ret:\n    Nop\n")
        ins_b = self.claims("insert before every Ret:\n    Nop\n")
        self.assertEqual(edits.overlaps(ins_a, ins_b), [])
        reader = self.claims("match:\n    Ret _\ninsert before:\n    Nop\n")
        self.assertEqual(edits.overlaps(reader, ins_a), [])
        # but a writer against an insertion anchor or a context op is a conflict
        deleter = self.claims("match: Ret _\ndelete\n")
        self.assertEqual(len(edits.overlaps(deleter, ins_a)), 1)
        context = self.claims("match:\n    Bool _, true\n    JFalse _, _\ninsert after:\n    Nop\n")
        writer = self.claims("match: Bool _, true\nreplace operand 1 with false\n")
        self.assertEqual(len(edits.overlaps(context, writer)), 1)

    def test_ops_created_by_another_patch_are_a_conflict(self):
        model = edits.FunctionModel.parse(FUNCTION)
        edits.run_patch(model, patch("insert before every Ret:\n    Nop\n", id="a"), Context())
        with self.assertRaises(edits.ConflictError):
            edits.run_patch(model, patch("match: Nop\ndelete\n", id="b"), Context())

    def test_two_inserts_at_one_place_apply_in_order(self):
        model = edits.FunctionModel.parse(FUNCTION)
        edits.run_patch(model, patch("insert before every Ret:\n    Nop\n", id="a"), Context())
        edits.run_patch(model, patch("insert before every Ret:\n    Label\n", id="b"), Context())
        self.assertEqual(ops_of(model)[-3:], ["Nop", "Label", "Ret reg0"])


class ResolveTests(unittest.TestCase):
    def spec(self, id, mode="edit", target="pkg.Class.method"):
        body = "match: Ret\ndelete\n" if mode == "edit" else ".ops\n    Ret reg0\n"
        return parse(f"id: {id}\ntarget: {target}\nmode: {mode}\n---\n{body}", f"{id}.hlpatch", id)

    def statuses(self, specs):
        active, results = resolve(specs, PatchConfig())
        return sorted(s.id for s in active), {r.id: r.status for r in results}

    def test_edit_patches_share_a_function_whole_function_patches_do_not(self):
        self.assertEqual(self.statuses([self.spec("a"), self.spec("b")]), (["a", "b"], {}))
        self.assertEqual(self.statuses([self.spec("a"), self.spec("b"), self.spec("c", "replace")]),
                         ([], {"a": "conflict", "b": "conflict", "c": "conflict"}))
        self.assertEqual(self.statuses([self.spec("a", "replace"), self.spec("b", "replace")])[0], [])

    def test_prefer_still_picks_one_edit_patch(self):
        active, results = resolve([self.spec("a"), self.spec("b")], PatchConfig(prefer={"pkg.Class.method": "b"}))
        self.assertEqual([s.id for s in active], ["b"])
        self.assertEqual({r.id: r.status for r in results}, {"a": "superseded"})


if __name__ == "__main__":
    unittest.main()
