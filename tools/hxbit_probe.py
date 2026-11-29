"""Observe how Dead Cells' hxbit serialiser treats game objects and Python subclasses.

Runs INSIDE the game: a mod (or a script that returns quickly) executes this file and calls
`start("<output file>")`, which runs `main` on a background thread (a REPL script is cut off after
60 s, and only `scheduler.next_tick` callbacks may touch game objects):

    exec(open("tools/hxbit_probe.py").read())
    start("/tmp/hxbit-probe.txt")

`main` waits for the title screen, starts a new run, and writes one line per observation to the
output file (flushed after every line, so a crash keeps the evidence). Nothing is written to a real
save: every serialisation targets memory, except one `Save.save(user, True)` that writes under the
working directory's `save/` (the live harness sandbox blocks the Steam cloud). Mutations of live
state (swapping a Python subclass instance into the hero's inventory) are reverted.

`parse_hxs_header` and `scan_streams` are pure Python and also usable outside the game.
"""
from __future__ import annotations

import time
import traceback
import zlib

# -- pure helpers (no game needed) ---------------------------------------------------------------


def read_varstring(data: bytes, pos: int) -> tuple[str | None, int]:
    """hxbit string: length+1 (a byte below 128, else 0x80 and an int32), then UTF-8; 0 is null."""
    size = data[pos]
    pos += 1
    if size == 128:
        size = int.from_bytes(data[pos:pos + 4], "little", signed=True)
        pos += 4
    if size == 0:
        return None, pos
    return data[pos:pos + size - 1].decode("utf-8"), pos + size - 1


def parse_hxs_header(data: bytes, pos: int = 0) -> list[tuple[str, int, int]]:
    """The class table of an HXS stream starting at `pos`: `[(class name, index, checksum)]`."""
    magic, pos = read_varstring(data, pos)
    if magic != "HXS":
        raise ValueError("not an HXS stream")
    if data[pos] != 1:
        raise ValueError(f"unsupported HXS version {data[pos]}")
    pos += 1
    classes = []
    while True:
        name, pos = read_varstring(data, pos)
        if name is None:
            return classes
        index = (data[pos] << 8) | data[pos + 1]
        crc = int.from_bytes(data[pos + 2:pos + 6], "little", signed=True)
        classes.append((name, index, crc))
        pos += 6


def scan_streams(data: bytes) -> list[tuple[int, list[tuple[str, int, int]]]]:
    """Every HXS stream header inside `data` (a decompressed save payload): `[(offset, classes)]`."""
    found, start = [], 0
    marker = b"\x04HXS\x01"
    while True:
        start = data.find(marker, start)
        if start < 0:
            return found
        try:
            found.append((start, parse_hxs_header(data, start)))
        except (ValueError, IndexError, UnicodeDecodeError):
            pass
        start += 1


SAVE_HEADER_SIZE = 59


def save_payload(file_bytes: bytes) -> bytes:
    """The zlib payload of a save file (`Save.packData`: a 59-byte header, then zlib data)."""
    return zlib.decompress(file_bytes[SAVE_HEADER_SIZE:])


# -- in-game part ---------------------------------------------------------------------------------

_out = None
_t0 = time.time()


def log(*parts) -> None:
    line = "%6.1f %s" % (time.time() - _t0, " ".join(str(p) for p in parts))
    if _out is not None:
        _out.write(line + "\n")
        _out.flush()
    print(line, flush=True)


def on_game(fn, timeout: float = 60):
    """Run `fn` on the game thread (`scheduler.next_tick`) and return its result (or None).

    The probe must itself run on a background thread (see `start`): a REPL script is cut off after 60 s."""
    from modcore import scheduler
    box: dict = {}

    def run():
        try:
            box["r"] = fn()
        except BaseException:
            box["e"] = traceback.format_exc()
        box.setdefault("r", None)

    scheduler.next_tick(run)
    start = time.time()
    while not box and time.time() - start < timeout:
        time.sleep(0.05)
    if "e" in box:
        log("EXCEPTION", box["e"].strip().replace("\n", " | "))
    elif not box:
        log("TIMEOUT")
    return box.get("r")


def step(name: str, fn):
    log("==", name)
    return on_game(fn)


def native_name(obj) -> str | None:
    import hlmod
    try:
        return hlmod.inspect_native(obj).get("name")
    except Exception as error:
        return f"<{error!r}>"


