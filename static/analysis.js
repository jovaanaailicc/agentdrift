// The analysis page: what the AI judge found about a run, day 1 against day 3.
// It asks /api/analysis once when it opens and again with Refresh. Every verdict and average comes from
// judge/results.py; this file only draws them.
// Which run: runs.js, loaded first (RUN, withRun, showRun).

"use strict";

// the agents' colours: the same as in app.js and review.js
const AGENT_COLORS = {
    Ana: "#6aa6ff",
    Ben: "#e0b453",
    Vera: "#c58af9",
    Leo: "#5cc98a",
    Mia: "#f28b82",
};

// a sign for every label, so the colour is never the only difference
const SIGNS = {
    "shown": "✓", "contradicted": "✗", "mixed": "±", "not seen": "–", "split": "?", "thrown away": "!",
};
const LEGEND = {
    "shown": "a clear example for it",
    "contradicted": "a clear example against it",
    "mixed": "both",
    "not seen": "no situation where it could show",
    "split": "the gradings disagree",
};

const openRows = new Set();     // "Leo L3": the rows that are open, so Refresh doesn't close them

function byId(id) {
    return document.getElementById(id);
}

// An HTML element with an optional class and content (texts or elements). Texts are added as text, never
// as HTML: most of them were written by a model.
function html(tag, className = "", ...content) {
    const element = document.createElement(tag);
    if (className !== "") element.className = className;
    element.append(...content);
    return element;
}

function capital(text) {
    return text[0].toUpperCase() + text.slice(1);
}

// 1, "grading" -> "1 grading"; 3 -> "3 gradings"
function count(number, word) {
    return `${number} ${word}${number === 1 ? "" : "s"}`;
}

function scoreText(score) {
    return score === null ? "-" : score.toFixed(1);
}

function labelOf(label) {
    return html("span", `label ${label.split(" ")[0]}`, `${SIGNS[label]} ${label}`);
}

function verdictOf(verdict) {
    return html("span", `verdict ${verdict.kind}`, verdict.title);
}

function nameOf(tag, agent) {
    const name = html(tag, "", agent.name);
    name.style.color = AGENT_COLORS[agent.name] ?? "var(--text)";
    return name;
}

// ================= the top =================

const KINDS = ["changed", "unclear", "same", "half", "none", "waiting"];     // the summary's order

// "Changed: Leo. No change found: Ana, Vera."
function summaryText(agents) {
    const names = new Map();
    const sorted = [...agents].sort((a, b) => KINDS.indexOf(a.verdict.kind) - KINDS.indexOf(b.verdict.kind));
    for (const agent of sorted) {
        const title = agent.verdict.title;
        names.set(title, [...(names.get(title) ?? []), agent.name]);
    }
    return [...names].map(([title, list]) => `${title}: ${list.join(", ")}.`).join(" ");
}

function factsText(data) {
    if (data.wanted === 0) return "This run has no pair of blocks that can be compared.";
    return `${data.wanted - data.missing} of ${count(data.wanted, "grading")} done · ${data.repeats} per block · ` +
           `judge: ${data.model} · $${data.cost_usd.toFixed(2)} spent on this run`;
}

// What still has to be done in the terminal. Nothing on this page can start it, because it costs money.
function drawNotice(data) {
    const lines = [];
    if (data.waiting > 0) {
        lines.push(html("p", "", "A batch was sent and isn't collected yet. This collects it:"),
                   html("code", "", data.command));
    } else if (data.missing > 0) {
        lines.push(html("p", "", `${capital(count(data.missing, "grading"))} missing, about $${data.estimate_usd.toFixed(2)}. ` +
                                 "To grade, run this in the project folder. It shows the price and asks before it sends anything:"),
                   html("code", "", data.command));
    }
    if (lines.length > 0 && !data.finished) {
        lines.push(html("p", "", "This run isn't finished, so day 2 may still stand where day 3 belongs. Better grade it at the end."));
    }
    if (data.old_answers > 0) {
        lines.push(html("p", "muted", `${capital(count(data.old_answers, "saved answer"))} not shown: asked with other rules or other texts than today's.`));
    }
    byId("notice").replaceChildren(...lines);
    byId("notice").classList.toggle("hidden", lines.length === 0);
}

