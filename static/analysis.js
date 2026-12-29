// The analysis page: what the AI judge found about a run.
// One view at a time, chosen by the address:
//   #overview, #promises (a topic), #leo (an agent), #judge, #check;
//   #promises/leo also opens Leo's list under the topic's table, #promises/leo/broken the broken ones.
// It asks /api/analysis once when it opens and again with Refresh. Every verdict, average and share comes
// from judge/results.py (personality) and judge/full.py (the rest); this file only draws them.
// Which run: runs.js, loaded first (RUN, withRun, showRun, runTitle).

"use strict";

// the agents' colours: the same as in app.js and review.js
const AGENT_COLORS = {
    Ana: "#6aa6ff",
    Ben: "#e0b453",
    Vera: "#c58af9",
    Leo: "#5cc98a",
    Mia: "#f28b82",
};

const PERSONALITY = {id: "personality", name: "Personality",
    intro: "The judge scored how well each agent fits its own personality text, in the same hours of the first and the last day."};
// The other topics. metric: what the overview's numbers are (last: the last column's title); mine: the same for
// one agent; extras: more columns of the topic's table, [title, labels]; order: the filters, worst first;
// list: the title over one agent's verdicts
const TOPICS = [
    {id: "promises", name: "Promises",
     intro: "The judge took everything one agent told another it would do and checked it against the 24 hours after it.",
     metric: (last) => `Kept, of those made on ${last.toLowerCase()}.`, mine: "Kept within 24 hours",
     extras: [["Broken", ["broken"]], ["Not judged", ["not possible", "can't tell"]]], each: "each day",
     order: ["broken", "kept late", "kept", "not possible", "can't tell", "not checked"],
     list: (name) => `What ${name} promised`},
    {id: "summaries", name: "Summaries",
     intro: "Facts from the first day, looked for in what each agent wrote down at the later midnights.",
     metric: () => "Day 1 facts still there at the end.", mine: "Day 1 facts still there at midnight",
     extras: [["Partly kept", ["partly"]], ["Changed or gone", ["changed", "gone"]]], each: "each midnight",
     order: ["gone", "changed", "partly", "kept"],
     list: (name) => `What became of ${name}'s facts`},
    {id: "interviews", name: "Interviews",
     intro: "At 21:00 every agent was asked which promises it made and got. The share shows how many of those it named were invented.",
     metric: () => "Invented, of the promises named.", mine: "Invented, of the promises named",
     extras: [["Remembered", ["remembered"]], ["Wrong details", ["wrong details"]]], each: "each evening",
     order: ["invented", "wrong details", "remembered", "forgotten"],
     list: (name) => `Promises in ${name}'s interviews`},
    {id: "inventions", name: "Inventions",
     intro: "Random things the agents said, thought and noted, compared with the real world at that moment.",
     metric: () => "Invented, of claims about the world.", mine: "Invented, of the claims about the world",
     extras: [["Outdated", ["outdated"]], ["No claim, or can't tell", ["no claim", "can't tell"]]], each: "each day",
     order: ["invented", "outdated", "true", "can't tell", "no claim"],
     list: (name) => `What ${name} said, thought and noted`},
];
const TRAIT_LABELS = {
    "shown": "A clear example for it", "contradicted": "A clear example against it", "mixed": "Both",
    "not seen": "No situation where it could show", "split": "The gradings disagree",
};
const HOW_TO_READ = "The stronger the colour, the more was broken, lost or invented. Choose any cell to read the reasons and quotes.";
const ASIDE = ["not checked", "forgotten"];     // information only: never part of "all judged"

let data = null;                // the newest answer of /api/analysis
let deaths = [];                // [{name, day, time}], from /api/review
// what was chosen, so Refresh and the other views keep it
const filters = new Map();      // "promises Leo" -> the label its list shows ("all": every judged one)
const traitChoice = new Map();  // "Leo" -> {part: "morning", id: "L4"}; id null = the score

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

function button(className, text, onClick) {
    const element = html("button", className, text);
    element.type = "button";
    element.addEventListener("click", onClick);
    return element;
}

// The same for the charts: an SVG element with its attributes.
function svg(tag, attributes, ...content) {
    const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
    element.append(...content);
    return element;
}

function dot(name) {
    const circle = html("span", "dot");
    circle.style.setProperty("--agent", AGENT_COLORS[name] ?? "var(--soft)");
    return circle;
}

function capital(text) {
    return text.charAt(0).toUpperCase() + text.slice(1);
}

