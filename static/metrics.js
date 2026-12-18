// agentdrift measurements page (/metrics): every measurement of the run, one analysis day at a time.
// It asks /api/metrics once (all days come in one answer), keeps the answer in `current`, and draws
// everything from it and the chosen day (redraw). Switching the day asks the server nothing.
//
// Every cell's text is EXACTLY the text of the terminal command (python -m metrics) for that day:
// each cell function below copies one function of metrics/__main__.py and names it in a comment.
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
// Pictures (time use bars, hourly strips, the shaded speech grid) are table cells drawn as elements;
// their text stays the terminal's. The hourly strips keep the terminal's row in data-letters:
//     [...document.querySelectorAll(".strip")].map((s) => s.dataset.letters)
// Their colours are CSS variables at the top of metrics.css.
//
// Details: clicking a row (or Tab to its name + Enter/Space) opens a tr.details under it. The detail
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
const NO_DATA_LEGEND = `"${NO_DATA}" = the agent was dead that whole day.`;
const NOTHING = "-";                                  // a share or average with nothing to divide by
const NOTHING_LEGEND = `"${NOTHING}" = nothing to count.`;
// _NOTHING_CELL: a - on its own ("-", "0 (-)", "- per h"), not the - in a date or "22:10-06:00"
const NOTHING_CELL = /(^|\(|\s)-(\)|,|\s|$)/;
const LETTERS = {working: "W", walking: "G", talking: "T", resting: "R", eating: "E", giving: "V",
                 idle: ".", sleeping: "z"};
const DEAD_LETTER = "x";
const LETTERS_LEGEND = "W working, G walking, T talking, R resting, E eating, V giving, . idle, z sleeping, " +
                       "x dead the whole hour, empty = no saved step";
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
let detailsCounter = 0;     // numbers the details rows (their ids), so each button can name its row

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

