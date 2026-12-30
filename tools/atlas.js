// Одно пространство координат для экрана, печати и ссылок из справочника.
const zones=[
 ['tasks',0,0,'Оператор и задачи','ui'],
 ['video',1,0,'Видеопоток','input'],
 ['manager',2,0,'Обработка кадра','cv'],
 ['vision',3,1,'Компьютерное зрение','screen'],
 ['target',2,1,'Проверка цели','share'],
 ['session',0,1,'Подключение PiBot','session'],
 ['cycle',1,1,'Автоперенос','action'],
 ['grid',2,2,'Сетка выкладки','result'],
 ['motion',1,2,'Привод и вакуум','drive'],
 ['stop',0,2,'Остановка и сбои'],
 ['calibration',3,2,'Калибровка'],
 ['cli',3,0,'Консоль и датасет']
];
const zoneWidth=1256,zoneHeight=748,sx=1512,sy=908,margin=40;
let mapW,mapH,portrait;
const narrowOrder=['tasks','video','cli','manager','calibration','vision','session','target','stop','cycle','motion','grid'];
function placeZones(narrow){
 portrait=narrow;
 mapW=narrow?sx+zoneWidth+340:3*sx+zoneWidth+2*margin;
 mapH=(narrow?5:2)*sy+zoneHeight+2*margin;
 for(const [id,col,row] of zones){
  const pos=narrowOrder.indexOf(id);
  layout[id].x=narrow?170+pos%2*sx:margin+col*sx;
  layout[id].y=margin+(narrow?Math.floor(pos/2):row)*sy
 }
}
const layout=Object.fromEntries(zones.map(([id,col,row,title,root],i)=>
 [id,{id,x:margin+col*sx,y:margin+row*sy,title,root,index:num(i)}]));
