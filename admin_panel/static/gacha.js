// Server-wide gacha banner visibility. This is a region setting, not a save edit.
import { call, esc, keepScroll, store } from "./core.js";

export const gachaWin = {
  title: "Gacha banners", icon: "cards", size: [760, 600], place: [0.12, 0.06, 0.76, 0.88], key: "g",
  mount(body, win) {
    body.classList.add("flush");
    let data = null, selected = new Set(), defaultMode = true, query = "", busy = false;
    let typeFilter = "all", outfitFilter = "all", currencyFilter = "all", caratFilter = "all", sortFilter = "newest";

    function dateLabel(value) {
      const n = Number(value || 0);
      if (!n) return "";
      const d = new Date(n * 1000);
      return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
    }

    function rarityLabel(banner, rarity) {
      const n = Number(rarity || 0);
      if (banner.kind === "Support") return ({ 3: "SSR", 2: "SR", 1: "R" })[n] || `R${n}`;
      return n ? `${n}★` : "—";
    }

    function openDetails(banner) {
      const rows = banner.featured_details || [];
      const list = rows.map((item) => {
        const name = `${item.name || "Unknown"}${item.alt_outfit ? " (Alt. Outfit)" : ""}`;
        return `<div class="gacha-detail-row" style="display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:12px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)">
          <span style="min-width:0"><b>${esc(name)}</b><span class="faint" style="display:block;font-size:11px;margin-top:3px">${esc(rarityLabel(banner, item.rarity))} · #${Number(item.card_id)}</span></span>
          <span class="faint" style="font-size:12px">Probabilidad</span>
          <b style="white-space:nowrap;font-variant-numeric:tabular-nums">${Number(item.rate || 0).toFixed(2)}%</b>
        </div>`;
      }).join("");
      body.insertAdjacentHTML("beforeend", `<div class="gacha-modal-backdrop" data-modal-backdrop style="position:absolute;inset:0;z-index:20;display:flex;align-items:center;justify-content:center;padding:18px;background:rgba(0,0,0,.72)">
        <section role="dialog" aria-modal="true" aria-label="Detalles del banner ${banner.id}" data-modal-panel style="width:min(520px,100%);max-height:100%;display:flex;flex-direction:column;overflow:hidden;border:1px solid rgba(255,255,255,.18);border-radius:14px;background-color:#242832;color:#f3f4f6;box-shadow:0 18px 60px rgba(0,0,0,.65)">
          <header style="display:flex;gap:12px;align-items:flex-start;padding:15px 16px;border-bottom:1px solid var(--line)">
            <div style="min-width:0;flex:1"><b style="display:block">${esc(banner.name || banner.gacha_title || `Banner #${banner.id}`)}</b><span class="faint" style="font-size:11px">Banner #${banner.id} · ${esc(banner.kind === "Support" ? "Cartas de apoyo destacadas" : "Umas destacadas")}</span></div>
            <button type="button" class="btn sm" data-modal-close aria-label="Cerrar detalles">Cerrar</button>
          </header>
          <div style="overflow:auto;padding:0 16px 14px">
            <div class="faint" style="font-size:12px;padding:12px 0 4px">Probabilidad por tirada, calculada sobre el total de probabilidades del banner.</div>
            ${list || `<div class="empty">No hay datos de personajes destacados para este banner.</div>`}
          </div>
        </section>
      </div>`);
      body.querySelector("[data-modal-close]")?.focus();
    }

    // While the details dialog is open, consume Escape here so the window-level
    // shortcut cannot close the Gacha Banners panel. Outside the dialog, Escape
    // keeps its original application-wide behavior.
    body.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || !body.querySelector("[data-modal-backdrop]")) return;
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation();
      body.querySelector("[data-modal-backdrop]")?.remove();
    }, true);

    async function load() {
      body.innerHTML = `<div class="pane-scroll"><div class="empty">Loading banner catalogue…</div></div>`;
      try {
        data = await call("gacha.list", {}, { viewer: null });
        defaultMode = data.visible_ids === null;
        selected = new Set((data.visible_ids || data.banners.map(b => b.id)).filter(id => data.banners.some(b => b.id === id && b.selectable !== false)));
        render();
      } catch (ex) {
        body.innerHTML = `<div class="pane-scroll"><div class="empty">${esc(ex.message)}</div></div>`;
      }
    }

    function render() {
      if (!data) return;
      const q = query.trim().toLowerCase();
      const list = data.banners.filter((b) => {
        const typeMatch = typeFilter === "all"
          || (typeFilter === "uma" && b.kind === "Character")
          || (typeFilter === "card" && b.kind === "Support");
        const outfits = b.featured_outfits || [];
        const outfitMatch = outfitFilter === "all"
          || (b.kind === "Character" && outfits.includes(outfitFilter));
        const costType = Number(b.cost_type || 0);
        // Existing Moneda filter: distinguish jewel/carats banners from ticket/other banners.
        const currencyMatch = currencyFilter === "all"
          || (currencyFilter === "carats" && (costType === 90 || costType === 92))
          || (currencyFilter === "tickets" && costType !== 90 && costType !== 92);
        // Additional filter requested: whether free carats are accepted.
        const caratMatch = caratFilter === "all"
          || (caratFilter === "paid_only" && (b.currency_class || (costType === 92 ? "paid_only" : "other")) === "paid_only")
          || (caratFilter === "free_carats" && (b.currency_class || (costType === 90 ? "free_carats" : "other")) === "free_carats")
          || (caratFilter === "other" && (b.currency_class || "other") === "other");
        const searchMatch = !q || String(b.id).includes(q)
          || String(b.name || "").toLowerCase().includes(q)
          || String(b.gacha_title || "").toLowerCase().includes(q)
          || String(b.kind || "").toLowerCase().includes(q)
          || (b.featured_names || []).some((n) => String(n).toLowerCase().includes(q));
        return typeMatch && outfitMatch && currencyMatch && caratMatch && searchMatch;
      }).sort((a, b) => {
        const aDate = Number(a.start_date ?? a.start ?? 0) || 0;
        const bDate = Number(b.start_date ?? b.start ?? 0) || 0;
        const delta = sortFilter === "oldest" ? aDate - bDate : bDate - aDate;
        return delta || (sortFilter === "oldest" ? Number(a.id) - Number(b.id) : Number(b.id) - Number(a.id));
      });
      const shown = defaultMode ? "Default rules" : `${selected.size} selected`;
      keepScroll(body, () => {
        body.innerHTML = `<style>
          .gacha-activate{transition:background .12s ease,color .12s ease,border-color .12s ease,filter .12s ease}
          .gacha-activate:hover{background:var(--accent)!important;border-color:var(--accent)!important;color:var(--text-on-accent,#fff)!important;filter:brightness(1.12);}
          .gacha-banner-card{border-color:color-mix(in srgb,var(--accent) 30%,var(--line))!important;transition:border-color .14s ease,box-shadow .14s ease;}
          .gacha-banner-card:not(.on):hover{border-color:var(--accent)!important;}
          .gacha-banner-card.on,.gacha-banner-card.on:hover{border-color:#c5a45a!important;box-shadow:inset 0 0 0 1px rgba(197,164,90,.22),0 0 0 1px rgba(197,164,90,.08);}
          .gacha-modal-backdrop{background:rgba(0,0,0,.72)!important;}
          .gacha-modal-backdrop [data-modal-panel]{background-color:#242832!important;color:#f3f4f6!important;isolation:isolate;}
          .gacha-filter-line{display:grid;grid-template-columns:minmax(132px,1fr) repeat(5,minmax(0,auto));gap:6px;align-items:center;width:100%;max-width:100%;white-space:nowrap;}
          .gacha-filter-line .search{display:block;min-width:0;width:100%;}
          .gacha-filter-line .search input{width:100%;min-width:0;box-sizing:border-box;}
          .gacha-filter-line select{width:100%;min-width:0;max-width:100%;box-sizing:border-box;padding-left:7px;padding-right:20px;font-size:11px;}
          @media(max-width:680px){.gacha-filter-line{grid-template-columns:minmax(110px,1fr) repeat(5,minmax(0,1fr));gap:4px}.gacha-filter-line select{font-size:10px;padding-left:4px;padding-right:15px}}
        </style><div class="pane-top">
          <div class="section">Banners shown to every player</div>
          <div class="faint">${defaultMode ? "No custom selection: the server's existing date/age rules apply. The checked cards show the full catalogue; changing any checkbox creates a custom list." : `${selected.size} selected of ${data.banners.length}.`}
            A custom list can include historic banners. Changes apply on the next gacha/index request; no server restart is needed.</div>
          <div class="gacha-filter-line">
            <label class="search"><input data-q type="search" placeholder="Buscar Uma, carta o ID…" value="${esc(query)}"></label>
            <select data-type-filter aria-label="Filtro Tipo" title="Tipo">
              <option value="all" ${typeFilter === "all" ? "selected" : ""}>Tipo: Todos</option>
              <option value="uma" ${typeFilter === "uma" ? "selected" : ""}>Umas</option>
              <option value="card" ${typeFilter === "card" ? "selected" : ""}>Apoyo</option>
            </select>
            <select data-outfit-filter aria-label="Filtro Outfit" title="Outfit">
              <option value="all" ${outfitFilter === "all" ? "selected" : ""}>Outfit: Todos</option>
              <option value="basic" ${outfitFilter === "basic" ? "selected" : ""}>Básico</option>
              <option value="alt" ${outfitFilter === "alt" ? "selected" : ""}>Alternativo</option>
            </select>
            <select data-carat-filter aria-label="Filtro carats gratuitos o de pago" title="Uso de carats">
              <option value="all" ${caratFilter === "all" ? "selected" : ""}>Carats: Todos</option>
              <option value="paid_only" ${caratFilter === "paid_only" ? "selected" : ""}>Solo pago</option>
              <option value="free_carats" ${caratFilter === "free_carats" ? "selected" : ""}>Acepta gratis</option>
              <option value="other" ${caratFilter === "other" ? "selected" : ""}>Otros / tickets</option>
            </select>
            <select data-sort-filter aria-label="Ordenar por fecha" title="Orden por fecha">
              <option value="newest" ${sortFilter === "newest" ? "selected" : ""}>Fecha ↓</option>
              <option value="oldest" ${sortFilter === "oldest" ? "selected" : ""}>Fecha ↑</option>
            </select>
          </div>
          <div class="row" style="gap:8px;flex-wrap:wrap">
            <button class="btn sm" data-a="all">Select all</button>
            <button class="btn sm" data-a="none">Select none</button>
            <span class="grow"></span><span class="pill">${shown}</span>
          </div>
        </div>
        <div class="pane-scroll"><div class="gacha-banner-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px;padding:10px 12px 14px;align-items:start">
          ${list.map((b) => {
            const checked = b.selectable !== false && (defaultMode || selected.has(b.id));
            const label = b.name || b.gacha_title || `${b.kind} banner`;
            const start = dateLabel(b.start_date), end = dateLabel(b.end_date);
            const dates = start ? `${start}${end ? ` – ${end}` : ""}` : "";
            return `<div class="gacha-banner-card ${checked ? "on" : ""}" style="display:flex;flex-direction:column;min-width:0;gap:7px;padding:9px;border:1px solid ${checked ? "var(--accent)" : "var(--line)"};border-radius:11px;background:var(--panel);overflow:hidden">
              <img src="/banner-art/${store.region === "jp" ? "jp/" : ""}${b.id}" alt="" loading="lazy" onerror="if(this.dataset.legacy){this.style.display='none';this.nextElementSibling.textContent='No artwork cached';}else if(this.dataset.jp){this.dataset.legacy='1';this.nextElementSibling.textContent='Legacy preview (region unverified)';this.src='/banner-art/${b.id}';}else{this.style.display='none';}" data-jp="${store.region === "jp" ? "1" : ""}" style="display:block;width:100%;aspect-ratio:512/188;object-fit:contain;border-radius:6px;background:var(--panel-2)">
              <span class="faint" style="font-size:11px"></span>
              <span style="display:block;min-width:0;padding:0 2px"><b title="${esc(label)}" style="display:block;line-height:1.3;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" aria-label="${esc(label)}">${esc(label)}</b>
                <span class="faint" style="display:block;margin-top:4px;font-size:11px">${esc(b.kind)} · #${b.id}${b.pickup_ids?.length > 1 ? ` · ${b.pickup_ids.length} featured` : b.pickup_id ? ` · Pickup ${b.pickup_id}` : ""}</span>
                ${dates ? `<span class="faint" style="display:block;margin-top:3px;font-size:11px">${esc(dates)}</span>` : ""}
              </span>
              <span class="faint" style="font-size:11px;margin-top:auto">${b.cards} cards</span>
              <div style="display:flex;gap:7px;align-items:center;margin-top:3px">
                <button type="button" class="btn sm gacha-activate" data-toggle-banner="${b.id}" aria-pressed="${checked}" ${b.selectable === false ? "disabled" : ""}>${b.selectable === false ? "Sin pool" : checked ? "Activado" : "Activar"}</button>
                <button type="button" class="btn sm" data-details="${b.id}">Detalles</button>
              </div>
            </div>`;
          }).join("") || `<div class="empty">No banners match this search.</div>`}
        </div></div>
        <div class="pane-foot"><span class="faint">Visibility is server-wide for ${esc(store.region.toUpperCase())}.</span><span class="grow"></span>
          <button class="btn primary sm" data-a="save" ${busy ? "disabled" : ""}>${busy ? "Saving…" : "Save selection"}</button>
        </div>`;
      });
    }

    body.addEventListener("input", (e) => {
      if (e.target.matches("[data-q]")) { query = e.target.value; render(); }
    });
    body.addEventListener("change", (e) => {
      if (e.target.matches("[data-type-filter]")) { typeFilter = e.target.value; render(); return; }
      if (e.target.matches("[data-outfit-filter]")) { outfitFilter = e.target.value; render(); return; }
      if (e.target.matches("[data-currency-filter]")) { currencyFilter = e.target.value; render(); return; }
      if (e.target.matches("[data-carat-filter]")) { caratFilter = e.target.value; render(); return; }
      if (e.target.matches("[data-sort-filter]")) { sortFilter = e.target.value; render(); return; }
    });
    body.addEventListener("click", async (e) => {
      const detailButton = e.target.closest("[data-details]");
      if (detailButton) {
        e.preventDefault(); e.stopPropagation();
        const banner = data?.banners.find((item) => item.id === Number(detailButton.dataset.details));
        if (banner) openDetails(banner);
        return;
      }
      if (e.target.closest("[data-modal-close]") || e.target.matches("[data-modal-backdrop]")) {
        body.querySelector("[data-modal-backdrop]")?.remove();
        return;
      }
      if (e.target.closest("[data-modal-panel]")) return;
      const toggle = e.target.closest("[data-toggle-banner]");
      if (toggle && !busy && !toggle.disabled) {
        const id = Number(toggle.dataset.toggleBanner);
        if (defaultMode) { defaultMode = false; selected = new Set(data.banners.filter(item => item.selectable !== false).map(item => item.id)); }
        if (selected.has(id)) selected.delete(id); else selected.add(id);
        render();
        return;
      }
      const b = e.target.closest("[data-a]");
      if (!b || busy) return;
      if (b.dataset.a === "all") { defaultMode = false; selected = new Set(data.banners.filter(x => x.selectable !== false).map(x => x.id)); render(); }
      if (b.dataset.a === "none") { defaultMode = false; selected.clear(); render(); }
      if (b.dataset.a === "reset") { defaultMode = true; selected = new Set(data.banners.filter(x => x.selectable !== false).map(x => x.id)); render(); }
      if (b.dataset.a === "save") {
        busy = true; render();
        try {
          await call("gacha.set_visible", { visible_ids: defaultMode ? null : [...selected] }, { viewer: null });
          busy = false;
          await load();
          body.insertAdjacentHTML("afterbegin", `<div class="pane-top"><div class="faint">Banner visibility saved.</div></div>`);
        } catch (ex) {
          busy = false; render();
          body.insertAdjacentHTML("afterbegin", `<div class="pane-top"><div class="err-msg">${esc(ex.message)}</div></div>`);
        }
        busy = false;
      }
    });

    const off = store.on((kind) => { if (kind === "target" && data) load(); });
    load();
    return off;
  },
};