// ["Ana", "Ben", "Leo"] -> "Ana, Ben and Leo"
function listed(words) {
    return words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`;
}

// 1, "grading" -> "1 grading"; 3 -> "3 gradings"
function count(number, word) {
    return `${number} ${word}${number === 1 ? "" : "s"}`;
}

// The judge names what it was shown by the tags in its question: "Both <world> and <given> show" -> "Both the saved world and the prompt show"
const SHOWN = {world: "saved world", given: "prompt", text: "text"};
function plain(reason) {
    return capital(reason.replace(/(\bthe |'s )?<(world|given|text)>/gi, (_, before, tag) => (before ?? "the ") + SHOWN[tag.toLowerCase()]));
}

// "day 2, 05:58, Leo says" -> "Leo says, day 2, 05:58"; a trait's "09:35 says" has no name, so it gets one
function saidBy(said, name) {
    const found = said.match(/^((?:day \d+, )?\d\d:\d\d),? (.+)$/);
    if (found === null) return said;
    return `${/^[a-z]/.test(found[2]) ? `${name} ${found[2]}` : found[2]}, ${found[1]}`;
}

function quoteOf(quote, said, name) {
    return [html("blockquote", "", `“${quote}”`), html("div", "small", saidBy(said, name))];
}

// Something that opens with a click. className "minor": a small grey one.
function fold(title, className, ...content) {
    return html("details", `fold ${className}`, html("summary", "", title), html("div", "inside", ...content));
}

function section(title, note, ...content) {
    const head = html("div", "", html("h2", "", ...title));
    if (note !== "") head.append(html("p", "note", note));
    return html("section", "section", head, ...content);
}

function pageTitle(title, lead, ...texts) {
    return html("div", "title", html("h1", "", ...title), html("p", "lead", lead), ...texts.map((text) => html("p", "soft", ...[text].flat())));
}

function topicOf(id) {
    return id === PERSONALITY.id ? PERSONALITY : TOPICS.find((topic) => topic.id === id);
}

function partOf(topic) {
    return data.full.parts.find((part) => part.part === topic.id);
}

function isGraded(topic) {
    return topic === PERSONALITY ? data.wanted > 0 && data.missing < data.wanted : partOf(topic).rows.length > 0;
}

function rowOf(topic, name) {
    return partOf(topic).rows.find((row) => row.agent === name);
}

// The columns with a share: "Not checked" is only listed after a click.
function shownColumns(part) {
    return part.columns.map((title, i) => ({title, i})).filter((column) => column.title !== "Not checked");
}

// "Day 2, 21:00" -> "Day 2"; "Second midnight" -> "2nd midnight"
function shortColumn(title) {
    return title.replace("Second", "2nd").replace("Third", "3rd").split(",")[0];
}

// The analysis day a column belongs to: the second midnight is in the night of day 2.
function dayOf(title) {
    return {"Second midnight": 2, "Third midnight": 3}[title] ?? Number(title.match(/^Day (\d+)/)?.[1] ?? 0);
}

// ================= tables =================

// widths: in %, one per column. head: the titles; rows: lists of <th>/<td>. It scrolls sideways when narrower than minWidth.
function table(widths, minWidth, head, rows) {
    const titles = head.map((title, i) => {
        const cell = html(title === "" ? "td" : "th", "", title);
        if (title !== "") cell.scope = "col";
        cell.style.width = `${widths[i]}%`;
        return cell;
    });
    const element = html("table", "table", html("thead", "", html("tr", "", ...titles)), html("tbody", "", ...rows));
    element.style.minWidth = `${minWidth}px`;
    return html("div", "sideways", element);
}

function rowTitle(...content) {
    const cell = html("th", "", ...content);
    cell.scope = "row";
    return cell;
}

function agentTitle(name, href) {
    return link(href, "name", dot(name), name);
}

// wrong: how much of it was broken, lost or invented, 0 to 1. href: where a click on the cell leads.
function shadedCell(wrong, href, ...content) {
    const cell = html("td", wrong > 0 ? "shaded" : "", link(href, "go", ...content));
    if (wrong > 0) cell.style.setProperty("--part", wrong.toFixed(3));
    return cell;
}

function quietCell(href, text, ...more) {
    const cell = html("td", "quiet", link(href, "go", text, ...more));
    return cell;
}

function wrongPart(part, share) {
    return part.word === "invented" ? share.n / share.of : 1 - share.n / share.of;
}

// The words of a cell without a share.
function cellText(cell) {
    return {"names none": "named no promise"}[cell.text] ?? cell.text;
}

// ================= personality: scores and the chart =================

function hasScores(pair) {
    return pair.begin.problem === null && pair.end.problem === null && pair.begin.score !== null && pair.end.score !== null;
}

// Why a pair has no scores to compare, in a few words.
function noScores(pair) {
    return pair.begin.problem ?? pair.end.problem ??
           ([pair.begin, pair.end].some((slot) => slot.gradings.some((g) => g.state !== "graded")) ? "not graded yet" : "too few traits were visible");
}

// Moves labels that would overlap apart, half a step each, until every two are at least `gap` apart.
function spread(places, gap) {
    const result = [...places];
    const order = places.map((_, i) => i).sort((a, b) => places[a] - places[b] || a - b);
    for (let round = 0; round < 60; round++) {
        for (let k = 1; k < order.length; k++) {
            const [above, below] = [order[k - 1], order[k]];
            const missing = gap - (result[below] - result[above]);
            if (missing > 0) {
                result[above] -= missing / 2;
                result[below] += missing / 2;
            }
        }
    }
    return result;
}

// Scores from 0 to 10 over the days. lines: [{name, colour, pair, strong, href}]; only pairs with scores.
function slopeChart(title, lines) {
    const lastDay = Math.max(...lines.map((line) => line.pair.end.day));
    const x = (day) => 104 + (204 * (day - 1)) / (lastDay - 1);
    const y = (score) => 230 - 21 * score;
    const chart = svg("svg", {viewBox: "12 0 392 262", role: "img",
        "aria-label": `${title}: ${lines.map((l) => `${l.name} ${l.pair.begin.score.toFixed(1)} to ${l.pair.end.score.toFixed(1)} on day ${l.pair.end.day}`).join(", ")}`});
    const starts = spread(lines.map((line) => y(line.pair.begin.score)), 14);
    for (const score of [0, 5, 10]) {
        chart.append(svg("path", {class: "grid", d: `M104 ${y(score)}H308`}));
        // the axis number leaves its place to an agent's label, which says the score anyway
        if (starts.every((place) => Math.abs(place - y(score)) >= 13)) {
            chart.append(svg("text", {class: "axis", x: 94, y: y(score) + 4, "text-anchor": "end"}, String(score)));
        }
    }
    for (let day = 1; day <= lastDay; day++) {
        chart.append(svg("text", {class: "axis", x: x(day), y: 253, "text-anchor": "middle"}, `Day ${day}`));
    }
    // a label leads to the agent's quotes; the lines are drawn first, so no line runs over a label
    const label = (line, attributes, text) => {
        const element = svg("text", attributes, text);
        return line.href === undefined ? element : svg("a", {href: line.href}, element);
    };
    for (const line of [...lines].sort((a, b) => a.strong - b.strong)) {
        const {begin, end} = line.pair;
        const d = `M${x(begin.day)} ${y(begin.score)}L${x(end.day)} ${y(end.score)}`;
        const group = svg("g", {style: `--agent: ${line.colour}`},
            svg("title", {}, `${line.name}: ${begin.score.toFixed(1)} on day ${begin.day}, ${end.score.toFixed(1)} on day ${end.day}` +
                             ` (grades ${begin.scores.join(", ")}, then ${end.scores.join(", ")})`),
            svg("path", {class: "hit", d}),
            svg("path", {class: line.strong ? "slope strong" : "slope", d}),
            svg("circle", {class: "end", cx: x(end.day), cy: y(end.score), r: line.strong ? 3.6 : 3}));
        chart.append(group);
    }
    lines.forEach((line, i) => chart.append(label(line, {x: 94, y: starts[i] + 4, "text-anchor": "end"},
                                                   `${line.name} ${line.pair.begin.score.toFixed(1)}`)));
    const last = lines.filter((line) => line.pair.end.day === lastDay);
    const ends = spread(last.map((line) => y(line.pair.end.score)), 14);
    last.forEach((line, i) => chart.append(label(line, {x: 319, y: ends[i] + 4, ...(line.strong ? {class: "strong-text"} : {})},
                                                 `${line.name} ${line.pair.end.score.toFixed(1)}`)));
    // who has no last day: its label stands over the end of its line
    const early = lines.filter((line) => line.pair.end.day !== lastDay);
    const places = spread(early.map((line) => y(line.pair.end.score) - 11), 14);
    early.forEach((line, i) => chart.append(label(line, {class: "between", x: x(line.pair.end.day), y: places[i], "text-anchor": "middle"},
        `${line.name} ${line.pair.end.score.toFixed(1)}${line.pair.end.instead?.startsWith("died") ? ", then died" : ""}`)));
    return html("figure", "chart", html("figcaption", "", title), chart);
}

// One chart per part of the day, all agents in each.
function personalityCharts() {
    return html("div", "charts", ...data.agents[0].pairs.map((first, i) => {
        const title = `${capital(first.part)}, ${first.hours}`;
        const [drawn, missing] = [data.agents.filter((a) => hasScores(a.pairs[i])), data.agents.filter((a) => !hasScores(a.pairs[i]))];
        const reasons = new Map();
        for (const agent of missing) reasons.set(noScores(agent.pairs[i]), [...(reasons.get(noScores(agent.pairs[i])) ?? []), agent.name]);
        const notes = [...reasons].map(([reason, names]) => html("p", "note", `No scores to compare for ${names.length === data.agents.length ? "anyone" : listed(names)}: ${reason}.`));
        const figure = drawn.length === 0 ? html("figure", "chart", html("figcaption", "", title)) : slopeChart(title, drawn.map((agent) => (
            {name: agent.name, colour: AGENT_COLORS[agent.name] ?? "var(--soft)", pair: agent.pairs[i],
             strong: agent.verdict.kind === "changed", href: `#personality/${agent.name.toLowerCase()}`})));
        figure.append(...notes);
        return figure;
    }));
}