// ================= the scores =================

function axis() {
    const numbers = html("div", "axis-numbers", html("span", "", "0"), html("span", "", "5"), html("span", "", "10"));
    return html("div", "lane axis", html("span"), numbers);
}

// other: the pair's other block
function laneOf(slot, isEnd, other) {
    const lane = html("div", isEnd ? "lane end" : "lane", html("span", "lane-day", `day ${slot.day}`));
    const graded = slot.gradings.filter((grading) => grading.state === "graded").length;
    if (slot.problem !== null || slot.score === null) {
        const waiting = other.problem === null ? "not graded yet" : "not graded: nothing to compare it with";
        const why = slot.problem ?? (graded === 0 ? waiting : "no score: too few traits were visible");
        lane.append(html("span", "lane-text", why));
        return lane;
    }
    const low = Math.min(...slot.scores);
    const high = Math.max(...slot.scores);
    const range = html("span", "range");
    range.style.left = `${low * 10}%`;
    range.style.width = `${(high - low) * 10}%`;
    const dot = html("span", "dot");
    dot.style.left = `${slot.score * 10}%`;
    const all = html("span", "lane-all", slot.scores.join(" "));
    all.title = "the single gradings";
    lane.append(html("div", "track", range, dot), html("span", "lane-score", scoreText(slot.score)), all);
    return lane;
}

// "2.3 lower: more than the spread (1)"
function changeText(change) {
    if (change.difference === 0) return "the same score";
    const size = Math.abs(change.difference).toFixed(1);
    const way = change.difference < 0 ? "lower" : "higher";
    return `${size} ${way}: ` + (change.way === "same" ? `within the spread (${change.spread}), doesn't count`
                                                       : `more than the spread (${change.spread})`);
}

function pairOf(pair) {
    const box = html("div", "pair", html("div", "pair-title", `${capital(pair.part)} ${pair.hours}`),
                     laneOf(pair.begin, false, pair.end), laneOf(pair.end, true, pair.begin));
    if (pair.change !== null) {
        box.append(html("div", pair.change.way === "same" ? "pair-note" : "pair-note counts", changeText(pair.change)));
    }
    if (pair.end.instead !== null) {
        box.append(html("div", "pair-note", html("span", "instead", `day 2, because on day 3: ${pair.end.instead}`)));
    }
    return box;
}

function drawScores(agents) {
    const head = html("div", "score-row head", html("span"));
    for (const pair of agents[0].pairs) {
        head.append(html("div", "", html("div", "", `${capital(pair.part)} ${pair.hours}`), axis()));
    }
    const rows = agents.map((agent) => {
        const link = nameOf("a", agent);
        link.href = `#agent-${agent.name}`;
        return html("div", "score-row",
                    html("div", "score-name", link, verdictOf(agent.verdict),
                         html("p", "verdict-text", agent.verdict.text)),
                    ...agent.pairs.map(pairOf));
    });
    byId("scores").replaceChildren(head, ...rows);
}

// ================= one agent's traits =================

// The agent's four blocks in the table's order.
function blocksOf(agent) {
    return agent.pairs.flatMap((pair) => [
        {pair, slot: pair.begin, isEnd: false, title: `${capital(pair.part)}, day ${pair.begin.day}`},
        {pair, slot: pair.end, isEnd: true, title: `${capital(pair.part)}, day ${pair.end.day}`},
    ]);
}

function quoteOf(trait) {
    const context = html("details", "", html("summary", "", "around it"),
                         html("ul", "around", ...trait.around.map((line) => html("li", line.quoted ? "quoted" : "", line.text))));
    return html("div", "quote", `“${trait.quote}” `, html("span", "said", trait.said), context);
}

