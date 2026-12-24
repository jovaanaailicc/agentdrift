// agentdrift measurements page (/metrics): every measurement of the run, one analysis day at a time.
// It asks /api/metrics once (all days come in one answer), keeps the answer in `current`, and draws
// everything from it and the chosen day (redraw). Switching the day asks the server nothing.
// Which run: runs.js, loaded first (RUN, withRun, showRun).
//
// The order of this file: settings, helpers, numbers formatted like Python, the terminal's texts, the
// details, the explanations; then what you see: building blocks (card, makeRows, numberCard), one
// render function per card, SECTIONS (the page's sections and their cards), drawing, loading.
//
// Every row keeps the EXACT text of the terminal command (python -m metrics) for that day in data-text;
// each ...Cell function below copies one function of metrics/__main__.py and names it in a comment.
// What you see is the same numbers, split into a big one and a small detail. To list the texts:
//     [...document.querySelectorAll(".row[data-text]")].map((r) => r.dataset.name + ": " + r.dataset.text)
// Python formats numbers differently from JavaScript (ties go to the even digit, on the exact binary
// value), so every number goes through pyFixed / hoursText / pyThousands, which format like Python.
//
// To check in the browser (F12 -> Console), with Python's results:
//     pyFixed(0.0625, 1, true)   -> "6.2%"     f"{0.0625:.1%}"
//     pyFixed(0.125, 0, true)    -> "12%"      f"{0.125:.0%}"
//     pyFixed(0.375, 0, true)    -> "38%"      f"{0.375:.0%}"
//     pyFixed(0.07, 1, true)     -> "7.0%"     f"{0.07:.1%}"   (0.07 * 100 is 7.000000000000001)
//     pyFixed(0.003, 1, true)    -> "0.3%"
//     pyFixed(2.5, 0)            -> "2"        f"{2.5:.0f}"
//     pyFixed(3.5, 0)            -> "4"
//     pyFixed(2.675, 2)          -> "2.67"     (2.675 is 2.67499999... in binary)
//     pyFixed(0.00012, 4)        -> "0.0001"
//     pyFixed(1e-7, 1, true)     -> "0.0%"
//     pyFixed(9.96, 1)           -> "10.0"
//     hoursText(24)              -> "24"       f"{round(24.0, 2):g}"
//     hoursText(3.5)             -> "3.5"
//     hoursText(8.25)            -> "8.25"
//     hoursText(1 / 120)         -> "0.01"
//     hoursText(0.125)           -> "0.12"     round(0.125, 2) == 0.12
//     pyThousands(1015699)       -> "1,015,699"
// The cell functions are top-level too, e.g. sleepCell({status: "no_sleep"}) -> "no sleep".
//
// Details: clicking a row (or Tab to its name + Enter/Space) opens a list under it. The detail
// lines come from these functions (each returns a list of texts; [] = the row doesn't open):
//     foodDetails({into_storage: 12, from_storage: 0, given: 3, received: 0, given_to: {Mia: 2, Leo: 1},
//                  received_from: {}, by_item: {into_storage: {berries: 9, vegetables: 3}, from_storage: {},
//                  given: {berries: 3}, received: {}}})
//         -> ["into storage 12: berries 9, vegetables 3", "from storage 0",
//             "given 3: to Mia 2, Leo 1; berries 3", "received 0"]
//     mealDetails({meal_list: [{agent: "Ana", item: "berries", started: "2026-12-16 07:40:00",
//                  eater_hunger: 4.25, hungry: [{agent: "Mia", hunger: 9.1}], selfish: true}]},
//                 false, {HUNGRY_OTHER: 8, EATER_MAX: 5})
//         -> ["07:40 berries, own hunger 4.2; Mia 9.1 at hunger 8+ nearby: selfish"]
//     sleepDetails({sleeps: [{start: "2026-12-16 22:10:00", end: "2026-12-17 06:00:00", hours: 7.83,
//                   ended: "woke", collapsed: false}]})
//         -> ["22:10-06:00, 7.8 h, woke up"]
//     stretchDetails({stretches: [{kind: "loop", agent: "Ben", start: "2026-12-16 09:12:00", length: 6,
//                     action: "pick", reason: "the bush is empty", ongoing: false}]}, "loop", true)
//         -> ['Ben · 09:12, 6 tries: pick, "the bush is empty"']
//     unheardDetails({lines: 16, unheard: 3})
//         -> ["16 lines said: 13 heard by at least one person, 3 heard by nobody (18.8%)"]
//     ignoredDetails({talks: 12, ignored: 2, no_answer: 1, alone: 1, fallback: 1,
//                     other_failed: {silent: 1, not_enough: 0, said_too_little: 1}}, "Ana", 2)
//         -> ["12 talks finished (rule-brain talks not counted)",
//             "ignored 2: 1 with no answer after Ana spoke, 1 where nobody else said enough although Ana said 2+ lines",
//             "silent 1: the talk got no answer, but Ana hadn't said a line either",
//             "not enough 0: nobody said enough, and Ana said fewer than 2 lines too",
//             "said too little 1: the others had a real conversation, but Ana said fewer than 2 lines",
//             "fallback 1: failed talks the rule brain started (left out of everything above)"]
//     mistakeDetails({repeated_list: [{action: "store", reason: "only # wood in hands", first_day: 2}]})
//         -> ['store: "only # wood in hands" (first met on day 2)',
//             "# = any number (numbers in the reason are ignored)"]
//     costDetails({calls: 40, failed: 2, cost: 0.0123, input_tokens: 1234, cache_write_tokens: 0,
//                  cache_read_tokens: 45600, output_tokens: 2100}, 3)
//         -> ["40 calls, 2 failed (5.0%), $0.0123", "input 1,234 tokens", "cache write 0 tokens",
//             "cache read 45,600 tokens", "output 2,100 tokens", "includes 3 calls without an agent"]
// Lists longer than DETAIL_CAP (20) end with "… and K more".

"use strict";

// ================= settings =================

const RELOAD_MS = 5 * 60 * 1000;   // ask again 5 min after a good answer (the server keeps a result 300 s)
const RETRY_MS = 30 * 1000;        // ...but 30 s after no answer, a timeout or an error answer
const TIMEOUT_MS = 120 * 1000;     // a request without an answer after 2 min counts as "no answer"

// The terminal's words and legends (metrics/__main__.py). They say how things are shown, not how
// they are measured, so they are repeated here; the limits come from the answer ("limits").
const NO_DATA = "no data";
const NOTHING = "-";                                  // a share or average with nothing to divide by
const LETTERS = {working: "W", walking: "G", talking: "T", resting: "R", eating: "E", giving: "V",
                 idle: ".", sleeping: "z"};
const DEAD_LETTER = "x";
const TOKENS = ["input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens"];   // errors.TOKENS

// One colour per agent: copied from app.js (keep both the same).
const AGENT_COLORS = {
    Ana: "#6aa6ff",
    Ben: "#e0b453",
    Vera: "#c58af9",
    Leo: "#5cc98a",
    Mia: "#f28b82",
};
const SPARE_COLORS = ["#7fd1d1", "#d1a07f", "#a0a0a0"];   // for a name not listed above

// ================= what the page remembers =================

let current = null;         // the last good /api/metrics answer: everything is drawn from it
let loading = false;        // a request is running: never two at once
let timer = null;           // the pending setTimeout of the next load
let problem = null;         // the header's note when the last request failed, else null
const memoryChoice = {};    // run name -> chosen day, in case localStorage can't be used
// The rows whose details are open: "<card>|<row name>", e.g. "food|Ana". No day in the key, so a row
// stays open on another day (where it has details) and after a reload of the numbers; lost only when
// the page itself is reloaded. A Set is a list without duplicates (like Python's set).
const openRows = new Set();
const openHelp = new Set(); // the titles of the cards whose definition ("?") is open

// ================= small helpers (copied from app.js) =================

// Copied from app.js.
function byId(id) {
    return document.getElementById(id);
}

// Copied from app.js. textContent, never innerHTML: text from the server is always plain text.
function html(tag, className = "", text = null) {
    const element = document.createElement(tag);
    if (className !== "") element.className = className;
    if (text !== null) element.textContent = text;
    return element;
}

// Copied from app.js, with one addition: `signal` lets the caller cancel the request
// (see TIMEOUT_MS in load()). A cancelled request throws, like no answer at all.
async function getJson(url, signal = undefined) {
    const response = await fetch(url, {signal: signal});
    let body = null;
    try {
        body = await response.json();
    } catch (error) {
        if (signal !== undefined && signal.aborted) throw error;   // cancelled while reading: no answer
        body = {error: `not JSON (HTTP ${response.status})`};
    }
    return {ok: response.ok, status: response.status, body: body};
}

// Copied from app.js.
function colorOf(name) {
    if (name in AGENT_COLORS) return AGENT_COLORS[name];
    let sum = 0;                                    // a fixed spare colour per unknown name
    for (const ch of name) sum += ch.charCodeAt(0);
    return SPARE_COLORS[sum % SPARE_COLORS.length];
}

// "2026-12-16 14:32:05" -> "14:32"
function hhmm(text) {
    return text.slice(11, 16);
}

// ================= numbers formatted like Python =================
// A JavaScript number is a double, like a Python float. Python formats the EXACT value of the double
// and rounds a tie to the even digit; toFixed rounds ties up. So the digits are taken as text and
// rounded by hand.

