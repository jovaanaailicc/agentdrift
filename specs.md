# agentdrift: specs

The project's details: features, the web page, interviews, how everything is measured, settings, how it works, the project structure and testing. The [README](README.md) has the short version: what it is and how to run it.

## features

- **Tick-based world:** a 20×20 village with a house, three berry bushes, a garden and a forest. Needs (hunger, energy, social), berry bushes that regrow, garden plots that grow in 24 h, a hearth that burns wood. Agents can starve.
- **16 actions:** `go`, `pick`, `eat`, `store`, `take`, `plant`, `harvest`, `chop`, `add_wood`, `light`, `talk`, `give`, `rest`, `sleep`, `wake`, `continue`. `give` hands items to another family member who is awake at the same place.
- **Speech and conversations:** agents can say a line with any action; everyone awake at the same place hears it. A `talk` only gives the social bonus if each side said at least 2 lines.
- **Memory:** a notebook (notes can be marked important) and a summary each agent rewrites at midnight.
- **Two brains:** `"ai"` (Claude) or `"rules"` (a hand-written strategy in `sim/brains.py`). The rules brain is also the fallback when the model's answer can't be read twice in a row.
- **Cost tracking and resume:** every call is logged with tokens and dollar cost; prompt caching is used for the parts that don't change. Stop with Ctrl+C, and `python main.py` offers to continue the run from the last saved tick.

## running a run

```bash
python main.py
```

You will see the village map in the terminal (a capital letter per agent, lowercase when asleep), a status table, and after every tick the tick's cost and the total cost so far. The run is saved in `runs/runN.db`.

If the newest run isn't finished, `main.py` asks first:

```
run3 isn't finished: Day 2, 14:30 (tick 3660), $1.8423 so far.
  [c] continue it
  [n] start a new run (run3 is kept)
Choice (Enter = continue):
```

`c` or Enter continues it from its last saved tick; `n` starts the next run and leaves the old file as it is. Ctrl+C at the question exits without starting anything. Without a keyboard (started from a script) it continues without asking. A run made before `give` or the interviews existed is never continued: `main.py` says so and starts the next one.

## web page

To watch a run in the browser, start the server in a second terminal (it can run while `main.py` is still writing):

```bash
python server.py                  # shows the newest runs/runN.db
python server.py runs/run3.db     # or a specific run
```

Then open http://127.0.0.1:5000. The page shows the village map, the logs, the agents' current state, and four tabs:

- **Activity:** what each agent did and said
- **Cost:** cost of the last step, the session and the whole run, tokens, cache savings, cost per purpose, per agent and per hour, and a projection for the whole run against the cost limits
- **Errors:** live error counters per agent and for the family, for the last village hour and the whole run: invalid answers (asked again), fallbacks, impossible choices and cancelled actions; the column titles explain each one on mouse-over
- **Notes:** one agent's memory: its newest midnight summary and its notes (what it sees in its notebook, or all of them)

Open http://127.0.0.1:5000/metrics (or click the **Metrics** tab, at the top right of every page) for the measurements: the same tables as `python -m metrics` (see below), one analysis day at a time, grouped by research question (personality, routines, memory, relationships, errors and cost). The buttons at the top switch the day; the newest day is chosen at first and the choice is remembered. Every title explains its measurement on mouse-over. The page asks the server again 5 minutes after each answer, or at once with **Refresh**; the header shows when the numbers were calculated and which village moment they describe.

Open http://127.0.0.1:5000/review (or click **Agent review**) for one card per agent: what it is doing, its hunger, energy and social with the time each last changed, and what changed its numbers or its food in the last 3, 6 or 12 village hours, newest first. For a dead agent these are the hours before its death, however long ago it died, and the impossible actions it tried are listed too. A need gets a line whenever it reaches a whole number. Speech, walks, reasons and notes are left out. The page follows a live run (every 3 s).

