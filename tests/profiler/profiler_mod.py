MOD_INFO = {"id": "profiler_fixture", "dependencies": []}

import os
import struct
import threading
import time

import hlmod


def findex(name):
    return hlmod.findex_for_name("$ProfilerFixture." + name)


def call(name, *args):
    return hlmod.call(findex(name), args)


def say(*parts):
    print(*parts, flush=True)


def attempt(label, function, *args):
    """Run a profiler call and report the Python exception type, never crashing the script."""
    try:
        function(*args)
    except Exception as error:
        say(f"{label} RAISED {type(error).__name__}: {error}")
        return error
    say(f"{label} OK")
    return None


def dump_size():
    return os.path.getsize("hlprofile.dump") if os.path.exists("hlprofile.dump") else -1


def check_dump(rate, ms, samples):
    """The dump must belong to THIS session: its header carries this rate, and the sample count is
    bounded by this session's duration (records from an earlier session would blow past it)."""
    with open("hlprofile.dump", "rb") as stream:
        magic, _version, header_rate = struct.unpack("<4sii", stream.read(12))
    assert magic == b"PROF", magic
    assert header_rate == rate, f"stale dump: header rate {header_rate}, expected {rate}"
    limit = rate * (ms / 1000.0) * 5 + 50  # up to four sampled threads
    assert 0 < samples <= limit, f"{samples} samples for {rate}/s over {ms} ms (limit {limit:.0f})"


def sampled_threads(path="hlprofile.dump"):
    """Thread ids that have at least one sample in a dump (layout: see hlmod-hl/src/profile.c, profile_write)."""
    with open(path, "rb") as stream:
        blob = stream.read()
    position, tids = 12, set()
    while True:
        (when,) = struct.unpack_from("<d", blob, position)
        if when == -1:
            return tids
        tid, event = struct.unpack_from("<ii", blob, position + 8)
        position += 16
        assert event < 0, "unexpected non-sample event"
        tids.add(tid)
        for _ in range(event & 0x3FFFFFFF):
            (first,) = struct.unpack_from("<i", blob, position)
            if first == -1:
                position += 4
                continue
            position += 8
            if first & 0x80000000 == 0:
                (length,) = struct.unpack_from("<i", blob, position)
                position += 4 + length * 2


def session(rate, ms=150):
    """One start/work/end round on the calling thread; the previous dump is left in place on purpose."""
    hlmod.profile_start(rate)
    call("work", ms)
    samples = hlmod.profile_end()
    check_dump(rate, ms, samples)
    say(f"SESSION rate={rate} samples_ok dump={dump_size()}")


def case_repeat():
    for rate in (1000, 250, 2000, 500):
        session(rate)
    say("REPEAT_OK")


def case_worker():
    call("startWorker")
    for rate in (500, 1000, 200):
        session(rate, 200)
        tids = sampled_threads()
        assert len(tids) >= 2, f"only {tids} was sampled: the second HL thread must show up"
    call("stopWorker")
    say("WORKER_OK")


def case_misuse():
    if os.path.exists("hlprofile.dump"):
        os.remove("hlprofile.dump")
    attempt("end-without-start", hlmod.profile_end)
    say("DUMP_AFTER_IDLE_END", dump_size())
    attempt("start", hlmod.profile_start, 500)
    attempt("start-again", hlmod.profile_start, 500)
    call("work", 100)
    attempt("end", hlmod.profile_end)
    say("FRESH_DUMP", dump_size() > 0)
    attempt("end-again", hlmod.profile_end)
    attempt("start-zero", hlmod.profile_start, 0)
    attempt("end-to-bad-path", hlmod.profile_end, "/nonexistent-dir/x.dump")
    hlmod.profile_start(500)
    call("work", 50)
    attempt("end-to-bad-path", hlmod.profile_end, "/nonexistent-dir/x.dump")
    attempt("end-after-failed-write", hlmod.profile_end)
    hlmod.profile_start(300)
    call("work", 100)
    samples = hlmod.profile_end("custom.dump")
    say("CUSTOM_DUMP", os.path.exists("custom.dump"), samples > 0)
    session(500)
    say("MISUSE_DONE")


def case_callback():
    state = {"n": 0}

    def in_game_loop():
        state["n"] += 1
        session(500, 80)

    call("retain", in_game_loop)
    call("invokeRetained")
    call("invokeRetained")
    say("CALLBACK_OK", state["n"])


def case_threaded():
    """start/end from a non-main HL thread, and from Python threads that are not HL threads at all."""
    def on_hl_thread():
        session(500, 80)
        say("HLTHREAD_SESSION")

    call("retain", on_hl_thread)
    call("invokeOnThread")
    call("invokeOnThread")
    errors = []

    def on_python_thread():
        try:
            hlmod.profile_start(500)
            time.sleep(0.1)
            samples = hlmod.profile_end()
            check_dump(500, 100, samples) if samples else None
            say("PYTHREAD_SESSION")
        except BaseException as error:
            errors.append(error)

    for _ in range(2):
        thread = threading.Thread(target=on_python_thread)
        thread.start()
        thread.join()
    assert not errors, errors
    # a session started on one thread may be ended on another
    hlmod.profile_start(500)
    ender = threading.Thread(target=lambda: hlmod.profile_end())
    call("work", 50)
    ender.start()
    ender.join()
    attempt("end-after-cross-thread-end", hlmod.profile_end)
    say("THREADED_OK")


def case_gc():
    call("startWorker")
    call("startCollector")
    try:
        for rate in (1000, 500, 1000):
            session(rate, 200)
    finally:
        call("stopCollector")
        call("stopWorker")
    say("GC_OK")


def case_start_only():
    hlmod.profile_start(500)
    call("work", 50)
    say("START_ONLY_EXITING")


CASES = {
    "repeat": case_repeat, "worker": case_worker, "misuse": case_misuse, "callback": case_callback,
    "threaded": case_threaded, "gc": case_gc, "start_only": case_start_only,
}


def setup(context):
    CASES[os.environ["PROFILER_CASE"]]()


hlmod.register_hook(findex("pythonSetup"), setup)
