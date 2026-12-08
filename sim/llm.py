import anthropic
import time
import math
import sqlite3

from sim import settings
from sim import db
from dotenv import load_dotenv
from dataclasses import dataclass

# only class that talks to the model directly
# in Java called an adapter, single class that wrapps an outside library

load_dotenv()

# _ to show that the variable is private to only this file 
# # __word__ is reserved for Pythons own special names: __init__, __main__
_client = anthropic.Anthropic(max_retries=0, timeout=settings.LLM_TIMEOUT_SECONDS) # turn off Anthropics default retries and create client

# If the error is temporary it makes sense to retry
def _is_temporary(error: Exception) -> bool:
    """True for errors where waiting and retrying can help"""
    return isinstance(error, (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError))

# a function that takes in 4 token counts and returns the total call cost in dollars 
def cost(input_tokens: int, output: int, cache_read: int, cache_write: int) -> float:
    total = input_tokens * settings.LLM_PRICE_INPUT + output * settings.LLM_PRICE_OUTPUT + cache_read * settings.LLM_PRICE_CACHE_READ + cache_write * settings.LLM_PRICE_CACHE_WRITE
    return total / 1_000_000

class ModelUnavailable(Exception):
    """The model cant be reached: the run must stop until it is fixed"""

@dataclass
class Reply:
    text: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    thinking_tokens: int
    call_cost: float
    stop_reason: str
    seconds: float # how long the call took

# system and prompt arent in reply because a failed answer still needs to be logged, and for that needs to know the context of the question
def ask (system: str, prompt: str, max_token: int | None = None) -> Reply:
    """Send the question to LLM with system (personality) and prompt and get one answer in return"""
    if max_token is None:
        max_token = settings.LLM_MAX_TOKENS      # read the setting at call time
    start = time.perf_counter()

    message = _client.messages.create(

        model= settings.LLM_MODEL,
        max_tokens= max_token,
        system= system,
        messages=[{"role": "user", "content": prompt}]
    )

    usage = message.usage
    details= usage.output_tokens_details

    return Reply(
        text=next((b.text for b in message.content if b.type == "text"), ""),
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
        thinking_tokens=(details.thinking_tokens or 0) if details else 0,
        call_cost=cost(usage.input_tokens, usage.output_tokens, usage.cache_read_input_tokens, usage.cache_creation_input_tokens),
        stop_reason=message.stop_reason,
        seconds=time.perf_counter() - start,
    )

def count_tokens(system: str, prompt: str) -> int:
    """How many input tokens this question would cost. Free, generates nothing,
    but needs the API key and the internet like a normal call."""
    result = _client.messages.count_tokens(
        model=settings.LLM_MODEL,
        system=system,
        messages=[{"role": "user", "content": prompt}],
    )
    return result.input_tokens

# private function
def _call_once(conn: sqlite3.Connection, request: Request, max_tokens: int = settings.LLM_MAX_TOKENS) -> Reply:
    """Asks the model and always saves the call, whether it worked or not"""
    try:
        reply = ask(request.system, request.prompt, max_tokens)
    except anthropic.APIError as error:
        db.log_call(conn, request, None, f"{type(error).__name__}: {error}")
        raise
    else:
        db.log_call(conn, request, reply, None)
        return reply

# for the whole program, with the retries
def call(conn: sqlite3.Connection, request: Request, max_tokens: int = settings.LLM_MAX_TOKENS) -> Reply:
    """Function runs a loop over model calls, loggs them and retries or stops"""
    """Raises ModelUnavailable if permanent error or too many attempts, or sleeps until the next try"""
    for attempt in range(1, settings.LLM_ATTEMPTS + 1):
        # in a normal case the model answers on the first attempt and a reply is returned 
        try:
            return _call_once(conn, request, max_tokens)
        except anthropic.APIError as error:
            if _is_temporary(error) == False or attempt >= settings.LLM_ATTEMPTS:
                raise ModelUnavailable(f"{type(error).__name__} after {attempt} attempt(s): {error}") from error            
            else:
                print(f"Model call failed (attempt {attempt}/{settings.LLM_ATTEMPTS}): "
                      f"{type(error).__name__}, retrying in {settings.LLM_WAIT} s")                
                time.sleep(settings.LLM_WAIT)


