MOD_INFO = {"id": "zz_controller", "dependencies": ["modcore"]}

import hlmod
from modcore import HookContext, hook, patch, postfix_hook, prefix_hook, register_hook
from stubs import Calculator, HarmonyFixture

trace: list[str] = []


def _check_prologue_decoder() -> None:
    """Exercises the native-hook engine's x86-64 prologue decoder directly,
    independent of whatever prologue the loaded bytecode's own natives
    happen to have. In particular this pins the fix for a real bug: MSVC's
    Windows x64 ABI treats XMM6-15 as callee-saved, so any native using them
    spills via `movaps [rsp+N], xmmN` in its prologue - an encoding the
    decoder didn't recognize until it broke hooking `std.sys_time` on
    Windows (System V/Linux never needs this spill, since all XMM registers
    are caller-saved there, which is why the bug was Windows-only)."""
    pad = b"\x90" * 32  # NOP padding so the decoder never reads past our buffer

    def decode(prologue: bytes, min_len: int | None = None) -> int:
        return hlmod.native_hook_test_prologue(prologue + pad, len(prologue) if min_len is None else min_len)

    assert decode(b"\xf3\x0f\x1e\xfa") == 4, "endbr64"
    assert decode(b"\x55") == 1, "push rbp"
    assert decode(b"\x48\x83\xec\x38") == 4, "sub rsp, 0x38"
    assert decode(b"\x48\xb8" + b"\x00" * 8) == 10, "mov rax, imm64"
    assert decode(b"\x0f\xb6\x01") == 3, "movzx eax, byte [rcx]"

    movaps_xmm6 = b"\x0f\x29\x74\x24\x20"  # movaps [rsp+0x20], xmm6
    assert decode(movaps_xmm6) == 5, "movaps [rsp+N], xmm6"
    real_bug_prologue = b"\x48\x83\xec\x38" + movaps_xmm6 + b"\x0f\x29\x7c\x24\x30"
    assert len(real_bug_prologue) == 14, "sanity: matches HLMOD_JUMP_SIZE"
    assert decode(real_bug_prologue) == 14, "sub rsp + two xmm spills, exact HLMOD_JUMP_SIZE"

    # Regression: a `call rel32` always returns to the very next byte, so
    # it's safe to relocate (fix up its displacement) and keep scanning past
    # it - unlike every other control-flow instruction here. Without this,
    # short leaf natives that call straight out (e.g. Clang's compact
    # `hl_sys_time`: sub rsp,0x18; lea rdi,[rsp+8]; xor esi,esi; call
    # gettimeofday) have no 14-byte call-free run and can never be hooked.
    clang_sys_time_prologue = b"\x48\x83\xec\x18\x48\x8d\x7c\x24\x08\x31\xf6\xe8\x00\x00\x00\x00"
    assert decode(clang_sys_time_prologue) == len(clang_sys_time_prologue), "sub rsp + lea + xor + relocatable call"

    # Unrecognized or control-flow instructions must still be refused, not guessed at.
    assert decode(b"\xd8\x00", min_len=1) == -1, "unrecognized x87 opcode"
    assert decode(b"\xc3", min_len=4) == -1, "ret reached before min_len"
    assert decode(b"\xe9\x00\x00\x00\x00", min_len=5) == -1, "unconditional jmp rel32 is never relocated"

    # Regression: MinGW-GCC's `hl_sys_time` prologue pins two more gaps at
    # once. `pxor xmm6,xmm6` (0F EF, zeroing an accumulator) and
    # `cvtsi2sdq disp32(%rip),%xmm6` (0F 2A, loading a float constant)
    # weren't recognized; the latter also has a RIP-relative memory operand
    # - relative to wherever it's copied to - that must be relocated the
    # same way a `call rel32`'s target is, or the resumed native would read
    # garbage instead of its constant.
    mingw_sys_time_prologue = (
        b"\x48\x83\xec\x48"          # sub rsp, 0x48
        b"\x0f\x29\x74\x24\x30"      # movaps [rsp+0x30], xmm6
        b"\x66\x0f\xef\xf6"          # pxor xmm6, xmm6
        b"\xf2\x48\x0f\x2a\x35\x30\x00\x00\x00"  # cvtsi2sdq 0x30(%rip), xmm6
    )
    assert decode(mingw_sys_time_prologue) == len(mingw_sys_time_prologue), "MinGW hl_sys_time prologue with RIP-relative float constant"

    # Regression: 0x69/0x6B/0x80/0x81/0x83/0xC6/0xC7 pair a ModRM memory
    # operand with a trailing immediate; a RIP-relative form of these was
    # refused outright rather than risk mislocating the relocation fixup.
    # `modrm_len` only measures the ModRM+SIB+disp portion (never the
    # immediate after it), so the same "last 4 bytes of that portion"
    # position used everywhere else applies here too - `add dword
    # [rip+disp32], imm8` correctly decodes as ModRM+disp32+imm8 (7 bytes).
    rip_relative_add_imm8 = b"\x83\x05\x10\x00\x00\x00\x2a"  # add dword [rip+0x10], 0x2a
    assert decode(rip_relative_add_imm8) == len(rip_relative_add_imm8), "RIP-relative group-1 op with imm8 must relocate, not refuse"


    print("NATIVE_HOOK_DECODER_OK", flush=True)


