# agentdrift

A 3-day simulation of a family of 5 AI agents, powered by Claude Haiku 5.5, that saves every decision they make so the changes in their behaviour and personalities can be studied and measured.

## about

The research question: **how do LLM agents change their behaviour during a multi-day run?**

Five family members (Ana 40, Ben 42, Vera 68, Leo 15 and Mia 6) live in a 20×20 village with a house, berry bushes, a garden and a forest. Every 30 simulated seconds each awake agent decides their next action. All agents follow the same rules and differ only in personality. Every run is stored in a database so it can be evaluated, compared and replayed. The measurements cover memory, personality, routines, relationships and errors, with a focus on personality and how the family members treat each other.

The features, the web page, how everything is measured, the settings, tests and the code structure are in [specs.md](specs.md).

## how to run

### prerequisites

- Python 3.14 (the version used during development)
- An Anthropic API key (only for `BRAIN = "ai"`)

### installation

```bash
git clone <repo-url>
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

To watch the run in the browser, start the server in a second terminal and open http://127.0.0.1:5000:

```bash
python server.py                  # the newest runs/runN.db
python server.py runs/run3.db     # or a specific run
```

To print a run's measurements as tables:

```bash
python -m metrics runs/run3.db
```

## findings

No findings yet: the main 72-hour run hasn't been done.
