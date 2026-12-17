"use strict";
let previousHealth=null,zoom=false,journal=[],journalReady=false,notifications=null,report=null,horizon=180,socket=null,retry=1000,connected=false,lastMessage=0;
const el=id=>document.getElementById(id);
function node(tag,text){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n}
function state(label,online){el("connection").textContent=label;el("connection").classList.toggle("online",online)}
function metrics(target,values,labels){const root=el(target);root.replaceChildren();if(!values){root.textContent="No eligible outcomes";return}const t=node("table"),head=node("tr");for(const s of ["Model","Accuracy","Brier","Log loss"])head.append(node("th",s));t.append(head);for(const [k,v] of Object.entries(values)){const tr=node("tr");for(const s of [labels[k]||k,(v.accuracy*100).toFixed(2)+"%",v.brier.toFixed(6),v.log_loss.toFixed(6)])tr.append(node("td",s));t.append(tr)}root.append(t)}
function freshness(){if(!report)return;const age=(Date.now()-Date.parse(report.generated_at))/1000;el("notice").textContent=!connected?"Disconnected — showing last received report":age>420?"Report stale — last update more than 7 minutes ago":"Research only · no live trading authorization";}
function draw(){if(!report)return;const pairs=report.pairs;const sum=k=>pairs.reduce((n,p)=>n+(p.counts[k]||0),0);el("forecasts").textContent=2*sum("paired_windows");el("resolved").textContent=sum("binary_outcomes");el("pending").textContent=sum("pending");el("nonoverlap").textContent=pairs.reduce((n,p)=>n+(p.evaluation?.paired?.n||0),0);const p=pairs.find(x=>x.horizon===horizon);if(!p)return;const names=p.artifacts.map(id=>["1c3fe4c012bc","1fb71e919d0e"].some(prefix=>id.startsWith(prefix))?"Reduced model":["7404071b9f0a","d0536be2c965"].some(prefix=>id.startsWith(prefix))?"Full model":id.slice(0,12));const labels={first:names[0],second:names[1],champion:names[0],challenger:names[1],neutral:"Neutral (0.5)"};const chart=el("chart");chart.replaceChildren();for(const [k,v] of Object.entries(p.descriptive_metrics||{})){const row=node("div");row.className="barrow";const label=node("div");label.className="barlabel";label.append(node("span",labels[k]),node("strong",(v.accuracy*100).toFixed(2)+"%"));const bar=node("progress");bar.max=1;bar.value=v.accuracy;bar.setAttribute("aria-label",labels[k]+" accuracy");row.append(label,bar);chart.append(row)}if(!chart.children.length)chart.textContent="No eligible outcomes";metrics("metrics",p.descriptive_metrics,labels);metrics("independent",p.evaluation?.paired?.metrics,labels);const coverage=el("coverage");coverage.replaceChildren();const blocks=p.evaluation?.observed_blocks||0;coverage.append(node("p",blocks+" / 20 occupied UTC-day blocks · "+(p.evaluation?.status||"No eligible outcomes")));const bar=node("progress");bar.max=20;bar.value=Math.min(blocks,20);coverage.append(bar);el("details").textContent=JSON.stringify({artifacts:p.artifacts,counts:p.counts,intervals:p.evaluation?.intervals},null,2);el("generated").textContent=report.generated_at;el("export-json").disabled=false;freshness()}
for(const [id,h] of [["three",180],["five",300]])el(id).onclick=()=>{horizon=h;el("three").setAttribute("aria-pressed",String(h===180));el("five").setAttribute("aria-pressed",String(h===300));draw();drawJournal()};
function connect(){state("Connecting…",false);socket=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/ws");socket.onopen=()=>{connected=true;lastMessage=Date.now();retry=1000;state("Socket connected",true);freshness()};socket.onmessage=e=>{lastMessage=Date.now();try{const m=JSON.parse(e.data);if(m.type==="report"){report=m.data;draw()}else if(m.type==="journal"){journal=m.data;journalReady=true;drawJournal();drawMarket()}else if(m.type==="journal_unavailable"){journalReady=false;drawJournal();drawMarket()}else if(m.type==="notifications"){notifications=m.data;drawNotifications()}else if(m.type==="notifications_unavailable"){notifications=null;el("notification-state").textContent="Adaptive and evidence sources unavailable";el("adaptive-state").textContent="Adaptive gate state unavailable or stale";for(const id of ["outcome-counts","resolved-win-rate","modeled-return","session-pending","notification-queued","notification-quarantined","notification-subscribers"])el(id).textContent="Unavailable"}else if(m.type==="health"){drawHealth(m.data)}else if(m.type==="health_unavailable"){el("health-state").textContent="Unavailable";previousHealth=null}else if(m.type==="unavailable"){el("notice").textContent="Server report temporarily unavailable"}}catch{el("notice").textContent="Invalid report received"}};socket.onclose=async()=>{connected=false;previousHealth=null;el("health-state").textContent="Disconnected — last received metrics";journalReady=false;drawJournal();state("Reconnecting…",false);freshness();try{const s=await fetch("/session",{cache:"no-store"}).then(r=>r.json());if(!s.authenticated){location.replace("/login");return}}catch{}setTimeout(connect,retry);retry=Math.min(retry*2,30000)};socket.onerror=()=>socket.close()}
function modelName(id){return ["1c3fe4c012bc","1fb71e919d0e"].some(x=>id.startsWith(x))?"Reduced model":["7404071b9f0a","d0536be2c965"].some(x=>id.startsWith(x))?"Full model":id.slice(0,12)}
function drawJournal(){const rows=journal.filter(r=>r.horizon===horizon);el("export-csv").disabled=!rows.length;el("journal-state").textContent=journalReady?"Latest database records":"Unavailable / last received records";const chart=el("timeline");chart.replaceChildren();const table=el("journal-table"),scroll=table.scrollTop;table.replaceChildren();if(!rows.length){chart.textContent="No recorded forecasts";return}const ns="http://www.w3.org/2000/svg";const svg=(tag,attrs)=>{const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);return n};const plot=svg("svg",{viewBox:"0 0 800 250",role:"img","aria-label":"Recorded probability of price increase over UTC time"});const min=Math.min(...rows.map(r=>r.decision)),max=Math.max(...rows.map(r=>r.decision));const x=t=>55+725*(t-min)/Math.max(1,max-min),low=zoom?Math.max(0,Math.floor(Math.min(.5,...rows.map(r=>r.probability))*20)/20-.05):0,high=zoom?Math.min(1,Math.ceil(Math.max(.5,...rows.map(r=>r.probability))*20)/20+.05):1,y=p=>215-190*(p-low)/(high-low);for(const p of [...new Set([low,low+(high-low)/4,.5,low+3*(high-low)/4,high])].sort((a,b)=>a-b)){plot.append(svg("line",{x1:55,x2:780,y1:y(p),y2:y(p),stroke:"#34465c","stroke-dasharray":p===.5?"5 4":"2 5"}));const label=svg("text",{x:5,y:y(p)+4,fill:"#94a6bf","font-size":12});label.textContent=(p*100).toFixed(1).replace(/\.0$/,"")+"%";plot.append(label)}for(const id of [...new Set(rows.map(r=>r.artifact))]){const points=rows.filter(r=>r.artifact===id).sort((a,b)=>a.decision-b.decision);const color=modelName(id)==="Reduced model"?"#38c7e8":"#a78bfa";for(const r of points){const dot=svg("circle",{cx:x(r.decision),cy:y(r.probability),r:modelName(id)==="Reduced model"?4:2.3,fill:color});const tip=svg("title",{});tip.textContent=new Date(r.decision*1000).toISOString()+" "+(r.probability*100).toFixed(2)+"%";dot.append(tip);plot.append(dot)}}for(const [t,pos,anchor] of [[min,55,"start"],[max,780,"end"]]){const label=svg("text",{x:pos,y:242,fill:"#94a6bf","font-size":12,"text-anchor":anchor});label.textContent=new Date(t*1000).toISOString().slice(11,19)+" UTC";plot.append(label)}chart.append(plot);const t=node("table"),head=node("tr");for(const s of ["UTC decision","Asset","Model","P(up)","Entry","Outcome"])head.append(node("th",s));t.append(head);for(const r of rows){const tr=node("tr");const status=r.status==="resolved"?(r.label===1?"Up":r.label===0?"Down":"Tie"):r.status;for(const s of [new Date(r.decision*1000).toISOString().slice(11,19),String(r.asset),modelName(r.artifact),(r.probability*100).toFixed(2)+"%",r.entry.toFixed(5),status])tr.append(node("td",s));t.append(tr)}table.append(t);table.scrollTop=scroll}
el("zoom").onclick=()=>{zoom=!zoom;el("zoom").setAttribute("aria-pressed",String(zoom));drawJournal()};
setInterval(()=>{if(connected&&Date.now()-lastMessage>20000)socket.close();freshness()},5000);connect();

