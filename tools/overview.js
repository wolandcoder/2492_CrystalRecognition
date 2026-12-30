// Обзор и чертеж используют одни и те же описания модулей и ссылки на исходники.
const {nodes:brief,edges:briefEdges}=data.overview;
const sheet=$('overviewGraph'), viewport=$('quickScroll');
const outlines={
 io:'M-124 -38H154L124 38H-154Z',
 module:'M-142 -38H142V38H-142Z M-131 -38V38 M131 -38V38',
 process:'M-139 -38H139V38H-139Z',
 decision:'M0 -60L146 0 0 60 -146 0Z',
 store:'M-139 -30C-139 -50 139 -50 139 -30V30C139 50 -139 50 -139 30Z M-139 -30C-139 -10 139 -10 139 -30',
 end:'M-101 -38H101A38 38 0 0 1 101 38H-101A38 38 0 0 1 -101 -38Z'
};
function briefPort({x,y,shape},port){
 const w=shape==='decision'?146:139,h=shape==='decision'?60:shape==='store'?45:38;
 return {l:[x-w,y],r:[x+w,y],b:[x,y+h],t:[x,y-h],h:[x+73,y-h],q:[x+73,y+30]}[port]
}
function briefLine([a,b,label,ports,via,pos,kind]){
 const points=[briefPort(brief[a],ports[0]),...via,briefPort(brief[b],ports[1])];
 const [[x,y],[,v]]=points,[lx,ly,rot=0]=pos||[x+14,(y+v)/2+6];
 return '<g class="track '+kind+'" data-pair="'+a+'-'+b+'"><polyline points="'+points.map(p=>p.join(',')).join(' ')+'" marker-end="url(#tip)"/>'+
 (label?'<text text-anchor="'+(pos?'middle':'start')+'" transform="translate('+lx+' '+ly+') rotate('+rot+')">'+esc(label)+'</text>':'')+'</g>'
}
function briefBlock([key,n]){
 const y=n.shape==='store'?6:n.sub?-4:7;
 return '<a data-key="'+key+'" class="step figure-'+n.shape+'" href="#flow|brief|'+key+'" transform="translate('+n.x+' '+n.y+')" aria-label="'+esc(n.title+' '+n.sub)+'"><path d="'+outlines[n.shape]+'"/><text y="'+y+'">'+esc(n.title)+'</text>'+
 (n.sub?'<text class="subtitle" y="'+(y+25)+'">'+esc(n.sub)+'</text>':'')+'</a>'
}
const headings=['Камера · каждый кадр','Станок · поиск цели','Подвод трубки','Перенос и выкладка'];
sheet.innerHTML=svgHead.replace('id="arrow"','id="tip"')+
 headings.map((t,i)=>'<text class="column" x="'+(190+i*380)+'" y="30">0'+(i+1)+'　'+t+'</text>').join('')+
 briefEdges.map(briefLine).join('')+entries(brief).map(briefBlock).join('');
