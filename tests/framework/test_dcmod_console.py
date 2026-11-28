"""dcmod.console's pure logic: tolerant tokenizer, typed argument specs, usage
lines and completion candidates (`mods/dcmod/_console_args.py`, loaded by path:
the rest of dcmod needs the native `hlmod` module)."""

import enum
import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Literal, Optional

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("dcmod_console_args_test", ROOT / "mods/dcmod/_console_args.py")
args = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = args
_spec.loader.exec_module(args)

ArgError, Spec, tokenize = args.ArgError, args.Spec, args.tokenize


class Mode(enum.Enum):
    FAST = 1
    SLOW_DOWN = 2


def texts(line):
    return [t.text for t in tokenize(line).items]


def run(function, line, name="cmd"):
    spec = Spec.from_function(name, function)
    return spec.parse(tokenize(line).items)


class TokenizerTests(unittest.TestCase):
    def test_words_and_quotes(self):
        self.assertEqual(texts('a  "b c" \'d e\' f'), ["a", "b c", "d e", "f"])

    def test_apostrophe_inside_words(self):
        self.assertEqual(texts("say don't stop"), ["say", "don't", "stop"])
        self.assertEqual(texts("'don't stop' x"), ["don't stop", "x"])

    def test_escapes(self):
        self.assertEqual(texts(r"a\ b c\\d"), ["a b", "c\\d"])
        self.assertEqual(texts(r'"say \"hi\"" x'), ['say "hi"', "x"])
        self.assertEqual(texts("trailing\\"), ["trailing\\"])

    def test_unbalanced_quote_takes_the_rest(self):
        tokens = tokenize('say "hello world and more')
        self.assertEqual([t.text for t in tokens.items], ["say", "hello world and more"])
        self.assertEqual(tokens.unbalanced, '"')
        self.assertIsNone(tokenize("say hi").unbalanced)

    def test_empty_quotes_make_an_empty_token(self):
        self.assertEqual(texts('a "" b'), ["a", "", "b"])

    def test_option_value_after_equals_may_be_quoted(self):
        self.assertEqual(texts('--name="a b" x'), ["--name=a b", "x"])


class ParseTests(unittest.TestCase):
    def test_types_and_defaults(self):
        def give(item: str, count: int = 1, *, loud: bool = False): ...

        self.assertEqual(run(give, "Sword"), (["Sword"], {}))
        self.assertEqual(run(give, "Sword 3 --loud"), (["Sword", 3], {"loud": True}))
        self.assertEqual(run(give, "--loud Sword 0x10"), (["Sword", 16], {"loud": True}))
        self.assertEqual(run(give, "Sword --no-loud"), (["Sword"], {"loud": False}))

    def test_usage_line(self):
        def give(item: str, count: int = 1, *, loud: bool = False): ...

        self.assertEqual(Spec.from_function("give", give).usage(), "/give <item:str> [count:int=1] [--loud]")

    def test_wrong_counts_raise_arg_error_with_reason(self):
        def f(a: int, b: int = 2): ...

        with self.assertRaisesRegex(ArgError, "missing <a>"):
            run(f, "")
        with self.assertRaisesRegex(ArgError, "too many arguments"):
            run(f, "1 2 3")

    def test_conversion_errors_name_the_parameter(self):
        def f(count: int): ...

        with self.assertRaisesRegex(ArgError, "count: 'abc' is not an integer"):
            run(f, "abc")

    def test_positional_bool_usage_is_not_a_flag(self):
        def f(item: str, loud: bool = False): ...
        usage = Spec.from_function("f", f).usage()
        self.assertIn("[loud:true|false=False]", usage)
        self.assertNotIn("--loud", usage)

    def test_bool_words(self):
        def f(a: bool, b: bool, c: bool, d: bool): ...

        self.assertEqual(run(f, "yes off ON 0")[0], [True, False, True, False])
        with self.assertRaises(ArgError):
            run(f, "maybe 1 1 1")

    def test_float(self):
        def f(x: float): ...

        self.assertEqual(run(f, "2.5")[0], [2.5])

    def test_enum_and_literal(self):
        def f(mode: Mode, kind: Literal["a", "b"], level: Literal[1, 2]): ...

        self.assertEqual(run(f, "slow-down B 2")[0], [Mode.SLOW_DOWN, "b", 2])
        self.assertEqual(run(f, "2 a 1")[0][0], Mode.SLOW_DOWN)
        with self.assertRaisesRegex(ArgError, "FAST, SLOW_DOWN"):
            run(f, "x a 1")
        self.assertEqual(Spec.from_function("f", f).usage(), "/f <mode:FAST|SLOW_DOWN> <kind:a|b> <level:1|2>")

    def test_optional(self):
        def f(a: Optional[int] = None, b: "int | None" = 3): ...

        self.assertEqual(run(f, "none 7")[0], [None, 7])
        self.assertEqual(run(f, "")[0], [])

    def test_variadic(self):
        def f(first: str, *rest: int): ...

        self.assertEqual(run(f, "a 1 2 3")[0], ["a", 1, 2, 3])
        self.assertEqual(Spec.from_function("f", f).usage(), "/f <first:str> [rest:int...]")

    def test_valued_keyword_only_options(self):
        def f(*, speed: float = 1.5, name: str): ...

        self.assertEqual(run(f, "--name x --speed 2")[1], {"name": "x", "speed": 2.0})
        self.assertEqual(run(f, "--name=x")[1], {"name": "x"})
        with self.assertRaisesRegex(ArgError, "missing --name"):
            run(f, "--speed 2")
        with self.assertRaisesRegex(ArgError, "--speed needs a value"):
            run(f, "--name x --speed")
        self.assertEqual(Spec.from_function("f", f).usage(), "/f [--speed <float=1.5>] --name <str>")

    def test_unknown_option_and_terminator(self):
        def f(*words: str, loud: bool = False): ...

        with self.assertRaisesRegex(ArgError, "unknown option --bogus"):
            run(f, "--bogus")
        self.assertEqual(run(f, "-- --bogus"), (["--bogus"], {}))
        self.assertEqual(run(f, '"--bogus"'), (["--bogus"], {}))

    def test_unannotated_infers_from_default(self):
        def f(count=3, name="x"): ...

        self.assertEqual(run(f, "5 y")[0], [5, "y"])

    def test_unsupported_annotation_fails_at_registration(self):
        def f(x: dict): ...

        with self.assertRaisesRegex(TypeError, "unsupported console argument type"):
            Spec.from_function("f", f)

    def test_var_keyword_rejected(self):
        def f(**kw): ...

        with self.assertRaisesRegex(TypeError, "not supported"):
            Spec.from_function("f", f)


class CompletionTests(unittest.TestCase):
    def test_choices_per_position(self):
        def f(mode: Mode, flag: bool, *, quality: Literal["lo", "hi"] = "lo", loud: bool = False): ...

        spec = Spec.from_function("f", f)
        self.assertEqual(spec.candidates([], ""), ["FAST", "SLOW_DOWN"])
        self.assertEqual(spec.candidates(tokenize("x").items, ""), ["true", "false"])
        self.assertEqual(spec.candidates(tokenize("x y").items, "--"),
                         ["--quality", "--loud", "--no-loud"])
        self.assertEqual(spec.candidates(tokenize("--quality").items, ""), ["lo", "hi"])
        self.assertEqual(spec.candidates(tokenize("x y").items, ""), [])

    def test_common_prefix(self):
        self.assertEqual(args.common_prefix(["cells", "cell", "celery"]), "cel")
        self.assertEqual(args.common_prefix([]), "")


if __name__ == "__main__":
    unittest.main()
