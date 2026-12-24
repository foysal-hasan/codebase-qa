import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/codebase-qa/projects" + path, ...rest);
const POLL_MS = 1200, PAGE = 50, LINES = 200;
const STATES = { indexing: "Reading the code", ready: "Ready", failed: "Not ready" };
const fail = (e) => say(e.message, true);
let project = null, shown = null, turn = 0, timer = 0;

// Pages of a list: each loads items after the last one that is shown.
function pager(button, box, load, row, none) {
  let last = null;
  const next = async (first = false) => {
    if (first) last = null;
    const items = await load(last);
    if (!items) return;
    last = items.at(-1)?.id ?? last;
    if (first) box.replaceChildren();
    box.append(...items.map(row));
    if (first && !items.length) box.append(none());
    button.hidden = items.length < PAGE;
  };
  button.onclick = (e) => busy(e.target, "Loading…", () => next());
  return () => next(true);
}

// Projects
const loadProjects = pager($("older-projects"), $("projects"), (last) => api(`?limit=${PAGE}` + (last ? `&before=${last}` : "")),
  (p) => el("tr", {}, el("td", {}, el("a", { href: `#project/${p.id}`, textContent: p.name })), el("td", { textContent: p.files }), el("td", { textContent: STATES[p.status] }), el("td", { textContent: `${new Date(p.updated_at).toLocaleString()}, ${p.updated_by}` })),
  () => el("tr", {}, el("td", { colSpan: 4 }, "No projects yet. ", el("a", { href: "#new", textContent: "Add your first project." }))));
$("new-form").onsubmit = (e) => {
  e.preventDefault();
  busy(e.submitter, "Uploading…", async () => { const added = await api("", "POST", new FormData(e.target)); e.target.reset(); location.hash = `#project/${added.id}`; });
};
$("sample").onclick = (e) => busy(e.target, "Loading…", async () => { location.hash = `#project/${(await api("/sample", "POST")).id}`; });

// One project
async function openProject(id) {
  $("title").textContent = $("state").textContent = ""; $("result").replaceChildren(); $("filter").value = ""; closeFile();
  showProject(await api(`/${id}`)); openTab("ask");
}
function showProject(p) {
  project = p;
  $("title").textContent = p.name;
  const meaning = p.embedded < p.pieces ? ` Search by meaning is ready for ${p.embedded.toLocaleString()} of them.` : "";
  $("state").textContent = p.status === "ready" ? `${p.files.toLocaleString()} files, ${p.pieces.toLocaleString()} pieces of code.${meaning}` : p.status === "indexing" ? "Reading the code. You can ask questions in a moment." : p.error;
  document.querySelectorAll("#ask-form button").forEach((b) => { b.disabled = p.status !== "ready"; });
  const c = p.changes, rows = [["Version", `${p.version}, uploaded ${new Date(p.updated_at).toLocaleString()} by ${p.updated_by}`], ["Files", `${p.files}: ${c.added} added, ${c.changed} changed, ${c.unchanged} unchanged, ${c.deleted} deleted`], ["Skipped files", p.skipped], ["Credentials removed", p.redacted]];
  $("facts").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", { textContent: v })]));
  clearTimeout(timer);
  if (p.status === "indexing" || (p.status === "ready" && p.embedded < p.pieces)) timer = setTimeout(async () => {
    try { const fresh = await api(`/${p.id}`); if (project?.id === p.id) { showProject(fresh); if (p.status === "indexing" && tab === "symbols") await loadSymbols(); } } catch (e) { if (project?.id === p.id) fail(e); }
  }, POLL_MS);
}
$("upload-form").onsubmit = (e) => {
  e.preventDefault();
  const body = new FormData(e.target); body.append("version", project.version);
  busy(e.submitter, "Uploading…", async () => { showProject(await api(`/${project.id}/code`, "PUT", body)); e.target.reset(); $("result").replaceChildren(); closeFile(); return "New version uploaded."; });
};
$("delete").onclick = (e) => { if (confirm(`Delete “${project.name}”, its code and its answers?`)) busy(e.target, "Deleting…", async () => { await api(`/${project.id}`, "DELETE"); location.hash = "#projects"; }); };

