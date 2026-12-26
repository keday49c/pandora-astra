// Pandora Astra — Canvas/Design (externo: CSP script-src 'self').
"use strict";
const $ = id => document.getElementById(id);
const API = "/api/v1/design";
let designId = new URLSearchParams(location.search).get("id");
let canvas = null, selectedId = null, zoom = 0.5, formats = [];
let history = [], historyIdx = -1;

function msg(text, cls=""){ const m=$("msg"); m.textContent=text; m.className=cls; }
async function api(path, opts={}){
  const r = await fetch(API+path, {credentials:"same-origin",
    ...opts, headers:{"Content-Type":"application/json","X-Requested-With":"PandoraAstra", ...(opts.headers||{})}});
  if(!r.ok){ let d=""; try{ d=(await r.json()).error.message; }catch(e){}
    throw new Error(d || ("HTTP "+r.status)); }
  return r.json();
}
function uid(){ return Math.random().toString(16).slice(2,14); }
function pushHistory(){
  history = history.slice(0, historyIdx+1);
  history.push(JSON.stringify(canvas)); historyIdx++;
  if(history.length>60){ history.shift(); historyIdx--; }
}
function restore(json){ canvas = JSON.parse(json); selectedId=null; render(); }
$("undoBtn").onclick=()=>{ if(historyIdx>0){ historyIdx--; restore(history[historyIdx]); } };
$("redoBtn").onclick=()=>{ if(historyIdx<history.length-1){ historyIdx++; restore(history[historyIdx]); } };

function selected(){ return canvas.elements.find(e=>e.id===selectedId) || null; }
function bgCss(){
  const bg = canvas.background;
  if(bg.gradient) return `linear-gradient(${bg.gradient.angle}deg, ${bg.gradient.from}, ${bg.gradient.to})`;
  return bg.color;
}
function render(){
  const stage = $("stage");
  stage.style.width = canvas.width*zoom+"px";
  stage.style.height = canvas.height*zoom+"px";
  stage.style.background = bgCss();
  $("zoomLabel").textContent = Math.round(zoom*100)+"%";
  stage.innerHTML = "";
  for(const el of canvas.elements){
    if(el.hidden) continue;
    const d = document.createElement("div");
    d.className = "el" + (el.id===selectedId?" sel":"") + (el.locked?" locked":"");
    d.style.left = el.x*zoom+"px"; d.style.top = el.y*zoom+"px";
    d.style.width = el.width*zoom+"px"; d.style.height = el.height*zoom+"px";
    d.style.opacity = el.opacity;
    d.style.transform = `rotate(${el.rotation||0}deg)`;
    if(el.type==="text"){
      const t=document.createElement("div"); t.className="txt";
      t.textContent = el.text; t.style.color = el.fill;
      t.style.fontSize = el.font_size*zoom+"px";
      t.style.fontFamily = (el.font_family||"Inter")+",sans-serif";
      t.style.fontWeight = el.font_weight==="bold"?"700":"400";
      t.style.textAlign = el.align; t.style.lineHeight = el.line_height||1.15;
      d.appendChild(t);
    } else if(el.type==="image"){
      const img=document.createElement("img"); img.src=el.src; img.alt=el.name;
      img.style.cssText="width:100%;height:100%;object-fit:cover;pointer-events:none";
      d.appendChild(img);
    } else if(el.type==="line"){
      d.style.height = Math.max(2,(el.stroke_width||4)*zoom)+"px";
      d.style.background = el.stroke||el.fill;
      d.style.transformOrigin = "0 50%";
      const ang = Math.atan2(el.height, el.width)*180/Math.PI;
      d.style.width = Math.hypot(el.width,el.height)*zoom+"px";
      d.style.transform = `rotate(${ang+(el.rotation||0)}deg)`;
    } else {
      d.style.background = el.fill;
      if(el.type==="circle") d.style.borderRadius="50%";
      if(el.type==="rect") d.style.borderRadius=(el.corner_radius||0)*zoom+"px";
      if(el.type==="triangle") d.style.clipPath="polygon(50% 0,0 100%,100% 100%)";
      if(el.stroke && el.stroke_width)
        d.style.border = `${el.stroke_width*zoom}px solid ${el.stroke}`;
    }
    d.addEventListener("pointerdown", ev=>startDrag(ev, el));
    stage.appendChild(d);
  }
  renderLayers(); renderProps();
}
function renderLayers(){
  const box=$("layers"); box.innerHTML="";
  [...canvas.elements].reverse().forEach(el=>{
    const row=document.createElement("div");
    row.className="layer"+(el.id===selectedId?" sel":"");
    row.innerHTML=`<span></span>`;
    row.querySelector("span").textContent =
      `${el.hidden?"◌ ":""}${el.locked?"🔒 ":""}${el.name} (${el.type})`;
    row.onclick=()=>{ selectedId=el.id; render(); };
    box.appendChild(row);
  });
}
function renderProps(){
  const el=selected();
  $("noSel").hidden=!!el; $("selProps").hidden=!el;
  if(!el) return;
  $("pText").value=el.text||""; $("pText").disabled=el.type!=="text";
  $("pFill").value=(el.fill||"#8366FF").slice(0,7);
  $("pFontSize").value=el.font_size||48;
  $("pW").value=Math.round(el.width); $("pH").value=Math.round(el.height);
  $("pRot").value=el.rotation||0; $("pOpacity").value=el.opacity;
  $("pAlign").value=el.align||"left";
  $("pLock").textContent=el.locked?"Desbloquear":"Bloquear";
  $("pHide").textContent=el.hidden?"Mostrar":"Ocultar";
}
function startDrag(ev, el){
  selectedId=el.id; render();
  if(el.locked) return;
  ev.preventDefault();
  const sx=ev.clientX, sy=ev.clientY, ox=el.x, oy=el.y;
  function move(e){ el.x=ox+(e.clientX-sx)/zoom; el.y=oy+(e.clientY-sy)/zoom; render(); }
  function up(){ removeEventListener("pointermove",move);
    removeEventListener("pointerup",up); pushHistory(); }
  addEventListener("pointermove",move); addEventListener("pointerup",up);
}
function mutate(fn){ const el=selected(); if(!el) return; fn(el); pushHistory(); render(); }
$("pText").oninput=e=>{ const el=selected(); if(el){el.text=e.target.value; render();} };
$("pText").onchange=()=>pushHistory();
$("pFill").oninput=e=>mutate(el=>{ el.fill=e.target.value.toUpperCase();
  if(el.type==="line") el.stroke=el.fill; });
