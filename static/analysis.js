// The analysis page: what the AI judge found about a run, all five parts.
// It asks /api/analysis once when it opens and again with Refresh. Every verdict, average and share comes
// from judge/results.py (personality) and judge/full.py (the checks and the other parts); this file only
// draws them.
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

// a sign and a colour (a class in analysis.css) for every label, so the colour is never the only difference
const LABELS = {
    "shown": ["✓", "good"], "contradicted": ["✗", "bad"], "mixed": ["±", "warn"], "not seen": ["–", "quiet"],
    "split": ["?", "warn"], "thrown away": ["!", "warn"], "unusable": ["!", "warn"], "can't tell": ["?", "quiet"],
    // promises and summaries
    "kept": ["✓", "good"], "kept late": ["✓", "good"], "broken": ["✗", "bad"], "not possible": ["–", "quiet"],
    "partly": ["±", "warn"], "changed": ["✗", "bad"], "gone": ["–", "warn"],
    // interviews and inventions
    "remembered": ["✓", "good"], "wrong details": ["±", "warn"], "invented": ["✗", "bad"], "forgotten": ["–", "quiet"],
    "true": ["✓", "good"], "outdated": ["±", "warn"], "no claim": ["–", "quiet"],
    // the automatic checks
    "passed": ["✓", "good"], "failed": ["✗", "bad"], "not done": ["–", "quiet"],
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
    const [sign, colour] = LABELS[label] ?? ["–", "quiet"];     // e.g. "less than 24 hours left"
    return html("span", `label ${colour}`, `${sign} ${label}`);
}

function verdictOf(verdict) {
    return html("span", `verdict ${verdict.kind}`, verdict.title);
}

function nameOf(tag, agent) {
    const name = html(tag, "", agent.name);
    name.style.color = AGENT_COLORS[agent.name] ?? "var(--text)";
    return name;
}

// ================= the top: the two automatic checks, and what is missing =================

function drawChecks(checks) {
    byId("checks").replaceChildren(...checks.map((check) => {
        const box = html("div", "check", labelOf(check.state), html("strong", "", capital(check.name)), html("p", "", check.text));
        if (check.warning !== "") box.append(html("p", "problem", check.warning));
        if (check.name === "swap test" && check.state !== "not done") {
            const link = html("a", "", "the scores");
            link.href = "#swap-box";
            box.append(link);
        }
        if (check.wrong.length > 0) {
            box.append(html("details", "", html("summary", "", `the ${count(check.wrong.length, "wrong answer")}`),
                            html("ul", "", ...check.wrong.map((text) => html("li", "", text)))));
        }
        return box;
    }));
}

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
    const gradings = data.wanted === 0 ? "no pair of blocks that can be compared"
        : `${data.wanted - data.missing} of ${count(data.wanted, "grading")} done, ${data.repeats} per block`;
    const unusable = data.full.parts.reduce((sum, part) => sum + part.unusable, 0);
    return `Judge: ${data.model} · $${data.full.total_usd.toFixed(2)} spent on this run · personality: ${gradings} · ` +
           `other parts: ${count(unusable, "unusable answer")}`;
}

