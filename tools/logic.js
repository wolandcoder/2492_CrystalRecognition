let current='system';
const flows=data.flows, entries=Object.entries;
const hashNode=(id,key)=>'#flow|'+id+'|'+key;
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
 '<a class="deep" href="#flow|map|'+anchor[current+'.'+k]+'">Модуль на схеме · '+esc(parts[anchor[current+'.'+k]].title)+' ↗</a>'+
 (outgoing?'<h4>Куда дальше</h4>'+outgoing:'<h4>Конец этой ветви</h4>')+
 '<h4>Функции и код</h4>'+n.refs.map(codeLink).join('')+
 (incoming?'<h4>Откуда пришли</h4>'+incoming:'')+
 (['session','motion','stop'].includes(current)?'<a class="link" href="'+base+'/grbl_core">Внешнее ядро Pibot ↗</a>':'');
 $('dismiss').onclick=()=>r.close();
 r.querySelectorAll('a').forEach(a=>a.onclick=()=>{if(a.hash===location.hash)r.scrollTop=0});

 if(!r.open)r.showModal();r.scrollTop=0;$('dismiss').focus({preventScroll:true})
}
$('reader').onclose=()=>{
 if($('reader').open)return;
 mark();
 if(/^#flow[|][^|]+[|]/.test(location.hash.replaceAll(/%7c/ig,'|')))history.replaceState(null,'',$('quick').hidden?'#flow|modules':'#flow|overview')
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
