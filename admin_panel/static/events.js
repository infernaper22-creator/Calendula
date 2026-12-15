// Server-wide event scheduling controls. No player save data is modified.
import { call, callFull, esc, keepScroll, store } from "./core.js";

export const eventsWin = {
  title: "Events", icon: "calendar", size: [700, 590], place: [0.12, 0.06, 0.76, 0.88], key: "e",
  mount(body) {
    body.classList.add("flush");
    let data=null, selected={}, force={}, busy=false, notice=null, auditLog="";
    const categories=[
      {key:"legend",title:"Periodic Legend Races",multi:true,desc:"Supports multiple races at once. This is separate from permanent daily Legend Races."},
      {key:"story",title:"Story Event · Prize Derby",desc:"The game exposes one active story event at a time."},
      {key:"transfer",title:"Transfer Events",desc:"The game exposes one transfer event at a time."},
      {key:"limited",title:"Limited-Time Shop",desc:"One limited-shop campaign is active at a time."},
      {key:"outing",title:"Let's Go! Uma Outing",desc:"Character outings. The outing API is implemented; force can activate a historical campaign regardless of its original dates. Also set and publish its client dates in Custom Support Cards / Private master data."},
    ];
    const date=(v)=>v?new Date(v*1000).toLocaleString():"—";
    async function load(){
      body.innerHTML='<div class="pane-scroll"><div class="empty">Loading event catalogue…</div></div>';
      try{data=await call("events.list",{}, {viewer:null});selected={...data.selected};force={...data.force};render();return true;}
      catch(e){if(!data){body.innerHTML=`<div class="empty">${esc(e.message)}</div>`;}throw e;}
    }
    function render(){if(!data)return;keepScroll(body,()=>{
      body.innerHTML=`${notice?`<div class="pane-top"><span class="${notice.error?'err-msg':'faint'}">${esc(notice.text)}</span></div>`:''}${auditLog?`<div class="pane-top"><b>Event save log</b><pre class="faint" style="white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 0">${esc(auditLog)}</pre></div>`:''}<div class="pane-top"><div class="section">Server-wide event schedule</div>
        <div class="faint">Choose which master-data events the server exposes. Historical events can be forced regardless of their dates. Settings apply without restarting the server. They do not edit player accounts.</div></div>
        <div class="pane-scroll">${categories.map(c=>{
          const rows=data.catalog[c.key]||[];const value=selected[c.key];
          const options=rows.map(r=>`<option value="${r.id}" ${!c.multi&&Number(value)===r.id?'selected':''}>${esc(r.label)} · ${date(r.start)} – ${date(r.end)}</option>`).join("");
          const current=c.multi?(Array.isArray(value)?value:[]):(value==null?[]:[Number(value)]);
          return `<section class="pane-top" style="border-bottom:1px solid var(--line)"><div class="row"><b>${esc(c.title)}</b><span class="grow"></span><span class="pill">${c.multi?'Multiple':'Single selection'}</span></div>
            <div class="faint">${esc(c.desc)}</div>
            ${c.multi?`<div class="row" style="gap:8px;flex-wrap:wrap;margin:8px 0"><button class="btn sm" data-all="${c.key}">Select all</button><button class="btn sm" data-none="${c.key}">Select none</button><span class="faint">${current.length} selected</span></div>
              <div class="buy-list">${rows.map(r=>`<label class="buy ${current.includes(r.id)?'on':''}"><input type="checkbox" data-id="${r.id}" data-cat="${c.key}" ${current.includes(r.id)?'checked':''}><span class="grow"><b>${esc(r.label)}</b><span class="faint" style="display:block">${date(r.start)} – ${date(r.end)}</span></span></label>`).join('')||'<div class="empty">No events in this region’s master data.</div>'}</div>`:
              `<select class="field" data-single="${c.key}" style="width:100%;margin:8px 0"><option value="">Use automatic schedule</option>${options}</select>`}
            <label class="buy ${force[c.key]?'on':''}" style="margin-top:8px"><input type="checkbox" data-force="${c.key}" ${force[c.key]?'checked':''} ${current.length?'':'disabled'}><span class="grow"><b>Force selected event(s), ignoring start/end dates</b><span class="faint" style="display:block">${c.key==='story'?'Some secondary story bonuses and date-gated subfeatures may still follow their own master-data dates.':''}</span></span></label>
          </section>`;
        }).join('')}</div><div class="pane-foot"><span class="faint">Configuration: ${esc(store.region.toUpperCase())}</span><span class="grow"></span><button class="btn" data-reset>Restore automatic schedules</button><button class="btn primary" data-save ${busy?'disabled':''}>${busy?'Saving…':'Save events'}</button></div>`;
    });}
    body.addEventListener('change',e=>{
      const box=e.target.closest('[data-id]');if(box){const k=box.dataset.cat,id=Number(box.dataset.id);if(!Array.isArray(selected[k]))selected[k]=[];selected[k]=box.checked?[...new Set([...selected[k],id])]:selected[k].filter(x=>x!==id);render();return;}
      const single=e.target.closest('[data-single]');if(single){selected[single.dataset.single]=single.value===''?null:Number(single.value);if(!selected[single.dataset.single])force[single.dataset.single]=false;render();return;}
      const f=e.target.closest('[data-force]');if(f){force[f.dataset.force]=f.checked;render();}
    });
    body.addEventListener('click',async e=>{
      const a=e.target.closest('[data-all],[data-none],[data-reset],[data-save]');if(!a||busy)return;
      if(a.dataset.all){selected.legend=(data.catalog.legend||[]).map(x=>x.id);render();return;}
      if(a.dataset.none){selected.legend=[];force.legend=false;render();return;}
      if(a.hasAttribute('data-reset')){selected={legend:null,story:null,transfer:null,limited:null,outing:null};force={legend:false,story:false,transfer:false,limited:false,outing:false};render();return;}
      if(a.hasAttribute('data-save')){
        busy=true;notice=null;render();
        try{
          const saved=await callFull('events.save',{selected,force},{viewer:null});
          auditLog=saved.log || '(The panel received a successful response, but no operation log was returned.)';
          await load();
          notice={text:'Event configuration saved and reloaded. The log below confirms the worker received the request and reloaded the file.',error:false};
        }catch(ex){
          auditLog=ex.detail || '';
          notice={text:`Could not complete the save/refresh: ${ex.message}`,error:true};
        }finally{
          busy=false;
          render();
        }
      }
    });
    const off=store.on(k=>{if(k==='target'&&data)load();});load();return off;
  }
};
