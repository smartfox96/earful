from __future__ import annotations

_DEFS = (
    "<defs>"
    '<pattern id="p-wait" width="5" height="5" patternUnits="userSpaceOnUse" '
    'patternTransform="rotate(45)"><line class="p-model" x1="0" y1="0" x2="0" y2="5"/></pattern>'
    '<pattern id="p-voice" width="5" height="5" patternUnits="userSpaceOnUse" '
    'patternTransform="rotate(45)"><line class="p-voice" x1="0" y1="0" x2="0" y2="5"/></pattern>'
    '<pattern id="p-paused" width="6" height="6" patternUnits="userSpaceOnUse" '
    'patternTransform="rotate(-45)"><line class="p-paused" x1="0" y1="0" x2="0" y2="6"/></pattern>'
    '<pattern id="p-cut" width="4" height="4" patternUnits="userSpaceOnUse" '
    'patternTransform="rotate(45)"><line class="p-cut" x1="0" y1="0" x2="0" y2="4"/></pattern>'
    "</defs>"
)

_CSS = """
:root{color-scheme:light dark;--bg:#f4f5f7;--panel:#fff;--ink:#14171c;--ink2:#4c535e;
--ink3:#69707b;--rule:#dcdfe5;--band:#eceef2;--user:#2a78d6;--model:#6250d6;--write:#1baf7a;
--audio:#eb6834;--tool:#56606c;--pass:#0b8a0b;--fail:#cf3636;--unob:#a86400;--on:#fff;
--hl:#d9a400;--hl-bg:#ffeb8a;--wash:.2}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--panel:#1a1c20;--ink:#eceef1;
--ink2:#b3b9c2;--ink3:#868d98;--rule:#30343b;--band:#22252a;--user:#3987e5;--model:#9085e9;
--write:#199e70;--audio:#d95926;--tool:#a0a8b3;--pass:#0ca30c;--fail:#e05757;--unob:#fab219;
--on:#101214;--hl:#ffd43a;--hl-bg:#5c4d00;--wash:.3}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 ui-sans-serif,system-ui,
-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
main{max-width:1500px;margin:0 auto;padding:28px 28px 60px}
code,pre,.num,.t,.ll,.seq,.facts dd,.cid{font-family:ui-monospace,"SF Mono",SFMono-Regular,
Menlo,Consolas,"Liberation Mono",monospace}
h1{font:600 30px/1.2 ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;
margin:2px 0 14px;letter-spacing:-.01em;overflow-wrap:anywhere}
h2{font-size:19px;margin:0 0 6px}
h3{font-size:15px;margin:0;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
p{margin:0 0 8px}
a{color:inherit;text-decoration-color:var(--ink3);text-underline-offset:2px}
a:hover{text-decoration-color:var(--ink)}
section,header.top{background:var(--panel);border:1px solid var(--rule);border-radius:6px;
padding:18px 20px;margin:0 0 14px}
.kind{color:var(--ink2);font-size:13px;margin:0}
.small{font-size:13px;color:var(--ink2)}
.none{color:var(--ink2)}
.result{display:flex;gap:12px;align-items:baseline;flex-wrap:wrap;margin:0 0 10px}
.result p{margin:0;max-width:78ch}
.result .badge{font-size:16px;font-weight:650;padding:3px 10px 3px 8px}
.badge{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--rule);
border-radius:4px;padding:0 7px 0 5px;font-size:12.5px;line-height:20px;white-space:nowrap;
background:var(--panel)}
.badge .sg{flex:none}
.b-fail{border-color:var(--fail)}
.b-pass{border-color:var(--pass)}
.b-unobservable{border-color:var(--unob);border-style:dashed}
.b-not_exercised{border-style:dotted;border-color:var(--ink3);color:var(--ink2)}
.b-invalid,.b-unchecked{border-color:var(--ink);border-style:double;border-width:3px}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px}
.chip{display:inline-flex;gap:6px;align-items:center;text-decoration:none;font-size:13px}
.chip b{font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace}
.facts{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:2px 28px;
margin:0 0 12px;font-size:13px}
.facts div{display:flex;gap:10px;border-top:1px solid var(--rule);padding:3px 0}
.facts dt{flex:none;width:86px;color:var(--ink2)}
.facts dd{margin:0;overflow-wrap:anywhere;font-size:12.5px}
.scope{font-size:13.5px;max-width:100ch;margin:0;color:var(--ink2)}
.scope b{color:var(--ink)}
.reading{font-size:13.5px;border-left:3px solid var(--unob);padding-left:10px}
.invalid{border:2px dashed var(--ink);background:repeating-linear-gradient(135deg,transparent
0 14px,color-mix(in srgb,var(--unob) 9%,transparent) 14px 28px),var(--panel)}
.invalid h2{display:flex;gap:10px;align-items:center}
.invalid ul{margin:6px 0 0;padding-left:20px;font:13px/1.5 ui-monospace,"SF Mono",Menlo,
Consolas,monospace;overflow-wrap:anywhere}
.sel{display:none;background:var(--hl-bg);border:1px solid var(--hl);border-radius:6px;
padding:8px 14px;margin:0 0 14px;min-height:60px;font-size:13.5px;
scroll-margin-top:0}
.sel p{margin:0 0 2px}
.sel:target .small{color:var(--ink)}
.sel code{font-size:12px;overflow-wrap:anywhere}
.sel:target{display:block;position:sticky;top:0;z-index:6}
.sel-none{display:block;background:var(--panel);border:1px dashed var(--rule);
color:var(--ink2)}
.sel:target~.sel-none{display:none}
.clear{margin-left:8px}
.seq{display:inline-block;min-width:20px;text-align:center;font-size:12px;padding:0 4px;
border:1px solid var(--ink3);border-radius:3px;text-decoration:none;background:var(--panel)}
.seq:hover{border-color:var(--ink)}
#timeline{padding-bottom:12px}
.tl-scroll{overflow-x:auto;border:1px solid var(--rule);border-radius:4px;margin:10px 0 12px;
background:var(--panel)}
.tl-scroll:focus-visible{outline:2px solid var(--user);outline-offset:2px}
.tl{display:flex;position:relative}
.tl-labels{position:sticky;left:0;z-index:3;flex:none;background:var(--panel);
border-right:1px solid var(--rule)}
.ll{position:absolute;left:0;right:0;height:20px;padding:0 8px 0 12px;font-size:10.5px;
line-height:20px;
color:var(--ink2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:flex;
align-items:center;gap:6px}
.ll.lt{font:650 12.5px/20px ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;
color:var(--ink);height:20px;background:var(--band)}
.ll a{text-decoration:none}
.ll .badge{font-size:10.5px;line-height:15px;padding:0 5px 0 3px;gap:4px;
font-family:ui-sans-serif,system-ui,sans-serif}
.tl-svg{display:block;flex:none}
.tl-svg text{font:10px ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,
"Liberation Mono",monospace;fill:var(--ink)}
.tl-svg .t2{fill:var(--ink2)}
.tl-svg .t3,.tl-svg .ax{fill:var(--ink3)}
.tl-svg .note{font-family:ui-sans-serif,system-ui,sans-serif;font-size:10.5px}
.tl-svg .ghost{fill:var(--ink3);text-decoration:line-through}
.tl-svg .wt{fill:var(--ink)}
.band{fill:var(--band)}
.grid{stroke:var(--rule);stroke-width:1}
.grid-minor{stroke:var(--rule);stroke-width:1;fill:none}
.m{text-decoration:none;cursor:pointer}
.hit{fill:transparent;stroke:transparent;stroke-width:1.5}
.m:hover .hit{fill:color-mix(in srgb,var(--hl) 22%,transparent)}
.m:focus-visible{outline:none}
.m:focus-visible .hit{stroke:var(--ink)}
.gl{stroke:var(--hl);stroke-width:1.5;visibility:hidden;fill:none}
.tl-svg{color:var(--ink2)}
.pole{stroke:currentColor;stroke-width:1.5}
.arrow,.gf{fill:currentColor}
.gs{fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.c-user{color:var(--user)}
.c-model{color:var(--model)}
.c-tool{color:var(--tool)}
.c-write{color:var(--write)}
.c-voice{color:var(--audio)}
.c-fail{color:var(--fail)}
.c-fw{color:var(--ink3)}
.speech{fill:var(--user)}
.window{stroke:var(--user);stroke-width:1.5;fill:none}
.wait-model{fill:url(#p-wait);stroke:var(--model);stroke-width:1}
.p-model{stroke:var(--model);stroke-width:1.6}
.gen{fill:var(--model)}
.tick-model{stroke:var(--model);stroke-width:2}
.bar-tool-open{fill:none;stroke:var(--tool);stroke-width:1.2;stroke-dasharray:3 2}
.bar-tool{fill:var(--tool);stroke-dasharray:none}
.bar-write-open{fill:none;stroke:var(--write);stroke-width:1.2;stroke-dasharray:3 2}
.bar-write{fill:var(--write);stroke-dasharray:none}
.wait-voice{fill:url(#p-voice);stroke:var(--audio);stroke-width:1}
.p-voice{stroke:var(--audio);stroke-width:1.6}
.tick-voice{stroke:var(--audio);stroke-width:2}
.line-voice{stroke:var(--audio);stroke-width:1.5}
.seg{fill:none;stroke:var(--audio);stroke-width:1}
.seg-cut{stroke-dasharray:4 3}
.seg-none{fill:none;stroke:var(--ink3);stroke-dasharray:3 2}
.seg-end{fill:var(--audio)}
.w{fill:var(--audio);fill-opacity:var(--wash)}
.w-late{fill:none;stroke:var(--ink3);stroke-dasharray:2 2}
.done{stroke:var(--audio);stroke-width:1.6}
.w-late-done{stroke:var(--ink3)}
.w-cut{fill:url(#p-cut);stroke:var(--fail);stroke-width:1}
.p-cut{stroke:var(--fail);stroke-width:1.6}
.paused{fill:url(#p-paused)}
.p-paused{stroke:var(--ink3);stroke-width:1.4}
.fw-tick{stroke:var(--ink3);stroke-width:1.5}
.hangup{stroke:var(--ink);stroke-width:2;stroke-dasharray:7 3}
.hangup-open{stroke:var(--ink3)}
.hangup-tab{fill:var(--ink)}
.tl-svg .hangup-t{fill:var(--panel)}
.st-pass{fill:var(--pass)}
.st-fail{fill:var(--fail)}
.st-on{fill:none;stroke:var(--on);stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.st-unob{fill:none;stroke:var(--unob);stroke-width:1.5;stroke-dasharray:2.6 1.6}
.st-unob-in{fill:none;stroke:var(--unob);stroke-width:1.5;stroke-linecap:round}
.st-none{fill:none;stroke:var(--ink3);stroke-width:1.4;stroke-dasharray:1.5 1.8}
path.st-none{stroke-dasharray:none}
.st-inv{fill:none;stroke:var(--ink);stroke-width:1.5;stroke-linejoin:round;stroke-linecap:round}
.legend{list-style:none;margin:0 0 8px;padding:0;display:grid;
grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:0 20px;font-size:12.5px;
color:var(--ink2)}
.legend li{display:flex;align-items:center;gap:8px;min-height:22px}
.lg{flex:none}
.contract{border-top:1px solid var(--rule);padding:12px 0 6px}
.cid{font-weight:700}
.statement{color:var(--ink2);font-size:13.5px;margin:2px 0 8px}
.verdict{border-left:3px solid var(--rule);padding:6px 0 4px 12px;margin:0 0 8px;
scroll-margin-top:90px}
.o-fail{border-left-color:var(--fail)}
.o-unobservable{border-left:3px dashed var(--unob)}
.o-pass{border-left-color:var(--pass)}
.verdict ul{margin:2px 0 6px;padding-left:20px;font-size:13.5px}
.flag{border:1px solid var(--ink3);border-radius:3px;padding:0 4px;font-size:12px}
.show{font-weight:600}
.note{font-size:13.5px;border-left:3px dotted var(--ink3);padding-left:12px}
.policy code{font-size:12px;overflow-wrap:anywhere}
details summary{cursor:pointer;color:var(--ink2);font-size:13px}
.plain-pass>summary{margin:0 0 6px}
pre{margin:6px 0;padding:8px 10px;background:var(--bg);border-radius:4px;font-size:12px;
white-space:pre-wrap;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;font-size:13px}
th{text-align:left;font-weight:600;color:var(--ink2);font-size:12px}
th,td{padding:4px 10px 4px 0;border-top:1px solid var(--rule);vertical-align:top}
.plain{margin:6px 0 12px;width:auto}
.plain td,.plain th{padding-right:22px}
.ev-scroll{overflow-x:auto}
.events td{padding:3px 10px;font-size:12.5px}
.events th{padding:3px 10px;position:sticky;top:0;background:var(--panel)}
.events code{font-size:12px;overflow-wrap:anywhere}
.events tr{scroll-margin-top:100px}
.events tr:target{background:var(--hl-bg);outline:1px solid var(--hl)}
.num{text-align:right;white-space:nowrap;font-size:12px}
.nw{white-space:nowrap}
.src{display:inline-block;width:8px;height:8px;margin-right:6px;background:var(--ink3)}
.src-world{background:var(--user);border-radius:50%}
.src-llm{background:var(--model);transform:rotate(45deg)}
.src-sink{background:var(--audio)}
.src-backend{background:var(--write);border-radius:50% 50% 0 0}
.src-framework{background:none;border:1.5px solid var(--ink3)}
.src-application{background:var(--tool)}
.src-harness{background:none;border:1.5px solid var(--ink3);border-radius:50%}
.ev-tools{display:none;gap:14px;align-items:center;flex-wrap:wrap;margin:8px 0;font-size:13px}
.js .ev-tools{display:flex}
.ev-tools input[type=search]{font:inherit;padding:3px 8px;border:1px solid var(--ink3);
border-radius:4px;background:var(--panel);color:var(--ink);width:220px}
.card{position:fixed;z-index:9;max-width:440px;background:var(--panel);color:var(--ink);
border:1px solid var(--ink3);border-radius:5px;padding:8px 10px;font-size:12px;
box-shadow:0 4px 18px rgba(0,0,0,.18);pointer-events:none}
.card b{display:block;font-size:12.5px}
.card code{display:block;margin-top:4px;max-height:150px;overflow:hidden;
overflow-wrap:anywhere;color:var(--ink2)}
footer{color:var(--ink2);padding:0 4px}
@media (max-width:700px){main{padding:12px}section,header.top{padding:14px}}
@media print{:root{--bg:#fff;--panel:#fff;--ink:#000;--ink2:#333;--ink3:#666;--rule:#bbb;
--band:#eee;--user:#2a78d6;--model:#6250d6;--write:#1baf7a;--audio:#eb6834;--tool:#56606c;
--pass:#0b8a0b;--fail:#cf3636;--unob:#a86400;--on:#fff;--hl:#d9a400;--hl-bg:#ffeb8a;--wash:.2}
@page{size:landscape;margin:12mm}
body{font-size:12px}main{max-width:none;padding:0}
section,header.top{border:0;padding:0 0 10px;break-inside:auto}
.sel,.ev-tools,.card{display:none!important}
.tl-scroll{overflow:visible;border:0}
.tl{zoom:var(--print-zoom,.5)}
.verdict,.contract,tr{break-inside:avoid}
details>summary{list-style:none}}
"""