if __name__ == "__main__":
    import math
    import httpx2      # installed together with anthropic; used to build a fake connection error
    from sim import db
    from sim.db import Request

    def count_rows() -> int:
        return conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0]

    # --- 1. cost: no API call ---
    assert math.isclose(cost(1_000_000, 0, 0, 0), 0.10)
    assert math.isclose(cost(0, 1_000_000, 0, 0), 0.50)
    assert math.isclose(cost(36, 237, 0, 0), 0.0001221)
    assert cost(0, 0, 0, 0) == 0
    print("cost tests passed")

    conn = db.connect(":memory:")
    request = Request(
        purpose="test", agent=None, tick=None,
        system="You are Ana, 40, a careful mother in a small village. Answer in one sentence.",
        prompt="It is 7:00. What do you do first?",
    )

    # --- 2. a real call: answered and saved ---
    reply = call(conn, request)
    print(reply.text)
    assert reply.text and reply.input_tokens > 0
    assert 0 < reply.output_tokens <= settings.LLM_MAX_TOKENS
    row = conn.execute("SELECT * FROM llm_calls ORDER BY id DESC").fetchone()
    assert math.isclose(row["cost_usd"], reply.call_cost) and row["error"] is None
    assert count_rows() == 1

    # --- 2b. count_tokens: free, nothing is generated or saved ---
    from sim.prompts import PERSONALITIES, rules_text
    small = count_tokens(request.system, request.prompt)
    full = count_tokens(rules_text() + "\n\n" + PERSONALITIES["Ana"], request.prompt)
    print(f"tokens: test question {small}, full rules + Ana {full}")
    assert 0 < small < full
    assert count_rows() == 1                                  # not logged as a call

    # --- 3. _call_once: a failure is saved and raised as an API error ---
    real_model = settings.LLM_MODEL
    settings.LLM_MODEL = "no-such-model"
    try:
        _call_once(conn, request)
    except anthropic.APIError as error:
        print("_call_once failed as expected:", type(error).__name__)
    else:
        raise AssertionError("an unknown model should have failed")
    finally:
        settings.LLM_MODEL = real_model
    row = conn.execute("SELECT * FROM llm_calls ORDER BY id DESC").fetchone()
    assert row["error"].startswith("NotFoundError") and row["cost_usd"] is None
    assert count_rows() == 2

    # --- 4. call: a permanent error stops at once, without retrying ---
    settings.LLM_MODEL = "no-such-model"
    start = time.perf_counter()
    try:
        call(conn, request)
    except ModelUnavailable as error:
        print("call stopped as expected:", error)
    else:
        raise AssertionError("call should raise ModelUnavailable")
    finally:
        settings.LLM_MODEL = real_model
    assert time.perf_counter() - start < settings.LLM_WAIT   # no waiting happened
    assert count_rows() == 3                                  # exactly one attempt

    # --- 5. call: temporary errors are retried (no internet needed) ---
    # Replace _call_once with a fake for a moment. `call` looks the name up
    # each time it runs, so it uses the fake. The fake doesn't touch the API.
    real_call_once, real_wait = _call_once, settings.LLM_WAIT
    settings.LLM_WAIT = 0                                  # don't actually sleep
    fake_error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com"))
    attempts: list[int] = []

    def fails_twice(conn, request, max_tokens=0):
        attempts.append(1)
        if len(attempts) <= 2:
            raise fake_error
        return reply                                          # the real reply from test 2

    def always_fails(conn, request, max_tokens=0):
        attempts.append(1)
        raise fake_error

    try:
        _call_once = fails_twice
        assert call(conn, request) is reply
        assert len(attempts) == 3                             # 2 failures, then success

        attempts.clear()
        _call_once = always_fails
        try:
            call(conn, request)
        except ModelUnavailable as error:
            print("gave up as expected:", error)
        else:
            raise AssertionError("call should give up")
        assert len(attempts) == settings.LLM_ATTEMPTS         # tried exactly N times
    finally:
        _call_once, settings.LLM_WAIT = real_call_once, real_wait

    print("all llm tests passed")