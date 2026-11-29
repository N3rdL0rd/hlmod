"""Exercises `mods/heaps` end-to-end: registers a loose-file overlay
directory and, once the fixture's own `main()` has run (so `hxd.Res.loader`
is actually set), verifies that a path present in the overlay is served from
disk while a path absent from it still falls through to the base game's
`GameFileSystem`. Also covers resource transforms, `heaps.cdb` patching,
and the frame hook that drives `heaps.events.frame` and `modcore.scheduler`."""

import json
import logging
from pathlib import Path
from tempfile import mkdtemp

import hlmod
import heaps
from heaps import cdb
from modcore import scheduler

MOD_INFO = {"id": "heaps_overlay_test", "dependencies": ["heaps"]}

frames = []
scheduled = []
warnings = []
view_types = []
_replace_registrations = {}


def _viewed(path, data):
    view_types.append(type(data))
    return bytes(data).upper()


class _Capture(logging.Handler):
    def emit(self, record):
        warnings.append(record.getMessage())


def initialize() -> None:
    logging.getLogger("heaps").addHandler(_Capture(level=logging.WARNING))
    heaps.add_overlay_dir(Path(__file__).parent / "overlay_res")
    # Small limits so the large-resource policy is testable with tiny files:
    # `big.txt` (300 bytes) and `bigloose.txt` (400) are over the transform
    # limit, `bigloose.txt` is also over the cache bound (streamed from disk).
    heaps.configure(max_transform_size=250, cache_size=350)
    _replace_registrations["existing"] = heaps.replace(
        "replaced.txt", Path(__file__).parent / "replace_src" / "replacement.txt")
    _replace_registrations["new"] = heaps.replace(
        "dir/replaced_new.txt", Path(__file__).parent / "replace_src" / "replacement.txt")
    _replace_registrations["nested"] = heaps.replace(
        "rep/sub/nested.txt", Path(__file__).parent / "replace_src" / "replacement.txt")

    heaps.events.frame.subscribe(lambda: frames.append(1))
    scheduler.after(2, lambda: scheduled.append("two"), frames=True)
    scheduler.every(1, lambda: scheduled.append("tick"), frames=True)

    heaps.transform("credits.txt", lambda path, data: data + b" (transformed)")
    heaps.transform("credits.txt", lambda path, data: data.upper(), priority=-1)
    heaps.transform("dir/base.txt", lambda path, data: data + b"!")
    heaps.transform("big.txt", lambda path, data: data + b"X")
    heaps.transform("bigloose.txt", lambda path, data: data + b"X")
    heaps.transform("big2.txt", lambda path, data: data + b"X")  # over the limit: skipped, warned
    heaps.transform("big2.txt", lambda path, data: data + b"Y", max_size=400)  # explicit: applied

    cdb.add("item", {"id": "Gamma", "name": "Gamma"})
    cdb.modify("item", "Alpha", name="Alpha Prime")
    cdb.remove("item", "Beta")

    @cdb.patch()
    def broken(db):
        db["item"].add({"id": "Half", "name": "Half"})
        raise RuntimeError("deliberate patch failure")

    _mount_layers()
    from modcore import postfix_hook
    postfix_hook(hlmod.findex_for_name("$HeapsFixture.main"))(_check)


def _check(result, *args) -> None:
    load = hlmod.findex_for_name("$HeapsFixture.loadPath")
    overridden = hlmod.call(load, ("title.txt",))
    passthrough = hlmod.call(load, ("credits.txt",))

    assert overridden == "Overridden Title From Mod", overridden
    # Chained in priority order: the +0 append runs first, then +(-1) upper-cases.
    assert passthrough == "BASE GAME CREDITS (TRANSFORMED)", passthrough

    print("HEAPS_OVERLAY_OVERRIDE_OK", flush=True)
    print("HEAPS_OVERLAY_PASSTHROUGH_OK", flush=True)
    print("HEAPS_TRANSFORM_OK", flush=True)

    # Every access path serves the same final bytes; `getSign` is computed
    # from them (a loose file or rewritten entry cannot ask anyone else).
    sign = hlmod.findex_for_name("$HeapsFixture.signOf")
    assert hlmod.call(sign, ("credits.txt",)) == _sign(b"BASE GAME CREDITS (TRANSFORMED)")
    assert hlmod.call(sign, ("title.txt",)) == _sign(b"Overridden Title From Mod")
    assert hlmod.call(sign, ("untouched.txt",)) == 42  # the game's own entry, answering itself
    # Anything the overlay does not implement is still forwarded to the wrapped entry.
    assert "credits.txt" in hlmod.call(_fx("watchPath"), ("credits.txt",))
    print("HEAPS_FORWARD_OK", flush=True)

    _check_streams()
    _check_listing()
    _check_large()
    try:
        hlmod.findex_for_name("$HeapsFixture.randomRead")
    except (NameError, KeyError):
        pass  # this build's FileEntry has no readBytes/size (-D heaps_readbytes)
    else:
        _check_random_access()

    data = json.loads(hlmod.call(load, ("data.cdb",)))
    items = {line["id"]: line["name"] for line in data["sheets"][0]["lines"]}
    assert items == {"Alpha": "Alpha Prime", "Gamma": "Gamma"}, items  # failed patch rolled back
    print("HEAPS_CDB_OK", flush=True)

    _check_layers(load)

    # The fixture ticked three frames before `main` returned.
    assert len(frames) == 3, frames
    assert sorted(scheduled) == ["tick", "tick", "tick", "two"], scheduled
    print("HEAPS_FRAME_OK", flush=True)


