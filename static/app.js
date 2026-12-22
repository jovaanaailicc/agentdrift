// agentdrift page: follows a run live.
// Every POLL_MS it asks the server for the newest state, then for the logs and for the open tab
// (Activity, Cost, Errors or Notes) AT THE SAME TICK, and redraws everything. drawMap(state) and the other draw
// functions only take data, so step 8's replay slider can call them with an older tick.
// Which run: runs.js, loaded first (RUN, withRun, showRun). The state is asked for the run in the page's
// address; everything after it for the run that state came from, so one round never mixes two runs.

"use strict";   // stricter JavaScript: a typo in a variable name is an error instead of a new global

// ================= settings =================

const POLL_MS = 3000;           // one round every 3 s (counted from the end of the previous round)
const ACTIVITY_LIMIT = 200;     // the newest 200 activity entries
const NOTES_LIMIT = 500;        // the Notes tab's "all notes": the newest 500
const COST_WARNING_USD = 10;    // CLAUDE.md: warning at $10; used until /api/cost has sent the run's own

// a need is "bad" (red bar) at these values; needs go from 0 to 10
const BAD = {
    hunger: (value) => value >= 8,    // hunger 10 for 2 h = death
    energy: (value) => value <= 2,    // energy 0 = falls asleep where it is
    social: (value) => value <= 2,
};

// The map is 20 x 20 tiles (settings.MAP_WIDTH / MAP_HEIGHT). /api/state doesn't send the map size,
// so it's repeated here; if the map ever changes size, change it here too.
const MAP_TILES = 20;

// One colour per agent, the same on the map, in the table and in the activity list.
const AGENT_COLORS = {
    Ana: "#6aa6ff",
    Ben: "#e0b453",
    Vera: "#c58af9",
    Leo: "#5cc98a",
    Mia: "#f28b82",
};
const SPARE_COLORS = ["#7fd1d1", "#d1a07f", "#a0a0a0"];   // for a name not listed above

// The icon for each kind of place. Each name in settings.PLACES ends with or equals one of these keys.
const PLACE_ICONS = {
    house: "🏠",
    bush: "🍇",
    garden: "🌱",
    forest: "🌲",
};

// Where agents standing on the same place are drawn, relative to the place's centre, in tiles.
// Like OFFSETS in sim/display.py: the first agent at a place takes the first slot, and so on.
// Lower-right comes last: the garden is 2 tiles down-right of the house, and an agent standing
// there would look as if it were at the garden.
const SLOTS = [
    [1.4, -0.2], [-1.4, -0.2], [0.0, -1.75], [-1.15, 1.5], [-1.3, -1.6],
    [1.3, -1.6], [1.15, 1.5], [0.0, 2.2],
];

// A walking agent this close to its start or its target (in tiles) is drawn in a slot of that place,
// like the agents standing there; otherwise it would cover the place's icon and labels.
const NEAR_PLACE = 1.2;

const SVG_NS = "http://www.w3.org/2000/svg";   // the namespace: "these elements are SVG, not HTML"

// ================= what the page remembers between rounds =================

let lastState = null;       // the last good /api/state answer (kept on screen if the server goes away)
let activityRequest = 0;    // numbers each activity request, so a late, older answer is ignored
let costRequest = 0;        // the same for the Cost tab
let errorsRequest = 0;      // ...for the Errors tab
let notesRequest = 0;       // ...and for the Notes tab
let notesMode = "sees";     // the Notes switch: "sees" (what the agent sees) or "all" (all notes)
let warningUsd = null;      // the run's cost warning from /api/cost; null until the Cost tab was opened
let lastLogEntries = [];    // the last /api/logs entries, so the status line keeps its stop reason
                            // while the new logs are on their way (no blinking)

// ================= small helpers =================

// Find an element by id. A shorter name for document.getElementById, used everywhere below.
function byId(id) {
    return document.getElementById(id);
}

// Make an HTML element with an optional class and text. textContent, never innerHTML: agent text
// (speech, notes, reasons) is written by the model and must always be shown as plain text.
function html(tag, className = "", text = null) {
    const element = document.createElement(tag);
    if (className !== "") element.className = className;
    if (text !== null) element.textContent = text;
    return element;
}

// Make one SVG element with its attributes, add it to `parent`, and return it.
function svg(parent, tag, attributes = {}, text = null) {
    const element = document.createElementNS(SVG_NS, tag);    // NOT createElement: that makes HTML
    for (const [name, value] of Object.entries(attributes)) {  // like Python's dict.items()
        element.setAttribute(name, value);
    }
    if (text !== null) element.textContent = text;
    parent.appendChild(element);
    return element;
}

// GET a URL and parse the JSON. Returns {ok, status, body}; throws only if there is no answer at all.
async function getJson(url) {
    const response = await fetch(url);
    let body = null;
    try {
        body = await response.json();
    } catch {
        body = {error: `not JSON (HTTP ${response.status})`};
    }
    return {ok: response.ok, status: response.status, body: body};
}

function colorOf(name) {
    if (name in AGENT_COLORS) return AGENT_COLORS[name];
    let sum = 0;                                    // a fixed spare colour per unknown name
    for (const ch of name) sum += ch.charCodeAt(0);
    return SPARE_COLORS[sum % SPARE_COLORS.length];
}

