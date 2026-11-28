"""`dcmod.events` / `dcmod.hooks_events` contracts that need no running game:
every event is documented, and every event published by a hook exists
(the modules import the native `hlmod`, so they are parsed, not imported)."""

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
DCMOD = ROOT / "mods" / "dcmod"


def _events() -> dict[str, str | None]:
    tree = ast.parse((DCMOD / "events.py").read_text(encoding="utf-8"))
    found: dict[str, str | None] = {}
    body = tree.body
    for index, node in enumerate(body):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            value = node.value
            is_event = (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                        and value.func.id == "Event")
            if not is_event:
                continue
            nxt = body[index + 1] if index + 1 < len(body) else None
            doc = None
            if isinstance(nxt, ast.Expr) and isinstance(nxt.value, ast.Constant):
                doc = nxt.value.value
            found[node.target.id] = doc
    return found


class EventContractTests(unittest.TestCase):
    def test_every_event_has_a_docstring(self):
        for name, doc in _events().items():
            self.assertTrue(doc and doc.strip(), f"event {name} has no docstring")

    def test_new_gameplay_events_exist(self):
        names = _events()
        for name in ("hero_placed", "hero_damaged", "hero_healed", "hero_died", "mob_spawned",
                     "mob_damaged", "mob_killed", "item_picked_up", "loot_picked_up", "item_dropped",
                     "loot_spawned", "level_entered", "level_left"):
            self.assertIn(name, names)

    def test_hooks_only_emit_declared_events(self):
        declared = set(_events())
        tree = ast.parse((DCMOD / "hooks_events.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "emit" and isinstance(node.func.value, ast.Attribute)
                    and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "events"):
                self.assertIn(node.func.value.attr, declared)


if __name__ == "__main__":
    unittest.main()


class SaveFileNameTests(unittest.TestCase):
    def test_only_plain_slot_files_match(self):
        import re
        source = (Path(__file__).resolve().parents[2] / "mods" / "dcmod" / "hooks.py").read_text()
        pattern = re.search(r'_SAVE_FILE = re\.compile\(r"(.+)"\)', source).group(1)
        regex = re.compile(pattern)
        self.assertEqual(regex.match("user_3.dat").group(1), "3")
        self.assertIsNotNone(regex.match("save/user_3.dat"))
        self.assertIsNone(regex.match("MSave/user_0.dat"))
        self.assertIsNone(regex.match("backup_user_1.dat"))
