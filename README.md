# exception-traps

The job failed at 3 a.m. and the log said, in full: "error".
Somewhere a handler caught `Exception`, printed that one
word, and returned `None`, so the caller carried on with a
missing value and crashed twenty minutes later in code that
had nothing to do with the original problem. The traceback
that would have named the failing line was never recorded.
Another path caught a `ValueError` and raised a fresh
`ValueError` built from `str(e)`, which kept the message and
threw away where it happened. A `finally` block returned a
default, quietly cancelling an exception that was already on
its way out. And the retry loop wrapped a bare `except:`
around the whole body, so Ctrl-C, a typo'd variable name, and
the network error it was actually meant to retry all looked
the same: keep going.

The quieter versions are worse, because nothing raises where
you can see it. `except FileNotFoundError: pass` turns a
missing config into default behavior nobody chose.
`logger.error("failed")` inside a handler records that
something went wrong and nothing about what.
`logger.exception(...)` outside a handler logs
`NoneType: None` with great confidence. An `assert` checking
user input vanishes under `python -O`. A broad handler listed
before a narrow one makes the narrow one dead code that
reads as live. The `except ... as e` name is deleted when
the handler finishes, so reading `e` afterwards is a
`NameError` in the error path itself. `raise StopIteration`
inside a generator does not stop anything; since PEP 479 it
becomes a `RuntimeError` somewhere downstream.

exception-traps parses Python source with the standard
library `ast` module and flags the shapes that produce those
bugs, explaining in plain English what Python actually does
and what to do instead -- usually catch the specific
exception, log it with the traceback (`logger.exception`),
re-raise with a bare `raise`, chain with `from`, and let
`finally` clean up without returning, breaking, or raising
over the top of an exception already in flight. Point it at
files, a directory, or stdin. Standard-library Python 3.9+,
no dependencies, and it never imports or executes the code
it scans.

It is a focused trap-finder, not a type checker or a linter.
It does not know your types or where your values came from;
it knows names and literal shapes. A handler that re-raises
is left alone by the broad-catch rules, an optional-import
fallback is left alone by the silent-pass rule, and
`logger.exception(...)` inside a handler followed by a real
fallback is exactly what the logging rules want to see.