// "2026-12-09 09:14:30" -> "09:14:30"; "09:14" with short = true; "--:--" when missing
function clockOf(simTime, short = false) {
    if (!simTime) return "--:--";
    const time = simTime.slice(11);                 // everything after the date and the space
    return short ? time.slice(0, 5) : time;
}

// 0.000123 -> "$0.0001", 0.41 -> "$0.4100", 12.3 -> "$12.30".
// digits: how many decimals below $1 (the Cost tab uses 6 for the very small amounts).
function money(usd, digits = 4) {
    return "$" + usd.toFixed(usd < 1 ? digits : 2);
}

// 1015699 -> "1,015,699"
function withCommas(n) {
    return n.toLocaleString("en-US");
}

// 45 -> "45 s", 300 -> "5 min", 7300 -> "2 h"
function ago(seconds) {
    if (seconds < 120) return `${seconds} s`;
    if (seconds < 7200) return `${Math.floor(seconds / 60)} min`;
    return `${Math.floor(seconds / 3600)} h`;
}

// {"berries": 2, "wood": 1} -> "berries 2, wood 1"; {} -> ""
function itemsText(items) {
    return Object.entries(items).map(([item, n]) => `${item} ${n}`).join(", ");
}

// "1 error" / "2 errors"
function plural(n, word) {
    return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function isWalking(agent) {
    return agent.action !== null && agent.action.name === "go" && !agent.dead;
}

// "eat berries 2/5 min" as [what, progress]; ["asleep", ""], ["-", ""]
function doingOf(agent) {
    if (agent.dead) return ["-", ""];
    if (agent.asleep) return ["asleep", ""];
    if (agent.action === null) return ["-", ""];
    const target = agent.action.target ? " " + agent.action.target : "";
    const to = agent.action.to ? " → " + agent.action.to : "";     // give: who gets it
    const done = Math.floor(agent.action.progress / 60);
    const total = Math.floor(agent.action.duration / 60);
    return [agent.action.name + target + to, `${done}/${total} min`];
}

// ================= header and village line =================

function drawHeader(state) {
    const run = state.run;
    showRun(run.file, run.brain);                   // the run picker's button (runs.js)
    byId("day").textContent = state.day;
    byId("time").textContent = clockOf(state.sim_time);
    byId("tick").textContent = state.tick;
    byId("cost").textContent = money(state.cost_usd);
    document.title = `agentdrift · day ${state.day} ${clockOf(state.sim_time, true)}`;   // the browser tab
}

function drawVillage(state) {
    const hearth = state.hearth;
    byId("fire").textContent = `${hearth.burning ? "burning" : "out"}, ${plural(hearth.wood, "log")}`;
    byId("storage").textContent = itemsText(state.storage) || "empty";
}

// ================= agent table =================

function needCell(name, value) {
    const cell = html("td");
    const bar = html("div", BAD[name](value) ? "need bad" : "need");
    const fill = html("div", "fill");
    fill.style.width = `${Math.min(Math.max(value, 0), 10) * 10}%`;    // 0..10 -> 0..100 %
    bar.append(fill, html("span", "value", value.toFixed(1)));
    cell.appendChild(bar);
    return cell;
}

function drawAgents(state) {
    const rows = byId("agent-rows");
    rows.replaceChildren();                         // empty the table: it's rebuilt from `state`
    for (const agent of state.agents) {
        const row = html("tr", agent.dead ? "dead" : agent.asleep ? "asleep" : "");

        const name = html("td");
        const label = html("span", "", agent.name);
        label.style.color = colorOf(agent.name);
        name.append(label, html("span", "age", String(agent.age)));
        if (agent.dead) name.appendChild(html("span", "badge", "dead"));
        else if (agent.asleep) name.appendChild(html("span", "badge", "asleep"));

        const place = isWalking(agent) ? `${agent.place} → ${agent.action.target}` : agent.place;

        const [what, progress] = doingOf(agent);
        const doing = html("td", "doing", what + (progress ? " " : ""));
        if (progress) doing.appendChild(html("span", "progress", progress));

        row.append(
            name,
            html("td", "place", place),
            needCell("hunger", agent.hunger),
            needCell("energy", agent.energy),
            needCell("social", agent.social),
            doing,
            html("td", "hands", itemsText(agent.carrying)),
        );
        rows.appendChild(row);
    }
}

// The agent choices, filled once from the first state: the Activity filter ("everyone" plus every
// agent) and the Notes tab's own dropdown (every agent; the first one is chosen by itself, because
// a <select> always has its first option chosen until you pick another).
function fillAgentFilter(state) {
    for (const [id, already] of [["agent-filter", 1], ["notes-agent", 0]]) {   // options there from index.html
        const select = byId(id);
        if (select.options.length > already) continue;      // already filled
        for (const agent of state.agents) {
            const option = html("option", "", agent.name);
            option.value = agent.name;
            select.appendChild(option);
        }
    }
}

// ================= map (SVG) =================

function centre(tile) {
    return tile + 0.5;      // tile (9, 9) covers 9..10, so its centre is 9.5
}

function iconOf(placeName) {
    for (const [kind, icon] of Object.entries(PLACE_ICONS)) {
        if (placeName === kind || placeName.endsWith("_" + kind)) return icon;
    }
    return "❓";
}

// The small text under a place: berries on a bush, plot states at the garden.
function placeNumbers(name, state) {
    if (name in state.bushes) return `${state.bushes[name].berries} berries`;
    if (name === "garden") {
        const counts = {};
        for (const plot of state.plots) counts[plot.state] = (counts[plot.state] ?? 0) + 1;
        return Object.entries(counts).map(([plotState, n]) => `${n} ${plotState}`).join(" · ");
    }
    return "";
}

// The tooltip shown when the mouse rests on an agent.
function agentTooltip(agent) {
    const [what, progress] = doingOf(agent);
    const doing = agent.dead ? "dead" : progress ? `${what} (${progress})` : what;
    return `${agent.name}, ${agent.age}: ${doing}\n` +
           `hunger ${agent.hunger.toFixed(1)} · energy ${agent.energy.toFixed(1)} · social ${agent.social.toFixed(1)}`;
}

// The place a walking agent is drawn at: its start (agent.place) or its target, if it is at most
// NEAR_PLACE tiles from it (the nearer of the two if both are that close). null = neither: the
// agent is drawn on its way, at its exact x, y. Math.hypot(dx, dy) = sqrt(dx*dx + dy*dy).
function nearPlace(agent, places) {
    let nearest = null;
    let nearestDistance = NEAR_PLACE;
    for (const name of [agent.place, agent.action.target]) {
        const place = places[name];
        if (place === undefined) continue;          // a place this run doesn't have
        const distance = Math.hypot(agent.x - place.x, agent.y - place.y);
        if (distance <= nearestDistance) {
            nearest = name;
            nearestDistance = distance;
        }
    }
    return nearest;
}

// Where each agent is drawn, in the same order as state.agents: [{x, y}, ...] in map units.
// An agent at a place (standing there, or walking but still/already near it) takes the next free
// slot around that place; walking agents and standing ones share the same slots.
function agentSpots(state) {
    const used = {};        // place name -> how many slots around it are taken
    return state.agents.map((agent) => {           // map(): a new list, one result per agent
        const at = isWalking(agent) ? nearPlace(agent, state.places) : agent.place;
        const place = at === null ? undefined : state.places[at];
        if (place === undefined) {                  // on its way: exactly where view.py put it
            return {x: centre(agent.x), y: centre(agent.y)};
        }
        const slot = used[at] ?? 0;                 // ?? = "if undefined, then 0"
        used[at] = slot + 1;
        const [dx, dy] = SLOTS[slot % SLOTS.length];
        return {x: centre(place.x) + dx, y: centre(place.y) + dy};
    });
}

// Rebuild the whole map. Drawing order = what ends up on top: grid, walking lines, places, agents.
function drawMap(state) {
    const map = byId("map-svg");
    map.replaceChildren();

    drawGrid(map);
    const spots = agentSpots(state);

    state.agents.forEach((agent, i) => {            // forEach gives each item and its index
        if (isWalking(agent) && agent.action.target in state.places) {
            const target = state.places[agent.action.target];
            svg(map, "line", {                      // from where the agent is drawn to its target
                class: "walk",
                x1: spots[i].x, y1: spots[i].y,
                x2: centre(target.x), y2: centre(target.y),
                stroke: colorOf(agent.name),
            });
        }
    });

    for (const [name, place] of Object.entries(state.places)) {
        const x = centre(place.x);
        const y = centre(place.y);
        const group = svg(map, "g", {class: "place"});
        svg(group, "text", {class: "icon", x: x, y: y}, iconOf(name));
        svg(group, "text", {class: "place-name", x: x, y: y + 0.85}, name.replace("_", " "));
        const numbers = placeNumbers(name, state);
        if (numbers !== "") svg(group, "text", {class: "place-numbers", x: x, y: y + 1.25}, numbers);
    }

    state.agents.forEach((agent, i) => drawAgent(map, agent, spots[i].x, spots[i].y));
}

function drawGrid(map) {
    const grid = svg(map, "g", {class: "grid"});
    for (let i = 0; i <= MAP_TILES; i++) {
        svg(grid, "line", {x1: i, y1: 0, x2: i, y2: MAP_TILES});      // vertical
        svg(grid, "line", {x1: 0, y1: i, x2: MAP_TILES, y2: i});      // horizontal
    }
}

function drawAgent(map, agent, x, y) {
    const classes = ["agent"];
    if (agent.asleep) classes.push("asleep");
    if (agent.dead) classes.push("dead");

    const group = svg(map, "g", {class: classes.join(" ")});
    svg(group, "title", {}, agentTooltip(agent));      // an SVG <title> = the browser's hover tooltip
    svg(group, "circle", {cx: x, cy: y, r: 0.42, fill: agent.dead ? "#555a63" : colorOf(agent.name)});
    svg(group, "text", {class: "initial", x: x, y: y}, agent.dead ? "✕" : agent.name[0]);
    svg(group, "text", {class: "agent-name", x: x, y: y + 0.78}, agent.name);
    if (agent.asleep && !agent.dead) svg(group, "text", {class: "zzz", x: x + 0.45, y: y - 0.4}, "z");
}

// A short message in the middle of an empty map (no tick saved yet, server not running).
function mapMessage(text) {
    const map = byId("map-svg");
    map.replaceChildren();
    drawGrid(map);
    svg(map, "text", {class: "map-message", x: MAP_TILES / 2, y: MAP_TILES / 2}, text);
}

// ================= Logs tab =================

function logText(entry) {
    switch (entry.kind) {
        case "hour":
            return `${plural(entry.calls, "call")} · ${money(entry.cost_usd)} · ${plural(entry.errors, "error")}`;
        case "api_error":
            return `${entry.agent ?? "-"} ${entry.purpose}: ${entry.error}`;
        case "invalid_answer":
            return `${entry.agent}: invalid answer, asked again`;
        case "fallback": {
            const target = entry.target ? " " + entry.target : "";
            const reason = entry.reason.replace(/^fallback:\s*/, "");      // the reason starts with "fallback: "
            return `${entry.agent} fallback: ${entry.action}${target} (${reason})`;
        }
        // run_log rows (main.py): the limits' own text already starts with "Warning:" or "Stopped:"
        case "cost_warning":
        case "cost_stop":
        case "fallback_stop":
            return entry.detail;
        case "model_unavailable":
            return `Stopped: the model is unavailable (${entry.detail})`;
        case "interrupted":
            return `Stopped by hand (${entry.detail})`;
        default:
            return JSON.stringify(entry);           // a kind this page doesn't know yet: show it raw
    }
}

// The scroll box of a panel is "at the bottom" if less than 30 px are left below what's visible.
function atBottom(panel) {
    return panel.scrollHeight - panel.scrollTop - panel.clientHeight < 30;
}

// The time of an hour line as a range, because it counts the calls of that whole hour: "08:00–09:00".
// The newest hour is always still in progress (view.py adds the next line at the tick where it ends): "09:00–now".
function hourRange(simTime, inProgress) {
    const start = clockOf(simTime, true);
    if (inProgress) return `${start}–now`;
    const nextHour = (Number(start.slice(0, 2)) + 1) % 24;              // 23:00 -> 00:00
    return `${start}–${String(nextHour).padStart(2, "0")}${start.slice(2)}`;
}

function drawLogs(entries) {
    const panel = byId("logs");
    const stick = atBottom(panel);                  // decide before redrawing
    const list = byId("log-list");
    list.replaceChildren();
    const newestHour = entries.filter((e) => e.kind === "hour").at(-1);   // at(-1) = the last one, like [-1] in Python
    for (const entry of entries) {                  // oldest first
        const line = html("li", `log log-${entry.kind}`);
        line.append(
            html("span", "time", entry.kind === "hour"
                ? hourRange(entry.sim_time, entry === newestHour) : clockOf(entry.sim_time, true)),
            html("span", "tick", String(entry.tick)),
            html("span", "text", logText(entry)),
        );
        list.appendChild(line);
    }
    if (stick) panel.scrollTop = panel.scrollHeight;    // follow the newest line, unless you scrolled up
}

// The warnings part of the status line, from the cost and the log entries.
function drawWarnings(state, entries) {
    const parts = [];
    const limit = warningUsd ?? COST_WARNING_USD;   // the run's own once the Cost tab has loaded it
    if (state.cost_usd >= limit) parts.push(`cost over $${limit}`);
    const count = (kind) => entries.filter((e) => e.kind === kind).length;   // like a Python list comprehension
    const errors = count("api_error");
    const fallbacks = count("fallback");
    const invalid = count("invalid_answer");
    if (errors) parts.push(plural(errors, "API error"));
    if (fallbacks) parts.push(plural(fallbacks, "fallback"));
    if (invalid) parts.push(plural(invalid, "invalid answer"));

    const warnings = byId("warnings");
    warnings.textContent = parts.length ? parts.join(" · ") : "0 warnings";
    warnings.classList.toggle("has-warnings", parts.length > 0);   // add the class if true, remove if false
}

// ================= Activity tab =================

function drawActivity(entries) {
    const list = byId("activity-list");
    list.replaceChildren();
    if (entries.length === 0) {
        list.appendChild(html("li", "empty", "nothing yet"));
        return;
    }
    for (const entry of entries) {                  // newest first
        const line = html("li", `act act-${entry.kind}`);
        const who = html("span", "who", entry.agent);
        who.style.color = colorOf(entry.agent);
        const text = html("span", "text");

        if (entry.kind === "decision") {
            const target = entry.target ? " " + entry.target : "";
            const amount = entry.amount > 1 ? ` ×${entry.amount}` : "";
            const to = entry.to ? ` → ${entry.to}` : "";           // give: "give berries ×3 → Mia"
            text.textContent = entry.action + target + amount + to;
            if (entry.decided_by !== "ai") text.appendChild(html("span", "by", ` [${entry.decided_by}]`));
            if (entry.reason) text.appendChild(html("span", "reason", entry.reason));
        } else if (entry.kind === "speech") {
            text.appendChild(html("span", "said", entry.text));
            const heard = entry.listeners.length ? "→ " + entry.listeners.join(", ") : "nobody heard it";
            text.appendChild(html("span", "reason", heard));
        } else if (entry.kind === "note") {
            text.textContent = entry.text;
            if (entry.important) text.appendChild(html("span", "important", " (important)"));
        } else {                                    // summary, or a kind this page doesn't know yet
            text.textContent = entry.text ?? JSON.stringify(entry);
        }

        line.append(html("span", "time", clockOf(entry.sim_time, true)), who, text);
        list.appendChild(line);
    }
}

// Ask for the activity at the state's tick with the chosen filter. Called by poll() and when the filter changes.
async function loadActivity(state) {
    const request = ++activityRequest;              // this request's number
    const agent = byId("agent-filter").value;       // "" = everyone
    const query = `tick=${state.tick}&limit=${ACTIVITY_LIMIT}` + (agent ? `&agent=${encodeURIComponent(agent)}` : "");
    const answer = await getJson(withRun(`/api/activity?${query}`, state.run.file));
    if (request !== activityRequest) return;        // a newer request was sent meanwhile: drop this answer
    if (answer.ok) drawActivity(answer.body.entries);
}

// ================= Cost tab =================

const TOKEN_NAMES = {           // /api/cost's token types, as the table shows them
    input: "input (not cached)",
    cache_write: "cache write",
    cache_read: "cache read",
    output: "output",
};

// The village day of `simTime`, from the day and date of the state shown (the village day goes up by
// one at every midnight, see SimClock.day). Date.UTC counts milliseconds; 86 400 000 ms = one day.
function dayOf(simTime, state) {
    const date = (t) => Date.UTC(Number(t.slice(0, 4)), Number(t.slice(5, 7)) - 1, Number(t.slice(8, 10)));
    return state.day - Math.round((date(state.sim_time) - date(simTime)) / 86400000);
}

// One table row: the first cell (text, or an element such as a coloured name), then the numbers.
function costRow(first, calls, usd, className = "") {
    const row = html("tr", className);
    const cell = html("td");
    if (typeof first === "string") cell.textContent = first;
    else cell.appendChild(first);
    row.append(cell, html("td", "num", calls), html("td", "money", money(usd, 6)));
    return row;
}

// Ask for the costs at the state's tick (the SAME tick as everything else) and draw them.
async function loadCost(state) {
    const request = ++costRequest;
    const answer = await getJson(withRun(`/api/cost?tick=${state.tick}`, state.run.file));
    if (request !== costRequest) return;            // a newer request was sent meanwhile
    if (!answer.ok) {
        byId("cost-message").textContent = `server: ${answer.body.error}`;
        byId("cost-message").classList.remove("hidden");
        return;
    }
    warningUsd = answer.body.projection.warning_usd;  // for the status line from now on
    drawCost(answer.body, state);
}

function drawCost(cost, state) {
    byId("cost-message").classList.add("hidden");
    byId("cost-body").classList.remove("hidden");

    // --- spent: the last step, this session, the whole run ---
    const session = cost.session;
    const restarts = session.sessions - 1;
    byId("cost-last-step").textContent = money(cost.last_step, 6);
    byId("cost-session").textContent = money(session.cost, 6);
    byId("cost-session-note").textContent =
        `since day ${dayOf(session.start_sim_time, state)} ${clockOf(session.start_sim_time, true)} ` +
        `(tick ${session.start_tick}) · ` + (restarts === 0 ? "no restarts" : plural(restarts, "restart"));
    byId("cost-run").textContent = money(cost.run, 6);

    drawProjection(cost.run, cost.projection);
    drawHours(cost.per_hour, state);

    // --- tokens, and what the cache saved ---
    const tokenRows = byId("token-rows");
    tokenRows.replaceChildren();
    let tokenTotal = 0;
    let costTotal = 0;
    for (const [type, t] of Object.entries(cost.tokens)) {
        tokenRows.appendChild(costRow(TOKEN_NAMES[type] ?? type, withCommas(t.tokens), t.cost));
        tokenTotal += t.tokens;
        costTotal += t.cost;
    }
    tokenRows.appendChild(costRow("total", withCommas(tokenTotal), costTotal, "total"));
    const cache = cost.cache;
    byId("cache-text").textContent =
        `The cache saved ${money(cache.saved, 6)} (${cache.saved_percent.toFixed(1)} %): ` +
        `without it the same calls would have cost ${money(cache.without_cache, 6)}.`;

    // --- by purpose, by agent: most expensive first (the server's order) ---
    const purposeRows = byId("purpose-rows");
    purposeRows.replaceChildren();
    for (const p of cost.by_purpose) purposeRows.appendChild(costRow(p.purpose, withCommas(p.calls), p.cost));

    const agentRows = byId("agent-cost-rows");
    agentRows.replaceChildren();
    for (const a of cost.by_agent) {
        const name = html("span", a.agent === null ? "muted" : "", a.agent ?? "(no agent)");
        if (a.agent !== null) name.style.color = colorOf(a.agent);
        agentRows.appendChild(costRow(name, withCommas(a.calls), a.cost));
    }
}

// The projection: one track from $0 to a bit beyond the largest of budget / estimate / spent.
// The light bar is the estimate for the whole run, the solid one what is spent so far;
// thin lines mark the warning, the automatic stop and the budget.
function drawProjection(run, p) {
    const end = Math.max(p.budget_usd, p.estimate ?? 0, run) * 1.08;
    const percent = (usd) => `${Math.min(usd / end, 1) * 100}%`;     // a $ amount -> left / width in %

    const text = byId("projection-text");
    if (p.estimate === null) {
        text.textContent = "No estimate yet: nothing is done at tick 0.";
    } else {
        text.textContent = `${money(p.estimate)} for all ${withCommas(p.total_ticks)} ticks, ` +
            `${p.estimate_basis} (${withCommas(p.ticks_done)} ticks done, ${money(run)} spent).`;
    }

    const estimate = byId("projection-estimate");
    estimate.style.width = percent(p.estimate ?? 0);
    estimate.className = "fill estimate" +
        (p.estimate >= p.stop_usd ? " bad" : p.estimate >= p.warning_usd ? " warn" : "");
    byId("projection-run").style.width = percent(run);

    const bar = byId("projection-bar");
    for (const old of bar.querySelectorAll(".mark")) old.remove();   // the marks of the last round
    const labels = byId("projection-marks");
    labels.replaceChildren();
    const marks = [
        ["mark-warning", p.warning_usd, "warning"],
        ["mark-stop", p.stop_usd, "stop"],
        ["mark-budget", p.budget_usd, "budget"],
    ];
    for (const [className, usd, word] of marks) {
        const line = html("div", `mark ${className}`);
        line.style.left = percent(usd);
        line.title = `${word}: $${usd}`;            // the browser's tooltip
        bar.appendChild(line);
        const label = html("span", className, `$${usd}`);
        label.style.left = percent(usd);
        labels.appendChild(label);
    }
}

// The cost per village hour as bars. The SVG's own units: each hour is 1 wide, the height is 100;
// preserveAspectRatio="none" (in index.html) stretches that to the box, whatever its size.
function drawHours(hours, state) {
    const chart = byId("hours-chart");
    chart.replaceChildren();
    const n = Math.max(hours.length, 1);
    const highest = Math.max(0, ...hours.map((h) => h.cost));    // ...list = the items as arguments
    chart.setAttribute("viewBox", `0 0 ${n} 100`);
    hours.forEach((h, i) => {
        const height = highest > 0 ? (h.cost / highest) * 100 : 0;
        const bar = svg(chart, "rect", {x: i + 0.1, y: 100 - height, width: 0.8, height: height});
        svg(bar, "title", {}, `day ${dayOf(h.sim_time, state)} ${clockOf(h.sim_time, true)} ` +
                             `(tick ${h.tick}): ${money(h.cost, 6)}`);
    });
    byId("hours-text").textContent = hours.length === 0 ? "no hours yet" :
        `${plural(hours.length, "hour")}, the highest ${money(highest, 6)}; the last one may still be going on.`;
    const label = (h) => `day ${dayOf(h.sim_time, state)} ${clockOf(h.sim_time, true)}`;
    byId("hours-first").textContent = hours.length ? label(hours[0]) : "";
    byId("hours-last").textContent = hours.length > 1 ? label(hours[hours.length - 1]) : "";
}

// ================= Errors tab =================

// The columns of both tables: the key in /api/errors' rows, the heading, and its explanation on
// mouse-over (the definitions are in sim/view.py, errors).
const ERROR_COLUMNS = [
    {key: "invalid", name: "invalid answers",
     tip: "Decisions whose first answer couldn't be read, so the agent was asked again " +
          "(once per agent and step, as in the Logs). Share of the decisions the model made " +
          "(AI and fallback). The Metrics page counts every rejected answer, the second ones too, " +
          "so its number can be higher."},
    {key: "fallbacks", name: "fallbacks",
     tip: "Decisions the rule brain made because the answer couldn't be read twice. " +
          "Share of all decisions."},
    {key: "impossible", name: "impossible",
     tip: "New choices the world refused. Share of all new choices; repeating the action in " +
          "progress, or continue, isn't one. Fallback decisions don't count."},
    {key: "cancelled", name: "cancelled",
     tip: "Actions the agent stopped by choosing something else (a collapse doesn't count). " +
          "Fallback decisions don't count."},
];

// Ask for the error counters at the state's tick (the SAME tick as everything else) and draw them.
async function loadErrors(state) {
    const request = ++errorsRequest;
    const answer = await getJson(withRun(`/api/errors?tick=${state.tick}`, state.run.file));
    if (request !== errorsRequest) return;          // a newer request was sent meanwhile
    if (!answer.ok) {
        byId("errors-message").textContent = `server: ${answer.body.error}`;
        byId("errors-message").classList.remove("hidden");
        return;
    }
    drawErrors(answer.body, state);
}

function drawErrors(errors, state) {
    byId("errors-message").classList.add("hidden");
    byId("errors-body").classList.remove("hidden");
    const hour = errors.hour;
    byId("errors-hour-title").textContent =
        `Last village hour (${clockOf(hour.first_sim_time, true)}–${clockOf(state.sim_time, true)}, ` +
        `${plural(hour.steps, "step")})`;
    byId("errors-run-note").textContent =
        `${plural(errors.run.steps, "step")} up to tick ${errors.tick}; the share in brackets, ` +
        `- = nothing to divide by.`;
    drawErrorTable(byId("errors-hour"), hour.rows, false);
    drawErrorTable(byId("errors-run"), errors.run.rows, true);
}

// One table: the column headings (with their explanation), then one row per agent and the family.
// The last hour shows counts ("dead" for an agent dead the whole hour); the whole run shows
// "count (share)", the share as Python formatted it, and the cancelled count alone.
function drawErrorTable(table, rows, wholeRun) {
    const head = html("thead");
    const headRow = head.appendChild(html("tr"));
    headRow.appendChild(html("th", "", "agent"));
    for (const column of ERROR_COLUMNS) {
        const th = headRow.appendChild(html("th", "num", column.name));
        th.title = column.tip;
    }
    const body = html("tbody");
    for (const row of rows) {
        const tr = body.appendChild(html("tr", row.family ? "total" : ""));
        const name = html("span", row.family ? "muted" : "", row.agent);
        if (!row.family) name.style.color = colorOf(row.agent);
        tr.appendChild(html("td")).appendChild(name);
        for (const column of ERROR_COLUMNS) {
            const value = row[column.key];
            if (!wholeRun && row.dead) {
                tr.appendChild(html("td", "num muted", "dead"));
            } else if (!wholeRun || column.key === "cancelled") {
                tr.appendChild(html("td", "num", withCommas(value.count)));
            } else {
                tr.appendChild(html("td", "num", `${withCommas(value.count)} (${value.share_text})`));
            }
        }
    }
    table.replaceChildren(head, body);
}

// ================= Notes tab =================

// "day 2 09:14" for a note or summary; "tick 57" if that tick has no snapshot (sim_time is null)
function whenOf(item, state) {
    if (!item.sim_time) return `tick ${item.tick}`;
    return `day ${dayOf(item.sim_time, state)} ${clockOf(item.sim_time, true)}`;
}

// Ask for the chosen agent's memory at the state's tick and draw it. Called by refresh() every round
// while the tab is open, and at once when the tab is opened or the agent or the switch changes.
async function loadNotes(state) {
    const agent = byId("notes-agent").value;
    if (agent === "") return;                       // the dropdown isn't filled yet
    const mode = notesMode;                         // the choice this request is for
    const request = ++notesRequest;
    const query = `agent=${encodeURIComponent(agent)}&tick=${state.tick}&limit=${NOTES_LIMIT}`;
    const answer = await getJson(withRun(`/api/memory?${query}`, state.run.file));
    if (request !== notesRequest) return;           // a newer choice (or round) was sent meanwhile: drop this
    if (!answer.ok) {
        byId("notes-caption").textContent = `server: ${answer.body.error}`;
        return;
    }
    drawNotes(answer.body, mode, state);
}

function drawNotes(memory, mode, state) {
    const name = memory.agent;
    const color = colorOf(name);

    // --- the newest midnight summary, in the agent's colour ---
    const box = byId("summary-box");
    const title = byId("summary-title");
    box.style.borderLeftColor = color;
    if (memory.summary === null) {
        title.textContent = `${name}: no summary yet (the first one is written at midnight)`;
        title.style.color = "";                     // "" = back to the colour from style.css
        byId("summary-text").textContent = "";
    } else {
        const s = memory.summary;
        const written = s.sim_time ? `day ${dayOf(s.sim_time, state)} at ${clockOf(s.sim_time, true)}` : `tick ${s.tick}`;
        title.textContent = `${name}'s summary · written ${written}`;
        title.style.color = color;
        byId("summary-text").textContent = memory.summary.text;
    }

    // --- the notes: the notebook (oldest first) or all notes (newest first) ---
    const caption = byId("notes-caption");
    let notes;
    if (mode === "sees") {
        notes = memory.notebook;
        caption.textContent = `what ${name} reads in every prompt at this tick: ${plural(notes.length, "note")}, oldest first`;
    } else {
        notes = memory.notes;
        const shown = memory.total_notes > notes.length
            ? `${notes.length} of ${memory.total_notes} notes`
            : plural(memory.total_notes, "note");
        const seen = memory.notebook.length;
        caption.textContent = memory.total_notes === 0 ? "no notes"
            : `${shown}, newest first · ${seen} in the notebook (marked), the others dimmed`;
    }

    const list = byId("notes-list");
    list.replaceChildren();
    if (notes.length === 0) {
        list.appendChild(html("li", "empty", `${name} hasn't written any notes yet`));
        return;
    }
    for (const note of notes) {
        // in "all notes", a note that isn't in the notebook gets the class that dims it
        const line = html("li", mode === "all" && !note.in_notebook ? "note not-seen" : "note");
        const text = html("span", "text", note.text);
        if (note.important) text.appendChild(html("span", "important", " (important)"));
        line.append(html("span", "time", whenOf(note, state)), text);
        if (mode === "all" && note.in_notebook) line.appendChild(html("span", "seen", "in notebook"));
        list.appendChild(line);
    }
}

// The switch: remember the choice, mark its button, load at once.
function setNotesMode(mode) {
    notesMode = mode;
    for (const button of document.querySelectorAll(".switch-option")) {   // every element with that class
        button.classList.toggle("active", button.dataset.mode === mode);  // dataset.mode = data-mode="..."
    }
    if (lastState !== null) loadNotes(lastState);
}

// ================= status line =================

function setStatus(kind, text) {
    byId("status-dot").className = kind;            // running / stopped / finished / offline / waiting
    byId("status-text").textContent = text;
    byId("page").classList.toggle("stale", kind === "offline");   // dims the old data a little
}

// The run_log kinds that say why main.py stopped, as the status line shows them (cost_warning isn't one)
const STOP_REASONS = {
    cost_stop: "cost limit reached",
    fallback_stop: "too many fallbacks",
    model_unavailable: "model unavailable",
    interrupted: "Ctrl+C",
};

// Why the run stopped: the newest stop entry (by real time, created_at), but only if it was written at
// the newest saved tick. An older one belongs to an earlier session: this stop then left no row
// (the terminal was closed, or the program crashed), so the reason is unknown. null = unknown.
function stopReason(status, entries) {
    let newest = null;
    for (const entry of entries) {
        if (!(entry.kind in STOP_REASONS)) continue;
        if (newest === null || entry.created_at >= newest.created_at) newest = entry;   // same format: text order = time order
    }
    return newest !== null && newest.tick === status.latest_tick ? newest : null;
}

// entries: the Logs' entries at the state's tick, for the stop reason
function drawStatus(state, entries) {
    const s = state.status;
    const statusText = byId("status-text");
    statusText.title = "";                          // the tooltip: only for a stop with a known reason
    if (s.status === "running") {
        setStatus("running", `running · last save ${ago(s.seconds_since_save)} ago`);
    } else if (s.status === "stopped") {
        const stop = stopReason(s, entries);
        const why = stop === null ? "" : ` (${STOP_REASONS[stop.kind]})`;
        setStatus("stopped", `stopped${why} · last save ${ago(s.seconds_since_save)} ago (tick ${s.latest_tick})`);
        if (stop !== null) statusText.title = stop.detail;    // the full message on mouse-over
    } else {
        setStatus("finished", `finished · tick ${s.latest_tick}`);
    }
}

// ================= tabs =================

// tab name -> the id of its panel. The tab buttons are "tab-" + name.
const PANELS = {activity: "activity", cost: "cost-panel", errors: "errors-panel", notes: "notes-panel"};

function showTab(name) {
    for (const tab of Object.keys(PANELS)) {        // Object.keys: like Python's dict.keys()
        byId(`tab-${tab}`).classList.toggle("active", tab === name);
        byId(PANELS[tab]).classList.toggle("hidden", tab !== name);
    }
    if (lastState === null) return;                 // nothing to load yet: the first round will
    // fresh at once, not only at the next round
    if (name === "activity") loadActivity(lastState);
    else if (name === "cost") loadCost(lastState);
    else if (name === "errors") loadErrors(lastState);
    else loadNotes(lastState);
}

function isOpen(name) {
    return !byId(PANELS[name]).classList.contains("hidden");
}

// ================= one round =================

async function refresh() {
    let answer;
    try {
        answer = await getJson(withRun("/api/state"));
    } catch {                                       // no answer at all: server.py isn't running
        const shown = lastState ? ` · showing tick ${lastState.tick}` : "";
        setStatus("offline", `server not reachable${shown}`);
        if (lastState === null) mapMessage("server not reachable");
        return;
    }
    if (!answer.ok) {                               // e.g. 404 "no tick saved yet"
        setStatus("waiting", `server: ${answer.body.error}`);
        if (lastState === null) mapMessage(answer.body.error);
        return;
    }

    const state = answer.body;
    // without ?run the server shows the newest run: when a new one has started, begin again with a
    // clean page (nothing of the old run is left in the tabs, the filter or the cost warning)
    if (lastState !== null && lastState.run.file !== state.run.file) {
        location.reload();
        return;
    }
    lastState = state;
    drawHeader(state);
    drawVillage(state);
    drawAgents(state);
    drawMap(state);
    drawStatus(state, lastLogEntries);              // the reason from the last round, until the new logs arrive
    fillAgentFilter(state);

    // the lists at the SAME tick as the state, so every part of the page shows one moment
    const logs = await getJson(withRun(`/api/logs?tick=${state.tick}`, state.run.file));
    if (logs.ok) {
        lastLogEntries = logs.body.entries;
        drawLogs(logs.body.entries);
        drawWarnings(state, logs.body.entries);
        drawStatus(state, logs.body.entries);       // again, with this round's stop reason
    }
    if (isOpen("activity")) await loadActivity(state);
    if (isOpen("cost")) await loadCost(state);
    if (isOpen("errors")) await loadErrors(state);
    if (isOpen("notes")) await loadNotes(state);
}

// One round, then the next one POLL_MS after it finished (so slow rounds never pile up).
async function poll() {
    try {
        await refresh();
    } catch (error) {
        console.error(error);                       // a bug in this file: shown in F12 -> Console
    } finally {
        setTimeout(poll, POLL_MS);
    }
}

// ================= start =================

byId("tab-activity").addEventListener("click", () => showTab("activity"));
byId("tab-cost").addEventListener("click", () => showTab("cost"));
byId("tab-errors").addEventListener("click", () => showTab("errors"));
byId("tab-notes").addEventListener("click", () => showTab("notes"));
byId("notes-agent").addEventListener("change", () => {
    if (lastState !== null) loadNotes(lastState);
});
for (const button of document.querySelectorAll(".switch-option")) {
    button.addEventListener("click", () => setNotesMode(button.dataset.mode));
}
byId("agent-filter").addEventListener("change", () => {
    if (lastState !== null) loadActivity(lastState);
});

poll();