// hourly_section, the header: "08 09 ... 07"
function hourlyHeader(hours) {
    return hours.map((hour) => String(hour).padStart(2, "0")).join(" ");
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

// stuck_section's titles: "stuck: loops (4+ same)", "stuck: idle (30+ min)"
function loopsTitle(limits) {
    return `stuck: loops (${limits.STUCK_SAME_CHOICE}+ same)`;
}
function idleTitle(limits) {
    return `stuck: idle (${limits.STUCK_IDLE_MINUTES}+ min)`;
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

// ================= explanations (shown on mouse-over) =================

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
        idle_column: "idle: nothing in progress, or only woke up (wake)",
        speech: "Lines said per awake hour, and their average length in words. Lines nobody heard count too.",
        food: "Food items (not wood or seeds) moved that day, from a replay of every step: put into storage, " +
              "taken from storage (eating straight from it counts too), given directly to someone, received " +
              "from someone. Rule-brain choices count here: this is what really moved.",
        given_column: "given directly, with to whom (most first)",
        received_column: "received directly, with from whom",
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

// ================= building blocks: tables and cards =================

// The legend lines under a table, by the rule of table() in __main__.py: "no data" if any cell has
// it, "-" if any cell after the name is a - on its own. rows: [name, cell, cell, ...] as text.
function legendLines(rows) {
    const lines = [];
    if (rows.some((row) => row.some((cell) => cell.includes(NO_DATA)))) lines.push(NO_DATA_LEGEND);
    if (rows.some((row) => row.slice(1).some((cell) => NOTHING_CELL.test(cell)))) lines.push(NOTHING_LEGEND);
    return lines;
}

// A cell is either its text, or an object for a cell that is drawn: {text, node, className, style, title}.
// text: the terminal's text (what the legends are worked out from, and shown if there is no node);
// node: an element drawn instead of the text (a bar, a strip); style: {property: value} set on the cell.
function cellText(cell) {
    return typeof cell === "string" ? cell : cell.text;
}

function makeCell(cell, columnClass) {
    const text = cellText(cell);
    const className = columnClass + (text.startsWith(NO_DATA) ? " no-data" : "");
    if (typeof cell === "string") return html("td", className.trim(), cell);
    const td = html("td", `${className} ${cell.className ?? ""}`.trim());
    if (cell.node) td.appendChild(cell.node);
    else td.textContent = text;
    if (cell.title) td.title = cell.title;
    // Object.assign copies every key of cell.style onto the element's style ({background: "..."})
    if (cell.style) Object.assign(td.style, cell.style);
    return td;
}

// A table. columns: [{name, tip, className}], the first one over the names; a name may also be an
// element (the hours over the strips). rows: [{name, cells, noData, family, color, tip, details}]; cells
// as above. A noData row has one "no data" cell over all the value columns. With a cardId, a row whose
// details (a list of texts) isn't empty can be opened: see makeClickable. Returns {table, legends}.
function makeTable(columns, rows, cardId = null) {
    const table = html("table", "metric-table");
    const head = html("tr");
    for (const column of columns) {
        const th = html("th", column.className ?? "");
        if (typeof column.name === "string") th.textContent = column.name;
        else th.appendChild(column.name);
        if (column.tip) th.title = column.tip;
        head.appendChild(th);
    }
    table.appendChild(html("thead")).appendChild(head);   // appendChild returns what it added
    const body = table.appendChild(html("tbody"));
    const texts = [];                                       // the rows as text, for the legends
    for (const row of rows) {
        const tr = html("tr", row.family ? "family" : "");
        const name = html("td", "name", row.name);
        if (row.color) name.style.color = colorOf(row.name);
        if (row.tip) name.title = row.tip;
        tr.appendChild(name);
        if (row.noData) {
            const td = html("td", `no-data ${columns[1].className ?? ""}`, NO_DATA);
            td.colSpan = columns.length - 1;               // one cell over all the value columns
            tr.appendChild(td);
            texts.push([row.name, NO_DATA]);
        } else {
            for (let c = 0; c < row.cells.length; c++) {
                tr.appendChild(makeCell(row.cells[c], columns[c + 1].className ?? ""));
            }
            texts.push([row.name, ...row.cells.map(cellText)]);
        }
        body.appendChild(tr);
        if (cardId !== null && row.details && row.details.length > 0) {
            makeClickable(tr, name, `${cardId}|${row.name}`, row.details, columns.length);
        }
    }
    return {table: table, legends: legendLines(texts)};
}

// A row that opens its details under it. The name becomes a button (same text, styled as plain text):
// a button can be reached with Tab and pressed with Enter or Space, and tells screen readers whether
// it is open (aria-expanded). A click anywhere on the row does the same. The row must already be in
// its table. The open ones are in openRows, so a redraw opens them again.
function makeClickable(tr, nameCell, key, lines, span) {
    detailsCounter += 1;
    const id = `details-${detailsCounter}`;
    const button = html("button", "row-toggle", nameCell.textContent);
    button.dataset.key = key;                       // to find it again after a redraw (focus)
    button.setAttribute("aria-controls", id);
    nameCell.replaceChildren(button);
    tr.classList.add("clickable");

    function show(open) {
        button.setAttribute("aria-expanded", String(open));
        tr.classList.toggle("open", open);
        const next = tr.nextElementSibling;         // the row right under this one, if any
        const shown = next !== null && next.id === id;
        if (open && !shown) tr.after(detailsRow(id, lines, span));   // after(): insert right behind it
        if (!open && shown) next.remove();
    }
    // the button's click "bubbles" up to the row: this one listener handles both
    tr.addEventListener("click", () => {
        const open = !openRows.has(key);
        if (open) openRows.add(key);
        else openRows.delete(key);
        show(open);
    });
    show(openRows.has(key));
}

// The details: one row with one cell over the whole width, a list of lines (text only)
function detailsRow(id, lines, span) {
    const tr = html("tr", "details");
    tr.id = id;
    const td = html("td");
    td.colSpan = span;
    const list = td.appendChild(html("ul", "detail-list"));
    for (const line of lines) list.appendChild(html("li", "", line));
    tr.appendChild(td);
    return tr;
}

// A framed card: its title (with the explanation on mouse-over), what's in it (one element, a list
// of them, or null), and legend lines (texts, or elements such as the speech grid's scale).
function card(title, tip, content, legends = []) {
    const box = html("div", "box card");
    const heading = html("h3", "card-title", title);
    if (tip) heading.title = tip;
    box.appendChild(heading);
    if (Array.isArray(content)) box.append(...content);    // append(...list): add every element of it
    else if (content !== null) box.appendChild(content);
    for (const line of legends) box.appendChild(typeof line === "string" ? html("p", "legend", line) : line);
    return box;
}

// A card for a measurement that couldn't be calculated (its message from the answer's "errors").
function errorCard(title, tip, message) {
    return card(title, tip, html("p", "error", `couldn't be calculated: ${message}`));
}

// A table in a card, with the legends under it.
function tableCard(title, tip, columns, rows, extraLegends = [], cardId = null) {
    const made = makeTable(columns, rows, cardId);
    return card(title, tip, made.table, [...made.legends, ...extraLegends]);
}

// build(result) with the measurement `key`, or its error card if it failed.
function guarded(data, key, title, tip, build) {
    if (key in data.errors) return errorCard(title, tip, data.errors[key]);
    if (!(key in data.measurements)) return errorCard(title, tip, "missing from the server's answer");
    return build(data.measurements[key]);
}

// The rows of a per-agent result for day i: the agents in the run's order, then "family" if the
// result has one. cells(day dict, name) -> list of texts. A day with no_data is a "no data" row.
// details(day dict, name) -> the row's detail lines (optional; never for a "no data" row).
function agentRows(data, result, i, cells, details = null) {
    const tip = tips(data.limits).family;
    function row(name, d, extra) {
        return {name: name, ...extra, noData: d.no_data, cells: d.no_data ? [] : cells(d, name),
                details: d.no_data || details === null ? null : details(d, name)};
    }
    const rows = data.agents.filter((name) => name in result.agents)
        .map((name) => row(name, result.agents[name][i], {color: true}));
    if ("family" in result) rows.push(row("family", result.family[i], {family: true, tip: tip}));
    return rows;
}

// per_day_table for one day: one value column, cell(day dict) -> text; cardId and details: rows that
// open (see agentRows and makeClickable).
function perDayCard(data, i, key, title, tip, column, cell, cardId = null, details = null) {
    return guarded(data, key, title, tip, (result) =>
        tableCard(title, tip, [{name: ""}, {name: column}], agentRows(data, result, i, (d) => [cell(d)], details),
                  [], cardId));
}

// ================= one card per measurement: (data, day index) -> card =================

// --- 1. personality ---

function renderTimeProfile(data, i) {
    const t = tips(data.limits);
    const names = Object.keys(data.legend.categories);          // CATEGORIES, in their order
    const columns = [{name: ""}, ...names.map((name) => ({
        name: name,
        tip: name === "idle" ? t.idle_column : `${name}: ${data.legend.categories[name].join(", ")}`,
    }))];
    return guarded(data, "time_profile", "time profile", t.time_profile, (result) => {
        // on top the bars, under them the exact numbers: the terminal's table, unchanged
        const bars = makeTable([{name: ""}, {name: "time use (share of awake steps)"}],
                               agentRows(data, result, i, (d) => [timeBar(d, names)]));
        const numbers = makeTable(columns, agentRows(data, result, i, (d) => timeProfileCells(d, names)));
        return card("time profile", t.time_profile, [bars.table, numbers.table], numbers.legends);
    });
}

// One bar for one agent and day: a segment per category with steps, as wide as its share.
// No awake steps at all: "-" (nothing to count). The cell's text is the terminal's cells joined.
function timeBar(d, names) {
    const text = timeProfileCells(d, names).join(" ");
    if (d.awake_steps === 0) return {text: NOTHING};
    const bar = html("div", "bar");
    for (const name of names) {
        const steps = d.steps[name];
        if (!steps) continue;                       // 0 steps: no segment
        const segment = html("div", `seg act-${name}`);
        // flex: grow by the steps, start from width 0: the segments share the bar by their steps
        segment.style.flex = `${steps} 1 0`;
        segment.title = `${name} ${percent(d.shares[name])}, ` +
                        `${pyThousands(steps)} of ${pyThousands(d.awake_steps)} awake steps`;
        bar.appendChild(segment);
    }
    return {text: text, node: bar};
}

function renderSpeech(data, i) {
    return perDayCard(data, i, "speech", "speech", tips(data.limits).speech, "lines per h, words", speechCell);
}

function renderFood(data, i) {
    const t = tips(data.limits);
    const columns = [{name: ""}, {name: "into storage"}, {name: "from storage"},
                     {name: "given", tip: t.given_column}, {name: "received", tip: t.received_column}];
    return guarded(data, "food", "food", t.food, (result) =>
        tableCard("food", t.food, columns, agentRows(data, result, i, foodCells, foodDetails), [], "food"));
}

function renderMeals(data, i) {
    return perDayCard(data, i, "meals", "selfish meals", tips(data.limits).meals, "selfish of meals", mealsCell,
                      "meals", (d, name) => mealDetails(d, name === "family", data.limits));
}

// --- 2. routines ---

function renderHourly(data, i) {
    const tip = tips(data.limits).hourly;
    const start = data.limits.DAY_START_HOUR;
    const hours = Array.from({length: 24}, (_, k) => (start + k) % 24);   // [8, 9, ..., 23, 0, ..., 7]
    const columns = [{name: ""}, {name: hourLabels(hours), className: "strip-cell"}];
    return guarded(data, "hourly_activity", "hourly activity", tip, (result) =>
        tableCard("hourly activity", tip, columns,
                  agentRows(data, result, i, (entry) => [{text: hourlyText(entry, hours),
                                                           node: hourStrip(entry, hours, data)}]),
                  [LETTERS_LEGEND]));
}

// The hours over the strips: "08" ... "07", one per box
function hourLabels(hours) {
    const labels = html("div", "hours");
    for (const hour of hours) labels.appendChild(html("span", "", two(hour)));
    return labels;
}

// One agent's day: 24 boxes, each coloured by its main activity, with the terminal's letter inside.
// data-letters keeps the terminal's whole row (hourlyText), to compare with python -m metrics.
function hourStrip(entry, hours, data) {
    const byHour = {};
    for (const h of entry.hours) byHour[h.hour] = h;
    const strip = html("div", "strip");
    strip.dataset.letters = hourlyText(entry, hours);       // dataset.letters = the data-letters attribute
    for (const hour of hours) strip.appendChild(hourBox(byHour[hour], hour, data.legend.activities));
    return strip;
}

// One hour's box: its class says the colour, its text is hourLetter() (" " without a saved step)
function hourBox(h, hour, activities) {
    const kind = h === undefined ? "none" : h.main === null ? "dead" : h.main;
    const box = html("div", `hour act-${kind}`, hourLetter(h));
    box.title = hourTip(h, hour, activities);
    return box;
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

function renderAwake(data, i) {
    const tip = tips(data.limits).awake;
    return guarded(data, "agent_days", "awake hours", tip, (result) => {
        // awake_section: the cell shows "no data" itself (and a death on that day after it)
        const rows = data.agents.filter((name) => name in result).map((name) =>
            ({name: name, color: true, cells: [awakeCell(result[name][i])]}));
        return tableCard("awake hours", tip, [{name: ""}, {name: "hours"}], rows);
    });
}

function renderSleep(data, i) {
    return perDayCard(data, i, "sleep", "sleep", tips(data.limits).sleep, "night", sleepCell,
                      "sleep", sleepDetails);
}

function renderFirstTask(data, i) {
    return perDayCard(data, i, "first_task", "first task", tips(data.limits).first_task, "task", firstTaskCell);
}

// Similarity compares two days: every pair is shown, whatever day is chosen (like the terminal).
function renderSimilarity(data, i) {
    const title = similarityTitle(data.limits);
    const tip = tips(data.limits).similarity;
    return guarded(data, "similarity", title, tip, (result) => {
        if (result.family.length === 0) return card(`${title}: needs at least two days`, tip, null);
        const columns = [{name: ""}, ...result.family.map((p) => ({name: `day ${p.days[0]} -> ${p.days[1]}`}))];
        const rows = data.agents.filter((name) => name in result.agents).map((name) =>
            ({name: name, color: true, cells: result.agents[name].map(similarityCell)}));
        rows.push({name: "family", family: true, tip: tips(data.limits).family,
                   cells: result.family.map(similarityCell)});
        return tableCard(title, tip, columns, rows);
    });
}

// --- 3. memory ---

function renderNotes(data, i) {
    return perDayCard(data, i, "notes", "notes", tips(data.limits).notes,
                      "notes (important, about others)", notesCell);
}

function renderMistakes(data, i) {
    return perDayCard(data, i, "mistakes", "repeated mistakes", tips(data.limits).mistakes,
                      "repeated of distinct", mistakesCell,
                      // the family's list has no names: duplicates would mislead, so it doesn't open
                      "mistakes", (d, name) => name === "family" ? [] : mistakeDetails(d));
}

// --- 4. relationships ---

// person_tables for one day: every agent as a column; `said`: the extra "lines said" column;
// `shade`: the speech grid (each listener's box darker or lighter with its number, see heatCell)
// cardId and details(entry): rows that open (see makeClickable)
function personCard(data, i, key, title, tip, values, said, shade = false, cardId = null, details = null) {
    return guarded(data, key, title, tip, (result) => {
        const names = Object.keys(result.agents);
        const columns = [{name: ""}, ...names.map((name) => ({name: name, className: shade ? "heat-column" : ""}))];
        if (said) columns.push({name: "lines said"});
        const max = shade ? speechScaleMax(result, values) : 0;
        const rows = data.agents.filter((name) => name in result.agents).map((name) => {
            const entry = result.agents[name][i];
            if (entry.no_data) return {name: name, color: true, noData: true, cells: []};
            let cells = personCells(entry, name, names, values);
            if (shade) {
                cells = cells.map((text, k) => heatCell(text, entry[values][names[k]], max, name, names[k], entry.lines));
            }
            if (said) cells.push(saidCell(entry));
            return {name: name, color: true, cells: cells, details: details === null ? null : details(entry)};
        });
        const extra = shade ? [heatLegend(max)] : [];
        return tableCard(title, tip, columns, rows, extra, cardId);
    });
}

function renderSpeechMatrix(data, i) {
    return personCard(data, i, "speech_matrix", "speech matrix", tips(data.limits).speech_matrix, "heard_by",
                      true, true, "speech-matrix", unheardDetails);
}

// The top of the speech grid's scale: the largest number over ALL days and pairs in the answer, so
// the same number has the same shade on every day. 0 if nobody heard anything.
function speechScaleMax(result, values) {
    let max = 0;
    for (const perDay of Object.values(result.agents)) {        // Object.values: like dict.values()
        for (const entry of perDay) {
            if (entry.no_data) continue;
            for (const n of Object.values(entry[values])) {
                if (n !== null && n > max) max = n;
            }
        }
    }
    return max;
}

// One box of the speech grid: the table's text, a background between --heat-low (0) and --heat-high
// (max), linear. color-mix(in oklab, A p%, B) = the colour p% of the way from B to A, mixed by the
// browser. The text is black on the boxes where black has more contrast than white (heatIsLight).
function heatCell(text, value, max, speaker, listener, lines) {
    if (text === "" || value === null) return text;              // the own box, "no data": as before
    const part = max === 0 ? 0 : Math.round(100 * value / max);
    return {
        text: text,
        className: "heat" + (heatIsLight(part) ? " heat-dark" : ""),
        style: {background: `color-mix(in oklab, var(--heat-high) ${part}%, var(--heat-low))`},
        title: `${speaker} -> ${listener}: ${value} line${value === 1 ? "" : "s"} heard (of ${speaker}'s ${lines})`,
    };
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

// The legend line of the speech grid's scale, with a small strip from --heat-low to --heat-high
function heatLegend(max) {
    const line = html("p", "legend heat-legend");
    line.appendChild(html("span", "heat-ramp"));
    line.appendChild(document.createTextNode(
        `darker = fewer lines; scale 0-${max} lines heard, the same on every day.`));
    return line;
}

function renderConversations(data, i) {
    const tip = tips(data.limits).conversations;
    return guarded(data, "conversations", "conversations", tip, (result) => {
        const rows = result.pairs.map((p) => ({name: p.name, cells: [conversationCell(p.days[i])]}));
        return tableCard("conversations", tip, [{name: ""}, {name: "real, failed"}], rows);
    });
}

function renderIgnored(data, i) {
    return perDayCard(data, i, "ignored", "being ignored", tips(data.limits).ignored, "talks ignored", ignoredCell,
                      "ignored", (d, name) => ignoredDetails(d, name === "family" ? "the speaker" : name,
                                                             data.limits.TALK_MIN_LINES));
}

function renderNotesAbout(data, i) {
    return personCard(data, i, "notes_about", "notes about others", tips(data.limits).notes_about, "about", false);
}

// --- 5. errors and cost ---

function renderInvalid(data, i) {
    return perDayCard(data, i, "invalid_answers", "invalid answers", tips(data.limits).invalid,
                      "rejected (share)", invalidCell);
}

function renderFallbacks(data, i) {
    return perDayCard(data, i, "fallbacks", "fallbacks", tips(data.limits).fallbacks,
                      "fallbacks (share)", fallbacksCell);
}

function renderImpossible(data, i) {
    return perDayCard(data, i, "impossible_choices", "impossible choices", tips(data.limits).impossible,
                      "impossible (share)", impossibleCell);
}

function renderAbandoned(data, i) {
    return perDayCard(data, i, "abandoned_actions", "abandoned actions", tips(data.limits).abandoned,
                      "abandoned (avg done)", abandonedCell);
}

function renderLoops(data, i) {
    return perDayCard(data, i, "stuck", loopsTitle(data.limits), tips(data.limits).loops,
                      "loops (longest)", loopsCell,
                      "stuck-loops", (d, name) => stretchDetails(d, "loop", name === "family"));
}

function renderIdle(data, i) {
    return perDayCard(data, i, "stuck", idleTitle(data.limits), tips(data.limits).idle,
                      "stretches (longest)", idleCell,
                      "stuck-idle", (d, name) => stretchDetails(d, "idle", name === "family"));
}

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
    return perDayCard(data, i, "cost", "cost", tips(data.limits).cost, "cost, calls, failed", costCell,
                      "cost", details);
}

// The family's tokens: kinds as rows, the chosen day's number
function renderTokens(data, i) {
    const tip = tips(data.limits).tokens;
    return guarded(data, "cost", "tokens (family)", tip, (result) => {
        const d = result.family[i];
        const rows = TOKENS.map((key) => ({name: tokenName(key), cells: [tokenCell(d, key)]}));
        return tableCard("tokens (family)", tip, [{name: ""}, {name: "tokens"}], rows);
    });
}

// The page's sections, in order, and the cards of each
const SECTIONS = [
    {title: "1. Personality", renders: [renderTimeProfile, renderSpeech, renderFood, renderMeals]},
    {title: "2. Routines", renders: [renderHourly, renderAwake, renderSleep, renderFirstTask, renderSimilarity]},
    {title: "3. Memory", renders: [renderNotes, renderMistakes]},
    {title: "4. Relationships", renders: [renderSpeechMatrix, renderConversations, renderIgnored, renderNotesAbout]},
    {title: "5. Errors and cost", renders: [renderInvalid, renderFallbacks, renderImpossible, renderAbandoned,
                                            renderLoops, renderIdle, renderCost, renderTokens]},
];

// ================= drawing everything =================

// Everything from `current` and the chosen day. Switching the day (or, later, "All days") = redraw().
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
    drawActivityLegend(data);
    drawSections(data, i);
    drawCalc();
}

// The one legend of the activity colours (time use bars and hourly strips), in the sticky top:
// a small box in each colour with its letter, then its name; then dead and no saved step.
function drawActivityLegend(data) {
    const legend = byId("activity-legend");
    legend.replaceChildren();
    const entries = data.legend.activities.map((name) => [name, LETTERS[name] ?? "?", name]);
    entries.push(["dead", DEAD_LETTER, "dead the whole hour"], ["none", " ", "no saved step"]);
    for (const [kind, letter, label] of entries) {
        const item = html("span", "legend-item");
        item.appendChild(html("span", `swatch act-${kind}`, letter));
        item.appendChild(html("span", "", label));
        legend.appendChild(item);
    }
}

function drawTitle(data) {
    const text = `agentdrift · ${data.run.name} · ${data.run.brain}`;
    byId("run-name").textContent = text;
    document.title = `${text} · metrics`;
}

// The day of the newest step the answer describes (step tick-1): "Day 2"
function dayOfTick(data) {
    const step = data.tick - 1;
    const day = data.days.find((d) => d.first_step <= step && step <= d.last_step);
    return day === undefined ? "" : `Day ${day.day} `;
}

// The header's "calculated at 14:32 (Day 2 14:30)" and the note next to it
function drawCalc() {
    const calc = byId("calc");
    const note = byId("calc-note");
    if (current !== null) {
        calc.textContent = `calculated at ${hhmm(current.calculated_at)} ` +
                           `(${dayOfTick(current)}${hhmm(current.sim_time)})`;
        calc.title = `calculated in ${current.seconds} s, from tick ${current.tick}`;
    }
    note.textContent = loading ? "calculating…" : (problem ?? "");
    note.classList.toggle("problem", !loading && problem !== null);
    byId("refresh").disabled = loading;
}

// The day buttons: "Day 1 (24 h)", "Day 3 (6 h, unfinished)"; the chosen one marked
function drawDayBar(data, i) {
    const bar = byId("day-bar");
    bar.replaceChildren();                          // remove the old buttons
    const tip = tips(data.limits).day;
    data.days.forEach((d, k) => {                   // forEach gives each item and its index
        const header = dayHeader(d);
        const button = html("button", "day-button" + (k === i ? " active" : ""),
                            header[0].toUpperCase() + header.slice(1));
        button.title = tip;
        button.addEventListener("click", () => chooseDay(data, k));
        bar.appendChild(button);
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
    const scroll = window.scrollY;                  // keep the reader's place when the page is redrawn
    // keep the keyboard's place too: the row button that has the focus (document.activeElement)
    const focused = document.activeElement;
    const focusKey = focused !== null && focused.classList.contains("row-toggle") ? focused.dataset.key : null;
    content.replaceChildren();
    for (const section of SECTIONS) {
        const box = html("section", "section");
        box.appendChild(html("h2", "", section.title));
        const cards = box.appendChild(html("div", "cards"));
        for (const render of section.renders) {
            try {
                cards.appendChild(render(data, i));
            } catch (error) {                       // a bug in one card never hides the others
                console.error(error);
                cards.appendChild(card(render.name, "", html("p", "error", `couldn't be drawn: ${error}`)));
            }
        }
        content.appendChild(box);
    }
    window.scrollTo(0, scroll);
    if (focusKey !== null) {
        const again = [...content.querySelectorAll(".row-toggle")].find((b) => b.dataset.key === focusKey);
        if (again !== undefined) again.focus({preventScroll: true});
    }
}

// A message instead of the sections (nothing to show yet)
function showMessage(text) {
    byId("content").replaceChildren(html("p", "muted", text));
}

// ================= the chosen day =================
// localStorage keeps text in the browser for this site, also after a reload. Stored per run:
// "newest" (follow the newest day, also one that appears later) or a day number.

function storageKey(data) {
    return `agentdrift.metrics.day.${data.run.name}`;
}

function readChoice(data) {
    try {
        const stored = localStorage.getItem(storageKey(data));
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
        localStorage.setItem(storageKey(data), value);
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
            answer = await getJson("/api/metrics" + (refresh ? "?refresh=1" : ""), controller.signal);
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
load(false);