def _fx(name):
    return hlmod.findex_for_name("$HeapsFixture." + name)


def _sign(head):
    return int.from_bytes(head[:4].ljust(4, b"\0"), "little", signed=True)


def _stream_expected(data, skip, length):
    return f"{data[skip]}:{data[skip + 1:skip + 1 + length].hex()}:{data[0]}"


def _check_streams() -> None:
    credits = b"BASE GAME CREDITS (TRANSFORMED)"
    stream = bytes(range(256))
    stream_read, input_read = _fx("streamRead"), _fx("inputRead")
    # The `Image.getSize` path (open/skip/readByte/read/close on the entry),
    # over a transformed original, a loose override and an untouched entry.
    assert hlmod.call(stream_read, ("credits.txt", 5, 4)) == _stream_expected(credits, 5, 4)
    assert hlmod.call(stream_read, ("stream.bin", 10, 4)) == _stream_expected(stream, 10, 4)
    assert hlmod.call(stream_read, ("untouched.txt", 2, 3)) == _stream_expected(b"Untouched Base", 2, 3)
    assert hlmod.call(stream_read, ("dir/base.txt", 1, 3)) == _stream_expected(b"Base In Dir!", 1, 3)
    # ...and through `hxd.fs.FileInput`, the haxe.io.Input over that protocol.
    assert hlmod.call(input_read, ("stream.bin", 3, 5)) == stream[3:8].hex()
    assert hlmod.call(input_read, ("credits.txt", 0, 4)) == credits[:4].hex()
    assert hlmod.call(_fx("textOf"), ("dir/shadow.txt",)) == "Mod Shadow"
    # `heaps.replace`: a file elsewhere on disk served for one resource.
    assert hlmod.call(_fx("loadPath"), ("replaced.txt",)) == "Replacement Via Heaps"
    assert hlmod.call(stream_read, ("replaced.txt", 3, 4)) == _stream_expected(b"Replacement Via Heaps", 3, 4)
    assert hlmod.call(_fx("loadCallback"), ("title.txt",)) is True
    assert hlmod.call(_fx("loadCallback"), ("credits.txt",)) is True
    print("HEAPS_STREAM_OK", flush=True)


