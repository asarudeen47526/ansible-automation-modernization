/* Reusable side drawer: slides in from the right over the page, which stays visible behind it.

   const d = new Drawer("files");
   d.open({title, subtitle, tabs: [{id, label}], tab, render: tabId => html, onTab, nav: {prev, next},
           onRequestClose, returnFocus: () => element});

   - role="dialog", focus moves into the drawer and is trapped there while it is open; on close it returns to
     returnFocus() (for example the table row that opened it).
   - Esc and the close button call onRequestClose (the page usually updates the URL, then calls close()).
   - Width: 50% of the viewport by default, resizable between 35% and 70% with the left edge handle (mouse,
     touch or arrow keys); remembered per viewer. Below 1024px wide it is full screen.
*/
"use strict";

const DRAWER_MIN = 35, DRAWER_MAX = 70, DRAWER_DEFAULT = 50;
const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

class Drawer {
  constructor(name) {
    this.name = name;
    this.opts = null;
    this.tab = null;
    const el = document.createElement("div");
    el.className = "drawer";
    el.id = `drawer-${name}`;
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.setAttribute("aria-labelledby", `drawer-${name}-title`);
    el.hidden = true;
    el.innerHTML = `
      <div class="drawer-resize" role="separator" aria-orientation="vertical" aria-label="Resize panel" tabindex="0"
           aria-valuemin="${DRAWER_MIN}" aria-valuemax="${DRAWER_MAX}"></div>
      <div class="drawer-head">
        <div class="drawer-titles"><h2 id="drawer-${name}-title" class="drawer-title"></h2><div class="drawer-sub"></div></div>
        <div class="drawer-actions">
          <button class="icon-btn" data-act="prev" aria-label="Previous" title="Previous (k)">‹</button>
          <button class="icon-btn" data-act="next" aria-label="Next" title="Next (j)">›</button>
          <button class="icon-btn" data-act="close" aria-label="Close" title="Close (Esc)">✕</button>
        </div>
      </div>
      <div class="drawer-tabs" role="tablist"></div>
      <div class="drawer-body" tabindex="-1"></div>`;
    document.body.appendChild(el);
    el._drawer = this;  // lets the global Escape handler reach the instance
    this.el = el;
    this.body = $(".drawer-body", el);
    this.setWidth(Prefs.get(`drawer.${name}.width`, DRAWER_DEFAULT), false);

    el.addEventListener("click", e => {
      const b = e.target.closest("[data-act]");
      if (b && b.closest(".drawer-actions")) this._act(b.dataset.act);
      const t = e.target.closest(".drawer-tabs [role=tab]");
      if (t) this.selectTab(t.dataset.tab, true);
    });
    el.addEventListener("keydown", e => this._keys(e));
    this._resize($(".drawer-resize", el));
  }

  get isOpen() { return !this.el.hidden; }

  open(opts) {
    const wasOpen = this.isOpen;
    this.opts = opts;
    if (opts.returnFocus || !wasOpen) this._returnTo = opts.returnFocus || null;
    $(".drawer-title", this.el).textContent = opts.title || "";
    $(".drawer-sub", this.el).innerHTML = opts.subtitle || "";
    const tabs = opts.tabs || [];
    this.tab = tabs.some(t => t.id === opts.tab) ? opts.tab : (tabs[0]?.id ?? null);
    const tl = $(".drawer-tabs", this.el);
    tl.hidden = !tabs.length;
    tl.innerHTML = tabs.map(t => `<button role="tab" id="drawer-${this.name}-tab-${t.id}" data-tab="${t.id}"
      aria-controls="drawer-${this.name}-body" aria-selected="${t.id === this.tab}" tabindex="${t.id === this.tab ? 0 : -1}">${esc(t.label)}</button>`).join("");
    this.body.id = `drawer-${this.name}-body`;
    this.body.setAttribute("role", tabs.length ? "tabpanel" : "region");
    this._nav();
    this._render();
    if (!wasOpen) {
      this.el.hidden = false;
      document.body.classList.add("drawer-open");
      requestAnimationFrame(() => this.el.classList.add("open"));
      (this.opts.initialFocus?.() || $(".drawer-title", this.el)).focus?.({preventScroll: true});
      if (document.activeElement === document.body || !this.el.contains(document.activeElement)) {
        $('[data-act="close"]', this.el).focus();
      }
    }
  }

