import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from exception_traps import main, scan_file, scan_text  # noqa: E402


def codes(source, filename="<stdin>"):
    return [f.code for f in scan_text(source, filename=filename)]


def run_cli(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if stdin_text is None:
            rc = main(argv)
        else:
            with mock.patch.object(sys, "stdin",
                                   io.StringIO(stdin_text)):
                rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class SyntaxErrorRule(unittest.TestCase):
    def test_unparseable(self):
        self.assertIn("syntax-error", codes("def broken(:\n"))

    def test_parseable_clean(self):
        self.assertEqual([], codes("x = 1\n"))

    def test_syntax_error_is_error(self):
        findings = scan_text("def broken(:\n")
        self.assertEqual("error", findings[0].severity)


class BareExcept(unittest.TestCase):
    def test_bare(self):
        src = "try:\n    f()\nexcept:\n    g()\n"
        self.assertIn("bare-except", codes(src))

    def test_named_ok(self):
        src = "try:\n    f()\nexcept ValueError:\n    g()\n"
        self.assertNotIn("bare-except", codes(src))

    def test_bare_with_reraise_still_flagged(self):
        src = "try:\n    f()\nexcept:\n    cleanup()\n    raise\n"
        self.assertIn("bare-except", codes(src))


class BroadExcept(unittest.TestCase):
    def test_exception(self):
        src = ("try:\n    f()\nexcept Exception:\n"
               "    logger.exception('x')\n    return None\n")
        self.assertIn("broad-except", codes(src))

    def test_exception_tuple(self):
        src = ("try:\n    f()\nexcept (ValueError, Exception):\n"
               "    g()\n")
        self.assertIn("broad-except", codes(src))

    def test_exception_with_reraise_ok(self):
        src = ("try:\n    f()\nexcept Exception:\n"
               "    cleanup()\n    raise\n")
        self.assertNotIn("broad-except", codes(src))

    def test_specific_ok(self):
        src = "try:\n    f()\nexcept ValueError:\n    g()\n"
        self.assertNotIn("broad-except", codes(src))


class CatchesBaseException(unittest.TestCase):
    def test_base_exception(self):
        src = "try:\n    f()\nexcept BaseException:\n    g()\n"
        self.assertIn("catches-base-exception", codes(src))

    def test_keyboard_interrupt(self):
        src = ("try:\n    f()\nexcept KeyboardInterrupt:\n"
               "    g()\n")
        self.assertIn("catches-base-exception", codes(src))

    def test_system_exit_tuple(self):
        src = ("try:\n    f()\n"
               "except (ValueError, SystemExit):\n    g()\n")
        self.assertIn("catches-base-exception", codes(src))

    def test_base_with_reraise_ok(self):
        src = ("try:\n    f()\nexcept BaseException:\n"
               "    cleanup()\n    raise\n")
        self.assertNotIn("catches-base-exception", codes(src))

    def test_exception_is_not_base(self):
        src = "try:\n    f()\nexcept Exception:\n    g()\n"
        self.assertNotIn("catches-base-exception", codes(src))


class SilentExceptPass(unittest.TestCase):
    def test_pass(self):
        src = "try:\n    f()\nexcept ValueError:\n    pass\n"
        self.assertIn("silent-except-pass", codes(src))

    def test_ellipsis(self):
        src = "try:\n    f()\nexcept ValueError:\n    ...\n"
        self.assertIn("silent-except-pass", codes(src))

    def test_docstring_only(self):
        src = ('try:\n    f()\nexcept ValueError:\n'
               '    "ignore"\n    pass\n')
        self.assertIn("silent-except-pass", codes(src))

    def test_handled_ok(self):
        src = ("try:\n    f()\nexcept ValueError:\n"
               "    value = default\n")
        self.assertNotIn("silent-except-pass", codes(src))

    def test_optional_import_ok(self):
        src = ("try:\n    import ujson\n"
               "except ImportError:\n    pass\n")
        self.assertNotIn("silent-except-pass", codes(src))

    def test_optional_import_from_ok(self):
        src = ("try:\n    from x import y\n"
               "except ModuleNotFoundError:\n    pass\n")
        self.assertNotIn("silent-except-pass", codes(src))

    def test_import_error_around_call_flagged(self):
        src = ("try:\n    load_plugin()\n"
               "except ImportError:\n    pass\n")
        self.assertIn("silent-except-pass", codes(src))


class SilentExceptReturn(unittest.TestCase):
    def test_return_none(self):
        src = ("def f():\n    try:\n        g()\n"
               "    except ValueError:\n        return None\n")
        self.assertIn("silent-except-return", codes(src))

    def test_return_empty_dict(self):
        src = ("def f():\n    try:\n        g()\n"
               "    except ValueError:\n        return {}\n")
        self.assertIn("silent-except-return", codes(src))

    def test_bare_return(self):
        src = ("def f():\n    try:\n        g()\n"
               "    except ValueError:\n        return\n")
        self.assertIn("silent-except-return", codes(src))

    def test_return_computed_ok(self):
        src = ("def f():\n    try:\n        g()\n"
               "    except ValueError:\n"
               "        return fallback()\n")
        self.assertNotIn("silent-except-return", codes(src))

    def test_log_then_return_ok(self):
        src = ("def f():\n    try:\n        g()\n"
               "    except ValueError:\n"
               "        logger.exception('x')\n"
               "        return None\n")
        self.assertNotIn("silent-except-return", codes(src))


class SilentExceptLoopControl(unittest.TestCase):
    def test_continue(self):
        src = ("for x in xs:\n    try:\n        f(x)\n"
               "    except ValueError:\n        continue\n")
        self.assertIn("silent-except-loop-control", codes(src))

    def test_break(self):
        src = ("while True:\n    try:\n        f()\n"
               "    except ValueError:\n        break\n")
        self.assertIn("silent-except-loop-control", codes(src))

    def test_log_then_continue_ok(self):
        src = ("for x in xs:\n    try:\n        f(x)\n"
               "    except ValueError:\n"
               "        logger.exception('x')\n"
               "        continue\n")
        self.assertNotIn("silent-except-loop-control",
                         codes(src))


class ExceptOnlyPrint(unittest.TestCase):
    def test_print_only(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    print('failed')\n")
        self.assertIn("except-only-print", codes(src))

    def test_print_and_reraise_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    print('failed')\n    raise\n")
        self.assertNotIn("except-only-print", codes(src))

    def test_logger_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n"
               "    value = None\n")
        self.assertNotIn("except-only-print", codes(src))


class LogWithoutExcInfo(unittest.TestCase):
    def test_logger_error(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.error('failed')\n    g()\n")
        self.assertIn("log-without-exc-info", codes(src))

    def test_logging_warning(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logging.warning('failed')\n    g()\n")
        self.assertIn("log-without-exc-info", codes(src))

    def test_self_logger(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    self.logger.error('failed')\n    g()\n")
        self.assertIn("log-without-exc-info", codes(src))

    def test_exc_info_true_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.error('failed', exc_info=True)\n"
               "    g()\n")
        self.assertNotIn("log-without-exc-info", codes(src))

    def test_logger_exception_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n    g()\n")
        self.assertNotIn("log-without-exc-info", codes(src))

    def test_outside_handler_ok(self):
        src = "logger.error('failed')\n"
        self.assertNotIn("log-without-exc-info", codes(src))

    def test_unknown_receiver_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    metrics.error('failed')\n    g()\n")
        self.assertNotIn("log-without-exc-info", codes(src))


class LoggingExceptionOutsideExcept(unittest.TestCase):
    def test_outside(self):
        src = "logger.exception('failed')\n"
        self.assertIn("logging-exception-outside-except",
                      codes(src))

    def test_inside_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n    g()\n")
        self.assertNotIn("logging-exception-outside-except",
                         codes(src))

    def test_nested_function_inside_handler_flagged(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    def later():\n"
               "        logger.exception('failed')\n"
               "    later()\n")
        self.assertIn("logging-exception-outside-except",
                      codes(src))


class LogAndReraise(unittest.TestCase):
    def test_log_and_raise(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n    raise\n")
        self.assertIn("log-and-reraise", codes(src))

    def test_log_without_raise_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n    g()\n")
        self.assertNotIn("log-and-reraise", codes(src))

    def test_raise_without_log_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    cleanup()\n    raise\n")
        self.assertNotIn("log-and-reraise", codes(src))


class LogAndSwallow(unittest.TestCase):
    def test_exception_only(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n")
        self.assertIn("log-and-swallow", codes(src))

    def test_exc_info_only(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.error('x', exc_info=True)\n")
        self.assertIn("log-and-swallow", codes(src))

    def test_log_then_fallback_ok(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.exception('failed')\n"
               "    value = default\n")
        self.assertNotIn("log-and-swallow", codes(src))

    def test_plain_error_not_double_flagged(self):
        src = ("try:\n    f()\nexcept OSError:\n"
               "    logger.error('failed')\n")
        self.assertNotIn("log-and-swallow", codes(src))
        self.assertIn("log-without-exc-info", codes(src))


class ReraiseVariable(unittest.TestCase):
    def test_raise_e(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise e\n")
        self.assertIn("reraise-variable", codes(src))

    def test_bare_raise_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise\n")
        self.assertNotIn("reraise-variable", codes(src))

    def test_raise_other_name_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise saved_error\n")
        self.assertNotIn("reraise-variable", codes(src))


class RaiseNewWithoutFrom(unittest.TestCase):
    def test_new_without_from(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise MyError('bad')\n")
        self.assertIn("raise-new-without-from", codes(src))

    def test_with_from_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise MyError('bad') from e\n")
        self.assertNotIn("raise-new-without-from", codes(src))

    def test_outside_handler_ok(self):
        src = "raise MyError('bad')\n"
        self.assertNotIn("raise-new-without-from", codes(src))

    def test_from_none_not_this_rule(self):
        src = ("try:\n    f()\nexcept ValueError:\n"
               "    raise MyError('bad') from None\n")
        self.assertNotIn("raise-new-without-from", codes(src))
        self.assertIn("raise-from-none", codes(src))


class RaiseFromNone(unittest.TestCase):
    def test_from_none_in_handler(self):
        src = ("try:\n    f()\nexcept ValueError:\n"
               "    raise MyError('bad') from None\n")
        self.assertIn("raise-from-none", codes(src))

    def test_from_none_outside_ok(self):
        src = "raise MyError('bad') from None\n"
        self.assertNotIn("raise-from-none", codes(src))

    def test_from_e_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise MyError('bad') from e\n")
        self.assertNotIn("raise-from-none", codes(src))


class RaiseSameTypeNewInstance(unittest.TestCase):
    def test_same_type(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise ValueError(str(e))\n")
        self.assertIn("raise-same-type-new-instance",
                      codes(src))

    def test_same_type_not_also_without_from(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise ValueError(str(e))\n")
        self.assertNotIn("raise-new-without-from", codes(src))

    def test_different_type_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise MyError(str(e)) from e\n")
        self.assertNotIn("raise-same-type-new-instance",
                         codes(src))


class FinallyControlFlow(unittest.TestCase):
    def test_return_in_finally(self):
        src = ("def f():\n    try:\n        g()\n"
               "    finally:\n        return 1\n")
        self.assertIn("return-in-finally", codes(src))

    def test_return_in_try_ok(self):
        src = ("def f():\n    try:\n        return g()\n"
               "    finally:\n        cleanup()\n")
        self.assertNotIn("return-in-finally", codes(src))

    def test_return_in_nested_function_in_finally_ok(self):
        src = ("def f():\n    try:\n        g()\n"
               "    finally:\n"
               "        def helper():\n"
               "            return 1\n"
               "        helper()\n")
        self.assertNotIn("return-in-finally", codes(src))

    def test_break_in_finally(self):
        src = ("while True:\n    try:\n        f()\n"
               "    finally:\n        break\n")
        self.assertIn("loop-control-in-finally", codes(src))

    def test_continue_in_finally(self):
        src = ("for x in xs:\n    try:\n        f(x)\n"
               "    finally:\n        continue\n")
        self.assertIn("loop-control-in-finally", codes(src))

    def test_break_in_try_ok(self):
        src = ("while True:\n    try:\n        break\n"
               "    finally:\n        cleanup()\n")
        self.assertNotIn("loop-control-in-finally", codes(src))

    def test_raise_in_finally(self):
        src = ("try:\n    f()\nfinally:\n"
               "    raise RuntimeError('x')\n")
        self.assertIn("raise-in-finally", codes(src))

    def test_raise_in_except_ok(self):
        src = ("try:\n    f()\nexcept ValueError:\n"
               "    raise MyError('x') from None\n"
               "finally:\n    cleanup()\n")
        self.assertNotIn("raise-in-finally", codes(src))

    def test_raise_in_handler_inside_finally_ok(self):
        src = ("try:\n    f()\nfinally:\n"
               "    try:\n        cleanup()\n"
               "    except OSError:\n"
               "        raise MyError('x') from None\n")
        self.assertNotIn("raise-in-finally", codes(src))


class AssertForValidation(unittest.TestCase):
    def test_assert(self):
        self.assertIn("assert-for-validation",
                      codes("assert amount > 0\n"))

    def test_assert_with_message(self):
        self.assertIn("assert-for-validation",
                      codes("assert user, 'no user'\n"))

    def test_assert_in_test_function_ok(self):
        src = "def test_amount():\n    assert amount > 0\n"
        self.assertNotIn("assert-for-validation", codes(src))

    def test_assert_in_test_file_ok(self):
        self.assertNotIn(
            "assert-for-validation",
            codes("assert amount > 0\n",
                  filename="test_amounts.py"))

    def test_raise_instead_ok(self):
        src = ("if amount <= 0:\n"
               "    raise ValueError('amount')\n")
        self.assertNotIn("assert-for-validation", codes(src))


class TryBlockTooBroad(unittest.TestCase):
    def test_eight_statements(self):
        body = "".join("    step%d()\n" % i for i in range(8))
        src = ("try:\n" + body +
               "except RuntimeError:\n    g()\n")
        self.assertIn("try-block-too-broad", codes(src))

    def test_one_statement_ok(self):
        src = ("try:\n    f()\nexcept RuntimeError:\n"
               "    g()\n")
        self.assertNotIn("try-block-too-broad", codes(src))

    def test_seven_statements_ok(self):
        body = "".join("    step%d()\n" % i for i in range(7))
        src = ("try:\n" + body +
               "except RuntimeError:\n    g()\n")
        self.assertNotIn("try-block-too-broad", codes(src))


class UnreachableExcept(unittest.TestCase):
    def test_exception_before_value_error(self):
        src = ("try:\n    f()\nexcept Exception:\n    g()\n"
               "except ValueError:\n    h()\n")
        self.assertIn("unreachable-except", codes(src))

    def test_oserror_before_file_not_found(self):
        src = ("try:\n    f()\nexcept OSError:\n    g()\n"
               "except FileNotFoundError:\n    h()\n")
        self.assertIn("unreachable-except", codes(src))

    def test_lookup_before_key_error(self):
        src = ("try:\n    f()\nexcept LookupError:\n    g()\n"
               "except KeyError:\n    h()\n")
        self.assertIn("unreachable-except", codes(src))

    def test_narrow_first_ok(self):
        src = ("try:\n    f()\n"
               "except FileNotFoundError:\n    h()\n"
               "except OSError:\n    g()\n")
        self.assertNotIn("unreachable-except", codes(src))

    def test_siblings_ok(self):
        src = ("try:\n    f()\nexcept ValueError:\n    g()\n"
               "except TypeError:\n    h()\n")
        self.assertNotIn("unreachable-except", codes(src))

    def test_user_subclass_unreachable(self):
        src = ("class MyError(ValueError):\n    pass\n"
               "try:\n    f()\nexcept ValueError:\n    g()\n"
               "except MyError:\n    h()\n")
        self.assertIn("unreachable-except", codes(src))

    def test_tuple_broad_first(self):
        src = ("try:\n    f()\n"
               "except (OSError, ValueError):\n    g()\n"
               "except PermissionError:\n    h()\n")
        self.assertIn("unreachable-except", codes(src))


class DuplicateExcept(unittest.TestCase):
    def test_duplicate(self):
        src = ("try:\n    f()\nexcept ValueError:\n    g()\n"
               "except ValueError:\n    h()\n")
        self.assertIn("duplicate-except", codes(src))

    def test_duplicate_in_tuple(self):
        src = ("try:\n    f()\n"
               "except (ValueError, ValueError):\n    g()\n")
        self.assertIn("duplicate-except", codes(src))

    def test_distinct_ok(self):
        src = ("try:\n    f()\nexcept ValueError:\n    g()\n"
               "except TypeError:\n    h()\n")
        self.assertNotIn("duplicate-except", codes(src))

    def test_duplicate_not_also_unreachable(self):
        src = ("try:\n    f()\nexcept ValueError:\n    g()\n"
               "except ValueError:\n    h()\n")
        self.assertNotIn("unreachable-except", codes(src))


class ExceptionClassRules(unittest.TestCase):
    def test_error_without_base(self):
        src = "class PaymentError:\n    pass\n"
        self.assertIn("exception-class-without-exception-base",
                      codes(src))

    def test_error_with_object_base(self):
        src = "class PaymentError(object):\n    pass\n"
        self.assertIn("exception-class-without-exception-base",
                      codes(src))

    def test_exception_suffix_without_base(self):
        src = "class PaymentException:\n    pass\n"
        self.assertIn("exception-class-without-exception-base",
                      codes(src))

    def test_error_with_exception_base_ok(self):
        src = "class PaymentError(Exception):\n    pass\n"
        self.assertNotIn(
            "exception-class-without-exception-base",
            codes(src))

    def test_error_with_value_error_base_ok(self):
        src = "class PaymentError(ValueError):\n    pass\n"
        self.assertNotIn(
            "exception-class-without-exception-base",
            codes(src))

    def test_plain_class_ok(self):
        src = "class Payment:\n    pass\n"
        self.assertNotIn(
            "exception-class-without-exception-base",
            codes(src))

    def test_init_without_super(self):
        src = ("class PaymentError(Exception):\n"
               "    def __init__(self, code):\n"
               "        self.code = code\n")
        self.assertIn("exception-init-without-super",
                      codes(src))

    def test_init_with_super_ok(self):
        src = ("class PaymentError(Exception):\n"
               "    def __init__(self, code):\n"
               "        super().__init__(code)\n"
               "        self.code = code\n")
        self.assertNotIn("exception-init-without-super",
                         codes(src))

    def test_no_init_ok(self):
        src = "class PaymentError(Exception):\n    pass\n"
        self.assertNotIn("exception-init-without-super",
                         codes(src))

    def test_plain_class_init_ok(self):
        src = ("class Payment:\n"
               "    def __init__(self, code):\n"
               "        self.code = code\n")
        self.assertNotIn("exception-init-without-super",
                         codes(src))


class RaiseNonException(unittest.TestCase):
    def test_raise_string(self):
        self.assertIn("raise-non-exception",
                      codes("raise 'failed'\n"))

    def test_raise_fstring(self):
        self.assertIn("raise-non-exception",
                      codes("raise f'failed {x}'\n"))

    def test_raise_number(self):
        self.assertIn("raise-non-exception", codes("raise 42\n"))

    def test_raise_none(self):
        self.assertIn("raise-non-exception",
                      codes("raise None\n"))

    def test_raise_list(self):
        self.assertIn("raise-non-exception",
                      codes("raise ['failed']\n"))

    def test_raise_exception_ok(self):
        self.assertNotIn("raise-non-exception",
                         codes("raise ValueError('x')\n"))

    def test_raise_class_ok(self):
        self.assertNotIn("raise-non-exception",
                         codes("raise ValueError\n"))


class BareRaiseOutsideExcept(unittest.TestCase):
    def test_outside(self):
        self.assertIn("bare-raise-outside-except",
                      codes("def f():\n    raise\n"))

    def test_inside_handler_ok(self):
        src = ("try:\n    f()\nexcept ValueError:\n"
               "    raise\n")
        self.assertNotIn("bare-raise-outside-except",
                         codes(src))

    def test_in_finally_flagged(self):
        src = "try:\n    f()\nfinally:\n    raise\n"
        self.assertIn("bare-raise-outside-except", codes(src))

    def test_nested_function_in_handler_flagged(self):
        src = ("try:\n    f()\nexcept ValueError:\n"
               "    def later():\n        raise\n"
               "    later()\n")
        self.assertIn("bare-raise-outside-except", codes(src))


class StrReprRaises(unittest.TestCase):
    def test_str_raises(self):
        src = ("class Thing:\n    def __str__(self):\n"
               "        raise RuntimeError('x')\n")
        self.assertIn("str-repr-raises", codes(src))

    def test_repr_raises(self):
        src = ("class Thing:\n    def __repr__(self):\n"
               "        raise RuntimeError('x')\n")
        self.assertIn("str-repr-raises", codes(src))

    def test_str_returns_ok(self):
        src = ("class Thing:\n    def __str__(self):\n"
               "        return 'thing'\n")
        self.assertNotIn("str-repr-raises", codes(src))

    def test_other_method_raises_ok(self):
        src = ("class Thing:\n    def run(self):\n"
               "        raise RuntimeError('x')\n")
        self.assertNotIn("str-repr-raises", codes(src))


class ExitAlwaysSuppresses(unittest.TestCase):
    def test_return_true(self):
        src = ("class Quiet:\n"
               "    def __exit__(self, *args):\n"
               "        return True\n")
        self.assertIn("exit-always-suppresses", codes(src))

    def test_guarded_return_true_ok(self):
        src = ("class Quiet:\n"
               "    def __exit__(self, exc_type, exc, tb):\n"
               "        if exc_type is FileNotFoundError:\n"
               "            return True\n"
               "        return False\n")
        self.assertNotIn("exit-always-suppresses", codes(src))

    def test_return_false_ok(self):
        src = ("class Quiet:\n"
               "    def __exit__(self, *args):\n"
               "        return False\n")
        self.assertNotIn("exit-always-suppresses", codes(src))


class ExcInfoOutsideExcept(unittest.TestCase):
    def test_sys_exc_info_outside(self):
        src = "import sys\ninfo = sys.exc_info()\n"
        self.assertIn("exc-info-outside-except", codes(src))

    def test_sys_exc_info_inside_ok(self):
        src = ("import sys\ntry:\n    f()\n"
               "except ValueError:\n"
               "    info = sys.exc_info()\n    g(info)\n")
        self.assertNotIn("exc-info-outside-except", codes(src))

    def test_print_exc_outside(self):
        src = "import traceback\ntraceback.print_exc()\n"
        self.assertIn("exc-info-outside-except", codes(src))

    def test_format_exc_outside(self):
        src = "import traceback\ns = traceback.format_exc()\n"
        self.assertIn("exc-info-outside-except", codes(src))

    def test_format_exc_inside_ok(self):
        src = ("import traceback\ntry:\n    f()\n"
               "except ValueError:\n"
               "    s = traceback.format_exc()\n    g(s)\n")
        self.assertNotIn("exc-info-outside-except", codes(src))


class SuppressBroad(unittest.TestCase):
    def test_suppress_exception(self):
        src = ("from contextlib import suppress\n"
               "with suppress(Exception):\n    f()\n")
        self.assertIn("suppress-broad", codes(src))

    def test_suppress_base_exception(self):
        src = ("import contextlib\n"
               "with contextlib.suppress(BaseException):\n"
               "    f()\n")
        self.assertIn("suppress-broad", codes(src))

    def test_suppress_specific_ok(self):
        src = ("from contextlib import suppress\n"
               "with suppress(FileNotFoundError):\n"
               "    f()\n")
        self.assertNotIn("suppress-broad", codes(src))

    def test_suppress_tuple_specific_ok(self):
        src = ("from contextlib import suppress\n"
               "with suppress(ValueError, TypeError):\n"
               "    f()\n")
        self.assertNotIn("suppress-broad", codes(src))


class ExceptionVarAfterExcept(unittest.TestCase):
    def test_read_after(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    g()\nprint(e)\n")
        self.assertIn("exception-var-after-except", codes(src))

    def test_read_inside_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    print(e)\n")
        self.assertNotIn("exception-var-after-except",
                         codes(src))

    def test_copied_inside_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    saved = e\nprint(saved)\n")
        self.assertNotIn("exception-var-after-except",
                         codes(src))

    def test_rebound_after_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    g()\ne = load()\nprint(e)\n")
        self.assertNotIn("exception-var-after-except",
                         codes(src))

    def test_in_function(self):
        src = ("def run():\n    try:\n        f()\n"
               "    except ValueError as e:\n"
               "        g()\n    return e\n")
        self.assertIn("exception-var-after-except", codes(src))

    def test_other_scope_ok(self):
        src = ("def run():\n    try:\n        f()\n"
               "    except ValueError as e:\n"
               "        g()\n"
               "def other(e):\n    return e\n")
        self.assertNotIn("exception-var-after-except",
                         codes(src))


class ExceptNonExceptionType(unittest.TestCase):
    def test_except_string(self):
        src = ("try:\n    f()\nexcept 'ValueError':\n"
               "    g()\n")
        self.assertIn("except-non-exception-type", codes(src))

    def test_except_instance(self):
        src = ("try:\n    f()\nexcept ValueError('x'):\n"
               "    g()\n")
        self.assertIn("except-non-exception-type", codes(src))

    def test_except_list(self):
        src = ("try:\n    f()\nexcept [ValueError]:\n"
               "    g()\n")
        self.assertIn("except-non-exception-type", codes(src))

    def test_except_tuple_with_string(self):
        src = ("try:\n    f()\n"
               "except (ValueError, 'TypeError'):\n    g()\n")
        self.assertIn("except-non-exception-type", codes(src))

    def test_except_class_ok(self):
        src = "try:\n    f()\nexcept ValueError:\n    g()\n"
        self.assertNotIn("except-non-exception-type",
                         codes(src))

    def test_except_tuple_ok(self):
        src = ("try:\n    f()\n"
               "except (ValueError, TypeError):\n    g()\n")
        self.assertNotIn("except-non-exception-type",
                         codes(src))

    def test_except_attribute_ok(self):
        src = ("try:\n    f()\nexcept errors.ValueError:\n"
               "    g()\n")
        self.assertNotIn("except-non-exception-type",
                         codes(src))


class RaiseStopIterationInGenerator(unittest.TestCase):
    def test_in_generator(self):
        src = ("def gen():\n    yield 1\n"
               "    raise StopIteration\n")
        self.assertIn("raise-stopiteration-in-generator",
                      codes(src))

    def test_instance_in_generator(self):
        src = ("def gen():\n    yield 1\n"
               "    raise StopIteration('done')\n")
        self.assertIn("raise-stopiteration-in-generator",
                      codes(src))

    def test_plain_function_ok(self):
        src = "def f():\n    raise StopIteration\n"
        self.assertNotIn("raise-stopiteration-in-generator",
                         codes(src))

    def test_return_in_generator_ok(self):
        src = "def gen():\n    yield 1\n    return\n"
        self.assertNotIn("raise-stopiteration-in-generator",
                         codes(src))

    def test_nested_function_in_generator_ok(self):
        src = ("def gen():\n    yield 1\n"
               "    def helper():\n"
               "        raise StopIteration\n"
               "    helper()\n")
        self.assertNotIn("raise-stopiteration-in-generator",
                         codes(src))


class ExceptionMessageMatching(unittest.TestCase):
    def test_str_e_equals(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    if str(e) == 'bad':\n        g()\n")
        self.assertIn("exception-message-matching", codes(src))

    def test_message_in_str_e(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    if 'bad' in str(e):\n        g()\n")
        self.assertIn("exception-message-matching", codes(src))

    def test_args_compare(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    if e.args[0] == 'bad':\n        g()\n")
        self.assertIn("exception-message-matching", codes(src))

    def test_type_check_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    if isinstance(e, MyError):\n"
               "        g()\n")
        self.assertNotIn("exception-message-matching",
                         codes(src))

    def test_str_other_var_ok(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    if str(other) == 'bad':\n        g()\n")
        self.assertNotIn("exception-message-matching",
                         codes(src))


class CleanCode(unittest.TestCase):
    def test_specific_handler_with_log_and_fallback(self):
        src = ("def load(path):\n"
               "    try:\n"
               "        return read(path)\n"
               "    except FileNotFoundError:\n"
               "        logger.exception('missing')\n"
               "        return default_config()\n")
        self.assertEqual([], codes(src))

    def test_cleanup_finally(self):
        src = ("def run():\n"
               "    try:\n"
               "        return work()\n"
               "    finally:\n"
               "        cleanup()\n")
        self.assertEqual([], codes(src))

    def test_chained_translation(self):
        src = ("try:\n    f()\nexcept ValueError as e:\n"
               "    raise MyError('bad') from e\n")
        self.assertEqual([], codes(src))

    def test_findings_sorted_by_line(self):
        src = ("assert x\n"
               "try:\n    f()\nexcept:\n    pass\n")
        lines = [f.line for f in scan_text(src)]
        self.assertEqual(sorted(lines), lines)


class Cli(unittest.TestCase):
    def test_clean_file_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ok.py")
            with open(path, "w") as fh:
                fh.write("x = 1\n")
            rc, out, err = run_cli([path])
        self.assertEqual(0, rc)
        self.assertIn("0 error(s)", out)

    def test_trap_file_exit_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.py")
            with open(path, "w") as fh:
                fh.write("try:\n    f()\nexcept:\n    pass\n")
            rc, out, err = run_cli([path])
        self.assertEqual(1, rc)
        self.assertIn("bare-except", out)

    def test_info_only_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "info.py")
            with open(path, "w") as fh:
                fh.write("try:\n    f()\n"
                         "except ValueError:\n"
                         "    raise MyError('x')\n")
            rc, out, err = run_cli([path])
        self.assertEqual(0, rc)
        self.assertIn("1 info", out)

    def test_missing_file_exit_two(self):
        rc, out, err = run_cli(["/no/such/file.py"])
        self.assertEqual(2, rc)
        self.assertIn("no such file", err)

    def test_json_format(self):
        rc, out, err = run_cli(
            ["--format", "json", "-"],
            stdin_text="try:\n    f()\nexcept:\n    pass\n")
        self.assertEqual(1, rc)
        data = json.loads(out)
        self.assertEqual(1, data["files"])
        found = [f["code"] for f in data["findings"]]
        self.assertIn("bare-except", found)
        self.assertIn("silent-except-pass", found)

    def test_stdin_clean(self):
        rc, out, err = run_cli(["-"], stdin_text="x = 1\n")
        self.assertEqual(0, rc)
        self.assertIn("1 file(s)", out)

    def test_directory_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "a.py"), "w") as fh:
                fh.write("assert x\n")
            with open(os.path.join(tmp, "b.txt"), "w") as fh:
                fh.write("assert x\n")
            rc, out, err = run_cli([tmp])
        self.assertEqual(1, rc)
        self.assertIn("1 file(s)", out)

    def test_empty_directory_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, out, err = run_cli([tmp])
        self.assertEqual(2, rc)

    def test_scan_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.py")
            with open(path, "w") as fh:
                fh.write("raise 'x'\n")
            findings = scan_file(path)
        self.assertEqual(["raise-non-exception"],
                         [f.code for f in findings])
        self.assertEqual(path, findings[0].file)

    def test_no_paths_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli([])
        self.assertEqual(2, ctx.exception.code)


if __name__ == "__main__":
    unittest.main()