def to_py(data) -> bytes:
    return bytes.fromhex(data.toHex())


def to_haxe(data: bytes):
    from stubs.haxe.io import Bytes
    return Bytes.ofString("", None) if not data else Bytes(data, len(data))


def array_items(arr) -> list:
    return [arr.getDyn(i) for i in range(arr.length)]


def class_names(data: bytes, pos: int = 0) -> list[str]:
    return ["%s#%d" % (name, index) for name, index, _ in parse_hxs_header(data, pos)]


def save_stream(obj, any_ref: bool = False):
    """Serialise `obj` alone the way a `Save` chunk does; returns the haxe Bytes."""
    from stubs.hxbit import Serializer
    ser = Serializer()
    ser.beginSave()
    (ser.addAnyRef if any_ref else ser.addKnownRef)(obj)
    return ser.endSave(None)


def load_stream(data, cls, clid: int, any_ref: bool = False):
    from stubs.hxbit import Serializer
    ser = Serializer()
    ser.beginLoad(data, None)
    result = ser.getAnyRef() if any_ref else ser.getRef(cls, clid)
    ser.endLoad()
    return result


def describe_item(item) -> str:
    return "native=%s kind=%s posID=%s altItem=%s" % (
        native_name(item), item.kind, item.posID,
        None if item.altItem is None else native_name(item.altItem))