_check_prologue_decoder()

# --- Prefix replacing positional arguments ---------------------------------

@prefix_hook(Calculator.add, priority=10)
def scale_second_arg(a: int, b: int):
    return (a, b * 10)


# --- Postfix replacing the result -------------------------------------------

@postfix_hook(Calculator.multiply, priority=10)
def add_one(result: int, a: int, b: int):
    return result + 1


# --- Combined prefix+postfix patch class (Harmony-style patch unit) --------

@patch(Calculator.accumulate, priority=10)
class AccumulateGuard:
    @staticmethod
    def prefix(self: Calculator, delta: int):
        if delta < 0:
            return False
        return None

    @staticmethod
    def postfix(result, self: Calculator, delta: int):
        if result is None:
            return self.total
        return min(result, 100)


# --- Interleaving of prefix/hook/postfix on one shared chain ---------------

@prefix_hook(Calculator.chained, priority=10)
def chained_prefix(self: Calculator, value: int):
    trace.append("prefix")


@hook(Calculator.chained, priority=5)
def chained_hook(context: HookContext[[Calculator, int], int], self: Calculator, value: int) -> int:
    trace.append("hook-before")
    result = context.call_next(self, value)
    trace.append("hook-after")
    return result


@postfix_hook(Calculator.chained, priority=0)
def chained_postfix(result: int, self: Calculator, value: int):
    trace.append("postfix")
    return result * 2


