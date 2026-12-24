"""What one agent knows and sees right now: the part of the prompt that changes every tick.

Only what the agent could really know: their own body and hands, what is at their own
place, who is there, what happened to them since their last turn, and what they heard.
"""
import math
import sqlite3
from datetime import timedelta

from sim import db, settings
from sim.action import Action
from sim.actions import GARDEN, HOUSE
from sim.agent import Agent
from sim.resources import PlotState, Storage
from sim.world import World

QUESTION = "What do you do now?"
ASLEEP_QUESTION = "You are asleep. Answer continue to keep sleeping, or wake."
STOPS_NOTE = "Anything but continue stops it with no result."

# what others see someone doing; {target} is filled in from the action
DOING = {
    "go":       "is walking to {target}",
    "pick":     "is picking berries",
    "eat":      "is eating {target}",
    "store":    "is putting {target} into storage",
    "take":     "is taking {target} from storage",
    "plant":    "is planting a seed",
    "harvest":  "is harvesting",
    "chop":     "is chopping wood",
    "add_wood": "is adding wood to the fire",
    "light":    "is lighting the fire",
    "talk":     "is talking",
    "give":     "is giving {target} to {to}",          # {to}: "you" for the receiver
    "rest":     "is resting",
}


# --- small helpers ---

def need_text(value: float) -> str:
    # A need with one decimal: 3 -> "3.0". The ends of the scale, "0" and "10", are shown only
    # when really reached: hunger 9.96 shows 9.9 (not yet starving), energy 0.04 shows 0.1.
    if value <= settings.NEED_MIN:
        return str(settings.NEED_MIN)
    if value >= settings.NEED_MAX:
        return str(settings.NEED_MAX)
    inside = min(settings.NEED_MAX - 0.1, max(settings.NEED_MIN + 0.1, value))
    return f"{inside:.1f}"


def clock_text(world: World, tick: int) -> str:
    # tick -> "14:30" on the village clock
    moment = world.clock.start_time + timedelta(seconds=tick * settings.TICK_SECONDS)
    return moment.strftime("%H:%M")


def day_clock_text(world: World, tick: int) -> str:
    # tick -> "Day 2 14:30": the day counted the same way as SimClock.day()
    moment = world.clock.start_time + timedelta(seconds=tick * settings.TICK_SECONDS)
    day = (moment.date() - world.clock.start_time.date()).days + 1
    return f"Day {day} {moment.strftime('%H:%M')}"


def items_text(storage: Storage) -> str:
    # "3 berries, 1 wood", or "empty". Item names stay exactly as the actions use them.
    parts = []
    for item in settings.STORAGE_ITEMS:
        count = storage.count(item)
        if count > 0:
            parts.append(f"{count} {item}")
    if not parts:
        return "empty"
    return ", ".join(parts)


def action_label(action: Action) -> str:
    # Action("store", "berries", 5) -> "store berries 5"; Action("chop") -> "chop";
    # Action("give", "berries", 3, "Mia") -> "give berries 3 to Mia"
    label = action.name
    if action.target:
        label += f" {action.target}"
    if action.name in ("store", "take", "add_wood", "give"):
        label += f" {action.amount}"
    if action.to:
        label += f" to {action.to}"
    return label


def section(title: str, lines: list[str], when_empty: str) -> str:
    if not lines:
        return f"{title}: {when_empty}"
    return f"{title}:\n" + "\n".join(f"- {line}" for line in lines)


# --- the parts, in the order they are shown ---

def time_line(world: World) -> str:
    part_of_day = "night" if world.clock.is_night() else "daytime"
    return f"Day {world.clock.day()}, {world.clock.now().strftime('%H:%M')}, {part_of_day}"


def place_line(agent: Agent) -> str:
    # The place changes only on arrival, so a walking agent is told where they still are.
    if agent.current is not None and agent.current.name == "go":
        return (f"You are walking from {agent.place} to {agent.current.target}. "
                f"Until you arrive, you are still at {agent.place}.")
    return f"You are at: {agent.place}"


