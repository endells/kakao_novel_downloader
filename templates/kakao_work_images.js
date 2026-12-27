// 진행 상태가 갱신돼도 열린 편집기의 선택과 초점을 유지한다.
function imagePanel(card, w, row, busy){
  const plan=w.image_plan, result=w.image_result;
  const summary=node('div',undefined,'kn-image-summary');
  summary.append(node('strong','이미지 '+(w.image_count||0)+'회차'),node('span','OCR '+(w.ocr_count||0)+'회차'));
  if(plan)summary.append(node('span',(plan.ocr?'이미지 + 자동 OCR':'이미지')+' · '+(w.enabled?'자동 대상':'자동 해제'),'kn-pill'));
  card.append(summary);
  card.append(node('div',result?time(result.updated)+' · '+result.message:'','kn-result kn-image-outcome'+(result?.level==='warning'?' kn-warning':'')));
  const panel=node('section',undefined,'kn-img-panel');
  panel.hidden=true;
  const trigger=button('이미지 저장 / OCR',async()=>{
    if(!panel.hidden){panel.hidden=true;trigger.setAttribute('aria-expanded','false');return;}
    panel.hidden=false;trigger.setAttribute('aria-expanded','true');
    if(!panel.loaded)await populate(panel,w);
    else await panel.refreshFiles();
  },!plan);
  trigger.setAttribute('aria-expanded','false');trigger.classList.add('kn-view-only');row.append(trigger);
  if(w.blocked_pid){
    const here=button('중단 회차 이미지 저장',async()=>{
      if(!confirm(w.title+' · 회차 ID '+w.blocked_pid+'\n이미지 저장이 허용된 회차인지 확인하세요. 이 회차만 이미지로 저장하고 OCR로 변환합니다. 이용권을 사용하지 않습니다.'))return;
      const result=await call('mobile_run',JSON.stringify({sid:w.sid,first:w.blocked_pid,last:w.blocked_pid,allow:true,ocr:true}));
      notice(result.msg);await update();
    });
    row.append(here);
  }
  card.append(panel);
  card.refreshPanel=async(next,active)=>{
    const before=card.currentWork;
    card.currentWork=next;
    for(const b of card.querySelectorAll('button:not(.kn-view-only)'))b.disabled=active;
    if(before.image_count!==next.image_count||before.ocr_count!==next.ocr_count||before.ocr_saved!==next.ocr_saved)panel.needsSync=true;
    if(panel.loaded&&!panel.hidden&&!active&&panel.needsSync){
      panel.needsSync=false;
      await panel.refreshFiles();
    }
  };
  card.currentWork=w;
  if(busy)row.querySelectorAll('button:not(.kn-view-only)').forEach(el=>el.disabled=true);
}