  /** Re-render the current tab (for example after data arrived) without moving focus. */
  refresh(patch = {}) {
    if (!this.opts) return;  // closed meanwhile (for example a late response)
    Object.assign(this.opts, patch);
    if ("subtitle" in patch) $(".drawer-sub", this.el).innerHTML = patch.subtitle || "";
    if ("title" in patch) $(".drawer-title", this.el).textContent = patch.title || "";
    this._nav();
    this._render();
  }

  selectTab(id, user = false) {
    if (!this.opts || id === this.tab) return;
    this.tab = id;
    $$(".drawer-tabs [role=tab]", this.el).forEach(b => {
      const on = b.dataset.tab === id;
      b.setAttribute("aria-selected", on);
      b.tabIndex = on ? 0 : -1;
    });
    this._render();
    if (user) this.opts.onTab?.(id);
  }

  close() {
    if (!this.isOpen) return;
    this.el.classList.remove("open");
    this.el.hidden = true;
    document.body.classList.remove("drawer-open");
    const target = typeof this._returnTo === "function" ? this._returnTo() : this._returnTo;
    this.opts?.onClosed?.();
    this.opts = null;
    if (target && document.contains(target)) target.focus({preventScroll: false});
  }

  setWidth(pct, save = true) {
    const w = Math.max(DRAWER_MIN, Math.min(DRAWER_MAX, Math.round(pct)));
    this.width = w;
    this.el.style.setProperty("--drawer-w", w + "vw");
    $(".drawer-resize", this.el).setAttribute("aria-valuenow", w);
    if (save) Prefs.set(`drawer.${this.name}.width`, w);
  }

  _render() {
    if (!this.opts) return;
    const out = this.opts.render(this.tab);
    if (typeof out === "string") this.body.innerHTML = out;
    if (this.tab) this.body.setAttribute("aria-labelledby", `drawer-${this.name}-tab-${this.tab}`);
    this.opts.afterRender?.(this.tab, this.body);
  }

  _nav() {
    const n = this.opts?.nav || {};
    $('[data-act="prev"]', this.el).disabled = !n.prev;
    $('[data-act="next"]', this.el).disabled = !n.next;
    $('[data-act="prev"]', this.el).hidden = $('[data-act="next"]', this.el).hidden = !("prev" in n || "next" in n);
  }

  _act(a) {
    if (!this.opts) return;
    if (a === "close") this.requestClose();
    else if (a === "prev" && this.opts.nav?.prev) this.opts.nav.prev();
    else if (a === "next" && this.opts.nav?.next) this.opts.nav.next();
  }

  requestClose() {
    if (!this.opts) return;
    if (this.opts.onRequestClose) this.opts.onRequestClose(); else this.close();
  }

  _keys(e) {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this.requestClose(); return; }
    if (e.key === "Tab") {  // focus trap
      const f = $$(FOCUSABLE, this.el).filter(x => !x.hidden && x.offsetParent !== null);
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || !this.el.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      return;
    }
    const inField = e.target.closest("input,textarea,select");
    if (!inField && e.target.getAttribute("role") === "tab" && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
      const tabs = $$(".drawer-tabs [role=tab]", this.el), i = tabs.indexOf(e.target);
      const nx = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
      this.selectTab(nx.dataset.tab, true); nx.focus(); e.preventDefault();
      return;
    }
    if (!inField && !e.ctrlKey && !e.metaKey && !e.altKey) {
      if (e.key === "j") { this._act("next"); }
      else if (e.key === "k") { this._act("prev"); }
    }
  }

  _resize(handle) {
    let drag = false;
    handle.addEventListener("pointerdown", e => { drag = true; handle.setPointerCapture(e.pointerId); e.preventDefault(); this.el.classList.add("resizing"); });
    handle.addEventListener("pointermove", e => { if (drag) this.setWidth((innerWidth - e.clientX) / innerWidth * 100, false); });
    const end = () => { if (drag) { drag = false; this.el.classList.remove("resizing"); this.setWidth(this.width); } };
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    handle.addEventListener("keydown", e => {
      if (e.key === "ArrowLeft") { this.setWidth(this.width + 2); e.preventDefault(); }
      if (e.key === "ArrowRight") { this.setWidth(this.width - 2); e.preventDefault(); }
    });
  }
}

/* Escape anywhere closes the open drawer (focus may be on the table behind it after a click there). */
document.addEventListener("keydown", e => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const open = $$(".drawer").find(d => !d.hidden);
  if (open && open._drawer) { e.preventDefault(); open._drawer.requestClose(); }
});