def needs_line(agent: Agent) -> str:
    top = settings.NEED_MAX
    line = (f"Your needs: Hunger {need_text(agent.hunger)}/{top} ({top} = starving), "
            f"Energy {need_text(agent.energy)}/{top} ({top} = rested), "
            f"Social {need_text(agent.social)}/{top} ({top} = fulfilled)")
    if agent.hunger >= top:
        line += ". You are starving."
    return line


def hands_line(agent: Agent) -> str:
    if agent.carrying.total() == 0:
        return "In your hands: empty"
    return f"In your hands: {items_text(agent.carrying)} ({agent.carrying.space()} more fit)"


def doing_line(agent: Agent) -> str:
    if agent.current is None:
        return "Doing: nothing"
    done = agent.progress // 60
    total = math.ceil(agent.duration / 60)
    line = f"Doing: {action_label(agent.current)}, {done} of {total} min done"
    if agent.current.name == "talk":
        lines = "line" if agent.talk_lines == 1 else "lines"
        line += f", you have said {agent.talk_lines} {lines}"
    return f"{line}. {STOPS_NOTE}"


def since_last_turn(agent: Agent, world: World, conn: sqlite3.Connection) -> list[str]:
    # This agent's events since their previous decision (for a sleeper: the past hour).
    # Called before this tick is saved, so events of the current tick are not in the
    # database yet; they show up next turn.
    now = world.clock.ticks
    previous = conn.execute(
        "SELECT MAX(tick) FROM actions WHERE agent = ? AND tick < ?", (agent.name, now)
    ).fetchone()[0]
    if previous is None:
        previous = 0                    # never asked before: everything so far
    rows = conn.execute(
        "SELECT tick, kind, action, detail FROM events "
        "WHERE agent = ? AND tick >= ? AND tick < ? ORDER BY id",
        (agent.name, previous, now),
    ).fetchall()

    lines = []
    # the previous decision was made by the rule brain because the answer couldn't be read:
    # the agent must know a rule chose it, not that they chose it themselves
    fallback = conn.execute(
        "SELECT action, target, amount, to_agent FROM actions "
        "WHERE agent = ? AND tick = ? AND decided_by = 'fallback'",
        (agent.name, previous),
    ).fetchone()
    if fallback is not None:
        chosen = action_label(Action(fallback["action"], fallback["target"], fallback["amount"],
                                     fallback["to_agent"]))
        lines.append(f"{clock_text(world, previous)} Your answer could not be read; "
                     f"a rule chose {chosen} for you.")
    for row in rows:
        kind, name, detail = row["kind"], row["action"], row["detail"]
        if kind == "finished":
            text = f"{name}: {detail or 'done'}"
        elif kind == "impossible":
            text = f"{name}: not possible, {detail}"
        elif kind == "cancelled" and "chose" not in detail:
            text = f"{name}: stopped ({detail})"     # stopped without the agent choosing
        elif kind == "collapsed":
            text = "you collapsed from exhaustion and fell asleep"
        elif kind == "received":
            # detail "3 berries from Ana" -> "Ana gave you 3 berries" (names never contain " from ")
            what, _, giver = detail.rpartition(" from ")
            text = f"{giver} gave you {what}"
        else:
            continue                    # started, waiting, cancelled by own choice: the agent knows
        lines.append(f"{clock_text(world, row['tick'])} {text}")
    return lines


def what_you_see(agent: Agent, world: World) -> list[str]:
    # Only the agent's own place: nothing leaks from elsewhere.
    if agent.place == HOUSE:
        hearth = world.hearth
        fire = "burning" if hearth.burning else "out"
        return [f"Storage: {items_text(world.storage)}",
                f"Hearth: {fire}, {hearth.wood} wood"]
    bush = world.bushes.get(agent.place)
    if bush is not None:
        return [f"The bush has {bush.berries} berries (at most {settings.BUSH_MAX_BERRIES})"]
    if agent.place == GARDEN:
        lines = []
        for plot in world.plots:
            if plot.state == PlotState.EMPTY:
                state = "empty"
            elif plot.state == PlotState.PLANTED:
                hours = math.ceil((settings.GARDEN_GROW_SECONDS - plot.growth) / 3600)
                state = f"growing, ready in about {hours} h"
            else:
                state = f"ready to harvest: {items_text(plot.crop)}"
            lines.append(f"Plot {plot.number + 1}: {state}")
        return lines
    return []                           # forest: nothing to report


