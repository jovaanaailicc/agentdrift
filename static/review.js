// The Agent review page: one card per agent with its numbers now and what changed them.
// Every POLL_MS it asks /api/review for the newest state and redraws the cards. The lines' texts come
// from sim/view.py (review); this file only formats times and numbers.
// Which run: runs.js, loaded first (RUN, withRun, showRun).

"use strict";

const POLL_MS = 3000;           // one round every 3 s (counted from the end of the previous round)

// a need is "bad" (red) at these values, and the agents' colours: the same as in app.js
const BAD = {
    hunger: (value) => value >= 8,
    energy: (value) => value <= 2,
    social: (value) => value <= 2,
};
const AGENT_COLORS = {
    Ana: "#6aa6ff",
    Ben: "#e0b453",
    Vera: "#c58af9",
    Leo: "#5cc98a",
    Mia: "#f28b82",
};

// an action in progress, as words; "go" and "give" are in doingText
const DOING = {
    pick: "picking berries", eat: "eating", store: "storing", take: "taking from storage",
    plant: "planting", harvest: "harvesting", chop: "chopping wood", add_wood: "putting wood on the hearth",
    light: "lighting the fire", talk: "talking", rest: "resting",
};

let hours = 3;                  // the chosen button
let reviewRequest = 0;          // numbers each request, so a late, older answer is ignored

function byId(id) {
    return document.getElementById(id);
}

// An HTML element with an optional class and text. textContent, never innerHTML.
function html(tag, className = "", text = null) {
    const element = document.createElement(tag);
    if (className !== "") element.className = className;
    if (text !== null) element.textContent = text;
    return element;
}

// "2026-12-09 09:14:30" -> "09:14"
function clockOf(simTime) {
    return simTime.slice(11, 16);
}

// ================= one card =================

// "walking from house to north_bush (3 of 9 min)", "resting at house (9 of 30 min)", "asleep at house"
function doingText(agent) {
    if (agent.dead) return `dead, at ${agent.place}`;
    if (agent.asleep) return `asleep at ${agent.place}`;
    const action = agent.action;
    if (action === null) return `doing nothing at ${agent.place}`;
    const time = ` (${Math.floor(action.progress / 60)} of ${Math.floor(action.duration / 60)} min)`;
    if (action.name === "go") return `walking from ${agent.place} to ${action.target}${time}`;
    if (action.name === "give") return `giving ${action.target} to ${action.to} at ${agent.place}${time}`;
    const what = ["eat", "store"].includes(action.name) ? ` ${action.target}` : "";
    return `${DOING[action.name] ?? action.name}${what} at ${agent.place}${time}`;
}

// 9 -> "9" (a whole number it reached), 8.417 -> "8.4" (where an action left it)
function numberText(value) {
    return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

function needRow(name, need) {
    const row = html("tr");
    const last = need.last === null ? "" : `${need.last.way} to ${numberText(need.last.to)} at ${clockOf(need.last.sim_time)}`;
    row.append(
        html("th", "", name),
        html("td", BAD[name](need.value) ? "now bad" : "now", need.value.toFixed(1)),
        html("td", "muted", last),
        html("td", "range", `${need.start.toFixed(1)} → ${need.value.toFixed(1)}`),
    );
    return row;
}

function lineOf(entry) {
    // "hunger up to 9" is red like the number would be
    const reached = entry.kind === "need" ? entry.text.match(/^(\w+) (?:up|down) to (\d+)$/) : null;
    const bad = reached !== null && BAD[reached[1]](Number(reached[2]));
    // "line-": style.css already has a .need (the live page's bar)
    const line = html("li", `line-${entry.kind}` + (bad ? " bad" : ""));
    const from = clockOf(entry.first_time);
    const to = clockOf(entry.sim_time);
    const what = html("span", "what", entry.text);
    if (entry.change !== null) {
        const {need, before, after} = entry.change;
        const [a, b] = [before.toFixed(1), after.toFixed(1)];
        what.append(": ", html("span", "change", a === b ? `${need} stays ${b}` : `${need} ${a} → ${b}`));
    }
    line.append(html("span", "when", from === to ? to : `${from}–${to}`), what);
    return line;
}

function cardOf(agent) {
    const since = clockOf(agent.first_sim_time);
    const card = html("section", "box");

    const name = html("h2", "agent-name", agent.name);
    name.style.color = AGENT_COLORS[agent.name] ?? "var(--text)";
    if (agent.dead) name.appendChild(html("span", "badge", "dead"));
    else if (agent.asleep) name.appendChild(html("span", "badge", "asleep"));

    const needs = html("table", "review-needs");
    needs.title = `right column: from ${since} until ${agent.died === null ? "now" : "its death"}`;
    for (const [need, values] of Object.entries(agent.needs)) needs.appendChild(needRow(need, values));
    card.append(name, html("p", "agent-doing", doingText(agent)), needs);

    if (agent.starving !== null) {
        card.appendChild(html("p", "starving", `hunger 10 since ${clockOf(agent.starving.since)}: ` +
                              `dies at ${clockOf(agent.starving.dies_at)} if it doesn't eat`));
    }

    if (agent.died !== null) {                          // its hours end at its death, not now
        const start = agent.full ? "" : " (the run's start)";
        card.appendChild(html("p", "starving", `died on day ${agent.died.day} at ${clockOf(agent.died.sim_time)}; ` +
                              `below: what led to it, since ${since}${start}`));
    }

    const lines = html("ol", "review-lines");
    for (const entry of agent.entries) lines.appendChild(lineOf(entry));
    if (agent.entries.length === 0) lines.appendChild(html("li", "muted", "nothing changed"));
    card.appendChild(lines);
    return card;
}

// ================= the page =================

function setStatus(text, problem = false) {
    byId("review-status").textContent = text;
    byId("review-status").classList.toggle("problem", problem);
}

function draw(review) {
    showRun(review.run.file, review.run.brain);         // the run picker's button (runs.js)
    byId("day").textContent = review.day;
    byId("time").textContent = clockOf(review.sim_time);
    byId("cards").replaceChildren(...review.agents.map(cardOf));
    const living = review.agents.find((agent) => agent.died === null);      // the same hours for all of them
    const since = living === undefined ? "everyone is dead"
        : `since ${clockOf(living.first_sim_time)}${living.full ? "" : " (the run's start)"}`;
    setStatus(`${since} · run ${review.status.status}`);
}

async function refresh() {
    const request = ++reviewRequest;
    let response;
    let body;
    try {
        response = await fetch(withRun(`/api/review?hours=${hours}`));
        body = await response.json();
    } catch {                                           // no answer, or not JSON
        if (request !== reviewRequest) return;
        byId("cards").classList.add("stale");
        setStatus("server not reachable", true);
        return;
    }
    if (request !== reviewRequest) return;              // another button was clicked meanwhile
    byId("cards").classList.toggle("stale", !response.ok);
    if (!response.ok) {                                 // e.g. 404 "no tick saved yet"
        setStatus(`server: ${body.error}`, true);
        return;
    }
    draw(body);
}

// One round, then the next one POLL_MS after it finished (so slow rounds never pile up).
async function poll() {
    try {
        await refresh();
    } catch (error) {
        console.error(error);                           // a bug in this file: shown in F12 -> Console
    } finally {
        setTimeout(poll, POLL_MS);
    }
}

for (const button of document.querySelectorAll(".switch-option")) {
    button.addEventListener("click", () => {
        hours = Number(button.dataset.hours);
        for (const other of document.querySelectorAll(".switch-option")) {
            other.classList.toggle("active", other === button);
        }
        refresh().catch(console.error);
    });
}

poll();
