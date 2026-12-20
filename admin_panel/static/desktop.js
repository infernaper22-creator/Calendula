// The desktop: dock on the left, draggable / resizable glass windows
// (VivloToolkit's desktop.js; the dock's account list is a region switch +
// the account being edited).

import { REGION_NAME, act, call, color, esc, gameIcon, icon, loadCatalog, loadUsers, prefs, store, ui, userName } from "./core.js";
import { WINDOWS, drag } from "./windows.js";

const desktop = document.getElementById("desktop");
const dockApps = document.getElementById("dock-apps");
const dockRegion = document.getElementById("dock-region");
const dockLanguage = document.getElementById("dock-language");
const dockTarget = document.getElementById("dock-target");
const conn = document.getElementById("conn");
const hint = document.getElementById("wallpaper-hint");

const open = new Map();
const layout = prefs.get("layout", {});
let z = 10;
let focused = null;

// Keep every window reachable after restoring an old layout, changing browser
// zoom, resizing the viewport, or moving between displays. Measurements use
// CSS pixels, which already account for browser zoom.
function clampWindow(win, { resize = true } = {}) {
  if (!win?.el?.isConnected || win.el.classList.contains("max")) return;
  const maxW = Math.max(1, desktop.clientWidth);
  const maxH = Math.max(1, desktop.clientHeight);
  const minW = Math.min(300, maxW);
  const minH = Math.min(180, maxH);
  let w = win.el.offsetWidth || minW;
  let h = win.el.offsetHeight || minH;
  if (resize) { w = Math.min(Math.max(minW, w), maxW); h = Math.min(Math.max(minH, h), maxH); }
  const x = Math.min(Math.max(0, win.el.offsetLeft), Math.max(0, maxW - Math.min(w, 96)));
  const y = Math.min(Math.max(0, win.el.offsetTop), Math.max(0, maxH - 46));
  Object.assign(win.el.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });
}
function clampAllWindows() { for (const win of open.values()) clampWindow(win); }

function saveSession() {
  prefs.set("layout", layout);
  prefs.set("open", [...open.values()].sort((a, b) => a.z - b.z).map((w) => w.kind));
}

function placement(kind) {
  if (layout[kind]) return layout[kind];
  const G = 14;
  const W = Math.max(1, desktop.clientWidth - G), H = Math.max(1, desktop.clientHeight - G);
  const [fx, fy, fw, fh] = WINDOWS[kind].place;
  const [mw, mh] = WINDOWS[kind].size;
  const w = Math.min(W, Math.max(Math.min(mw, W), Math.round(W * fw) - G));
  const h = Math.min(H, Math.max(Math.min(mh, H), Math.round(H * fh) - G));
  return { x: Math.min(G + Math.round(W * fx), Math.max(0, W - Math.min(w, 96))), y: Math.min(G + Math.round(H * fy), Math.max(0, H - 46)), w, h };
}

function focus(win) {
  if (focused === win) return;
  focused?.el.classList.remove("focused");
  focused = win;
  if (win) {
    win.z = ++z;
    win.el.style.zIndex = win.z;
    win.el.classList.add("focused");
  }
  syncDock();
  saveSession();
}

function openWindow(kind, opts = {}) {
  const def = WINDOWS[kind];
  if (!def) return;
  let win = open.get(kind);
  if (win) {
    win.reveal?.(opts);
    focus(win);
    return win;
  }
  const p = placement(kind);
  const el = document.createElement("section");
  el.className = "win" + (p.max ? " max" : "");
  Object.assign(el.style, { left: p.x + "px", top: p.y + "px", width: p.w + "px", height: p.h + "px" });
  el.innerHTML = `<header class="titlebar"><span class="icon">${icon(def.icon)}</span>
      <span class="title">${esc(def.title)}</span><div class="tools"></div>
      <button class="wbtn" data-w="max" title="Maximize">${icon("maximize")}</button>
      <button class="wbtn close" data-w="close" title="Close (Esc)">${icon("close")}</button></header>
    <div class="win-body"></div><div class="resize"></div>`;
  desktop.append(el);

  win = {
    kind, el, z: 0, offs: [],
    body: el.querySelector(".win-body"),
    state: prefs.get("wstate." + kind, {}),
    save() { prefs.set("wstate." + kind, this.state); },
  };
  open.set(kind, win);

  const remember = () => {
    layout[kind] = { x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight, max: el.classList.contains("max") };
    saveSession();
  };
  const bar = el.querySelector(".titlebar");
  drag(bar, el, () => { clampWindow(win); remember(); });
  bar.addEventListener("dblclick", (e) => { if (!e.target.closest("button, select")) toggleMax(); });
  const toggleMax = () => { el.classList.toggle("max"); clampWindow(win); remember(); };
  el.querySelector('[data-w="max"]').onclick = toggleMax;
  el.querySelector('[data-w="close"]').onclick = () => closeWindow(kind);
  el.addEventListener("pointerdown", () => focus(win), true);
  resizer(el.querySelector(".resize"), el, remember);

  const tools = def.tools?.(win) || [];
  el.querySelector(".tools").append(...tools);
  win.cleanup = def.mount(win.body, win);
  win.reveal?.(opts);
  clampWindow(win);
  focus(win);
  syncDock();
  return win;
}

