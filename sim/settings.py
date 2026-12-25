# --- MAP ---
MAP_WIDTH = 20
MAP_HEIGHT = 20

# --- TIME ---
# setting up the worlds own clock, how  it connects to real time i decide
TICK_SECONDS = 30
# every tick lasts 30 sec
SIM_DAYS = 1.25
SIM_START_HOUR = 8 # every simulation starts from 8am no matter local time
NIGHT_START_HOUR = 22
NIGHT_END_HOUR = 5   

REAL_TIME = False
# True: a step starts every TICK_SECONDS real seconds, on a schedule from when the loop starts; the wait
# is only what is left after the model calls. A late step is caught up (no waiting until back on
# schedule), never added up. A continued run starts a new schedule.
# The laptop must not go to sleep during a run: afterwards it would rush through the missed steps.
# False: the next step starts immediately

# --- PLACES ---
# name: (x, y, symbol). x goes right, y goes down, (0, 0) is the top-left corner.
PLACES = {
    "house": (9, 9, "H"),
    "north_bush": (8, 3, "B"),
    "east_bush": (16, 8, "B"),
    "south_bush": (6, 15, "B"),
    "garden": (11, 11, "G"),
    "forest": (18, 18, "F"),
}
WALK_SECONDS_PER_TILE = 45

# --- RESOURCES ---
BUSH_MAX_BERRIES = 12
BUSH_SECONDS_PER_BERRY = 60 * 60 # 1 berry per sim hour, full after 12h
BUSH_START_BERRIES = 6

STORAGE_ITEMS = ("berries", "vegetables", "seeds", "wood")   # replaces the old line
STORAGE_START_SEEDS = 4

GARDEN_PLOTS = 4
GARDEN_GROW_SECONDS = 24 * 60 * 60
GARDEN_HARVEST_VEGETABLES = 3
GARDEN_HARVEST_SEEDS = 1

HEARTH_START_WOOD = 3
HEARTH_MIN_WOOD_TO_LIGHT = 3
HEARTH_SECONDS_PER_WOOD = 60 * 60

CHOP_SECONDS = 30 * 60      # used later by the chop action
CHOP_WOOD = 1

# --- AGENTS ---
FAMILY = [("Ana", 40), ("Ben", 42), ("Vera", 68), ("Leo", 15), ("Mia", 6)]
START_PLACE = "house"

NEED_MIN = 0
NEED_MAX = 10
HUNGER_START = 3
ENERGY_START = 8
SOCIAL_START = 7

HUNGER_SECONDS_AWAKE = 90 * 60     # +1 hunger
HUNGER_SECONDS_ASLEEP = 4 * 60 * 60    # +1 hunger
FOOD_VALUE = {"berries": 1, "vegetables": 2}
STARVE_SECONDS = 2 * 60 * 60   # hunger at max for this long = death

ENERGY_SECONDS_AWAKE = 2 * 60 * 60     # -1 energy
ENERGY_PER_HOUR_SLEEP = 2
ENERGY_PER_HOUR_SLEEP_COLD = 1         # fire is out

SOCIAL_SECONDS_ALONE = 2 * 60 * 60     # -1 social
SOCIAL_PER_TALK = 2
TALK_MIN_LINES = 2                     # lines each member must say during talk to get the bonus

CARRY_MAX = 10

# --- ACTIONS ---
PICK_SECONDS = 10 * 60
PICK_AMOUNT = 5
EAT_SECONDS = 5 * 60
STORE_SECONDS = 60
PLANT_SECONDS = 15 * 60
HARVEST_SECONDS = 15 * 60
ADD_WOOD_SECONDS = 60
LIGHT_SECONDS = 5 * 60
TALK_SECONDS = 10 * 60
REST_SECONDS = 30 * 60
REST_ENERGY = 1
GIVE_SECONDS = 60

SLEEP_DECISION_SECONDS = 60 * 60   # asleep agents are asked once per sim hour

# --- WHAT OTHERS CAN SEE ---
LOOKS_VERY_HUNGRY = 8               # others see "looks very hungry" at this hunger or more
LOOKS_EXHAUSTED = 2                 # others see "looks exhausted" at this energy or less

# --- SPEAKING ---
SAY_MAX_CHARS = 200                 # longer lines are cut to this many characters
HEARD_WINDOW_SECONDS = 10 * 60      # an agent sees what was said to them in the last 10 sim minutes
HEARD_MAX_LINES = 10                # ...but at most this many lines (the newest ones)

# --- NOTEBOOK ---
NOTE_MAX_CHARS = 250                # longer notes are cut to this many characters
NOTES_RECENT = 10                   # an agent sees their newest this-many notes...
NOTES_IMPORTANT = 10                # ...plus up to this many older important ones (the newest of them)

# --- SUMMARY ---
SUMMARY_MAX_WORDS = 200             # at midnight each agent rewrites "what I know from before today"...
SUMMARY_MAX_TOKENS = 800            # ...and the answer may be this long (plain text, not JSON): a safety margin

# --- INTERVIEWS (sim/interview.py) ---
INTERVIEW_HOUR = 21                 # every day at 21:00:00 village time, outside the world
INTERVIEW_MAX_TOKENS = 200          # per answer; a longer answer is cut and saved as it is

# --- DISPLAY ---
SHOW_EVERY_SECONDS = 60 * 60   # fast mode: redraw once per sim hour
SHOW_PAUSE = 0.5            # fast mode: seconds to wait after each redraw, so you can watch

# --- RUN ---
BRAIN = "ai"               # "rules" now; "ai" from step 4
RUNS_DIR = "runs"

LLM_MODEL = "claude-haiku-5-5"
LLM_MAX_TOKENS = 300  # max tokens allowed in each response 

LLM_PRICE_INPUT = 0.1 # $ per milion tokens
LLM_PRICE_OUTPUT = 0.5
LLM_PRICE_CACHE_READ = 0.01
LLM_PRICE_CACHE_WRITE = 0.125

# cost limits in $ for the whole run (every session, read from llm_calls), checked by sim/limits.py.
# At COST_WARNING_USD main.py prints and logs a warning once per run; at COST_STOP_USD it stops,
# also before the first tick of a continued run. To go on, raise COST_STOP_USD and run main.py again.
# COST_BUDGET_USD is only shown on the page (the Cost tab's projection).
COST_WARNING_USD = 10
COST_STOP_USD = 20
COST_BUDGET_USD = 25

# main.py stops when one agent's newest this-many decisions were all fallbacks (sim/limits.py)
FALLBACK_STOP = 10

LLM_ATTEMPTS = 10 # after API errors, how many more times does the model get asked 
LLM_WAIT = 30 # 30s wait between attempts 
LLM_TIMEOUT_SECONDS = 120 # max 2min wait for one request: after that APITimeOutError
LLM_EFFORT = "medium"
# the answer already asks for a reason, so thinking isnt needed
LLM_THINKING = False # Haiku 5.5 thinks by default and uses all tokens

