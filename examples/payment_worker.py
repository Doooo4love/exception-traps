"""Payment worker -- deliberately trap-laden, do not copy.

Every function here handles exceptions in a way that looks
fine in testing and bites later: the failure that was logged
as one word, the Ctrl-C that got retried, the finally block
that cancelled the real error. Run exception-traps on this
file to see each one explained.
"""

import contextlib
import logging
import sys
import traceback

logger = logging.getLogger(__name__)


class PaymentError(Exception):
    def __init__(self, code, message):
        # No super().__init__: str(exc) prints nothing.
        self.code = code
        self.message = message


class RefundError:
    # Does not inherit from Exception, so it cannot be raised
    # or caught at all.
    pass


class Quiet:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        # Suppresses every exception in the with block.
        return True

    def __str__(self):
        raise RuntimeError("cannot stringify")


def charge(card, amount):
    # Validation by assert: gone under python -O.
    assert amount > 0, "amount must be positive"
    assert card is not None
    try:
        return gateway_charge(card, amount)
    except:
        # Bare except: Ctrl-C and typos land here too.
        return None


def charge_with_retry(card, amount):
    for attempt in range(3):
        try:
            return gateway_charge(card, amount)
        except BaseException:
            # Swallows KeyboardInterrupt and SystemExit.
            continue


def fetch_receipt(order_id):
    try:
        return load_receipt(order_id)
    except FileNotFoundError:
        pass
    except Exception:
        # One word in the log, no traceback, empty result.
        logger.error("failed")
        return {}


def parse_amount(text):
    try:
        return int(text)
    except ValueError as e:
        # New instance of the same type: context demoted.
        raise ValueError(str(e))


def convert_currency(amount, rate):
    try:
        return amount / rate
    except ZeroDivisionError as e:
        # raise e instead of a bare raise.
        raise e


def settle(order):
    try:
        return submit(order)
    except ConnectionError as e:
        # Implicit chaining reads like a handler bug.
        raise PaymentError("net", "gateway unreachable")
    except TimeoutError:
        # Deliberately hiding the cause, with no log either.
        raise PaymentError("slow", "gateway timed out") from None


def process_batch(orders):
    done = []
    for order in orders:
        try:
            done.append(submit(order))
        except PaymentError:
            # Silent skip: a broken order looks deliberate.
            continue
    return done


def notify(user, message):
    try:
        send_email(user, message)
    except OSError:
        print("email failed")


def audit(order):
    try:
        write_audit(order)
    except OSError:
        # Logged properly, then swallowed whole.
        logger.exception("audit write failed")


def refund(order):
    try:
        return gateway_refund(order)
    except PaymentError:
        # Logged here and re-raised: logged twice upstream.
        logger.exception("refund failed")
        raise


def load_config(path):
    # Broad handler first: the narrow one can never run.
    try:
        return read_config(path)
    except OSError:
        return {}
    except FileNotFoundError:
        return {"default": True}
    except ValueError:
        return {}
    except ValueError:
        return {"duplicate": True}


def cleanup_temp(path):
    with contextlib.suppress(Exception):
        remove_file(path)


def read_token(path):
    try:
        return open(path).read()
    except OSError as e:
        token = None
    # e was deleted at the end of the handler: NameError.
    print(e)
    return token


def run_job(job):
    try:
        job()
    finally:
        # Cancels any exception job() raised.
        return "done"


def drain(queue):
    while queue:
        try:
            item = queue.pop()
            handle(item)
        finally:
            # Also cancels the exception, then loops on.
            continue


def close_session(session):
    try:
        session.flush()
    finally:
        # Masks whatever flush() raised.
        raise RuntimeError("close failed")


def big_job():
    # Eight statements under one handler: which step failed?
    try:
        a = step_one()
        b = step_two(a)
        c = step_three(b)
        d = step_four(c)
        e = step_five(d)
        f = step_six(e)
        g = step_seven(f)
        return step_eight(g)
    except RuntimeError:
        logger.exception("big job failed")
        return None


def describe_failure():
    # No active exception out here: prints NoneType: None.
    logger.exception("something failed")
    info = sys.exc_info()
    traceback.print_exc()
    return info


def fail_loudly(message):
    # Raising a string: TypeError, message lost.
    raise "payment failed"


def reraise_nothing():
    # Bare raise with nothing to re-raise: RuntimeError.
    raise


def catch_nonsense():
    try:
        risky()
    except "ValueError":
        return None


def stream_events(source):
    for event in source:
        if event is None:
            # PEP 479: becomes RuntimeError, not a clean stop.
            raise StopIteration
        yield event


def classify(exc_text):
    try:
        risky()
    except ValueError as e:
        # Branching on message text: breaks on rewording.
        if str(e) == "bad amount":
            return "amount"
        return "other"
