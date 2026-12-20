import { act, call, esc, fmt, icon, loadCatalog, loadUsers, store, ui, userName } from "./core.js";
import { empty } from "./widgets.js";

export const friendsWin = {
  title: "Friends", icon: "users", size: [720, 480], place: [0.2,0.07,0.72,0.86], key: "8",
  mount(body, win) {
    let rows = [], catalog, selected = "", query = "", generation = 0, alive = true;
    const refresh = async () => {
      const current = ++generation, target = store.viewer, region = store.region;
      try {
        const [r,c] = await Promise.all([call("friends.list"),loadCatalog(),loadUsers()]);
        if (!alive || current !== generation || target !== store.viewer || region !== store.region) return;
        rows=r; catalog=c; render();
      } catch(ex) { if(alive && current===generation) body.innerHTML=empty(esc(ex.message)); }
    };
    const supportName = id => {const c=catalog?.supportById.get(id); return c ? c.name+" · "+c.title : id ? "#"+id : "None";};
    const render = () => {
      const others = (store.users[store.region]?.users || []).filter(u => u.id!==store.viewer && !rows.some(r=>r.viewer_id===u.id));
      body.innerHTML = `<div class="pane-top"><div class="row"><b class="grow">${esc(userName(store.user()))} · ${rows.length} friends</b></div>
        <div class="ed-row"><label class="grow">Add existing profile<select data-friend-profile><option value="">Select a playable profile</option>${others.map(u=>`<option value="${esc(u.id)}">${esc(userName(u))} · ${esc(u.id)}</option>`).join("")}</select></label>
        <button class="btn primary sm" data-add>${icon("plus")} Add friend</button></div>
        <label class="search"><span>${icon("search")}</span><input data-filter placeholder="Search friends" value="${esc(query)}"></label></div>
        <div class="pane-scroll"><div class="editor profile-friend-grid">${rows.filter(r=>((r.name||"")+" "+r.viewer_id+" "+supportName(r.support_card_id)).toLowerCase().includes(query.toLowerCase())).map(r=>`
          <div class="ed-sec profile-friend-card"><div class="row"><div class="grow"><b>${esc(r.name)}</b><div class="faint">#${esc(r.viewer_id)}</div></div><button class="btn sm" data-open-profile="${esc(r.viewer_id)}">Profile</button></div>
          <div class="section">Featured loans</div><div>${esc(supportName(r.support_card_id))}</div>
          <div class="faint">LB ${r.lb ?? "—"} · EXP ${fmt(r.exp || 0)} · Veteran ${r.veteran ?? "—"}</div>
          <div class="ed-row"><button class="btn sm" data-edit="${esc(r.viewer_id)}">Edit loans</button><button class="btn sm" data-remove="${esc(r.viewer_id)}">Remove</button></div>
          <div data-loans="${esc(r.viewer_id)}"></div></div>`).join("") || empty("No matching friends.")}</div></div>`;
    };
    body.classList.add("flush");
    body.addEventListener("input",e=>{if(e.target.matches("[data-filter]")){query=e.target.value;const pos=e.target.selectionStart;render();const i=body.querySelector("[data-filter]");i.focus();i.setSelectionRange(pos,pos);}});
    body.addEventListener("click",async e=>{
      const b=e.target.closest("button"); if(!b)return;
      const target=store.viewer, region=store.region, opts={viewer:target,region};
      if(b.hasAttribute("data-add")){
        const id=body.querySelector("[data-friend-profile]").value;
        if(id&&await act(b,"Add friend",()=>call("friends.add",{viewer_id:id},opts),"Friend added"))refresh();
      } else if(b.dataset.remove){
        if(await act(b,"Remove friend",()=>call("friends.remove",{viewer_id:b.dataset.remove},opts),"Friend removed"))refresh();
      } else if(b.dataset.openProfile){
        store.setTarget(region,b.dataset.openProfile); ui.open("users",{tab:"profile"});
      } else if(b.dataset.edit){
        const id=b.dataset.edit, box=body.querySelector(`[data-loans="${id}"]`);
        try{
          const d=await call("friends.inventory",{viewer_id:id},opts);
          if(!box?.isConnected || store.viewer!==target || store.region!==region)return;
          const row=rows.find(r=>r.viewer_id===id);
          box.innerHTML=`<label>Owned support<select data-card><option value="">Keep current</option>${d.supports.map(c=>`<option value="${c.support_card_id}" ${c.support_card_id===row.support_card_id?"selected":""}>${esc(supportName(c.support_card_id))} · LB ${c.limit_break_count} · EXP ${fmt(c.exp)}</option>`).join("")}</select></label><label>Owned veteran<select data-veteran><option value="">Keep current</option>${d.veterans.map(v=>`<option value="${v.id}" ${v.id===row.veteran?"selected":""}>#${v.id} · ${esc(catalog?.umaById.get(v.card_id)?.name || v.card_id)} · ${fmt(v.rank_score||0)}</option>`).join("")}</select></label><button class="btn primary sm" data-save-loans="${id}">${icon("save")} Save</button>`;
        }catch(ex){if(box?.isConnected)box.textContent=ex.message;}
      } else if(b.dataset.saveLoans){
        const box=b.parentElement, card=box.querySelector("[data-card]").value, veteran=box.querySelector("[data-veteran]").value;
        if(await act(b,"Save loans",()=>call("friends.feature",{viewer_id:b.dataset.saveLoans,...(card?{support_card_id:+card}:{}),...(veteran?{veteran:+veteran}:{})},opts),"Loans saved"))refresh();
      }
    });
    const off=store.on(k=>{if(k==="target")refresh();});
    win.refresh=refresh; refresh();
    return ()=>{alive=false;off();};
  }
};
