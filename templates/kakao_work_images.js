{
  const el=id=>$id('im-'+id), main=el('main'),editor=el('editor'),list=el('list');
  let snapshot=null, book=null, savedPlan=null, first=null, last=null, ending='latest', pick=null;
  let seq=0, loadId=0, lastPing=0, checking=false;
  const buttons=Array.from(editor.querySelectorAll('[data-end]'));
  const epLabel=ep=>ep?ep.number+' · '+ep.title:'회차를 선택하세요';
  const bySid=sid=>snapshot.items.find(r=>r.sid===sid);
  const oldWork=sid=>snapshot.legacy.find(r=>r.sid===sid);
  function pair(label,value){
    const n=node('div',undefined,'kn-pair');
    n.append(node('small',label),node('span',value));return n;
  }
  function openShelf(sid){
    const a=node('a','저장 내역','kn-btn');a.href=rootURL+'mobile?sid='+sid;return a;
  }
  function renderWork(item,st,scheduled){
    const card=node('article',undefined,'kn-card'),head=node('div',undefined,'kn-between');
    const running=st.active&&st.status==='running'&&st.mode==='image'&&st.sid===item.sid;
    const warning=item.level==='warning'||!item.total;
    const complete=item.total>0&&!item.upcoming;
    const status=running?'진행 중':warning?'확인 필요':complete?(item.last?'저장 완료':'최신 회차 저장됨'):
      item.message?.includes('충전 대기')?'충전 대기':item.message?.includes('열람권')?'열람권 확인':item.saved?'이어서 저장':'저장 전';
    const tone=running?'':warning?' kn-bad':complete?' kn-good':'';
    head.append(node('strong',item.title,'kn-work-title'),node('span',status,'kn-chip'+tone));
    const tags=[item.enabled?(scheduled?'자동 확인 중':'스케줄 꺼짐'):'수동',item.waitfree?'기다무 켜짐':'기다무 꺼짐',item.ocr?'자동 OCR':'이미지만'];
    card.append(head,node('div',tags.join(' · '),'kn-tags'));
    const stats=node('div',undefined,'kn-between');
    stats.append(node('strong','이미지 '+item.saved+' / '+item.total+'회차'));
    if(item.ocr)stats.append(node('small','OCR '+item.converted+'회차'));
    const meter=node('div',undefined,'kn-prog'),bar=node('div');
    bar.style.width=(100*item.saved/(item.total||1))+'%';meter.append(bar);
    card.append(stats,meter);
    if(item.start)card.append(pair('범위',item.start.number+'번 → '+(item.last?item.end.number+'번':'최신 회차까지')));
    if(item.recent){
      card.append(pair('최근 저장',item.recent.title));
      card.append(pair('저장 시각',time(item.recent.saved)+' · '+item.recent.screens+'장'));
    }
    if(item.upcoming&&!running)card.append(pair('다음 처리',item.upcoming.title));
    if(running)card.append(node('div',st.message,'kn-live'));
    else if(warning){
      const box=node('details',undefined,'kn-alert');
      const msg=item.total?(item.message||'실행 로그를 확인하세요.'):'회차가 목록에서 빠졌습니다. 설정에서 목록을 갱신하세요.';
      const parts=msg.split(' · '),pidPos=parts.findIndex(v=>v.startsWith('회차 ID '));
      const reason=pidPos>=0?parts.slice(pidPos+1).join(' · '):msg;
      box.append(node('summary',reason),node('small',(item.updated?time(item.updated)+' · ':'')+(pidPos>=0?parts.slice(0,pidPos+1).join(' · '):'최근 점검')));
      card.append(box);
    }else if(item.message&&!complete)card.append(node('div',item.message,'kn-quiet'));
    if(!warning&&!running&&item.updated)card.append(node('small','마지막 확인 '+time(item.updated)));
    const actions=node('div',undefined,'kn-cta');
    const go=button(warning?'다시 시도':complete?'새 회차 확인':'지금 저장',async()=>{
      if(item.waitfree&&!confirm(item.title+'\n이 범위에서 기다무를 최대 1장 사용할 수 있습니다. 실행할까요?'))return;
      await call('image_run',item.sid);
      notice(item.title+' · 저장을 시작합니다.');await reload();
      if(!snapshot.state.active)$id('kn-message').hidden=true;
    },true);
    go.disabled=st.active||!item.total;
    const settings=button('설정',()=>edit(item.sid));settings.disabled=st.active;
    actions.append(go,settings);
    if(item.recent)actions.append(openShelf(item.sid));
    card.append(actions);
    return card;
  }
  async function ping(){
    if(checking||snapshot?.state.active)return;
    checking=true;lastPing=Date.now();
    const box=el('health');
    try{
      const r=await call('mobile_ping');
      const ok=/^도우미 v[\d.]+ 연결됨$/.test(r.msg);
      el('ping').textContent=ok?r.msg:'도우미 다시 확인';
      box.hidden=ok;box.textContent=ok?'':r.msg;
    }catch(e){box.hidden=false;box.textContent=e.message;el('ping').textContent='도우미 다시 확인';}
    finally{checking=false;}
  }
  async function reload(){
    const current=++seq;
    const data=await call('image_status');
    if(current!==seq)return;
    const was=snapshot?.state.active;
    snapshot=data;
    const st=data.state;
    el('schedule').textContent=data.scheduled?'자동 확인 · '+data.interval+'분 간격':'자동 확인 꺼짐';
    el('active').hidden=!st.active||st.status!=='running';el('stop').hidden=st.mode!=='image';
    el('progress').textContent=st.mode==='image'?(st.episode||st.message)+' · '+st.completed+'회차 완료':'다른 작업 진행 중';
    el('ping').disabled=el('add').disabled=!!st.active;
    if(was&&!st.active)$id('kn-message').hidden=true;
    if(!st.active&&(was||Date.now()-lastPing>90000))ping();
    const keep=new Set(data.items.map(i=>String(i.sid)));
    for(const n of Array.from(list.children))if(!keep.has(n.dataset.sid))n.remove();
    if(!data.items.length)list.append(node('p','작품 추가에서 주소를 입력하거나 기존 작품을 선택하세요.','kn-quiet'));
    for(const item of data.items){
      const prev=list.querySelector('[data-sid="'+item.sid+'"]');
      const key=JSON.stringify([item,st.active,st.status,st.active&&st.sid===item.sid?st.message:null,data.scheduled]);
      if(prev?.renderKey===key)continue;
      const card=renderWork(item,st,data.scheduled);card.dataset.sid=item.sid;card.renderKey=key;
      if(prev)prev.replaceWith(card);else list.append(card);
    }
  }
  function startEdit(){
    main.hidden=true;editor.hidden=false;el('feedback').textContent='';$id('kn-message').hidden=true;
    editor.scrollIntoView({block:'nearest'});
  }
  function closeEdit(){
    ++loadId;pick=null;el('select').hidden=true;editor.hidden=true;main.hidden=false;
    if(location.search)history.replaceState(null,'',location.pathname);
  }
  function add(){
    startEdit();book=null;el('title').textContent='작품 추가';el('find').hidden=false;el('settings').hidden=true;
    el('url').value='';
    const choices=el('existing');choices.replaceChildren();
    if(snapshot?.legacy.length){
      choices.append(node('strong','기존 작품에서 선택','kn-section'));
      for(const w of snapshot.legacy){const b=button(w.title,()=>edit(w.sid));b.className='kn-choice';choices.append(b);}
    }
  }
  async function edit(sid=null, live=false){
    const req=++loadId;
    startEdit();
    const input=el('url').value.trim();
    if(!snapshot){el('feedback').textContent='작품 정보를 다시 불러오세요.';return;}
    if(!sid&&!input){el('feedback').textContent='작품 주소나 번호를 입력하세요.';return;}
    el('feedback').textContent='회차 목록을 확인하고 있습니다.';
    try{
      const data=sid?await call('work_images',sid,live?'refresh':''):(await call('mobile_catalog',input)).data;
      if(req!==loadId)return;
      if(!sid&&input!==el('url').value.trim())throw new Error('입력이 바뀌었습니다. 다시 조회하세요.');
      const existing=bySid(data.sid),old=oldWork(data.sid),eps=data.episodes;
      const find=id=>eps.find(e=>e.pid===id);
      if(!eps.length)throw new Error('표시할 회차가 없습니다.');
      const refresh=live&&book?.sid===data.sid;
      book=data;savedPlan=existing;
      const selected=refresh?first?.pid:(data.selected_pid||existing?.first||old?.blocked_pid||old?.start_pid||eps[0].pid);
      first=find(selected);
      const fixed=refresh?last?.pid:existing?.last;
      last=find(fixed);
      if(!refresh){
        ending=data.selected_pid?'one':fixed?(fixed===selected?'one':'fixed'):'latest';
        el('auto').checked=!!existing?.enabled;el('ticket').checked=!!existing?.waitfree;
        el('ocr').checked=existing?!!existing.ocr:true;
      }
      el('find').hidden=true;el('settings').hidden=false;el('remove').hidden=!existing;
      el('transfer').hidden=!old;el('title').textContent=book.title;
      el('feedback').textContent='';el('select').hidden=true;pick=null;
      summarize();
    }catch(e){el('feedback').textContent=e.message;}
  }
  function summarize(){
    const end=ending==='one'?first:ending==='latest'?book.episodes[book.episodes.length-1]:last;
    el('first').textContent=epLabel(first)+'　⌄';
    el('last').textContent=epLabel(last)+'　⌄';el('last').hidden=ending!=='fixed';
    buttons.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.end===ending)));
    const n=end&&first?book.episodes.indexOf(end)-book.episodes.indexOf(first)+1:0;
    el('summary').textContent=n>0?'현재 '+n+'회차 선택'+(ending==='latest'?' · 실행할 때마다 새 회차도 포함합니다.':''):'시작과 종료 회차를 확인하세요.';
    el('save').disabled=n<1;
    const unchanged=savedPlan&&first?.pid===savedPlan.first&&(ending==='latest'?0:end?.pid)===(savedPlan.last||0);
    el('consent').hidden=!!unchanged;el('allow').checked=!!unchanged;
    showOptions();
  }
  function showOptions(){
    el('cost').hidden=!el('ticket').checked;
    el('auto-info').textContent=el('auto').checked?(snapshot.scheduled?snapshot.interval+'분마다 확인합니다.':'설정에서 전체 자동 확인도 켜 주세요.'):'';
  }
  function picker(which){
    const section=el('select');
    if(pick===which&&!section.hidden){section.hidden=true;pick=null;return;}
    pick=which;el(pick==='first'?'start-box':'end-box').append(section);
    section.hidden=false;el('search').value='';options();el('search').focus();
  }
  function options(){
    const q=el('search').value.trim().toLowerCase();
    const rows=book.episodes.filter(e=>(pick==='first'||!first||e.number>=first.number)&&
      (!q||[e.title,e.number,e.pid].some(v=>String(v).toLowerCase().includes(q))));
    const box=el('options');box.replaceChildren();box.scrollTop=0;
    if(!rows.length)box.append(node('p','일치하는 회차가 없습니다.'));
    let pos=0;
    function more(){
      for(const e of rows.slice(pos,pos+40)){
        const opt=button(epLabel(e),async()=>{
          if(pick==='first')first=e;else last=e;
          pick=null;el('select').hidden=true;el('feedback').textContent='';summarize();
        });
        opt.className='kn-choice';opt.append(node('small',(access[e.access]||'확인 필요')+' · ID '+e.pid));
        opt.setAttribute('aria-current',String(e.pid===(pick==='first'?first:last)?.pid));box.append(opt);
      }
      pos+=40;
      if(pos<rows.length){const b=button('더 보기',()=>{b.remove();more();});box.append(b);}
    }
    more();
  }
  buttons.forEach(b=>b.onclick=()=>{
    ending=b.dataset.end;pick=null;el('select').hidden=true;summarize();
    if(ending==='fixed')picker('last');
  });
  bind('im-add',add);bind('im-cancel',closeEdit);bind('im-ping',ping);
  bind('im-query',()=>edit());bind('im-refresh',()=>oldWork(book.sid)||savedPlan?edit(book.sid,true):edit(null,true));
  bind('im-first',()=>picker('first'));bind('im-last',()=>picker('last'));
  el('url').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();el('query').click();}};
  el('search').oninput=options;
  el('auto').onchange=el('ticket').onchange=showOptions;
  bind('im-stop',async()=>{notice((await call('stop')).msg);await reload();});
  bind('im-remove',async()=>{
    if(!confirm('이미지 등록을 해제할까요? 파일과 이력은 유지됩니다. 기존 방식의 예약은 꺼진 상태로 돌아갑니다.'))return;
    const r=await call('mobile_cancel',book.sid);closeEdit();notice(r.msg);await reload();
  });
  bind('im-save',async()=>{
    if(!el('allow').checked){el('feedback').textContent='선택한 범위의 이미지 저장 허용 여부를 확인하세요.';return;}
    const ticket=el('ticket').checked;
    if(ticket&&!confirm('이 작품에서 실행당 기다무를 최대 1장 사용합니다. 저장할까요?'))return;
    try{
      const plan={sid:book.sid,first:first.pid,last:ending==='latest'?0:ending==='one'?first.pid:last.pid,
        ocr:el('ocr').checked,enabled:el('auto').checked,waitfree:ticket,allow:true};
      const r=await call('mobile_plan',JSON.stringify(plan));
      closeEdit();notice(r.msg);await reload();
    }catch(e){el('feedback').textContent=e.message;}
  });
  reload().then(()=>{
    const id=Number(new URLSearchParams(location.search).get('sid'));
    if(id&&(oldWork(id)||bySid(id)))edit(id);
  }).catch(e=>notice(e.message,true));
  setInterval(()=>{if(!document.hidden&&editor.hidden)reload().catch(e=>notice(e.message,true));},3500);
}