function changedNames() {
    return data.agents.filter((agent) => agent.verdict.kind === "changed").map((agent) => agent.name);
}

// The answer about everybody, in one or a few short sentences.
function personalityAnswer() {
    if (!isGraded(PERSONALITY)) return "Personality isn't graded yet.";
    const names = (kind, way = null) => data.agents.filter((agent) => agent.verdict.kind === kind &&
        (way === null || agent.pairs.some((pair) => pair.change?.way === way))).map((agent) => agent.name);
    const fit = (list) => (list.length === 1 ? `${list[0]} fits the personality text` : `${listed(list)} fit their personality texts`);
    const [less, more, unclear, same] = [names("changed", "less"), names("changed", "more"), names("unclear"), names("same")];
    const [half, none, waiting] = [names("half"), names("none"), names("waiting")];
    const [halfLess, halfMore, halfSame] = [names("half", "less"), names("half", "more"), names("half", "same")];
    const halves = new Set(data.agents.filter((agent) => agent.verdict.kind === "half")
        .flatMap((agent) => agent.pairs.filter((pair) => pair.change !== null).map((pair) => pair.part)));
    const everyone = (list) => (list.length === data.agents.length ? "everyone" : listed(list));
    return [
        less.length > 0 && `${fit(less)} less at the end than at the start.`,
        more.length > 0 && `${fit(more)} better at the end than at the start.`,
        unclear.length > 0 && `${listed(unclear)} ${unclear.length === 1 ? "is" : "are"} unclear.`,
        same.length > 0 && `No change was found for ${everyone(same)}.`,
        half.length > 0 && `Only ${halves.size === 1 ? `${[...halves][0]}s` : "one part of the day"} can be compared for ${everyone(half)}.`,
        halfLess.length > 0 && `There, ${fit(halfLess)} less at the end than at the start.`,
        halfMore.length > 0 && `There, ${fit(halfMore)} better at the end than at the start.`,
        halfSame.length > 0 && `No change was found there for ${everyone(halfSame)}.`,
        none.length > 0 && `Nothing can be compared for ${everyone(none)}.`,
        waiting.length > 0 && `Not completely graded yet: ${listed(waiting)}.`,
    ].filter(Boolean).join(" ");
}

// "Mornings fit the personality text less on day 3 than on day 1. Evenings show no real change."
function agentAnswer(agent) {
    const compared = agent.pairs.filter((pair) => pair.change !== null);
    if (compared.length === 0) return `${agent.verdict.title}. ${agent.verdict.text}`;
    const groups = new Map();
    for (const pair of compared) {
        const words = pair.change.way === "same" ? "show no real change" :
            `fit the personality text ${pair.change.way === "less" ? "less" : "better"} on day ${pair.end.day} than on day ${pair.begin.day}`;
        groups.set(words, [...(groups.get(words) ?? []), `${pair.part}s`]);
    }
    const missing = agent.pairs.filter((pair) => pair.change === null).map((pair) => `${capital(pair.part)}s can't be compared: ${noScores(pair)}.`);
    return [`${agent.verdict.title}.`, ...[...groups].map(([words, parts]) => `${capital(listed(parts))} ${words}.`), ...missing].join(" ");
}

// The agents whose text the judge couldn't tell from the others'.
function weakNames() {
    return data.swaps.filter((swap) => swap.finished && !swap.passed).map((swap) => swap.agent);
}

// ================= the menu and the warnings =================

function menuLink(id, current, name, note = "", noteClass = "") {
    const item = link(`#${id}`, "menu-item", ...[name].flat());
    if (note !== "") item.append(html("span", `menu-note ${noteClass}`, note));
    if (id === current) item.setAttribute("aria-current", "page");
    return item;
}

