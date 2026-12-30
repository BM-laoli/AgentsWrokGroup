const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const esc = (t) =>
  String(t ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c],
  );
const uid = () =>
  Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
const icon = (key, s = 18) =>
  `<i aria-hidden="true"><svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icons[key]}</svg></i>`;
const btn = (act, key, label, cls = "icon", size = 18) =>
  `<button type="button" data-act="${act}" aria-label="${label}" title="${label}" class="${cls}">${icon(key, size)}</button>`;
const app = $("#app"),
  modal = $("dialog");
let editingGroupId, timer;
function toast(msg) {
  clearTimeout(timer);
  $("#toast").hidden = false;
  $("#toast").textContent = msg;
  timer = setTimeout(() => ($("#toast").hidden = true), 2700);
}
const action = (act, text, key = "", cls = "outline") =>
  `<button type="button" class="${cls}" data-act="${act}">${key ? icon(key, 15) : ""}${text}</button>`;
const panelTitle = (title, desc, actions = "") =>
  `<div class="between pagehead"><div class="grow"><h2>${esc(title)}</h2><p class="sub">${esc(desc)}</p></div>${actions}</div>`;
const newTaskButton = () => `<button type="button" class="primary" data-act="newtask" aria-label="新建任务" title="新建任务">${icon("plus", 15)}新建任务</button>`;
const withPage = (content) =>
  `<section class="pane"><div class="page">${content}</div></section>`;
const empty = (txt, ico = "list-checks", control = "") =>
  `<div class="empty">${icon(ico, 30)}<p>${esc(txt)}</p>${control}</div>`;
