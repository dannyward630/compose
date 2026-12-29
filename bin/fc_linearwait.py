"""How long a question to Linear is waited for, whichever of its servers is asked: its turn in the pace, the waits after a rate limit and
after an answer that did not come, the one time limit over all of it, and the errors these end in."""
import http.client, socket, sys, threading, time, urllib.error
import fc_pace

RETRIES = 5     # waits before a rate-limited call gives up
MAX_WAIT = 300  # the doubling pause stops growing here
TRANSIENT_WAITS = (2, 5, 15)  # pauses before each retry of a read that failed in transit (a timeout, a reset, a 5xx); a write is never repeated
CALL_SECONDS = 120  # one call, its turn in the pace, its rate-limit waits and slow replies included, never takes longer: it fails naming the time, so no caller waits silently

class LinearRateLimited(RuntimeError):
    def __init__(self, message, wait):
        super().__init__(message)
        self.wait = wait

class LinearBusy(RuntimeError):
    """Linear's rate limit outlasted the call's time: nothing ran, and Linear lets calls through again after `wait` seconds."""

NO_ANSWER = "Linear did not answer a read"

class TextChanged(RuntimeError):
    """Signed in in the browser: an edit was not written, because the text in Linear is not the one it was made from. Nothing was changed."""

class LinearNoAnswer(RuntimeError):
    """A read Linear did not answer in any of its tries: the connection timed out, was reset, or came back 5xx. Nothing was refused,
    so running the command again is the way on. The message starts with NO_ANSWER."""

def rate_limit_wait(headers, attempt):
    """Seconds to wait: Retry-After, else the sooner reset header (UTC epoch seconds or milliseconds), else a doubling pause."""
    h = headers or {}
    try:
        if h.get("Retry-After"):
            return max(1, float(h["Retry-After"]))
        resets = [float(h[k]) for k in ("X-RateLimit-Complexity-Reset", "X-RateLimit-Requests-Reset") if h.get(k)]
    except ValueError:
        resets = []
    resets = [r / 1000 if r > 1e11 else r for r in resets]
    return max(1, min(resets) - time.time()) if resets else min(MAX_WAIT, 10 * 2 ** attempt)

def in_transit(e):
    """True for a failure of the connection and not an answer: a timeout, a reset, a connection that did not open, or a 5xx reply."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500
    return isinstance(e, (socket.timeout, TimeoutError, ConnectionError, urllib.error.URLError, http.client.HTTPException))

def within(seconds, fn, limit=CALL_SECONDS, late=None):
    """fn() run in a thread of its own and given up on after `seconds`, what is left of the call's `limit`: a reply that trickles in keeps
    urlopen's per-read timeout from ever firing. The thread goes on, so fn itself must send nothing after that. `late()` is the error then."""
    box = {}
    def work():
        try:
            box["out"] = fn()
        except BaseException as e:  # noqa: BLE001  re-raised in the caller
            box["err"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(max(0, seconds))
    if t.is_alive():
        raise late() if late else RuntimeError(f"Linear gave no answer within {limit}s; a write may still have gone through, so read the issue before repeating it")
    if "err" in box:
        raise box["err"]
    return box["out"]

def answered(ask, write, deadline, service, turn, limit=CALL_SECONDS, late=None):
    """What ask(times it was rate-limited) gives, turn() before each try, and all of them before `deadline` (time.monotonic(); `late` as
    within has it). `service` is its name in fc_pace. A rate-limited call did not run, so it holds every process off, waits as long as Linear says (while that fits in the
    time left) and runs again, saying so on stderr. A read that failed in transit is run again after each of TRANSIENT_WAITS while that fits
    in the time left, and raises LinearNoAnswer when none of its tries is answered. A write is never run again, since it may have landed."""
    limited = transient = 0
    while True:
        turn()
        try:
            return within(deadline - time.monotonic(), lambda: ask(limited), limit, late)
        except LinearRateLimited as e:
            fc_pace.hold(service, e.wait)
            if e.wait > deadline - time.monotonic() or limited == RETRIES:
                raise LinearBusy(f"{e} (Linear lets calls through again in about {fc_pace.about(e.wait)}; run it again then)") from None
            limited += 1
            print(f"Linear rate limit: waiting {int(e.wait)}s, then retry {limited} of {RETRIES}", file=sys.stderr)
            time.sleep(e.wait)
        except Exception as e:  # noqa: BLE001  only a read that failed in transit goes on
            if write or not in_transit(e):
                raise
            why = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(getattr(e, "reason", None) or e)[:120]
            wait = TRANSIENT_WAITS[transient] if transient < len(TRANSIENT_WAITS) else None
            if wait is None or wait > deadline - time.monotonic():
                raise LinearNoAnswer(f"{NO_ANSWER} ({why}) after {transient + 1} {'try' if transient == 0 else 'tries'}") from e
            transient += 1
            print(f"Linear: no answer to a read ({why}); trying again in {wait}s, retry {transient} of {len(TRANSIENT_WAITS)}", file=sys.stderr)
            time.sleep(wait)