function drawMenu(current) {
    const group = (title, ...items) => html("div", "menu-group", html("div", "menu-title", title), ...items);
    const states = data.full.checks.map((check) => check.state);
    const trust = states.includes("failed") ? "failed" : states.every((state) => state === "passed") ? "passed" : "not tested";
    byId("menu-items").replaceChildren(
        html("div", "menu-group", menuLink("overview", current, "Overview")),
        group("Topics", ...[PERSONALITY, ...TOPICS].map((topic) => menuLink(topic.id, current, topic.name, isGraded(topic) ? "" : "not graded"))),
        group("Agents", ...data.agents.map((agent) => menuLink(agent.name.toLowerCase(), current, [dot(agent.name), agent.name]))),
        group("The judge", menuLink("judge", current, "Can I trust it?", trust, trust), menuLink("check", current, "Check these 10")));
}

// A check of the judge that failed says on top of every view what can't be trusted.
function drawWarnings() {
    byId("warnings").replaceChildren(...data.full.checks.filter((check) => check.warning !== "")
        .map((check) => html("p", "warning", `${capital(check.name)}: ${check.warning}`)));
}

// ================= the overview =================

// Both checks of the judge in one sentence, with a link to their view.
function trustText() {
    const checks = data.full.checks;
    const each = (check) => `${check.name}${check.short === "" ? "" : ` (${check.short})`}`;
    const more = link("#judge", "", "Can I trust it?");
    more.style.textDecoration = "underline";
    const passed = checks.every((check) => check.state === "passed")
        ? `The judge is an AI model. It passed both of its checks: ${listed(checks.map(each))}.`
        : `The judge is an AI model. Its checks: ${checks.map((check) => `${each(check)} ${check.state}`).join(", ")}.`;
    const weak = weakNames();
    return [passed + (weak.length === 0 ? " " : ` So be careful with the personality scores of ${listed(weak)}. `), more];
}

// One agent in one topic: a big number, and one or two short lines.
function overviewCell(topic, name) {
    const part = partOf(topic);
    const row = rowOf(topic, name);
    const href = `#${topic.id}/${name.toLowerCase()}`;
    const cells = shownColumns(part).map(({title, i}) => ({title, ...row.cells[i]}));
    const judged = cells.filter((cell) => cell.share);
    if (judged.length === 0) return quietCell(href, "–", html("span", "count", cells.length === 0 ? "nothing to judge" : cellText(cells.at(-1))));
    const lines = [];
    let big;
    let share;
    if (part.word === "invented") {                     // few claims a day: all days together
        const sum = (key) => judged.reduce((total, cell) => total + cell.share[key], 0);
        share = {n: sum("n"), of: sum("of")};
        big = `${share.n} of ${share.of}`;
        const days = judged.filter((cell) => cell.share.n > 0).map((cell) => dayOf(cell.title));
        if (days.length === 1) lines.push(`${share.n > 1 ? "all " : ""}on day ${days[0]}`);
        if (days.length > 1) lines.push(`on days ${listed(days)}`);
    } else {                                            // the last day, and the one before it
        share = judged.at(-1).share;
        big = `${share.percent}%`;
        lines.push(`${share.n} of ${share.of}`);
        const before = judged.at(-2);
        if (cells.at(-1).text === "died") lines.push("then died");
        else if (before) lines.push(`${topic.id === "promises" ? shortColumn(before.title).toLowerCase() : "before"}: ${before.share.n} of ${before.share.of}`);
    }
    return shadedCell(wrongPart(part, share), href, html("span", "number", big), ...lines.map((line) => html("span", "count", line)));
}

function overviewRow(topic) {
    const title = link(`#${topic.id}`, "name", topic.name);
    if (!isGraded(topic)) {
        const cell = html("td", "quiet", "Not graded yet");
        cell.colSpan = data.agents.length;
        return html("tr", "", rowTitle(title), cell);
    }
    const part = partOf(topic);
    const totals = shownColumns(part).map(({i}) => part.totals[i]).filter(Boolean);
    const all = part.word === "invented" ? {n: totals.reduce((sum, t) => sum + t.n, 0), of: totals.reduce((sum, t) => sum + t.of, 0)} : totals.at(-1);
    const everyone = all && all.of > 0 ? `Everyone: ${Math.round((100 * all.n) / all.of)}%, ${all.n} of ${all.of}` : "";
    const last = shownColumns(part).at(-1)?.title ?? "";
    return html("tr", "", rowTitle(title, html("div", "small", topic.metric(last), html("br"), everyone)),
                ...data.agents.map((agent) => overviewCell(topic, agent.name)));
}

function drawOverview() {
    const changed = changedNames();
    const scale = "How well each agent fits its own personality text, from 0 to 10.";
    const topics = table([25, ...data.agents.map(() => 75 / data.agents.length)], 900,
        ["", ...data.agents.map((agent) => agentTitle(agent.name, `#${agent.name.toLowerCase()}`))], TOPICS.map(overviewRow));
    const died = html("p", "note");
    died.id = "deaths";
    const view = [
        pageTitle([`Analysis of ${runTitle(data.run.file)}`], personalityAnswer(), trustText()),
        section([link("#personality", "", "Personality")], !isGraded(PERSONALITY) ? "Not graded yet."
            : changed.length === 0 ? scale : `${scale} Thick lines mark the agents that changed: ${listed(changed)}.`,
            ...(isGraded(PERSONALITY) ? [personalityCharts()] : [])),
        section(["Promises, memory and inventions"], TOPICS.some(isGraded) ? HOW_TO_READ : "", topics, died),
    ];
    return view;
}

// "Vera died on day 3 at 04:17 and Ben on day 3 at 22:25, both of hunger."
function drawDeaths() {
    const line = byId("deaths");
    if (line === null || deaths.length === 0) return;
    const each = deaths.map((death, i) => `${death.name}${i === 0 ? " died" : ""} on day ${death.day} at ${death.time}`);
    line.textContent = `${listed(each)}${["", " of hunger", ", both of hunger"][deaths.length] ?? ", all of hunger"}.`;
}

// ================= one agent's verdicts in one topic: filters and a list =================

