# agentdrift

A 3-day simulation of a family of 5 AI agents, powered by Claude Haiku 5.5, that saves every decision they make so the changes in their behaviour and personalities can be studied and measured.

## about

The research question: **how do LLM agents change their behaviour during a multi-day run?**

Five family members (Ana 40, Ben 42, Vera 68, Leo 15 and Mia 6) live in a 20×20 village with a house, berry bushes, a garden and a forest. Every 30 simulated seconds each awake agent decides their next action. All agents follow the same rules and differ only in personality. Every run is stored in a database so it can be evaluated, compared and replayed. The measurements cover memory, personality, routines, relationships and errors, with a focus on personality and how the family members treat each other. The main run lasted 72 real hours, 25-28 December 2026.

The features, the web page, how everything is measured, the settings, tests and the code structure are in [specs.md](specs.md).

## how it works

- `main.py` runs the world in Python, one step every 30 seconds.
- Claude Haiku 5.5 chooses each agent's action, through the Claude API.
- Every step, prompt, answer, spoken line and note is saved in SQLite, one file per run.
- `server.py` shows the run in the browser (Flask): live page, metrics, agent review and analysis.
- Claude Sonnet 5.6 is the judge. It reads parts of the record and grades each agent's personality from 0 to 10. It also checks promises, interviews, summaries and invented claims.

## how to run

### prerequisites

- Python 3.14 (the version used during development)
- An Anthropic API key (only for a new run with `BRAIN = "ai"` and for grading with the judge; looking at a finished run needs no key)

### installation

```bash
git clone https://github.com/jovaanaailicc/agentdrift.git
cd agentdrift
python -m venv .venv
```

Activate the environment:

```powershell
# Windows (PowerShell)
.venv\Scripts\Activate.ps1
```

```bash
# macOS / Linux
source .venv/bin/activate
```

Install the dependencies:

```bash
pip install -r requirements.txt
```

### configuration

Create a file named `.env` in the project root (it is in `.gitignore`):

```
ANTHROPIC_API_KEY=your-key-here
```

### run

From the project root:

```bash
python main.py
```

You will see the village map and a status table in the terminal, and after every tick its cost and the total so far. The run is saved in `runs/runN.db`. If the newest run isn't finished, `main.py` first asks whether to continue it or start a new one (Enter = continue).

A new run takes 72 real hours. With `BRAIN = "ai"` (the current setting) it also costs money: the main run cost $4.01. `BRAIN = "rules"` in `sim/settings.py` makes no API calls and is free.

To watch the run in the browser, start the server in a second terminal and open http://127.0.0.1:5000:

```bash
python server.py                  # the newest runs/runN.db
python server.py runs/run4.db     # or a specific run
```

The pages:

- `/`: the live page, with the map, the logs, each agent's state, cost, errors and notes
- `/metrics`: the measurements, one day at a time
- `/review`: what changed each agent's needs and food
- `/analysis`: what the judge found

To print a run's measurements as tables:

```bash
python -m metrics runs/run4.db
```

To grade a finished run with the judge:

```bash
python -m judge runs/run4.db --full --look       # free: what is still missing and what it would cost
python -m judge runs/run4.db --full --limit 12   # costs money: grades what is missing, never for more than $12
```

Start with the first command, because it shows the price. The second one doesn't ask again before it sends the questions: the limit replaces the question. The judge saves its answers in `runs/judge/<run>.db`, and `/analysis` reads them from there.

Run files are not in git. To see the results below, put the two `run4.db` files that I hand in separately in these places:

- `runs/run4.db`: the run
- `runs/judge/run4.db`: the judge's answers

## findings

The results of the main run (`runs/run4.db`): 72 hours, 27,636 decisions and 24,801 spoken lines. It cost $4.01 for the agents and $11.05 for the judge.

Vera died of hunger in the second night, Ben on the third evening.

The personality score at the start (day 1) and at the end (day 3), from 0 to 10. Each score is the average of a morning and an evening:

| Agent | Start | End |
|---|---|---|
| Ana | 7.7 | 7.5 |
| Ben | 6.7 | 6.3 |
| Vera | 7.5 | 8.2 (day 2) |
| Leo | 8.0 | 2.0 |
| Mia | 8.3 | 7.0 |

- **Leo:** he changed after he ate five berries he had picked for Vera and Mia, and Vera died the same night. One case doesn't prove that this was the cause.
- **Impossible actions:** 20% of attempts on day 1, 31% on day 2 and 42% on day 3.
- **Routines:** 41% of hours had the same main activity on days 1 and 2, 36% on days 2 and 3 (compared from 08:00 to 22:00).
- **Memory:** 13 of 25 facts from day 1 were gone from the third summary.
- **Relationships:** Leo and Mia had 6 conversations on day 1 and 22 on day 3.
- **The south bush:** nobody reached it, although it was full from 14:00 on day 1 and was named in every decision prompt.

Most agents stayed close to their personality for three days, while errors grew.

## limits

- There is only one run. Another run could end differently.
- There is no comparison run without personality texts.
- The grades come from a model, not from a person.
- In the swap test, where the judge grades an agent with every personality text, it confused Ben with Ana.