async function populate(panel,w,refreshCatalog=false){
  panel.loaded=false;
  panel.replaceChildren(node('p','회차 목록을 불러오는 중입니다.'));
  let data;
  try{data=await call('work_images',w.sid,refreshCatalog?'refresh':'');}
  catch(e){panel.replaceChildren(node('p',e.message,'kn-warning'));return;}
  const sid=w.sid,plan=w.image_plan,eps=data.episodes;
  const first=node('select'),last=node('select'),search=node('input');
  const auto=node('input'),allow=node('input'),waitfree=node('input');
  auto.type=allow.type=waitfree.type='checkbox';auto.checked=plan?!!plan.ocr:true;
  waitfree.checked=!!plan?.waitfree;
  const info=node('p','','kn-help'),message=node('p','','kn-result');
  message.setAttribute('role','status');
  const grid=node('div',undefined,'kn-grid');
  const labeled=(name,control)=>{const l=node('label',name);l.append(control);return l;};
  const option=(control,label)=>{const l=node('label');l.append(control,' '+label);return l;};
  const actions=node('div',undefined,'kn-actions'),files=node('div');
  search.type='text';search.inputMode='numeric';search.placeholder='회차 ID로 한 회차 선택';
  const quick=node('div',undefined,'kn-actions kn-quick');
  function selectRange(a,b){
    first.value=String(a);last.value=b?String(b):'';
    if(!first.value||last.selectedIndex<0){info.textContent='해당 회차가 목록에 없습니다. 회차 목록을 갱신하세요.';return;}
    describe();
  }
  function describe(){
    const ep=eps[first.selectedIndex],n=(last.value?last.selectedIndex:eps.length)-first.selectedIndex;
    info.textContent=ep&&n>0?'선택 '+n+'회차 · 시작 ID '+ep.pid+' · 저장 시 열람권을 다시 확인합니다.':'시작과 종료 순서를 확인하세요.';
    allow.checked=false;
  }
  function choose(){
    const id=search.value.trim(),ep=eps.find(x=>String(x.pid)===id);
    if(!ep){
      first.selectedIndex=-1;allow.checked=false;
      info.textContent='이 작품에 해당 회차 ID가 없습니다. 회차 목록을 갱신하거나 전체 주소로 조회하세요.';return;
    }
    selectRange(ep.pid,ep.pid);
  }
  search.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();choose();}};
  search.oninput=()=>{allow.checked=false;first.selectedIndex=-1;info.textContent='한 회차 선택을 눌러 회차 ID를 확인하세요.';};
  quick.append(search,button('한 회차 선택',choose),button('등록 범위',()=>{search.value='';selectRange(w.start_pid,w.end_pid);}));
  quick.append(button('회차 목록 갱신',()=>populate(panel,w,true)));
  if(w.blocked_pid)quick.append(button('중단 회차 선택',()=>{search.value='';selectRange(w.blocked_pid,w.blocked_pid);}));
  last.add(new Option('최신화까지 계속',''));
  const byId=new Map(data.images.map(r=>[r.pid,r]));
  for(const ep of eps){
    const saved=byId.get(ep.pid);
    const label=ep.number+' · '+ep.title+' ['+(saved?(saved.ocr_saved?'OCR 완료':'이미지 저장됨'):(access[ep.access]||'미확인'))+']';
    first.add(new Option(label,ep.pid));last.add(new Option(label,ep.pid));
  }
  const initial=w.blocked_pid||w.start_pid;
  if(plan)selectRange(plan.first,plan.last);else selectRange(initial,initial);
  first.onchange=()=>{search.value='';last.value=first.value;describe();};
  last.onchange=describe;
  grid.append(labeled('시작 회차',first),labeled('종료 회차',last));
  async function send(command,arg1,arg2){
    try{
      const r=await call(command,arg1,arg2);
      message.textContent=r.msg;message.classList.remove('kn-warning');
      panel.needsSync=true;notice(r.msg);await update();
    }catch(e){message.textContent=e.message;message.classList.add('kn-warning');}
  }
  async function save(cmd){
    if(!first.value||last.selectedIndex<0||(last.value&&last.selectedIndex<=first.selectedIndex)){
      message.textContent='회차 범위를 확인하세요.';return;
    }
    if(!allow.checked){message.textContent='선택한 회차의 이미지 저장 허용 여부를 확인하세요.';return;}
    const scheduled=cmd==='mobile_plan';
    const ticket=waitfree.checked?'잠긴 대상 회차에 실행마다 기다무를 최대 1장 사용합니다.':'기다무를 사용하지 않습니다.';
    if((scheduled||waitfree.checked)&&!confirm(w.title+'\n'+(scheduled?'이 작품의 지금 실행과 자동 확인에 이미지 설정을 적용하고 기존 TXT 실행을 쉽니다.':'선택 범위를 한 번 저장합니다.')+'\n'+ticket+' 계속할까요?'))return;
    await send(cmd,JSON.stringify({sid,first:first.value,last:last.value,allow:true,ocr:auto.checked,waitfree:waitfree.checked}));
  }
  actions.append(button('선택 범위 지금 저장',()=>save('mobile_run'),true),
                 button(plan?'이미지 설정 변경':'이미지 자동 저장 설정',()=>save('mobile_plan')));
  if(plan)actions.append(button('기존 TXT 방식으로 복귀',async()=>{
    if(confirm('이미지 설정을 해제하면 기존 TXT 설정과 기다무 사용 여부가 다시 적용됩니다. 계속할까요?'))await send('mobile_cancel',sid);
  }));
  const savedSection=node('div',undefined,'kn-img-files');
  const display=images=>{
    files.replaceChildren();
    if(!images.length){files.append(node('p','저장한 이미지가 없습니다.','kn-help'));return;}
    const updated=new Map(images.map(i=>[i.pid,i]));
    for(const [idx,ep] of eps.entries()){
      const saved=updated.get(ep.pid);
      if(!saved)continue;
      const text=ep.number+' · '+ep.title+' ['+(saved.ocr_saved?'OCR 완료':'이미지 저장됨')+']';
      if(first.options[idx].text!==text){first.options[idx].text=text;last.options[idx+1].text=text;}
    }
    const pending=images.filter(i=>!i.ocr_saved).length;
    if(pending)files.append(button('미변환 '+pending+'회차 OCR 실행',()=>send('work_ocr',sid)));
    const list=node('div',undefined,'kn-image-list');
    for(const entry of images){
      const line=node('div',undefined,'kn-image-record');
      const txt=node('div');
      txt.append(node('strong',entry.title),node('div',entry.screens+'장 · '+time(entry.saved)+(entry.ocr_saved?' · OCR 완료':' · OCR 대기'),'kn-help'),
                 node('div',entry.folder,'kn-path'));
      if(entry.ocr_note)txt.append(node('div',entry.ocr_note,'kn-warning'));
      const ocr=button(entry.ocr_saved?'OCR 다시 실행':'OCR → TXT',async()=>{
        if(entry.ocr_saved&&!confirm('이 회차의 OCR을 다시 실행할까요?'))return;
        await send('mobile_ocr',sid,entry.pid);
      });
      line.append(txt,ocr);list.append(line);
    }
    files.append(list);
  };
  panel.refreshFiles=async()=>display((await call('work_images',sid)).images);
  const refresh=button('저장 내역 갱신',panel.refreshFiles);
  const header=node('div',undefined,'kn-actions');
  header.append(node('strong','NAS에 저장된 회차'),refresh);
  savedSection.append(header,files);
  panel.replaceChildren(node('strong','이미지 저장 범위'),quick,grid,info,
    option(auto,'저장 직후 한글 OCR로 TXT 만들기'),
    option(waitfree,'이미지 저장 시 기다무 사용'),
    node('p','충전된 기다무를 작품당 한 번 실행할 때 최대 1장 사용합니다. 유료 이용권과 캐시는 쓰지 않습니다.','kn-help'),
    option(allow,'선택한 회차의 이미지 저장이 허용됨을 확인했습니다.'),
    actions,message,node('p','PNG와 CBZ를 NAS에 저장합니다. 한 번만 저장하면 기존 예약 설정이 유지됩니다. 자동 실행은 전체 스케줄과 작품별 자동 대상이 켜져 있어야 합니다.','kn-help'),
    savedSection);
  display(data.images);panel.loaded=true;
}