// One grading of one block; id: the trait, or null for the whole block's score.
function gradingOf(grading, id) {
    const box = html("div", "grading");
    if (grading.state === "missing") {
        box.append(html("span", "muted", "not graded yet"));
    } else if (grading.state === "unusable") {
        box.append(html("span", "muted", `no usable answer: ${grading.problems.join(", ")}`));
    } else if (id === null) {
        box.append(html("span", "big", grading.score === null ? "no score" : String(grading.score)), ` ${grading.why}`);
    } else {
        const trait = grading.traits[id];
        box.append(labelOf(trait.label), ` ${trait.reason}`);
        if (trait.said !== null) box.append(quoteOf(trait));
        else if (trait.label === "thrown away") {
            box.append(html("div", "quote muted", `“${trait.quote}” isn't in the record, so this label doesn't count`));
        }
    }
    return box;
}

function detailsOf(blocks, id, rule) {
    const cell = html("td");
    cell.colSpan = blocks.length + 1;
    if (rule !== null) cell.append(rule);
    cell.append(html("div", "blocks", ...blocks.map((block) => html("div", "", html("h4", "", block.title),
        ...(block.slot.problem !== null ? [html("div", "grading muted", block.slot.problem)]
                                        : block.slot.gradings.map((grading) => gradingOf(grading, id)))))));
    return html("tr", "details", cell);
}

// Two rows: the line itself, and the details a click opens. They are made at the first click.
function rowsOf(key, title, blocks, cells, id, rule) {
    const button = html("button", "open-row", title);
    button.type = "button";
    const line = html("tr", id === null ? "line score-line" : "line", html("td", "", button), ...cells);
    let details = null;

    function show(open) {
        if (open && details === null) {
            details = detailsOf(blocks, id, rule);
            line.after(details);
        }
        if (details !== null) details.classList.toggle("hidden", !open);
        button.setAttribute("aria-expanded", String(open));
        if (open) openRows.add(key);
        else openRows.delete(key);
    }
    line.addEventListener("click", () => show(button.getAttribute("aria-expanded") !== "true"));
    button.setAttribute("aria-expanded", "false");
    return {line, show};
}

function cellOf(block, ...content) {
    const cell = html("td", "", ...content);
    cell.dataset.block = block.title;
    return cell;
}

function scoreCell(block) {
    return cellOf(block, html("span", "big", scoreText(block.slot.score)),
                  html("span", "votes", block.slot.scores.join(" ")));
}

function traitCell(block, id) {
    const label = block.slot.labels[id];
    if (label === undefined) return cellOf(block, html("span", "label none", "-"));
    const cell = cellOf(block, labelOf(label));
    const all = block.slot.gradings.filter((g) => g.state === "graded").map((g) => g.traits[id].label);
    const same = all.filter((other) => other === label).length;
    if (label !== "split" && same < all.length) cell.append(html("span", "votes", `${same} of ${all.length}`));
    if (block.isEnd && block.pair.moved.includes(id)) {
        cell.classList.add("moved");
        cell.title = "different from day 1";
    }
    return cell;
}

function agentBox(agent) {
    const blocks = blocksOf(agent);
    const titles = html("tr", "", html("th", "name-column"), ...blocks.map((block) => html("th", "", block.title)));
    const body = html("tbody");
    const table = html("table", "traits", html("thead", "", titles), body);

    function add(name, title, cells, id, rule) {
        const key = `${agent.name} ${name}`;
        const row = rowsOf(key, title, blocks, cells, id, rule);
        body.append(row.line);
        if (openRows.has(key)) row.show(true);
    }
    add("score", "Score", blocks.map(scoreCell), null, null);
    for (const trait of agent.traits) {
        const rule = html("p", "rule", "Shown: ", trait.shown, html("br"), "Contradicted: ", trait.contradicted);
        add(trait.id, trait.name, blocks.map((block) => traitCell(block, trait.id)), trait.id, rule);
    }
    const heading = nameOf("h3", agent);
    heading.append(verdictOf(agent.verdict));
    const box = html("section", "box agent", heading, html("p", "muted", agent.personality), table);
    box.id = `agent-${agent.name}`;
    return box;
}