def _check_listing() -> None:
    listing, exists, is_dir = _fx("listDir"), _fx("existsPath"), _fx("isDirectory")
    # A base directory plus a loose-only file and a replaced new file, with the overriding file once.
    assert hlmod.call(listing, ("dir",)) == "dir/base.txt,dir/loose.txt,dir/replaced_new.txt,dir/shadow.txt"
    # A directory that exists only as loose files.
    assert hlmod.call(listing, ("only",)) == "only/loose_only.txt"
    # Directories that exist only through `heaps.replace`.
    assert hlmod.call(listing, ("rep",)) == "rep/sub/"
    assert hlmod.call(listing, ("rep/sub",)) == "rep/sub/nested.txt"
    # `replaced.txt` replaces a game file: listed once, not twice.
    assert hlmod.call(_fx("listRoot"), ()) == ",".join(sorted([
        "big.txt", "big2.txt", "bigloose.txt", "credits.txt", "data.cdb", "dir/", "only/", "pk/", "rep/",
        "stream.bin", "title.txt", "untouched.txt", "replaced.txt", "layer.txt"]))
    for path in ("dir/loose.txt", "only", "only/loose_only.txt", "untouched.txt", "dir", "stream.bin",
                 "dir/replaced_new.txt", "rep", "rep/sub", "rep/sub/nested.txt", "replaced.txt"):
        assert hlmod.call(exists, (path,)) is True, path
    assert hlmod.call(_fx("loadPath"), ("dir/replaced_new.txt",)) == "Replacement Via Heaps"
    assert hlmod.call(_fx("loadPath"), ("rep/sub/nested.txt",)) == "Replacement Via Heaps"
    assert hlmod.call(_fx("loadPath"), ("replaced.txt",)) == "Replacement Via Heaps"
    assert hlmod.call(is_dir, ("rep",)) is True and hlmod.call(is_dir, ("rep/sub",)) is True
    assert hlmod.call(is_dir, ("dir/replaced_new.txt",)) is False
    assert hlmod.call(exists, ("missing.txt",)) is False
    assert hlmod.call(exists, ("rep/missing.txt",)) is False
    assert hlmod.call(is_dir, ("only",)) is True
    assert hlmod.call(is_dir, ("dir",)) is True
    assert hlmod.call(is_dir, ("title.txt",)) is False
    info = _fx("nameInfo")
    assert hlmod.call(info, ("only/loose_only.txt",)) == "loose_only.txt|txt|only|only/loose_only.txt|true"
    assert hlmod.call(info, ("credits.txt",)) == "credits.txt|txt||credits.txt|true"
    # Untouched resources are still the game's own entry, not an overlay wrapper.
    same = _fx("isSame")
    assert hlmod.call(same, ("untouched.txt",)) is True
    assert hlmod.call(same, ("title.txt",)) is False
    assert hlmod.call(same, ("credits.txt",)) is False
    try:
        hlmod.call(_fx("signOf"), ("missing.txt",))
    except Exception:
        pass
    else:
        raise AssertionError("a missing resource must still raise from `get`")
    print("HEAPS_LISTING_OK", flush=True)


def _check_large() -> None:
    load, stream_read = _fx("loadPath"), _fx("streamRead")
    # Over the transform limit: transform skipped, warned once, original served.
    assert hlmod.call(load, ("big.txt",)) == "B" * 300
    assert hlmod.call(stream_read, ("big.txt", 1, 3)) == _stream_expected(b"B" * 300, 1, 3)
    # A loose override is served whatever its size (transform skipped)...
    assert hlmod.call(load, ("bigloose.txt",)) == "L" * 400
    # ...here from disk ranges, since it is also bigger than the cache.
    assert hlmod.call(stream_read, ("bigloose.txt", 5, 4)) == _stream_expected(b"L" * 400, 5, 4)
    # Two transforms on one big resource: the default one is skipped, the one with `max_size` applies.
    assert hlmod.call(load, ("big2.txt",)) == "B" * 300 + "Y"
    assert hlmod.call(stream_read, ("big2.txt", 1, 3)) == _stream_expected(b"B" * 300 + b"Y", 1, 3)
    skipped = [text for text in warnings if "Not applying resource transform" in text]
    assert any("big.txt" in text and "300 bytes" in text and "heaps_overlay_test" in text
               and "max_transform_size=250" in text for text in skipped), warnings
    assert any("bigloose.txt" in text and "400 bytes" in text for text in skipped), warnings
    assert any("big2.txt" in text and "'big2.txt'" in text for text in skipped), warnings
    assert len(skipped) == 3, skipped  # once per resource and transform, not once per read
    print("HEAPS_LARGE_OK", flush=True)


def _check_random_access() -> None:
    credits = b"BASE GAME CREDITS (TRANSFORMED)"
    stream = bytes(range(256))
    random_read, size = _fx("randomRead"), _fx("sizeOf")

    def expected(data, pos, length):
        out = bytearray(length + 2)
        chunk = data[pos:pos + length]
        out[1:1 + len(chunk)] = chunk
        return f"{len(chunk)}:{bytes(out).hex()}"

    assert hlmod.call(random_read, ("credits.txt", 5, 4)) == expected(credits, 5, 4)
    assert hlmod.call(random_read, ("stream.bin", 250, 10)) == expected(stream, 250, 10)  # clipped at the end
    assert hlmod.call(random_read, ("bigloose.txt", 396, 10)) == expected(b"L" * 400, 396, 10)  # from disk
    assert hlmod.call(size, ("credits.txt",)) == len(credits)
    assert hlmod.call(size, ("stream.bin",)) == 256
    assert hlmod.call(size, ("bigloose.txt",)) == 400
    assert hlmod.call(_fx("dirOf"), ("dir",)) == "dir/base.txt,dir/loose.txt,dir/replaced_new.txt,dir/shadow.txt"
    assert hlmod.call(_fx("dirOf"), ("rep",)) == "rep/sub"
    print("HEAPS_READBYTES_OK", flush=True)


