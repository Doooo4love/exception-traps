"""Scan Python for exception handling that hides the bug.

The job failed at 3 a.m. and the log said, in full: "error".
Somewhere a handler caught ``Exception``, printed that one
word, and returned ``None``, so the caller carried on with a
missing value and crashed twenty minutes later in code that
had nothing to do with the original problem. The traceback
that would have named the failing line was never recorded.
Another path caught a ``ValueError`` and raised a fresh
``ValueError`` built from ``str(e)``, which kept the message
and threw away where it happened. A ``finally`` block returned
a default, quietly cancelling an exception that was already
on its way out. And the retry loop wrapped ``except:`` around
the whole body, so Ctrl-C, a typo'd variable name, and the
network error it was actually meant to retry all looked the
same: keep going.

That is the family this tool hunts. Bare ``except:`` and
``except BaseException`` swallow ``KeyboardInterrupt`` and
``SystemExit`` along with the error you meant to handle.
``except SomeError: pass`` turns a failure into a mystery.
``raise e`` instead of a bare ``raise`` muddies the traceback,
and a new exception raised inside a handler without ``from``
leaves the reader guessing which failure caused which.
``logger.error(...)`` inside a handler without ``exc_info``
records that something went wrong and nothing about what.
An ``assert`` used to validate input vanishes under
``python -O``. A broad handler listed before a narrow one
makes the narrow one dead code that looks alive.

exception-traps parses Python source with the standard
library ``ast`` module and flags the shapes that produce
those bugs, explaining in plain English what Python actually
does and what to do instead -- usually catch the specific
exception, log it with the traceback (``logger.exception``),
re-raise with a bare ``raise``, chain with ``from``, and let
``finally`` clean up without returning, breaking, or raising
over the top of an exception already in flight. Point it at
files, a directory, or stdin. Standard-library Python 3.9+,
no dependencies, and it never imports or executes the code
it scans.

It is a focused trap-finder, not a type checker or a linter.
It does not know your types or where your values came from;
it knows names and literal shapes. A handler that re-raises
is left alone by the broad-catch rules, an optional-import
fallback is left alone by the silent-pass rule, and
``logger.exception(...)`` inside a handler is exactly what
the logging rules want to see.
"""

import argparse
import ast
import json
import os
import sys
from typing import NamedTuple

__version__ = "0.1.0"

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}


class Finding(NamedTuple):
    file: str
    line: int
    severity: str  # "error", "warning" or "info"
    code: str
    message: str

    def __str__(self):
        return "%s:%d: %s %s: %s" % (self.file, self.line,
                                     self.severity, self.code,
                                     self.message)

    def as_dict(self):
        return {"file": self.file, "line": self.line,
                "severity": self.severity, "code": self.code,
                "message": self.message}


# ------------------------------------------------------------------
# Name classification. Detection is name- and shape-based only:
# the tool has no types and follows no imports into other files,
# so it leans on the names exception code conventionally uses,
# plus the built-in exception hierarchy, which is fixed.
# ------------------------------------------------------------------

SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", ".tox",
             "node_modules", ".mypy_cache", ".pytest_cache"}

# Catching any of these also catches the user's Ctrl-C, a
# sys.exit() call, or a generator being closed -- control flow
# that is not an error in your code and should keep travelling.
BASE_CATCH = {"BaseException", "KeyboardInterrupt",
              "SystemExit", "GeneratorExit"}

LOG_METHODS = {"debug", "info", "warning", "warn", "error",
               "critical", "exception", "log"}
LOGGER_TOKENS = {"logger", "log", "logging", "LOGGER", "LOG"}

# Parent -> direct children, for the unreachable-handler rule.
# Only the parts of the built-in hierarchy people actually
# write handlers for; classes defined in the scanned file are
# added on top of this in the prescan.
BUILTIN_CHILDREN = {
    "BaseException": {
        "Exception", "KeyboardInterrupt", "SystemExit",
        "GeneratorExit"},
    "Exception": {
        "ArithmeticError", "LookupError", "OSError", "IOError",
        "ValueError", "TypeError", "RuntimeError",
        "ImportError", "NameError", "AttributeError",
        "AssertionError", "StopIteration",
        "StopAsyncIteration", "EOFError", "MemoryError",
        "BufferError", "ReferenceError", "SyntaxError",
        "Warning", "ConnectionError", "TimeoutError",
        "FileNotFoundError", "PermissionError"},
    "ArithmeticError": {
        "ZeroDivisionError", "OverflowError",
        "FloatingPointError"},
    "LookupError": {"KeyError", "IndexError"},
    "OSError": {
        "FileNotFoundError", "PermissionError", "TimeoutError",
        "ConnectionError", "FileExistsError",
        "IsADirectoryError", "NotADirectoryError",
        "InterruptedError", "BlockingIOError",
        "ChildProcessError", "ProcessLookupError"},
    "IOError": {
        "FileNotFoundError", "PermissionError", "TimeoutError",
        "ConnectionError", "FileExistsError"},
    "ConnectionError": {
        "BrokenPipeError", "ConnectionAbortedError",
        "ConnectionRefusedError", "ConnectionResetError"},
    "ImportError": {"ModuleNotFoundError"},
    "NameError": {"UnboundLocalError"},
    "SyntaxError": {"IndentationError"},
    "IndentationError": {"TabError"},
    "ValueError": {"UnicodeError"},
    "UnicodeError": {
        "UnicodeDecodeError", "UnicodeEncodeError",
        "UnicodeTranslateError"},
    "RuntimeError": {"RecursionError", "NotImplementedError"},
    "Warning": {
        "DeprecationWarning", "UserWarning", "RuntimeWarning",
        "FutureWarning", "PendingDeprecationWarning",
        "ImportWarning", "UnicodeWarning", "BytesWarning",
        "ResourceWarning"},
}