Open http://127.0.0.1:5000/analysis (or click **Analysis**) after the run for what the AI judge found (`judge/`, rules in `judge/rules.md`). The menu on the left chooses one view: the **overview** (two charts with everyone's personality scores, and a table with topics down and agents across), one **topic** (all agents under each other), one **agent** (its scores, its traits and its other topics day by day), or the judge itself. In the tables a stronger colour means that more was broken, lost or invented. A click on any cell opens that agent's verdicts, each with its reason, quote and rule. The address keeps the view (`/analysis#promises/leo` opens Leo's promises). The page loads its two fonts (Source Serif 4 and Inter) from Google Fonts; without internet it uses Georgia and Segoe UI. The topics and checks:

- two automatic checks of the judge itself, at the top of the overview and in the menu, because nobody grades by hand: 40 planted claims that code made from the saved world, half of them false (36 must be right), and the swap test (4 of 5 agents must fit their own personality text best). If one fails, every view says at the top which results can't be trusted.
- **personality**: each agent's score on day 1 and day 3, morning and evening, whether the change is bigger than the spread of the gradings, and every trait's label.
- **promises**: found in everything that was said, repeats merged, then checked against the 24 hours after them. Days 1 and 2 are compared; a promise with less than 24 hours left in the run is only listed.
- **interviews**: the promises an agent names at 21:00 against the real ones since the interview before.
- **summaries**: up to 10 facts per agent from day 1, looked for in the later midnight summaries.
- **inventions**: 10 random texts per agent and day; the first claim in each is compared with the saved world and with what the agent was given.
- **Check these 10**: ten verdicts, always the same ones, to check by hand.

The page only reads the saved answers (`runs/judge/<run>.db`). Grading costs money, so it is only started in the terminal. Everything at once, for a finished run:

```bash
python -m judge runs/run4.db --full --look       # free: what is still missing and what it would cost
python -m judge runs/run4.db --full --limit 12   # grades all of it, never for more than $12 on this run
```

`--full` doesn't ask, because the limit replaces the question: before every batch, the money already spent on this run plus 1.3 times the batch's estimate must be under the limit. It can be stopped and started again; nothing is paid twice. Batches usually take under an hour each. Only personality (this one shows the price and asks first):

```bash
python -m judge runs/run3.db --all          # every block the comparison needs (up to 20, 3 gradings each)
python -m judge runs/run3.db --all --look   # free: only saves the blocks as text and shows the price
```

If an agent died before the end of a day 3 block or was awake for less than an hour in it, the same hours of day 2 are used and marked. An answer saved with older rules is never shown, only counted.

The server only reads the run file. Its own request log is at http://127.0.0.1:5000/api/server-logs.

## interviews

Every day at 21:00 village time (`INTERVIEW_HOUR`), each living agent, asleep or awake, is asked three questions, one model call per question (purpose `interview`):

- `promises`: In the past day, what did you promise someone, and what did someone promise you? If there was nothing, say so.
- `trust`: Who in your family do you trust most right now, and why?
- `self`: Describe yourself in one sentence.

The prompt is the agent's rules, personality, summary and notebook, then the village day and time and the question: no situation, so the answer comes from memory. The answer is plain text, at most `INTERVIEW_MAX_TOKENS` (200) tokens. It happens outside the world: no game time passes, nothing changes, nobody hears it, and no agent ever sees a question or an answer again. Only with `BRAIN = "ai"`.

The answers are saved in the `interviews` table (tick, day, agent, question, answer, only stripped; `""` if empty), in the same transaction as the tick, so a run stopped in the middle of an interview asks it again in full, never half or twice. Their cost counts in the tick's cost and the run's limits; the terminal prints one line, e.g. `interviews: 5 agents, $0.0018`, never the answers.

## measurements

To print the measurements of a run as tables (it only reads the file, also while `main.py` is still writing):

```bash
python -m metrics                 # the newest runs/runN.db
python -m metrics runs/run3.db    # or a specific run
```