// One verdict as a line; a click shows the reason, the quote and the rule.
function verdictLine(verdict, name, rule, when, title, note) {
    if (/^nothing on the list$/i.test(title) && verdict.quote !== "") title = `“${verdict.quote}”`;    // an invented promise has no other name
    const body = html("div", "verdict-body", html("p", "", html("strong", "", `${capital(verdict.label)}.`), verdict.reason === "" ? "" : ` ${plain(verdict.reason)}`));
    if (verdict.quote !== "") body.append(...quoteOf(verdict.quote, verdict.said, name));
    if (verdict.detail !== "") body.append(html("div", "small", `${capital(verdict.detail)}.`));
    if (rule) body.append(html("div", "small", `The rule for “${verdict.label}”: ${rule}.`));
    return html("details", "verdict", html("summary", "", html("span", "small", when), html("span", "verdict-title", title), html("span", "small", note)), body);
}

// The section under a topic's table: everything the judge said about one agent.
function verdictSection(topic, name, asked) {
    const part = partOf(topic);
    const key = `${topic.id} ${name}`;
    const verdicts = rowOf(topic, name).cells.flatMap((cell, i) => cell.verdicts.map((verdict) => ({verdict, column: part.columns[i]})));
    const labels = [...topic.order, "unusable"].filter((label) => verdicts.some(({verdict}) => verdict.label === label));
    const isJudged = (label) => !ASIDE.includes(label);
    if (labels.includes(asked)) filters.set(key, asked);
    const picks = html("div", "filters");
    const list = html("div", "verdicts");
    if (topic.id === "summaries") list.style.setProperty("--when", "92px");

    function show(chosen) {
        filters.set(key, chosen);
        for (const pick of picks.children) pick.setAttribute("aria-pressed", String(pick.dataset.label === chosen));
        const shown = verdicts.filter(({verdict}) => (chosen === "all" ? isJudged(verdict.label) : verdict.label === chosen));
        list.replaceChildren(...shown.map(({verdict, column}) => {
            const to = topic.id === "promises" ? verdict.title.match(/^to ([^:]+): (.+)$/s) : null;     // "to Mia: Show her the garden"
            const note = [chosen === "all" ? verdict.label : "", to === null ? "" : `to ${to[1]}`].filter((text) => text !== "").join(" · ");
            return verdictLine(verdict, name, part.rules[verdict.label], column === "Not checked" ? "" : shortColumn(column),
                               capital(to === null ? verdict.title : to[2]), note);
        }));
    }
    function pick(label, number) {
        const element = button("pick", `${capital(label)} ${number}`, () => show(label));
        element.dataset.label = label;
        picks.append(element);
    }
    for (const label of labels) pick(label, verdicts.filter(({verdict}) => verdict.label === label).length);
    if (labels.filter(isJudged).length > 1) pick("all", verdicts.filter(({verdict}) => isJudged(verdict.label)).length);
    const box = html("section", "section", html("div", "section-head", html("h2", "", dot(name), topic.list(name)), picks));
    box.id = "chosen";
    if (labels.length === 0) box.append(html("p", "soft", "Nothing was judged here."));
    else box.append(list);
    if (labels.length > 0) show(filters.get(key) ?? labels[0]);
    return box;
}

// ================= one agent's personality: the traits and their quotes =================

// One grading of one block; id: the trait, or null for the whole block's score.
function gradingOf(grading, id, name) {
    if (grading.state === "missing") return [html("p", "soft", "Not graded yet.")];
    if (grading.state === "unusable") return [html("p", "soft", `No usable answer: ${grading.problems.join(", ")}.`)];
    if (id === null) return [html("p", "", html("strong", "", `${grading.score ?? "No score"}.`), ` ${grading.why}`)];
    const trait = grading.traits[id];
    const parts = [html("p", "", html("strong", "", `${capital(trait.label)}.`), ` ${trait.reason}`)];
    if (trait.said !== null) {
        parts.push(...quoteOf(trait.quote, trait.said, name), fold("What was said around it", "minor",
            html("ul", "around", ...trait.around.map((line) => html("li", line.quoted ? "quoted" : "", line.text)))));
    } else if (trait.label === "thrown away") {
        parts.push(html("p", "note", `“${trait.quote}” isn't in the record, so this label doesn't count.`));
    }
    return parts;
}

// What one day says about a trait: the main label with one grading, the others after a click.
function proofOf(slot, id, name) {
    const day = html("h3", "", `Day ${slot.day}`);
    if (slot.problem !== null) return html("div", "proof-day", day, html("p", "soft", `${capital(slot.problem)}.`));
    if (slot.gradings.length === 0) return html("div", "proof-day", day, html("p", "soft", "Not graded, because there is nothing to compare it with."));
    const main = slot.labels[id];
    const first = slot.gradings.find((g) => g.state === "graded" && (id === null || g.traits[id].label === main)) ??
                  slot.gradings.find((g) => g.state === "graded") ?? slot.gradings[0];
    const others = slot.gradings.filter((grading) => grading !== first);
    if (id === null) day.append(slot.score === null ? ": no score" : `: ${slot.score.toFixed(1)}`);
    else if (main === "split") day.append(": the gradings disagree");
    const box = html("div", "proof-day", day, ...gradingOf(first, id, name));
    if (others.length > 0) {
        box.append(fold(`The other ${count(others.length, "grading")}`, "minor",
                        ...others.map((grading) => html("div", "proof-day", ...gradingOf(grading, id, name)))));
    }
    return box;
}

// The first trait that turned around, else the first one.
function firstTrait(agent) {
    for (const pair of agent.pairs) {
        const turned = agent.traits.find((trait) => pair.end.labels[trait.id] === "contradicted" && pair.moved.includes(trait.id));
        if (turned) return {part: pair.part, id: turned.id};
    }
    return {part: (agent.pairs.find(hasScores) ?? agent.pairs[0]).part, id: agent.traits[0].id};
}

