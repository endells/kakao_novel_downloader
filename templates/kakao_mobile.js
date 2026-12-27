if(page==='mobile'){
  let book=null,library=[],limit=30,active=false,busy=false,planned=[];
  const first=$id('mb-first'),last=$id('mb-last');
  const url=new URLSearchParams(location.search);
  $id('mb-url').value=url.get('sid')||'';
  document.querySelector('.kn-nav .active')?.scrollIntoView({block:'nearest',inline:'center'});
  const selected=new Map();
  function selectedState(){
    $id('mb-combine').disabled=!selected.size;
    $id('mb-combine').textContent='선택한 '+selected.size+'개 TXT 합본 받기';
    $id('mb-clear').hidden=!selected.size;
  }
  function choose(row,field){
    if(field.checked){
      const other=selected.values().next().value;
      if(other&&other.sid!==row.sid){
        field.checked=false;notice('같은 작품의 회차만 선택하세요.',true);return;
      }
      if(selected.size>=500){field.checked=false;notice('한 번에 500개까지 선택하세요.',true);return;}
      selected.set(row.pid,{sid:row.sid,pid:row.pid,kind:row.screens?'ocr':'txt'});
    }else selected.delete(row.pid);
    selectedState();
    for(const check of document.querySelectorAll('[data-episode]')){
      const picked=selected.get(Number(check.dataset.episode));
      check.checked=!!picked&&picked.sid===Number(check.dataset.book)&&picked.kind===check.dataset.kind;
    }
  }
  bind('mb-clear',async()=>{selected.clear();selectedState();draw();});
  bind('mb-combine',async()=>{
    const items=Array.from(selected.values());
    if(items.length)submit({command:'mobile_combine',arg1:JSON.stringify({sid:items[0].sid,items})});
  });
  function download(row,kind){submit({command:'mobile_file',arg1:row.sid,arg2:row.pid,arg3:kind});}
  function submit(data){
    const form=node('form');
    form.method='POST';form.action=endpoint;
    for(const [name,value] of Object.entries({...data,csrf_token:token})){
      const input=node('input');input.type='hidden';input.name=name;input.value=value;form.append(input);
    }
    document.body.append(form);form.submit();form.remove();
  }
  function draw(){
    const box=$id('mb-files'),q=$id('mb-search').value.trim().toLowerCase();
    const rows=library.filter(r=>[r.sid,r.series,r.title,r.number,r.pid].join(' ').toLowerCase().includes(q));
    box.replaceChildren();$id('mb-count').textContent=rows.length+'건';
    if(!rows.length)box.append(node('p',q?'검색 결과가 없습니다.':'아래에서 작품을 조회한 뒤 한 회차부터 저장해 보세요.','kn-help'));
    for(const r of rows.slice(0,limit)){
      const line=node('div',undefined,'mb-row'),desc=node('div'),actions=node('div',undefined,'kn-actions');
      desc.append(node('small',(r.series||r.sid)+' · 목록 '+r.number),node('strong',r.title),
        node('small',time(r.saved)+(r.screens?' · '+r.screens+'장':' · 원본 TXT')));
      if(!r.screens||r.ocr_saved){
        const input=node('input');input.type='checkbox';
        const kind=r.screens?'ocr':'txt',picked=selected.get(r.pid);
        input.dataset.episode=r.pid;input.dataset.book=r.sid;input.dataset.kind=kind;
        input.checked=!!picked&&picked.kind===kind&&picked.sid===r.sid;
        input.onchange=()=>choose(r,input);
        const label=node('label');label.style.margin='0';label.append(input,' 합본');actions.append(label);
      }
      if(r.ocr_note)desc.append(node('small',r.ocr_note));
      if(r.screens){
        if(r.ocr_saved)actions.append(button('TXT 받기',()=>download(r,'ocr'),true));
        actions.append(button('CBZ 받기',()=>download(r,'cbz'),!r.ocr_saved));
        const retry=button(r.ocr_saved?'OCR 다시':'TXT 만들기',async()=>{
          if(r.ocr_saved&&!confirm('기존 OCR 결과를 다시 만드시겠습니까?'))return;
          await call('mobile_ocr',r.sid,r.pid);active=true;await progress();
        });
        retry.disabled=active;retry.classList.add('ocr-button');actions.append(retry);
      }else actions.append(button('TXT 받기',()=>download(r,'txt'),true));
      line.append(desc,actions);box.append(line);
    }
    $id('mb-more').hidden=limit>=rows.length;
  }
  async function shelf(){
    const r=await call('mobile_shelf');
    library=r.images.concat(r.texts).sort((a,b)=>b.saved.localeCompare(a.saved)||b.number-a.number);
    planned=r.plans;
    draw();
    const box=$id('mb-plans');box.replaceChildren();
    for(const p of planned){
      const line=node('div',undefined,'mb-row');
      line.append(node('div','예약 · 작품 '+p.sid+' · 회차 ID '+p.first+' ~ '+(p.last||'최신화')+(p.ocr?' · OCR':'')+(p.waitfree?' · 기다무 사용':' · 기다무 꺼짐')),
        button('예약 해제',async()=>{
          if(!confirm('예약을 해제하면 기존 TXT 자동 실행 설정이 다시 적용됩니다. 계속할까요?'))return;
          notice((await call('mobile_cancel',p.sid)).msg);await shelf();
        }));box.append(line);
    }
  }
  async function progress(){
    if(busy)return;
    busy=true;
    try{
      const state=(await call('status')).state,was=active;
      active=state.active;
      $id('mb-status').textContent=(active?'진행 중 · ':'')+state.message+(state.completed?' · '+state.completed+'건':'');
      $id('mb-stop').hidden=!active;
      for(const el of document.querySelectorAll('.ocr-button,#mb-run,#mb-plan,#mb-analyze,#mb-ping'))el.disabled=active;
      if(was&&!active)await shelf();
    }catch(e){$id('mb-status').textContent=e.message;}finally{busy=false;}
  }
  function summary(){
    $id('mb-consent').checked=false;
    const from=first.selectedIndex,to=last.value?last.selectedIndex-1:book.episodes.length-1;
    const expiry=book.episodes[from]?.expires;
    $id('mb-summary').textContent=(to<from?'종료 회차를 확인하세요.':'선택 '+(to-from+1)+'개 · 시작 ID '+first.value)+
      (expiry?' · 첫 회차 대여 만료 '+time(expiry):'');
  }
  first.onchange=()=>{last.value=first.value;summary();};last.onchange=summary;
  $id('mb-url').oninput=()=>{book=null;$id('mb-range').hidden=true;$id('mb-consent').checked=false;};
  bind('mb-analyze',async()=>{
    const input=$id('mb-url').value.trim();
    $id('mb-range').hidden=true;$id('mb-consent').checked=false;
    $id('mb-info').textContent='카카오페이지에서 회차 목록을 확인하고 있습니다.';
    try{book=(await call('mobile_catalog',input)).data;}
    catch(e){$id('mb-info').textContent=e.message;return;}
    if(input!==$id('mb-url').value.trim()){book=null;$id('mb-info').textContent='입력이 변경됐습니다. 다시 조회하세요.';return;}
    const pid=input.match(/\/viewer\/(\d+)/)?.[1];
    const select=pid||String(book.selected_pid||book.episodes[0].pid);
    first.replaceChildren();last.replaceChildren(new Option('최신화까지 계속',''));
    for(const ep of book.episodes){
      const text=ep.number+' · '+ep.title+' ['+(access[ep.access]||'미확인')+']';
      first.add(new Option(text,ep.pid));last.add(new Option(text,ep.pid));
    }
    first.value=select;last.value=select;
    $id('mb-waitfree').checked=false;
    if(!first.value){$id('mb-info').textContent='주소의 회차가 작품 목록에 없습니다.';return;}
    $id('mb-info').textContent=book.title+' · '+book.episodes.length+'개 · 기다무 '+(book.waitfree_charged==null?'확인 불가':book.waitfree_charged?'충전됨':'미충전 또는 해당 없음');
    $id('mb-range').hidden=false;summary();
  });
  async function save(command){
    if(!book||!first.value||!$id('mb-consent').checked)throw new Error('선택한 범위의 이미지 저장 허용 여부를 확인하세요.');
    if(command==='mobile_plan'&&planned.some(p=>p.sid===book.sid)&&!confirm('기존 예약 범위를 변경하시겠습니까?'))return;
    const waitfree=$id('mb-waitfree').checked;
    if(waitfree&&!confirm(book.title+' · '+(command==='mobile_plan'?'자동 확인과 수동 실행마다':'이번 저장에')+' 기다무를 최대 1장 사용합니다. 계속할까요?'))return;
    const result=await call(command,JSON.stringify({sid:book.sid,first:first.value,last:last.value,allow:true,ocr:$id('mb-ocr').checked,waitfree}));
    notice(result.msg);if(command==='mobile_run')active=true;await progress();await shelf();
  }
  bind('mb-run',()=>save('mobile_run'));bind('mb-plan',()=>save('mobile_plan'));
  bind('mb-stop',async()=>notice((await call('stop')).msg));
  bind('mb-ping',async()=>notice((await call('mobile_ping')).msg));
  bind('mb-refresh',shelf);bind('mb-more',()=>{limit+=30;draw();});
  $id('mb-search').oninput=()=>{limit=30;draw();};
  shelf().catch(e=>notice(e.message,true));progress();
  const pollingTimer=setInterval(()=>{if(!document.hidden)progress();},3500);
  window.addEventListener('pagehide',()=>clearInterval(pollingTimer));
  window.addEventListener('pageshow',event=>{if(event.persisted)shelf().catch(e=>notice(e.message,true));});
}