_JS = """
(function(){
var d=document,sc=d.querySelector('.tl-scroll');
if(!sc)return;
d.documentElement.classList.add('js');
var labels=sc.querySelector('.tl-labels');
function reveal(){
 var el=d.getElementById(location.hash.slice(1));
 if(!el||!el.classList.contains('sel'))return;
 var k=el.getAttribute('data-k'),hits=k?sc.querySelectorAll('.hit.'+CSS.escape(k)):[];
 if(!hits.length)return;
 var b=hits[0].getBoundingClientRect();
 for(var i=1;i<hits.length;i++){var r=hits[i].getBoundingClientRect();if(r.left<b.left)b=r;}
 var s=sc.getBoundingClientRect(),left=s.left+labels.offsetWidth;
 if(b.left<left+10||b.right>s.right-10)sc.scrollLeft+=b.left-left-140;
}
window.addEventListener('hashchange',reveal);reveal();
sc.addEventListener('click',function(ev){
 var a=ev.target.closest&&ev.target.closest('a.m');
 if(!a||ev.metaKey||ev.ctrlKey||ev.shiftKey)return;
 ev.preventDefault();
 var x=window.scrollX,y=window.scrollY;
 location.hash=a.getAttribute('href');
 window.scrollTo(x,y);
});
var card=d.createElement('div');card.className='card';card.hidden=true;d.body.appendChild(card);
function show(a,ev){
 var row=d.getElementById('e'+a.getAttribute('data-i'));
 if(!row)return;
 var c=row.cells,h=d.createElement('b'),p=d.createElement('span'),j=d.createElement('code');
 h.textContent=c[3].textContent;
 p.textContent='seq '+c[0].textContent+', '+c[2].textContent+', at '+c[1].textContent;
 var pre=c[4].querySelector('pre');
 j.textContent=(pre||c[4]).textContent.slice(0,700);
 card.textContent='';card.appendChild(h);card.appendChild(p);card.appendChild(j);
 card.hidden=false;place(ev);
}
function place(ev){
 var w=card.offsetWidth,h=card.offsetHeight,x=ev.clientX+14,y=ev.clientY+16;
 if(x+w>innerWidth-8)x=Math.max(8,ev.clientX-w-14);
 if(y+h>innerHeight-8)y=Math.max(8,ev.clientY-h-16);
 card.style.left=x+'px';card.style.top=y+'px';
}
sc.addEventListener('mouseover',function(ev){
 var a=ev.target.closest&&ev.target.closest('a.m[data-i]');
 if(a)show(a,ev);else card.hidden=true;
});
sc.addEventListener('mousemove',function(ev){if(!card.hidden)place(ev);});
sc.addEventListener('mouseleave',function(){card.hidden=true;});
var tools=d.querySelector('.ev-tools'),rows=d.querySelectorAll('.events tbody tr');
if(tools&&rows.length){
 var seen=[],off=Object.create(null),q=d.createElement('input');
 q.type='search';q.placeholder='Filter events';q.setAttribute('aria-label','Filter events');
 tools.appendChild(q);
 function apply(){
  var t=q.value.toLowerCase();
  rows.forEach(function(r){
   r.hidden=!!off[r.getAttribute('data-src')]||(t&&r.textContent.toLowerCase().indexOf(t)<0);
  });
 }
 rows.forEach(function(r){var s=r.getAttribute('data-src');if(seen.indexOf(s)<0)seen.push(s);});
 seen.forEach(function(s){
  var l=d.createElement('label'),b=d.createElement('input');
  b.type='checkbox';b.checked=true;
  b.addEventListener('change',function(){off[s]=!b.checked;apply();});
  l.appendChild(b);l.appendChild(d.createTextNode(' '+s));tools.appendChild(l);
 });
 q.addEventListener('input',apply);
}
})();
"""