def _check_replace_removal() -> None:
    """Closing a `heaps.replace` registration removes it from listings: the new
    files and the directory that only they made; the replaced base file stays."""
    for registration in _replace_registrations.values():
        registration.close()
    listing, exists = _fx("listDir"), _fx("existsPath")
    assert hlmod.call(listing, ("dir",)) == "dir/base.txt,dir/loose.txt,dir/shadow.txt"
    assert hlmod.call(exists, ("dir/replaced_new.txt",)) is False
    assert hlmod.call(exists, ("rep",)) is False and hlmod.call(exists, ("rep/sub/nested.txt",)) is False
    assert "rep/" not in hlmod.call(_fx("listRoot"), ()).split(",")
    assert "replaced.txt" in hlmod.call(_fx("listRoot"), ()).split(",")
    assert hlmod.call(_fx("loadPath"), ("replaced.txt",)) == "Base Replaced"
    print("HEAPS_REPLACE_REMOVAL_OK", flush=True)


_layer_registrations = {}
_BLOB = bytes(range(256))
_CDB_PAK = ('{"sheets":[{"name":"item","columns":[{"name":"id","typeStr":"0"},{"name":"name","typeStr":"1"}],'
            '"lines":[{"id":"Alpha","name":"Pak Alpha"},{"id":"Beta","name":"Pak Beta"},{"id":"Zed","name":"Zed"}],'
            '"separators":[]}]}')


def _mount_layers() -> None:
    """Two paks and a loose directory, mounted at different priorities:
    pak A (0), loose (5), pak B (10)."""
    root = Path(mkdtemp(prefix="hlmod-layers-"))
    first = heaps.pak.PakFile()
    for path, data in {"layer.txt": b"Pak A Layer", "pk/shared.txt": b"A shared", "pk/a.txt": b"A only",
                       "pk/blob.bin": _BLOB, "pk/sub/deep.txt": b"Deep", "pk/xform.txt": b"pak xform",
                       "pk/viewed.txt": b"view me"}.items():
        first.add(path, data)
    first.write(root / "a.pak")
    second = heaps.pak.PakFile()
    second.add("pk/shared.txt", b"B shared")
    second.add("pk/b.txt", b"B only")
    second.write(root / "b.pak")
    loose = root / "loose" / "pk"
    loose.mkdir(parents=True)
    (loose / "shared.txt").write_bytes(b"Loose shared")
    (loose / "a.txt").write_bytes(b"Loose a")
    (loose / "loose.txt").write_bytes(b"Loose only")
    _layer_registrations["a"] = heaps.add_pak(root / "a.pak", name="paka")
    _layer_registrations["loose"] = heaps.add_overlay_dir(root / "loose", priority=5, name="looseDir")
    _layer_registrations["b"] = heaps.add_pak(root / "b.pak", priority=10, name="pakb")
    _layer_registrations["root"] = root
    heaps.transform("pk/xform.txt", lambda path, data: data + b"!")
    heaps.transform("pk/viewed.txt", _viewed, view=True)
    try:
        heaps.add_pak(root / "missing.pak")
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("a missing pak must raise at registration")
    (root / "junk.pak").write_bytes(b"junk junk junk junk junk")
    try:
        heaps.add_pak(root / "junk.pak")
    except heaps.pak.PakError:
        pass
    else:
        raise AssertionError("a corrupt pak must raise at registration")