// Tabs
const tabs = [...document.querySelectorAll("[role=tab]")];
const TABS = { ask: () => {}, symbols: () => loadSymbols(), history: () => loadHistory(), upload: () => {} };
let tab = "ask";
function openTab(name) {
  tab = name;
  for (const t of tabs) { const on = t.id === `tab-${name}`; t.setAttribute("aria-selected", on); t.tabIndex = on ? 0 : -1; $(t.getAttribute("aria-controls")).hidden = !on; }
  Promise.resolve(TABS[name]()).catch(fail);
}
tabs.forEach((t, i) => {
  t.onclick = () => openTab(t.id.slice(4));
  t.onkeydown = (e) => { const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key]; if (step) { const next = tabs[(i + step + tabs.length) % tabs.length]; next.click(); next.focus(); } };
});

// Code reader
function closeFile() { shown = null; $("code").replaceChildren(); $("where").textContent = "No file open"; $("reader-note").textContent = "Choose a result to read its code here."; $("up").hidden = $("down").hidden = true; }
async function openFile(path, start, end, stale = false, from = start - 8) {
  from = Math.max(1, from);
  const id = project.id, page = await api(`/${id}/lines?path=${encodeURIComponent(path)}&start=${from}&count=${LINES}`);
  if (project?.id !== id) return;
  shown = { path, start, end, stale, from };
  $("where").textContent = `${path}:${start}-${end}`;
  $("reader-note").textContent = stale ? "This file changed after the question was answered, so the marked lines may be wrong." : "";
  $("up").hidden = from <= 1; $("down").hidden = from + LINES > page.total;
  $("code").replaceChildren(...page.lines.map((text, i) => el("li", { className: from + i >= start && from + i <= end ? "on" : "" }, el("span", { textContent: from + i }), text)));
  const on = document.querySelector("#code .on");
  $("code").scrollTop = on ? on.offsetTop - $("code").offsetTop - 60 : 0;
  if (matchMedia("(max-width:900px)").matches) $("reader").scrollIntoView();
}
const move = (step) => openFile(shown.path, shown.start, shown.end, shown.stale, shown.from + step).catch(fail);
$("up").onclick = () => move(-LINES);
$("down").onclick = () => move(LINES);

// Results
function hit(h, then) {
  const title = h.name === h.path ? `${h.path}, top-level code` : h.name, about = (h.doc || h.signature).split("\n")[0];
  return el("button", { type: "button", className: "hit", onclick: () => { openFile(h.path, h.start, h.end, h.stale).catch(fail); then?.(h); } }, el("strong", { textContent: title }), el("span", { className: "soft", textContent: `${h.kind}, ${h.path}:${h.start}-${h.end}` }),
    about !== title && el("span", { textContent: about }), h.found_by && el("span", { className: "soft", textContent: `Found by ${h.found_by.map((f) => ({ symbol: "name", keyword: "words", semantic: "meaning" })[f]).join(" and ")}${h.stale ? ". This file has changed since" : ""}` }));
}
function claim(c) {
  return el("div", { className: "claim" }, !c.verified && el("p", { className: "bad", textContent: "Not verified: a quote for this claim is missing from the code." }), el("p", { textContent: c.text }),
    ...c.citations.map((x) => el("span", {}, el("button", { type: "button", className: "source", textContent: `${x.path}:${x.start}${x.end > x.start ? `-${x.end}` : ""}`, onclick: () => openFile(x.path, x.start, x.end, x.stale).catch(fail) }), x.stale && el("small", { textContent: "file changed since " }))),
    ...c.rejected.map((x) => el("p", { className: "bad", textContent: `Rejected, ${x.reason}: ${x.quote}` })));
}
function showQuestion(q) {
  const { hits, notice, answer } = q.result, parts = [el("h2", { textContent: q.text })];
  if (q.status === "working") parts.push(el("p", { className: "note", textContent: q.explain ? "Finding the code and reading it. This can take a minute." : "Finding the code." }));
  if (q.error) parts.push(el("p", { className: "note", textContent: q.status === "failed" ? q.error : `There is no AI answer: ${q.error}` }));
  if (notice) parts.push(el("p", { className: "note", textContent: notice }));
  if (answer) {
    parts.push(el("h3", { textContent: "AI answer" }), el("p", { className: "soft", textContent: "The app checked that each quoted line is in the code. Read the lines to see whether they support the claim." }));
    if (!answer.answerable) parts.push(el("p", { className: "bad", textContent: "The code that was found does not fully answer this question." }));
    parts.push(...answer.claims.map(claim), answer.gap && el("p", { textContent: `Not shown in the code that was found: ${answer.gap}` }));
  }
  if (q.status === "ready") parts.push(el("h3", { textContent: "Code that was found" }), ...hits.map((h) => hit(h)), !hits.length && el("p", { textContent: "Nothing matches. Try words that would appear in the code." }));
  $("result").replaceChildren(...parts.filter(Boolean));
}
$("ask-form").onsubmit = (e) => {
  e.preventDefault();
  const body = { text: e.target.elements.text.value, explain: e.submitter?.value !== "find" };
  busy(e.submitter ?? e.target, "", async () => watch(await api(`/${project.id}/questions`, "POST", body), project.id, ++turn));
};
async function watch(q, id, mine) {
  if (turn !== mine || project?.id !== id) return;
  showQuestion(q);
  if (q.status === "working") setTimeout(() => api(`/${id}/questions/${q.id}`).then((fresh) => watch(fresh, id, mine)).catch(fail), POLL_MS);
}

