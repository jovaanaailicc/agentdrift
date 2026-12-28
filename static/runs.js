// The run picker in the header of every page, and the run every request asks for.
// Loaded before app.js / metrics.js / review.js / analysis.js, which use RUN, withRun() and showRun().
//
// The choice is only in the page's address (/?run=run3.db): two tabs can show two runs, and a reload
// or a copied link keeps it. Without ?run the server decides: the newest run, or the file it was
// started with. The list holds plain links, so choosing a run simply loads the page again.

"use strict";

const RUN = new URLSearchParams(location.search).get("run");    // "run3.db"; null = the server decides

let runsRequest = 0;        // numbers each /api/runs request, so a late, older answer is ignored

// The address with ?run=... added; unchanged if there is no run to ask for.
function withRun(url, run = RUN) {
    if (run === null) return url;
    return url + (url.includes("?") ? "&" : "?") + "run=" + encodeURIComponent(run);
}

// "run3.db" -> "run3"
function runTitle(file) {
    return file.replace(/\.db$/, "");
}

// The text on the closed button: "run3 · ai"
function showRun(file, brain) {
    document.getElementById("run-label").textContent = `${runTitle(file)} · ${brain}`;
}

// ================= the list =================

// One line of the list. href null = a line that can't be clicked. textContent, never innerHTML.
function runLine(text, href, current = false) {
    const line = document.createElement("li");
    const content = document.createElement(href === null ? "span" : "a");
    content.textContent = text;
    if (href !== null) content.href = href;
    if (current) content.setAttribute("aria-current", "true");
    line.appendChild(content);
    return line;
}

// answer: /api/runs, {default, automatic, runs: [...]}
function drawRuns(answer) {
    const lines = [];
    // back to the address without ?run
    const first = runLine(answer.automatic ? "newest run (automatic)" : `${answer.default} (from the command line)`,
                          location.pathname, RUN === null);
    const chosenByServer = answer.runs.find((run) => run.file === answer.default);
    first.firstChild.dataset.name = chosenByServer?.name ?? "";     // for metrics.js: whose day to forget
    lines.push(first);
    for (const run of answer.runs) {
        if (run.error !== null) {
            lines.push(runLine(`${runTitle(run.file)} · can't be shown: ${run.error}`, null));
            continue;
        }
        const text = `${runTitle(run.file)} · ${run.brain} · Day ${run.day} ${run.last_time.slice(11, 16)} · ` +
                     (run.finished ? "finished" : "unfinished");
        const line = runLine(text, withRun(location.pathname, run.file), run.file === RUN);
        line.firstChild.dataset.name = run.name;
        line.firstChild.title = `${run.first_time} to ${run.last_time}, tick ${run.tick}, $${run.cost_usd.toFixed(4)}`;
        lines.push(line);
    }
    document.getElementById("run-list").replaceChildren(...lines);
}

// The list is asked for every time it is opened, so new runs appear.
async function openRuns() {
    const list = document.getElementById("run-list");
    list.replaceChildren(runLine("loading…", null));
    list.classList.remove("hidden");
    document.getElementById("run-button").setAttribute("aria-expanded", "true");
    const request = ++runsRequest;
    let answer = null;
    let problem = "server not reachable";
    try {
        const response = await fetch("/api/runs");
        const body = await response.json();
        if (response.ok) answer = body;
        else problem = `server: ${body.error}`;
    } catch {                                       // no answer, or not JSON: `problem` says it
    }
    if (request !== runsRequest) return;            // opened again meanwhile
    if (answer === null) list.replaceChildren(runLine(problem, null));
    else drawRuns(answer);
}

function closeRuns() {
    document.getElementById("run-list").classList.add("hidden");
    document.getElementById("run-button").setAttribute("aria-expanded", "false");
}

function runsOpen() {
    return !document.getElementById("run-list").classList.contains("hidden");
}

// ================= start =================

if (RUN !== null) document.getElementById("run-label").textContent = runTitle(RUN);   // until the first answer

// the links between the pages keep the chosen run
for (const link of document.querySelectorAll("#metrics-link, #live-link, #review-link, #analysis-link")) {
    link.href = withRun(link.getAttribute("href"));
}

document.getElementById("run-button").addEventListener("click", () => runsOpen() ? closeRuns() : openRuns());
document.getElementById("run-list").addEventListener("click", (event) => {
    if (event.target.closest("a") !== null) closeRuns();        // also for Ctrl+click, which opens a new tab
});
document.addEventListener("click", (event) => {                 // a click anywhere else closes it
    if (runsOpen() && event.target.closest("#run-picker") === null) closeRuns();
});
document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && runsOpen()) {
        closeRuns();
        document.getElementById("run-button").focus();
    }
});