def _check_layers(load) -> None:
    stream_read, input_read = _fx("streamRead"), _fx("inputRead")
    assert hlmod.call(load, ("layer.txt",)) == "Pak A Layer"  # a pak over the game's file
    assert hlmod.call(load, ("pk/shared.txt",)) == "B shared"  # priority 10 beats loose 5 and pak 0
    assert hlmod.call(load, ("pk/a.txt",)) == "Loose a"  # loose (5) over pak A (0)
    assert hlmod.call(load, ("pk/b.txt",)) == "B only"
    assert hlmod.call(load, ("pk/loose.txt",)) == "Loose only"
    assert hlmod.call(load, ("pk/xform.txt",)) == "pak xform!"  # transforms apply to pak entries
    assert hlmod.call(_fx("textOf"), ("pk/sub/deep.txt",)) == "Deep"
    assert hlmod.call(_fx("signOf"), ("pk/blob.bin",)) == _sign(_BLOB)
    assert hlmod.call(stream_read, ("pk/blob.bin", 10, 4)) == _stream_expected(_BLOB, 10, 4)
    assert hlmod.call(input_read, ("pk/blob.bin", 3, 5)) == _BLOB[3:8].hex()
    assert hlmod.call(stream_read, ("pk/xform.txt", 2, 3)) == _stream_expected(b"pak xform!", 2, 3)
    assert hlmod.call(_fx("listDir"), ("pk",)) == ("pk/a.txt,pk/b.txt,pk/blob.bin,pk/loose.txt,pk/shared.txt,"
                                                   "pk/sub/,pk/viewed.txt,pk/xform.txt")
    assert hlmod.call(load, ("pk/viewed.txt",)) == "VIEW ME"
    assert view_types and set(view_types) == {memoryview}, view_types  # the transform saw a view, not a copy
    assert hlmod.call(_fx("listDir"), ("pk/sub",)) == "pk/sub/deep.txt"
    exists, is_dir = _fx("existsPath"), _fx("isDirectory")
    assert hlmod.call(exists, ("pk/sub/deep.txt",)) is True
    assert hlmod.call(exists, ("pk/sub",)) is True and hlmod.call(is_dir, ("pk/sub",)) is True
    assert hlmod.call(exists, ("pk/nothing.txt",)) is False
    assert hlmod.call(_fx("isSame"), ("pk/blob.bin",)) is False
    try:
        hlmod.findex_for_name("$HeapsFixture.randomRead")
    except (NameError, KeyError):
        pass
    else:
        assert hlmod.call(_fx("sizeOf"), ("pk/blob.bin",)) == 256
        assert hlmod.call(_fx("randomRead"), ("pk/blob.bin", 250, 10)) == f"6:00{_BLOB[250:].hex()}0000000000"

    # One warning per colliding path naming both layers; a layer pair with
    # identical content stays quiet.
    shared = [text for text in warnings if "pk/shared.txt" in text and "several layers" in text]
    assert len(shared) == 1 and "pakb" in shared[0] and "looseDir" in shared[0], warnings

    # The Python view is the same resolution as the game's.
    fs = heaps.fs
    assert fs.read("pk/shared.txt") == b"B shared"
    assert fs.source_of("pk/shared.txt") == "pakb" and fs.source_of("pk/a.txt") == "looseDir"
    assert fs.source_of("layer.txt") == "paka" and fs.source_of("untouched.txt") == "game"
    assert fs.read("untouched.txt") == b"Untouched Base" and fs.exists("dir/base.txt")
    assert fs.read("pk/xform.txt") == b"pak xform!" and fs.read("pk/xform.txt", transform=False) == b"pak xform"
    assert fs.list("pk")[:2] == ["pk/a.txt", "pk/b.txt"] and "pk/sub/deep.txt" in fs.paths("pk/*")
    assert [info.name for info in fs.layers()] == ["pakb", "looseDir", "heaps_overlay_test:overlay_res", "paka"], fs.layers()

    # A pak's data.cdb replaces the game's whole file, with a warning; heaps.cdb patches still apply on top.
    data_pak = heaps.pak.PakFile()
    data_pak.add("data.cdb", _CDB_PAK.encode())
    data_pak.write(_layer_registrations["root"] / "d.pak")
    count = len(warnings)
    registration = heaps.add_pak(_layer_registrations["root"] / "d.pak", priority=20, name="cdbpak")
    assert any("data.cdb" in text and "heaps.cdb" in text for text in warnings[count:]), warnings
    items = {line["id"]: line["name"] for line in json.loads(hlmod.call(load, ("data.cdb",)))["sheets"][0]["lines"]}
    assert items == {"Alpha": "Alpha Prime", "Zed": "Zed", "Gamma": "Gamma"}, items
    registration.close()
    items = {line["id"]: line["name"] for line in json.loads(hlmod.call(load, ("data.cdb",)))["sheets"][0]["lines"]}
    assert items == {"Alpha": "Alpha Prime", "Gamma": "Gamma"}, items

    # Unmounting restores the layers below; remounting serves again.
    _layer_registrations["b"].close()
    assert hlmod.call(load, ("pk/shared.txt",)) == "Loose shared"
    assert hlmod.call(exists, ("pk/b.txt",)) is False
    _layer_registrations["loose"].close()
    _layer_registrations["a"].close()
    assert hlmod.call(load, ("layer.txt",)) == "Base Layer"
    assert hlmod.call(exists, ("pk",)) is False
    assert [info.name for info in fs.layers()] == ["heaps_overlay_test:overlay_res"], fs.layers()
    _layer_registrations["a"] = heaps.add_pak(_layer_registrations["root"] / "a.pak", name="paka")
    assert hlmod.call(load, ("layer.txt",)) == "Pak A Layer"
    _layer_registrations["a"].close()
    _check_replace_removal()
    print("HEAPS_LAYERS_OK", flush=True)