function drawHealth(h){
 const pct=(a,b)=>b>0?(100*a/b).toFixed(1)+"%":"—";
 const delta=previousHealth?h.cpu_total-previousHealth.cpu_total:0;
 const idle=previousHealth?h.cpu_idle-previousHealth.cpu_idle:0;
 el("cpu").textContent=delta>0&&idle>=0&&idle<=delta?pct(delta-idle,delta):"—";
 el("ram").textContent=pct(h.memory_total-h.memory_available,h.memory_total);
 el("disk").textContent=pct(h.disk_used,h.disk_total);
 el("uptime").textContent=Math.floor(h.uptime_seconds/86400)+"d "+Math.floor(h.uptime_seconds%86400/3600)+"h";
 el("health-state").textContent="Observed "+new Date(h.timestamp*1000).toLocaleTimeString();
 const root=el("services");root.replaceChildren();
 for(const [name,status] of Object.entries(h.services)){const row=node("div");row.className="service-row";const label=node("span",name),value=node("strong",status);value.className=status==="active"?"service-active":"service-other";row.append(label,value);root.append(row)}
 previousHealth=h;
}
function drawMarket(){
 const map=new Map();
 for(const r of journal){if(Number.isFinite(r.entry)&&Number.isFinite(r.decision))map.set(r.epoch+":"+r.asset+":"+r.decision,r)}
 const rows=[...map.values()].sort((a,b)=>a.decision-b.decision);
 const root=el("price-chart");root.replaceChildren();
 el("market-state").textContent=journalReady?"Recorded entry prices":"Unavailable / last received records";
 if(!rows.length){root.textContent="No recorded prices";el("market-price").textContent="—";return}
 const latest=rows[rows.length-1];el("market-price").textContent=latest.entry.toFixed(5)+" · Asset "+latest.asset;
 const ns="http://www.w3.org/2000/svg";
 const svg=(tag,attrs)=>{const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);return n};
 const plot=svg("svg",{viewBox:"0 0 800 250",role:"img","aria-label":"Observed forecast entry prices over time"});
 const t0=rows[0].decision,t1=latest.decision,lo=Math.min(...rows.map(r=>r.entry)),hi=Math.max(...rows.map(r=>r.entry)),pad=Math.max((hi-lo)*.08,.00005),min=lo-pad,max=hi+pad;
 const x=t=>75+700*(t-t0)/Math.max(1,t1-t0),y=p=>215-190*(p-min)/(max-min);
 for(let i=0;i<5;i++){const p=min+(max-min)*i/4;plot.append(svg("line",{x1:75,x2:775,y1:y(p),y2:y(p),stroke:"#34465c","stroke-dasharray":"3 5"}));const label=svg("text",{x:4,y:y(p)+4,fill:"#94a6bf","font-size":12});label.textContent=p.toFixed(5);plot.append(label)}
 let prev=null;
 for(const r of rows){if(prev&&r.epoch===prev.epoch&&r.asset===prev.asset&&r.decision-prev.decision<=65)plot.append(svg("line",{x1:x(prev.decision),y1:y(prev.entry),x2:x(r.decision),y2:y(r.entry),stroke:"#38c7e8","stroke-width":2}));const dot=svg("circle",{cx:x(r.decision),cy:y(r.entry),r:2.5,fill:"#38c7e8"});const tip=svg("title",{});tip.textContent=new Date(r.decision*1000).toISOString()+" · "+r.entry.toFixed(5)+" · asset "+r.asset;dot.append(tip);plot.append(dot);prev=r}
 for(const [t,pos,anchor] of [[t0,75,"start"],[t1,775,"end"]]){const label=svg("text",{x:pos,y:242,fill:"#94a6bf","font-size":12,"text-anchor":anchor});label.textContent=new Date(t*1000).toISOString().slice(11,19)+" UTC";plot.append(label)}
 root.append(plot);
}

