// Server-wide event scheduling controls. No player save data is modified.
import { call, callFull, esc, keepScroll, store } from "./core.js";

export const eventsWin = {
  title: "Events", icon: "calendar", size: [700, 590], place: [0.12, 0.06, 0.76, 0.88], key: "e",
  mount(body) {
    body.classList.add("flush");
    let data=null, selected={}, force={}, overwriteAll=false, special={}, busy=false, notice=null;
    let miscManual=false, miscOptions={reward_multiplier:2,race_ids:[]}, raceSearch="", raceOpen=false;
    const categories=[
      {key:"story",title:"Story Events",desc:"Un evento de historia activo a la vez."},
      {key:"transfer",title:"Transfer Events",desc:"Un evento de transferencia activo a la vez."},
      {key:"limited",title:"Limited-Time Shop",desc:"Una campaña de tienda limitada activa a la vez."},
      {key:"outing",title:"Let's Go! Uma Outing",desc:"Campañas de paseo de personajes."},
      {key:"misc",title:"Miscellaneous Events",multi:true,desc:"Cada tarjeta activa el evento en todos los escenarios compatibles. Los interruptores se mantienen hasta desactivarlos; Restaurar programación automática vuelve al calendario oficial."},
    ];
    const date=(v)=>v?new Date(v*1000).toLocaleString():"—";
    async function load(){
      body.innerHTML='<div class="pane-scroll"><div class="empty">Loading event catalogue…</div></div>';
      try{data=await call("events.list",{}, {viewer:null});selected={...data.selected};force={...data.force};overwriteAll=!!data.overwrite_all;special={...data.special};miscManual=!!data.misc_manual;miscOptions={reward_multiplier:2,race_ids:[],...data.misc_options};render();return true;}
      catch(e){if(!data){body.innerHTML=`<div class="empty">${esc(e.message)}</div>`;}throw e;}
    }
    function renderMiscOptions(rows){
      const reward=rows.find(r=>r.id===1), stars=rows.find(r=>r.id===9);
      const opts=stars?.options||[], chosen=new Set(miscOptions.race_ids);
      const anyMatch=opts.some(o=>o.label.toLowerCase().includes(raceSearch.toLowerCase()));
      return `<div class="misc-event-options">
        <div class="faint">${miscManual?'Control manual: campañas no seleccionadas desactivadas.':'Programación automática: activa una tarjeta para pasar a control manual.'}</div>
        ${reward?`<label class="row"><b>Career Rewards</b><span class="grow"></span>
          <select data-reward-multiplier ${busy?'disabled':''}>${(reward.options||[]).map(o=>`<option value="${o.id}" ${Number(miscOptions.reward_multiplier)===o.id?'selected':''}>×${o.id}</option>`).join('')}</select>
        </label>`:''}
        ${stars?`<div class="row"><b>Star Pieces</b><span class="faint">${stars.historical_count} campañas históricas</span><span class="grow"></span>
          <button type="button" class="btn" data-race-open aria-expanded="${raceOpen}" ${busy?'disabled':''}>${chosen.size}/${opts.length} · ${raceOpen?'Cerrar selector':'Elegir carreras'}</button></div>
          ${raceOpen?`<div class="misc-race-selector">
            <input type="search" data-race-search placeholder="Buscar carreras…" value="${esc(raceSearch)}" aria-label="Buscar carreras">
            <div class="row misc-race-actions"><button type="button" class="btn" data-race-all>Seleccionar todas</button><button type="button" class="btn" data-race-none>Deseleccionar todas</button></div>
            <div class="misc-race-list">${opts.map(o=>`<label class="row misc-race-choice" data-race-name="${esc(o.label.toLowerCase())}" ${o.label.toLowerCase().includes(raceSearch.toLowerCase())?'':'hidden'}><input type="checkbox" data-star-race="${o.id}" ${chosen.has(o.id)?'checked':''}> ${esc(o.label)}</label>`).join('')}</div>
            <div class="faint" data-race-empty ${anyMatch?'hidden':''}>No hay carreras que coincidan.</div>
          </div>`:''}
        `:''}
      </div>`;
    }
    function render(){if(!data)return;keepScroll(body,()=>{
      body.innerHTML=`${notice?`<div class="pane-top"><span class="${notice.error?'err-msg':'faint'}">${esc(notice.text)}</span></div>`:''}<div class="pane-top"><div class="section">Server-wide event schedule</div>
        <div class="faint">Selecciona los eventos que expondrá el servidor. Al guardar se actualizará la configuración y se publicará una copia privada de master.mdb con sus fechas y tablas dependientes. Si activas Force, el evento se desplaza a la fecha de servertime del cliente conservando su duración. El master.mdb original del juego no se modifica.</div>
        <label class="row"><input type="checkbox" data-overwrite-all ${overwriteAll?'checked':''} ${busy?'disabled':''}> <b>Sobreescribir todos los eventos</b></label><div class="faint">Si está activo, solo estarán disponibles los eventos elegidos de las categorías del panel; las categorías vacías no tendrán eventos oficiales. Para Login Bonus solo afecta a campañas temporales; los demás tipos se controlan por separado. Si está desactivado, las categorías vacías conservan su programación automática.</div></div>
        <div class="pane-scroll">${categories.map(c=>{
          const rows = [...(data.catalog[c.key] || [])].sort((a, b) => Number(a.id) - Number(b.id));
          const value=selected[c.key]==null?null:Number(selected[c.key]);
          const multi=!!c.multi;const chosen=multi?(Array.isArray(selected[c.key])?selected[c.key]:[]):[];
          return `<section class="pane-top" style="border-bottom:1px solid var(--line)"><div class="row"><b>${esc(c.title)}</b><span class="grow"></span><span class="pill">${rows.length} eventos</span></div>
            <div class="faint">${esc(c.desc)}</div>
            <div class="event-card-grid">${rows.map(r=>{
              const active=multi?chosen.includes(r.id):value===r.id;
              const dates=c.key==="misc"?(active?"Activo":(!miscManual&&!overwriteAll?"Automático":"Inactivo")):`${date(r.start)} – ${date(r.end)}`;
              const imageSrc=r.image==='transfer'?'/transfer-art/tf.png': c.key === 'outing' ? '/outing/outing.jpg': c.key === 'limited' ? '/limitedshop/limited.png':(c.key==='misc'?`/campaign/${encodeURIComponent(r.image)}`:`/icons/${esc(r.image||'storyevent')}/${r.id}`);
              return `<button type="button" class="event-card ${c.key==='misc'?'event-card-compact':''} ${active?'on':''}" data-event="${c.key}" data-event-id="${r.id}" aria-pressed="${active}">
                ${c.key!=='misc'||r.image?`<img src="${imageSrc}" alt="" loading="lazy" onerror="this.classList.add('missing')">`:''}
                <span class="event-card-name">${esc(r.label)}</span>
                ${r.status?`<span class="event-card-dates">${esc(r.status)}</span>`:''}
                ${r.description?`<span class="event-card-dates">${esc(r.description)}</span>`:''}
                <span class="event-card-dates">${esc(dates)}${c.key==='misc'&&r.id===1?' · ×'+miscOptions.reward_multiplier:c.key==='misc'&&r.id===9?' · '+miscOptions.race_ids.length+' carreras':''}</span>
              </button>`;
            }).join('')||'<div class="empty">No hay eventos en los datos maestros de esta región.</div>'}</div>
            ${c.key==='misc'?renderMiscOptions(rows):''}
          </section>`;
        }).join('')}
        <section class="pane-top" style="border-bottom:1px solid var(--line)">
          <div class="row"><b>Anniversary Shops</b><span class="grow"></span><span class="pill">${(data.catalog.anniversary||[]).length} tiendas</span></div>
          <div class="faint">Tiendas de aniversario independientes de Limited-Time Shop. Seleccionar una sustituye las demás. Sin selección se aplica el calendario oficial, salvo si se desactiva o se sobreescriben los eventos.</div>
          <label class="row"><input type="checkbox" data-anniv-disabled ${special.anniversary_disabled?'checked':''} ${busy?'disabled':''}> Desactivar todas las tiendas de aniversario</label>
          <div class="event-card-grid">${(data.catalog.anniversary||[]).map(r=>{
            const active=Number(special.anniversary_id)===r.id;
            return `<button type="button" class="event-card event-card-compact ${active?'on':''}" data-anniversary-id="${r.id}" aria-pressed="${active}" ${busy||special.anniversary_disabled?'disabled':''}>
              <span class="event-card-name">${esc(r.label)}</span><span class="event-card-dates">#${r.id} · ${esc(r.description)}</span>
              <span class="event-card-dates">${esc(date(r.start))} – ${esc(date(r.end))}</span></button>`;
          }).join('')||'<div class="empty">No hay tiendas de aniversario en esta región.</div>'}</div>
        </section>
        <section class="pane-top" style="border-bottom:1px solid var(--line)">
          <div class="row"><b>Login Bonus Settings</b></div>
          <div class="faint">Marca los tipos que quieras desactivar. El registro de días de inicio de sesión no se modifica.</div>
          ${[[1,'Normal Login Bonus'],[2,'Start Dash Bonus'],[3,'Campaign Login Bonus'],[4,'Multiple Step Bonus'],[5,'Comeback Bonus']].map(([id,label])=>
             `<label class="row"><input type="checkbox" data-login-disabled="${id}" ${(special.login_disabled_types||[]).includes(id)?'checked':''} ${busy?'disabled':''}> Desactivar ${esc(label)}</label>`).join('')}
          <label><b>Campaña histórica de inicio de sesión</b>
          <select data-login-campaign ${busy?'disabled':''} style="width:100%">
            <option value="">Programación automática / ninguna si se sobreescribe</option>
            ${(data.catalog.login||[]).map(r=>`<option value="${r.id}" ${Number(special.login_id)===r.id?'selected':''}>${esc(r.label)} · #${r.id} · ${r.days} días${r.steps>1?' · '+r.steps+' fases':''} · ${esc(date(r.start))}</option>`).join('')}
          </select></label>
          <div class="faint">Una campaña histórica sustituye las campañas temporales oficiales; los tipos desactivados tienen prioridad.</div>
        </section>
        </div><div class="pane-foot"><span class="faint">Configuración: ${esc(store.region.toUpperCase())}</span><span class="grow"></span><button class="btn" data-reset>Restaurar programación automática</button><button class="btn primary" data-save ${busy?'disabled':''}>${busy?'Guardando…':'Save events'}</button></div>`;
    });}
    
    body.addEventListener('change',e=>{
      if(busy)return;
      const t=e.target;
      if(t.matches('[data-reward-multiplier]')){miscOptions.reward_multiplier=Number(t.value);render();}
      else if(t.matches('[data-star-race]')){
        const id=Number(t.dataset.starRace), ids=new Set(miscOptions.race_ids);
        if(t.checked)ids.add(id);else ids.delete(id);
        miscOptions.race_ids=[...ids].sort((a,b)=>a-b);render();
      }
      else if(t.matches('[data-overwrite-all]'))overwriteAll=t.checked;
      else if(t.matches('[data-anniv-disabled]')){special.anniversary_disabled=t.checked;render();}
      else if(t.matches('[data-login-campaign]'))special.login_id=t.value?Number(t.value):null;
      else if(t.matches('[data-login-disabled]')){
        const id=Number(t.dataset.loginDisabled), list=special.login_disabled_types||[];
        special.login_disabled_types=t.checked?[...new Set([...list,id])]:list.filter(x=>x!==id);
      }
    });
    body.addEventListener('input',e=>{
      if(!e.target.matches('[data-race-search]'))return;
      raceSearch=e.target.value;
      let shown=0;
      for(const row of body.querySelectorAll('[data-race-name]')){
        row.hidden=!row.dataset.raceName.includes(raceSearch.toLowerCase());if(!row.hidden)shown++;
      }
      const empty=body.querySelector('[data-race-empty]');if(empty)empty.hidden=shown!==0;
    });
    body.addEventListener('click',async e=>{
      const a=e.target.closest('[data-event],[data-anniversary-id],[data-reset],[data-save],[data-race-open],[data-race-all],[data-race-none]');
      if(!a||busy)return;
      if(a.hasAttribute('data-race-open')){raceOpen=!raceOpen;render();return;}
      if(a.hasAttribute('data-race-all')||a.hasAttribute('data-race-none')){
        miscOptions.race_ids=a.hasAttribute('data-race-all')?(data.catalog.misc.find(r=>r.id===9)?.options||[]).map(r=>r.id):[];
        render();return;
      }
      if(a.hasAttribute('data-anniversary-id')){
        const id=Number(a.dataset.anniversaryId);
        special.anniversary_id=Number(special.anniversary_id)===id?null:id;
        render();return;
      }
      // Seleccionar o deseleccionar eventos.
      if(a.hasAttribute('data-event')){
        const key=a.dataset.event;
        const id=Number(a.dataset.eventId);
        if(key==='misc'){
          miscManual=true;
          if(id===9&&!selected.misc.includes(9)&&!miscOptions.race_ids.length)raceOpen=true;
          let list=Array.isArray(selected.misc)?selected.misc:[];
          const row=(data.catalog.misc||[]).find(x=>x.id===id);
          if(row?.exclusive_group && !list.includes(id)){
            list=list.filter(x=>!(data.catalog.misc||[]).some(y=>y.id===x && y.exclusive_group===row.exclusive_group));
          }
          selected.misc=list.includes(id)?list.filter(x=>x!==id):[...list,id].sort((x,y)=>x-y);
        }else{
          selected[key]=Number(selected[key])===id?null:id;
        }
        // Force automático para todas las categorías.
        force[key]=key==='misc'?selected.misc.length>0:selected[key]!=null;
        render();
        return;
      }
      // Restaurar programación automática.
      if(a.hasAttribute('data-reset')){
        selected={story:null, transfer:null, limited:null, outing:null, misc:[]};
        force={story:false,transfer:false,limited:false,outing:false,misc:false}; overwriteAll=false;
        miscManual=false;miscOptions={reward_multiplier:2,race_ids:[]};raceSearch='';raceOpen=false;
        special={anniversary_id:null,anniversary_disabled:false,login_id:null,login_disabled_types:[]};
        render();
        return;
      }
      // Guardar configuración.
      if(a.hasAttribute('data-save')){
        if(selected.misc.includes(9)&&!miscOptions.race_ids.length){
          raceOpen=true;notice={text:'Selecciona al menos una carrera de Star Pieces.',error:true};render();return;
        }
        busy=true; notice=null;
        render();
        try{
          await callFull('events.save',{selected,force,overwrite_all:overwriteAll,special,misc_manual:miscManual,misc_options:miscOptions},{viewer:null});
          await load();
          notice={
            text:'Configuración guardada y base privada publicada correctamente.',
            error:false
          };
        }catch(ex){
          notice={
            text:`No se pudo completar el guardado: ${ex.message}`,
            error:true
          };
        }finally{
          busy=false;
          render();
        }
      }
    });

    const off=store.on(k=>{if(k==='target'&&data)load();});load();return off;
  }
};