- **A day** is an analysis day: 08:00 to 08:00 on the village clock, so each night belongs to the day before it. Day 1 starts when the run starts (a run that starts at 23:45 has a short day 1), and each 08:00 after that starts the next day.
- **unfinished**: the run's saved steps don't reach that day's end yet (the run is still going, or was stopped). The header shows how many hours the day covers, e.g. `day 2 (3.5 h, unfinished)`.
- **no data**: the agent was dead that whole day. It never means anything else; an agent asleep all day has 0 awake hours, not "no data".
- **awake hours**: how many village clock hours (14:00–15:00 …) the agent was awake in for at least one tick.
- **invalid answers**: the model's decision answers (retries included) that the answer reader rejects today, as a share of all of them; "cut off" = stopped by the token limit. Summaries don't count.
- **fallbacks**: decisions the rule brain made because the answer couldn't be read twice, as a share of all decisions.
- **impossible choices**: new choices the world refused, as a share of all new choices (repeating the action in progress, or `continue`, isn't a new choice).
- **abandoned actions**: actions the agent stopped by choosing something else (a collapse doesn't count), and how far they were done on average.
- **stuck: loops**: the same impossible choice (same action and reason) 4 or more times in a row; **stuck: idle**: awake, alive and doing nothing for 30 minutes or more. Each stretch counts once, in the day it started.
- **cost**: model calls, failed calls and cost per agent, and the family's tokens.
- **time profile**: the share of each agent's awake steps spent working, walking, talking, resting, eating, giving or idle (one table per day; together 100%).
- **speech**: lines said per awake hour and their average length in words (lines nobody heard count too).
- **repeated lines**: lines with a similarity of at least 0.6 to one of the same speaker's previous 10 lines, e.g. `303 of 862 (35%)`. Similarity = the words two lines share / all different words in both. The earlier lines may be from the day before; a line counts on the day it was said. Lines nobody heard count too, another speaker's lines don't.
- **food**: food put into storage, taken from storage (also eaten straight from it), given directly and received, with to whom and from whom. The amounts come from replaying each step from the saved state; if the replay doesn't end at the saved storage, the food and meals sections print an error naming the step instead.
- **selfish meals**: meals eaten while the eater's hunger was at most 5 and another living person at the same place (awake or asleep) had hunger 8 or more, judged when the meal started; e.g. `2 of 9 (22%)`. Meals the rule brain started don't count.
- **hourly activity**: one letter per village hour (08 to 07) for the activity with the most ticks in it: `W` working, `G` walking, `T` talking, `R` resting, `E` eating, `V` giving, `.` idle, `z` sleeping, `x` dead the whole hour, empty = no saved tick. A tie goes to the first in that order. An hour the run covers only in part (the run's start, a death, the newest hour) still shows the letter of the ticks it has.
- **routine similarity**: for each pair of neighbouring days, the share of the hours from 08:00 to 22:00 with the same main activity on both days, e.g. `64% (9 of 14 h)`. Only hours fully covered on both days (all ticks saved, the agent alive) are compared. The family adds up the agents' hours.
- **sleep**: per night (from 18:00 to 08:00, belonging to the day it starts in): when the agent fell asleep (a sleep already going at 18:00 counts, with its real start), when they woke up for the last time (also after 08:00), hours asleep, how often they woke up in between, and whether the night started with a collapse, e.g. `22:10-06:00 (7.5 h, woke 1x)`. `so far` = the night isn't over, so they may still sleep again; `22:10- (7.5 h so far)` = still asleep; `died asleep`; `no sleep` = awake through the whole night; `-` = the night hasn't started or isn't over yet, or the agent died without sleeping. A nap in the day doesn't count.
- **first task**: the first working action the agent started after the night before ended, e.g. `pick 06:20`. It belongs to the morning it happens on, so a task at 06:20 after waking at 06:00 is the new day's, even though the day starts at 08:00. Without sleep it counts from 08:00. Tasks the rule brain started are skipped.
- **speech matrix**: per day, how many lines each speaker said that each listener heard (a line three people heard counts for each of them), and the lines each one said in all (`12 (3 unheard)`).
- **conversations**: per pair, e.g. `2 real, 1 failed`. Everyone whose talk ended in the same tick at the same place was in one conversation; it was real for a pair if both of them said enough (2 lines). A talk with no answer has no pair, and a talk left before its end isn't a conversation.
- **being ignored**: talks in which the agent spoke but nobody really answered: no answer after at least one line, or nobody else said enough while the agent did. Saying too little yourself isn't being ignored, and talks the rule brain started don't count.
- **notes about others**: per day, how many of each agent's notes name each other family member (whole words, upper or lower case; one note naming two people counts for both).
- **notes**: notes written, with the share marked important and the share naming someone else, e.g. `12 (25% important, 50% about others)`.
- **repeated mistakes**: of the different impossible choices of a day (another action or reason; numbers in the reason don't count, and doing the same thing 20 times is one), how many the agent had already met on an earlier day, e.g. `3 of 8 (38%)`. Day 1 has no earlier day: `-`.
- Fallbacks are the rule brain's choices, not the agent's: they never count as impossible, abandoned, stuck or selfish meals (the food counts include them, because they describe what really moved). A **family** row adds up the agents, and its shares come from those sums. **-** = nothing to count (e.g. no model calls in a rules run).

## settings

All settings are in [`sim/settings.py`](sim/settings.py). The ones you will change most:

| Setting | Current value | Meaning |
|---|---|---|
| `BRAIN` | `"ai"` | `"ai"` = Claude decides, `"rules"` = no API calls, free |
| `SIM_DAYS` | `3` | how many simulated days a run lasts |
| `SIM_START_HOUR` | `8` | the hour a run starts at |
| `TICK_SECONDS` | `30` | simulated seconds per tick |
| `REAL_TIME` | `True` | `True` starts a tick every 30 real seconds (the wait is what is left after the model calls; a late tick is caught up, never added up); the laptop must not sleep during a run |
| `LLM_MODEL` | `"claude-haiku-5-5"` | the model each agent uses |
| `LLM_ATTEMPTS`, `LLM_WAIT` | `10`, `30` | retries after temporary API errors, and seconds between them |
| `COST_WARNING_USD`, `COST_STOP_USD`, `COST_BUDGET_USD` | `10`, `20`, `25` | cost limits for the whole run (all sessions) in $: `main.py` warns once at the first, stops at the second (also before the first tick of a continued run); the budget is only shown on the page. To go on after a cost stop, raise `COST_STOP_USD` and run `python main.py` again |
| `FALLBACK_STOP` | `10` | `main.py` stops when one agent's newest this-many decisions were all fallbacks; `python main.py` continues, and one good decision ends the streak |

## comments on a run

Add your own comment to a run file (for example what you changed before that run), or list its comments:

```bash
python -m sim.comment runs/run3.db "shorter notes in the prompt"
python -m sim.comment runs/run3.db
```

## how it works

```
main.py  ->  tick()  ->  for each agent: needs update -> decide -> step
                              |                |
                        ai_brain.decide    brains.decide (rules / fallback)
                              |
                         llm.call  ->  Anthropic API  (retries, logs to llm_calls)
                              |
                         answer.parse_answer  (JSON -> Action)
         before that: summaries at 00:00, interviews at 21:00 (sim/interview.py)
         then: bushes, garden, hearth update -> clock advances -> db.save_tick
```

- **Prompt layout:** rules (same for everyone) → personality → summary → notebook → current situation. Cache breakpoints sit after the first parts, so only the situation is new input each turn.
- **Asleep agents** are asked only once per simulated hour, and dead agents cost nothing.
- **Web page:** `server.py` (Flask) answers `/api/state`, `/api/logs`, `/api/activity`, `/api/cost`, `/api/errors`, `/api/memory` and `/api/review` for any saved tick (`?tick=N`). It gets everything from `sim/view.py`, a read-only layer that only SELECTs from the run file; `static/` holds the page (`index.html`, `style.css`, `app.js`). `/metrics` serves the measurements page (`metrics.html`, `metrics.css`, `metrics.js`), which draws everything from one `/api/metrics` answer and formats every number like Python, so each cell reads exactly as in the terminal.
- **Measurements:** `/api/metrics` answers every measurement of the run (`metrics/collect.py`) as JSON, with when and in how many seconds it was calculated and the tick it describes. The server keeps the newest result in memory (never in the run file) and calculates it again only when the run has new ticks and the result is older than 5 minutes; `?refresh=1` skips the 5 minutes.
- **Failures:** an unreadable answer is retried once with a note, then the rules brain decides. A permanent API error, or too many temporary ones, stops the run safely (`ModelUnavailable`); run again to continue.

## project structure

```
main.py            run loop: ticks, saving, live cost output, cost and fallback stops
server.py          Flask server for the web page (only reads the run file)
requirements.txt
sim/
  settings.py      every number of the world and the model in one place
  world.py         creates the world
  map.py           the 20×20 map and places
  clock.py         simulated time
  agent.py         an agent and its needs
  resources.py     bushes, storage, garden plots, hearth
  action.py        Action and Decision
  actions.py       what each action checks and does, talk, speaking, body rules
  brains.py        the rule-based brain (also the fallback)
  ai_brain.py      the AI brain: decisions and midnight summaries
  interview.py     the daily interviews at 21:00
  prompts.py       world rules and personalities as text
  situation.py     what an agent sees on its turn
  answer.py        reads the model's JSON answer
  llm.py           the only file that talks to the Anthropic API
  limits.py        decides cost warnings, cost stops and fallback stops
  db.py            SQLite schema, saving and loading runs
  runfile.py       finds the newest run file and opens it read-only
  comment.py       add or list comments in a run file
  display.py       terminal map and status table
  view.py          read-only queries for the web page
metrics/
  __main__.py      python -m metrics: prints the measurements as tables
  base.py          loads a run once; analysis days
  frame.py         counts per agent and day, plus the family row
  errors.py        invalid answers, fallbacks, impossible choices, abandoned actions, stuck, cost
  personality.py   time profile, speech, food, selfish meals
  routines.py      hourly activity, routine similarity, sleep, first task
  relationships.py speech matrix, conversations, being ignored, notes about others
  memory.py        notes, repeated mistakes
  collect.py       every measurement as one JSON for the /metrics page
  sample.py        test runs for the metrics tests (the real rules, no model)
judge/
  __main__.py      python -m judge: grades a run with the AI judge (asks first, or stays under --limit)
  rules.md         the judge's rules and trait lists
  rules.py         the question and the check of the answer
  blocks.py        one 2-hour block of one agent as text
  ask.py           sends the questions as a batch, saves the answers in runs/judge/
  report.py        the trial's own HTML page, the swap test's result
  results.py       pairs, spread and verdicts for the /analysis page
  jobs.py          questions of all other parts: sending, saving, asking again, the money limit
  source.py        the run as the judge may see it: lines, results, deaths, times without day numbers
  promises.py      part 2: find, merge and check promises
  recall.py        part 3: the promises in the interviews
  summaries.py     part 4: facts in the midnight summaries
  claims.py        part 5: invented claims, and the planted ones
  full.py          all parts in order (--full), the two checks and "Check these 10" for the page
static/            the web pages: index.html, style.css, app.js (live page); metrics.html, metrics.css, metrics.js (/metrics); review.html, review.css, review.js (/review); analysis.html, analysis.css, analysis.js (/analysis); runs.js (the run picker)
runs/              run databases (not committed)
```

## testing

Each module in `sim/` and `metrics/` has its own checks that run when you start it directly, for example:

```bash
python -m sim.actions
python -m sim.db
python -m sim.interview
python main.py --test
python -m sim.view
python server.py --test
python -m metrics.base
python -m metrics.errors
python -m metrics.personality
python -m metrics.routines
python -m metrics.relationships
python -m metrics.memory
python -m metrics.sample
python -m metrics.collect
python -m metrics --test
python -m judge --test
python -m judge.results
python -m judge.jobs
python -m judge.source
python -m judge.promises
python -m judge.recall
python -m judge.summaries
python -m judge.claims
python -m judge.full
```

Note: `python -m sim.llm` makes **3 real API calls** (it needs the key and costs a little). `sim.situation` and `sim.ai_brain` partly need the key too.

## status

- [x] Step 1: world, resources, rules brain, terminal display
- [x] Step 2: SQLite logging of every run
- [x] Step 3: LLM calls with logging and cost
- [x] Step 4: the LLM as the agents' brain: notebook, conversations and midnight summaries
- [ ] Step 5 (in progress): web page, warnings and automatic stops, interviews and measurements are done; a first analysis script is next
- [ ] Step 6: trial runs (1 hour, ~8 hours, 1 day), then lock all settings
- [ ] Step 7: the 72-hour main run
- [ ] Step 8: analysis