def main(out_path: str = "/tmp/hxbit-probe.txt", run: bool = True) -> None:
    global _out
    _out = open(out_path, "w")
    import hlmod
    from stubs.Type import Type
    from stubs.hxbit import Serializer
    from stubs.pr import Game, TitleScreen
    from stubs.tool import InventItem, Save
    import dcmod.events as events

    # -- the events, recorded for every stream the game makes --
    event_log: list[str] = []

    def hook_events():
        def begin_save(ser):
            event_log.append("begin_save")

        def end_save(ser, data, position):
            event_log.append("end_save len=%d pos=%d classes=%s" % (data.length, position, class_names(to_py(data), position)))

        def begin_load(ser, data, position):
            event_log.append("begin_load len=%d pos=%d" % (data.length, position))

        def end_load(ser):
            event_log.append("end_load inPos=%d inputLen=%d" % (ser.inPos, ser.input.length))

        events.serialize_begin_save.subscribe(begin_save)
        events.serialize_end_save.subscribe(end_save)
        events.serialize_begin_load.subscribe(begin_load)
        events.serialize_end_load.subscribe(end_load)

    hook_events()

    # -- 0. class tables --
    def tables():
        log("CLASSES length", Serializer.CLASSES.length, "CLIDS set", Serializer.CLIDS is not None)
        classes = array_items(Serializer.CLASSES)
        log("fetched", len(classes))
        item_cls = Type.resolveClass("tool.InventItem")
        log("resolveClass(tool.InventItem)", Type.getClassName(item_cls), "CLASSES[690]", Type.getClassName(classes[690]))
        log("sample names", [Type.getClassName(classes[i]) for i in (0, 1, 2, 690, 753)])

    step("class tables", tables)

    if not run:
        return
    start = time.time()
    while not on_game(lambda: TitleScreen.ME is not None) and time.time() - start < 90:
        time.sleep(0.5)
    log("title screen")
    on_game(lambda: TitleScreen.ME.startNewGame(False))
    start = time.time()
    while time.time() - start < 60:
        if on_game(lambda: Game.ME is not None and Game.ME.hero is not None and Game.ME.hero._level is not None):
            break
        time.sleep(0.5)
    time.sleep(1.0)

    ctx: dict = {}

    def objects():
        game = Game.ME
        ctx.update(game=game, user=game.user, hero=game.hero)
        inv = game.hero.inventory
        ctx["inv"] = inv
        ctx["items"] = array_items(inv.items)
        log("hero", native_name(game.hero), "inventory", native_name(inv), "items", [describe_item(i) for i in ctx["items"] if i is not None])
        ctx["item_cls"] = Type.resolveClass("tool.InventItem")
        ctx["clid"] = ctx["items"][0].getCLID()
        log("InventItem getCLID", ctx["clid"])

    step("objects", objects)

    # -- 1. control: plain game objects --
    def roundtrip(label, obj, cls_name=None, any_ref=False, compare=None):
        data = save_stream(obj, any_ref)
        raw = to_py(data)
        log(label, "bytes", len(raw), "header classes", class_names(raw)[:12], "...(%d)" % len(class_names(raw)))
        cls = Type.resolveClass(cls_name or native_name(obj))
        back = load_stream(data, cls, obj.getCLID(), any_ref)
        log(label, "loaded", native_name(back), "same object" if back is obj else "new object", compare(obj, back) if compare else "")
        return raw, back

    def control_item():
        item = ctx["items"][0]
        raw, back = roundtrip("InventItem(known)", item, "tool.InventItem",
                              compare=lambda a, b: "kind %s==%s posID %s==%s" % (a.kind, b.kind, a.posID, b.posID))
        log("InventItem hex", raw.hex())
        roundtrip("InventItem(any)", item, any_ref=True)

    step("control: InventItem", control_item)

    def control_user():
        user = ctx["user"]
        roundtrip("User", user, "User", compare=lambda a, b: "userId %s==%s deathMoney %s==%s" % (a.userId, b.userId, a.deathMoney, b.deathMoney))
        data = user.mainGameData
        log("mainGameData", native_name(data))
        if data is not None:
            roundtrip("GameData", data, "tool.GameData")

    step("control: User / GameData", control_user)

    # -- 2. Python subclass of InventItem --
    class PyItem(InventItem):
        def __init__(self, kind):
            super().__init__(kind)
            self.extra = 42

    ctx["PyItem"] = PyItem

    def subclass_basic():
        base_item = ctx["items"][0]
        plain = InventItem(base_item.kind)
        py = PyItem(base_item.kind)
        ctx["plain"], ctx["py"] = plain, py
        log("getCLID plain", plain.getCLID(), "py", py.getCLID(), "native names", native_name(plain), "|", native_name(py), "py.extra", py.extra)
        raw_plain = to_py(save_stream(plain))
        py_data = save_stream(py)
        raw_py = to_py(py_data)
        log("stream lengths plain", len(raw_plain), "py", len(raw_py), "header classes py", class_names(raw_py))
        log("PyItem name in stream", b"PyItem" in raw_py, "| 'work' in stream", b"<locals>" in raw_py)
        # uids differ; compare everything but the first varint-encoded uid
        log("plain hex", raw_plain.hex())
        log("py    hex", raw_py.hex())
        back = load_stream(py_data, ctx["item_cls"], py.getCLID())
        log("loaded py ->", native_name(back), "is py", back is py, "isinstance PyItem", isinstance(back, PyItem),
            "has extra", hasattr(back, "extra"), "kind", back.kind)
        for label, any_ref in (("any", True),):
            data = save_stream(py, any_ref)
            back = load_stream(data, ctx["item_cls"], py.getCLID(), any_ref)
            log("loaded py (%s ref) ->" % label, native_name(back), "has extra", hasattr(back, "extra"))

    step("subclass: alone", subclass_basic)

    def subclass_nested():
        plain, py = ctx["plain"], ctx["py"]
        py.extra = 1234
        plain.altItem = py
        data = save_stream(plain)
        raw = to_py(data)
        log("plain(altItem=py) bytes", len(raw), "header", class_names(raw), "PyItem in stream", b"PyItem" in raw)
        back = load_stream(data, ctx["item_cls"], plain.getCLID())
        alt = back.altItem
        log("loaded altItem ->", native_name(alt), "is py", alt is py, "has extra", hasattr(alt, "extra"), "kind", alt.kind)
        plain.altItem = None

    step("subclass: nested as altItem", subclass_nested)

    def subclass_in_inventory():
        inv, items = ctx["inv"], ctx["items"]
        original = inv.items.getDyn(0)
        py = PyItem(original.kind)
        py.posID = original.posID
        py.extra = 7
        try:
            inv.items.setDyn(0, py)
            log("slot 0 now", native_name(array_items(inv.items)[0]))
            data = save_stream(inv)
            raw = to_py(data)
            log("Inventory bytes", len(raw), "header", class_names(raw), "PyItem in stream", b"PyItem" in raw)
            back = load_stream(data, Type.resolveClass("tool.Inventory"), inv.getCLID())
            loaded = array_items(back.items)
            log("loaded Inventory items", [native_name(i) for i in loaded], "has extra", [hasattr(i, "extra") for i in loaded if i is not None])
            hero = ctx["hero"]
            hero_data = save_stream(hero)
            raw = to_py(hero_data)
            names = [name for name, _, _ in parse_hxs_header(raw)]
            log("Hero(known) bytes", len(raw), "classes", len(names), "PyItem in stream", b"PyItem" in raw,
                "Weapon-like classes", [n for n in names if "eapon" in n])
            log("Hero stream classes", names)
            hero_back = load_stream(hero_data, Type.resolveClass("en.Hero"), hero.getCLID())
            loaded = array_items(hero_back.inventory.items)
            log("loaded hero ->", native_name(hero_back), [describe_item(i) for i in loaded if i is not None],
                "has extra", [hasattr(i, "extra") for i in loaded if i is not None])
        finally:
            inv.items.setDyn(0, original)

    step("subclass: in hero inventory (Inventory, Hero)", subclass_in_inventory)

    # -- 3. the game's own save path --
    def genSave_with_subclass():
        import hlmod
        inv = ctx["inv"]
        original = inv.items.getDyn(0)
        py = PyItem(original.kind)
        py.posID = original.posID
        py.extra = 7
        user = ctx["user"]
        try:
            event_log.clear()
            file_bytes = Save.genSave(user, False)
            log("genSave (clean inventory) events", event_log[:])
            raw = to_py(file_bytes)
            payload = save_payload(raw)
            streams = scan_streams(payload)
            log("save file bytes", len(raw), "payload", len(payload), "streams", [(o, len(c), c[0][0] if c else None) for o, c in streams])
            ctx["clean_file"] = file_bytes
            inv.items.setDyn(0, py)
            file_bytes = Save.genSave(user, False)
            payload = save_payload(to_py(file_bytes))
            log("genSave with PyItem in slot 0: payload", len(payload), "PyItem name in payload", b"PyItem" in payload, "<locals> in payload", b"<locals>" in payload)
            ctx["py_file"] = file_bytes
        finally:
            inv.items.setDyn(0, original)

    step("game save with a subclass in the inventory (genSave, in memory)", genSave_with_subclass)

    def readSave_back():
        event_log.clear()
        for label in ("clean_file", "py_file"):
            if label not in ctx:
                continue
            user = Save.readSave(ctx[label])
            game = user.mainGame
            log(label, "readSave ->", native_name(user), "mainGame", native_name(game))
            hero = None if game is None else game.hero
            if hero is not None:
                log(label, "loaded hero inventory", [describe_item(i) for i in array_items(hero.inventory.items) if i is not None],
                    "has extra", [hasattr(i, "extra") for i in array_items(hero.inventory.items) if i is not None])
        log("events around readSave", event_log[:])

    step("readSave of both", readSave_back)

    # -- header edit: a class the running game does not know --
    def unknown_class():
        data = save_stream(ctx["items"][0])
        raw = bytearray(to_py(data))
        at = raw.find(b"tool.InventItem")
        raw[at + len("tool.") ] = ord("X")
        try:
            load_stream(to_haxe(bytes(raw)), ctx["item_cls"], ctx["clid"])
            log("renamed class: loaded without error")
        except Exception as error:
            log("renamed class ->", repr(error)[:300])

    step("unknown class name in the header", unknown_class)

    # -- the game's own save call, written under ./save --
    def real_save():
        import os
        path = "save/" + Save.fileName(None)
        stamp = lambda: os.stat(path).st_mtime_ns if os.path.exists(path) else None
        before_stamp = stamp()
        before = sorted(os.listdir("save")) if os.path.isdir("save") else None
        event_log.clear()
        Save.save(ctx["user"], True)
        after = sorted(os.listdir("save")) if os.path.isdir("save") else None
        log("Save.save(user, True) events", event_log[:])
        log("save dir before", before, "after", after, "save file mtime changed", before_stamp != stamp())

    step("Save.save(user, onlyGameData=True)", real_save)
    log("done")
    _out.close()


def start(out_path: str = "/tmp/hxbit-probe.txt", run: bool = True) -> None:
    """Run `main` on a background thread; call this from a mod's top level or a short REPL script."""
    import faulthandler
    import threading
    faulthandler.dump_traceback_later(100, file=open(out_path + ".stacks", "w"))
    threading.Thread(target=main, args=(out_path, run), name="hxbit-probe", daemon=True).start()