// Definitions
let search = 0;
const loadSymbols = pager($("more-symbols"), $("symbols"), async (last) => {
  const mine = ++search, found = await api(`/${project.id}/symbols?limit=${PAGE}&q=${encodeURIComponent($("filter").value)}` + (last ? `&after=${last}` : ""));
  return mine === search ? found : null;
}, (s) => hit(s, (x) => detail(x).catch(fail)), () => el("p", { textContent: "No function, method or class has this in its name." }));
async function detail(s) {
  const mine = ++search, d = await api(`/${project.id}/symbols/${s.id}`);
  if (mine !== search) return;
  const list = (title, rows) => [el("h3", { textContent: title }), ...rows.map((r) => hit(r, (x) => { if (["function", "method", "class"].includes(x.kind)) detail(x).catch(fail); })), !rows.length && el("p", { className: "soft", textContent: "None found in this project." })];
  $("more-symbols").hidden = true;
  $("symbols").replaceChildren(...[el("div", { className: "row" }, action("Back to the list", () => loadSymbols().catch(fail))), el("h2", { textContent: `${s.kind} ${s.name}` }), d.symbol.doc && el("p", { textContent: d.symbol.doc }), ...list("Called by", d.callers), ...list("Calls", d.callees), el("p", { className: "soft", textContent: "Calls are matched by name, so definitions that share a name are mixed." })].filter(Boolean));
}
let wait; $("filter").oninput = () => { clearTimeout(wait); wait = setTimeout(() => loadSymbols().catch(fail), 250); };

// History
const loadHistory = pager($("older-questions"), $("history"), (last) => api(`/${project.id}/questions?limit=${PAGE}` + (last ? `&before=${last}` : "")), (q) => {
  const item = el("li", {}, el("button", { type: "button", className: "hit", onclick: async () => { try { const id = project.id, full = await api(`/${id}/questions/${q.id}`); openTab("ask"); await watch(full, id, ++turn); } catch (e) { fail(e); } } }, el("strong", { textContent: q.text }), el("span", { className: "soft", textContent: `${new Date(q.created_at).toLocaleString()}, ${q.asked_by}` })),
    action("Delete", (e) => busy(e.target, "Deleting…", async () => { await api(`/${project.id}/questions/${q.id}`, "DELETE"); item.remove(); })));
  return item;
}, () => el("li", { textContent: "No questions yet." }));

const VIEWS = { projects: loadProjects, new: () => {}, project: openProject };
async function route() {
  const [name, id] = location.hash.slice(1).split("/"), view = VIEWS[name] && (name !== "project" || id) ? name : "projects";
  clearTimeout(timer); project = null; turn++;
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${view === "project" ? "projects" : view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try { await VIEWS[view](id); say(""); } catch (e) { fail(e); }
}
addEventListener("hashchange", route);
showUser().then(route, fail);