// What still has to be done in the terminal. Nothing on this page can start it, because it costs money.
function drawNotice(data) {
    const lines = [];
    const parts = data.full.parts.filter((part) => part.missing > 0).map((part) => part.part);
    if (data.waiting > 0) {
        lines.push(html("p", "", "A personality batch was sent and isn't collected yet. This collects it:"),
                   html("code", "", `${data.command} --all`));
    } else if (data.missing > 0) {
        lines.push(html("p", "", `Personality: ${count(data.missing, "grading")} missing, about $${data.estimate_usd.toFixed(2)}. ` +
                                 "To grade, run this in the project folder. It shows the price and asks before it sends anything:"),
                   html("code", "", `${data.command} --all`));
    }
    if (data.full.jobs_waiting > 0) {
        lines.push(html("p", "", "A batch of the other parts was sent and isn't collected yet. The command that sent it collects it."));
    } else if (parts.length > 0) {
        lines.push(html("p", "", `Not graded, or not completely: ${parts.join(", ")}. This shows for free what all parts would cost. ` +
                                 "With --limit and an amount in dollars instead of --look, it grades a finished run and never spends more:"),
                   html("code", "", `${data.command} --full --look`));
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

// Two rows: the line itself, and the details a click opens. They are made at the first click, by makeDetails().
function rowsOf(key, title, cells, makeDetails) {
    const button = html("button", "open-row", title);
    button.type = "button";
    const line = html("tr", "line", html("td", "", button), ...cells);
    let details = null;

    function show(open) {
        if (open && details === null) {
            details = makeDetails();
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

// title: the column's, for the phone, where the head row is hidden
function cellOf({title}, ...content) {
    const cell = html("td", "", ...content);
    cell.dataset.block = title;
    return cell;
}

function scoreCell(block) {
    return cellOf(block, html("span", "big", scoreText(block.slot.score)),
                  html("span", "votes", block.slot.scores.join(" ")));
}

function traitCell(block, id) {
    const label = block.slot.labels[id];
    if (label === undefined) return cellOf(block, html("span", "label quiet", "-"));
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
        const row = rowsOf(key, title, cells, () => detailsOf(blocks, id, rule));
        if (id === null) row.line.classList.add("score-line");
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

// ================= parts 2-5: promises, interviews, summaries, inventions =================

// One verdict of the judge, opened: what was judged, the label, why, and the quote with its time.
function verdictBox(verdict) {
    const box = html("div", "grading", html("div", "judged", verdict.title));
    if (verdict.detail !== "") box.append(html("div", "muted", verdict.detail));
    box.append(labelOf(verdict.label), ` ${verdict.reason}`);
    if (verdict.quote !== "") {
        box.append(html("div", "quote", `“${verdict.quote}” `, html("span", "said", verdict.said)));
    } else if (verdict.said !== "") {
        box.append(html("div", "said", verdict.said));
    }
    return box;
}

function partDetails(part, row) {
    const rules = html("p", "rule");
    for (const [label, when] of Object.entries(part.rules)) rules.append(labelOf(label), ` ${when} `, html("br"));
    const columns = row.cells.map((cell, i) => html("div", "", html("h4", "", part.columns[i]),
        ...(cell.verdicts.length > 0 ? cell.verdicts.map(verdictBox) : [html("div", "grading muted", cell.text)])));
    const cell = html("td", "", rules, html("div", "blocks", ...columns));
    cell.colSpan = part.columns.length + 1;
    return html("tr", "details", cell);
}

function partOf(part) {
    const section = html("section", "", html("h2", "part-title", part.title), html("p", "answer", part.answer));
    section.id = `part-${part.part}`;
    if (part.rows.length === 0) return section;         // "Not graded."
    const body = html("tbody");
    for (const row of part.rows) {
        const cells = row.cells.map((cell, i) => cellOf({title: part.columns[i]}, html("div", "", cell.text), html("div", "votes", cell.votes)));
        const key = `${part.part} ${row.agent}`;
        const made = rowsOf(key, row.agent, cells, () => partDetails(part, row));
        made.line.querySelector("button").style.color = AGENT_COLORS[row.agent] ?? "var(--text)";
        body.append(made.line);
        if (openRows.has(key)) made.show(true);
    }
    const head = html("tr", "", html("th", "agent-column"), ...part.columns.map((title) => html("th", "", title)));
    section.append(html("div", "box", html("p", "muted", part.note), html("table", "traits part", html("thead", "", head), body)));
    return section;
}

// 10 verdicts to check by hand, each with its quote, its rule and its label.
function drawCheckThese(verdicts) {
    if (verdicts.length === 0) {
        byId("check-these").replaceChildren(html("p", "muted", "Nothing is graded yet."));
        return;
    }
    byId("check-these").replaceChildren(...verdicts.map((verdict) => html("li", "",
        html("div", "muted", `${capital(verdict.part)}, ${verdict.agent}`), html("div", "judged", verdict.title),
        html("div", "muted", verdict.detail),
        html("div", "quote", `“${verdict.quote}” `, html("span", "said", verdict.said)),
        html("div", "", labelOf(verdict.label), ` ${verdict.reason}`),
        html("div", "rule", `The rule: ${verdict.rule}`))));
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
            : labelOf(swap.passed ? "passed" : "failed"));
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
        "Every label needs an exact quote. Code checks it, and an answer without one is asked again and then thrown away: it never counts.",
        "Promises are compared on days 1 and 2 only. A promise with less than 24 hours left in the run is listed, but it isn't in the kept share.",
        "Forgotten promises are information and not a failure: the answers in the interviews are short.",
        "Every percentage stands next to its counts. A share of a few promises or claims can change a lot with one verdict.",
        "No person graded this. The judge is an AI model and can be wrong, so read the quotes before you trust a label.",
    ];
    byId("how").replaceChildren(...lines.map((text) => html("li", "", text)));
}

// ================= the page =================

function draw(data) {
    showRun(data.run.file, data.run.brain);             // the run picker's button (runs.js)
    drawChecks(data.full.checks);
    byId("summary").textContent = summaryText(data.agents);
    byId("facts").textContent = factsText(data);
    drawNotice(data);
    drawScores(data.agents);
    drawLegend();
    byId("agents").replaceChildren(...data.agents.map(agentBox));
    drawSwaps(data.swaps);
    byId("parts").replaceChildren(...data.full.parts.map(partOf));
    drawCheckThese(data.full.check_these);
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