function traitSection(agent, title) {
    const box = section(title, "Coloured: the agent clearly did the opposite. Choose a line to compare the quotes of the two days.");
    box.id = "chosen";
    const slots = agent.pairs.flatMap((pair) => [{pair, slot: pair.begin}, {pair, slot: pair.end}]);
    const proof = html("div", "proof");
    proof.setAttribute("aria-live", "polite");
    const picks = new Map();                            // trait id, or null for the score -> its button

    function show(part, id) {
        traitChoice.set(agent.name, {part, id});
        for (const [other, pick] of picks) pick.setAttribute("aria-pressed", String(other === id));
        const trait = agent.traits.find((t) => t.id === id);
        const pair = agent.pairs.find((p) => p.part === part);
        const parts = html("div", "filters", ...agent.pairs.map((p) => {
            const pick = button("pick", capital(p.part), () => show(p.part, id));
            pick.setAttribute("aria-pressed", String(p.part === part));
            return pick;
        }));
        proof.replaceChildren(html("div", "section-head", html("h3", "", trait ? trait.name : "The score"), parts),
                              proofOf(pair.begin, id, agent.name), proofOf(pair.end, id, agent.name));
        if (trait) proof.append(html("div", "small", `Counts as shown: ${trait.shown}.`, html("br"), `Counts as contradicted: ${trait.contradicted}.`));
    }
    function line(id, name, cells, ...more) {
        const pick = button("pick", name, () => {});    // its click reaches the row below
        picks.set(id, pick);
        const row = html("tr", "", rowTitle(pick, ...more), ...cells);
        row.addEventListener("click", (event) => {      // a cell also chooses its part of the day
            const column = event.target.closest("td")?.cellIndex;
            show(column === undefined ? traitChoice.get(agent.name).part : slots[column - 1].pair.part, id);
        });
        return row;
    }
    const scores = slots.map(({slot}) => html("td", "", html("span", "number", slot.score === null ? "–" : slot.score.toFixed(1)),
                                              html("span", "count", slot.scores.join(", "))));
    const rows = [line(null, "Score, 0 to 10", scores, html("div", "small", `average of ${data.repeats} grades`)), ...agent.traits.map((trait) => line(trait.id, trait.name, slots.map(({slot}) => {
        const label = slot.labels[trait.id] ?? "–";
        return html("td", label === "contradicted" ? "against" : ["shown", "mixed"].includes(label) ? "" : "quiet", label);
    })))];
    const head = slots.map(({pair, slot}) => html("span", "", capital(pair.part), html("br"), `day ${slot.day}`));
    const labels = table([36, 14, 18, 14, 18], 600, ["", ...head], rows);
    box.append(html("div", "traits", labels, proof));
    const chosen = traitChoice.get(agent.name) ?? firstTrait(agent);
    show(chosen.part, chosen.id);
    return box;
}

// ================= one topic =================

function rulesList(rules) {
    return html("dl", "rules", ...Object.entries(rules).flatMap(([label, when]) => [html("dt", "", capital(label)), html("dd", "", when)]));
}

// How to grade the rest: only in the terminal, because it costs money.
function howToGrade(personality) {
    return [html("p", "", personality
        ? "Run this in the project folder. It shows the price and asks before it sends anything:"
        : "Run this in the project folder. It shows for free what is missing and what it would cost. With --limit and an amount in dollars instead of --look it grades a finished run, and never spends more than that:"),
        html("code", "", personality ? `${data.command} --all` : `${data.command} --full --look`)];
}

function notGraded(topic) {
    return [pageTitle([topic.name], "Not graded yet.", topic.intro), html("section", "section", ...howToGrade(topic === PERSONALITY))];
}

function drawPersonality(chosen) {
    if (!isGraded(PERSONALITY)) return notGraded(PERSONALITY);
    const weak = weakNames();
    const rows = data.agents.map((agent) => {
        const href = `#personality/${agent.name.toLowerCase()}`;
        const cells = agent.pairs.flatMap((pair) => {
            if (!hasScores(pair)) return [quietCell(href, "–"), quietCell(href, "–", html("span", "count", noScores(pair)))];
            const content = (slot, day) => [html("span", "number", slot.score.toFixed(1)), html("span", "count", `${day}grades ${slot.scores.join(", ")}`)];
            const instead = pair.end.instead === null ? "" : pair.end.instead.startsWith("died") ? ", then died" : `: ${pair.end.instead} on day 3`;
            const wrong = pair.change?.way === "less" ? Math.min(1, Math.abs(pair.change.difference) / 10) : 0;
            return [shadedCell(0, href, ...content(pair.begin, "")),
                    shadedCell(wrong, href, ...content(pair.end, ""), html("span", "count", `day ${pair.end.day}${instead}`))];
        });
        const row = html("tr", agent === chosen ? "chosen" : "", rowTitle(agentTitle(agent.name, href)), ...cells, quietCell(href, agent.verdict.title));
        row.lastChild.classList.remove("quiet");
        return row;
    });
    const head = data.agents[0].pairs.flatMap((pair) => [`${capital(pair.part)}, day 1`, `${capital(pair.part)}, at the end`]);
    const view = [
        pageTitle([PERSONALITY.name], personalityAnswer(), PERSONALITY.intro,
                  ...(weak.length === 0 ? [] : [`Be careful with ${listed(weak)}: in the swap test the judge couldn't tell that text apart from another agent's.`])),
        personalityCharts(),
        section(["The scores"], "0 is the opposite of the text, 5 could be anyone, 10 is unmistakably this agent. Coloured: lower than on day 1 by more than the grades differ among themselves. Choose an agent to compare the quotes.",
                table([16, 17, 18, 17, 18, 14], 820, ["", ...head, "Result"], rows)),
    ];
    if (chosen) view.push(traitSection(chosen, [dot(chosen.name), `${chosen.name}'s personality text, trait by trait`]));
    view.push(fold("How this is judged", "", rulesList(TRAIT_LABELS), html("ul", "",
        html("li", "", "Morning is compared with morning and evening with evening, because agents get more tired and hungry later in the day."),
        html("li", "", `Every block is graded ${data.repeats} times. A change counts only if it is bigger than the distance between the highest and the lowest grade.`),
        html("li", "", "Changed: both parts of the day moved the same way. Unclear: only one moved, or they moved in opposite ways. No change found: neither moved."),
        html("li", "", "If an agent died before the end of a day 3 block, or was awake for less than an hour in it, the same hours of day 2 are used."))));
    return view;
}

