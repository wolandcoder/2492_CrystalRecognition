// Координаты заданы в системе схемы. Обходы идут по полям между тремя колонками.
let current='system',height=610;
const flows=data.flows, entries=Object.entries;
const at=(n)=>[204+400*n.x,110+144*n.y];
const diamond=n=>n.title.endsWith('?');
function points(a,b,mode){
 const [x,y]=at(a),[u,v]=at(b);
 const w=diamond(a)?150:134,h=diamond(a)?53:39;
 const W=diamond(b)?150:134,H=diamond(b)?53:39;
 const left=[x-w,y],right=[x+w,y],top=[x,y-h],bottom=[x,y+h];
 const L=[u-W,v],R=[u+W,v],T=[u,v-H],B=[u,v+H];
 switch(mode){
  case 'L': case 'l':case 'R':case 'r':{
   const side=(mode==='L'||mode==='l')?-1:1;
   const lane=x+side*180;
   if(x!==u)return [right,[1182,y],[1182,47],[u,47],T];
   return [side<0?left:right,[lane,y],[lane,v],side<0?L:R];
  }
  case 'top':return x>u?[top,[x,47],[22,47],[22,v],L]:[top,[x,47],[u,47],T];
  case 'bottom':return [bottom,[x,615],[22,615],[22,v],L];
  case 'outer':return [right,[1194,y],[1194,588],[u,588],B];
  case 'over':return [top,[x,47],[1184,47],[1184,v],R];
  case 'up':return [right,[x+200,y],[x+200,v],L];
  case 'down':return x<u?[right,[u,y],T]:[bottom,[x,v],R];
  case 'overgrid':return [top,[x,56],[u,56],T];
  case 'side':return [right,[1182,y],[1182,v],R];
  case 'data':return [right,L];
  case 'pin':return [[x+75,y-h],[x+75,y-72],[u-80,y-72],[u-80,v+H]];
  case 'pass':return [right,[1185,y],[1185,610],[u,610],B];
  case 'skip':return [left,[404,y],[404,v],L];
  case 'merge':return [bottom,[x,y+72],[u-64,y+72],[u-64,v-H]];
  case 'finish':return [[x-w,y+22],[810,y+22],[810,v],L];
  case 'cancel':return [right,[804,y],[804,v+65],[u-85,v+65],[u-85,v+H]];
  case 'elbow':return x<u?[bottom,[x,v],L]:[[x-78,y+h],[x-78,y+72],[u+70,y+72],[u+70,v-H]];
  case 'lefttop':return [left,[22,y],[22,47],[u,47],T];
  case 'self':return [[x-70,y-39],[x-70,y-63],[x-178,y-63],[x-178,y],left];
  default:
   if(x===u)return y<v?[bottom,T]:[top,B];
   if(y!==v)throw Error('Нужен маршрут '+a.title+' / '+b.title);
   return x<u?[right,L]:[left,R]
 }
}
function connector(g,[from,to,label,mode]){
 const p=points(g.nodes[from],g.nodes[to],mode);
 let mid=0;
 if(mode)mid=1;
 if(mode==='outer'||mode==='over'||mode==='lefttop')mid=2;
 if(mode==='pass'||mode==='cancel')mid=2;
 if(mode==='data')mid=0;

 if(mode==='down'&&p.length===3)mid=0;
 const [[x,y],[u,v]]=p.slice(mid,mid+2);
 const vert=x===u,rot=vert&&mode? -90:0;
 const cx=(x+u)/2+(vert&&!rot?10:0),cy=(y+v)/2+(vert&&!rot?5:-7);
 const dashed=['L','l','R','r','top','bottom','lefttop','self','skip','pass','data','cancel','pin'].includes(mode);
 return '<g class="wire" data-from="'+from+'" data-to="'+to+'"><polyline points="'+p.map(v=>v.join(',')).join(' ')+'" fill="none" stroke="#111" stroke-width="1.7" '+(dashed?'stroke-dasharray="6 4"':'')+' marker-end="url(#tip)"/>'+
 (label?'<text transform="translate('+cx+' '+cy+') rotate('+rot+')" text-anchor="'+(vert&&!rot?'start':'middle')+'">'+esc(label)+'</text>':'')+'</g>'
}
function shape([key,n]){
 const [x,y]=at(n);
 const form=diamond(n)?'<path d="M-150 0L0 -53L150 0L0 53Z"/>':'<rect x="-134" y="-39" width="268" height="78" rx="8"/>';
 return '<a class="part" data-node="'+key+'" href="#flow|'+current+'|'+key+'" transform="translate('+x+' '+y+')" aria-label="'+esc(n.title)+'">'+form+
 '<text class="nodeTitle" y="'+(diamond(n)?6:-4)+'">'+esc(n.title)+'</text>'+
 (n.sub?'<text class="nodeSub" y="19">'+esc(n.sub)+'</text>':'')+'</a>'
}
for(const [id,g] of entries(flows))$('mobileProcess').add(new Option(g.title,id));
$('mobileProcess').onchange=e=>{location.hash='flow|'+e.target.value};
const hashNode=(id,key)=>'#flow|'+id+'|'+key;
function draw(id){
 current=id;$('mobileProcess').value=id;
 const g=flows[id],all=entries(g.nodes);
 height=Math.max(...all.map(([,n])=>at(n)[1]))+84;
 $('diagram').style.height=height+'px';
 $('flowtitle').textContent=g.title;$('flowdesc').textContent=g.desc;
 $('processes').innerHTML=entries(flows).map(([v,f],i)=>'<a href="#flow|'+v+'" '+(v===id?'aria-current="true"':'')+'><small>'+num(i)+'</small>'+esc(f.title)+'</a>').join('');
 $('diagram').innerHTML='<svg width="1208" height="'+height+'" viewBox="0 0 1208 '+height+'" xmlns="http://www.w3.org/2000/svg" aria-label="'+esc(g.title)+'"><defs><marker id="tip" markerWidth="7" markerHeight="7" refX="6.8" refY="3.5" orient="auto"><path d="M0 0L7 3.5 0 7Z" fill="#111"/></marker></defs>'+
 g.cols.map((s,i)=>'<text class="laneName" x="'+(204+400*i)+'" y="22">'+esc(s)+'</text>').join('')+
 g.edges.map(e=>connector(g,e)).join('')+all.map(shape).join('')+'</svg>';
 $('processLinks').innerHTML='<details><summary>Все блоки и переходы</summary>'+all.map(([k,n])=>'<p><a href="'+hashNode(id,k)+'">'+esc(n.title)+'</a> '+g.edges.filter(e=>e[0]===k).map(([,dst,label])=>' <a href="'+hashNode(id,dst)+'">→ '+esc(label?label+' · ':'')+esc(g.nodes[dst].title)+'</a>').join(' ' )+'</p>').join('')+'</details>';
 $('board').scrollTo(0,0);
 fit()
}
const codeLink=ref=>'<a class="ref" href="#code|'+esc(ref)+'">'+esc(ref.replace('__core/__camera/__neural/mods/','').replace('__core/__camera/__neural/','').replace('|',' · '))+'</a>';
function detail(k){
 const g=flows[current],n=g.nodes[k],r=$('reader');
 const links=out=>g.edges.filter(e=>e[out?0:1]===k).map(e=>{
  const id=e[out?1:0];
  return '<a class="jump" href="'+hashNode(current,id)+'"><span>'+esc(e[2]||(out?'Далее':'Из блока'))+'</span>'+esc(g.nodes[id].title)+' ↗</a>'
 }).join('');
 const incoming=links(false),outgoing=links(true);
 r.innerHTML='<div class="blockhead"><span class="idtag">'+esc(g.title)+'</span><button class="compact" id="dismiss">Закрыть ×</button></div><h2 id="unitname">'+esc(n.title)+'</h2>'+
 [n.inp,n.op,n.out].map((v,j)=>'<h4>'+headers[j+1]+'</h4><p>'+esc(v)+'</p>').join('')+
 (n.go?'<a class="deep" href="#flow|'+n.go+'">Схема · '+esc(flows[n.go].title)+' →</a>':'')+
 (outgoing?'<h4>Куда дальше</h4>'+outgoing:'<h4>Конец этой ветви</h4>')+
 '<h4>Функции и код</h4>'+n.refs.map(codeLink).join('')+
 (incoming?'<h4>Откуда пришли</h4>'+incoming:'')+
 (['session','motion','stop'].includes(current)?'<a class="link" href="'+base+'/grbl_core">Внешнее ядро Pibot ↗</a>':'');
 $('dismiss').onclick=()=>r.close();
 r.querySelectorAll('a').forEach(a=>a.onclick=()=>{if(a.hash===location.hash)r.scrollTop=0});
 document.querySelectorAll('.part').forEach(el=>el.classList.toggle('selected',el.dataset.node===k));
 if(!r.open)r.showModal();r.scrollTop=0;$('dismiss').focus({preventScroll:true})
}
$('reader').onclose=()=>{
 if($('reader').open)return;
 document.querySelectorAll('.part.selected').forEach(el=>el.classList.remove('selected'));
 if(location.hash.replaceAll(/%7c/ig,'|').startsWith('#flow|'+current+'|'))history.replaceState(null,'','#flow|'+current)
};
$('reader').onclick=e=>{if(e.clientX<$('reader').getBoundingClientRect().left)$('reader').close()};
const source=(m,start,end)=>'<pre class="source">'+m.source.slice(start-1,end).map((s,k)=>'<i>'+String(start+k).padStart(4)+'</i>  '+esc(s)).join('\n')+'</pre>';
const uses=new Map(), locations=new Map();
function record(index,key,value){
 if(!index.has(key))index.set(key,new Set());
 index.get(key).add(value)
}
for(const m of data.modules)for(const r of m.rows){
 for(const ref of r.refs) record(uses,ref,m.path+'|'+r.name)
}
for(const [id,g] of entries(flows))for(const [key,n] of entries(g.nodes)){
 for(const ref of n.refs){
  record(locations,ref,hashNode(id,key));
  record(locations,ref.split('|')[0],hashNode(id,key))
 }
}
function branchesFor(ref){
 return [...locations.get(ref)||[]].map(hash=>{
  const [,id,k]=hash.split('|');
  return '<a class="ref" href="'+hash+'">'+esc(flows[id].title+' / '+flows[id].nodes[k].title)+' ↗</a>'
 }).join('')
}
const actions={If:'Условие',While:'Пока',For:'Для каждого',AsyncFor:'Асинхронный цикл',With:'Контекст',AsyncWith:'Асинхронный контекст',Try:'Обработка ошибок',TryStar:'Группы ошибок',Raise:'Исключение',Return:'Возврат',Break:'Выход из цикла',Continue:'Следующая итерация',ClassDef:'Класс',FunctionDef:'Определение функции',AsyncFunctionDef:'Определение задачи',Assign:'Запись',AnnAssign:'Запись',AugAssign:'Изменение',Assert:'Проверка',Import:'Импорт',ImportFrom:'Импорт',Expr:'Действие',Nonlocal:'Внешняя переменная',Global:'Глобальная переменная',Pass:'Без действий',Match:'Сопоставление',Delete:'Удаление'};
function logicTree(steps,m){
 return steps.map(([line,end,type,text,refs,flags,children])=>{
  const loop=['For','AsyncFor','While'].includes(type),test=type==='If',exit=['Return','Raise','Break','Continue'].includes(type);
  const title=(test?'◇ ':loop?'↻ ':exit?'■ ':'')+(actions[type]||type);
  const links=refs.map(codeLink).join('');
  return '<div class="step '+(exit?'terminal':'')+'"><details class="statement" data-line="'+line+'" data-last="'+end+'"><summary><b>'+title+'</b> '+flags.map(esc).join(' · ')+' <small>стр. '+line+'</small><code>'+esc(text)+'</code></summary></details>'+links+
   children.map(([name,body],i)=>'<details class="fork" open><summary>'+esc(name)+'</summary>'+
    (body.length?logicTree(body,m):'<span>Дальше по коду</span>')+
    (loop&&!i?'<div class="back">↺ Если нет выхода, вернуться к строке '+line+'</div>':'')+'</details>').join('')+'</div>'
 }).join('')
}
$('list').addEventListener('toggle',e=>{
 const item=e.target;
 if(!item.matches('.statement')||!item.open||item.children.length>1)return;
 const m=data.modules[item.closest('[data-i]').dataset.i];
 item.insertAdjacentHTML('beforeend',source(m,+item.dataset.line,+item.dataset.last))
},true);
function disclosure(title,html,open=false){
 return html?'<details class="links" '+(open?'open':'')+'><summary>'+title+'</summary>'+html+'</details>':''
}
function moduleLinks(m){
 const imports=m.imports,users=data.modules.filter(o=>o.imports.includes(m.path)).map(o=>o.path);
 return '<div data-i="'+data.modules.indexOf(m)+'">'+disclosure('Блоки на схемах',branchesFor(m.path))+
 disclosure('Импортирует',imports.map(codeLink).join(''))+disclosure('Используется в',users.map(codeLink).join(''))+
 '<details class="moduleLogic"><summary>Структура файла и точка входа</summary></details>'+
 '<details class="moduleSource"><summary>Весь исходный файл</summary></details></div>'
}
$('list').addEventListener('toggle',e=>{
 const item=e.target;
 if(!item.open||item.children.length>1||!item.matches('.moduleLogic,.moduleSource'))return;
 const m=data.modules[item.closest('[data-i]').dataset.i];
 item.insertAdjacentHTML('beforeend',item.matches('.moduleLogic')?logicTree(m.logic,m):source(m,1,m.source.length))
},true);
function functionCard(m,r){
 const key=m.path+'|'+r.name,ret=r.out.map(v=>'<code>'+esc(v)+'</code>').join('');
 return '<div class="content"><a class="link" href="#code|'+m.path+'">← Все функции модуля</a><a class="link" href="#code|'+key+'">Ссылка на функцию ↗</a><h4>Вход и назначение</h4><code class="sig">'+esc(r.sig)+'</code><pre>'+esc(plain(r.doc))+'</pre>'+
 '<div class="io"><h4>Возвраты и исключения</h4>'+(ret||'Нет явного return или raise.')+
 disclosure('Записи в поля, коллекции и состояние',r.writes.map(v=>'<code>'+esc(v)+'</code>').join(''))+'</div>'+
 disclosure('На схеме системы',branchesFor(key))+disclosure('Ссылки на функцию в коде',[...uses.get(key)||[]].map(codeLink).join(''))+
 disclosure('Связанные функции',r.refs.map(codeLink).join(''))+
 '<details><summary>Исходный код целиком</summary>'+source(m,r.start,r.end)+'</details>'+
 '<h4>Порядок выполнения</h4><p class="headnote">Читайте сверху вниз. Ветви можно свернуть. Нажмите на действие, чтобы увидеть исходные строки. Выход из блока учитывает finally и завершение контекста.</p>'+
 '<div class="tree">'+(logicTree(r.logic,m)||'Исполняемых инструкций после описания нет.')+'</div></div>'
}