function applyTheme(light){
 document.documentElement.classList.toggle("light",light);
 el("theme").checked=!light;
 try{localStorage.setItem("eo-theme",light?"light":"dark")}catch{}
}
try{applyTheme(localStorage.getItem("eo-theme")==="light")}catch{applyTheme(false)}
el("theme").addEventListener("change",event=>applyTheme(!event.target.checked));
function downloadText(name,body,type){
 const url=URL.createObjectURL(new Blob([body],{type}));
 const a=node("a");a.href=url;a.download=name;document.body.append(a);a.click();a.remove();
 setTimeout(()=>URL.revokeObjectURL(url),1000);
 el("export-status").textContent="Export requested: "+name;
}
el("export-json").onclick=()=>{if(report)downloadText("eo-research-report.json",JSON.stringify(report,null,2),"application/json")};
function csvCell(value){
 let s=String(value??"");
 if(typeof value==="string"&&/^[\s]*[=+@-]/.test(s))s="'"+s;
 return '"'+s.replace(/"/g,'""')+'"';
}
el("export-csv").onclick=()=>{
 const fields=["epoch","asset","decision","horizon","artifact","probability","entry","recorded","status","label","exit","observed"];
 const rows=journal.filter(r=>r.horizon===horizon);
 if(rows.length)downloadText("eo-shadow-"+horizon+"s-recent.csv",[fields.join(","),...rows.map(r=>fields.map(k=>csvCell(r[k])).join(","))].join("\r\n"),"text/csv;charset=utf-8");
};

fetch("/session",{cache:"no-store"}).then(r=>r.json()).then(s=>{el("logout").hidden=!s.required;if(!s.authenticated)location.replace("/login")}).catch(()=>{});

function drawNotifications(){
 if(!notifications)return;
 const h=notifications.health,o=notifications.outcomes,a=h.adaptive_status,e=h.evidence_status,g=notifications.adaptive_gate||{};
 el("notification-state").textContent="Adaptive: "+a+" · Evidence: "+e;
 el("adaptive-state").textContent=a==="available"?"Adaptive shadow gate "+(g.state||"unknown")+" · session "+(g.session||"—")+" · notifications remain shadow only":"Adaptive gate state "+a+" · session data is unavailable or stale";
 el("outcome-counts").textContent=`${o.WIN} / ${o.LOSS} / ${o.TIE} / ${o.VOID}`;
 el("resolved-win-rate").textContent=o.resolved_win_rate===null?"n/a":(o.resolved_win_rate*100).toFixed(1)+"%";
 el("modeled-return").textContent=Number(o.modeled_paper_return_units).toFixed(2)+" units · modeled, not actual profit";
 el("session-pending").textContent=h.pending_settlements;el("notification-queued").textContent=h.pending_notifications;el("notification-quarantined").textContent=h.uncertain;el("notification-subscribers").textContent=h.subscribers;
 function table(id,headers,rows){const root=el(id),t=node("table"),head=node("tr");for(const x of headers)head.append(node("th",x));t.append(head);for(const values of rows){const tr=node("tr");for(const x of values)tr.append(node("td",String(x??"—")));t.append(tr)}root.replaceChildren(t)}
 table("session-table",["Session","Status","Signals","Pending","Opened","Summary"],notifications.sessions.map(s=>[s.id,s.final_at?"FINAL":s.closed?"CLOSED":a==="available"&&g.session===s.id?"OPEN":a==="available"?"INACTIVE":"STALE / UNKNOWN",s.signals,s.pending,new Date(s.opened*1000).toISOString(),s.preliminary_at?"Preliminary "+new Date(s.preliminary_at*1000).toISOString():"Awaiting closure"]));
 table("signal-table",["Signal ID","Forecast","Session","Direction","Entry","Payout","Outcome","Delivery"],notifications.signals.map(s=>[s.id,s.forecast_id,s.session_id,s.direction,Number(s.entry).toFixed(5),Number(s.payout).toFixed(2),s.outcome||"PENDING",s.delivery_state]));
 const summaries=el("session-summaries");summaries.replaceChildren();for(const s of notifications.summaries){const p=node("p",s.body);p.className="session-summary";summaries.append(p)}
}
