"""The answers as one HTML page to read quickly: one card per block."""
from html import escape
from statistics import mean

STYLE = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1d1d1f;--soft:#6b6b70;--line:#dcdce0;--card:#f7f7f9;--good:#1a7f37;--bad:#c0362c;--mix:#9a6700}
@media(prefers-color-scheme:dark){:root{--bg:#17171a;--fg:#ececf0;--soft:#a0a0a8;--line:#38383e;--card:#202024;--good:#57c777;--bad:#ff8a7e;--mix:#e0ad3f}}
body{font:16px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg);max-width:900px;margin:0 auto;padding:24px 16px}
h1{font-size:1.5rem}h2{font-size:1.2rem;margin:0}section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:16px 0}
.score{font-size:1.8rem;font-weight:700}.soft{color:var(--soft);font-size:.9rem}.trait{border-top:1px solid var(--line);padding:10px 0}
.shown{color:var(--good)}.contradicted{color:var(--bad)}.mixed,.thrown{color:var(--mix)}.not{color:var(--soft)}
q{font-style:italic}b.label{white-space:nowrap}table{border-collapse:collapse;margin-top:8px}td{padding:3px 14px 3px 0}
"""


def average(answers: list[dict | None]) -> float | None:
    scores = [a["score"] for a in answers if a and a["score"] is not None]
    return mean(scores) if scores else None


def swap_result(agent: str, scores: dict[str, float | None]) -> tuple[bool, str]:
    """Own text highest, and at least 2 points above the average of the others.
    A text with too few visible traits has no score and isn't compared."""
    own, others = scores.get(agent), [s for name, s in scores.items() if name != agent and s is not None]
    if own is None or not others:
        return False, "not enough scores"
    ok = own > max(others) and own - mean(others) >= 2
    return ok, f"own text {own:g}, the others {mean(others):.1f} on average"


def page(run_name: str, cards: list[dict], cost: float) -> str:
    """cards: {block, text (the personality), names (trait -> name), answers, swaps (name -> answer), problems}"""
    passed, body = 0, []
    for card in cards:
        block, answers = card["block"], [a for a in card["answers"] if a]
        score = average(answers)
        scores = [a["score"] for a in answers if a["score"] is not None]
        ok, why = swap_result(block.agent, {n: a and a["score"] for n, a in card["swaps"].items()})
        passed += ok
        hours = block.lines[0][:5]
        body.append(f"<section><h2>{escape(block.agent)}, day {block.day}, {block.part}</h2>"
                    f"<p class='soft'>from {hours}, awake {block.awake_hours:g} h. {escape(card['text'])}</p>"
                    f"<p><span class='score'>{'no score' if score is None else f'{score:.1f}'}</span> of 10 "
                    f"<span class='soft'>the grades: {', '.join(map(str, scores)) or '-'}</span></p>")
        if answers:
            # show the grading closest to the average
            shown = min(answers, key=lambda a: abs((a["score"] if a["score"] is not None else 99) - (score or 0)))
            body.append(f"<p>{escape(shown['why'])}</p>")
            for t in shown["traits"]:
                time_ = block.lines[t["line"] - 1].split()[1] if t["label"] not in ("not seen", "thrown away") else ""
                all_labels = [next(x["label"] for x in a["traits"] if x["trait"] == t["trait"]) for a in answers]
                split = "" if len(set(all_labels)) == 1 else f" <span class='soft'>(all gradings: {', '.join(all_labels)})</span>"
                quote = f"<br><span class='soft'>{time_}</span> <q>{escape(t['quote'])}</q>" if time_ else ""
                body.append(f"<div class='trait'><b class='label {t['label'].split()[0]}'>{t['label']}</b> "
                            f"{escape(card['names'][t['trait']])}{split}<br>{escape(t['reason'])}{quote}</div>")
        rows = "".join(f"<tr><td>{escape(n)}{' (own)' if n == block.agent else ''}</td>"
                       f"<td>{'no score' if not a or a['score'] is None else a['score']}</td></tr>"
                       for n, a in card["swaps"].items())
        body.append(f"<div class='trait'><b class='label {'shown' if ok else 'contradicted'}'>Swap test "
                    f"{'passed' if ok else 'failed'}</b>: {why}<table>{rows}</table></div>")
        if card["problems"]:
            body.append(f"<p class='soft'>Problems left: {escape('; '.join(card['problems']))}</p>")
        body.append("</section>")
    return (f"<!DOCTYPE html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            f"<title>Judge: {escape(run_name)}</title><style>{STYLE}</style><h1>Judge: {escape(run_name)}</h1>"
            f"<p>Swap test: <b>{passed} of {len(cards)}</b> passed. Cost: ${cost:.2f}</p>"
            f"<p class='soft'>For each trait: does the quote really show what the label says?</p>{''.join(body)}</html>")