It's not on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/Doooo4love/exception-traps
exception-traps payment_worker.py
```

Or clone it and run from the checkout:

```bash
git clone https://github.com/Doooo4love/exception-traps
cd exception-traps
python3 -m exception_traps payment_worker.py
```

## What it looks like

There's a deliberately trap-laden payment worker in
`examples/`. Checking it (output trimmed) gives:

```console
$ exception-traps examples/payment_worker.py
...
examples/payment_worker.py:45: warning assert-for-validation: assert used as a runtime check: asserts are stripped entirely under 'python -O' (and PYTHONOPTIMIZE), so this validation -- and any side effect inside it -- silently disappears in optimized runs, and callers get AssertionError with no stable type to catch. Raise a real exception instead: 'if not condition: raise ValueError(...)'. Keep assert for internal invariants and tests
...
examples/payment_worker.py:58: error catches-base-exception: except BaseException catches control-flow exceptions, not just errors: KeyboardInterrupt (Ctrl-C), SystemExit and GeneratorExit are BaseExceptions, so this handler swallows the user's interrupt and the program's own exit requests along with real failures. Catch Exception for ordinary errors; if you need cleanup on the way out, use try/finally, or re-raise after cleaning up
...
examples/payment_worker.py:161: error exception-var-after-except: 'e' is read after its except block: Python deletes the 'except ... as e' name when the handler finishes (to break the traceback reference cycle), so this raises NameError -- even if e existed before the try. Copy what you need to another variable inside the handler: 'saved = e'
...
exception-traps: 1 file(s), 12 error(s), 22 warning(s), 6 info
```

## Usage

```bash
exception-traps payment_worker.py            # one file
exception-traps a.py b.py                    # several
exception-traps src/                         # a directory: *.py, recursively
exception-traps - < payment_worker.py        # stdin
exception-traps --format json payment_worker.py  # machine-readable findings
```

Findings print as `file:line: severity rule-id: explanation`,
followed by a one-line summary. Exit codes: 0 if everything is
clean (info findings don't count), 1 if any warning or error
trap was found, 2 for usage problems and unreadable files.
That makes it easy to drop into CI or a pre-commit hook. A
file that does not parse is reported as a `syntax-error`
finding rather than silently skipped. Directory scans skip
`.git`, `__pycache__`, `venv`/`.venv` and friends.

## What it checks

| Rule | Severity | What it catches |
| --- | --- | --- |
| `syntax-error` | error | The file does not parse, so nothing in it was scanned; reported instead of skipped |
| `bare-except` | error | `except:` catches everything, including `KeyboardInterrupt`, `SystemExit`, `GeneratorExit` and your own typos. Name the exception you expect |
| `broad-except` | warning | `except Exception` without a re-raise: bugs get the same recovery as the failure you were expecting. Catch the specific type; keep broad handlers for real boundaries, with a traceback logged |
| `catches-base-exception` | error | `except BaseException` / `KeyboardInterrupt` / `SystemExit` / `GeneratorExit` without a re-raise: Ctrl-C and exit requests get swallowed as if they were errors. Cleanup belongs in `finally` |
| `silent-except-pass` | error | `except SomeError: pass` (or `...`): the failure vanishes whole. The optional-import idiom (`try: import x` / `except ImportError: pass`) is left alone |
| `silent-except-return` | warning | Handler returns `None`/`False`/`0`/`[]`/`{}` with no log: the caller cannot tell failure from a legitimately empty result |
| `silent-except-loop-control` | warning | Handler `continue`s or `break`s with no log: every failure looks like a deliberate skip, including all of them |
| `except-only-print` | warning | Handler only `print()`s: stdout is not a log, carries no traceback, and execution continues as if handled. `logger.exception(...)` or re-raise |
| `log-without-exc-info` | warning | `logger.error(...)` (and friends) inside a handler with no traceback attached: the log says something failed and nothing about what. `logger.exception(...)` or `exc_info=True` |
| `logging-exception-outside-except` | warning | `logger.exception(...)` with no active exception logs `NoneType: None` instead of a traceback |
| `log-and-reraise` | info | Handler logs and re-raises: whoever catches it next will probably log it again, so one failure counts twice. Log in one place, usually the boundary |
| `log-and-swallow` | info | Handler only logs (with traceback) and falls through: callers above believe the work succeeded. Sometimes right at a boundary, always worth a second look |
| `reraise-variable` | warning | `raise e` instead of a bare `raise`: the traceback gains a fresh-looking starting point and the original frames get harder to read |
| `raise-new-without-from` | info | A new exception raised inside a handler with no `from`: implicit chaining reads as if the handler itself had a bug. `from e` for a translation, `from None` for a deliberate clean break |
| `raise-from-none` | info | `raise ... from None` inside a handler hides the original exception from the traceback. Right for a clean public error, a trap everywhere else |
| `raise-same-type-new-instance` | warning | Catch `ValueError`, raise a new `ValueError(str(e))`: message kept, traceback and context demoted. Bare `raise` to propagate, a different type `from e` to add information |
| `return-in-finally` | error | `return` in `finally` silently cancels any exception already on its way out; the caller sees a normal value |
| `loop-control-in-finally` | error | `break`/`continue` in `finally` cancels an in-flight exception the same way |
| `raise-in-finally` | warning | `raise` in `finally` replaces the in-flight exception (and turns success into failure when the try block worked) |
| `assert-for-validation` | warning | `assert` as a runtime check: stripped under `python -O`, and callers get `AssertionError` with no stable type. Raise a real exception. Asserts in test functions and test files are left alone |
| `try-block-too-broad` | info | Eight or more statements under one handler: it cannot tell which step failed, and it catches the same type raised by an unrelated bug. Narrow the try to the one call |
| `unreachable-except` | error | A broad handler before a narrow one (`except OSError` before `except FileNotFoundError`, including subclasses defined in the same file): the narrow handler is dead code |
| `duplicate-except` | warning | The same exception type listed twice in one try, in separate handlers or one tuple: the later copy never runs |
| `exception-class-without-exception-base` | error | `class PaymentError:` (or `(object)`) that inherits from nothing: raising it raises `TypeError`, and no `except` can catch it |
| `exception-init-without-super` | warning | An exception class whose `__init__` never calls `super().__init__(...)`: `.args` is empty and `str(exc)` prints nothing, so logs show a bare name |
| `raise-non-exception` | error | `raise "failed"`, `raise 42`, `raise None`, `raise [...]`: `TypeError` at runtime and the intended message is lost |
| `bare-raise-outside-except` | error | Bare `raise` with no active exception (including in `finally` and in a nested function): `RuntimeError: No active exception to reraise` |
| `str-repr-raises` | warning | `raise` inside `__str__`/`__repr__`: stringifying the object in a log line or while formatting another exception raises a second exception that masks the first |
| `exit-always-suppresses` | warning | `__exit__` returns `True` unconditionally: every exception in the `with` block, bugs included, is suppressed. A guarded `return True` for a specific `exc_type` is fine |
| `exc-info-outside-except` | warning | `sys.exc_info()`, `traceback.print_exc()` or `traceback.format_exc()` with no active exception reports `(None, None, None)` / `NoneType: None` |
| `suppress-broad` | warning | `suppress(Exception)` / `suppress(BaseException)`: every error in the block vanishes with not even a log line. Suppress the specific type |
| `exception-var-after-except` | error | Reading the `except ... as e` name after the handler: Python deletes it at the end of the block, so this is a `NameError` in the error path. Copy it inside the handler |
| `except-non-exception-type` | error | `except "ValueError":`, `except ValueError("x"):`, `except [ValueError]:` -- only checked when an exception is raised, and then it raises `TypeError` on top of the original |
| `raise-stopiteration-in-generator` | error | `raise StopIteration` inside a generator becomes `RuntimeError` under PEP 479 instead of ending iteration. `return` instead |
| `exception-message-matching` | info | Branching on `str(e)` or `e.args`: messages are written for humans and change between versions and locales. Branch on the type or a structured attribute |

## What it is not

It is not an error-handling framework, a retry library, or a
substitute for deciding what your program should do when a
dependency fails. It will not tell you whether a failure
should be retried, degraded, or fatal, and it cannot know
which exceptions a given call actually raises. It finds the
places where the handling itself destroys the evidence --
swallowed, mislogged, unchained, or cancelled in a
`finally` -- and explains what each one costs.

## Limitations

Honest ones, so you know where the edges are:

- Detection is name- and shape-based only. It never imports
  or executes scanned code, has no types and no dataflow,
  and follows no imports into other files. Loggers are
  recognized by name (`logger`, `log`, `logging`,
  `self.logger`); a logger called `sink` gets no logging
  rules, and an unrelated object called `logger` with an
  `error` method can draw a finding you dismiss by eye.
  The same goes for `suppress(...)`, which is matched by
  name rather than by proving it is
  `contextlib.suppress`.
- The built-in exception hierarchy is baked in, and classes
  defined in the scanned file are added to it by their base
  names, so `unreachable-except` knows about your
  `class MyError(ValueError)` in the same file -- but a
  subclass imported from another module is just a name, and
  a handler ordering that is wrong only through that import
  will be missed.
- Handler-body rules look at simple shapes: a body that is
  only `pass`, only a default `return`, only `print(...)`,
  only a log call. A handler that does two quiet things --
  sets a flag and returns `None`, say -- is not second-
  guessed, because at that point it is making a decision
  the tool cannot grade. Likewise a broad handler that
  re-raises is left alone even if the re-raise sits in a
  branch that rarely runs; there is no branch analysis.
- `assert-for-validation` cannot tell an internal invariant
  from input validation, so it flags asserts outside test
  functions and `test_*.py` files and lets you judge.
  `try-block-too-broad` (eight statements) and
  `log-and-swallow` are heuristics in the same way: a wide
  try around a transaction and a log-and-continue worker
  loop are legitimate patterns the rules cannot verify.
- `exception-var-after-except` works per scope, in line
  order: a read in a nested function or a comprehension
  that closes over the name is not flagged, and a rebinding
  of the name between handler and read silences the rule
  even if the rebinding is conditional.
- Only `*.py` files are picked up when scanning a directory.
  Notebooks and templates have to be extracted first -- or
  piped in through stdin.

## Contributing

Issues and pull requests are welcome. A new rule needs a
positive and a negative test, a stable rule id, and a message
that explains the actual Python behavior -- what happens to
the exception, and when -- plus the fix. Rules that would
fire on ordinary, deliberate error handling will be asked to
narrow themselves by name or shape first; keeping false
positives low is the whole point.

## Development

```bash
python3 -m unittest discover -s tests -v
# or, if you have pytest:
python3 -m pytest tests/
```

MIT licensed.