$("pFontSize").onchange=e=>mutate(el=>el.font_size=+e.target.value||48);
$("pW").onchange=e=>mutate(el=>el.width=Math.max(1,+e.target.value||1));
$("pH").onchange=e=>mutate(el=>el.height=Math.max(1,+e.target.value||1));
$("pRot").onchange=e=>mutate(el=>el.rotation=+e.target.value||0);
$("pOpacity").oninput=e=>mutate(el=>el.opacity=+e.target.value);
$("pAlign").onchange=e=>mutate(el=>el.align=e.target.value);
$("pBold").onclick=()=>mutate(el=>el.font_weight=el.font_weight==="bold"?"normal":"bold");
$("pLock").onclick=()=>mutate(el=>el.locked=!el.locked);
$("pHide").onclick=()=>mutate(el=>el.hidden=!el.hidden);
$("pDel").onclick=()=>{ canvas.elements=canvas.elements.filter(e=>e.id!==selectedId);
  selectedId=null; pushHistory(); render(); };
$("pDup").onclick=()=>{ const el=selected(); if(!el) return;
  const copy=JSON.parse(JSON.stringify(el)); copy.id=uid();
  copy.x+=30; copy.y+=30; copy.name+=" cópia"; copy.locked=false;
  canvas.elements.push(copy); selectedId=copy.id; pushHistory(); render(); };
function moveLayer(dir){ const i=canvas.elements.findIndex(e=>e.id===selectedId);
  const j=i+dir; if(i<0||j<0||j>=canvas.elements.length) return;
  [canvas.elements[i],canvas.elements[j]]=[canvas.elements[j],canvas.elements[i]];
  pushHistory(); render(); }
$("pUp").onclick=()=>moveLayer(1); $("pDown").onclick=()=>moveLayer(-1);
$("zoomIn").onclick=()=>{ zoom=Math.min(3,zoom*1.2); render(); };
$("zoomOut").onclick=()=>{ zoom=Math.max(0.05,zoom/1.2); render(); };