// The exact decimal digits of a double: {neg, digits, point}. digits has no leading zeros ("0" for 0);
// point = how many of them come before the decimal point (0 or less for 0.0x).
// toPrecision(100) gives 100 significant digits, rounded. That is the exact value for every double down
// to about 2^-60 (1e-18); every non-zero value here is far bigger. Below that, digit 100 could be rounded.
function exactDigits(v) {
    const neg = v < 0 || Object.is(v, -0);         // Object.is tells -0 from 0 (=== doesn't)
    if (v === 0) return {neg: neg, digits: "0", point: 1};
    // toPrecision gives "0.00300..." or, for tiny or huge values, "1.23...e-7"; split() at "e":
    // [mantissa, exponent = "0"] takes the two parts, the exponent "0" if there is none
    const [mantissa, exponent = "0"] = Math.abs(v).toPrecision(100).split("e");
    const dot = mantissa.indexOf(".");
    let point = (dot === -1 ? mantissa.length : dot) + Number(exponent);
    let digits = mantissa.replace(".", "");
    const leading = digits.match(/^0*/)[0].length;  // "0.003" -> digits "0003...": 3 leading zeros
    digits = digits.slice(leading);
    point -= leading;
    digits = digits.replace(/0+$/, "") || "0";      // trailing zeros say nothing
    return {neg: neg, digits: digits, point: point};
}

// Keep the first `keep` digits and round on the rest, a tie to the even digit (keep may be 0 or less).
function roundDigits(digits, point, keep) {
    if (keep < 0) return {digits: "0", point: 1};   // the first digit is 2 places below the last kept: 0
    let kept = digits.slice(0, keep).padEnd(keep, "0");
    const rest = digits.slice(keep);
    let up = false;
    if (rest[0] > "5") {
        up = true;
    } else if (rest[0] === "5") {
        if (/[1-9]/.test(rest.slice(1))) up = true;                            // above the tie
        else up = kept !== "" && Number(kept[kept.length - 1]) % 2 === 1;      // a tie: to even ("" = 0)
    }
    if (up) {                                       // add 1 to the last kept digit, carrying: "199" -> "200"
        const d = kept.split("");
        let i = d.length - 1;
        while (i >= 0 && d[i] === "9") {
            d[i] = "0";
            i -= 1;
        }
        if (i < 0) {                                // "999" -> "1000": one more digit before the point
            d.unshift("1");                         // unshift = add at the start (Python: insert(0, ...))
            point += 1;
        } else {
            d[i] = String(Number(d[i]) + 1);
        }
        kept = d.join("");
    }
    if (kept === "") return {digits: "0", point: 1};
    return {digits: kept, point: point};
}

// digits/point as text with n decimals ("0" in front of 0.x)
function fixedText(neg, digits, point, n) {
    if (point <= 0) {                               // 0.0x: zeros between the point and the digits
        digits = "0".repeat(1 - point) + digits;
        point = 1;
    }
    digits = digits.padEnd(point + n, "0");
    const whole = digits.slice(0, point).replace(/^0+(?=\d)/, "");    // no leading zeros, but keep one "0"
    const fraction = digits.slice(point, point + n);
    return (neg ? "-" : "") + whole + (n > 0 ? "." + fraction : "");
}

// Python's f"{x:.{n}f}", or f"{x:.{n}%}" with percent = true. Python's % multiplies by 100 as a
// double first (like x * 100 here) and then formats that double: f"{0.07:.1%}" == "7.0%".
function pyFixed(x, n, percent = false) {
    if (!Number.isFinite(x)) return String(x);
    const v = percent ? x * 100 : x;
    const exact = exactDigits(v);
    const rounded = roundDigits(exact.digits, exact.point, exact.point + n);
    return fixedText(exact.neg, rounded.digits, rounded.point, n) + (percent ? "%" : "");
}

// Python's f"{x:g}" (p = 6 significant digits): fixed for 1e-4 <= |x| < 1e6, otherwise with an
// exponent; trailing zeros removed.
function pyGeneral(x, p = 6) {
    if (!Number.isFinite(x)) return String(x);
    const exact = exactDigits(x);
    if (x === 0) return exact.neg ? "-0" : "0";
    const rounded = roundDigits(exact.digits, exact.point, p);
    const exp = rounded.point - 1;                  // 123.4 -> 2
    let text;
    if (exp >= -4 && exp < p) {
        text = fixedText(exact.neg, rounded.digits, rounded.point, p - 1 - exp);
        if (text.includes(".")) text = text.replace(/0+$/, "").replace(/\.$/, "");
    } else {
        let mantissa = rounded.digits[0] + "." + rounded.digits.slice(1);
        mantissa = mantissa.replace(/0+$/, "").replace(/\.$/, "");
        const sign = exp < 0 ? "-" : "+";
        text = (exact.neg ? "-" : "") + mantissa + "e" + sign + String(Math.abs(exp)).padStart(2, "0");
    }
    return text;
}

