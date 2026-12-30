// Один граф хранит положение блоков и связи. Карточки ссылаются на исходный справочник.
const {nodes:parts,edges:routes,width:mapW,height:mapH}=data.chart;
const board=$('board'), diagram=$('diagram');
const anchor={};
const info=ref=>{const [id,key]=ref.split('.');return flows[id].nodes[key]};
const refsFor=n=>[...new Set(n.refs.flatMap(ref=>info(ref).refs))];
for(const [id,n] of entries(parts))if(n.shape!=='link'){
 for(const ref of n.refs)anchor[ref]??=id
}
const shapes={
 end:[146,43,'M-103 -43H103A43 43 0 0 1 103 43H-103A43 43 0 0 1 -103 -43Z'],
 module:[158,47,'M-158 -47H158V47H-158Z M-144 -47V47 M144 -47V47'],
 process:[151,46,'M-151 -46H151V46H-151Z'],
 decision:[164,76,'M0 -76L164 0 0 76 -164 0Z'],
 io:[146,46,'M-130 -46H162L130 46H-162Z'],
 store:[148,60,'M-148 -39C-148 -67 148 -67 148 -39V39C148 67 -148 67 -148 39Z M-148 -39C-148 -12 148 -12 148 -39'],
 display:[157,47,'M-157 0L-126 -47H126Q188 0 126 47H-126Z'],
 document:[151,50,'M-151 -50H151V40C40 -2 -54 91 -151 46Z'],
 link:[31,31,'M-31 0A31 31 0 1 0 31 0A31 31 0 1 0 -31 0Z'],
 fork:[220,5,'M-220 -5H220V5H-220Z']
};
const symbols={end:'Начало / конец',io:'Ввод / вывод',process:'Действие',module:'Подпрограмма',decision:'Условие',store:'Данные',display:'Экран',document:'Документ'};
$('symbols').innerHTML=entries(symbols).map(([id,t])=>{
 const [x,y,d]=shapes[id];
 return '<span><svg width="29" height="19" viewBox="-175 -90 350 180" aria-hidden="true"><path transform="scale('+Math.min(1.43,170/x)+' '+Math.min(1.4,78/y)+')" d="'+d+'" stroke="currentColor" stroke-width="1.25" fill="'+(id==='end'?'#111':'white')+'" vector-effect="non-scaling-stroke"/></svg>'+t+'</span>'
}).join('');
const homeHash=k=>'#flow|map|'+k;
function endpoint(n,port){
 const [w,h]=shapes[n.shape],{x,y}=n;
 const offset=n.shape==='decision'?76/164*80:h;
 switch(port){
  case 't':return [x,y-h];
  case 'b':return [x,y+h];
  case 'h':return [x+80,y-offset];
  case 'j':return [x-70,y-h];
  case 'l':return [x-w,y];
  case 'r':return [x+w,y];
  default:throw Error(port)
 }
}
function lineMarkup([src,dst,label,ports,via,position,kind],i){
 if(kind==='jump')return '';
 const pts=[endpoint(parts[src],ports[0]),...via,endpoint(parts[dst],ports[1])];
 const [[x,y],[u,v]]=pts;
 const vertical=x===u;
 const [lx,ly,rot=0]=position||[vertical?x+14:(x+u)/2,vertical?(y+v)/2+6:y-11];
 const points=pts.map(p=>p.join(',')).join(' ');
 const align=vertical&&!position?'start':'middle';
 return '<g class="wire '+kind+(!vertical&&Math.abs(u-x)<120?' short':'')+'" data-edge="'+i+'"><polyline points="'+points+'" marker-end="url(#arrow)"/>'+
  (label?'<text text-anchor="'+align+'" transform="translate('+lx+' '+ly+') rotate('+rot+')">'+esc(label)+'</text>':'')+'</g>'
}
const paired={};
for(const [a,b,,,,,type] of routes)if(type==='jump'){paired[a]=b;paired[b]=a}
function nodeMarkup([id,n]){
 const title=n.shape==='link'?'Продолжение линии '+n.title:n.title;
 const y=n.shape==='link'?9:n.code?(n.shape==='store'?1:-4):7;
 return '<a class="part shape-'+n.shape+'" data-id="'+id+'" transform="translate('+n.x+' '+n.y+')" href="'+homeHash(paired[id]||id)+'" aria-label="'+esc(title)+'">'+
 '<path d="'+shapes[n.shape][2]+'"/>'+
 (n.shape==='fork'?'':'<text class="name" y="'+y+'">'+esc(n.title)+'</text>'+
 (n.code?'<text class="method" y="'+(y+26)+'">'+esc(n.code)+'</text>':''))+'</a>'
}
const svgHead='<defs><marker id="arrow" markerWidth="12" markerHeight="11" refX="11" refY="5.5" orient="auto" markerUnits="userSpaceOnUse"><path d="M0 0L11 5.5 0 11Z" fill="#111"/></marker></defs>';
diagram.setAttribute('viewBox','0 0 '+mapW+' '+mapH);
diagram.innerHTML=svgHead+routes.map(lineMarkup).join('')+entries(parts).map(nodeMarkup).join('');
function mark(id){
 for(const el of diagram.querySelectorAll('.active'))el.classList.remove('active');
 if(!id)return;
 const node=k=>diagram.querySelector('[data-id="'+k+'"]');
 node(id).classList.add('active');
 routes.forEach(([a,b],i)=>{
  if(id!==a&&id!==b)return;
  diagram.querySelector('[data-edge="'+i+'"]')?.classList.add('active');
 })
}
const titleFor=id=>parts[id].shape==='link'?'Продолжение '+parts[id].title:parts[id].title;
function connections(id,next){
 return routes.filter(r=>r[next?0:1]===id).map(r=>{
  const k=r[next?1:0],label=r[2]||'Переход';
  const dest=paired[k]?routes.find(edge=>edge[next?0:1]===paired[k]&&edge[6]!=='jump')[next?1:0]:k;
  const prefix=paired[k]?parts[k].title+' · ':'';
  return '<a class="jump" href="'+homeHash(dest)+'"><span>'+esc(label)+'</span>'+esc(prefix+titleFor(dest))+' ↗</a>'
 }).join('')
}
function showPart(id){
 const n=parts[id],r=$('reader');
 const into=connections(id,false),out=connections(id,true);
 const substeps=n.refs.map(ref=>{
  const [g,k]=ref.split('.');
  return '<a class="ref" href="'+hashNode(g,k)+'">'+esc(flows[g].title+' / '+info(ref).title)+' ↗</a>'
 }).join('');
 const details=[n.inp,n.desc,n.out];
 r.innerHTML='<div class="blockhead"><span class="idtag">'+esc(symbols[n.shape]||'События')+'</span><button class="compact" id="dismiss">Закрыть ×</button></div><h2 id="unitname">'+esc(n.title)+'</h2><code>'+esc(n.code)+'</code>'+
 details.map((v,i)=>'<h4>'+headers[i+1]+'</h4><p>'+esc(v)+'</p>').join('')+
 (out?'<h4>Куда дальше</h4>'+out:'')+
 '<h4>Функции и код</h4>'+refsFor(n).map(codeLink).join('')+
 '<h4>Подробности</h4>'+substeps+(into?'<h4>Откуда поступают данные</h4>'+into:'');
 $('dismiss').onclick=()=>r.close();
 r.showModal();r.scrollTop=0;$('dismiss').focus({preventScroll:true})
}
let zoom=1,scaleMode='start';
const fullScale=()=>Math.min(board.clientWidth/mapW,board.clientHeight/mapH);
function sizeSheet(factor){
 zoom=Math.min(2.4,Math.max(fullScale(),factor));
 diagram.style.width=mapW*zoom+'px';diagram.style.height=mapH*zoom+'px';
 $('scale').textContent=Math.round(zoom*100)+'%';
 $('smaller').disabled=zoom<=fullScale()+.0001;$('bigger').disabled=zoom>=2.4;
 $('width').setAttribute('aria-pressed',scaleMode==='width');
 $('fit').setAttribute('aria-pressed',scaleMode==='all')
}
function scaleFor(mode){
 const width=board.clientWidth/mapW;
 if(mode==='all')return fullScale();
 const minimum=board.clientWidth<700 ? Math.min(1,board.clientWidth/340) : .73;
 return mode==='start'?Math.max(width,minimum):width
}
function fit(mode='width'){
 if(!board.clientWidth)return;
 const y=mode==='width'&&scaleMode!=='all'?board.scrollTop/zoom:0;
 scaleMode=mode;
 sizeSheet(scaleFor(mode));
 board.scrollTo((board.clientWidth<700?parts.start.x:mapW/2)*zoom-board.clientWidth/2,y*zoom);
 mark()
}
function setZoom(value,x=board.clientWidth/2,y=board.clientHeight/2){
 const rect=diagram.getBoundingClientRect(),outer=board.getBoundingClientRect();
 const px=(outer.left+x-rect.left)/zoom,py=(outer.top+y-rect.top)/zoom;
 scaleMode='free';sizeSheet(value);
 board.scrollTo(px*zoom-x,py*zoom-y)
}
function center(id){
 const n=parts[id];
 const el=diagram.querySelector('[data-id="'+id+'"]');
 const r=el.getBoundingClientRect(),v=board.getBoundingClientRect();
 if(r.left<v.left-1||r.right>v.right+1||r.top<v.top-1||r.bottom>v.bottom+1){
  board.scrollTo(n.x*zoom-board.clientWidth/2,n.y*zoom-board.clientHeight/2)
 }
 mark(id)
}
function showMap(g,k){
 if(!diagram.style.width&&g!=='all')fit('start');
 if(g==='map'&&Object.hasOwn(parts,k)){
  if(paired[k]){
   center(k);
   return
  }
  center(k);showPart(k);return
 }
 if(Object.hasOwn(flows,g)){
  const found=Object.hasOwn(flows[g].nodes,k);
  const ref=g+'.'+(found?k:Object.keys(flows[g].nodes)[0]);
  center(anchor[ref]);
  if(found){current=g;detail(k)}
  return
 }
 if(g==='all')fit('all');
 else if(scaleMode==='all')fit('start');
 else mark()
}
function jump(hash){
 if(location.hash===hash)route();else location.hash=hash
}
$('scale').onclick=()=>setZoom(1);
$('width').onclick=()=>fit('width');$('fit').onclick=()=>fit('all');
$('smaller').onclick=()=>setZoom(zoom/1.3);$('bigger').onclick=()=>setZoom(zoom*1.3);
$('full').onclick=async()=>{if(document.fullscreenElement)await document.exitFullscreen();else await $('wide').requestFullscreen()};
if(!document.fullscreenEnabled)$('full').hidden=true;
document.onfullscreenchange=()=>{$('full').textContent=document.fullscreenElement?'Свернуть':'На весь экран'};
new ResizeObserver(()=>{
 if(!board.clientWidth)return;
 const y=board.scrollTop/zoom;
 if(scaleMode==='free'){sizeSheet(zoom);return}
 const oldZoom=zoom;
 sizeSheet(scaleFor(scaleMode));
 if(oldZoom!==zoom){
  board.scrollTop=y*zoom;
  board.scrollLeft=(board.clientWidth<700?parts.start.x:mapW/2)*zoom-board.clientWidth/2
 }
}).observe(board);
board.addEventListener('wheel',e=>{
 if(!e.ctrlKey&&!e.metaKey)return;
 e.preventDefault();const p=board.getBoundingClientRect();
 setZoom(zoom*Math.exp(-Math.max(-120,Math.min(120,e.deltaY))*.008),e.clientX-p.left,e.clientY-p.top)
},{passive:false});
let drag=null,moved=false;
board.onpointerdown=e=>{
 if(e.button!==0)return;
 moved=false;
 if(e.pointerType==='mouse')drag=[e.clientX,e.clientY,board.scrollLeft,board.scrollTop]
};
board.onpointermove=e=>{
 if(!drag||!e.buttons)return;
 const dx=e.clientX-drag[0],dy=e.clientY-drag[1];
 if(!moved&&Math.hypot(dx,dy)<5)return;
 moved=true;board.setPointerCapture(e.pointerId);
 board.scrollTo(drag[2]-dx,drag[3]-dy)
};
window.addEventListener('pointerup',()=>drag=null);
board.ondragstart=e=>e.preventDefault();
board.onclick=e=>{
 if(moved&&e.detail){e.preventDefault();return}
 const a=e.target.closest('a');
 if(a&&!e.ctrlKey&&!e.metaKey){e.preventDefault();jump(a.getAttribute('href'))}
};
board.onkeydown=e=>{
 if(e.key==='+'||e.key==='=')setZoom(zoom*1.3);else if(e.key==='-')setZoom(zoom/1.3);
 else if(e.key==='0')fit('all');else return;
 e.preventDefault()
};
const lookup=$('findBlock'),matches=$('matches');
function searchMap(){
 const q=plain(lookup.value.trim().toLowerCase());
 const items=entries(parts).filter(([,n])=>!['link','fork'].includes(n.shape)&&plain([n.title,n.code,...refsFor(n)].join(' ').toLowerCase()).includes(q)).map(([id,n])=>[homeHash(id),n.title+' · '+n.code]);
 if(q)for(const [id,g] of entries(flows))for(const [key,n] of entries(g.nodes)){
  const content=[n.title,n.sub,...n.refs].join(' ');
  if(plain(content.toLowerCase()).includes(q))items.push([hashNode(id,key),n.title+' / '+g.title])
 }
 matches.innerHTML=items.map(([dest,label])=>'<a href="'+dest+'">'+esc(label)+'</a>').join('')||'<p>Совпадений нет</p>';
 matches.hidden=false
}
lookup.oninput=lookup.onfocus=searchMap;
matches.onclick=e=>{if(e.target.closest('a')){matches.hidden=true;lookup.value='';e.preventDefault();jump(e.target.closest('a').getAttribute('href'))}};
lookup.onkeydown=e=>{if(e.key==='Escape'){matches.hidden=true;lookup.blur()}else if(e.key==='Enter'||e.key==='ArrowDown'){const a=matches.querySelector('a');if(a){e.preventDefault();if(e.key==='Enter')a.click();else a.focus()}}};
document.addEventListener('pointerdown',e=>{if(!e.target.closest('#legend'))matches.hidden=true});
document.addEventListener('focusin',e=>{if(!e.target.closest('#legend'))matches.hidden=true});