document.querySelectorAll("[data-add]").forEach(btn=>{
  btn.onclick=()=>{
    const type=btn.dataset.add, w=canvas.width, h=canvas.height;
    const base={id:uid(),type,name:type,x:w*0.3,y:h*0.4,width:w*0.4,height:h*0.12,
      rotation:0,opacity:1,locked:false,hidden:false};
    if(type==="text") Object.assign(base,{text:"Novo texto",font_family:"Inter",
      font_size:Math.max(24,Math.floor(w/24)),font_weight:"bold",fill:"#F4F6FC",
      align:"center",line_height:1.15});
    else if(type==="line") Object.assign(base,{fill:"#32D5FF",stroke:"#32D5FF",
      stroke_width:6,corner_radius:0,height:h*0.02});
    else Object.assign(base,{fill:"#8366FF",stroke:null,stroke_width:0,
      corner_radius:type==="rect"?24:0,height:type==="circle"?w*0.4:h*0.2});
    canvas.elements.push(base); selectedId=base.id; pushHistory(); render();
  };
});
$("imgInput").onchange=e=>{
  const file=e.target.files[0]; if(!file) return;
  const reader=new FileReader();
  reader.onload=()=>{ const el={id:uid(),type:"image",name:file.name,
    x:canvas.width*0.2,y:canvas.height*0.2,width:canvas.width*0.6,
    height:canvas.height*0.4,rotation:0,opacity:1,locked:false,hidden:false,
    src:reader.result,corner_radius:0};
    canvas.elements.push(el); selectedId=el.id; pushHistory(); render(); };
  reader.readAsDataURL(file);
};
$("bgSolid").onclick=()=>{ canvas.background={color:$("bgColor").value.toUpperCase()};
  pushHistory(); render(); };
$("bgGradient").onclick=()=>{ canvas.background={color:$("bgColor").value.toUpperCase(),
  gradient:{from:$("bgColor").value.toUpperCase(),
            to:$("bgGrad").value.toUpperCase(),angle:135}};
  pushHistory(); render(); };
$("formatSel").onchange=e=>{
  const f=formats.find(x=>x.id===e.target.value); if(!f) return;
  const sx=f.width/canvas.width, sy=f.height/canvas.height;
  canvas.width=f.width; canvas.height=f.height;
  canvas.elements.forEach(el=>{ el.x*=sx; el.width*=sx; el.y*=sy; el.height*=sy;
    if(el.font_size) el.font_size*=Math.min(sx,sy); });
  fitZoom(); pushHistory(); render();
};
function fitZoom(){ const wrap=document.getElementById("stageWrap");
  const w=Math.max(280,(wrap?.clientWidth||innerWidth)-24);
  const h=Math.max(320,(wrap?.clientHeight||700)-24);
  zoom=Math.max(0.05,Math.min(0.9,w/canvas.width,h/canvas.height)); }
addEventListener("resize",()=>{ fitZoom(); render(); });

async function refreshLists(){
  const [designs,kits]=await Promise.all([api("/designs"),api("/brand-kits")]);
  $("openSel").innerHTML='<option value="">Abrir design…</option>'+
    designs.designs.map(d=>`<option value="${d.id}"></option>`).join("");
  [...$("openSel").options].slice(1).forEach((o,i)=>o.textContent=designs.designs[i].name);
  $("kitSel").innerHTML='<option value="">Nenhum kit</option>'+
    kits.brand_kits.map(k=>`<option value="${k.id}"></option>`).join("");
  [...$("kitSel").options].slice(1).forEach((o,i)=>o.textContent=kits.brand_kits[i].name);
}
$("openSel").onchange=async e=>{ if(!e.target.value) return;
  try{ const d=await api("/designs/"+e.target.value); loadDesign(d); }
  catch(err){ msg(err.message,"err"); } };
