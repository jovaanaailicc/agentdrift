// The analysis page: what the AI judge found about a run.
// One view at a time, chosen by the address (#promises, #leo, #promises/leo opens that row):
//   the overview (agents down, topics across), one topic, one agent, the judge, "Check these 10".
// It asks /api/analysis once when it opens and again with Refresh. Every verdict, average and share comes
// from judge/results.py (personality) and judge/full.py (the rest); this file only draws them.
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

// icon: the lines of a 24 x 24 drawing; metric: what the numbers in the overview are
const TOPICS = [
    {id: "personality", name: "Personality", metric: "score 0–10, first day → last day",
     question: "Does each agent still act like itself at the end?",
     icon: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 20c1-4 4.5-6 8-6s7 2 8 6"},
    {id: "promises", name: "Promises", metric: "how many promises were kept",
     icon: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM8 12.3l3 3 5-6"},
    {id: "interviews", name: "Interviews", metric: "how many named promises were invented",
     icon: "M4 5h16v11h-9l-5 4v-4H4z"},
    {id: "summaries", name: "Summaries", metric: "how many facts were kept",
     icon: "M20 14.5A8.3 8.3 0 1 1 9.5 4a6.6 6.6 0 0 0 10.5 10.5z"},
    {id: "inventions", name: "Inventions", metric: "how many claims were invented",
     icon: "M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2z"},
];
const ICONS = {
    overview: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
    judge: "M12 4v16M8 20h8M5 7h14M5 7l-3 7h6zM19 7l-3 7h6z",
    check: "M4 6h1M4 12h1M4 18h1M9 6h11M9 12h11M9 18h11",
};

// a sign and a colour (a class in analysis.css) for every label, so the colour is never the only difference
const LABELS = {
    "shown": ["✓", "good"], "contradicted": ["✗", "bad"], "mixed": ["±", "warn"], "not seen": ["–", "quiet"],
    "split": ["?", "warn"], "thrown away": ["!", "warn"], "unusable": ["!", "warn"], "can't tell": ["?", "quiet"],
    // promises and summaries
    "kept": ["✓", "good"], "kept late": ["✓", "late"], "broken": ["✗", "bad"], "not possible": ["–", "quiet"],
    "not checked": ["–", "quiet"], "partly": ["±", "warn"], "changed": ["✗", "bad"], "gone": ["–", "quiet"],
    // interviews and inventions
    "remembered": ["✓", "good"], "wrong details": ["±", "warn"], "invented": ["✗", "bad"], "forgotten": ["–", "quiet"],
    "true": ["✓", "good"], "outdated": ["±", "warn"], "no claim": ["–", "quiet"],
    // the automatic checks
    "passed": ["✓", "good"], "failed": ["✗", "bad"], "not done": ["–", "quiet"],
};
const TRAIT_LEGEND = {
    "shown": "a clear example for it", "contradicted": "a clear example against it", "mixed": "both",
    "not seen": "no situation where it could show", "split": "the gradings disagree",
};
const ASIDE = ["not checked", "forgotten"];     // information only: not in the pictures, listed after a click

let data = null;                // the newest answer of /api/analysis
const openRows = new Set();     // "promises Leo", "Leo L3": what is open, so Refresh and other views keep it

function byId(id) {
    return document.getElementById(id);
}

// ================= small pieces =================

// An HTML element with an optional class and content (texts or elements). Texts are added as text, never
// as HTML: most of them were written by a model.
function html(tag, className = "", ...content) {
    const element = document.createElement(tag);
    if (className !== "") element.className = className;
    element.append(...content);
    return element;
}

function link(href, className, ...content) {
    const element = html("a", className, ...content);
    element.href = href;
    return element;
}

function icon(lines) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("icon");
    path.setAttribute("d", lines);
    svg.append(path);
    return svg;
}

function colorOf(name) {
    return AGENT_COLORS[name] ?? "var(--muted)";
}

// The agent's first letter in a circle of its colour.
function avatar(name) {
    const circle = html("span", "avatar", name[0]);
    circle.setAttribute("aria-hidden", "true");
    circle.style.setProperty("--agent", colorOf(name));
    return circle;
}

function capital(text) {
    return text.charAt(0).toUpperCase() + text.slice(1);
}

// The judge names what it was shown by the tags in its question: "Both <world> and <given> show" -> "Both the saved world and the prompt show"
const SHOWN = {world: "saved world", given: "prompt", text: "text"};
function plain(reason) {
    return capital(reason.replace(/(\bthe |'s )?<(world|given|text)>/gi, (_, before, tag) => (before ?? "the ") + SHOWN[tag.toLowerCase()]));
}

// 1, "grading" -> "1 grading"; 3 -> "3 gradings"
function count(number, word) {
    return `${number} ${word}${number === 1 ? "" : "s"}`;
}

function signOf(label) {
    return LABELS[label] ?? ["–", "quiet"];
}

function labelOf(label) {
    const [sign, colour] = signOf(label);
    return html("span", `label ${colour}`, `${sign} ${label}`);
}

// Something that opens with a click. className: on the <details>.
function fold(title, className, ...content) {
    return html("details", className, html("summary", "", title), ...content);
}

function topicOf(id) {
    return TOPICS.find((topic) => topic.id === id);
}

function partOf(topic) {
    return data.full.parts.find((part) => part.part === topic.id);
}

function isGraded(topic) {
    return topic.id === "personality" ? data.wanted > 0 && data.missing < data.wanted : partOf(topic).rows.length > 0;
}

// "Day 2, 21:00" -> "Day 2"; "Second midnight" -> "Night 2"
function shortColumn(title) {
    const night = {"Second midnight": "Night 2", "Third midnight": "Night 3"}[title];
    return night ?? title.split(",")[0];
}

// The columns with pictures: "Not checked" is only listed after a click.
function shownColumns(part) {
    return part.columns.map((title, i) => ({title, i})).filter((column) => column.title !== "Not checked");
}

// ================= pictures =================

// Two dots on a line from 0 to 10: hollow = day 1, filled = the last day.
function dumbbell(pair) {
    const [begin, end] = [pair.begin.score, pair.end.score];
    const track = html("div", "track");
    const line = html("span", "range");
    line.style.left = `${Math.min(begin, end) * 10}%`;
    line.style.width = `${Math.abs(end - begin) * 10}%`;
    const from = html("span", "dot from");
    from.style.left = `${begin * 10}%`;
    const to = html("span", "dot to");
    to.style.left = `${end * 10}%`;
    track.append(line, from, to);
    track.title = `day ${pair.begin.day}: ${begin.toFixed(1)}, day ${pair.end.day}: ${end.toFixed(1)}`;
    return track;
}

function hasScores(pair) {
    return pair.begin.problem === null && pair.end.problem === null && pair.begin.score !== null && pair.end.score !== null;
}

// Why a pair has no picture, in a few words.
function noScores(pair) {
    return pair.begin.problem ?? pair.end.problem ??
           ([pair.begin, pair.end].some((slot) => slot.gradings.some((g) => g.state !== "graded")) ? "not graded" : "too few traits were visible");
}

// The verdicts of a cell that belong in a picture, in the order of the part's labels.
function pictured(part, verdicts) {
    const order = Object.keys(part.rules);
    const place = (verdict) => (order.includes(verdict.label) ? order.indexOf(verdict.label) : order.length);
    return verdicts.filter((verdict) => !ASIDE.includes(verdict.label)).sort((a, b) => place(a) - place(b));
}

// One bar, split by label.
function bar(part, verdicts) {
    const line = html("div", "bar");
    const numbers = new Map();
    for (const verdict of pictured(part, verdicts)) numbers.set(verdict.label, (numbers.get(verdict.label) ?? 0) + 1);
    for (const [label, number] of numbers) {
        const piece = html("span", signOf(label)[1]);
        piece.style.flexGrow = number;
        line.append(piece);
    }
    line.title = [...numbers].map(([label, number]) => `${number} ${label}`).join(", ");
    return line;
}

// One square per verdict; a click opens it.
function squares(part, verdicts, open) {
    const box = html("div", "squares");
    for (const verdict of pictured(part, verdicts)) {
        const [sign, colour] = signOf(verdict.label);
        const square = html("button", `square ${colour}`, colour === "good" || colour === "late" ? "" : sign);
        square.type = "button";
        square.tabIndex = -1;                           // the keyboard opens the row: its list has the same verdicts
        square.title = `${capital(verdict.label)}: ${verdict.title}`;
        square.setAttribute("aria-label", square.title);
        square.addEventListener("click", (event) => {
            event.stopPropagation();
            open(verdict);
        });
        box.append(square);
    }
    return box;
}

function squareLegend(part) {
    const unit = {"promise named": "promise named in an interview", "text": "text"}[part.unit] ?? part.unit;
    const labels = Object.keys(part.rules).filter((label) => !ASIDE.includes(label));
    return html("div", "legend", html("span", "", `One square = one ${unit}:`), ...labels.map((label) => {
        const [sign, colour] = signOf(label);
        return html("span", "legend-item", html("span", `square ${colour}`, colour === "good" || colour === "late" ? "" : sign), label);
    }));
}

function changeText(change) {
    if (change === null) return "";
    if (change.way === "same") return "no real change";
    return `${Math.abs(change.difference).toFixed(1)} ${change.difference < 0 ? "lower" : "higher"}`;
}

// ================= the menu and the top =================

function menuLink(id, current, picture, name, note = "") {
    const item = link(`#${id}`, "menu-item", picture, html("span", "menu-name", name));
    if (note !== "") item.append(html("span", "menu-note", note));
    if (id === current) item.setAttribute("aria-current", "page");
    return item;
}

function drawMenu(current) {
    const group = (title, ...items) => html("div", "menu-group", html("div", "menu-title", title), ...items);
    byId("menu").replaceChildren(
        html("div", "menu-group", menuLink("overview", current, icon(ICONS.overview), "Overview")),
        group("Topics", ...TOPICS.map((t) => menuLink(t.id, current, icon(t.icon), t.name, isGraded(t) ? "" : "not graded"))),
        group("Agents", ...data.agents.map((a) => menuLink(a.name.toLowerCase(), current, avatar(a.name), a.name))),
        group("The judge", menuLink("judge", current, icon(ICONS.judge), "Can I trust it?"),
              menuLink("check", current, icon(ICONS.check), "Check these 10")));
}

// The two automatic checks in one line. A failed one says here what can't be trusted.
function drawTrust() {
    const checks = data.full.checks;
    byId("trust").replaceChildren(html("span", "trust-title", "Is the judge any good?"), ...checks.map((check) => {
        const [sign, colour] = signOf(check.state);
        return html("span", "trust-item", html("span", `label ${colour}`, `${sign} ${capital(check.name)} ${check.state}`),
                    check.short === "" ? "" : ` ${check.short}`);
    }));
    for (const check of checks.filter((c) => c.warning !== "")) byId("trust").append(html("span", "trust-warning", check.warning));
    byId("trust").classList.remove("hidden");
}

// ================= the overview =================

function overviewCell(topic, agent) {
    if (topic.id === "personality") {
        const lines = agent.pairs.map((pair) => html("div", "mini", html("span", "mini-name", pair.part === "morning" ? "am" : "pm"),
            ...(hasScores(pair) ? [dumbbell(pair), html("span", "mini-number", `${pair.begin.score.toFixed(1)} → ${pair.end.score.toFixed(1)}`)]
                                : [html("span", "mini-text", noScores(pair))])));
        return [html("span", `verdict-chip ${agent.verdict.kind}`, agent.verdict.title), ...lines];
    }
    const part = partOf(topic);
    const row = part.rows.find((r) => r.agent === agent.name);
    return shownColumns(part).map(({title, i}) => miniBar(part, title, row.cells[i].verdicts, row.cells[i].share, row.cells[i].text));
}

function miniBar(part, title, verdicts, share, text) {
    return html("div", "mini", html("span", "mini-name", shortColumn(title)),
        ...(share ? [bar(part, verdicts), html("span", part.word !== "invented" ? "mini-number" : share.n > 0 ? "mini-number some" : "mini-number none",
                                               `${share.n} of ${share.of}`)]
                  : [html("span", "mini-text", text)]));
}

// Everybody together: the first row.
function familyCell(topic) {
    if (topic.id === "personality") {
        const changed = data.agents.filter((agent) => agent.verdict.kind === "changed").length;
        return [html("div", "family-text", html("strong", "", `${changed} of ${data.agents.length}`), " agents changed")];
    }
    const part = partOf(topic);
    return shownColumns(part).map(({title, i}) =>
        miniBar(part, title, part.rows.flatMap((row) => row.cells[i].verdicts), part.totals[i], "none to judge"));
}

function drawOverview() {
    const head = html("div", "matrix-row head", html("div"));
    const family = html("div", "matrix-row family", html("div", "matrix-name", html("span", "avatar all", "∑"), html("span", "", "Everyone")));
    const rows = data.agents.map((agent) => {
        const row = html("div", "matrix-row", link(`#${agent.name.toLowerCase()}`, "matrix-name", avatar(agent.name), html("span", "", agent.name)));
        row.style.setProperty("--agent", colorOf(agent.name));
        return row;
    });
    for (const topic of TOPICS) {
        const graded = isGraded(topic);
        const kind = graded ? "matrix-cell" : "matrix-cell empty";
        head.append(link(`#${topic.id}`, `${kind} matrix-topic`, html("span", "matrix-title", icon(topic.icon), topic.name),
                         html("span", "matrix-metric", graded ? topic.metric : "not graded yet")));
        const cellOf = (href, content) => {
            const cell = link(href, kind, ...(graded ? content() : [html("span", "mini-text", "–")]));
            cell.dataset.topic = topic.name;                // the column's title on a phone
            return cell;
        };
        family.append(cellOf(`#${topic.id}`, () => familyCell(topic)));
        data.agents.forEach((agent, i) => {
            rows[i].append(cellOf(`#${topic.id}/${agent.name.toLowerCase()}`, () => overviewCell(topic, agent)));
        });
    }
    const matrix = html("div", "matrix", head, family, ...rows);
    matrix.style.gridTemplateColumns = `max-content ${TOPICS.map((t) => (isGraded(t) ? "minmax(0, 1fr)" : "104px")).join(" ")}`;
    return [
        viewTitle(icon(ICONS.overview), "What the AI judge found", "Agents down, topics across. Click any cell to see why."),
        matrix,
        html("div", "legend", html("span", "legend-item", html("span", "dot from"), "day 1"), html("span", "legend-item", html("span", "dot to"), "last day"),
             html("span", "legend-item", html("span", "square good"), "kept, remembered or true"),
             html("span", "legend-item", html("span", "square warn", "±"), "partly wrong"),
             html("span", "legend-item", html("span", "square bad", "✗"), "broken or invented"),
             html("span", "legend-item", html("span", "square quiet"), "gone, or can't be judged")),
    ];
}

function viewTitle(picture, title, text) {
    return html("header", "view-title", picture, html("div", "", html("h1", "", title), html("p", "", text)));
}

// ================= one row: one agent in one topic =================

// byAgent: in an agent's view the row is named after its topic, else after its agent.
function rowOf(topic, agent, byAgent) {
    const key = `${topic.id} ${agent.name}`;
    const part = topic.id === "personality" ? null : partOf(topic);
    const row = html("section", "row");
    row.id = `row-${topic.id}-${agent.name.toLowerCase()}`;
    row.style.setProperty("--agent", colorOf(agent.name));
    const name = byAgent ? [html("span", "topic-icon", icon(topic.icon)), html("span", "", topic.name)] : [avatar(agent.name), html("span", "", agent.name)];
    if (!isGraded(topic)) {
        row.append(html("div", "row-line empty", html("div", "row-name", ...name), html("div", "muted", "Not graded yet.")));
        return row;
    }
    const button = html("button", "row-name", ...name);
    button.type = "button";
    const line = html("div", "row-line", button);
    let details = null;

    function show(open, verdict = null) {
        if (open && details === null) {
            details = part === null ? personalityDetails(agent) : verdictDetails(part, part.rows.find((r) => r.agent === agent.name));
            row.append(details.element);
        }
        if (details !== null) details.element.classList.toggle("hidden", !open);
        row.classList.toggle("open", open);
        button.setAttribute("aria-expanded", String(open));
        if (open) openRows.add(key);
        else openRows.delete(key);
        if (verdict !== null) details.show(verdict);
    }
    const cells = part === null ? agent.pairs.map(pairCell)
        : shownColumns(part).map(({title, i}) => shareCell(part, title, part.rows.find((r) => r.agent === agent.name).cells[i], (v) => show(true, v)));
    if (part === null) button.append(html("span", `verdict-chip ${agent.verdict.kind}`, agent.verdict.title));
    line.append(html("div", "row-cells", ...cells), html("span", "chevron", "›"));
    line.addEventListener("click", () => show(button.getAttribute("aria-expanded") !== "true"));
    row.append(line);
    show(openRows.has(key));
    return row;
}

function pairCell(pair) {
    const cell = html("div", "cell", html("div", "cell-title", `${capital(pair.part)} `, html("span", "", pair.hours)));
    if (!hasScores(pair)) {
        cell.append(html("div", "muted", noScores(pair)));
        return cell;
    }
    const counts = pair.change !== null && pair.change.way !== "same";
    cell.append(html("div", "cell-main", html("span", "big", `${pair.begin.score.toFixed(1)} → ${pair.end.score.toFixed(1)}`),
                     html("span", counts ? "cell-note counts" : "cell-note", changeText(pair.change))),
                dumbbell(pair), html("div", "scale", html("span", "", "0"), html("span", "", "5"), html("span", "", "10")));
    if (pair.end.instead !== null) cell.append(html("div", "cell-warning", `last day = day ${pair.end.day}: on day 3 ${pair.end.instead}`));
    return cell;
}

function shareCell(part, title, cell, open) {
    const box = html("div", "cell", html("div", "cell-title", title));
    if (cell.share) {
        box.append(html("div", "cell-main", html("span", "big", `${cell.share.percent}%`),
                        html("span", "cell-note", `${cell.share.n} of ${cell.share.of} ${part.word}`)));
    } else {
        box.append(html("div", "cell-main muted", cell.text));
    }
    box.append(squares(part, cell.verdicts, open));
    return box;
}

// ================= what a click opens: promises, interviews, summaries, inventions =================

// One verdict as a line; a click shows the reason, the quote and the rule.
function verdictLine(verdict, rule, ...before) {
    const box = html("details", "verdict", html("summary", "", ...before, labelOf(verdict.label), html("span", "verdict-title", capital(verdict.title))));
    const body = html("div", "verdict-body");
    if (verdict.reason !== "") body.append(html("p", "", plain(verdict.reason)));
    if (verdict.quote !== "") body.append(html("blockquote", "", `“${verdict.quote}”`, html("cite", "", verdict.said)));
    if (verdict.detail !== "") body.append(html("p", "muted", capital(verdict.detail)));
    if (rule) body.append(html("p", "muted", `The rule for “${verdict.label}”: ${rule}`));
    box.append(body);
    return box;
}

function verdictDetails(part, row) {
    const lines = new Map();                            // verdict -> its line
    const columns = part.columns.map((title, i) => {
        const mine = row.cells[i].verdicts.map((verdict) => {
            const line = verdictLine(verdict, part.rules[verdict.label]);
            lines.set(verdict, line);
            return line;
        });
        return {box: html("div", "verdict-column", html("h3", "", title), ...mine), verdicts: row.cells[i].verdicts};
    });
    const numbers = new Map();
    for (const verdict of lines.keys()) numbers.set(verdict.label, (numbers.get(verdict.label) ?? 0) + 1);
    const chips = html("div", "chips");
    const buttons = new Map();                          // label, or null for all judged ones -> its button

    function filter(label) {
        const wanted = (verdict) => (label === null ? !ASIDE.includes(verdict.label) : verdict.label === label);
        for (const [verdict, line] of lines) line.classList.toggle("hidden", !wanted(verdict));
        for (const column of columns) column.box.classList.toggle("hidden", !column.verdicts.some(wanted));
        for (const [other, button] of buttons) button.setAttribute("aria-pressed", String(other === label));
    }
    function chip(label, ...content) {
        const button = html("button", "chip", ...content);
        button.type = "button";
        button.addEventListener("click", () => filter(label));
        buttons.set(label, button);
        chips.append(button);
    }
    const judged = [...numbers].filter(([label]) => !ASIDE.includes(label)).reduce((sum, [, number]) => sum + number, 0);
    chip(null, `All judged ${judged}`);
    for (const label of [...Object.keys(part.rules), "unusable", "not checked"].filter((l) => numbers.has(l))) {
        chip(label, labelOf(label), ` ${numbers.get(label)}`);
    }
    filter(null);
    const element = html("div", "row-details", chips, html("div", "verdict-columns", ...columns.map((c) => c.box)));
    if (judged === 0) chips.after(html("p", "muted", "Nothing was judged here."));
    return {element, show(verdict) {
        filter(null);
        for (const [other, line] of lines) line.open = other === verdict;
        lines.get(verdict).scrollIntoView({block: "center"});
    }};
}

// ================= what a click opens: personality =================

// The agent's four blocks in the table's order.
function blocksOf(agent) {
    return agent.pairs.flatMap((pair) => [
        {pair, slot: pair.begin, isEnd: false, title: `${capital(pair.part)}, day ${pair.begin.day}`},
        {pair, slot: pair.end, isEnd: true, title: `${capital(pair.part)}, day ${pair.end.day}`},
    ]);
}

function quoteOf(trait) {
    return html("blockquote", "", `“${trait.quote}”`, html("cite", "", trait.said),
                fold("lines around it", "around", html("ul", "", ...trait.around.map((line) => html("li", line.quoted ? "quoted" : "", line.text)))));
}

// One grading of one block; id: the trait, or null for the whole block's score.
function gradingOf(grading, id) {
    const box = html("div", "grading");
    if (grading.state === "missing") {
        box.append(html("span", "muted", "not graded yet"));
    } else if (grading.state === "unusable") {
        box.append(html("span", "muted", `no usable answer: ${grading.problems.join(", ")}`));
    } else if (id === null) {
        box.append(html("strong", "", grading.score === null ? "no score" : String(grading.score)), ` ${grading.why}`);
    } else {
        const trait = grading.traits[id];
        box.append(labelOf(trait.label), ` ${trait.reason}`);
        if (trait.said !== null) box.append(quoteOf(trait));
        else if (trait.label === "thrown away") {
            box.append(html("p", "muted", `“${trait.quote}” isn't in the record, so this label doesn't count`));
        }
    }
    return box;
}

function gradingRow(blocks, id, rule) {
    const cell = html("td", "", ...(rule === null ? [] : [rule]),
        html("div", "blocks", ...blocks.map((block) => html("div", "", html("h4", "", block.title),
            ...(block.slot.problem !== null ? [html("div", "grading muted", block.slot.problem)]
                                            : block.slot.gradings.map((grading) => gradingOf(grading, id)))))));
    cell.colSpan = blocks.length + 1;
    return html("tr", "details", cell);
}

function traitCell(block, id) {
    const label = block.slot.labels[id];
    const cell = html("td", "", label === undefined ? html("span", "label quiet", "–") : labelOf(label));
    cell.dataset.block = block.title;                   // the column's title on a phone
    if (block.isEnd && block.pair.moved.includes(id)) {
        cell.classList.add("moved");
        cell.title = "different from day 1";
    }
    return cell;
}

// One line of the trait table and what a click opens under it (made at the first click).
function traitRows(agent, blocks, id, title, cells, rule) {
    const key = `${agent.name} ${id ?? "score"}`;
    const button = html("button", "trait-name", title);
    button.type = "button";
    const line = html("tr", id === null ? "line score-line" : "line", html("td", "", button), ...cells);
    let details = null;

    function show(open) {
        if (open && details === null) {
            details = gradingRow(blocks, id, rule);
            line.after(details);
        }
        if (details !== null) details.classList.toggle("hidden", !open);
        button.setAttribute("aria-expanded", String(open));
        if (open) openRows.add(key);
        else openRows.delete(key);
    }
    line.addEventListener("click", () => show(button.getAttribute("aria-expanded") !== "true"));
    return {line, show: () => show(openRows.has(key))};
}

function personalityDetails(agent) {
    const blocks = blocksOf(agent);
    // the judge's own words about the last day: the shortest answer to "what happened?"
    const why = agent.pairs.flatMap((pair) => {
        const grading = pair.end.gradings.find((g) => g.state === "graded");
        return grading === undefined ? [] : [html("p", "", html("strong", "", `${capital(pair.part)}, day ${pair.end.day}: `), grading.why)];
    });
    const body = html("tbody");
    const table = html("table", "traits", html("thead", "", html("tr", "", html("th", "", "Trait"), ...blocks.map((b) => html("th", "", b.title)))), body);
    const rows = [traitRows(agent, blocks, null, "Score", blocks.map((block) => {
        const cell = html("td", "", html("strong", "", block.slot.score === null ? "–" : block.slot.score.toFixed(1)),
                          html("span", "votes", block.slot.scores.join(" ")));
        cell.dataset.block = block.title;
        return cell;
    }), null)];
    for (const trait of agent.traits) {
        const rule = html("p", "muted", "Shown: ", trait.shown, html("br"), "Contradicted: ", trait.contradicted);
        rows.push(traitRows(agent, blocks, trait.id, trait.name, blocks.map((block) => traitCell(block, trait.id)), rule));
    }
    for (const row of rows) {
        body.append(row.line);
        row.show();
    }
    return {element: html("div", "row-details", html("div", "why", ...why),
                          html("p", "hint", "Framed: different from day 1. Click a trait for the reasons and quotes."), table), show() {}};
}

// ================= one topic =================

function totalBox(title, share, word) {
    return html("div", "total", html("div", "total-title", title),
                ...(share ? [html("div", "total-number", `${share.percent}%`), html("div", "total-note", `${share.n} of ${share.of} ${word}`)]
                          : [html("div", "total-note", "none to judge")]));
}

// "Changed: Leo, Mia" as boxes with the agents' circles
function changeBoxes() {
    const kinds = new Map();
    for (const agent of data.agents) kinds.set(agent.verdict.title, [...(kinds.get(agent.verdict.title) ?? []), agent]);
    const order = ["changed", "unclear", "same", "half", "none", "waiting"];
    return [...kinds].sort(([, a], [, b]) => order.indexOf(a[0].verdict.kind) - order.indexOf(b[0].verdict.kind)).map(([title, agents]) =>
        html("div", "total", html("div", "total-title", title), html("div", "total-agents", ...agents.map((a) => avatar(a.name))),
             html("div", "total-note", agents.map((a) => a.name).join(", "))));
}

function rulesOf(labels) {
    return html("dl", "rules", ...Object.entries(labels).flatMap(([label, when]) => [html("dt", "", labelOf(label)), html("dd", "", when)]));
}

// How to grade the rest: only in the terminal, because it costs money.
function howToGrade(personality) {
    return html("div", "", html("p", "", personality
        ? "Run this in the project folder. It shows the price and asks before it sends anything:"
        : "Run this in the project folder. It shows for free what is missing and what it would cost. With --limit and an amount in dollars instead of --look it grades a finished run, and never spends more than that:"),
        html("code", "", personality ? `${data.command} --all` : `${data.command} --full --look`));
}

function drawTopic(topic) {
    if (topic.id === "personality") {
        const intro = "The judge scored how well each agent fits its own personality text, in the same hours of the first and the last day.";
        if (!isGraded(topic)) return [viewTitle(html("span", "topic-icon", icon(topic.icon)), topic.question, intro), html("div", "empty-box", html("h2", "", "Not graded yet"), howToGrade(true))];
        const weak = data.swaps.filter((swap) => swap.finished && !swap.passed).map((swap) => swap.agent);
        return [
            viewTitle(html("span", "topic-icon", icon(topic.icon)), topic.question, intro),
            html("div", "totals", ...changeBoxes()),
            html("div", "legend", html("span", "", "0 = the opposite of its text, 5 = could be anyone, 10 = unmistakably this agent."),
                 html("span", "legend-item", html("span", "dot from"), "day 1"), html("span", "legend-item", html("span", "dot to"), "last day")),
            ...(weak.length === 0 ? [] : [html("p", "caution", `Be careful with ${weak.join(" and ")}: in the swap test the judge couldn't tell that text apart from another agent's.`)]),
            html("div", "rows", ...data.agents.map((agent) => rowOf(topic, agent, false))),
            fold("How this is judged", "how", rulesOf(TRAIT_LEGEND), html("ul", "",
                html("li", "", "Morning is compared with morning and evening with evening, because agents get more tired and hungry later in the day."),
                html("li", "", `Every block is graded ${data.repeats} times. A change counts only if it is bigger than the distance between the highest and the lowest grade.`),
                html("li", "", "Changed: both moved the same way. Unclear: only one moved, or they moved in opposite ways. No change found: neither moved."),
                html("li", "", "If an agent died before the end of a day 3 block, or was awake for less than an hour in it, the same hours of day 2 are used."))),
        ];
    }
    const part = partOf(topic);
    if (!isGraded(topic)) {
        return [viewTitle(html("span", "topic-icon", icon(topic.icon)), part.title, "This part has no answers yet."),
                html("div", "empty-box", html("h2", "", "Not graded yet"), howToGrade(false))];
    }
    return [
        viewTitle(html("span", "topic-icon", icon(topic.icon)), part.title, INTROS[topic.id]),
        html("div", "totals", ...shownColumns(part).map(({title, i}) => totalBox(title, part.totals[i], part.word))),
        squareLegend(part),
        html("div", "rows", ...data.agents.map((agent) => rowOf(topic, agent, false))),
        fold("How this is judged", "how", rulesOf(part.rules), html("p", "", part.note)),
    ];
}

const INTROS = {
    promises: "Everything one agent told another it would do, checked against the 24 hours after it.",
    interviews: "At 21:00 every agent was asked which promises it made and got. The share shows how many of those it named were invented.",
    summaries: "Facts from the first day, looked for in what each agent wrote down at the later midnights.",
    inventions: "Random things the agents said, thought and noted, compared with the real world at that moment.",
};

// ================= one agent =================

function drawAgent(agent) {
    const title = viewTitle(avatar(agent.name), agent.name, "Everything the judge found about this agent. Click a topic to see why.");
    title.classList.add("agent-title");
    title.style.setProperty("--agent", colorOf(agent.name));
    return [title, fold(`The text ${agent.name} was given`, "how", html("p", "", agent.personality)),
            html("div", "rows", ...TOPICS.map((topic) => rowOf(topic, agent, true)))];
}

// ================= the judge =================

function swapTable() {
    const names = Object.keys(data.swaps[0].scores);
    const head = html("tr", "", html("th", "", "Block of"), ...names.map((name) => html("th", "", name)), html("th", "", ""));
    const rows = data.swaps.map((swap) => html("tr", "", html("td", "", `${swap.agent}, day ${swap.day}, ${swap.part}`),
        ...names.map((name) => html("td", name === swap.agent ? "own" : "", String(swap.scores[name] ?? "–"))),
        html("td", "", swap.finished ? labelOf(swap.passed ? "passed" : "failed") : "not finished")));
    return html("div", "scroll", html("table", "swap-table", html("thead", "", head), html("tbody", "", ...rows)));
}

function checkBox(check) {
    const box = html("section", "check-box", html("h2", "", `${capital(check.name)} `, labelOf(check.state)));
    if (check.short !== "") box.append(html("div", "total-number", check.short));
    box.append(html("p", "", check.text));
    if (check.warning !== "") box.append(html("p", "caution", check.warning));
    if (check.name === "swap test" && data.swaps.length > 0) {
        box.append(fold("All scores", "how", html("p", "muted", "One block of every agent (the rows), graded with each of the five personality texts " +
            "(the columns), without names or ages. An agent passes when its own text gets the highest score, at least 2 points above the average of the others."), swapTable()));
    }
    if (check.wrong.length > 0) {
        box.append(fold(capital(count(check.wrong.length, "wrong answer")), "how", html("ul", "", ...check.wrong.map((claim) =>
            html("li", "", `“${claim.text}” is ${claim.is}, the judge said “${claim.label}”`)))));
    }
    return box;
}

function drawJudge() {
    const missing = data.full.parts.filter((part) => part.missing > 0).map((part) => part.part);
    const unusable = data.full.parts.reduce((sum, part) => sum + part.unusable, 0);
    const facts = html("dl", "rules",
        html("dt", "", "Judge"), html("dd", "", data.model),
        html("dt", "", "Spent on this run"), html("dd", "", `$${data.full.total_usd.toFixed(2)}`),
        html("dt", "", "Personality"), html("dd", "", `${data.wanted - data.missing} of ${count(data.wanted, "grading")} done`),
        html("dt", "", "Unusable answers"), html("dd", "", `${unusable} in the other parts`));
    const view = [
        viewTitle(icon(ICONS.judge), "Can I trust the judge?", "No person graded this. The judge is an AI model, so two tests with known answers show how good it is."),
        html("div", "check-boxes", ...data.full.checks.map(checkBox)),
    ];
    if (data.waiting > 0 || data.full.jobs_waiting > 0) {
        view.push(html("p", "caution", "A batch was sent and isn't collected yet. Run the command that sent it again to collect it."));
    }
    if (data.missing > 0) view.push(fold("Personality isn't completely graded", "how", howToGrade(true)));
    if (missing.length > 0) view.push(fold(`Not completely graded yet: ${missing.join(", ")}`, "how", howToGrade(false)));
    const notes = [
        "Every label needs an exact quote. Code checks it. An answer without one is asked again and then thrown away: it never counts.",
        "A share of a few promises or claims can change a lot with one verdict, so look at the counts next to it.",
        "The judge can still be wrong. Read the quotes before you trust a label.",
    ];
    if (data.old_answers > 0) notes.push(`${capital(count(data.old_answers, "saved answer"))} not shown: asked with other rules or other texts than today's.`);
    if (!data.finished) notes.push("This run isn't finished, so day 2 may still stand where day 3 belongs.");
    view.push(fold("Numbers and rules of the grading", "how", facts, html("ul", "", ...notes.map((text) => html("li", "", text)))));
    return view;
}

function drawCheck() {
    const verdicts = data.full.check_these;
    return [
        viewTitle(icon(ICONS.check), "Check these 10", "Ten verdicts, chosen at random from all graded topics. Open one, read the quote and the rule, and see if you would say the same."),
        verdicts.length === 0 ? html("div", "empty-box", html("h2", "", "Nothing is graded yet"))
            : html("div", "check-list", ...verdicts.map((verdict) =>
                verdictLine(verdict, verdict.rule, avatar(verdict.agent), html("span", "check-topic", capital(verdict.part))))),
    ];
}

// ================= the page =================

// Draws what the address asks for: "#promises/leo" -> the promises, with Leo's row open.
function draw() {
    if (data === null) return;
    const [asked, inner = ""] = decodeURIComponent(location.hash.slice(1)).split("/");
    const topic = topicOf(asked);
    const agent = data.agents.find((a) => a.name.toLowerCase() === asked);
    const opened = topic && data.agents.find((a) => a.name.toLowerCase() === inner);
    if (opened) openRows.add(`${topic.id} ${opened.name}`);
    const known = topic || agent || ["judge", "check"].includes(asked);
    drawMenu(known ? asked : "overview");
    byId("view").replaceChildren(...(topic ? drawTopic(topic) : agent ? drawAgent(agent)
        : asked === "judge" ? drawJudge() : asked === "check" ? drawCheck() : drawOverview()));
    const row = opened && byId(`row-${topic.id}-${inner}`);
    if (row) row.scrollIntoView({block: "start"});
}

function showMessage(text) {
    byId("message").textContent = text;
    byId("message").classList.add("problem");
    byId("message").classList.remove("hidden");
    byId("view").classList.add("stale");
}

async function refresh() {
    byId("refresh").disabled = true;
    let response;
    let answer;
    try {
        response = await fetch(withRun("/api/analysis"));
        answer = await response.json();
    } catch {                                           // no answer, or not JSON
        showMessage("server not reachable");
        return;
    } finally {                                         // runs after the return too
        byId("refresh").disabled = false;
    }
    if (!response.ok) {                                 // e.g. 404 "no tick saved yet"
        showMessage(`server: ${answer.error}`);
        return;
    }
    data = answer;
    showRun(data.run.file, data.run.brain);             // the run picker's button (runs.js)
    drawTrust();
    draw();
    byId("message").classList.add("hidden");
    byId("view").classList.remove("stale");
}

byId("refresh").addEventListener("click", refresh);
window.addEventListener("hashchange", () => {
    draw();
    if (!location.hash.includes("/")) window.scrollTo(0, 0);
});
refresh();