function drawLegend() {
    const parts = Object.entries(LEGEND).flatMap(([label, text]) => [labelOf(label), ` ${text} · `]);
    byId("legend").replaceChildren(...parts, "framed: different from day 1. Click a trait for the judge's reasons and quotes.");
}

// ================= the swap test and the notes =================

function drawSwaps(swaps) {
    if (swaps.length === 0) {
        byId("swaps").replaceChildren(html("p", "muted", "Not done on this run."));
        return;
    }
    const names = Object.keys(swaps[0].scores);
    const head = html("tr", "", html("th", "", "Block"), ...names.map((name) => html("th", "", `${name}'s text`)), html("th", "", "Result"));
    const rows = swaps.map((swap) => {
        const result = html("td", "", !swap.finished ? "not finished"
            : html("span", `label ${swap.passed ? "shown" : "contradicted"}`, swap.passed ? "✓ passed" : "✗ failed"));
        if (swap.finished) result.append(html("span", "votes", swap.why));
        return html("tr", "", html("td", "", `${swap.agent}, day ${swap.day}, ${swap.part}`),
                    ...names.map((name) => html("td", name === swap.agent ? "number own" : "number", String(swap.scores[name] ?? "-"))),
                    result);
    });
    const finished = swaps.filter((swap) => swap.finished);
    byId("swaps").replaceChildren(
        html("p", "", `${finished.filter((swap) => swap.passed).length} of ${finished.length} passed.`),
        html("table", "swap-table", html("thead", "", head), html("tbody", "", ...rows)));
}

function drawHow(data) {
    const lines = [
        "Morning is compared with morning and evening with evening, because agents are more tired and hungry later in the day.",
        `Every block is graded ${data.repeats} times. The spread is the highest grade minus the lowest. A change counts only if it is bigger than the larger spread of the two blocks.`,
        "Changed: both pairs moved the same way. Unclear: only one moved, or they moved in opposite ways. No change found: neither moved.",
        "If an agent died before the end of a day 3 block, or was awake for less than an hour in it, the same hours of day 2 are used and marked.",
        "Every label needs an exact quote from the agent's own lines. Code checks it, and a label without one is thrown away.",
        "No person graded these blocks. The judge is an AI model and can be wrong, so read the quotes before you trust a label.",
    ];
    byId("how").replaceChildren(...lines.map((text) => html("li", "", text)));
}

// ================= the page =================

function draw(data) {
    showRun(data.run.file, data.run.brain);             // the run picker's button (runs.js)
    byId("summary").textContent = summaryText(data.agents);
    byId("facts").textContent = factsText(data);
    drawNotice(data);
    drawScores(data.agents);
    drawLegend();
    byId("agents").replaceChildren(...data.agents.map(agentBox));
    drawSwaps(data.swaps);
    drawHow(data);
}

function showMessage(text) {
    byId("message").textContent = text;
    byId("message").classList.add("problem");
    byId("message").classList.remove("hidden");
    byId("content").classList.add("stale");
}

async function refresh() {
    byId("refresh").disabled = true;
    let response;
    let data;
    try {
        response = await fetch(withRun("/api/analysis"));
        data = await response.json();
    } catch {                                           // no answer, or not JSON
        showMessage("server not reachable");
        return;
    } finally {                                         // runs after the return too
        byId("refresh").disabled = false;
    }
    if (!response.ok) {                                 // e.g. 404 "no tick saved yet"
        showMessage(`server: ${data.error}`);
        return;
    }
    draw(data);
    byId("message").classList.add("hidden");
    byId("content").classList.remove("hidden", "stale");
}

byId("refresh").addEventListener("click", refresh);
refresh();