def describe_other(other: Agent, agent: Agent) -> str:
    # "Ben is chopping wood and looks very hungry"
    if other.dead:
        return f"{other.name} is dead"
    if other.asleep:
        doing = "is asleep"
    elif other.current is None:
        doing = "is doing nothing"
    else:
        to = "you" if other.current.to == agent.name else other.current.to
        doing = DOING[other.current.name].format(target=other.current.target, to=to)   # unused names are ignored

    looks = []
    if other.hunger >= settings.LOOKS_VERY_HUNGRY:
        looks.append("looks very hungry")
    if other.energy <= settings.LOOKS_EXHAUSTED:
        looks.append("looks exhausted")
    return " and ".join([f"{other.name} {doing}"] + looks)


def who_is_here(agent: Agent, world: World) -> list[str]:
    return [describe_other(other, agent) for other in world.agents
            if other is not agent and other.place == agent.place]


def recently_heard(agent: Agent, world: World, conn: sqlite3.Connection) -> list[str]:
    heard = db.recent_heard(conn, agent.name, world.clock.ticks)
    return [f'{speaker} ({clock_text(world, tick)}): "{text}"' for speaker, tick, text in heard]


# --- the notebook: its own prompt part, before the situation ---

NOTEBOOK_EMPTY = "Your notebook is empty."   # never "": the API refuses an empty block


def notebook_text(agent: Agent, world: World, conn: sqlite3.Connection) -> str:
    """The agent's notebook, oldest first. Changes only when the agent writes a note,
    so it is cached as its own prompt part."""
    notes = db.notebook(conn, agent.name)
    if not notes:
        return NOTEBOOK_EMPTY
    return "YOUR NOTEBOOK (oldest first):\n" + note_lines(world, notes)


def note_lines(world: World, notes: list[tuple[int, str, bool]]) -> str:
    # (tick, text, important) notes -> "- Day 1 14:30: text [important]", one per line
    return "\n".join(f"- {day_clock_text(world, tick)}: {text}" + (" [important]" if important else "")
                     for tick, text, important in notes)


# --- the whole text ---

def situation(agent: Agent, world: World, conn: sqlite3.Connection) -> str:
    """What the agent knows and sees right now; the part of the prompt that changes every tick."""
    news = since_last_turn(agent, world, conn)

    if agent.asleep:
        # short version: a sleeper sees nothing around them
        parts = [time_line(world), needs_line(agent)]
        if news:                        # e.g. "you collapsed", so they know why they're asleep
            parts.append(section("Since your last turn", news, ""))
        parts.append(ASLEEP_QUESTION)
        return "\n".join(parts)

    parts = [
        time_line(world),
        place_line(agent),
        needs_line(agent),
        hands_line(agent),
        doing_line(agent),
        "",
        section("Since your last turn", news, "nothing new"),
        section("What you see here", what_you_see(agent, world), "nothing to report"),
        section("Who is here", who_is_here(agent, world), "nobody else"),
        section("Recently heard", recently_heard(agent, world, conn), "nothing"),
        "",
        QUESTION,
    ]
    return "\n".join(parts)


