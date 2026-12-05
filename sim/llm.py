import anthropic
import time

from sim import settings
from dotenv import load_dotenv
from dataclasses import dataclass

# only class that talks to the model directly
# in Java called an adapter, single class that wrapps an outside library

load_dotenv()
__client__ = anthropic.Anthropic() # __ to show that the variable is private to only this file 

@dataclass
class Reply:
    text: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    thinking_tokens: int
    seconds: float # how long the call took

def ask (system: str, prompt: str, max_token: int = settings.LLM_MAX_TOKENS):
    # send the question with system (personality) and prompt and get one answer in return

    start = time.perf_counter()

    message = __client__.messages.create(

        model= settings.LLM_MODEL,
        max_tokens= max_token,
        system= system,
        messages=[{"role": "user", "content": prompt}]
    )

    usage = message.usage
    return Reply(
        text=next(b.text for b in message.content if b.type == "text"),
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens,
        cache_write_tokens=usage.cache_creation_input_tokens,
        thinking_tokens=usage.output_tokens_details.thinking_tokens,
        seconds=time.perf_counter() - start
    )

if __name__ == "__main__":
    reply = ask("You are Annna, a mother of 4 kids.", "What are you doing this afternoon?")
    print(reply.text)
    print(reply)
    assert reply.output_tokens > 0 and reply.output_tokens < settings.LLM_MAX_TOKENS
    assert reply.input_tokens > 0
    print(reply.thinking_tokens)
    print("all llm tests passed")