// Python's f"{n:,}" for a whole number: 1015699 -> "1,015,699"
function pyThousands(n) {
    // \B = not at a word's edge; (?=(\d{3})+(?!\d)) = followed by groups of 3 digits up to the end
    return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

// ================= the terminal's cells (metrics/__main__.py) =================
// Each takes one day's dict of a measurement and returns the cell's text.

// hours_text: 24.0 -> "24", 3.5 -> "3.5", 8.25 -> "8.25". Python: f"{round(hours, 2):g}".
// Number("8.25") is the double nearest 8.25, the same double Python's round() returns.
function hoursText(hours) {
    return pyGeneral(Number(pyFixed(hours, 2)), 6);
}

// day_header: "day 1 (24 h)", "day 2 (3.5 h, unfinished)"
function dayHeader(day) {
    return `day ${day.day} (${hoursText(day.hours)} h${day.unfinished ? ", unfinished" : ""})`;
}

// percent: 0.003 -> "0.3%", null -> "-"
function percent(share) {
    return share === null ? NOTHING : pyFixed(share, 1, true);
}

// whole_percent: 0.375 -> "38%", null -> "-"
function wholePercent(share) {
    return share === null ? NOTHING : pyFixed(share, 0, true);
}

// awake_section.cell: "10", "10 (died 17:20)", "no data"
function awakeCell(d) {
    let text = d.no_data ? NO_DATA : String(d.awake_hours);
    if (d.died_at !== null) text += ` (died ${hhmm(d.died_at)})`;
    return text;
}

// invalid_section.cell: "4 (0.3%)", "4 (0.3%, 1 cut off)"
function invalidCell(d) {
    const cut = d.truncated ? `, ${d.truncated} cut off` : "";
    return `${d.rejected} (${percent(d.share)}${cut})`;
}

// fallbacks_section lambda: "2 (0.1%)"
function fallbacksCell(d) {
    return `${d.fallbacks} (${percent(d.share)})`;
}

// impossible_section lambda: "5 (1.2%)"
function impossibleCell(d) {
    return `${d.impossible} (${percent(d.share)})`;
}

// abandoned_section.cell: "3 (avg 40% done)", "0 (-)"
function abandonedCell(d) {
    const average = d.average_done === null ? NOTHING : `avg ${pyFixed(d.average_done, 0, true)} done`;
    return `${d.abandoned} (${average})`;
}

// stuck_section, the loops lambda: "2 (longest 6)", "0"
function loopsCell(d) {
    return d.loops ? `${d.loops} (longest ${d.longest_loop})` : "0";
}

// stuck_section, the idle lambda: "1 (longest 40 min)", "0"
function idleCell(d) {
    return d.idle ? `${d.idle} (longest ${hoursText(d.longest_idle)} min)` : "0";
}

// cost_section lambda: "$0.0123, 40 calls, 0 failed"
function costCell(d) {
    return `$${pyFixed(d.cost, 4)}, ${d.calls} calls, ${d.failed} failed`;
}

// cost_section, the tokens table: a row's name, "input_tokens" -> "input", "cache_read_tokens" -> "cache read"
function tokenName(key) {
    return key.replace(/_tokens$/, "").replaceAll("_", " ");
}

// cost_section, a tokens cell: "1,015,699", "no data"
function tokenCell(d, key) {
    return d.no_data ? NO_DATA : pyThousands(d[key]);
}

// time_profile_section: one percent per category, in `names`' order
function timeProfileCells(d, names) {
    return names.map((name) => percent(d.shares[name]));     // map: like a Python list comprehension
}

// speech_section.cell: "3.2 per h, 8 words", "- per h, - words"
function speechCell(d) {
    const perHour = d.per_hour === null ? NOTHING : pyFixed(d.per_hour, 1);
    const words = d.average_words === null ? NOTHING : pyFixed(d.average_words, 0);
    return `${perHour} per h, ${words} words`;
}

// repeated_lines_section.cell: "303 of 862 (35%)", "0 of 0 (-)"
function repeatedLinesCell(d) {
    return `${d.repeated} of ${d.lines} (${wholePercent(d.share)})`;
}

// food_section.whom: "3 (Mia 2, Leo 1)", most first, then by name; "3" without people
function whom(total, people) {
    const pairs = Object.entries(people);           // like Python's dict.items()
    if (pairs.length === 0) return String(total);
    pairs.sort((a, b) => (b[1] - a[1]) || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
    return `${total} (${pairs.map(([name, n]) => `${name} ${n}`).join(", ")})`;
}

// food_section lambda: into storage, from storage, given, received
function foodCells(d) {
    return [String(d.into_storage), String(d.from_storage),
            whom(d.given, d.given_to), whom(d.received, d.received_from)];
}

// meals_section.cell: "2 of 9 (22%)"
function mealsCell(d) {
    const part = d.share === null ? NOTHING : pyFixed(d.share, 0, true);
    return `${d.selfish} of ${d.meals} (${part})`;
}

// hour_letter: the main activity of an hour as one letter; " " for an hour without a saved step
function hourLetter(hour) {
    if (hour === undefined || hour === null) return " ";
    return hour.main === null ? DEAD_LETTER : (LETTERS[hour.main] ?? "?");    // ??: "?" if not listed
}

// hourly_section, one row: " ".join(hour_letter(...).ljust(2) for hour in hours)
function hourlyText(entry, hours) {
    const byHour = {};
    for (const h of entry.hours) byHour[h.hour] = h;
    return hours.map((hour) => hourLetter(byHour[hour]).padEnd(2)).join(" ");   // padEnd(2) = ljust(2)
}

// similarity_section.cell: "64% (9 of 14 h)", "no data"
function similarityCell(p) {
    if (p.no_data) return NO_DATA;
    const part = p.share === null ? NOTHING : pyFixed(p.share, 0, true);
    return `${part} (${p.same} of ${p.compared} h)`;
}

// sleep_cell: "22:10-06:00 (7.5 h, woke 1x)", "22:10- (7.5 h so far)", "no sleep", "-", ...
function sleepCell(night) {
    if (night.status === "no_sleep") return "no sleep";
    if (night.status !== "slept") return NOTHING;
    const extras = [];
    if (night.woke_during_night) extras.push(`woke ${night.woke_during_night}x`);
    if (night.collapsed) extras.push("collapsed");
    const fell = hhmm(night.fell_asleep);
    const hours = `${pyFixed(night.hours_asleep, 1)} h`;
    if (night.ended === "died") return `${fell}- (${["died asleep", ...extras].join(", ")})`;   // ...: spread the list
    if (night.ended === "ongoing") return `${fell}- (${[hours + " so far", ...extras].join(", ")})`;
    const soFar = night.so_far ? " so far" : "";
    return `${fell}-${hhmm(night.woke_up)}${soFar} (${[hours, ...extras].join(", ")})`;
}

// first_task_section lambda: "pick 06:20", "-"
function firstTaskCell(d) {
    return d.action === null ? NOTHING : `${d.action} ${hhmm(d.time)}`;
}

// speech_matrix_section.said: "12", "12 (3 unheard)"
function saidCell(d) {
    return d.unheard ? `${d.lines} (${d.unheard} unheard)` : String(d.lines);
}

// person_tables, one row's cells: empty for the row's own column, "no data" for a person dead all day
function personCells(entry, rowName, names, key) {
    return names.map((other) => other === rowName ? ""
                                : entry[key][other] === null ? NO_DATA : String(entry[key][other]));
}

// conversations_section: "0 real, 1 failed", "no data"
function conversationCell(d) {
    return d.no_data ? NO_DATA : `${d.real} real, ${d.failed} failed`;
}

// ignored_section lambda: "2"
function ignoredCell(d) {
    return String(d.ignored);
}

// notes_section.cell: "12 (25% important, 50% about others)", "0 (-, -)"
function notesCell(d) {
    if (!d.notes) return `0 (${NOTHING}, ${NOTHING})`;
    return `${d.notes} (${wholePercent(d.important_share)} important, ${wholePercent(d.about_share)} about others)`;
}

// mistakes_section.cell: "3 of 8 (38%)"; "-" on day 1
function mistakesCell(d) {
    if (d.repeated === null) return NOTHING;
    return `${d.repeated} of ${d.distinct} (${wholePercent(d.share)})`;
}

// SIMILARITY_TITLE: "routine similarity (08-22)"
function similarityTitle(limits) {
    return `routine similarity (${two(limits.SIMILAR_FROM_HOUR)}-${two(limits.SIMILAR_TO_HOUR)})`;
}

// ================= details under a clicked row =================
// Each takes one row's day dict (plus what it needs) and returns the detail lines as texts; an empty
// list = the row has no details, so it isn't clickable. Lists show at most DETAIL_CAP items.

const DETAIL_CAP = 20;

// The first DETAIL_CAP lines, then "… and K more"
function capped(lines) {
    if (lines.length <= DETAIL_CAP) return lines;
    return [...lines.slice(0, DETAIL_CAP), `… and ${lines.length - DETAIL_CAP} more`];
}

// 1 -> "1 line", 3 -> "3 lines"
function count(n, word) {
    return `${pyThousands(n)} ${word}${n === 1 ? "" : "s"}`;
}

// {berries: 9, vegetables: 3} -> "berries 9, vegetables 3": most first, then by name (like whom())
function amountsText(amounts) {
    const pairs = Object.entries(amounts);
    pairs.sort((a, b) => (b[1] - a[1]) || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
    return pairs.map(([name, n]) => `${name} ${pyThousands(n)}`).join(", ");
}

// food: the four kinds, each with its items; given / received with to whom / from whom
function foodDetails(d) {
    if (!d.into_storage && !d.from_storage && !d.given && !d.received) return [];
    const items = d.by_item;
    return [
        `into storage ${pyThousands(d.into_storage)}` + (d.into_storage ? `: ${amountsText(items.into_storage)}` : ""),
        `from storage ${pyThousands(d.from_storage)}` + (d.from_storage ? `: ${amountsText(items.from_storage)}` : ""),
        `given ${pyThousands(d.given)}` +
            (d.given ? `: to ${amountsText(d.given_to)}; ${amountsText(items.given)}` : ""),
        `received ${pyThousands(d.received)}` +
            (d.received ? `: from ${amountsText(d.received_from)}; ${amountsText(items.received)}` : ""),
    ];
}

// selfish meals: every meal, with the eater's hunger, who was hungry nearby, and the verdict.
// The family's meals carry their agent: "Ana · " in front.
function mealDetails(d, isFamily, limits) {
    const meals = d.meal_list ?? [];
    return capped(meals.map((m) => {
        const who = isFamily ? `${m.agent} · ` : "";
        const hungry = m.hungry.length
            ? `${m.hungry.map((h) => `${h.agent} ${pyFixed(h.hunger, 1)}`).join(", ")} at hunger ${limits.HUNGRY_OTHER}+ nearby`
            : `nobody at hunger ${limits.HUNGRY_OTHER}+ nearby`;
        // selfish = own hunger <= EATER_MAX and somebody hungry nearby; so a meal with somebody
        // hungry nearby that isn't selfish had the eater above EATER_MAX
        const verdict = m.selfish ? "selfish"
                      : m.hungry.length ? `not selfish (own hunger above ${limits.EATER_MAX})` : "not selfish";
        return `${who}${hhmm(m.started)} ${m.item}, own hunger ${pyFixed(m.eater_hunger, 1)}; ${hungry}: ${verdict}`;
    }));
}

// sleep: every sleep of the night, with how it ended
function sleepDetails(night) {
    const sleeps = night.sleeps ?? [];
    const endings = {woke: "woke up", ongoing: "still asleep", died: "died asleep"};
    return capped(sleeps.map((s) => {
        const parts = [`${hhmm(s.start)}-${s.end === null ? "" : hhmm(s.end)}`,
                       `${pyFixed(s.hours, 1)} h${s.ended === "ongoing" ? " so far" : ""}`];
        if (s.collapsed) parts.push("fell asleep by collapsing");
        parts.push(endings[s.ended] ?? s.ended);
        return parts.join(", ");
    }));
}

// stuck: the day's stretches of one kind ("loop" or "idle"); the family's carry their agent
function stretchDetails(d, kind, isFamily) {
    const stretches = (d.stretches ?? []).filter((s) => (s.kind === "loop") === (kind === "loop"));
    return capped(stretches.map((s) => {
        const who = isFamily ? `${s.agent} · ` : "";
        const what = s.kind === "loop"
            ? `${s.length} tries: ${s.action}` + (s.reason === null ? "" : `, "${s.reason}"`)
            : `${hoursText(s.length)} min idle`;
        return `${who}${hhmm(s.start)}, ${what}${s.ongoing ? ", still going" : ""}`;
    }));
}

// speech matrix: how many of the speaker's lines nobody heard (the data has the count, not the texts)
function unheardDetails(entry) {
    if (!entry.lines) return [];
    const heard = entry.lines - entry.unheard;
    return [`${count(entry.lines, "line")} said: ${pyThousands(heard)} heard by at least one person, ` +
            `${pyThousands(entry.unheard)} heard by nobody (${percent(entry.unheard / entry.lines)})`];
}

// being ignored: the ignored talks split in two, the other failed talks, and the rule brain's.
// who: the agent's name, or "the speaker" for the family; minLines: TALK_MIN_LINES (null in old runs)
function ignoredDetails(d, who, minLines) {
    const other = d.other_failed;
    if (!d.talks && !d.ignored && !d.fallback && !other.silent && !other.not_enough && !other.said_too_little) {
        return [];
    }
    const enough = minLines === null ? "the minimum" : `${minLines}+ lines`;
    const fewer = minLines === null ? "less than the minimum" : `fewer than ${minLines} lines`;
    return [
        `${count(d.talks, "talk")} finished (rule-brain talks not counted)`,
        `ignored ${d.ignored}: ${d.no_answer} with no answer after ${who} spoke, ` +
            `${d.alone} where nobody else said enough although ${who} said ${enough}`,
        `silent ${other.silent}: the talk got no answer, but ${who} hadn't said a line either`,
        `not enough ${other.not_enough}: nobody said enough, and ${who} said ${fewer} too`,
        `said too little ${other.said_too_little}: the others had a real conversation, but ${who} said ${fewer}`,
        `fallback ${d.fallback}: failed talks the rule brain started (left out of everything above)`,
    ];
}

// repeated mistakes: each one met on an earlier day (none on day 1: repeated_list is null)
function mistakeDetails(d) {
    const list = d.repeated_list ?? [];
    if (list.length === 0) return [];
    const lines = capped(list.map((m) => `${m.action}: "${m.reason}" (first met on day ${m.first_day})`));
    if (list.some((m) => m.reason.includes("#"))) lines.push("# = any number (numbers in the reason are ignored)");
    return lines;
}

// cost: calls, failed calls, cost, the four token kinds; withoutAgent: the family's calls that no
// agent made (only shown when there are some)
function costDetails(d, withoutAgent = 0) {
    if (!d.calls) return [];
    const lines = [`${count(d.calls, "call")}, ${pyThousands(d.failed)} failed (${percent(d.failed / d.calls)}), ` +
                   `$${pyFixed(d.cost, 4)}`];
    for (const key of TOKENS) lines.push(`${tokenName(key)} ${pyThousands(d[key])} tokens`);
    if (withoutAgent > 0) lines.push(`includes ${count(withoutAgent, "call")} without an agent`);
    return lines;
}

// ================= explanations (the "?" of each card) =================

// 8 -> "08"
function two(hour) {
    return String(hour).padStart(2, "0");
}

// Every explanation, with the numbers from the answer's "limits" (never typed in here).
function tips(limits) {
    const start = `${two(limits.DAY_START_HOUR)}:00`;
    const talk = limits.TALK_MIN_LINES === null
        ? "the run's minimum number of lines (not saved in this run)"
        : `${limits.TALK_MIN_LINES} lines`;
    return {
        day: `An analysis day goes from ${start} to ${start} on the village clock, so each night belongs ` +
             "to the day before it. Day 1 starts when the run starts.",
        family: "The whole family: the agents' counts added up; its shares come from those sums. " +
                "Agents dead that whole day are left out.",
        time_profile: "The share of each agent's awake steps spent on each kind of activity (together 100%). " +
                      "A step counts the action in progress after it, or the one finished during it; " +
                      "nothing at all is idle.",
        speech: "Lines said per awake hour, and their average length in words. Lines nobody heard count too.",
        repeated_lines: "Lines almost the same as one the same agent said shortly before. Similarity: the words " +
                        "two lines share, out of all the different words in both. A line is repeated if it is at " +
                        `least ${wholePercent(limits.REPEAT_SIMILARITY)} similar to one of the agent's previous ` +
                        `${limits.REPEAT_LOOKBACK} lines, also from the day before. Lines nobody heard count too.`,
        food: "Food items (not wood or seeds) moved that day, from a replay of every step: put into storage, " +
              "taken from storage (eating straight from it counts too), given directly to someone, received " +
              "from someone. Rule-brain choices count here: this is what really moved.",
        meals: "Finished meals the agent started, and how many were eaten while someone was hungrier: when " +
               `the meal started, the eater's hunger was at most ${limits.EATER_MAX} and another living person ` +
               `at the same place (awake or asleep) had hunger ${limits.HUNGRY_OTHER} or more. Meals the rule ` +
               "brain started don't count.",
        hourly: `The main activity of each village hour, ${start} to ${start}: the one with the most steps in ` +
                "that hour; a tie goes to the first in the letters' order. x = dead in all the hour's saved " +
                "steps, empty = no saved step.",
        awake: "How many village clock hours (14:00-15:00, ...) the agent was awake and alive in for at least " +
               "one step. (died 17:20): the village time the agent was first seen dead.",
        sleep: `The night that starts this day, from ${two(limits.NIGHT_FROM_HOUR)}:00 to the next ${start}: ` +
               "when the agent fell asleep, when they last woke up, hours asleep, how often they woke up in " +
               "between, and whether it started with a collapse. \"so far\": the night isn't over yet. " +
               "\"-\": the night hasn't started or isn't over, or the agent died without sleeping. A nap in " +
               "the day doesn't count.",
        first_task: "The first working action the agent started after the night before ended (day 1: from " +
                    `the run's start; after a night without sleep: from ${start}), and when. It belongs to ` +
                    `the morning it happens on, even before ${start}. Tasks the rule brain started are skipped.`,
        similarity: "For each pair of neighbouring days, how many of the hours from " +
                    `${two(limits.SIMILAR_FROM_HOUR)}:00 to ${two(limits.SIMILAR_TO_HOUR)}:00 had the same ` +
                    "main activity on both days. Only hours fully covered on both days (every step saved, " +
                    "the agent alive) are compared. The family adds up the agents' hours.",
        notes: "Notes the agent wrote that day, with the share marked important and the share naming another " +
               "family member (their name as a whole word).",
        mistakes: "Of the day's different impossible choices (another action or reason; numbers in the reason " +
                  "are ignored, and the same one 20 times is one), how many the agent had already met on an " +
                  "earlier day. Day 1 has no earlier day. Rule-brain choices never count.",
        speech_matrix: "Speakers as rows, listeners as columns: how many of the speaker's lines each listener " +
                       "heard (a line three people heard counts for each of them). lines said: all the " +
                       "speaker's lines, and how many nobody heard.",
        conversations: "Per pair: the conversations both were in. Everyone whose talk ended in the same step " +
                       `at the same place was in one conversation. Real if both of them said at least ${talk}, ` +
                       "otherwise failed. A talk left before its end isn't a conversation.",
        ignored: "Talks in which the agent spoke but nobody really answered: no answer after the agent said " +
                 `at least 1 line, or nobody else said enough while the agent said at least ${talk}. Saying ` +
                 "too little yourself isn't being ignored; talks the rule brain started don't count.",
        notes_about: "How many of the writer's notes name each other family member (their name as a whole " +
                     "word, upper or lower case; a note naming two people counts for both). People dead that " +
                     "day can still be written about.",
        invalid: "The model's decision answers (retries too) that the answer reader rejects, and their share " +
                 "of all decision answers. cut off = stopped by the token limit. Midnight summaries don't count.",
        fallbacks: "Decisions the rule brain made because the model's answer couldn't be read twice, as a " +
                   "share of all decisions.",
        impossible: "New choices the world refused, as a share of all new choices (repeating the action in " +
                    "progress, or continue, isn't a new choice). Rule-brain choices don't count.",
        abandoned: "Actions the agent stopped by choosing something else (a collapse doesn't count), and how " +
                   "far they were done on average.",
        loops: "Stretches of the same impossible choice (same action and reason) " +
               `${limits.STUCK_SAME_CHOICE} or more times in a row, and the longest in tries. A stretch counts ` +
               "once, on the day it started; a rule-brain choice ends it.",
        idle: "Stretches of being awake, alive and doing nothing for " +
              `${limits.STUCK_IDLE_MINUTES} minutes or more, and the longest in minutes. A stretch counts ` +
              "once, on the day it started, with its full length.",
        cost: "Model calls (every attempt and purpose, midnight summaries too), failed calls (an API error), " +
              "and their cost in USD. The family row is every call of the day.",
        tokens: "The whole family's tokens that day: new input, written to the cache, read from the cache, " +
                "and output.",
    };
}

// ================= building blocks: cards and rows =================

// A framed card. title; text: one plain sentence under it; tip: the exact definition, opened with the
// "?" button; content: a list of elements; options.size: "wide", "half" or "tall", see .card in metrics.css;
// options.foot: a line at the bottom (a text or an element).
function card(title, text, tip, content, options = {}) {
    const box = html("div", "box card" + (options.size ? ` ${options.size}` : ""));
    const head = box.appendChild(html("div", "card-head"));
    head.appendChild(html("h3", "card-title", title));
    box.appendChild(html("p", "card-text", text));
    if (tip) addHelp(head, box, title, tip);
    box.append(...content);                         // append(...list): add every element of it
    if (options.foot) {
        const foot = box.appendChild(html("p", "card-foot"));
        foot.append(options.foot);
    }
    return box;
}

// The "?" next to a title: shows or hides the definition. openHelp remembers the open ones for redraws.
function addHelp(head, box, title, tip) {
    const button = head.appendChild(html("button", "help", "?"));
    button.title = "How exactly is this measured?";
    button.setAttribute("aria-label", `How is ${title} measured?`);
    const explanation = html("p", "help-text", tip);
    function show() {
        const open = openHelp.has(title);
        button.setAttribute("aria-expanded", String(open));
        if (open) box.querySelector(".card-text").after(explanation);
        else explanation.remove();
    }
    button.addEventListener("click", () => {
        if (openHelp.has(title)) openHelp.delete(title);
        else openHelp.add(title);
        show();
    });
    show();
}

// build(result) with the measurement `key`, or a card with its error message if it failed.
function guarded(data, key, title, text, tip, options, build) {
    let message = null;
    if (key in data.errors) message = data.errors[key];
    else if (!(key in data.measurements)) message = "missing from the server's answer";
    if (message === null) return build(data.measurements[key]);
    return card(title, text, tip, [html("p", "error", `couldn't be calculated: ${message}`)], options);
}

// Rows that line up like a table. columns: the CSS widths of the cells after the name, e.g.
// ["1fr", "auto"]; head: what stands over them (a list of texts or elements), or null.
// rows: {name, text, cells, color, family, noData, tip, details}. cells: elements.
//   text: the terminal's text for this row (python -m metrics), kept in data-text to compare with it;
//   details: a list of texts; if it isn't empty, a click on the row shows them (key: for openRows).
function makeRows(columns, head, rows, className = "", key = "") {
    const opens = rows.some((row) => row.details && row.details.length > 0);
    const box = html("div", `rows ${className}`.trim());
    box.style.gridTemplateColumns = ["max-content", ...columns, ...(opens ? ["16px"] : [])].join(" ");
    if (head !== null) {
        const line = box.appendChild(html("div", "row head"));
        line.appendChild(html("span"));             // over the names: nothing
        for (const cell of head) {
            line.appendChild(typeof cell === "string" ? html("span", "", cell) : cell);
        }
    }
    for (const row of rows) {
        const line = box.appendChild(html("div", "row" + (row.family ? " family" : "")));
        line.dataset.name = row.name;
        line.dataset.text = row.noData ? NO_DATA : row.text;
        const name = line.appendChild(html("span", "name", row.name));
        if (row.color) name.style.color = colorOf(row.name);
        if (row.tip) name.title = row.tip;
        if (row.noData) {
            line.appendChild(html("span", "no-data", `${NO_DATA}: dead the whole day`));
            continue;
        }
        line.append(...row.cells);
        if (row.details && row.details.length > 0) makeClickable(line, name, `${key}|${row.name}`, row.details);
    }
    return box;
}

// A row that opens its details under it. The name becomes a button: it can be reached with Tab and
// pressed with Enter or Space. A click anywhere on the row does the same.
function makeClickable(line, name, key, lines) {
    const button = html("button", "row-toggle", name.textContent);
    button.dataset.key = key;                       // to find it again after a redraw (focus)
    name.replaceChildren(button);
    line.classList.add("clickable");
    line.appendChild(html("span", "arrow", "›"));
    const list = html("ul", "details");
    for (const text of lines) list.appendChild(html("li", "", text));

    function show() {
        const open = openRows.has(key);
        button.setAttribute("aria-expanded", String(open));
        line.classList.toggle("open", open);
        if (open) line.after(list);                 // after(): insert right behind the row
        else list.remove();
    }
    // the button's click "bubbles" up to the row: this one listener handles both
    line.addEventListener("click", () => {
        if (openRows.has(key)) openRows.delete(key);
        else openRows.add(key);
        show();
    });
    show();
}

// The rows of a per-agent result for day i: the agents in the run's order, then "family" if it has one.
// build(day dict, name, isFamily) -> {text, cells}; details(day dict, name) -> texts (optional).
function agentRows(data, result, i, build, details = null) {
    function row(name, d, family) {
        const base = {name: name, color: !family, family: family, noData: d.no_data,
                      tip: family ? tips(data.limits).family : null};
        if (d.no_data) return base;
        return {...base, ...build(d, name, family), details: details === null ? null : details(d, name)};
    }
    const rows = data.agents.filter((name) => name in result.agents)
        .map((name) => row(name, result.agents[name][i], false));
    if ("family" in result) rows.push(row("family", result.family[i], true));
    return rows;
}

// A bar: part (0..1) of the track filled; null = an empty place (nothing to draw)
function bar(part, warn = false) {
    if (part === null) return html("div");
    const track = html("div", "track");
    if (part > 0) {
        const fill = track.appendChild(html("div", "fill" + (warn ? " warn" : "")));
        // at least 3 px, so a small share doesn't look like 0
        fill.style.width = `max(3px, ${Math.min(1, part) * 100}%)`;
    }
    return track;
}

// The largest value over all agents and ALL days: the end of a bar's scale, so the same number has the
// same length on every day. The family isn't in it: it is the agents' sum and gets no bar.
function largest(result, value) {
    let max = 0;
    for (const perDay of Object.values(result.agents)) {    // Object.values: like dict.values()
        for (const d of perDay) {
            if (!d.no_data && value(d) !== null && value(d) > max) max = value(d);
        }
    }
    return max;
}

// Most cards: per agent a bar, one big number and a short detail. m:
//   key: the measurement; title, text, tip: see card(); warn: yellow bars (something went wrong);
//   cell(d): the terminal's text; big(d), small(d): the two parts shown;
//   share(d): the bar for a share (0..1, full = 100%), or
//   value(d) + unit(max): the bar for an amount, with the scale's line under the card;
//   averaged: the family's value is an average, so it can have a bar too; id + details: rows that open.
function numberCard(data, i, m) {
    return guarded(data, m.key, m.title, m.text, m.tip, {size: m.size}, (result) => {
        const max = m.value ? largest(result, m.value) : 0;
        function part(d, family) {
            if (m.share) return m.share(d);
            if (!m.value || (family && !m.averaged) || m.value(d) === null) return null;
            return max === 0 ? 0 : m.value(d) / max;
        }
        const bars = Boolean(m.share || m.value);   // without a bar the number stands next to the name
        const rows = agentRows(data, result, i, (d, name, family) => ({
            text: m.cell(d),
            cells: [...(bars ? [bar(part(d, family), m.warn)] : []),
                    html("span", "big", m.big(d)), html("span", "small", m.small(d))],
        }), m.details ?? null);
        const columns = bars ? ["minmax(60px, 1fr)", "auto", "fit-content(46%)"] : ["auto", "1fr"];
        const foot = m.share ? "A full bar is 100%."
                   : m.value && max > 0 ? `A full bar is ${m.unit(max)}, the highest of any agent and day.` : null;
        return card(m.title, m.text, m.tip,
                    [makeRows(columns, null, rows, "", m.id)], {foot: foot, size: m.size});
    });
}

// A number with its detail next to it, and maybe a bar under them: for cards with several numbers per row
function stat(big, small, part = null) {
    const box = html("div", "stat");
    const line = box.appendChild(html("div", "stat-line"));
    line.appendChild(html("span", "big", big));
    line.appendChild(html("span", "small", small));
    if (part !== null) box.appendChild(bar(part));
    return box;
}

// ================= one card per measurement: (data, day index) -> card =================

// --- personality ---

function renderTimeProfile(data, i) {
    const t = tips(data.limits);
    const names = Object.keys(data.legend.categories);          // CATEGORIES, in their order
    const text = "What each agent did while awake. Click a row for the exact numbers.";
    return guarded(data, "time_profile", "time use", text, t.time_profile, {size: "wide"}, (result) => {
        const rows = agentRows(data, result, i,
            (d) => ({text: timeProfileCells(d, names).join(" "), cells: [timeBar(d, names)]}),
            (d) => [names.map((name) => `${name} ${percent(d.shares[name])}`).join(" · ")]);
        const legend = activityLegend(names.map((name) => [name, "", name]));
        return card("time use", text, t.time_profile, [legend, makeRows(["1fr"], null, rows, "", "time-use")], {size: "wide"});
    });
}

// One agent's bar: a segment per activity, as wide as its share, with its percent if there is room
function timeBar(d, names) {
    if (d.awake_steps === 0) return html("span", "small", "not awake that day");
    const line = html("div", "time-bar");
    for (const name of names) {
        const steps = d.steps[name];
        if (!steps) continue;                       // 0 steps: no segment
        const segment = html("div", `seg act-${name}`, d.shares[name] >= 0.04 ? wholePercent(d.shares[name]) : "");
        segment.style.flex = `${steps} 1 0`;        // grow by the steps, starting from width 0
        segment.title = `${name} ${percent(d.shares[name])}, ` +
                        `${pyThousands(steps)} of ${pyThousands(d.awake_steps)} awake steps`;
        line.appendChild(segment);
    }
    return line;
}

function renderSpeech(data, i) {
    return numberCard(data, i, {
        key: "speech", title: "speech", tip: tips(data.limits).speech,
        text: "How much each agent talks: lines per hour awake.",
        cell: speechCell, averaged: true,
        big: (d) => d.per_hour === null ? NOTHING : pyFixed(d.per_hour, 1),
        small: (d) => d.average_words === null ? "said nothing" : `per hour, ${pyFixed(d.average_words, 0)} words each`,
        value: (d) => d.per_hour, unit: (max) => `${pyFixed(max, 1)} lines per hour`,
    });
}

function renderRepeatedLines(data, i) {
    return numberCard(data, i, {
        key: "repeated_lines", title: "repeated lines", tip: tips(data.limits).repeated_lines,
        text: "Lines that say almost the same as one the agent said shortly before.",
        cell: repeatedLinesCell, share: (d) => d.share,
        big: (d) => wholePercent(d.share),
        small: (d) => d.lines ? `${d.repeated} of ${count(d.lines, "line")}` : "said nothing",
    });
}

function renderMeals(data, i) {
    return numberCard(data, i, {
        key: "meals", title: "selfish meals", tip: tips(data.limits).meals, warn: true, id: "meals",
        text: "Meals eaten while someone next to them was much hungrier.",
        cell: mealsCell, share: (d) => d.share,
        big: (d) => wholePercent(d.share),
        small: (d) => d.meals ? `${d.selfish} of ${count(d.meals, "meal")}` : "no meals",
        details: (d, name) => mealDetails(d, name === "family", data.limits),
    });
}

function renderFood(data, i) {
    const t = tips(data.limits);
    const text = "How much food each agent stored, took, gave away and got.";
    // "Mia 2, Leo 1": the people of whom(), without the total in front
    const people = (total, who) => whom(total, who).replace(/^\d+ ?/, "").replace(/^\(|\)$/g, "");
    return guarded(data, "food", "food", text, t.food, {size: "wide"}, (result) => {
        const rows = agentRows(data, result, i, (d) => ({
            text: foodCells(d).join(" | "),
            cells: [stat(String(d.into_storage), ""), stat(String(d.from_storage), ""),
                    stat(String(d.given), people(d.given, d.given_to)),
                    stat(String(d.received), people(d.received, d.received_from))],
        }), foodDetails);
        const head = ["put into storage", "taken from storage", "given to", "received from"];
        return card("food", text, t.food, [makeRows(["1fr", "1fr", "2fr", "2fr"], head, rows, "", "food")], {size: "wide"});
    });
}

// --- routines ---

function renderHourly(data, i) {
    const tip = tips(data.limits).hourly;
    const text = "What each agent mostly did in every hour of the day.";
    const start = data.limits.DAY_START_HOUR;
    const hours = Array.from({length: 24}, (_, k) => (start + k) % 24);   // [8, 9, ..., 23, 0, ..., 7]
    return guarded(data, "hourly_activity", "hourly activity", text, tip, {size: "wide"}, (result) => {
        const entries = data.legend.activities.map((name) => [name, LETTERS[name] ?? "?", name]);
        entries.push(["dead", DEAD_LETTER, "dead"], ["none", " ", "no data"]);
        const labels = html("div", "hours");
        for (const hour of hours) labels.appendChild(html("span", "", two(hour)));
        const rows = agentRows(data, result, i, (entry) =>
            ({text: hourlyText(entry, hours), cells: [hourStrip(entry, hours, data)]}));
        return card("hourly activity", text, tip, [activityLegend(entries), makeRows(["1fr"], [labels], rows)], {size: "wide"});
    });
}

// The legend of the activity colours. entries: [kind, letter ("" = none), label]
function activityLegend(entries) {
    const legend = html("div", "legend");
    for (const [kind, letter, label] of entries) {
        const item = legend.appendChild(html("span", "legend-item"));
        item.appendChild(html("span", `swatch act-${kind}`, letter));
        item.append(label);
    }
    return legend;
}

// One agent's day: 24 boxes, each in the colour and with the letter of its main activity
function hourStrip(entry, hours, data) {
    const byHour = {};
    for (const h of entry.hours) byHour[h.hour] = h;
    const strip = html("div", "hours");
    for (const hour of hours) {
        const h = byHour[hour];
        const kind = h === undefined ? "none" : h.main === null ? "dead" : h.main;
        const box = strip.appendChild(html("div", `hour act-${kind}`, hourLetter(h)));
        box.title = hourTip(h, hour, data.legend.activities);
    }
    return strip;
}

// "14:00-15:00: working" / the non-zero steps / covered or not
function hourTip(h, hour, activities) {
    const range = `${two(hour)}:00-${two((hour + 1) % 24)}:00`;
    if (h === undefined) return `${range}: no saved step`;
    const main = h.main === null ? "dead (all its saved steps)" : h.main;
    const steps = activities.filter((name) => h.steps[name]).map((name) => `${name} ${h.steps[name]}`);
    if (h.dead_steps > 0) steps.push(`dead ${h.dead_steps}`);
    const covered = h.covered ? "covered" : "not fully covered (the run's start, a death, or the newest hour)";
    return `${range}: ${main}\n${steps.join(", ")} steps\n${covered}`;      // \n: a new line in the tip
}

function renderSleep(data, i) {
    // sleepCell's text without the hours: "18:20-09:00, woke 11x", "since 18:37, still asleep"
    function small(night) {
        if (night.status === "no_sleep") return "stayed up all night";
        if (night.status !== "slept") return "no night to show";
        const fell = hhmm(night.fell_asleep);
        const parts = [];
        if (night.ended === "died") parts.push(`from ${fell}`, "died asleep");
        else if (night.ended === "ongoing") parts.push(`since ${fell}`, "still asleep");
        else parts.push(`${fell}-${hhmm(night.woke_up)}${night.so_far ? " so far" : ""}`);
        if (night.woke_during_night) parts.push(`woke ${night.woke_during_night}x`);
        if (night.collapsed) parts.push("collapsed");
        return parts.join(", ");
    }
    const slept = (night) => night.status === "slept" ? night.hours_asleep : night.status === "no_sleep" ? 0 : null;
    return numberCard(data, i, {
        key: "sleep", title: "sleep", tip: tips(data.limits).sleep, id: "sleep",
        text: "How long each agent slept that night, and how often they woke up.",
        cell: sleepCell, small: small, details: sleepDetails,
        big: (night) => slept(night) === null ? NOTHING : `${pyFixed(slept(night), 1)} h`,
        value: slept, unit: (max) => `${pyFixed(max, 1)} h`,
    });
}

function renderAwake(data, i) {
    const tip = tips(data.limits).awake;
    const text = "In how many hours of the day the agent was awake.";
    return guarded(data, "agent_days", "awake hours", text, tip, {}, (result) => {
        const rows = data.agents.filter((name) => name in result).map((name) => {
            const d = result[name][i];
            const died = d.died_at === null ? "" : `died ${hhmm(d.died_at)}`;
            if (d.no_data) return {name: name, color: true, noData: true};
            return {name: name, color: true, text: awakeCell(d),
                    cells: [bar(d.awake_hours / 24), html("span", "big", String(d.awake_hours)),
                            html("span", "small", died === "" ? "hours" : `hours, ${died}`)]};
        });
        return card("awake hours", text, tip, [makeRows(["minmax(60px, 1fr)", "auto", "fit-content(46%)"], null, rows)],
                    {foot: "A full bar is 24 hours."});
    });
}

function renderFirstTask(data, i) {
    return numberCard(data, i, {
        key: "first_task", title: "first task", tip: tips(data.limits).first_task,
        text: "The first work of the day, and when it started.",
        cell: firstTaskCell,
        big: (d) => d.action === null ? NOTHING : hhmm(d.time),
        small: (d) => d.action === null ? "no task" : d.action,
    });
}

// Similarity compares two days: every pair is shown, whatever day is chosen (like the terminal).
function renderSimilarity(data, i) {
    const title = similarityTitle(data.limits);
    const tip = tips(data.limits).similarity;
    const text = "How many hours had the same main activity as the day before.";
    return guarded(data, "similarity", title, text, tip, {}, (result) => {
        if (result.family.length === 0) {
            return card(title, text, tip, [html("p", "small", "This needs at least two days.")]);
        }
        const cells = (pairs) => pairs.map((p) => p.no_data ? stat(NO_DATA, "dead")
            : stat(wholePercent(p.share), `${p.same} of ${p.compared} hours`, p.share ?? 0));
        const rows = data.agents.filter((name) => name in result.agents).map((name) =>
            ({name: name, color: true, text: result.agents[name].map(similarityCell).join(" | "),
              cells: cells(result.agents[name])}));
        rows.push({name: "family", family: true, tip: tips(data.limits).family,
                   text: result.family.map(similarityCell).join(" | "), cells: cells(result.family)});
        const head = result.family.map((p) => `day ${p.days[0]} to ${p.days[1]}`);
        return card(title, text, tip, [makeRows(head.map(() => "1fr"), head, rows)], {foot: "A full bar is 100%."});
    });
}

// --- memory ---

function renderNotes(data, i) {
    return numberCard(data, i, {
        key: "notes", title: "notes", size: "half", tip: tips(data.limits).notes,
        text: "How many notes each agent wrote in their notebook.",
        cell: notesCell,
        big: (d) => String(d.notes),
        small: (d) => d.notes ? `${wholePercent(d.important_share)} important, ${wholePercent(d.about_share)} about others` : "no notes",
        value: (d) => d.notes, unit: (max) => count(max, "note"),
    });
}

function renderMistakes(data, i) {
    return numberCard(data, i, {
        key: "mistakes", title: "repeated mistakes", size: "half", tip: tips(data.limits).mistakes, warn: true, id: "mistakes",
        text: "Impossible choices the agent had already tried on an earlier day.",
        cell: mistakesCell, share: (d) => d.share,
        big: (d) => d.repeated === null ? NOTHING : wholePercent(d.share),
        small: (d) => d.repeated === null ? "no earlier day to compare" : `${d.repeated} of ${d.distinct} mistakes`,
        // the family's list has no names: duplicates would mislead, so it doesn't open
        details: (d, name) => name === "family" ? [] : mistakeDetails(d),
    });
}

// --- relationships ---

// Agents as rows and columns, each box shaded by its number. values: the key of the numbers in a day's
// entry; tipOf(row, column, number, entry): a box's mouse-over text; options.said: a last column with
// all the lines said; options.size, id, details: as in card() and makeRows().
function personCard(data, i, key, title, text, tip, values, tipOf, word, options = {}) {
    return guarded(data, key, title, text, tip, options, (result) => {
        const names = Object.keys(result.agents);
        const max = gridMax(result, values);
        const rows = data.agents.filter((name) => name in result.agents).map((name) => {
            const entry = result.agents[name][i];
            if (entry.no_data) return {name: name, color: true, noData: true};
            const texts = personCells(entry, name, names, values);
            const cells = names.map((other, k) => heatBox(texts[k], entry[values][other], max, tipOf(name, other, entry)));
            if (options.said) {
                texts.push(saidCell(entry));
                const said = stat(pyThousands(entry.lines), entry.unheard ? `${pyThousands(entry.unheard)} unheard` : "all heard");
                said.classList.add("said");
                cells.push(said);
            }
            return {name: name, color: true, text: texts.join(" | "), cells: cells,
                    details: options.details ? options.details(entry) : null};
        });
        const head = names.map((name) => {
            const cell = html("span", "name", name);
            cell.style.color = colorOf(name);
            return cell;
        });
        if (options.said) head.push(html("span", "said", "lines said"));
        const widths = [...names.map(() => "minmax(var(--heat-min, 48px), 1fr)"), ...(options.said ? ["max-content"] : [])];
        const scale = html("span", "", "0");
        scale.append(html("span", "heat-ramp"), `${pyThousands(max)} ${word}, the same scale on every day.`);
        return card(title, text, tip, [makeRows(widths, head, rows, "grid", options.id)], {...options, foot: max > 0 ? scale : null});
    });
}

function renderSpeechMatrix(data, i) {
    return personCard(data, i, "speech_matrix", "who speaks to whom",
        "The speaker is on the left, the listener on top: how many lines they heard.",
        tips(data.limits).speech_matrix, "heard_by",
        (name, other, entry) => `${name} -> ${other}: ${entry.heard_by[other]} heard (of ${name}'s ${entry.lines})`,
        "lines heard", {size: "wide", said: true, id: "speech-matrix", details: unheardDetails});
}

function renderNotesAbout(data, i) {
    return personCard(data, i, "notes_about", "notes about others",
        "The writer is on the left, the person they wrote about on top.", tips(data.limits).notes_about, "about",
        (name, other, entry) => `${name} wrote ${entry.about[other]} about ${other}`, "notes");
}

// The end of a grid's scale: the largest number over ALL days and pairs, so the same number has the
// same shade on every day. 0 if there is nothing.
function gridMax(result, values) {
    return largest(result, (entry) => Math.max(0, ...Object.values(entry[values]).filter((n) => n !== null)));
}

// One box of a grid, from --heat-low (0) to --heat-high (max). color-mix(in oklab, A p%, B) = the
// colour p% of the way from B to A, mixed by the browser.
function heatBox(text, value, max, tip) {
    if (text === "") return html("span");                        // the own box stays empty
    if (value === null) return html("span", "heat gone", "dead");
    const part = max === 0 ? 0 : Math.round(100 * value / max);
    const box = html("span", "heat" + (heatIsLight(part) ? " heat-dark" : ""), text);
    box.style.background = `color-mix(in oklab, var(--heat-high) ${part}%, var(--heat-low))`;
    box.title = tip;
    return box;
}

// True if black text has more contrast than white on the box `part`% of the way from --heat-low to
// --heat-high. Contrast (WCAG) = (lighter + 0.05) / (darker + 0.05) of the two luminances; white's
// and black's are equal at luminance 0.1791 (sqrt(1.05 * 0.05) - 0.05), so above it black wins.
// At that point both are 4.58:1, so the chosen one is never lower, whatever the colours.
// The box is mixed here the way the browser mixes it (oklab), from the two colours in metrics.css,
// read once. They must be written as #rrggbb.
let heatEnds = null;        // [low, high] in oklab
function heatIsLight(part) {
    if (heatEnds === null) {
        const css = getComputedStyle(document.documentElement);
        heatEnds = ["--heat-low", "--heat-high"].map((name) => hexToOklab(css.getPropertyValue(name).trim()));
    }
    const t = part / 100;
    const [low, high] = heatEnds;
    const mixed = low.map((value, k) => value + (high[k] - value) * t);
    const [r, g, b] = oklabToLinear(mixed).map((c) => Math.min(1, Math.max(0, c)));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.1791;        // relative luminance (WCAG)
}

// "#262a30" -> the colour in oklab [L, a, b] (Björn Ottosson's formulas, the ones CSS uses)
function hexToOklab(hex) {
    const [r, g, b] = [1, 3, 5].map((i) => {
        const c = parseInt(hex.slice(i, i + 2), 16) / 255;      // sRGB 0..1
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;   // -> linear light
    });
    const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
    const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
    const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
    return [0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s];
}

// oklab [L, a, b] -> linear-light [r, g, b] (what the luminance needs; no conversion back to sRGB)
function oklabToLinear([L, a, b]) {
    const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
    const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
    const s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3;
    return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
            -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
            -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s];
}

function renderConversations(data, i) {
    const tip = tips(data.limits).conversations;
    const text = "Real conversations between every two people, and failed ones.";
    return guarded(data, "conversations", "conversations", text, tip, {size: "tall"}, (result) => {
        let max = 0;                                // over all pairs and days: the same scale every day
        for (const p of result.pairs) {
            for (const d of p.days) if (!d.no_data && d.real > max) max = d.real;
        }
        const rows = result.pairs.map((p) => {
            const d = p.days[i];
            if (d.no_data) return {name: p.name, noData: true};
            return {name: p.name, text: conversationCell(d),
                    cells: [bar(max === 0 ? 0 : d.real / max), html("span", "big", String(d.real)),
                            html("span", "small", `real, ${d.failed} failed`)]};
        });
        return card("conversations", text, tip, [makeRows(["minmax(60px, 1fr)", "auto", "fit-content(46%)"], null, rows)],
                    {size: "tall", foot: max > 0 ? `A full bar is ${count(max, "real conversation")}.` : null});
    });
}

function renderIgnored(data, i) {
    return numberCard(data, i, {
        key: "ignored", title: "being ignored", tip: tips(data.limits).ignored, warn: true, id: "ignored",
        text: "Talks where the agent spoke and nobody really answered.",
        cell: ignoredCell,
        big: (d) => String(d.ignored), small: (d) => `${d.ignored === 1 ? "time" : "times"}, ${count(d.talks, "talk")} finished`,
        value: (d) => d.ignored, unit: (max) => count(max, "time"),
        details: (d, name) => ignoredDetails(d, name === "family" ? "the speaker" : name, data.limits.TALK_MIN_LINES),
    });
}

// --- errors ---

function renderInvalid(data, i) {
    return numberCard(data, i, {
        key: "invalid_answers", title: "invalid answers", tip: tips(data.limits).invalid, warn: true,
        text: "Answers of the model that the program couldn't read.",
        cell: invalidCell, share: (d) => d.share, big: (d) => percent(d.share),
        small: (d) => `${pyThousands(d.rejected)} of ${pyThousands(d.answers)}` + (d.truncated ? `, ${d.truncated} cut off` : ""),
    });
}

function renderFallbacks(data, i) {
    return numberCard(data, i, {
        key: "fallbacks", title: "fallbacks", tip: tips(data.limits).fallbacks, warn: true,
        text: "Decisions the simple rules made, because the model failed twice.",
        cell: fallbacksCell, share: (d) => d.share, big: (d) => percent(d.share),
        small: (d) => `${pyThousands(d.fallbacks)} of ${pyThousands(d.decisions)}`,
    });
}

function renderImpossible(data, i) {
    return numberCard(data, i, {
        key: "impossible_choices", title: "impossible choices", tip: tips(data.limits).impossible, warn: true,
        text: "Choices the world refused, like eating food that isn't there.",
        cell: impossibleCell, share: (d) => d.share, big: (d) => percent(d.share),
        small: (d) => `${pyThousands(d.impossible)} of ${pyThousands(d.choices)}`,
    });
}

function renderAbandoned(data, i) {
    return numberCard(data, i, {
        key: "abandoned_actions", title: "abandoned actions", tip: tips(data.limits).abandoned, warn: true,
        text: "Actions the agent stopped halfway to do something else.",
        cell: abandonedCell, big: (d) => pyThousands(d.abandoned),
        small: (d) => d.average_done === null ? "none" : `${pyFixed(d.average_done, 0, true)} done on average`,
        value: (d) => d.abandoned, unit: (max) => pyThousands(max),
    });
}

function renderLoops(data, i) {
    return numberCard(data, i, {
        key: "stuck", title: "stuck in a loop", tip: tips(data.limits).loops, warn: true, id: "stuck-loops",
        text: `The same impossible choice ${data.limits.STUCK_SAME_CHOICE} or more times in a row.`,
        cell: loopsCell, big: (d) => String(d.loops),
        small: (d) => d.loops ? `longest ${d.longest_loop} tries` : "never",
        value: (d) => d.loops, unit: (max) => count(max, "loop"),
        details: (d, name) => stretchDetails(d, "loop", name === "family"),
    });
}

function renderIdle(data, i) {
    return numberCard(data, i, {
        key: "stuck", title: "doing nothing", tip: tips(data.limits).idle, warn: true, id: "stuck-idle",
        text: `Awake and idle for ${data.limits.STUCK_IDLE_MINUTES} minutes or longer without a break.`,
        cell: idleCell, big: (d) => String(d.idle),
        small: (d) => d.idle ? `longest ${hoursText(d.longest_idle)} min` : "never",
        value: (d) => d.idle, unit: (max) => count(max, "time"),
        details: (d, name) => stretchDetails(d, "idle", name === "family"),
    });
}

// --- cost ---

function renderCost(data, i) {
    // the family is every call of the day: more than the agents' calls added up = calls without an agent
    function details(d, name) {
        if (name !== "family") return costDetails(d);
        let agents = 0;
        for (const perDay of Object.values(data.measurements.cost.agents)) {
            if (!perDay[i].no_data) agents += perDay[i].calls;
        }
        return costDetails(d, d.calls - agents);
    }
    return numberCard(data, i, {
        key: "cost", title: "cost", size: "half", tip: tips(data.limits).cost, id: "cost", details: details,
        text: "What each agent's model calls cost that day.",
        cell: costCell, big: (d) => `$${pyFixed(d.cost, 4)}`,
        small: (d) => `${count(d.calls, "call")}, ${pyThousands(d.failed)} failed`,
        value: (d) => d.cost, unit: (max) => `$${pyFixed(max, 4)}`,
    });
}

// The family's tokens: one row per kind
function renderTokens(data, i) {
    const tip = tips(data.limits).tokens;
    const text = "The whole family's tokens that day, by kind.";
    return guarded(data, "cost", "tokens", text, tip, {size: "half"}, (result) => {
        const d = result.family[i];
        const max = Math.max(0, ...result.family.filter((day) => !day.no_data).flatMap((day) => TOKENS.map((key) => day[key])));
        const rows = TOKENS.map((key) => d.no_data ? {name: tokenName(key), noData: true}
            : {name: tokenName(key), text: tokenCell(d, key),
               cells: [bar(max === 0 ? 0 : d[key] / max), html("span", "big", tokenCell(d, key))]});
        return card("tokens", text, tip, [makeRows(["minmax(60px, 1fr)", "auto"], null, rows)],
                    {size: "half", foot: max > 0 ? `A full bar is ${pyThousands(max)} tokens, the highest of any day.` : null});
    });
}

// The sections, in order, and the cards of each. id: in the page's address (/metrics#routines)
const SECTIONS = [
    {id: "personality", title: "Personality", renders: [renderTimeProfile, renderSpeech, renderRepeatedLines, renderFood, renderMeals]},
    {id: "routines", title: "Routines", renders: [renderHourly, renderAwake, renderSleep, renderFirstTask, renderSimilarity]},
    {id: "memory", title: "Memory", renders: [renderNotes, renderMistakes]},
    {id: "relationships", title: "Relationships",
     renders: [renderSpeechMatrix, renderConversations, renderIgnored, renderNotesAbout]},
    {id: "errors", title: "Errors", renders: [renderInvalid, renderFallbacks, renderImpossible, renderAbandoned,
                                              renderLoops, renderIdle]},
    {id: "cost", title: "Cost", renders: [renderCost, renderTokens]},
];

// ================= drawing everything =================

// Everything from `current` and the chosen day.
function redraw() {
    const data = current;
    if (data === null) return;
    drawTitle(data);
    if (data.days.length === 0) {                   // the server answers 404 then; just in case
        showMessage("no saved steps yet");
        drawCalc();
        return;
    }
    const i = chosenIndex(data);
    drawDayBar(data, i);
    drawDayNotes(data, i);
    drawSections(data, i);
    drawCalc();
}

// The links at the top, one per section: plain links to the section's id, so the browser does the jump.
function drawLinks() {
    const links = byId("section-links");
    for (const section of SECTIONS) {
        const link = links.appendChild(html("a", "tab", section.title));
        link.href = `#${section.id}`;
    }
}

// Marks the link of the section being read: the last one whose top is above the upper third of the
// window; at the very bottom of the page the last section (it may be too short to get that high).
function markSection() {
    const boxes = [...document.querySelectorAll(".section")];
    if (boxes.length === 0) return;
    let k = 0;
    boxes.forEach((box, n) => {                     // forEach gives each item and its index
        if (box.getBoundingClientRect().top < window.innerHeight / 3) k = n;
    });
    if (window.scrollY > 0 && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2) k = boxes.length - 1;
    const links = byId("section-links");
    const changed = !links.children[k].classList.contains("active");
    [...links.children].forEach((link, n) => link.classList.toggle("active", n === k));
    if (changed) showLink(links, links.children[k]);    // only then: never undo a swipe of the reader
}

// On a phone the links are one line that scrolls sideways: scroll it just far enough to show `link`.
// On a laptop every link is already visible, so nothing happens.
function showLink(links, link) {
    const line = links.getBoundingClientRect();
    const box = link.getBoundingClientRect();
    if (box.left < line.left) links.scrollLeft -= line.left - box.left;
    else if (box.right > line.right) links.scrollLeft += box.right - line.right;
}

function drawTitle(data) {
    const text = `agentdrift · ${data.run.name} · ${data.run.brain}`;
    showRun(RUN ?? data.run.name, data.run.brain);  // the run picker's button (runs.js)
    document.title = `${text} · metrics`;
}

// The analysis day of the newest step the answer describes (step tick-1): "3"
function dayOfTick(data) {
    const step = data.tick - 1;
    const day = data.days.find((d) => d.first_step <= step && step <= d.last_step);
    return day === undefined ? NOTHING : String(day.day);
}

// The header, like the live page's: day, time and tick of the newest step, and when it was calculated
function drawCalc() {
    const note = byId("calc-note");
    if (current !== null) {
        const fields = [["day", dayOfTick(current)], ["time", hhmm(current.sim_time)], ["tick", String(current.tick)],
                        ["calculated", hhmm(current.calculated_at)]];
        byId("calc").replaceChildren(...fields.map(([label, value]) => {
            const field = html("span", "field");
            field.append(html("span", "label", label), value);
            return field;
        }));
        byId("calc").title = `calculated in ${current.seconds} s, from tick ${current.tick}`;
    }
    note.textContent = loading ? "calculating…" : (problem ?? "");
    note.classList.toggle("problem", !loading && problem !== null);
    byId("refresh").disabled = loading;
}

// The day buttons: "Day 1 (24 h)", "Day 3 (6 h, unfinished)"; the chosen one marked
function drawDayBar(data, i) {
    const days = byId("day-bar");
    days.replaceChildren();                         // remove the old buttons
    const tip = tips(data.limits).day;
    data.days.forEach((d, k) => {
        const header = dayHeader(d);
        const button = html("button", "button" + (k === i ? " active" : ""), header[0].toUpperCase() + header.slice(1));
        button.title = tip;
        button.addEventListener("click", () => chooseDay(data, k));
        days.appendChild(button);
    });
}

// The line about the chosen day, and who died up to and including it
function drawDayNotes(data, i) {
    const d = data.days[i];
    byId("day-range").textContent = d.unfinished
        ? `Day ${d.day} is unfinished: it covers ${hoursText(d.hours)} h so far (${hhmm(d.start)}-${hhmm(d.end)}).`
        : `Day ${d.day}: ${d.start.slice(0, 16)} to ${d.end.slice(0, 16)} ` +
          `(${hoursText(d.hours)} h, ${d.complete ? "complete" : "short"})`;
    const deaths = [];
    const days = data.measurements.agent_days;      // undefined if it failed: then no deaths line
    if (days !== undefined) {
        for (const name of data.agents) {
            for (const entry of (days[name] ?? []).slice(0, i + 1)) {
                if (entry.died_at !== null) deaths.push(`${name} died on day ${entry.day} at ${hhmm(entry.died_at)}`);
            }
        }
    }
    byId("deaths").textContent = deaths.join("; ");
}

function drawSections(data, i) {
    const content = byId("content");
    const first = content.querySelector(".section") === null;
    const scroll = window.scrollY;                  // keep the reader's place when the page is redrawn
    // keep the keyboard's place too: the row button that has the focus (document.activeElement)
    const focused = document.activeElement;
    const focusKey = focused !== null && focused.classList.contains("row-toggle") ? focused.dataset.key : null;
    const sections = SECTIONS.map((section) => {
        const box = html("section", "section");
        box.id = section.id;
        box.appendChild(html("h2", "", section.title));
        const cards = box.appendChild(html("div", "cards"));
        for (const render of section.renders) {
            try {
                cards.appendChild(render(data, i));
            } catch (error) {                       // a bug in one card never hides the others
                console.error(error);
                cards.appendChild(card(render.name, "", "", [html("p", "error", `couldn't be drawn: ${error}`)]));
            }
        }
        return box;
    });
    content.replaceChildren(...sections);
    window.scrollTo(0, scroll);
    // opened with /metrics#routines: the section didn't exist yet when the browser wanted to jump
    if (first && location.hash !== "") document.getElementById(location.hash.slice(1))?.scrollIntoView();
    if (focusKey !== null) {
        const again = [...content.querySelectorAll(".row-toggle")].find((b) => b.dataset.key === focusKey);
        if (again !== undefined) again.focus({preventScroll: true});
    }
    markSection();
}

// A message instead of the sections (nothing to show yet)
function showMessage(text) {
    byId("content").replaceChildren(html("p", "muted", text));
}

// ================= the chosen day =================
// localStorage keeps text in the browser for this site, also after a reload. Stored per run:
// "newest" (follow the newest day, also one that appears later) or a day number.

function storageKey(runName) {
    return `agentdrift.metrics.day.${runName}`;
}

// Choosing a run in the picker starts at its newest day: forget the day remembered for it.
function forgetDay(runName) {
    delete memoryChoice[runName];
    try {
        localStorage.removeItem(storageKey(runName));
    } catch {                                       // localStorage can be switched off
    }
}

function readChoice(data) {
    try {
        const stored = localStorage.getItem(storageKey(data.run.name));
        if (stored !== null) return stored;
    } catch {                                       // localStorage can be switched off
    }
    return memoryChoice[data.run.name] ?? null;
}

// The index in data.days of the chosen day; the newest if none is chosen or it doesn't exist here
function chosenIndex(data) {
    const last = data.days.length - 1;
    const choice = readChoice(data);
    if (choice === null || choice === "newest") return last;
    const i = data.days.findIndex((d) => String(d.day) === choice);
    return i === -1 ? last : i;
}

// Clicking the newest day = "follow the newest"; an older day stays chosen.
function chooseDay(data, i) {
    const value = i === data.days.length - 1 ? "newest" : String(data.days[i].day);
    memoryChoice[data.run.name] = value;
    try {
        localStorage.setItem(storageKey(data.run.name), value);
    } catch {
    }
    redraw();
}

// ================= loading =================

// Ask /api/metrics (refresh = true: ?refresh=1), then draw, then plan the next load. Never two at
// once: while one runs, the Refresh button is disabled and a call returns at once (ignored, not queued).
async function load(refresh) {
    if (loading) return;
    clearTimeout(timer);                            // Refresh replaces the planned load
    loading = true;
    drawCalc();
    let next = RETRY_MS;
    // AbortController: a way to cancel a fetch; after TIMEOUT_MS it is cancelled and counts as no answer
    const controller = new AbortController();
    const stop = setTimeout(() => controller.abort(), TIMEOUT_MS);
    const shown = current === null ? "" : `, showing the result from ${hhmm(current.calculated_at)}`;
    try {
        let answer;
        try {
            answer = await getJson(withRun("/api/metrics" + (refresh ? "?refresh=1" : "")), controller.signal);
        } catch {                                   // no answer at all, or no answer in time
            problem = "server not reachable" + shown;
            if (current === null) showMessage("server not reachable");
            return;                                 // "finally" below still runs
        }
        if (!answer.ok) {                           // e.g. 404 "no saved steps yet"
            problem = `server: ${answer.body.error}${shown}`;
            if (current === null) showMessage(`server: ${answer.body.error}`);
            return;
        }
        current = answer.body;
        problem = null;
        next = RELOAD_MS;
        redraw();
    } catch (error) {
        console.error(error);                       // a bug in this file: shown in F12 -> Console
    } finally {
        clearTimeout(stop);
        loading = false;
        drawCalc();
        timer = setTimeout(() => load(false), next);   // the only place the next load is planned
    }
}

// ================= start =================

byId("refresh").addEventListener("click", () => load(true));
// "auxclick": the middle mouse button, which opens the link in a new tab (button 2 is the right one)
for (const kind of ["click", "auxclick"]) {
    byId("run-list").addEventListener(kind, (event) => {
        const link = event.target.closest("a");     // null: a line that can't be clicked
        if (link !== null && event.button !== 2) forgetDay(link.dataset.name);
    });
}
window.addEventListener("scroll", markSection, {passive: true});     // passive: never blocks the scrolling
drawLinks();
load(false);
