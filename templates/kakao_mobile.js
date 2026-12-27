{
  const sid=Number(new URLSearchParams(location.search).get('sid'));
  const list=$id('mb-list'), search=$id('mb-search');
  let images=[], matches=[], pos=0, seq=0, url=null, opened=null;
  function close(){
    ++seq;
    if(url)URL.revokeObjectURL(url);
    url=null;
    if(opened){opened.box.remove();opened.trigger.textContent='미리보기';opened=null;}
  }
  async function preview(row,index){
    const id=++seq;
    const {box}=opened;
    box.replaceChildren(node('small','불러오는 중…'));
    if(url)URL.revokeObjectURL(url);
    url=null;
    try{
      const blob=await call('image_preview',row.sid,row.pid,index);
      if(seq!==id)return;
      const img=node('img',undefined,'kn-pre');
      img.alt=row.title+' · '+index+'번째 화면';
      img.onerror=()=>{if(seq===id)box.replaceChildren(node('p','이 화면을 표시할 수 없습니다.','kn-alert'));};
      url=URL.createObjectURL(blob);img.src=url;
      const nav=node('div',undefined,'kn-between');
      const prev=button('이전',()=>preview(row,index-1)),next=button('다음',()=>preview(row,index+1));
      nav.append(prev,node('strong',index+' / '+row.screens),next);
      const edge=button(index===1?'마지막 화면':'첫 화면',()=>preview(row,index===1?row.screens:1));
      edge.className='kn-link';edge.hidden=row.screens<2;
      box.replaceChildren(img,nav,edge);prev.disabled=index===1;next.disabled=index===row.screens;
    }catch(e){if(seq===id)box.replaceChildren(node('p',e.message,'kn-alert'));}
  }
  function more(){
    for(const row of matches.slice(pos,pos+25)){
      const card=node('article',undefined,'kn-card');
      const head=node('div',undefined,'kn-between');
      const trigger=button('미리보기',async()=>{
        const active=opened?.trigger===trigger;close();if(active)return;
        const box=node('div');card.append(box);opened={box,trigger};trigger.textContent='닫기';
        await preview(row,1);
      });
      head.append(node('strong',row.number+' · '+row.title,'kn-work-title'),trigger);
      if(!sid)card.append(node('small',row.series));
      card.append(head,node('div',time(row.saved)+' · '+row.screens+'장'+(row.ocr_saved?' · OCR 완료':''),'kn-meta'));
      if(row.ocr_note)card.append(node('div',row.ocr_note,'kn-alert'));
      if(row.folder)card.append(node('div',row.folder,'kn-filepath'));
      list.append(card);
    }
    pos+=25;$id('mb-more').hidden=pos>=matches.length;
  }
  function filter(){
    close();list.replaceChildren();pos=0;
    const q=search.value.trim().toLowerCase();
    matches=images.filter(r=>!q||[r.title,r.number,r.series,r.sid,r.pid].join(' ').toLowerCase().includes(q));
    $id('mb-count').textContent=matches.length+'회차';
    if(!matches.length)list.append(node('p',q?'검색 결과가 없습니다.':'저장된 이미지가 없습니다.','kn-quiet'));
    more();
  }
  async function load(){
    const data=await call('mobile_shelf');
    images=data.images.filter(r=>!sid||r.sid===sid);
    $id('mb-filter').textContent=sid?(images[0]?.series||'작품 '+sid):'';
    $id('mb-all').hidden=!sid;filter();
  }
  bind('mb-refresh',load);bind('mb-more',more);
  search.oninput=filter;load().catch(e=>notice(e.message,true));
}