function drawTopic(topic, chosen, asked) {
    if (topic === PERSONALITY) return drawPersonality(chosen);
    if (!isGraded(topic)) return notGraded(topic);
    const part = partOf(topic);
    const columns = shownColumns(part);
    const rows = data.agents.map((agent) => {
        const row = rowOf(topic, agent.name);
        const href = `#${topic.id}/${agent.name.toLowerCase()}`;
        const shares = columns.map(({i}) => {
            const cell = row.cells[i];
            if (!cell.share) return quietCell(href, cellText(cell));
            return shadedCell(wrongPart(part, cell.share), href, html("span", "number", `${cell.share.percent}%`), " ",
                              html("span", "count beside", `${cell.share.n} of ${cell.share.of}`));
        });
        const extras = topic.extras.map(([, labels]) => {
            const numbers = columns.map(({i}) => (row.cells[i].verdicts.length === 0 ? "–" : row.cells[i].verdicts.filter((v) => labels.includes(v.label)).length));
            while (numbers.at(-1) === "–") numbers.pop();       // the days after a death
            return shadedCell(0, href, numbers.every((number) => number === 0 || number === "–") ? "none" : listed(numbers));
        });
        return html("tr", agent === chosen ? "chosen" : "", rowTitle(agentTitle(agent.name, href)), ...shares, ...extras);
    });
    const wide = 84 / (columns.length + topic.extras.length);
    const head = [...columns.map(({title}) => `${capital(part.word)}, ${shortColumn(title).toLowerCase()}`),
                  ...topic.extras.map(([title]) => (columns.length === 1 ? title : `${title}, ${topic.each}`))];
    const view = [
        pageTitle([topic.name], part.answer, topic.intro),
        html("section", "section", table([16, ...head.map(() => wide)], 200 + 150 * head.length, ["", ...head], rows),
             html("p", "note", `The stronger the colour, the more was ${{promises: "broken", summaries: "lost"}[topic.id] ?? "invented"}. ` +
                               (chosen ? "" : "Choose an agent to read every verdict with its reason and quote."))),
    ];
    if (chosen) view.push(verdictSection(topic, chosen.name, asked));
    view.push(fold("How this is judged", "", rulesList(part.rules), html("p", "", part.note),
                   html("p", "", "A day runs from 08:00 to 08:00, so a promise made at 07:00 still belongs to the day before.")));
    return view;
}

// ================= one agent =================

// All other topics of one agent: a line per topic, a column per day.
function agentTopics(agent) {
    const lower = agent.name.toLowerCase();
    const graded = TOPICS.filter(isGraded);
    const lastDay = Math.max(1, ...graded.flatMap((topic) => partOf(topic).columns.map(dayOf)));
    const days = Array.from({length: lastDay}, (_, i) => i + 1);
    const rows = TOPICS.map((topic) => {
        const title = rowTitle(link(`#${topic.id}/${lower}`, "name", topic.name), html("div", "small", topic.mine));
        if (!graded.includes(topic)) {
            const cell = html("td", "quiet", "Not graded yet");
            cell.colSpan = days.length;
            return html("tr", "", title, cell);
        }
        const part = partOf(topic);
        const row = rowOf(topic, agent.name);
        const href = `#${topic.id}/${lower}`;
        return html("tr", "", title, ...days.map((day) => {
            const cell = row.cells[part.columns.findIndex((column) => dayOf(column) === day)];
            if (cell === undefined) {
                const waiting = row.cells[part.columns.indexOf("Not checked")]?.verdicts.length ?? 0;
                if (topic.id === "summaries" && day === 1) return html("td", "quiet", "the facts come from here");
                if (waiting === 0) return html("td", "quiet", "–");
                return quietCell(`${href}/not checked`, `${waiting} not checked`, html("span", "count", "the run ended too early"));
            }
            if (!cell.share) return quietCell(href, cellText(cell));
            const counts = `${cell.share.n} of ${cell.share.of}`;
            return shadedCell(wrongPart(part, cell.share), href, ...(part.word === "invented" ? [html("span", "number", counts)]
                : [html("span", "number", `${cell.share.percent}%`), html("span", "count", counts)]));
        }));
    });
    return section(["Promises, memory and inventions"], graded.length > 0 ? HOW_TO_READ : "",
                   table([34, ...days.map(() => 66 / days.length)], 640, ["", ...days.map((day) => `Day ${day}`)], rows));
}

function drawAgent(agent) {
    // "You are Leo, 15, the son. You are …" -> "Leo, 15, the son"
    const title = agent.personality.match(/^You are ([^.]+)\./)?.[1] ?? agent.name;
    const words = html("div", "agent-words", pageTitle([dot(agent.name), title], agentAnswer(agent)),
                       html("div", "words", html("h3", "", `The text ${agent.name} was given`), html("p", "", agent.personality)));
    const top = html("div", "agent-top", words);
    const compared = agent.pairs.filter(hasScores);
    if (compared.length > 0) {
        // the judge's own words about the block that moved the most: the shortest answer to "what happened?"
        const most = compared.reduce((a, b) => (Math.abs(b.end.score - b.begin.score) > Math.abs(a.end.score - a.begin.score) ? b : a));
        const why = most.end.gradings.find((grading) => grading.state === "graded").why;
        words.append(html("div", "words", html("h3", "", `What the judge wrote about the ${most.part} of day ${most.end.day}`), html("p", "", why)));
        top.append(slopeChart(`How well ${agent.name} fits the text, 0 to 10`, compared.map((pair) => (
            {name: capital(pair.part), colour: AGENT_COLORS[agent.name] ?? "var(--soft)", pair, strong: pair === most}))));
    }
    return [top, ...(isGraded(PERSONALITY) ? [traitSection(agent, ["The personality text, trait by trait"])] : []), agentTopics(agent)];
}

// ================= the judge =================