function loadDesign(d){
  designId=d.id; canvas=d.canvas; $("designName").value=d.name;
  $("formatSel").value=d.format; selectedId=null;
  history=[]; historyIdx=-1; pushHistory(); fitZoom(); render();
  msg("Design carregado: "+d.name,"ok");
}
$("saveBtn").onclick=async()=>{
  try{
    const body={name:$("designName").value||"Meu design",
      format:$("formatSel").value, canvas};
    const d = designId
      ? await api("/designs/"+designId,{method:"PUT",body:JSON.stringify(body)})
      : await api("/designs",{method:"POST",body:JSON.stringify(body)});
    designId=d.id; canvas=d.canvas; render(); await refreshLists();
    msg("Salvo. ID "+d.id,"ok");
  }catch(err){ msg(err.message,"err"); }
};
$("exportBtn").onclick=async()=>{
  if(!designId){ msg("Salve o design antes de exportar.","err"); return; }
  try{
    await $("saveBtn").onclick();
    const fmt=$("exportSel").value;
    const r=await fetch(`${API}/designs/${designId}/export?format=${fmt}`,
      {credentials:"same-origin"});
    if(!r.ok){ let d=""; try{d=(await r.json()).error.message;}catch(e){}
      throw new Error(d||("HTTP "+r.status)); }
    const blob=await r.blob(); const a=document.createElement("a");
    a.href=URL.createObjectURL(blob);
    a.download=($("designName").value||"design")+"."+fmt; a.click();
    URL.revokeObjectURL(a.href); msg("Exportado em "+fmt.toUpperCase()+".","ok");
  }catch(err){ msg(err.message,"err"); }
};
$("qualityBtn").onclick=async()=>{
  if(!designId){ msg("Salve o design para checar a qualidade.","err"); return; }
  try{ await $("saveBtn").onclick();
    const q=await api(`/designs/${designId}/quality`);
    msg(q.ok?"Qualidade: nenhum problema encontrado."
      :"Qualidade: "+q.issues.map(i=>i.message).join(" "),
      q.ok?"ok":"err");
  }catch(err){ msg(err.message,"err"); }
};
$("posterBtn").onclick=async()=>{
  const prompt=$("posterPrompt").value.trim();
  if(prompt.length<3){ msg("Descreva o cartaz primeiro.","err"); return; }
  msg("Gerando cartaz com a IA…");
  try{
    const d=await api("/generate-poster",{method:"POST",body:JSON.stringify({
      prompt, format:$("formatSel").value, direction:$("directionSel").value,
      brand_kit_id:$("kitSel").value?+$("kitSel").value:null})});
    loadDesign(d); await refreshLists();
    msg("Cartaz gerado e editável. Ajuste textos/cores e salve.","ok");
  }catch(err){ msg(err.message,"err"); }
};
$("kitCreateBtn").onclick=async()=>{
  try{
    const kit=await api("/brand-kits",{method:"POST",body:JSON.stringify({
      name:$("kitName").value, slogan:$("kitSlogan").value,
      colors:{primary:$("kitPrimary").value.toUpperCase(),
              accent:$("kitAccent").value.toUpperCase(),
              secondary:"#32D5FF",background:"#0E111B",text:"#F4F6FC"},
      fonts:{heading:"Space Grotesk",body:"Inter"}})});
    await refreshLists(); $("kitSel").value=kit.id;
    msg("Brand kit criado: "+kit.name,"ok");
  }catch(err){ msg(err.message,"err"); }
};
$("applyKitBtn").onclick=async()=>{
  if(!designId||!$("kitSel").value){
    msg("Salve o design e escolha um brand kit.","err"); return; }
  try{ await $("saveBtn").onclick();
    const d=await api(`/designs/${designId}/apply-brand-kit`,
      {method:"POST",body:JSON.stringify({brand_kit_id:+$("kitSel").value})});
    loadDesign(d); msg("Brand kit aplicado (cores, fontes e assinatura).","ok");
  }catch(err){ msg(err.message,"err"); }
};

(async function init(){
  try{
    const cat=await api("/formats"); formats=cat.formats;
    $("formatSel").innerHTML=formats.map(f=>
      `<option value="${f.id}">${f.name} ${f.width}×${f.height}</option>`).join("");
    $("directionSel").innerHTML=cat.directions.map(d=>
      `<option value="${d}">${d}</option>`).join("");
    await refreshLists();
    if(designId){ loadDesign(await api("/designs/"+designId)); }
    else{
      const d=await api("/designs",{method:"POST",body:JSON.stringify({
        name:"Meu design",format:"post_quadrado"})});
      loadDesign(d); await refreshLists();
    }
    if(!cat.png_available)
      msg("Aviso: PNG/JPG/WEBP indisponíveis neste servidor; SVG/PDF funcionam.","err");
  }catch(err){
    msg("Não foi possível carregar ("+err.message+"). Faça login no Pandora Astra e recarregue.","err");
  }
})();