function showBrief(key){
 const item=brief[key],r=$('reader'),mods=item.modules.map(id=>parts[id]);
 const refs=[...new Set(mods.flatMap(refsFor))];
 const next=briefEdges.filter(([src])=>src===key).map(([,dst,label])=>'<a class="jump" href="#flow|brief|'+dst+'"><span>'+esc(label||'Далее')+'</span>'+esc(brief[dst].title)+' ↗</a>');
 r.innerHTML='<div class="blockhead"><span class="idtag">'+esc(symbols[item.shape])+'</span><button class="compact" id="dismiss">Закрыть ×</button></div><h2 id="unitname">'+esc(item.title)+'</h2>'+
 item.details.map((s,i)=>'<h4>'+headers[i+1]+'</h4><p>'+esc(s)+'</p>').join('')+
 (next.length?'<h4>Куда дальше</h4>'+next.join(''):'')+
 '<h4>На схеме модулей</h4>'+item.modules.map(id=>'<a class="ref" href="'+homeHash(id)+'">'+esc(parts[id].title)+' ↗</a>').join('')+
 '<h4>Функции и код</h4>'+refs.map(codeLink).join('');
 $('dismiss').onclick=()=>r.close();
 r.showModal();r.scrollTop=0;$('dismiss').focus({preventScroll:true})
}
const cases=data.overview.cases;
function highlight(key,previous,next){
 for(const el of sheet.querySelectorAll('.lit,.near'))el.classList.remove('lit','near');
 sheet.classList.toggle('selected',!!key);
 if(!key)return;
 const step=id=>sheet.querySelector('[data-key="'+id+'"]');
 step(key).classList.add('lit');
 for(const [a,b] of briefEdges)if(a===key||b===key){
  if(previous||next){
   if(a===key&&b!==next&&!(key==='check'&&next==='profile'&&b==='offset'))continue;
   if(b===key&&a!==previous&&!(key==='check'&&a==='home')&&!(key==='offset'&&a==='check'))continue
  }
  sheet.querySelector('[data-pair="'+a+'-'+b+'"]').classList.add('lit');
  step(a===key?b:a).classList.add('near')
 }
}
let index=0;
function walkStep(i){
 const mode=$('caseChoice').value,seq=cases[mode].split(' ');
 index=Math.max(0,Math.min(i,seq.length-1));
 const key=seq[index],n=brief[key];
 let text=n.story;
 if(mode==='miss'){
  if(key==='detect')text='Раньше оператор закрепил кристалл №2. На новом кадре детектор видит другие кристаллы, но №2 среди них нет.';
  if(key==='world')text='Программа пересчитывает координаты видимых объектов. У кристалла №2 нет нового измерения.';
  if(key==='select')text='Выбор заблокирован. Программа не может заменить закрепленный кристалл другим, даже если он ближе к центру.';
  if(key==='snapshot')text='Закрепленный кристалл №2 пропал из кадра. Камера обновляет снимок, но пригодной цели в нем нет.';
  if(key==='check')text=seq.indexOf(key)===index?'Проверка отклоняет снимок из-за потери цели. Команда движения не формируется.':'После паузы цель все еще недоступна. Для выбора другого кристалла оператору нужно снять закрепление.';
  if(key==='retry'&&index===seq.length-2)text='Время поиска истекло. Повторять запрос больше нельзя.'
 }
 if(mode==='fault'&&key==='confirm')text='Контроллер сообщил позицию, которая расходится с расчетом. Продолжать захват нельзя.';
 if(mode==='again'&&key==='full')text='В сетке осталась свободная ячейка. Цикл переходит к поиску следующего кристалла.';
 if(mode==='again'&&index===seq.length-1)text='Началась следующая итерация. Для новой ячейки программа снова ждет свежий снимок.';
 $('stepText').innerHTML='<b>Пример · '+esc(n.title)+'</b>　'+esc(text);
 $('stepCount').textContent=(index+1)+' / '+seq.length;
 if(index===0&&document.activeElement===$('previous'))$('next').focus({preventScroll:true});
 if(index===seq.length-1&&document.activeElement===$('next'))$('previous').focus({preventScroll:true});
 $('previous').disabled=index===0;$('next').disabled=index===seq.length-1;
 highlight(key,seq[index-1],seq[index+1]);
 centerStep(n)
}
function centerStep(n){
 const scale=sheet.clientWidth/1540;
 viewport.scrollTo(n.x*scale-viewport.clientWidth/2,n.y*scale-viewport.clientHeight/2)
}
function endWalk(){
 $('walk').hidden=true;$('walkStart').hidden=false;highlight();
 viewport.scrollTo(0,0)
}
$('walkStart').onclick=()=>{
 $('walk').hidden=false;$('walkStart').hidden=true;
 if(viewport.classList.contains('fitBrief'))$('fitBrief').click();
 walkStep(0);$('next').focus({preventScroll:true});if($('wide').getBoundingClientRect().bottom>innerHeight)$('wide').scrollIntoView({block:'start'})
};
$('walkClose').onclick=()=>{endWalk();$('walkStart').focus({preventScroll:true})};
$('next').onclick=()=>walkStep(index+1);
$('previous').onclick=()=>walkStep(index-1);
$('caseChoice').onchange=()=>walkStep(0);
$('fitBrief').onclick=()=>{
 const fit=viewport.classList.toggle('fitBrief');
 $('fitBrief').setAttribute('aria-pressed',fit);
 $('fitBrief').textContent=fit?'Увеличить':'Вписать';
 if(!$('walk').hidden)walkStep(index)
};
const pageButtons=[...$('briefStages').querySelectorAll('button')];
pageButtons.forEach((button,i)=>button.onclick=()=>{
 if(viewport.classList.contains('fitBrief'))$('fitBrief').click();
 viewport.scrollTo((190+i*380)*sheet.clientWidth/1540-viewport.clientWidth/2,0)
});
function markColumn(){
 const x=(viewport.scrollLeft+viewport.clientWidth/2)*1540/sheet.clientWidth;
 pageButtons.forEach((button,i)=>button.setAttribute('aria-pressed',Math.abs(x-190-i*380)<=190))
}
viewport.onscroll=markColumn;
new ResizeObserver(()=>{
 if(!sheet.clientWidth)return;
 if(!$('walk').hidden)centerStep(brief[cases[$('caseChoice').value].split(' ')[index]]);
 markColumn()
}).observe(sheet);
sheet.onpointerover=sheet.onfocusin=e=>{
 const a=e.target.closest('.step');
 if(a&&$('walk').hidden&&e.pointerType!=='touch')highlight(a.dataset.key)
};
sheet.onpointerout=sheet.onfocusout=e=>{
 if($('walk').hidden&&!e.relatedTarget?.closest?.('.step'))highlight()
};
$('quick').onkeydown=e=>{
 if($('walk').hidden||e.target.matches('select'))return;
 if(e.key==='ArrowRight')walkStep(index+1);
 else if(e.key==='ArrowLeft')walkStep(index-1);
 else if(e.key==='Escape')$('walkClose').click();
 else return;
 e.preventDefault()
};