# Handlers whose silent pass around an import is the standard
# optional-dependency idiom, not a swallowed failure.
OPTIONAL_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError"}


def _call_name(node):
    """Dotted name of a call's function, e.g. 'sys.exc_info'."""
    parts = []
    cur = node.func if isinstance(node, ast.Call) else node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _short_name(node):
    name = _call_name(node)
    if name:
        return name.rsplit(".", 1)[-1]
    func = node.func if isinstance(node, ast.Call) else node
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _receiver(node):
    """The object a method call is made on, or None."""
    if isinstance(node, ast.Call) and \
            isinstance(node.func, ast.Attribute):
        return node.func.value
    return None


def _expr_name(node):
    """Best-effort name for an expression: 'logger', 'self.log'."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _expr_name(node.value)
        return (base + "." + node.attr) if base else node.attr
    return None


def _type_names(node):
    """Exception type names in a handler type expression.

    Returns a list of names (possibly empty for shapes like
    ``except 42:`` that name no type at all).
    """
    if node is None:
        return []
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.Tuple):
        names = []
        for elt in node.elts:
            names.extend(_type_names(elt))
        return names
    return []


def _is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def _is_true(node):
    return isinstance(node, ast.Constant) and node.value is True


def _body_without_docstring(body):
    if body and isinstance(body[0], ast.Expr) and \
            isinstance(body[0].value, ast.Constant) and \
            isinstance(body[0].value.value, str):
        return body[1:]
    return list(body)


def _walk_own_scope(node):
    """Walk *node* without descending into nested functions,
    classes, or lambdas -- their bodies run later, in their
    own scope, under different exception state."""
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        for child in ast.iter_child_nodes(cur):
            if isinstance(child, (ast.FunctionDef,
                                  ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


def _has_raise(body):
    for stmt in body:
        for sub in _walk_own_scope(stmt):
            if isinstance(sub, ast.Raise):
                return True
    return False


def _is_logging_call(node):
    """logger.error(...) / logging.warning(...) and friends."""
    if not isinstance(node, ast.Call):
        return False
    method = _short_name(node)
    if method not in LOG_METHODS:
        return False
    receiver = _expr_name(_receiver(node))
    if receiver is None:
        return False
    return receiver.rsplit(".", 1)[-1] in LOGGER_TOKENS


def _is_print_call(node):
    return isinstance(node, ast.Call) and \
        isinstance(node.func, ast.Name) and \
        node.func.id == "print"


def _is_default_return(node):
    """return / return None / False / 0 / '' / [] / {} -- the
    sentinel a handler hands back so the caller cannot tell
    failure from a legitimately empty result."""
    if not isinstance(node, ast.Return):
        return False
    value = node.value
    if value is None:
        return True
    if isinstance(value, ast.Constant):
        return value.value in (None, False, 0, 0.0, "")
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        return not value.elts
    if isinstance(value, ast.Dict):
        return not value.keys
    return False


class _Scanner(ast.NodeVisitor):
    def __init__(self, text, filename):
        self.text = text
        self.filename = filename
        self.findings = []
        # parent name -> child names, builtins plus classes
        # defined in this file.
        self.children = {k: set(v)
                         for k, v in BUILTIN_CHILDREN.items()}
        # Visitor context. Function entry saves and resets the
        # exception-state stacks: a return inside a nested
        # function defined in a finally block is not a return
        # from the finally block.
        self.function_names = []
        self.generator_stack = []
        self.handler_stack = []   # dicts: name, types
        self.finally_stack = []   # except-depth at entry
        self.loop_depth = 0

    def add(self, node, severity, code, message):
        line = getattr(node, "lineno", 1) or 1
        self.findings.append(Finding(self.filename, line,
                                     severity, code, message))

    def run(self):
        try:
            tree = ast.parse(self.text)
        except SyntaxError as exc:
            self.findings.append(Finding(
                self.filename, exc.lineno or 1, "error",
                "syntax-error",
                "file does not parse (%s), so nothing in it "
                "was scanned; fix the syntax error and run "
                "exception-traps again" % (exc.msg or exc)))
            return self.findings
        self._prescan(tree)
        self.visit(tree)
        self._check_exception_var_after(tree)
        self.findings.sort(key=lambda f: (
            f.line, SEVERITY_RANK[f.severity], f.code))
        return self.findings

    def _prescan(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    base_name = _expr_name(base)
                    if base_name:
                        short = base_name.rsplit(".", 1)[-1]
                        self.children.setdefault(
                            short, set()).add(node.name)

    def _descendants(self, name):
        seen = set()
        stack = list(self.children.get(name, ()))
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(self.children.get(cur, ()))
        return seen

    # ----------------------------------------------------------
    # Scope handling
    # ----------------------------------------------------------

    def _visit_function(self, node):
        is_generator = any(
            isinstance(sub, (ast.Yield, ast.YieldFrom))
            for stmt in node.body
            for sub in _walk_own_scope(stmt))
        saved = (self.handler_stack, self.finally_stack,
                 self.loop_depth)
        self.handler_stack = []
        self.finally_stack = []
        self.loop_depth = 0
        self.function_names.append(node.name)
        self.generator_stack.append(is_generator)
        self.generic_visit(node)
        self.function_names.pop()
        self.generator_stack.pop()
        (self.handler_stack, self.finally_stack,
         self.loop_depth) = saved

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_Lambda(self, node):
        saved = (self.handler_stack, self.finally_stack,
                 self.loop_depth)
        self.handler_stack = []
        self.finally_stack = []
        self.loop_depth = 0
        self.generic_visit(node)
        (self.handler_stack, self.finally_stack,
         self.loop_depth) = saved

    def visit_For(self, node):
        self.loop_depth += 1
        self.generic_visit(node)
        self.loop_depth -= 1

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        self.loop_depth += 1
        self.generic_visit(node)
        self.loop_depth -= 1

    # ----------------------------------------------------------
    # try / except / finally
    # ----------------------------------------------------------

    def visit_Try(self, node):
        self._check_try_size(node)
        self._check_handler_order(node)
        for stmt in node.body:
            self.visit(stmt)
        for handler in node.handlers:
            self._check_handler(node, handler)
            self.handler_stack.append({
                "name": handler.name,
                "types": _type_names(handler.type),
            })
            for stmt in handler.body:
                self.visit(stmt)
            self.handler_stack.pop()
        for stmt in node.orelse:
            self.visit(stmt)
        if node.finalbody:
            self.finally_stack.append(len(self.handler_stack))
            for stmt in node.finalbody:
                self.visit(stmt)
            self.finally_stack.pop()

    # Python 3.11+ try/except* parses to TryStar; same checks.
    visit_TryStar = visit_Try

    def _check_try_size(self, node):
        if len(node.body) >= 8:
            self.add(
                node, "info", "try-block-too-broad",
                "try block covers %d statements: when one of "
                "them raises, the handler cannot tell which "
                "step failed, and it will also catch the same "
                "exception type raised by a bug in an "
                "unrelated line -- the classic way a typo "
                "gets retried as if it were a network error. "
                "Narrow the try to the one call that can "
                "raise what you are handling, and move the "
                "rest out" % len(node.body))

    def _check_handler_order(self, node):
        seen = []  # (name, handler) in order
        for handler in node.handlers:
            names = _type_names(handler.type)
            in_this_handler = []
            for name in names:
                if name in in_this_handler or \
                        any(name == earlier for earlier, _ in seen):
                    self.add(
                        handler, "warning", "duplicate-except",
                        "except %s is listed more than once "
                        "in this try: handlers are tried in "
                        "order and the first match wins, so "
                        "the later copy is redundant at best "
                        "and dead code at worst -- whatever "
                        "recovery it describes never runs, "
                        "while reading as live. Merge the "
                        "handlers or delete the duplicate"
                        % name)
                    continue
                for earlier, _ in seen:
                    if name in self._descendants(earlier):
                        self.add(
                            handler, "error",
                            "unreachable-except",
                            "except %s can never run: the "
                            "earlier except %s already catches "
                            "it, because %s is a subclass of "
                            "%s and handlers are tried in "
                            "order. The specific recovery "
                            "below is dead code; put the "
                            "narrow handler first and the "
                            "broad one after it"
                            % (name, earlier, name, earlier))
                        break
                in_this_handler.append(name)
            seen.extend((name, handler) for name in names)

    def _check_handler(self, try_node, handler):
        names = _type_names(handler.type)
        body = _body_without_docstring(handler.body)
        reraises = _has_raise(body)

        if handler.type is None:
            self.add(
                handler, "error", "bare-except",
                "bare 'except:' catches everything, including "
                "KeyboardInterrupt, SystemExit and "
                "GeneratorExit, so Ctrl-C, sys.exit() and "
                "generator cleanup all get treated as the "
                "error you meant to handle -- and it hides "
                "typos and NameErrors behind the same "
                "recovery. Name the exception you expect: "
                "'except ValueError:' (or 'except Exception:' "
                "if you truly mean any ordinary error)")
        else:
            self._check_handler_type_shape(handler)
            base = [n for n in names if n in BASE_CATCH]
            if base and not reraises:
                self.add(
                    handler, "error", "catches-base-exception",
                    "except %s catches control-flow "
                    "exceptions, not just errors: "
                    "KeyboardInterrupt (Ctrl-C), SystemExit "
                    "and GeneratorExit are BaseExceptions, "
                    "so this handler swallows the user's "
                    "interrupt and the program's own exit "
                    "requests along with real failures. "
                    "Catch Exception for ordinary errors; "
                    "if you need cleanup on the way out, "
                    "use try/finally, or re-raise after "
                    "cleaning up" % base[0])
            elif "Exception" in names and not reraises:
                self.add(
                    handler, "warning", "broad-except",
                    "except Exception catches every ordinary "
                    "error, including the bugs -- a typo'd "
                    "name, a wrong argument count, a None "
                    "where a dict was expected -- and gives "
                    "them all the same recovery as the "
                    "failure you were expecting. Catch the "
                    "specific exception the call can raise; "
                    "keep a broad handler only at a real "
                    "boundary (a request handler, a worker "
                    "loop) and log the traceback there")

        if len(body) == 1:
            only = body[0]
            if isinstance(only, ast.Pass) or (
                    isinstance(only, ast.Expr) and
                    isinstance(only.value, ast.Constant) and
                    only.value.value is Ellipsis):
                if not self._is_optional_import(try_node, names):
                    self.add(
                        handler, "error", "silent-except-pass",
                        "except%s: pass swallows the failure "
                        "whole: no log, no fallback value, "
                        "no trace that anything went wrong, "
                        "so the bug surfaces later somewhere "
                        "unrelated, or never. Handle it, log "
                        "it with logger.exception(...), or "
                        "let it propagate; if ignoring it "
                        "really is correct, say why in a "
                        "comment and catch the narrowest "
                        "type"
                        % (" " + ", ".join(names) if names
                           else ""))
            elif _is_default_return(only):
                self.add(
                    handler, "warning", "silent-except-return",
                    "handler returns a default value with "
                    "no log and no re-raise: the caller "
                    "cannot tell 'it failed' from 'the "
                    "answer really was empty', and the "
                    "traceback that named the failing line "
                    "is gone. Log it with "
                    "logger.exception(...) before returning "
                    "the default, or let the exception "
                    "propagate to a caller that can decide")
            elif isinstance(only, (ast.Break, ast.Continue)):
                self.add(
                    handler, "warning",
                    "silent-except-loop-control",
                    "handler %s with no log: every failure "
                    "in the loop body looks exactly like a "
                    "deliberate skip, so a systematically "
                    "broken item -- or every item -- "
                    "passes unnoticed. Log the failure "
                    "(logger.exception(...)) before "
                    "moving on, and consider whether only "
                    "one narrow exception type should be "
                    "skippable"
                    % ("breaks out of the loop"
                       if isinstance(only, ast.Break)
                       else "continues to the next item"))
            elif isinstance(only, ast.Expr) and \
                    _is_print_call(only.value):
                self.add(
                    handler, "warning", "except-only-print",
                    "handler only print()s: stdout is not "
                    "a log -- in a service, a cron job or "
                    "a library the message goes nowhere "
                    "anyone will look, it carries no "
                    "traceback, and execution continues as "
                    "if the failure were handled. Use "
                    "logger.exception(...) so the "
                    "traceback is recorded, or re-raise")
            elif isinstance(only, ast.Expr) and \
                    _is_logging_call(only.value) and \
                    self._logs_traceback(only.value):
                self.add(
                    handler, "info", "log-and-swallow",
                    "handler logs the exception and then "
                    "falls through as if nothing happened: "
                    "that is sometimes the right call at "
                    "a boundary, but every caller above "
                    "now believes the work succeeded. "
                    "Check that continuing really is safe "
                    "here, and that the log line will "
                    "reach someone who can act on it")

        # Logging plus a re-raise: the caller (or the next
        # handler up) will very likely log it again.
        logs = [stmt for stmt in body
                if isinstance(stmt, ast.Expr)
                and _is_logging_call(stmt.value)]
        if logs and reraises:
            self.add(
                handler, "info", "log-and-reraise",
                "handler logs the exception and re-raises "
                "it: whoever catches it next will probably "
                "log it too, so one failure shows up as two "
                "(or three) log entries and on-call counts "
                "it twice. Pick one place to log -- "
                "usually the boundary that finally handles "
                "it -- and let the other layers just "
                "propagate")

    def _is_optional_import(self, try_node, names):
        if not names or not set(names) <= OPTIONAL_IMPORT_ERRORS:
            return False
        return all(isinstance(stmt, (ast.Import,
                                     ast.ImportFrom))
                   for stmt in try_node.body)

    def _logs_traceback(self, call):
        if _short_name(call) == "exception":
            return True
        for kw in call.keywords:
            if kw.arg == "exc_info" and _is_true(kw.value):
                return True
        return False

    def _check_handler_type_shape(self, handler):
        bad = []

        def collect(node):
            if isinstance(node, ast.Tuple):
                for elt in node.elts:
                    collect(elt)
            elif isinstance(node, (ast.Constant, ast.List,
                                   ast.Set, ast.Dict,
                                   ast.Call)):
                bad.append(node)

        collect(handler.type)
        for node in bad:
            self.add(
                handler, "error", "except-non-exception-type",
                "this except clause names something that "
                "is not an exception class: Python only "
                "checks the handler type when an exception "
                "is actually raised, and then raises "
                "TypeError ('catching classes that do not "
                "inherit from BaseException') on top of "
                "the original failure, replacing it. "
                "Except clauses take exception classes "
                "(or a tuple of them), not instances, "
                "strings or lists")

    # ----------------------------------------------------------
    # raise statements
    # ----------------------------------------------------------

    def visit_Raise(self, node):
        in_handler = bool(self.handler_stack)
        handler = self.handler_stack[-1] if in_handler else None

        if self.finally_stack and \
                len(self.handler_stack) <= self.finally_stack[-1]:
            self.add(
                node, "warning", "raise-in-finally",
                "raise inside finally replaces whatever "
                "exception was already on its way out: the "
                "original failure survives only as chained "
                "context, and if the try block succeeded, "
                "this turns success into failure. Cleanup "
                "in finally should not raise; if it can "
                "fail, handle that failure inside the "
                "finally block instead of letting it mask "
                "the real result")

        func_name = self.function_names[-1] \
            if self.function_names else None
        if func_name in ("__str__", "__repr__"):
            self.add(
                node, "warning", "str-repr-raises",
                "raise inside %s: stringifying the object "
                "-- in a log line, an f-string, a debugger, "
                "or while formatting another exception -- "
                "now raises a second exception that masks "
                "the first and can crash the error "
                "handling itself. %s should return a "
                "best-effort string and never raise; "
                "fall back to something like "
                "'<unrepresentable>'" % (func_name, func_name))

        if node.exc is None:
            if not in_handler:
                self.add(
                    node, "error", "bare-raise-outside-except",
                    "bare 'raise' with no active exception: "
                    "outside an except block there is "
                    "nothing to re-raise, so this raises "
                    "RuntimeError('No active exception to "
                    "reraise') instead of whatever was "
                    "intended. Raise a specific exception "
                    "here, or move the re-raise into the "
                    "handler")
            return

        exc = node.exc
        # raise "message" / raise 42 / raise None / raise [...]
        if isinstance(exc, (ast.Constant, ast.List, ast.Set,
                            ast.Dict, ast.JoinedStr)):
            self.add(
                node, "error", "raise-non-exception",
                "raising a %s: raise only accepts an "
                "exception instance or class, so this "
                "raises TypeError('exceptions must derive "
                "from BaseException') and the intended "
                "message is lost. Wrap it: raise "
                "ValueError('...') -- or a dedicated "
                "exception class if callers need to catch "
                "this case"
                % ("string" if isinstance(
                    exc, (ast.JoinedStr,)) or (
                    isinstance(exc, ast.Constant) and
                    isinstance(exc.value, str))
                   else "non-exception value"))
            return

        raised_name = None
        if isinstance(exc, ast.Call):
            raised_name = _short_name(exc)
        elif isinstance(exc, ast.Name):
            raised_name = exc.id
        elif isinstance(exc, ast.Attribute):
            raised_name = exc.attr

        if raised_name == "StopIteration" and \
                self.generator_stack and self.generator_stack[-1]:
            self.add(
                node, "error", "raise-stopiteration-in-generator",
                "raise StopIteration inside a generator: "
                "since PEP 479 this does not stop the "
                "iteration, it is converted to "
                "RuntimeError('generator raised "
                "StopIteration') at the point the "
                "generator is resumed -- usually far "
                "from here. Return from the generator "
                "instead; a plain 'return' ends it "
                "cleanly")

        if not in_handler:
            return

        if isinstance(exc, ast.Name) and handler["name"] and \
                exc.id == handler["name"]:
            self.add(
                node, "warning", "reraise-variable",
                "'raise %s' re-raises the caught exception "
                "as if it were new: the traceback gains "
                "this line as a fresh starting point and "
                "the original frames get harder to read "
                "as the exception travels. A bare 'raise' "
                "re-raises the active exception with its "
                "traceback intact" % exc.id)
            return

        if node.cause is not None:
            if _is_none(node.cause):
                self.add(
                    node, "info", "raise-from-none",
                    "'raise ... from None' inside a handler "
                    "deliberately hides the original "
                    "exception: the traceback will show no "
                    "cause, so whoever debugs this sees "
                    "only the new error and none of the "
                    "evidence for why it happened. That is "
                    "right for a clean public-facing error "
                    "translation, and a trap everywhere "
                    "else -- check it is deliberate, and "
                    "that the original was logged")
            return

        if isinstance(exc, ast.Call) and raised_name:
            if raised_name in handler["types"]:
                self.add(
                    node, "warning",
                    "raise-same-type-new-instance",
                    "handler catches %s and raises a brand "
                    "new %s: the new exception keeps at "
                    "most the message, while the original "
                    "traceback, type details and context "
                    "are demoted to chained context that "
                    "many log formatters drop. If you mean "
                    "to propagate it, use a bare 'raise'; "
                    "if you mean to add information, "
                    "raise a different, more specific "
                    "exception 'from' the original"
                    % (raised_name, raised_name))
            else:
                self.add(
                    node, "info", "raise-new-without-from",
                    "new exception raised inside a handler "
                    "without 'from': Python chains it "
                    "implicitly ('During handling of the "
                    "above exception...'), which reads as "
                    "if the handler itself had a bug "
                    "rather than deliberately translating "
                    "the error. Say which it is: 'raise "
                    "NewError(...) from e' for a "
                    "translation, 'from None' (after "
                    "logging) for a deliberate clean "
                    "break")

    # ----------------------------------------------------------
    # finally-block control flow, assert
    # ----------------------------------------------------------

    def visit_Return(self, node):
        if self.finally_stack:
            self.add(
                node, "error", "return-in-finally",
                "return inside finally silently cancels "
                "any exception already on its way out of "
                "the try block: the caller sees a normal "
                "return value and the failure vanishes "
                "without a trace -- the single most "
                "effective way to lose an exception in "
                "Python. Return from the try/except "
                "blocks and let finally only clean up")
        if self.function_names and \
                self.function_names[-1] == "__exit__" and \
                _is_true(node.value):
            # Only flag an unconditional-looking return: one
            # sitting directly in the method body. A return
            # True guarded by an exc_type check is a real
            # decision, not a blanket suppression.
            if getattr(node, "_direct_in_exit", False):
                self.add(
                    node, "warning", "exit-always-suppresses",
                    "__exit__ returns True unconditionally: "
                    "every exception raised inside the "
                    "'with' block -- bugs included -- is "
                    "suppressed and execution continues "
                    "after the block as if it had "
                    "succeeded. Return True only for the "
                    "specific exc_type you mean to "
                    "handle, and None/False otherwise so "
                    "the rest propagate")
        self.generic_visit(node)

    def visit_Break(self, node):
        if self.finally_stack:
            self.add(
                node, "error", "loop-control-in-finally",
                "break inside finally silently cancels "
                "any exception already on its way out of "
                "the try block: the loop just ends and "
                "the failure is gone. Break from the "
                "try/except blocks and let finally only "
                "clean up (Python 3.8+ even warns about "
                "this shape)")
        self.generic_visit(node)

    def visit_Continue(self, node):
        if self.finally_stack:
            self.add(
                node, "error", "loop-control-in-finally",
                "continue inside finally silently "
                "cancels any exception already on its "
                "way out of the try block: the loop "
                "moves on and the failure is gone. "
                "Continue from the try/except blocks "
                "and let finally only clean up "
                "(Python 3.8+ even warns about this "
                "shape)")
        self.generic_visit(node)

    def visit_Assert(self, node):
        func_name = self.function_names[-1] \
            if self.function_names else ""
        filename = os.path.basename(self.filename or "")
        if func_name.startswith("test") or \
                filename.startswith("test_") or \
                filename.endswith("_test.py"):
            self.generic_visit(node)
            return
        self.add(
            node, "warning", "assert-for-validation",
            "assert used as a runtime check: asserts are "
            "stripped entirely under 'python -O' (and "
            "PYTHONOPTIMIZE), so this validation -- and "
            "any side effect inside it -- silently "
            "disappears in optimized runs, and callers "
            "get AssertionError with no stable type to "
            "catch. Raise a real exception instead: "
            "'if not condition: raise ValueError(...)'. "
            "Keep assert for internal invariants and "
            "tests")
        self.generic_visit(node)

    # ----------------------------------------------------------
    # Classes: exception types and context managers
    # ----------------------------------------------------------

    def visit_ClassDef(self, node):
        base_names = []
        for base in node.bases:
            name = _expr_name(base)
            if name:
                base_names.append(name.rsplit(".", 1)[-1])
        looks_like_exception = node.name.endswith(
            ("Error", "Exception")) and \
            node.name not in ("Error", "Exception")
        if looks_like_exception and (
                not base_names or base_names == ["object"]):
            self.add(
                node, "error",
                "exception-class-without-exception-base",
                "class %s does not inherit from Exception: "
                "raising it raises TypeError instead, and "
                "no except clause can ever catch it -- "
                "the class looks like an exception in "
                "every traceback and code review, but "
                "Python does not treat it as one. "
                "Inherit from Exception, or from the "
                "closest built-in (ValueError, "
                "RuntimeError, ...) if callers should "
                "be able to catch it that way" % node.name)
        inherits_exception = any(
            name in ("Exception", "BaseException") or
            name.endswith(("Error", "Exception"))
            for name in base_names)
        if inherits_exception:
            for stmt in node.body:
                if isinstance(stmt, (ast.FunctionDef,
                                     ast.AsyncFunctionDef)) \
                        and stmt.name == "__init__":
                    if not self._calls_super_init(stmt):
                        self.add(
                            stmt, "warning",
                            "exception-init-without-super",
                            "%s.__init__ never calls "
                            "super().__init__(...): the "
                            "exception's .args stays empty "
                            "and str(exc) prints nothing "
                            "useful, so logs show a bare "
                            "exception name with no message "
                            "even though one was passed in. "
                            "Call super().__init__(message) "
                            "first, then store any extra "
                            "attributes" % node.name)
        # Mark direct returns in __exit__ so visit_Return can
        # tell a blanket suppression from a guarded one.
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef,
                                 ast.AsyncFunctionDef)) \
                    and stmt.name == "__exit__":
                for sub in stmt.body:
                    if isinstance(sub, ast.Return):
                        sub._direct_in_exit = True
        self.generic_visit(node)

    def _calls_super_init(self, func):
        for sub in _walk_own_scope(func):
            if isinstance(sub, ast.Call) and \
                    _short_name(sub) == "__init__":
                return True
        return False

    # ----------------------------------------------------------
    # Calls: logging, exc_info, suppress
    # ----------------------------------------------------------

    def visit_Call(self, node):
        method = _short_name(node)
        receiver = _expr_name(_receiver(node))
        receiver_short = receiver.rsplit(".", 1)[-1] \
            if receiver else None
        in_handler = bool(self.handler_stack)

        if _is_logging_call(node):
            if method == "exception" and not in_handler:
                self.add(
                    node, "warning",
                    "logging-exception-outside-except",
                    "logger.exception(...) outside an "
                    "except block: there is no active "
                    "exception, so the log line is "
                    "followed by 'NoneType: None' instead "
                    "of a traceback -- it reads as if the "
                    "logging itself failed, and the real "
                    "error is nowhere. Use logger.error"
                    "(...) for a plain message, and save "
                    "logger.exception for inside the "
                    "handler")
            elif method != "exception" and in_handler and \
                    not self._logs_traceback(node):
                self.add(
                    node, "warning", "log-without-exc-info",
                    "logging the failure inside a handler "
                    "without the traceback: this records "
                    "that something went wrong and nothing "
                    "about what -- no exception type, no "
                    "line, no cause -- which is the log "
                    "line that makes a 3 a.m. page "
                    "useless. Use logger.exception(...) "
                    "here, or pass exc_info=True, so the "
                    "traceback is attached")

        dotted = _call_name(node)
        if dotted in ("sys.exc_info", "traceback.print_exc",
                      "traceback.format_exc") and not in_handler:
            self.add(
                node, "warning", "exc-info-outside-except",
                "%s() outside an except block: there is "
                "no active exception here, so it reports "
                "(None, None, None) / 'NoneType: None' "
                "instead of the failure you meant to "
                "capture -- and code that stores the "
                "result for later debugging stores "
                "nothing. Capture it inside the handler, "
                "where the exception is active" % dotted)

        if method == "suppress":
            caught = []
            for arg in node.args:
                caught.extend(_type_names(arg))
            broad = [n for n in caught
                     if n == "Exception" or n in BASE_CATCH]
            if broad:
                self.add(
                    node, "warning", "suppress-broad",
                    "suppress(%s) silences every %s raised "
                    "in the block, bugs included -- a "
                    "typo, a wrong argument, a None where "
                    "a dict was expected all vanish the "
                    "same way as the failure you meant to "
                    "ignore, with not even a log line. "
                    "Suppress the specific exception "
                    "(suppress(FileNotFoundError)), and "
                    "keep the block to the one call that "
                    "can raise it"
                    % (broad[0],
                       "ordinary error" if broad[0] ==
                       "Exception" else
                       "exception, Ctrl-C and sys.exit() "
                       "included"))
        self.generic_visit(node)

    # ----------------------------------------------------------
    # Matching on the exception message
    # ----------------------------------------------------------

    def visit_Compare(self, node):
        handler = self.handler_stack[-1] \
            if self.handler_stack else None
        if handler and handler["name"]:
            var = handler["name"]
            operands = [node.left] + list(node.comparators)
            for operand in operands:
                if self._is_exception_message(operand, var):
                    self.add(
                        node, "info",
                        "exception-message-matching",
                        "branching on the text of the "
                        "exception message: messages are "
                        "written for humans, not as an "
                        "API -- they change between "
                        "versions, locales and call sites, "
                        "and the branch silently stops "
                        "matching when they do. Branch on "
                        "the exception type (a narrower "
                        "except clause, or a dedicated "
                        "subclass) or on a structured "
                        "attribute like an error code")
                    break
        self.generic_visit(node)

    def _is_exception_message(self, node, var):
        # str(e), e.args, e.args[0]
        if isinstance(node, ast.Call) and \
                isinstance(node.func, ast.Name) and \
                node.func.id == "str" and node.args and \
                isinstance(node.args[0], ast.Name) and \
                node.args[0].id == var:
            return True
        if isinstance(node, ast.Attribute) and \
                node.attr == "args" and \
                isinstance(node.value, ast.Name) and \
                node.value.id == var:
            return True
        if isinstance(node, ast.Subscript):
            return self._is_exception_message(node.value, var)
        return False

    # ----------------------------------------------------------
    # Using the exception variable after the handler
    # ----------------------------------------------------------

    def _check_exception_var_after(self, tree):
        # Python deletes the 'except ... as e' name at the end
        # of the handler, even if it shadowed an outer
        # variable. Reading it afterwards is a NameError --
        # or worse, reads a stale value if something else
        # rebound the name in between, which is why a store
        # between handler and read silences this rule.
        scopes = [tree]
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                scopes.append(node)
        for scope in scopes:
            handlers = []
            loads = []
            stores = []
            for sub in _walk_own_scope(scope):
                if isinstance(sub, ast.ExceptHandler) \
                        and sub.name:
                    handlers.append(sub)
                elif isinstance(sub, ast.Name):
                    if isinstance(sub.ctx, ast.Load):
                        loads.append(sub)
                    elif isinstance(sub.ctx, ast.Store):
                        stores.append(sub)
            for handler in handlers:
                end = handler.end_lineno or handler.lineno
                for load in loads:
                    if load.id != handler.name or \
                            load.lineno <= end:
                        continue
                    rebound = any(
                        store.id == handler.name and
                        end < store.lineno < load.lineno
                        for store in stores)
                    if not rebound:
                        self.add(
                            load, "error",
                            "exception-var-after-except",
                            "'%s' is read after its except "
                            "block: Python deletes the "
                            "'except ... as %s' name when "
                            "the handler finishes (to break "
                            "the traceback reference cycle), "
                            "so this raises NameError -- "
                            "even if %s existed before the "
                            "try. Copy what you need to "
                            "another variable inside the "
                            "handler: 'saved = %s'"
                            % (handler.name, handler.name,
                               handler.name, handler.name))
                        break


def scan_text(text, filename="<stdin>"):
    """Scan Python source *text* and return a list of Finding.

    A file that does not parse yields one ``syntax-error``
    finding rather than an exception or a silent skip.
    """
    return _Scanner(text, filename).run()


def scan_file(path):
    """Read and scan one file. Raises OSError if unreadable."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return scan_text(raw.decode("utf-8", errors="replace"),
                     filename=path)