if __name__ == "__main__":
    from sim.action import Decision
    from sim.actions import CONTINUE, Event, Message, body_rules, speak, step
    from sim.world import create_world

    tick = settings.TICK_SECONDS

    def fresh() -> tuple[World, sqlite3.Connection]:
        world = create_world()
        # start at noon, so the test gives the same result at any time of day
        world.clock.start_time = world.clock.start_time.replace(hour=12)
        conn = db.connect(":memory:")
        db.start_run(conn, world, name="test", brain="ai")      # saves tick 0
        return world, conn

    def save(world: World, conn: sqlite3.Connection, decisions=(), events=(), messages=()) -> None:
        # one tick happens: the clock moves on and the tick is saved, like in main.tick()
        world.clock.advance()
        db.save_tick(conn, world, list(decisions), list(events), list(messages))

    # --- a fresh world: Ana at the house sees storage, hearth and the others ---
    world, conn = fresh()
    ana, ben, vera, leo, mia = world.agents
    text = situation(ana, world, conn)
    print(text, "\n")
    assert text.startswith("Day 1, 12:00, daytime\nYou are at: house\n")
    assert "Hunger 3.0/10 (10 = starving), Energy 8.0/10 (10 = rested), Social 7.0/10 (10 = fulfilled)" in text
    assert "In your hands: empty" in text and "Doing: nothing" in text
    assert "Since your last turn: nothing new" in text
    assert "- Storage: 4 seeds\n- Hearth: burning, 3 wood" in text
    for name in ("Ben", "Vera", "Leo", "Mia"):
        assert f"- {name} is doing nothing" in text
    assert "Recently heard: nothing" in text
    assert text.endswith(QUESTION)

    # --- Ben in the forest: nothing leaks from other places ---
    ben.place = "forest"
    ben.carrying.add("berries", 3)
    ben.carrying.add("wood", 1)
    text = situation(ben, world, conn)
    assert "Storage" not in text and "Hearth" not in text and "seeds" not in text
    assert "Ana" not in text                      # nobody from the house
    assert "What you see here: nothing to report" in text
    assert "Who is here: nobody else" in text
    assert "In your hands: 3 berries, 1 wood (6 more fit)" in text

    # --- at a bush: the berry count ---
    leo.place = "north_bush"
    assert "The bush has 6 berries (at most 12)" in situation(leo, world, conn)

    # --- the garden: each plot ---
    mia.place = "garden"
    world.plots[1].plant()
    world.plots[1].growth = 6 * 3600
    text = situation(mia, world, conn)
    assert "- Plot 1: empty\n- Plot 2: growing, ready in about 18 h" in text

    # --- mid-chop: the progress line, with the "stops it" note ---
    ben.current, ben.progress, ben.duration = Action("chop"), 720, 1800
    assert ("Doing: chop, 12 of 30 min done. Anything but continue stops it with no result."
            in situation(ben, world, conn))

    # --- a failed choice saved as an event: the next text shows the reason ---
    decision = Decision(world.clock.ticks, "Ben", Action("light"), decided_by="ai")
    events = step(ben, Action("light"), world, tick)              # cancels chop, then impossible
    assert [event.kind for event in events] == ["cancelled", "impossible"]
    save(world, conn, [decision], events)
    text = situation(ben, world, conn)
    print(text, "\n")
    assert "- 12:00 light: not possible, the hearth is in the house" in text
    assert "chop" not in text                     # Ben chose to stop it: not news to him
    # ...and only once: after his next decision it's old news
    save(world, conn, [Decision(world.clock.ticks, "Ben", Action("continue"), decided_by="ai")])
    assert "Since your last turn: nothing new" in situation(ben, world, conn)

    # --- a fallback decision: next turn the agent learns a rule chose, not them ---
    save(world, conn, [Decision(world.clock.ticks, "Ben", Action("store", "wood", 3), decided_by="fallback")])
    text = situation(ben, world, conn)
    assert "- 12:01 Your answer could not be read; a rule chose store wood 3 for you." in text
    # ...only once, and an "ai" decision never shows it
    save(world, conn, [Decision(world.clock.ticks, "Ben", Action("continue"), decided_by="ai")])
    assert "could not be read" not in situation(ben, world, conn)

    # --- the needs: one decimal, the ends only when really reached ---
    for value, shown in ((0, "0"), (0.04, "0.1"), (0.2, "0.2"), (3, "3.0"), (5.5, "5.5"),
                         (9.6, "9.6"), (9.96, "9.9"), (10, "10"), (-0.5, "0"), (10.5, "10")):
        assert need_text(value) == shown, (value, need_text(value))
    ben.hunger = 10
    assert "Hunger 10/10 (10 = starving), " in situation(ben, world, conn)
    assert "You are starving." in situation(ben, world, conn)
    ben.hunger = 9.96
    assert "Hunger 9.9/10 (10 = starving), " in situation(ben, world, conn)
    assert "You are starving." not in situation(ben, world, conn)

    # --- walking: still at the old place until arrival; a standing agent sees only the place ---
    world, conn = fresh()
    ana, ben = world.agents[0], world.agents[1]
    step(ana, Action("go", "north_bush"), world, tick)
    walking = "You are walking from house to north_bush. Until you arrive, you are still at house."
    text = situation(ana, world, conn)
    assert text.startswith(f"Day 1, 12:00, daytime\n{walking}\nYour needs: ")
    assert "You are at:" not in text and "Doing: go north_bush, " in text
    assert "- Storage: 4 seeds" in text                          # and still sees the house
    while ana.current is not None:                               # walks until she arrives
        step(ana, Action(CONTINUE), world, tick)
    text = situation(ana, world, conn)
    assert "\nYou are at: north_bush\n" in text and "You are walking" not in text
    step(ben, Action("chop"), world, tick)                       # not possible here: he stands still
    assert "\nYou are at: house\n" in situation(ben, world, conn)
    step(ben, Action("rest"), world, tick)                       # busy, but not walking
    text = situation(ben, world, conn)
    assert "\nYou are at: house\n" in text and "You are walking" not in text

    # --- a dead and a sleeping agent at the same place ---
    world, conn = fresh()
    ana, ben, vera, leo, mia = world.agents
    vera.asleep, vera.hunger = True, 9
    mia.dead, mia.hunger = True, 10
    leo.energy = 1.5
    text = situation(ana, world, conn)
    assert "- Vera is asleep and looks very hungry" in text
    assert "- Mia is dead\n" in text              # nothing else about the dead
    assert "- Leo is doing nothing and looks exhausted" in text

    # --- Ana doing talk: everyone here sees that she's talking ---
    step(ana, Action("talk"), world, tick)
    assert "- Ana is talking" in situation(ben, world, conn)
    assert "Ana is talking" in situation(leo, world, conn)
    assert "Doing: talk, 0 of 10 min done, you have said 0 lines." in situation(ana, world, conn)
    ana.talk_lines = 1
    assert "Doing: talk, 0 of 10 min done, you have said 1 line." in situation(ana, world, conn)

    # --- the other side of a finished conversation sees that it ended ---
    save(world, conn, events=[Event(world.clock.seconds(), "Ben", "finished", "talk", "with Ana")])
    assert "- 12:00 talk: with Ana" in situation(ben, world, conn)

    # --- heard lines saved with save_tick: with their times, oldest first ---
    for _ in range(3):
        save(world, conn)                                         # a minute and a half passes
    lines = [Message(world.clock.ticks, "Vera", ["Ana"], "The north bush is full."),
             Message(world.clock.ticks, "Leo", ["Ana"], "I'm going to the forest.")]
    save(world, conn, messages=lines)
    save(world, conn, messages=[Message(world.clock.ticks, "Mia", ["Ana"], "I'm hungry!")])
    text = situation(ana, world, conn)
    print(text, "\n")
    assert ('Recently heard:\n'
            '- Vera (12:02): "The north bush is full."\n'
            '- Leo (12:02): "I\'m going to the forest."\n'
            '- Mia (12:02): "I\'m hungry!"') in text
    assert "Recently heard: nothing" in situation(ben, world, conn)   # not said to Ben

    # --- a sleeping agent: the short version ---
    ben.asleep = True
    text = situation(ben, world, conn)
    print(text, "\n")
    assert text.startswith("Day 1, 12:0")
    assert "Your needs: Hunger 3.0/10" in text
    assert text.endswith(ASLEEP_QUESTION)
    for hidden in ("You are at", "You are walking", "In your hands", "Who is here", "Storage", "Recently heard", QUESTION):
        assert hidden not in text

    # --- collapsing: the sleeper's short version says why ---
    world, conn = fresh()
    leo = world.agents[3]
    leo.place = "forest"
    decision = Decision(world.clock.ticks, "Leo", Action("chop"), decided_by="ai")
    events = step(leo, Action("chop"), world, tick)
    save(world, conn, [decision], events)
    leo.energy = 0
    events = body_rules(leo, world)                               # cancelled + collapsed
    save(world, conn, events=events)
    text = situation(leo, world, conn)
    print(text)
    assert "chop: stopped (collapsed)" in text
    assert "you collapsed from exhaustion and fell asleep" in text
    assert text.endswith(ASLEEP_QUESTION)

    # --- a sleeper who answers "sleep" again: counted as continue, so nothing is reported next turn ---
    world, conn = fresh()
    leo = world.agents[3]
    events = step(leo, Action("sleep"), world, tick)              # falls asleep
    save(world, conn, [Decision(world.clock.ticks, "Leo", Action("sleep"), decided_by="ai")], events)
    events = step(leo, Action("sleep"), world, tick)              # already asleep: continue
    assert events == [] and leo.asleep
    save(world, conn, [Decision(world.clock.ticks, "Leo", Action("sleep"), decided_by="ai")], events)
    text = situation(leo, world, conn)
    assert "not possible" not in text and "sleep:" not in text, text
    assert text.endswith(ASLEEP_QUESTION)
    row = conn.execute("SELECT action FROM actions WHERE agent = 'Leo' ORDER BY id DESC").fetchone()
    assert row["action"] == "sleep"                               # the decision keeps what was answered

    # --- the notebook: empty text, then notes with day and time, oldest first ---
    world, conn = fresh()                                       # starts Day 1 12:00
    ana, ben = world.agents[0], world.agents[1]
    assert notebook_text(ana, world, conn) == NOTEBOOK_EMPTY
    after_midnight = 13 * 3600 // tick                          # Day 2 01:00
    save(world, conn, [Decision(0, "Ana", Action("rest"), "ai", remember="Storage has only seeds.",
                                important=True)])
    save(world, conn, [Decision(after_midnight, "Ana", Action("rest"), "ai",
                                remember="Leo took the last berries.")])
    text = notebook_text(ana, world, conn)
    print(text, "\n")
    assert text == ("YOUR NOTEBOOK (oldest first):\n"
                    "- Day 1 12:00: Storage has only seeds. [important]\n"
                    "- Day 2 01:00: Leo took the last berries.")
    assert notebook_text(ben, world, conn) == NOTEBOOK_EMPTY    # Ana's notes are hers only

    # --- give: what the giver, the receiver and the others see, during and after ---
    world, conn = fresh()                                        # everyone at the house, 12:00
    ana, ben, vera, leo, mia = world.agents
    ana.carrying.add("berries", 5)
    give = Action("give", "berries", 3, "Mia")
    assert action_label(give) == "give berries 3 to Mia"

    def turn(*chosen: tuple[Agent, Action]) -> None:
        # one tick like main.tick(): each agent decides and steps, then the tick is saved
        decisions, events = [], []
        for agent, action in chosen:
            decisions.append(Decision(world.clock.ticks, agent.name, action, decided_by="ai"))
            events += step(agent, action, world, tick)
        save(world, conn, decisions, events)

    turn((ana, give), (mia, Action("rest")))                     # tick 0: the give starts
    assert "- Ana is giving berries to Mia" in situation(ben, world, conn)        # others: her name
    assert "- Ana is giving berries to you" in situation(mia, world, conn)        # the receiver: "you"
    assert "Doing: give berries 3 to Mia, 0 of 1 min done." in situation(ana, world, conn)
    turn((ana, Action(CONTINUE)), (mia, Action(CONTINUE)))       # tick 1: it finishes
    ana_text, mia_text = situation(ana, world, conn), situation(mia, world, conn)
    print(mia_text, "\n")
    assert "- 12:00 give: 3 berries to Mia" in ana_text and "gave you" not in ana_text
    assert "- 12:00 Ana gave you 3 berries" in mia_text and "In your hands: 3 berries" in mia_text
    assert "Doing: rest" in mia_text                             # receiving didn't stop her rest
    assert "gave you" not in situation(ben, world, conn)        # only the receiver is told
    turn((ana, Action(CONTINUE)), (mia, Action(CONTINUE)))       # one more turn: old news
    assert "gave you" not in situation(mia, world, conn)

    # nothing moved: the giver learns why, the receiver is told nothing
    turn((ana, give), (mia, Action(CONTINUE)))
    mia.place = "garden"
    turn((ana, Action(CONTINUE)), (mia, Action(CONTINUE)))
    assert "give: nothing given, Mia left" in situation(ana, world, conn)
    assert "gave you" not in situation(mia, world, conn)

    # --- the biggest prompt possible ---
    # Every part at its largest at the same time. Some of these can't all happen in the
    # same turn (e.g. a failed choice while still busy eating), so this is a little
    # bigger than any real turn: an upper bound for size and cost.
    from sim.clock import SECONDS_PER_DAY

    world, conn = fresh()
    ana, ben, vera, leo, mia = world.agents
    last_tick = settings.SIM_DAYS * SECONDS_PER_DAY // tick - 1   # the run's last turn
    world.clock.ticks = last_tick - 1                             # Ben's previous turn

    # the garden says the most: 4 plot lines, all ready (more than storage + hearth)
    for plot in world.plots:
        plot.plant()
        plot.update(settings.GARDEN_GROW_SECONDS)
    for agent in world.agents:
        agent.place = "garden"

    # Ben: every need at the top, starving, hands full of every item, busy with
    # the longest progress line possible in the garden
    ben.hunger = ben.energy = ben.social = settings.NEED_MAX
    for item, count in (("berries", 1), ("vegetables", 1), ("seeds", 1), ("wood", 7)):
        ben.carrying.add(item, count)
    ben.current, ben.progress, ben.duration = Action("eat", "vegetables"), 270, settings.EAT_SECONDS

    # everyone else: awake, walking to the farthest-sounding bush, very hungry and exhausted
    for other in (ana, vera, leo, mia):
        other.current, other.progress, other.duration = Action("go", "north_bush"), 30, 495
        other.hunger, other.energy = 9, 1

    # since his last turn: a conversation that ended and a failed choice
    previous = Decision(world.clock.ticks, "Ben", Action("store", "wood", 7), decided_by="ai")
    events = [Event(world.clock.seconds(), "Ben", "finished", "talk", "with Vera"),
              Event(world.clock.seconds(), "Ben", "impossible", "store", "the storage is in the house")]

    # heard: more than the limit, every line at full length, natural words (they cost
    # more tokens than repeated letters would)
    long_line = ("The north bush is full of berries again, the fire needs more wood before the "
                 "night comes, and somebody has to check the garden and bring the seeds back home. ") * 2
    messages = []
    for _ in range(settings.HEARD_MAX_LINES + 2):               # all said on Ben's previous turn
        messages.append(speak(vera, long_line, world))           # cut to SAY_MAX_CHARS by speak()
    save(world, conn, [previous], events, messages)              # now at last_tick
    assert world.clock.ticks == last_tick and not world.clock.is_finished()

    text = situation(ben, world, conn)
    print(text, "\n")

    # every part is at its biggest
    assert "You are starving." in text
    assert "Doing: eat vegetables, 4 of 5 min done." in text
    assert "(0 more fit)" in text
    assert text.count("- Plot ") == settings.GARDEN_PLOTS
    assert text.count("ready to harvest") == settings.GARDEN_PLOTS
    assert text.count("is walking to north_bush and looks very hungry and looks exhausted") == 4
    assert f"- {clock_text(world, last_tick - 1)} talk: with Vera" in text
    assert "store: not possible, the storage is in the house" in text
    heard = [line for line in text.splitlines() if line.startswith("- Vera (")]
    assert len(heard) == settings.HEARD_MAX_LINES                # the limit, not all 12
    assert all(len(line.split('"')[1]) == settings.SAY_MAX_CHARS for line in heard)
    print(f"biggest situation: {len(text)} characters, {len(text.splitlines())} lines")

    # its size in tokens, with the system prompt it is sent with (needs the internet)
    from sim.llm import count_tokens
    from sim.prompts import PERSONALITIES, rules_text
    longest = max(PERSONALITIES.values(), key=len)
    system = [rules_text(), longest]
    tokens = count_tokens(system, [text])
    rules_only = count_tokens(system, [QUESTION])
    cost = tokens * settings.LLM_PRICE_INPUT / 1_000_000
    print(f"biggest prompt: {tokens} input tokens "
          f"(system ~{rules_only}, situation ~{tokens - rules_only}), "
          f"${cost:.6f} per call without caching")
    assert tokens > rules_only

    print("\nall situation tests passed")