async function closeWindow(kind) {
  const win = open.get(kind);
  if (!win) return;
  if (win.beforeClose && !await win.beforeClose()) return;
  win.cleanup?.();
  for (const off of win.offs) off();
  win.el.remove();
  open.delete(kind);
  if (focused === win) {
    focused = null;
    const top = [...open.values()].sort((a, b) => b.z - a.z)[0];
    if (top) focus(top);
  }
  syncDock();
  saveSession();
}

function resizer(handle, el, onEnd) {
  handle.addEventListener("pointerdown", (e) => {
    e.stopPropagation();
    const sx = e.clientX, sy = e.clientY, w = el.offsetWidth, h = el.offsetHeight;
    handle.setPointerCapture(e.pointerId);
    el.classList.remove("max");
    const move = (m) => {
      const availableW = Math.max(1, desktop.clientWidth - el.offsetLeft);
      const availableH = Math.max(1, desktop.clientHeight - el.offsetTop);
      el.style.width = Math.max(Math.min(300, availableW), Math.min(w + m.clientX - sx, availableW)) + "px";
      el.style.height = Math.max(Math.min(180, availableH), Math.min(h + m.clientY - sy, availableH)) + "px";
    };
    const up = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", up);
      clampWindow({ el });
      onEnd();
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up);
  });
}

function toggle(kind) {
  const win = open.get(kind);
  if (win && focused === win) closeWindow(kind);
  else openWindow(kind);
}

// ------------------------------------------------------------ dock
dockApps.innerHTML = Object.entries(WINDOWS).filter(([, d]) => d.dock !== false).map(([kind, d]) =>
  `<button class="dock-btn" data-kind="${kind}">${icon(d.icon)}<span class="tip">${esc(d.title)}<kbd>Alt+${d.key}</kbd></span></button>`).join("");
dockApps.addEventListener("click", (e) => {
  const b = e.target.closest("[data-kind]");
  if (b) toggle(b.dataset.kind);
});

function syncDock() {
  for (const b of dockApps.children) {
    const win = open.get(b.dataset.kind);
    b.classList.toggle("open", !!win);
    b.classList.toggle("focused", !!win && win === focused);
  }
  hint.hidden = open.size > 0;
}

function renderRegion() {
  dockRegion.innerHTML = ["global", "jp"].map((r) =>
    `<button class="reg-btn ${store.region === r ? "on" : ""}" data-region="${r}" title="Edit ${REGION_NAME[r]} saves">${r === "global" ? "GL" : "JP"}</button>`).join("");
}
dockRegion.addEventListener("click", (e) => {
  const b = e.target.closest("[data-region]");
  if (b) store.setTarget(b.dataset.region);
});