def _collect_paths(paths):
    """Expand directories to their *.py files, recursively."""
    files = []
    errors = []
    for path in paths:
        if path == "-":
            files.append(path)
        elif os.path.isdir(path):
            found = []
            for root, dirs, names in os.walk(path):
                dirs[:] = sorted(d for d in dirs
                                 if d not in SKIP_DIRS)
                for name in sorted(names):
                    if name.endswith(".py"):
                        found.append(os.path.join(root, name))
            if not found:
                errors.append("exception-traps: no *.py files "
                              "under %s" % path)
            files.extend(found)
        elif os.path.isfile(path):
            files.append(path)
        else:
            errors.append(
                "exception-traps: %s: no such file or "
                "directory" % path)
    return files, errors


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="exception-traps",
        description="Scan Python for exception handling "
                    "that swallows errors or hides the "
                    "real cause: bare except, silent pass/"
                    "return/continue handlers, except "
                    "Exception and BaseException, raise e "
                    "instead of a bare raise, new "
                    "exceptions without 'from', return/"
                    "break/continue/raise in finally, "
                    "logging without a traceback, "
                    "unreachable and duplicate handlers, "
                    "asserts used as validation. Exit "
                    "code: 0 clean (info findings don't "
                    "count), 1 findings, 2 usage problems "
                    "or unreadable files.")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="Python files to scan; a "
                             "directory is scanned "
                             "recursively for *.py, and - "
                             "reads standard input")
    parser.add_argument("--format", choices=("text", "json"),
                        default="text", help="output format")
    parser.add_argument("--version", action="version",
                        version="exception-traps " + __version__)
    args = parser.parse_args(argv)
    if not args.paths:
        parser.error("give at least one Python file, "
                     "directory, or - for stdin")

    files, errors = _collect_paths(args.paths)
    for message in errors:
        print(message, file=sys.stderr)
    unreadable = bool(errors)

    all_findings = []
    scanned = 0
    for path in files:
        try:
            if path == "-":
                found = scan_text(sys.stdin.read(),
                                  filename="<stdin>")
            else:
                found = scan_file(path)
        except OSError as exc:
            print("exception-traps: %s: %s"
                  % (path, exc.strerror or exc),
                  file=sys.stderr)
            unreadable = True
            continue
        scanned += 1
        all_findings.extend(found)

    counts = {"error": 0, "warning": 0, "info": 0}
    for finding in all_findings:
        counts[finding.severity] += 1

    if args.format == "json":
        print(json.dumps({
            "files": scanned,
            "findings": [f.as_dict() for f in all_findings],
            "summary": counts,
        }, indent=2, ensure_ascii=True))
    else:
        for finding in all_findings:
            print(finding)
        print("exception-traps: %d file(s), %d error(s), "
              "%d warning(s), %d info"
              % (scanned, counts["error"], counts["warning"],
                 counts["info"]))

    if unreadable:
        return 2
    if counts["error"] or counts["warning"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