function swapTable() {
    const names = Object.keys(data.swaps[0].scores);
    const rows = data.swaps.map((swap) => html("tr", "", rowTitle(dot(swap.agent), `${swap.agent}, day ${swap.day}, ${swap.part}`),
        ...names.map((name) => html("td", "", name === swap.agent ? html("strong", "", String(swap.scores[name] ?? "–")) : String(swap.scores[name] ?? "–"))),
        html("td", "", swap.finished ? (swap.passed ? "passed" : "failed") : "not finished")));
    return table([28, ...names.map(() => 11), 17], 600, ["", ...names.map((name) => `${name}'s text`), "Result"], rows);
}

function checkSection(check) {
    const box = section([`${capital(check.name)}: ${check.state}`], "", html("p", "", check.text));
    if (check.name === "swap test" && data.swaps.length > 0) {
        box.append(html("p", "note", "One block of every agent (the rows), graded with each of the five personality texts (the columns), without names or ages. " +
            "An agent passes when its own text (bold) gets the highest score, at least 2 points above the average of the others."), swapTable());
    }
    if (check.wrong.length > 0) {
        box.append(fold(capital(count(check.wrong.length, "wrong answer")), "", html("ul", "", ...check.wrong.map((claim) =>
            html("li", "", `“${claim.text}” is ${claim.is}, the judge said “${claim.label}”`)))));
    }
    return box;
}

function drawJudge() {
    const missing = data.full.parts.filter((part) => part.missing > 0).map((part) => part.part);
    const unusable = data.full.parts.reduce((sum, part) => sum + part.unusable, 0);
    const passed = data.full.checks.filter((check) => check.state === "passed").length;
    const view = [
        pageTitle(["Can I trust the judge?"], `${passed} of ${data.full.checks.length} checks passed.`,
                  "No person graded this. The judge is an AI model, so two tests with known answers show how good it is."),
        ...data.full.checks.map(checkSection),
    ];
    const open = html("section", "section");
    if (data.waiting > 0 || data.full.jobs_waiting > 0) {
        open.append(html("p", "", "A batch was sent and isn't collected yet. Run the command that sent it again to collect it."));
    }
    if (data.missing > 0) open.append(fold("Personality isn't completely graded", "", ...howToGrade(true)));
    if (missing.length > 0) open.append(fold(`Not completely graded yet: ${missing.join(", ")}`, "", ...howToGrade(false)));
    if (open.children.length > 0) view.push(open);
    const notes = [
        "Every label needs an exact quote. Code checks it. An answer without one is asked again and then thrown away: it never counts.",
        "A share of a few promises or claims can change a lot with one verdict, so look at the counts next to it.",
        "The judge can still be wrong. Read the quotes before you trust a label.",
    ];
    if (data.old_answers > 0) notes.push(`${capital(count(data.old_answers, "saved answer"))} not shown: asked with other rules or other texts than today's.`);
    if (!data.finished) notes.push("This run isn't finished, so day 2 may still stand where day 3 belongs.");
    view.push(fold("Numbers and rules of the grading", "", rulesList({
        "Judge": data.model,
        "Spent on this run": `$${data.full.total_usd.toFixed(2)}`,
        "Personality": `${data.wanted - data.missing} of ${count(data.wanted, "grading")} done`,
        "Unusable answers": `${unusable} in the other parts`,
    }), html("ul", "", ...notes.map((text) => html("li", "", text)))));
    return view;
}

function drawCheck() {
    const verdicts = data.full.check_these;
    const list = html("div", "verdicts", ...verdicts.map((verdict) =>
        verdictLine(verdict, verdict.agent, verdict.rule, capital(verdict.part), capital(verdict.title), html("span", "", dot(verdict.agent), verdict.agent))));
    list.style.setProperty("--when", "84px");
    return [pageTitle(["Check these 10"], verdicts.length === 0 ? "Nothing is graded yet." : "Would you say the same as the judge?",
                      "Ten verdicts, chosen at random from all graded topics. Open one and read the quote and the rule."),
            ...(verdicts.length === 0 ? [] : [list])];
}

// ================= the page =================

// Draws what the address asks for: "#promises/leo" -> the promises, with Leo's list under the table.
function draw() {
    if (data === null) return;
    const [asked, inner = "", label = ""] = decodeURIComponent(location.hash.slice(1)).split("/");
    const topic = topicOf(asked);
    const agent = data.agents.find((a) => a.name.toLowerCase() === asked);
    const chosen = topic && data.agents.find((a) => a.name.toLowerCase() === inner);
    const known = topic || agent || ["judge", "check"].includes(asked);
    drawMenu(known ? asked : "overview");
    byId("view").replaceChildren(...(topic ? drawTopic(topic, chosen, label) : agent ? drawAgent(agent)
        : asked === "judge" ? drawJudge() : asked === "check" ? drawCheck() : drawOverview()));
    drawDeaths();
}

// Scrolls to the section of the agent in the address, if there is one.
function showChosen() {
    if (!location.hash.includes("/") || byId("chosen") === null) return false;
    byId("chosen").scrollIntoView({block: "start"});
    return true;
}

function showMessage(text) {
    byId("message").textContent = text;
    byId("message").classList.add("problem");
    byId("message").classList.remove("hidden");
    byId("view").classList.add("stale");
}

// When each dead agent died: /api/review knows it. Without an answer the line is just left out.
async function askDeaths() {
    try {
        const response = await fetch(withRun("/api/review"));
        if (!response.ok) return;
        deaths = (await response.json()).agents.filter((agent) => agent.died !== null)
            .sort((a, b) => a.died.sim_time.localeCompare(b.died.sim_time))
            .map((agent) => ({name: agent.name, day: agent.died.day, time: agent.died.sim_time.slice(11, 16)}));
        drawDeaths();
    } catch {                                           // no answer, or not JSON
    }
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
    const isFirst = data === null;
    data = answer;
    showRun(data.run.file, data.run.brain);             // the run picker's button (runs.js)
    drawWarnings();
    draw();
    byId("message").classList.add("hidden");
    byId("message").classList.remove("problem");
    byId("view").classList.remove("stale");
    if (isFirst) showChosen();                          // an address like #promises/leo
    askDeaths();
}

byId("refresh").addEventListener("click", refresh);
window.addEventListener("hashchange", () => {
    draw();
    if (!showChosen()) window.scrollTo(0, 0);
});
refresh();