@hook("$HarmonyFixture.verify")
def verify(context: HookContext[[], None]) -> None:
    assert Calculator.add(2, 3) == 32, "prefix did not replace positional arguments"
    assert Calculator.multiply(2, 3) == 7, "postfix did not replace the result"

    calc = Calculator(10)
    assert calc.accumulate(-5) == 10, "prefix skip must leave total unchanged"
    assert calc.accumulate(50) == 60, "normal path must still run"
    assert calc.accumulate(9000) == 100, "postfix clamp did not run after a real call"

    assert Calculator.chained(calc, 21) == 42
    assert trace == ["prefix", "hook-before", "postfix", "hook-after"], trace

    # --- safe / optional hooks: a mod's bug must not reach the game. ---
    import logging

    class _Capture(logging.Handler):
        def __init__(self):
            super().__init__()
            self.records = []

        def emit(self, record):
            self.records.append(record)

    capture = _Capture()
    logging.getLogger("modcore.hooks").addHandler(capture)

    # Raises before call_next: the original still runs.
    before = register_hook(Calculator.negate, lambda context, a: 1 / 0, safe=True)
    assert Calculator.negate(7) == -7, "safe hook must fall back to the original call"
    assert len(capture.records) == 1 and isinstance(capture.records[0].exc_info[1], ZeroDivisionError)
    before.close()

    # Raises after call_next: the result it already obtained is kept.
    def broken_after(context, a):
        context.call_next(a)
        raise ValueError("bug after call_next")

    after = register_hook(Calculator.negate, broken_after, safe=True)
    assert Calculator.negate(7) == -7
    assert len(capture.records) == 2
    after.close()

    # An exception from the rest of the chain is not the safe hook's to swallow.
    def downstream(context, a):
        raise KeyError("downstream failure")

    outer = register_hook(Calculator.negate, lambda context, a: context.call_next(a), safe=True, priority=5)
    inner = register_hook(Calculator.negate, downstream, safe=False)
    try:
        Calculator.negate(1)
    except Exception as error:
        assert "downstream failure" in str(error), error
    else:
        raise AssertionError("downstream exception must propagate through a safe hook")
    assert len(capture.records) == 2, "a propagated downstream error is not a safe-hook failure"
    outer.close()
    inner.close()

    # Hooks are safe by default; `safe=False` and HLMOD_STRICT_HOOKS opt out.
    default = register_hook(Calculator.negate, lambda context, a: 1 / 0)
    assert Calculator.negate(4) == -4, "hooks must be safe by default"
    default.close()
    explicit = register_hook(Calculator.negate, lambda context, a: 1 / 0, safe=False)
    try:
        Calculator.negate(4)
    except (ZeroDivisionError, RuntimeError):
        pass
    else:
        raise AssertionError("safe=False must let the error propagate")
    explicit.close()
    import os
    os.environ["HLMOD_STRICT_HOOKS"] = "1"
    try:
        strict = register_hook(Calculator.negate, lambda context, a: 1 / 0)
    finally:
        del os.environ["HLMOD_STRICT_HOOKS"]
    try:
        Calculator.negate(4)
    except (ZeroDivisionError, RuntimeError):
        pass
    else:
        raise AssertionError("HLMOD_STRICT_HOOKS must make hooks unsafe by default")
    strict.close()

    # Optional named targets that do not exist are skipped, not fatal.
    skipped = register_hook("$Nope.doesNotExist", lambda context: None, optional=True)
    skipped.close()
    try:
        register_hook("$Nope.doesNotExist", lambda context: None)
    except (NameError, LookupError):
        pass
    else:
        raise AssertionError("a missing required hook target must still raise")
    # By-reference parameters are hookable: the hook gets a proxy over the caller's variable.
    seen: list = []

    def reference_hook(context, r):
        seen.append(r)
        assert r.value == 4, r.value
        r.value = 10
        return context.call_next(r)

    registration = register_hook(Calculator.bump, reference_hook)
    assert Calculator.bumped(4) == 11, "hook write must be visible to the callee and the caller"
    registration.close()
    try:
        seen[0].value
    except RuntimeError as error:
        assert "no longer valid" in str(error), error
    else:
        raise AssertionError("a stack reference must be invalid after the call")
    register_hook(Calculator.bump, lambda context, r: context.call_next(r), optional=True).close()
    register_hook(Calculator.bump, lambda context, r: context.call_next(r), allow_refs=True).close()
    assert Calculator.bumped(4) == 5, "a skipped optional hook must leave the function alone"
    logging.getLogger("modcore.hooks").removeHandler(capture)

    # --- Native hooking: hook a real @:hlNative function by (lib, name). ---
    findex = hlmod.native_findex("std", "sys_time")
    calls: list[str] = []

    @hook(findex, priority=10)
    def outer(context: HookContext[[], float]) -> float:
        calls.append("outer-before")
        result = context.call_next()
        calls.append("outer-after")
        return result

    def inner(context: HookContext[[], float]) -> float:
        calls.append("inner")
        return 12345.5

    inner_registration = register_hook(findex, inner, priority=0)

    direct = hlmod.call(findex, ())
    assert direct == 12345.5, direct
    assert calls == ["outer-before", "inner", "outer-after"], calls

    wrapper_findex = hlmod.findex_for_name("$HarmonyFixture.nativeTime")
    from_haxe = hlmod.call(wrapper_findex, ())
    assert from_haxe == 12345.5, "hook must also intercept calls reached from compiled Haxe code"

    inner_registration.close()
    calls.clear()
    real_time = hlmod.call(findex, ())
    assert calls == ["outer-before", "outer-after"], calls
    assert real_time != 12345.5 and real_time > 1e9, real_time

    wide_hook_checks()
    print("HARMONY_FIXTURE_OK", flush=True)


def wide_hook_checks():
    """Hooks on functions with more than nine arguments see every argument and can forward them."""
    from stubs import Calculator as Calc

    for count in (12, 24):
        seen = []

        def wide_hook(context, *args, count=count):
            seen.append(args)
            assert len(args) == count
            # The compiled Haxe caller (checkWide) and Python callers both go through here.
            return "<" + context.call_next(101, *args[1:]) + ">"

        registration = register_hook(f"$Calculator.wide{count}", wide_hook)
        values = []
        for i in range(count):
            kind = i % 12
            if kind == 0: values.append(i * 3 + 1)
            elif kind in (1, 7): values.append(i + 0.5)
            elif kind in (2, 9): values.append(i % 2 == 0)
            elif kind in (3, 10): values.append(f"s{i}")
            elif kind == 4 or kind == 11: values.append((1 << 32) + i)
            elif kind == 5: values.append(Calc(i))
            elif kind == 6: values.append(None if i % 4 == 2 else i)
            else: values.append(i * 3 + 1)
        result = hlmod.call(hlmod.findex_for_name(f"$Calculator.wide{count}"), tuple(values))
        text = ["null" if v is None else (str(v).lower() if isinstance(v, bool) else str(v.total) if isinstance(v, Calc) else str(v)) for v in values]
        text[0] = "101"
        assert result == "<" + "|".join(text) + ">", result
        assert len(seen) == 1 and seen[0][0] == 1 and seen[0][3] == "s3", seen
        # Stay registered: HarmonyFixture.main calls both again from compiled Haxe (checkWide).
        WIDE_REGISTRATIONS.append(registration)


WIDE_REGISTRATIONS: list = []
