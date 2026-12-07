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
_client = anthropic.Anthropic() # _ to show that the variable is private to only this file 
# __word__ is reserved for Pythons own special names: __init__, __main__

# a function that takes in 4 token counts and returns the total call cost in dollars 
def cost(input_tokens: int, output: int, cache_read: int, cache_write: int) -> float:
    total = input_tokens * settings.LLM_PRICE_INPUT + output * settings.LLM_PRICE_OUTPUT + cache_read * settings.LLM_PRICE_CACHE_READ + cache_write * settings.LLM_PRICE_CACHE_WRITE
    return total / 1000000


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

def call(conn: sqlite3.Connection, request: Request, max_tokens: int = settings.LLM_MAX_TOKENS) -> Reply:
    """Asks the model and always saves the call, whether it worked or not"""
    try:
       reply = ask(request.system, request.prompt, max_tokens)
    except anthropic.APIError as error:
        db.log_call(conn, request, None, f"{type(error).__name__}: {error}")
        raise
    else:
        db.log_call(conn, request, reply, None)
        return reply
    

if __name__ == "__main__":
    import math
    from sim import db
    from sim.db import Request

    # --- cost: no API call, always the same result ---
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
    
    # --- a real call: answered and saved ---
    reply = call(conn, request)
    print(reply.text)
    print(reply)
    assert reply.text
    assert reply.input_tokens > 0
    assert 0 < reply.output_tokens <= settings.LLM_MAX_TOKENS

    rows = conn.execute("SELECT * FROM llm_calls ORDER BY id").fetchall()
    assert len(rows) == 1
    assert math.isclose(rows[0]["cost_usd"], reply.call_cost)
    assert rows[0]["response"] == reply.text
    assert rows[0]["error"] is None
    
        # --- a failed call: the error is saved and still raised ---
    real_model = settings.LLM_MODEL
    settings.LLM_MODEL = "no-such-model"        # always rejected, nothing is generated
    try:
        call(conn, request)
    except anthropic.APIError as error:
        print("failed as expected:", type(error).__name__)
    else:
        raise AssertionError("an unknown model should have failed")
    finally:
        settings.LLM_MODEL = real_model         # always put the real model back

    rows = conn.execute("SELECT * FROM llm_calls ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[1]["error"] is not None
    assert rows[1]["cost_usd"] is None and rows[1]["response"] is None
    print("saved error:", rows[1]["error"])

    print("all llm tests passed")   