function renderTarget() {
  const wasOpen = dockTarget.querySelector(".profile-switcher")?.hidden === false;
  const u = store.user(), lead = u?.leader;
  const data = store.users[store.region] || {};
  const route = data.routes?.[0];
  const active = route?.active;
  dockTarget.innerHTML = `<button title="Switch profile" data-profile-toggle><div class="avatar sm ${lead ? "has-img" : ""}" style="--c:${color(store.viewer)}">
      ${lead ? gameIcon("chara", lead, "av") : ""}<span class="initial">${esc(userName(u)[0]?.toUpperCase() || "?")}</span></div></button>
    <span class="tip">${esc(userName(u))} · ${esc(store.viewer)} · ${REGION_NAME[store.region]}</span>
    <div class="profile-switcher" hidden><div class="section">Profiles · ${REGION_NAME[store.region]}</div>
      <label>Editing<select data-profile-select>${(data.users || []).map(p=>`<option value="${esc(p.id)}" ${p.id===store.viewer?"selected":""}>${esc(userName(p))} · ${esc(p.id)}${p.id===active?" ✓":""}</option>`).join("")}</select></label>
      <label>Game identity<select data-profile-origin>${(data.devices || []).map(id=>`<option value="${esc(id)}" ${id===route?.origin?"selected":""}>${esc(userName(store.user(id)))} · ${esc(id)}</option>`).join("")}</select></label>
      <div class="faint">${route ? "Active: "+esc(userName(store.user(active))) : "Connect the original game account once."}
      ${route && route.selected!==active ? " · Pending reconnect: "+esc(userName(store.user(route.selected))) : ""}</div>
      <button class="btn primary sm" data-profile-activate ${data.devices?.length?"":"disabled"}>Play selected profile</button>
      <button class="btn sm" data-profile-manage>Manage profiles</button>
      ${route ? `<button class="btn sm" data-profile-release="${esc(route.origin)}">Return to original profile</button>` : ""}
    </div>`;
  if(wasOpen)dockTarget.querySelector(".profile-switcher").hidden=false;
}
dockTarget.addEventListener("change", e => {
  if(e.target.matches("[data-profile-select]")) store.setTarget(store.region,e.target.value);
});
dockTarget.addEventListener("click", async e => {
  if(e.target.closest("[data-profile-toggle]")) { const panel=dockTarget.querySelector(".profile-switcher"); panel.hidden=!panel.hidden; }
  if(e.target.closest("[data-profile-manage]")) openWindow("users");
  const release=e.target.closest("[data-profile-release]");
  if(release && window.confirm("Close the game before releasing this binding. Continue?")) {
    const origin=release.dataset.profileRelease;
    if(await act(release,"Release binding",()=>call("users.release",{confirm:origin},{viewer:origin}),"Original profile selected. Reconnect to continue."))await loadUsers();
  }
  const b=e.target.closest("[data-profile-activate]");
  if(b) {
    const origin=dockTarget.querySelector("[data-profile-origin]").value;
    if(await act(b,"Switch game profile",()=>call("users.activate",{origin}),"Profile selected. Return to the title screen and reconnect.")) await loadUsers();
  }
});
document.addEventListener("pointerdown",e=>{if(!dockTarget.contains(e.target)){const panel=dockTarget.querySelector(".profile-switcher");if(panel)panel.hidden=true;}});


store.on((kind) => {
  if (kind === "conn") {
    conn.classList.toggle("down", !store.connected);
    conn.title = store.connected ? "Connected" : "Lost the admin panel server";
  }
  if (kind === "target" || kind === "users") { renderRegion(); renderTarget(); }
});

const keys = Object.fromEntries(Object.entries(WINDOWS).filter(([, d]) => d.key).map(([k, d]) => [d.key, k]));
document.addEventListener("keydown", (e) => {
  if (e.altKey && keys[e.key]) { e.preventDefault(); toggle(keys[e.key]); return; }
  const typing = e.target.closest?.("input, select, textarea");
  if (e.key === "Escape" && focused && !typing && !focused.el.querySelector(".modal")) closeWindow(focused.kind);
});

// Browser zoom normally emits resize; visualViewport also covers pinch zoom
// and mobile browser chrome changes. ResizeObserver catches desktop layout shifts.
window.addEventListener("resize", clampAllWindows, { passive: true });
window.visualViewport?.addEventListener("resize", clampAllWindows, { passive: true });
window.visualViewport?.addEventListener("scroll", clampAllWindows, { passive: true });
const desktopResizeObserver = "ResizeObserver" in window ? new ResizeObserver(clampAllWindows) : null;
desktopResizeObserver?.observe(desktop);

// ------------------------------------------------------------ start
const languageLabel = "Prefer English names when available (including JP); otherwise use the original name. Changing this refreshes the panel.";
dockLanguage.innerHTML = `<button class="reg-btn ${store.preferEnglish ? "on" : ""}" aria-label="${languageLabel}" aria-pressed="${store.preferEnglish}" title="${languageLabel}">EN</button>`;
dockLanguage.querySelector("button").addEventListener("click", () => {
  prefs.set("preferEnglish", !store.preferEnglish);
  // Rebuild all open pickers and cached names using the saved preference.
  // The existing desktop session restores the same windows after reload.
  location.reload();
});
ui.open = openWindow;
renderRegion();
renderTarget();
loadUsers(store.region);
loadCatalog(store.region).catch(() => {});
for (const kind of prefs.get("open", null) ?? ["users"]) openWindow(kind);