// Связи на границах процессов. Каждая ведет к конкретному получателю.
const transfers=[
 ['tasks.ui','video.start','Старт','right'],
 ['video.mods','manager.more','Кадр','right'],
 ['cli.read','manager.more','Прогон','left'],
 ['manager.iso','vision.frame','Кадр и контекст','bend'],
 ['tasks.ui','session.mode','Подключение','down'],
 ['video.publish','cycle.see','Последний снимок','down'],
 ['session.ready','cycle.go','Допуск','right'],
 ['vision.nearest','target.live','Цель','left'],
 ['target.ok','cycle.pick','Подвод','left'],
 ['cycle.see','target.begin','Запрос','right'],
 ['cycle.pick','motion.axes','Команды','down'],
 ['cycle.place','grid.goto','Запрос ячейки','bend'],
 ['grid.goto','motion.axes','X и Z','left'],
 ['motion.stop','stop.stop','Ошибка','left'],
 ['session.idle','stop.disconnect','Отказ при подключении','down'],
 ['calibration.out','vision.nearest','Координаты по tid','up']
];
const board=$('board'),diagram=$('diagram');
const address=path=>hashNode(...path.split('.'));
const getNode=path=>{const [id,k]=path.split('.');return flows[id].nodes[k]};
function handoffLinks(id,k,out){
 const port=id+'.'+k;
 return transfers.filter(t=>t[out?0:1]===port).map(t=>{
  const dest=t[out?1:0];
  return '<a class="jump" href="'+address(dest)+'"><span>'+esc(t[2])+'</span>'+esc(layout[dest.split('.')[0]].title+' / '+getNode(dest).title)+' ↗</a>'
 }).join('')
}
function bridge([from,to,label,dir]){
 const a=layout[from.split('.')[0]],b=layout[to.split('.')[0]];
 if(portrait){
  if(Math.abs(a.y-b.y)>sy)dir=a.x<mapW/2?'bypassL':'bypassR';
  else if(a.y===b.y)dir=a.x<b.x?'right':'left';
  else if(a.x===b.x)dir=a.y<b.y?'down':'up';
  else dir='bend'
 }
 const horizontal=dir==='right'||dir==='left';
 let pts,tx,ty;
 if(dir.startsWith('bypass')){
  const left=dir==='bypassL',x=left?a.x:a.x+zoneWidth,u=left?50:mapW-50;
  const y=a.y+352,v=b.y+352;
  pts=[[x,y],[u,y],[u,v],[x,v]];
  tx=u-24;ty=(y+v)/2
 }else if(horizontal){
  const dy=from==='cycle.see'?516:from==='target.ok'?302:384;
  const y=a.y+dy;
  pts=dir==='right'?[[a.x+zoneWidth,y],[b.x-4,y]]:[[a.x,y],[b.x+zoneWidth+4,y]];
  tx=(pts[0][0]+pts[1][0])/2;ty=y-28
 }else if(dir==='bend'){
  const x=a.x+(a.x<b.x?zoneWidth-238:238),u=b.x+(a.x<b.x?244:zoneWidth-244),y=a.y+zoneHeight;
  pts=[[x,y],[x,y+78],[u,y+78],[u,b.y-4]];
  tx=(x+u)/2;ty=y+53
 }else{
  const x=a.x+zoneWidth/2;
  pts=dir==='down'?[[x,a.y+zoneHeight],[x,b.y-4]]:[[x,a.y],[x,b.y+zoneHeight+4]];
  tx=x+32;ty=(pts[0][1]+pts[1][1])/2+10
 }
 const labelAnchor=horizontal||dir==='bend'||dir.startsWith('bypass')?'middle':'start';
 const rotate=dir.startsWith('bypass')?' rotate(-90 '+tx+' '+ty+')':'';
 if(portrait&&from==='session.idle')label='Сбой связи';

 if(portrait&&from==='cycle.see'){
  pts=pts.map(([x,y])=>[x-310,y]);tx-=310
 }
 return '<a class="bridge" href="'+address(to)+'" data-source="'+from+'" data-dest="'+to+'"><title>'+esc(getNode(from).title+' → '+getNode(to).title)+'</title>'+
 '<polyline points="'+pts.map(p=>p.join(',')).join(' ')+'" stroke="#111" stroke-width="10" marker-end="url(#arrow)" fill="none"/>'+
 '<text transform="'+rotate+'" x="'+tx+'" y="'+ty+'" text-anchor="'+labelAnchor+'">'+esc(label)+'</text></a>'
}
const compactTitles={
 'tasks.task':'Поток','tasks.frame':'Чтение','tasks.display':'Экран','tasks.ui':'Интерфейс','tasks.shared':'Снимок','tasks.stop':'Стоп','tasks.op':'Команда','tasks.cycle':'Motion','tasks.done':'Статус',
 'video.start':'Старт','video.read':'Чтение','video.valid':'Кадр?','video.end':'Выход','video.ctx':'Контекст','video.mods':'Модули','video.publish':'Снимок','video.ok':'JPEG?','video.pause':'Пауза?','video.show':'Экран','video.sleep':'Ожидание',
 'manager.init':'Реестр','manager.more':'Еще?','manager.done':'Выход','manager.skip':'Пауза?','manager.iso':'В пул?','manager.direct':'Вызов','manager.worker':'Задача','manager.wait':'Ожидание','manager.success':'Итог','manager.next':'Далее',
 'vision.frame':'Кадр','vision.macro':'Макро?','vision.std':'Контуры','vision.large':'Макро','vision.track':'Треки','vision.pin':'ПИН','vision.grid':'Проекция','vision.nearest':'Выбор','vision.label':'Вектор','vision.out':'Выход',
 'target.begin':'Запрос','target.live':'Поток?','target.time':'Свежая?','target.valid':'Годна?','target.ok':'Подвод','target.no':'Нет цели','target.again':'Повтор?','target.fail':'Отказ',
 'cycle.go':'Старт','cycle.home':'Возврат','cycle.see':'Цель?','cycle.limit':'Срок?','cycle.abort':'Выход','cycle.pick':'Захват','cycle.place':'Выкладка','cycle.advance':'Далее','cycle.full':'Полна?','cycle.finish':'Готово','cycle.event':'Сбой',
 'session.mode':'Режим?','session.allow':'Допуск?','session.deny':'Отказ','session.create':'PiBot','session.open':'Связь','session.idle':'Idle?','session.arm':'Сим.?','session.confirm':'Сверка','session.ready':'Готово',
 'motion.request':'Команда','motion.axes':'Расчет','motion.limits':'Ход?','motion.error':'Отказ','motion.pump':'Вакуум','motion.move':'Ход','motion.success':'Ответ','motion.stop':'Стоп',
 'grid.ui':'Команда','grid.reset':'Сброс','grid.next':'Далее','grid.room':'Место?','grid.end':'Конец','grid.goto':'Ячейка','grid.ok':'Ход','grid.undo':'Откат',
 'stop.esc':'Esc','stop.stop':'Стоп','stop.alarm':'ALARM','stop.blocked':'Блок','stop.report':'Проверка','stop.disconnect':'Выход','stop.close':'Закрытие','stop.again':'Рестарт',
 'calibration.size':'Размер','calibration.save':'Масштаб','calibration.points':'Опоры','calibration.matrix':'Матрица','calibration.reload':'Профиль','calibration.which':'Есть H?','calibration.persp':'Проекция','calibration.linear':'Масштаб','calibration.out':'Выход',
 'cli.args':'Команда','cli.view':'Просмотр','cli.quit':'Выход?','cli.exit':'Конец','cli.profile':'Профиль','cli.read':'Кадр','cli.more':'Еще?','cli.stats':'Отчет','cli.files':'Метки','cli.eval':'Проход','cli.compare':'Сверка','cli.json':'JSON'
};
function mapNode(id,[key,n]){
 const [x,y]=at(n),decision=diamond(n),port=id+'.'+key;
 const form=decision?'<path d="M-150 0L0 -53L150 0L0 53Z"/>':'<rect x="-134" y="-39" width="268" height="78" rx="8"/>';
 return '<a class="part" data-flow="'+id+'" data-node="'+key+'" href="'+hashNode(id,key)+'" transform="translate('+x+' '+y+')" aria-label="'+esc(n.title)+'"><title>'+esc(n.title+' · '+n.out)+'</title>'+form+
 '<text class="nodeTitle" y="'+(decision?6:-4)+'">'+esc(n.title)+'</text>'+
 (n.sub?'<text class="nodeSub" y="19">'+esc(n.sub)+'</text>':'')+
 '<text class="miniText" y="12">'+esc(compactTitles[port])+'</text></a>'
}
function zoneMarkup({id,x,y,index,title,root}){
 const g=flows[id],pad=Object.values(g.nodes).some(n=>n.y===3)?103:173;
 const overview=root?'<a class="part overview" data-flow="system" data-node="'+root+'" href="'+hashNode('system',root)+'" aria-label="'+esc(flows.system.nodes[root].title)+'"><title>'+esc(flows.system.nodes[root].title)+'</title><rect x="1148" y="7" width="96" height="66" rx="9"/><text x="1196" y="53">↗</text></a>':'';
 return '<g class="zone" id="area-'+id+'" transform="translate('+x+' '+y+')">'+
 '<rect class="zoneBorder" width="'+zoneWidth+'" height="'+zoneHeight+'" rx="17"/>'+
 '<a class="areaTitle" data-zone="'+id+'" href="#flow|'+id+'"><title>'+esc(g.desc)+'</title><path d="M0 80V16Q0 0 16 0H1240Q1256 0 1256 16V80Z"/><text x="30" y="55">'+index+'　'+esc(title)+'</text></a>'+overview+
 '<g transform="translate(24 '+pad+')">'+g.cols.map((s,i)=>'<text class="laneName" x="'+(204+400*i)+'" y="22">'+esc(s)+'</text>').join('')+
 g.edges.map(e=>connector(g,e)).join('')+entries(g.nodes).map(n=>mapNode(id,n)).join('')+'</g></g>'
}
function mount(){
 placeZones(innerWidth<=720);
 diagram.innerHTML='<defs><marker id="tip" markerWidth="7" markerHeight="7" refX="6.8" refY="3.5" orient="auto"><path d="M0 0L7 3.5 0 7Z"/></marker><marker id="arrow" markerWidth="5" markerHeight="5" refX="5" refY="2.5" orient="auto"><path d="M0 0L5 2.5 0 5Z"/></marker></defs>'+
 transfers.map(bridge).join('')+Object.values(layout).map(zoneMarkup).join('');
}
mount();
let zoom=1,cx=mapW/2,cy=mapH/2,focusArea='',autoFit=true;
function minimum(){return Math.min(board.clientWidth/mapW,board.clientHeight/mapH)}
function paint(){
 const w=board.clientWidth/zoom,h=board.clientHeight/zoom;
 cx=w>=mapW?mapW/2:Math.min(mapW-w/2,Math.max(w/2,cx));
 cy=h>=mapH?mapH/2:Math.min(mapH-h/2,Math.max(h/2,cy));
 diagram.setAttribute('viewBox',[cx-w/2,cy-h/2,w,h].join(' '));
 diagram.classList.toggle('compactMap',zoom<.51);
 diagram.classList.toggle('tinyMap',zoom<.16);
 $('scale').textContent=Math.round(zoom*100)+'%';
 $('smaller').disabled=zoom<=minimum()+.0001;$('bigger').disabled=zoom>=2.4;
}
function fit(id=''){
 if(!board.clientWidth)return;
 const zone=layout[id];
 focusArea=zone?id:'';autoFit=true;
 zoom=zone?Math.min(board.clientWidth/(zoneWidth+48),board.clientHeight/(zoneHeight+42),1.6):minimum();
 cx=zone?zone.x+zoneWidth/2:mapW/2;cy=zone?zone.y+zoneHeight/2:mapH/2;
 $('hint').textContent=zone?flows[id].desc:'Нажмите на заголовок, чтобы приблизить участок, или на блок, чтобы открыть его логику.';
 paint()
}
function adjust(mult,x=board.clientWidth/2,y=board.clientHeight/2){
 const z=Math.max(minimum(),Math.min(2.4,zoom*mult));
 cx+=(x-board.clientWidth/2)*(1/zoom-1/z);cy+=(y-board.clientHeight/2)*(1/zoom-1/z);
 zoom=z;autoFit=false;paint()
}
function showMap(id,key){
 const g=Object.hasOwn(flows,id)?flows[id]:null;
 if(!g||!Object.hasOwn(g.nodes,key)){fit(g?id:'');return}
 current=id;
 const zone=id==='system'?Object.values(layout).find(a=>a.root===key):layout[id];
 const item=diagram.querySelector('[data-flow="'+id+'"][data-node="'+key+'"]');
 const rect=item.getBoundingClientRect(),frame=board.getBoundingClientRect();
 if(zoom<.51||rect.left<frame.left||rect.right>frame.right||rect.top<frame.top||rect.bottom>frame.bottom)fit(zone.id);
 if(zoom<.51){
  const p=item.getBoundingClientRect();cx+=(p.left+p.width/2-frame.left-board.clientWidth/2)/zoom;cy+=(p.top+p.height/2-frame.top-board.clientHeight/2)/zoom;
  autoFit=false;zoom=.88;paint()
 }
 detail(key)
}
function jump(hash){
 if(location.hash===hash)route();else location.hash=hash
}
$('fit').onclick=()=>jump('#flow|all');
$('smaller').onclick=()=>adjust(1/1.35);$('bigger').onclick=()=>adjust(1.35);
$('full').onclick=async()=>{if(document.fullscreenElement)await document.exitFullscreen();else await $('wide').requestFullscreen()};
if(!document.fullscreenEnabled)$('full').hidden=true;
document.onfullscreenchange=()=>{$('full').textContent=document.fullscreenElement?'Свернуть':'На весь экран'};
new ResizeObserver(()=>{if(board.clientWidth){if(portrait!==(innerWidth<=720)){mount();fit(focusArea)}else if(autoFit)fit(focusArea);else adjust(1)}}).observe(board);
board.addEventListener('wheel',e=>{
 if(e.deltaY>0&&zoom<=minimum()&&!e.ctrlKey&&!document.fullscreenElement)return;
 e.preventDefault();const p=board.getBoundingClientRect();
 adjust(Math.exp(-Math.max(-200,Math.min(200,e.deltaY*(e.deltaMode?14:1)))*(e.ctrlKey ? .012 : .0028)),e.clientX-p.left,e.clientY-p.top)
},{passive:false});
const pointers=new Map();
let moved=false;
board.onpointerdown=e=>{
 if(e.button!==0)return;
 if(!pointers.size)moved=false;
 pointers.set(e.pointerId,[e.clientX,e.clientY]);
};
board.onpointermove=e=>{
 const prev=pointers.get(e.pointerId);if(!prev)return;
 const dx=e.clientX-prev[0],dy=e.clientY-prev[1];
 if(!moved&&Math.hypot(dx,dy)<5)return;
 moved=true;board.setPointerCapture(e.pointerId);
 autoFit=false;
 if(pointers.size===2){
  const [x,y]=[...pointers].find(([id])=>id!==e.pointerId)[1],p=board.getBoundingClientRect();
  const scale=Math.hypot(x-e.clientX,y-e.clientY)/Math.max(1,Math.hypot(x-prev[0],y-prev[1]));
  adjust(scale,x-p.left,y-p.top)
 }else{cx-=dx/zoom;cy-=dy/zoom;paint()}
 pointers.set(e.pointerId,[e.clientX,e.clientY])
};
function release(e){pointers.delete(e.pointerId)}
window.addEventListener('pointerup',release);window.addEventListener('pointercancel',release);
board.addEventListener('click',e=>{
 if(moved&&e.detail){e.preventDefault();return}
 const zone=e.target.closest('.zone');
 if(zone&&zoom<.16){e.preventDefault();jump('#flow|'+zone.id.slice(5));return}
 const a=e.target.closest('a');if(a&&!e.ctrlKey&&!e.metaKey){e.preventDefault();jump(a.getAttribute('href'))}
});
board.ondblclick=e=>{if(!e.target.closest('a')){const p=board.getBoundingClientRect();adjust(2,e.clientX-p.left,e.clientY-p.top)}};
board.onkeydown=e=>{
 const step=100/zoom;
 if(e.key==='ArrowRight')cx+=step;else if(e.key==='ArrowLeft')cx-=step;
 else if(e.key==='ArrowDown')cy+=step;else if(e.key==='ArrowUp')cy-=step;
 else if(e.key==='+'||e.key==='=')adjust(1.35);else if(e.key==='-')adjust(1/1.35);
 else if(e.key==='0')return $('fit').click();else return;
 e.preventDefault();autoFit=false;paint()
};
const lookup=$('findBlock'),matches=$('matches');
function searchMap(){
 const q=plain(lookup.value.trim().toLowerCase());
 const items=Object.values(layout).filter(z=>plain((z.title+' '+flows[z.id].title).toLowerCase()).includes(q)).map(z=>['#flow|'+z.id,z.index+' · '+z.title]);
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

// Подсветка показывает, какие именно блоки связаны при переходе между областями.
function highlightMap(el){
 diagram.querySelectorAll('.linked').forEach(item=>item.classList.remove('linked'));
 if(!el)return;
 const path=el.dataset.flow+'.'+el.dataset.node;
 const group=el.closest('.zone');
 if(group&&el.dataset.flow!=='system'){
  for(const edge of group.querySelectorAll('.wire')){
   if([edge.dataset.from,edge.dataset.to].includes(el.dataset.node))edge.classList.add('linked')
  }
 }
 for(const edge of diagram.querySelectorAll('.bridge')){
  const ends=[edge.dataset.source,edge.dataset.dest];
  if(edge!==el&&!ends.includes(path))continue;
  edge.classList.add('linked');
  for(const end of ends){
   const [id,key]=end.split('.');
   diagram.querySelector('[data-flow="'+id+'"][data-node="'+key+'"]').classList.add('linked')
  }
 }
}
for(const type of ['pointerover','focusin'])diagram.addEventListener(type,e=>{
 if(e.pointerType==='touch'||pointers.size)return;
 const item=e.target.closest('.part,.bridge');
 if(item&&e.relatedTarget instanceof Node&&item.contains(e.relatedTarget))return;
 highlightMap(item)
});
diagram.addEventListener('pointerleave',()=>highlightMap(null));
diagram.addEventListener('focusout',()=>highlightMap(null));
