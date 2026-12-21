import * as research from '/assets/research.js';
import {showClaudeResearch} from '/assets/claude-research.js';
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = {view:'library', projects:[], projectId:'', papers:[], paper:null, page:1, results:[], analysis:null, ideas:[], experiments:[], drafts:{}, zooms:{}, libraryPapers:[], categories:[], libFilter:{category:''}, viewer:null, readerGeneration:0, selectionText:'', progressTimer:null, pageText:null, translationRun:null};
let lastRoutedHash = location.hash;
const names = {library:'내 서재',search:'논문 찾기',categories:'분야',overview:'프로젝트 개요',analysis:'분석과 비교',ideas:'아이디어',experiments:'실험','claude-research':'Claude 연구·승인',...research.VIEW_NAMES};
// Context object for research.js: it uses these helpers and never imports app.js.
function researchContext(){return {api,post,esc,$,$$,notify,error,modal,heading,empty,state,names,paperTitle,openPaper:(id,page)=>openPaper(id,page),gotoPage:n=>gotoPage(n),currentPaperId:()=>state.paper?.id??null,refreshLibrary,refreshCategories,refreshProjects,navigate:view=>{if(state.paper)import('/assets/pdf-viewer.js').then(v=>v.closePdfViewer()).catch(()=>{});state.view=view;state.paper=null;return render()}}}
const TRANSLATE_LABELS = {available:'이 기기에서 바로 번역할 수 있습니다.',downloadable:'번역 모델을 처음 한 번 내려받아야 합니다. 번역을 누르면 내려받기가 시작됩니다.',downloading:'번역 모델을 내려받는 중입니다. 완료된 뒤 다시 번역하세요.',unavailable:'이 기기에서는 영어에서 한국어로 번역할 수 없습니다.',unsupported:'Chrome 138 이상 또는 지원되는 Edge에서 열어 주세요.',timeout:'이 브라우저는 번역 기능에 응답하지 않습니다. 앱 안의 미리보기 창 등 일부 브라우저는 기기 내 번역 모델을 받지 못합니다. 일반 Chrome 138 이상에서 열어 주세요.'};
let translation = null;
import('/assets/translate.js').then(module => { translation = module; refreshTranslationStatus().catch(() => {}); }).catch(() => { translation = null; const el = $('#translate-availability'); if (el) el.textContent = '번역 기능을 불러오지 못했습니다. 페이지를 새로고침하세요.'; });
$('#menu-toggle').onclick = () => { const open = $('.sidebar').classList.toggle('nav-open'); $('#menu-toggle').setAttribute('aria-expanded', String(open)); };
$('#selection-translate').onclick = () => translateSelectionNow();
$('#content').addEventListener('click',e=>{const pdf=e.target.closest('[data-fetch-pdf]');if(pdf){fetchResultPdf(Number(pdf.dataset.fetchPdf),pdf);return}const open=e.target.closest('[data-open-result]');if(open){const item=state.results[Number(open.dataset.openResult)];if(item?.library_id)openPaper(item.library_id).catch(error)}});
document.addEventListener('pointerdown', e => { if (!e.target.closest?.('#selection-translate')) { const button = $('#selection-translate'); if (button) button.hidden = true; } });

async function api(path, options={}) {
  let response;
  try { if (options.method && !['GET','HEAD'].includes(options.method.toUpperCase())) options.headers = {...options.headers, 'X-EasyResearch':'1'}; response = await fetch(path, options); } catch { throw new Error('서버에 연결할 수 없습니다. 앱 서버가 실행 중인지 확인하세요.'); }
  const type = response.headers.get('content-type') || '';
  const value = type.includes('application/json') ? await response.json() : await response.text();
  if (!response.ok) { const err = new Error(typeof value === 'object' ? (typeof value.detail === 'string' ? value.detail : (typeof value.detail?.message === 'string' ? value.detail.message : JSON.stringify(value.detail || value))) : (value || `오류 ${response.status}`)); err.status = response.status; throw err; }
  return value;
}
const post = (url, data) => api(url, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
function notify(message, kind='notice') { const html=message ? `<div class="notice ${kind==='notice'?'':kind}">${esc(message)}</div>` : ''; $('#message').innerHTML=html; const target=$('#modal-error'); if(target) target.innerHTML=html; }
function error(e) { notify(e instanceof Error ? e.message : String(e), 'error'); }
function modal(html) { $('#modal-content').innerHTML = `<div class="modal-inner"><div id="modal-error" role="alert"></div>${html}</div>`; $('#modal').showModal(); $('.close',$('#modal')).onclick=()=>$('#modal').close(); }
function heading(title, description, action='') { return `<div class="page-head"><div><p class="eyebrow">${esc(state.projects.find(p=>p.id===state.projectId)?.name || 'YOUR RESEARCH SPACE')}</p><h1>${title}</h1><p>${description}</p></div>${action}</div>`; }
function empty(title, desc, icon='◇') { return `<div class="empty"><div class="empty-icon">${icon}</div><strong>${title}</strong>${desc}</div>`; }
function needProject() { if (state.projectId) return false; $('#content').innerHTML=heading(names[state.view], '프로젝트를 선택해 연구 자료를 관리하세요.')+`<div class="card">${empty('프로젝트가 필요합니다','왼쪽에서 프로젝트를 선택하거나 새로 만드세요.','▦')}</div>`; return true; }
function syncProjects(){ const select=$('#project-select'); select.innerHTML='<option value="">프로젝트 선택</option>'+state.projects.map(p=>`<option value="${esc(p.id)}">${esc(p.name)}</option>`).join(''); select.value=state.projectId; $('#project-label').textContent=state.projects.find(p=>p.id===state.projectId)?.name || '프로젝트를 선택하세요'; $('#edit-project').disabled=!state.projectId;$('#delete-project').disabled=!state.projectId; }
async function refreshProjects() { state.projects=await api('/api/projects'); if (!Array.isArray(state.projects)) throw new Error('프로젝트 응답 형식을 확인할 수 없습니다.'); if (!state.projectId) state.projectId=localStorage.getItem('easyresearch-project')||''; if (state.projectId && !state.projects.some(p=>p.id===state.projectId)) state.projectId=''; syncProjects(); }
async function refreshPapers() { state.papers = state.projectId ? await api(`/api/papers?project_id=${encodeURIComponent(state.projectId)}`) : []; if (!Array.isArray(state.papers)) throw new Error('논문 목록 응답 형식을 확인할 수 없습니다.'); }
function paperTitle(p){ return p.title || p.filename || '제목 없음'; }
function paperAuthors(p){ return Array.isArray(p.authors) ? (p.authors.join(', ') || '저자 미입력') : (p.authors || p.author || '저자 미입력'); }
const statusLabel = s => ({to_read:'읽을 예정',reading:'읽는 중',read:'읽음',on_hold:'보류'}[s] || '보관 중');
function paperRow(p){return `<div class="paper-row"><div><button class="paper-title" data-paper="${esc(p.id)}">${esc(paperTitle(p))}</button><span class="paper-meta">${esc(paperAuthors(p))}${p.year?` · ${esc(p.year)}`:''}</span></div><div><span class="pill">${esc(statusLabel(p.reading_status))}</span></div><span class="section-caption">${p.doi ? `DOI ${esc(p.doi)}` : '내 보관함'}</span></div>`;}
function setActiveNav(view){$$('.nav').forEach(b=>{const active=b.dataset.view===view;b.classList.toggle('active',active);if(active)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current')});const crumb=$('#crumb');if(crumb)crumb.textContent=names[view]||''}
function closeMobileNavigation({restoreFocus=false}={}){
  if(!window.matchMedia('(max-width: 760px)').matches)return false;
  const sidebar=$('.sidebar'),toggle=$('#menu-toggle');
  if(!sidebar.classList.contains('nav-open'))return false;
  sidebar.classList.remove('nav-open');
  toggle.setAttribute('aria-expanded','false');
  if(restoreFocus)toggle.focus({preventScroll:true});
  return true;
}
function readProgress(p){if(!p||!p.page_count||(!p.last_opened_at&&!p.last_page))return 0;return Math.min(100,Math.round(((Number(p.last_page)||0)+1)/p.page_count*100))}
function matchedText(c){if(Array.isArray(c.matched)&&c.matched.length)return `일치 키워드: ${c.matched.join(', ')}`;return c.source==='openalex'?'OpenAlex 주제 기준':'규칙 분류'}
function paperCardHtml(p){
  const pct=readProgress(p);
  const cats=(p.categories||[]).filter(c=>c.status!=='rejected').map(c=>`<span class="chip ${c.status==='confirmed'?'confirmed':'suggested'}" title="${esc(matchedText(c))}">${esc(c.name)}</span>`).join('');
  const projects=(p.projects||[]).map(x=>`<span class="badge" title="연결된 프로젝트">${esc(x.name)}</span>`).join('');
  const progress=p.page_count?`<div class="progress-row"><div class="progress" role="progressbar" aria-label="읽은 진행률" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><span style="width:${pct}%"></span></div><span class="section-caption">${pct}%</span></div>`:`<span class="section-caption">${p.file_id?'페이지 정보 없음':'PDF 없음'}</span>`;
  return `<article class="paper-card"><div class="paper-card-main"><button class="paper-title" data-paper="${esc(p.id)}">${esc(paperTitle(p))}</button><span class="paper-meta">${esc(paperAuthors(p))}${p.year?` · ${esc(p.year)}`:''}${p.doi?` · DOI ${esc(p.doi)}`:''}</span>${cats?`<div class="chip-row">${cats}</div>`:''}${projects?`<div class="badge-row">${projects}</div>`:''}</div><div class="paper-card-side"><span class="pill s-${esc(p.reading_status||'to_read')}">${esc(statusLabel(p.reading_status))}</span>${progress}</div></article>`;
}
async function refreshLibrary(){
  const data=await api('/api/library/papers');
  const list=Array.isArray(data)?data:data?.papers;
  if(!Array.isArray(list))throw new Error('서재 응답 형식을 확인할 수 없습니다.');
  state.libraryPapers=list;
  return list;
}
async function refreshCategories(){
  const data=await api('/api/categories');
  const list=Array.isArray(data)?data:data?.categories;
  if(!Array.isArray(list))throw new Error('분야 응답 형식을 확인할 수 없습니다.');
  state.categories=list;
  return list;
}
function findPaper(id){return state.libraryPapers.find(p=>String(p.id)===String(id))||state.papers.find(p=>String(p.id)===String(id))||null}
async function reloadLibraryPaper(id){await refreshLibrary();return findPaper(id)}
function updateCachedPaper(id,patch){for(const p of [findPaper(id),state.paper]){if(p&&String(p.id)===String(id))Object.assign(p,patch)}}
function renderLibrary(){
  const list=$('#paper-list');if(!list)return;
  const q=($('#library-filter')?.value||'').trim().toLowerCase(),status=$('#library-status')?.value||'',sort=$('#library-sort')?.value||'recent';
  if(state.libFilter.category&&!['__none__'].includes(state.libFilter.category)&&!state.categories.some(c=>c.id===state.libFilter.category))state.libFilter.category='';
  const cat=state.libFilter.category||'';
  const all=state.libraryPapers;
  const active=c=>c.status!=='rejected';
  const hasCategory=p=>(p.categories||[]).some(active);
  const counts=new Map();
  for(const p of all)for(const c of p.categories||[])if(active(c))counts.set(c.id,(counts.get(c.id)||0)+1);
  const uncategorized=all.filter(p=>!hasCategory(p)).length;
  const chip=(id,label,n)=>`<button type="button" class="chip chip-button" data-cat="${esc(id)}" aria-pressed="${cat===id}">${esc(label)} <span>${n}</span></button>`;
  const chips=$('#category-chips');
  if(chips)chips.innerHTML=chip('','전체',all.length)+state.categories.map(c=>chip(c.id,c.name,counts.get(c.id)||0)).join('')+(uncategorized?chip('__none__','미분류',uncategorized):'');
  const rows=all.filter(p=>{
    if(q&&![paperTitle(p),paperAuthors(p),p.doi||'',p.title||''].join(' ').toLowerCase().includes(q))return false;
    if(status&&(p.reading_status||'to_read')!==status)return false;
    if(cat==='__none__')return !hasCategory(p);
    if(cat)return (p.categories||[]).some(c=>c.id===cat&&active(c));
    return true;
  });
  const opened=p=>Date.parse(p.last_opened_at||'')||0;
  const added=p=>Date.parse(p.added_at||p.created_at||'')||0;
  if(sort==='added')rows.sort((a,b)=>added(b)-added(a));
  else if(sort==='title')rows.sort((a,b)=>paperTitle(a).localeCompare(paperTitle(b),'ko'));
  else if(sort==='year')rows.sort((a,b)=>(Number(b.year)||0)-(Number(a.year)||0));
  else rows.sort((a,b)=>opened(b)-opened(a)||added(b)-added(a));
  const count=$('#library-count');if(count)count.textContent=`${rows.length} / ${all.length}편`;
  const strip=$('#continue-strip');
  const recent=all.filter(p=>p.last_opened_at).sort((a,b)=>opened(b)-opened(a)).slice(0,6);
  if(strip){
    strip.hidden=!!(q||status||cat)||!recent.length;
    strip.innerHTML=recent.length?`<h2 class="section-title">계속 읽기</h2><div class="continue-list">${recent.map(p=>{const pct=readProgress(p);return `<div class="continue-card"><button class="paper-title" data-paper="${esc(p.id)}">${esc(paperTitle(p))}</button><span class="paper-meta">${esc(paperAuthors(p))}</span>${p.page_count?`<div class="progress-row"><div class="progress"><span style="width:${pct}%"></span></div><span class="section-caption">${Number(p.last_page||0)+1}/${p.page_count}쪽</span></div>`:''}</div>`}).join('')}</div>`:'';
  }
  list.innerHTML=rows.length?`<div class="paper-grid">${rows.map(p=>paperCardHtml(p)).join('')}</div>`:empty(all.length?'조건에 맞는 논문이 없습니다':'서재가 비어 있습니다',all.length?'검색어나 필터를 바꿔 보세요.':'PDF를 추가하거나 논문 정보를 직접 입력해 시작하세요.','⌕');
}
async function showLibrary(){
  if(!state.paper)clearPaperHash();
  setActiveNav('library');
  $('#content').innerHTML=heading('내 서재','프로젝트와 상관없이 모든 논문을 모으고, 읽고, 분야별로 정리합니다.',`<div class="toolbar"><button class="secondary" id="manual-paper">논문 정보 입력</button><button class="secondary" id="classify-all">전체 다시 분류</button><button class="primary" id="upload-open">＋ PDF 추가</button></div>`)+
    `<section id="continue-strip" class="continue-strip" hidden></section>`+
    `<div class="library-tools"><label class="sr-only" for="library-filter">서재 검색</label><input id="library-filter" type="search" placeholder="제목, 저자, DOI로 서재 검색" aria-label="서재 검색"><label class="sr-only" for="library-status">읽기 상태</label><select id="library-status" aria-label="읽기 상태"><option value="">모든 읽기 상태</option><option value="to_read">읽을 예정</option><option value="reading">읽는 중</option><option value="read">읽음</option><option value="on_hold">보류</option></select><label class="sr-only" for="library-sort">정렬</label><select id="library-sort" aria-label="정렬"><option value="recent">최근 읽은 순</option><option value="added">추가한 순</option><option value="title">제목순</option><option value="year">연도 최신순</option></select><span id="library-count" class="section-caption count"></span></div>`+
    `<div id="category-chips" class="chip-filters" aria-label="분야 필터"></div><div id="paper-list" aria-live="polite"><p class="help">서재를 불러오는 중입니다.</p></div>`;
  $('#upload-open').onclick=()=>uploadDialog();
  $('#manual-paper').onclick=()=>manualPaperDialog();
  $('#classify-all').onclick=()=>classifyAll().catch(error);
  $('#library-filter').oninput=()=>renderLibrary();
  $('#library-status').onchange=()=>renderLibrary();
  $('#library-sort').onchange=()=>renderLibrary();
  $('#category-chips').onclick=e=>{const b=e.target.closest('[data-cat]');if(!b)return;state.libFilter.category=b.dataset.cat;renderLibrary()};
  try{await Promise.all([refreshLibrary(),refreshCategories()])}catch(err){const list=$('#paper-list');if(list)list.innerHTML=empty('서재를 불러오지 못했습니다',esc(err.message),'!');return}
  renderLibrary();
}
async function classifyAll(){
  const r=await post('/api/library/classify',{});
  await refreshLibrary();
  try{await refreshCategories()}catch{}
  if($('#category-list'))await loadCategoryList();
  if($('#paper-list'))renderLibrary();
  notify(`서재 전체를 다시 분류했습니다${r&&r.classified!=null?` (${r.classified}편)`:''}. 새 제안은 점선으로 표시되며 확정하거나 제외할 수 있습니다.`);
}
function showOverview(){
  if(needProject())return;
  $('#content').innerHTML=heading('프로젝트 개요','이 프로젝트에 연결된 논문과 기록을 확인합니다. 논문 정보와 읽기 상태는 서재와 공유됩니다.',`<div class="toolbar"><label class="sr-only" for="export-format">내보내기 형식</label><select id="export-format"><option value="markdown">Markdown</option><option value="bibtex">BibTeX</option><option value="json">JSON</option><option value="csl-json">CSL-JSON (Zotero)</option><option value="annotations">주석 JSON-LD (W3C)</option><option value="obsidian">Obsidian 노트 ZIP</option></select><button class="secondary" id="export-project">내보내기</button></div>`)+
    `<section class="card card-pad"><h2 class="section-title">이 프로젝트의 논문 (${state.papers.length}편)</h2>${state.papers.length?`<div class="paper-grid">${state.papers.map(p=>paperCardHtml(p)).join('')}</div>`:empty('연결된 논문이 없습니다','서재에서 논문을 열고 정보 탭의 "프로젝트에 추가"를 사용하세요.','◎')}</section>`;
  $('#export-project').onclick=()=>{const format=$('#export-format').value,route={'csl-json':'export/csl-json',annotations:'export/annotations',obsidian:'export/obsidian'}[format],base=`/api/projects/${encodeURIComponent(state.projectId)}`;location.href=route?`${base}/${route}`:`${base}/export?format=${encodeURIComponent(format)}`};
  $('#content').insertAdjacentHTML('beforeend',`<section class="card card-pad" style="margin-top:18px"><h2 class="section-title">기록과 PDF 본문 검색</h2><p class="help">현재 프로젝트의 논문 정보, 프로젝트별 메모, 공통 발췌와 추출된 페이지를 검색합니다. OCR과 추출되지 않은 페이지는 결과가 빠질 수 있습니다.</p><form id="local-search-form" class="toolbar"><label class="sr-only" for="local-search-input">검색어</label><input id="local-search-input" type="search" required maxlength="200" placeholder="메모, 발췌 또는 본문 검색"><button class="secondary">검색</button></form><div id="local-search-results" aria-live="polite"></div></section>`);
  let localSerial=0,localQuery='',localProject='',localNext=null,localResults=[],localLoading=false;
  async function loadLocalResults(offset,serial){const target=$('#local-search-results');if(!target||localLoading)return;localLoading=true;try{const data=await api(`/api/projects/${encodeURIComponent(localProject)}/library-search?q=${encodeURIComponent(localQuery)}&offset=${offset}`);if(!target.isConnected||serial!==localSerial||state.projectId!==localProject)return;localResults.push(...data.results);localNext=data.next_offset;const labels={metadata:'논문 정보',project_note:'프로젝트 메모',evidence:'공통 발췌',page:'추출된 본문',ocr:'OCR 결과'};target.innerHTML=`<p class="help">${esc(data.notice||'')} · ${localResults.length} / ${Number(data.total)}개 표시. 검색 중 기록이 변경되면 다시 검색하세요.</p>`+(localResults.length?localResults.map(x=>`<div class="evidence"><button data-local-paper="${esc(x.paper_id)}" ${Number.isInteger(x.page_index)?`data-local-page="${x.page_index+1}"`:''}>${esc(x.title)}${Number.isInteger(x.page_index)?` · 파일 ${x.page_index+1}쪽`:''} ↗</button><span class="section-caption">${esc(labels[x.kind]||x.kind)} · ${x.scope==='project'?'현재 프로젝트':'공통 기록'}</span><p>${esc(x.snippet||'')}</p></div>`).join(''):'<p>일치하는 결과가 없습니다.</p>')+(localNext!==null&&localNext!==undefined?'<button class="secondary" type="button" data-local-more>결과 더 보기</button>':'')}catch(err){if(target.isConnected&&serial===localSerial&&state.projectId===localProject){if(offset===0)target.textContent=`검색하지 못했습니다: ${err.message}`;else notify(`결과를 더 불러오지 못했습니다: ${err.message}`,'error')}}finally{localLoading=false}}
  $('#local-search-form').onsubmit=async e=>{e.preventDefault();const query=$('#local-search-input').value.trim();if(!query||localLoading)return;localQuery=query;localProject=state.projectId;localResults=[];localNext=null;const serial=++localSerial;$('#local-search-results').textContent='검색 중입니다.';await loadLocalResults(0,serial)};
  $('#local-search-results').onclick=e=>{const more=e.target.closest('[data-local-more]');if(more&&localNext!==null){loadLocalResults(localNext,localSerial);return}const button=e.target.closest('[data-local-paper]');if(button)openPaper(button.dataset.localPaper,button.dataset.localPage?Number(button.dataset.localPage):null).catch(error)};
}

function importActionLabel(result){return ({created_paper:'새 논문으로 등록됨',linked_existing:'기존 논문을 이 프로젝트에 연결함',already_linked:'이 프로젝트에 이미 연결됨',attached_pdf:'선택한 논문에 PDF를 연결함',already_attached:'선택한 논문에 같은 PDF가 이미 연결됨'})[result.import_action]||(result.duplicate?'같은 파일이 이미 있음':'등록 완료')}
function manualPaperDialog(){const projectId=state.projectId;modal(`<div class="modal-head"><h2>논문 정보 직접 입력</h2><button class="close" aria-label="닫기">×</button></div><p class="help">PDF 없이 먼저 보관할 수 있습니다. 등록 후 논문 화면에서 PDF를 연결하고 중복 후보를 확인할 수 있습니다.</p><form id="manual-paper-form"><div class="form-group"><label class="label" for="manual-title">제목</label><input id="manual-title" required maxlength="500"></div><div class="form-group"><label class="label" for="manual-authors">저자 · 한 줄에 한 명</label><textarea id="manual-authors" rows="3"></textarea></div><div class="form-group"><label class="label" for="manual-year">연도</label><input id="manual-year" type="number" min="1" max="9999"></div><div class="form-group"><label class="label" for="manual-doi">DOI</label><input id="manual-doi"></div><button class="primary" type="submit">보관함에 추가</button></form>`);const form=$('#manual-paper-form'),dialog=$('#modal'),close=$('.close',dialog);let busy=false;close.onclick=()=>{if(!busy)dialog.close()};dialog.oncancel=e=>{if(busy)e.preventDefault()};form.onsubmit=async e=>{e.preventDefault();const btn=$('button[type=submit]',form),fields=$$('input,textarea',form),payload={title:$('#manual-title',form).value.trim(),authors:$('#manual-authors',form).value.split('\n').map(x=>x.trim()).filter(Boolean),year:$('#manual-year',form).value?Number($('#manual-year',form).value):null,doi:$('#manual-doi',form).value.trim()||null};busy=true;btn.disabled=true;fields.forEach(x=>x.disabled=true);try{const result=await post('/api/papers',payload);dialog.close();notify('논문 정보를 보관했습니다. 중복 후보를 확인할 수 있습니다.');if(state.view==='library'){try{await refreshLibrary();await openPaper(result.id)}catch(err){notify('논문은 저장됐지만 화면을 갱신하지 못했습니다. 보관함을 다시 열어 주세요.','error')}}}catch(err){error(err)}finally{busy=false;btn.disabled=false;fields.forEach(x=>x.disabled=false)}}}
function uploadDialog(paperId=null,projectId=null){
  modal(`<div class="modal-head"><h2>PDF 추가</h2><button class="close" aria-label="닫기">×</button></div><p class="help">원본 파일을 보관함에 등록합니다. 파일마다 등록·중복·오류 결과를 확인할 수 있습니다.</p><form id="upload-form"><div class="form-group"><label class="label" for="pdf-file">PDF 파일${paperId?'':' (여러 개 선택 가능)'}</label><input id="pdf-file" name="file" type="file" accept="application/pdf,.pdf" ${paperId?'':'multiple'} required></div><div id="upload-results" aria-live="polite"></div><div class="actions"><button type="button" class="secondary cancel">닫기</button><button class="primary" type="submit">등록하기</button></div></form>`);
  const form=$('#upload-form'),results=$('#upload-results',form),dialog=$('#modal');let busy=false;$('.cancel').onclick=()=>{if(!busy)dialog.close()};$('.close',dialog).onclick=()=>{if(!busy)dialog.close()};dialog.oncancel=e=>{if(busy)e.preventDefault()};
  form.onsubmit=async e=>{e.preventDefault();const btn=$('button[type=submit]',form),input=$('#pdf-file',form),files=Array.from(input.files);if(!files.length)return;busy=true;btn.disabled=true;input.disabled=true;results.innerHTML='';
    for(const file of files){const row=document.createElement('p');row.textContent=`${file.name}: 등록 중`;results.append(row);const data=new FormData();data.append('file',file);if(projectId)data.append('project_id',projectId);if(paperId)data.append('paper_id',paperId);try{const r=await api('/api/papers/import',{method:'POST',body:data});row.textContent=`${file.name}: ${importActionLabel(r)}`;}catch(err){row.textContent=`${file.name}: 등록 실패 · ${err.message}`;}}
    try{await refreshLibrary();await refreshPapers();}catch(err){error(err)}busy=false;btn.disabled=false;input.disabled=false;input.value='';notify('파일별 등록 결과를 확인하세요.');
  };
  dialog.addEventListener('close',()=>{dialog.oncancel=null;if(state.view==='library'){if(paperId&&state.paper?.id===paperId){refreshLibrary().then(()=>{const updated=findPaper(paperId);if(updated){state.paper=updated;renderReader().catch(error)}}).catch(error)}else if(!state.paper)showLibrary()}},{once:true});
}
async function openPaper(id, page=null){
  let paper=findPaper(id);
  if(!paper){try{await refreshLibrary()}catch{}paper=findPaper(id)}
  if(!paper){error('논문을 찾을 수 없습니다.');return}
  state.paper=paper;
  state.view='library';
  setActiveNav('library');
  state.page=page??(Number(paper.last_page||0)+1);
  await renderReader();
}

async function renderReader(preferredOcrJobId=null){
  const p=state.paper;const n=state.page;const readerGeneration=state.readerGeneration=(state.readerGeneration||0)+1;
  clearTimeout(state.progressTimer);state.viewer=null;state.pageText=null;
  setPaperHash(p.id,n);
  const zoom=state.zooms[p.id]||1;
  const hasPdf=!!p.file_id;
  const viewerHtml=hasPdf?`<div id="pdf-viewer" class="pdf-viewer" role="region" aria-label="원본 PDF">PDF를 불러오는 중입니다.</div>`:`<div id="pdf-viewer" class="pdf-viewer"><div class="pdf-empty"><div>${empty('연결된 PDF가 없습니다','PDF를 연결하면 원문을 읽고 페이지에 기록할 수 있습니다. 논문 정보, 읽기 상태와 분야는 지금도 관리할 수 있습니다.','▤')}<div class="actions" style="justify-content:center"><button class="primary" id="attach-pdf">PDF 연결</button></div></div></div></div>`;
  $('#content').innerHTML=heading(esc(paperTitle(p)),`${esc(paperAuthors(p))}${p.year?` · ${esc(p.year)}`:''}`,`<button class="secondary" id="back-library">← 서재로</button>`)+
  `<div class="reader"><section class="pdf-pane"><div class="pdf-toolbar">`+
  `<button class="secondary icon-btn" id="prev-page" aria-label="이전 페이지" ${!hasPdf||n<=1?'disabled':''}>‹</button>`+
  `<label class="sr-only" for="page-number">파일 페이지</label><input type="number" id="page-number" class="page-input" min="1" ${p.page_count?`max="${p.page_count}"`:''} value="${n}" ${hasPdf?'':'disabled'}>`+
  `<span class="section-caption" id="page-total">/ ${p.page_count?`${p.page_count}쪽`:'?'}</span>`+
  `<button class="secondary" id="go-page" ${hasPdf?'':'disabled'}>이동</button>`+
  `<button class="secondary icon-btn" id="next-page" aria-label="다음 페이지" ${!hasPdf||(p.page_count&&n>=p.page_count)?'disabled':''}>›</button>`+
  `<span class="spacer"></span>`+
  `<button class="secondary icon-btn" id="zoom-out" aria-label="축소" ${hasPdf?'':'disabled'}>−</button><span class="section-caption" id="zoom-label" style="min-width:44px;text-align:center">${Math.round(zoom*100)}%</span><button class="secondary icon-btn" id="zoom-in" aria-label="확대" ${hasPdf?'':'disabled'}>＋</button>`+
  `<button class="ghost" id="panel-toggle" type="button" aria-expanded="true">패널 접기</button></div>`+
  viewerHtml+
  (hasPdf?`<p class="help" style="padding:8px 12px">표시되지 않으면 <a href="/api/papers/${encodeURIComponent(p.id)}/file#page=${n}" target="_blank" rel="noopener">원본을 새 탭에서 열기</a> · 단축키 ? · ←/→ 페이지 이동</p>`:'')+
  `</section><aside class="side-panel" aria-label="논문 도구"><div class="tabs" role="tablist"><button class="tab active" role="tab" aria-selected="true" data-tab="record">기록</button><button class="tab" role="tab" aria-selected="false" data-tab="translate">번역</button><button class="tab" role="tab" aria-selected="false" data-tab="info">정보</button></div>`+
  `<section class="tab-panel" data-panel="record" id="tab-record">`+
  `<h2 class="section-title">원문에 기록</h2><p class="help">표시된 페이지에서 글을 선택하면 발췌와 파일 페이지가 입력됩니다. 스캔 문서는 문구 없이 페이지 메모를 남길 수 있습니다.</p>`+
  `<form id="evidence-form"><div class="form-group"><label class="label" for="evidence-page">저장할 파일 페이지 번호</label><input id="evidence-page" type="number" min="1" ${p.page_count?`max="${p.page_count}"`:''} placeholder="원본에서 확인 후 입력" required></div><div class="form-group"><label class="label" for="quote">원문 발췌 <span class="muted">선택</span></label><textarea id="quote" rows="3" placeholder="원문에서 확인한 문구를 붙여 넣으세요"></textarea></div><div class="form-group"><label class="label" for="note">내 메모</label><textarea id="note" rows="3" placeholder="중요한 이유, 질문 또는 해석을 적어보세요"></textarea></div><label class="check-item"><input id="verify-original" type="checkbox"> 이 발췌를 원본 PDF에서 직접 확인했습니다.</label><div class="actions"><button class="primary" type="submit">기록 저장</button></div></form>`+
  `<div class="info-block"><h2 class="section-title">앱에서 선택한 페이지의 추출 결과</h2><div id="page-text" class="help">불러오는 중...</div><div class="actions start"><button class="secondary" id="refresh-page">상태 새로고침</button></div><div class="toolbar" style="margin:0"><label for="ocr-language" class="section-caption">OCR 언어</label><select id="ocr-language"><option value="ko">한국어</option><option value="en">영어</option><option value="ja">일본어</option><option value="zh-Hans">중국어 간체</option><option value="zh-Hant">중국어 번체</option></select><button class="secondary" id="page-ocr">이 페이지 OCR 요청</button><button class="secondary" id="ocr-history" type="button">이전 OCR 결과</button></div><div id="ocr-history-list" aria-live="polite"></div><p class="help">선택한 언어가 Windows에 설치되어 있어야 합니다. 결과는 원문과 대조해야 합니다.</p></div>`+
  `<div class="info-block"><h2 class="section-title">저장된 근거와 메모</h2><div id="evidence-list" class="help">불러오는 중...</div></div>`+
  `</section>`+
  `<section class="tab-panel" data-panel="translate" id="tab-translate" hidden>`+
  `<div class="notice"><strong>기기 내 번역 · 원문과 대조하세요</strong><br><span id="translate-availability">번역 기능을 확인하는 중입니다.</span></div>`+
  `<p class="help">번역문은 화면에만 표시되며 저장되지 않습니다. 번역은 원문 근거를 대체하지 않습니다. PDF에서 글을 선택하면 나타나는 "번역" 버튼으로도 번역할 수 있습니다.</p>`+
  `<div class="actions start"><button class="secondary" id="translate-page" type="button" ${hasPdf?'':'disabled'}>이 페이지 번역</button><button class="ghost" id="translate-cancel" type="button" hidden>중단</button></div>`+
  `<p id="translate-status" class="help" aria-live="polite"></p><div id="translate-selection-result"></div><div id="translate-page-result" class="stack-list"></div>`+
  `</section>`+
  `<section class="tab-panel" data-panel="info" id="tab-info" hidden>`+
  `<section id="paper-profile" class="info-block" aria-label="논문 정리"></section><div class="info-block"><h3>논문 정보</h3><p class="help">${esc(paperAuthors(p))}${p.year?` · ${esc(p.year)}`:''}${p.doi?`<br>DOI ${esc(p.doi)}`:''}</p><div class="actions start"><button class="secondary" id="edit-metadata">논문 정보 수정</button><button class="ghost" id="edit-title">제목 수정</button></div></div>`+
  `<div class="info-block"><label class="label" for="reading-status">읽기 상태 <span class="muted">· 전체 서재 공통</span></label><select id="reading-status" style="max-width:240px"><option value="to_read">읽을 예정</option><option value="reading">읽는 중</option><option value="read">읽음</option><option value="on_hold">보류</option></select></div>`+
  `<div class="info-block"><h3>분야</h3><p class="help">규칙 분류 결과입니다. 확정하거나 제외할 수 있으며, 제외한 분야는 다시 분류해도 나타나지 않습니다.</p><div id="paper-categories"></div><div class="actions start"><button class="secondary" id="classify-paper">분류 다시 실행</button></div></div>`+
  `<div class="info-block"><h3>OpenAlex 주제</h3><div id="paper-topics"></div><div class="actions start"><button class="secondary" id="fetch-topics">OpenAlex 주제 가져오기</button></div><p class="help">DOI 또는 제목으로 OpenAlex에서 찾아 저장합니다. 이때 검색어가 외부 서비스로 전송됩니다.</p></div>`+
  `<div class="info-block"><h3>프로젝트 연결</h3><div id="paper-projects"></div><div class="toolbar" style="margin:0"><label class="sr-only" for="add-project-select">추가할 프로젝트</label><select id="add-project-select" style="flex:1;min-width:160px"></select><button class="secondary" id="add-project-link">프로젝트에 추가</button></div><div class="actions start"><button class="ghost" id="unlink-paper" hidden>현재 프로젝트에서 제외</button></div></div>`+
  `<div class="info-block"><h3>관리</h3><div class="actions start"><button class="secondary" id="duplicates">중복 후보 확인</button>${hasPdf?'<button class="secondary" id="pdf-versions">다른 PDF 버전</button>':''}<button class="danger" id="trash-paper">논문 휴지통으로 이동</button></div></div>`+
  `</section></aside></div>`;
$('#verify-original').parentElement.insertAdjacentHTML('beforebegin','<div class=\"form-group\"><label class=\"label\" for=\"capture-method\">발췌 출처</label><select id=\"capture-method\"><option value=\"manual\">직접 입력 또는 붙여넣기</option><option value=\"pdf_selection\">PDF 화면에서 선택</option><option value=\"ocr\">OCR 결과에서 가져옴</option></select><p class=\"help\">OCR 출처는 해당 페이지의 저장된 OCR 결과와 대조합니다.</p></div>');$('#evidence-form').insertAdjacentHTML('afterbegin','<div id="evidence-draft-recovery" hidden><label for="evidence-draft-list">이전 창의 임시 기록</label> <select id="evidence-draft-list"></select> <button class="secondary" type="button" id="evidence-draft-recover">불러오기</button> <button class="secondary" type="button" id="evidence-draft-delete">선택한 임시 기록 삭제</button><p class="help">기록을 이 창에 복사하며 기존 임시 기록은 유지됩니다. 다른 창에서 사용하는 임시 기록은 삭제하지 마세요.</p></div>');restoreEvidenceDraft(p.id);$('#evidence-form').insertAdjacentHTML('afterbegin','<p class=\"help\" id=\"draft-info\">저장 전 기록은 이 브라우저에 임시 보관됩니다. 저장하면 임시본은 삭제되며 앱 백업에는 포함되지 않습니다.</p>');$('#evidence-form').addEventListener('input',e=>{if(e.target.id==='quote'||e.target.id==='evidence-page'){$('#verify-original').checked=false;e.currentTarget.dataset.prefix='';e.currentTarget.dataset.suffix='';e.currentTarget.dataset.ocrSourceJobId='';if(e.target.id==='quote')$('#capture-method').value='manual'}if(e.target.id==='capture-method'){e.currentTarget.dataset.prefix='';e.currentTarget.dataset.suffix='';e.currentTarget.dataset.ocrSourceJobId=e.target.value==='ocr'?e.currentTarget.dataset.ocrJobId||'':''}saveEvidenceDraft(p.id)});  $('#back-library').onclick=()=>{import('/assets/pdf-viewer.js').then(v=>v.closePdfViewer()).catch(()=>{});state.paper=null;state.viewer=null;render().catch(error)};
  if(!hasPdf){
    $('#evidence-form').querySelectorAll('input, textarea, select, button').forEach(control=>{control.disabled=true});
    $('#evidence-form').insertAdjacentHTML('beforeend','<p class="help">PDF 연결 후 발췌와 페이지 메모를 저장할 수 있습니다. 임시 기록은 보존됩니다.</p>');
    ['refresh-page','ocr-language','page-ocr','ocr-history'].forEach(id=>{const control=$(`#${id}`);if(control)control.disabled=true});
    $('#page-text').textContent='PDF를 연결하면 페이지 추출 상태와 OCR 결과가 여기에 표시됩니다.';
  }
  $('#edit-title').onclick=()=>editTitle(p);
  if($('#attach-pdf'))$('#attach-pdf').onclick=()=>uploadDialog(p.id);
  $('#prev-page').onclick=()=>gotoPage(state.page-1);
  $('#next-page').onclick=()=>gotoPage(state.page+1);
  $('#go-page').onclick=()=>{const v=Number($('#page-number').value);if(Number.isInteger(v)&&v>=1&&(!p.page_count||v<=p.page_count))gotoPage(v);else notify('문서 범위 안의 페이지 번호를 입력하세요.','error')};
  $('#page-number').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();$('#go-page').click()}};
  $('#zoom-out').onclick=()=>setReaderZoom(p.id,(state.zooms[p.id]||1)-.25);
  $('#zoom-in').onclick=()=>setReaderZoom(p.id,(state.zooms[p.id]||1)+.25);
  $('#panel-toggle').onclick=()=>{const collapsed=$('.reader').classList.toggle('side-collapsed');$('#panel-toggle').textContent=collapsed?'패널 열기':'패널 접기';$('#panel-toggle').setAttribute('aria-expanded',String(!collapsed))};
  $('.side-panel .tabs').onclick=e=>{const b=e.target.closest('[data-tab]');if(b)switchReaderTab(b.dataset.tab)};
  $('#translate-page').onclick=()=>translateCurrentPage().catch(error);
  setupPaperActions(p).catch(error);research.renderPaperProfileSection($('#paper-profile'),p,researchContext()).catch(error);
$('#evidence-form').onsubmit=async e=>{e.preventDefault();const quote=$('#quote').value.trim(),note=$('#note').value.trim(),evidencePage=Number($('#evidence-page').value);if(!Number.isInteger(evidencePage)||evidencePage<1||(p.page_count&&evidencePage>p.page_count)){notify('원본을 확인하고 유효한 파일 페이지 번호를 입력하세요.','error');return}if(!quote&&!note){notify('원문 발췌나 메모를 입력하세요.','error');return}const form=e.target;if($('#capture-method',form).value==='ocr'&&!canSaveOcrDraft(form,evidencePage,n)){notify('해당 페이지의 현재 OCR 결과를 확인하고 발췌 출처에서 OCR을 다시 선택하세요.','error');return}const projectId=state.projectId,draftSnapshot=state.drafts[draftKey(p.id,projectId)],btn=$('button[type=submit]',form);btn.disabled=true;const fields=$$('input,textarea,select,button',form);fields.forEach(x=>x.disabled=true);try{await post(`/api/papers/${encodeURIComponent(p.id)}/evidence`,{page_index:evidencePage-1,quote,note,prefix:form.dataset.prefix||'',suffix:form.dataset.suffix||'',ocr_job_id:$('#capture-method',form).value==='ocr'?form.dataset.ocrSourceJobId:null,capture_method:$('#capture-method',form).value,verified_with_original:$('#verify-original',form).checked});$('#quote',form).value='';$('#note',form).value='';$('#evidence-page',form).value='';$('#verify-original',form).checked=false;$('#capture-method',form).value='manual';form.dataset.prefix='';form.dataset.suffix='';form.dataset.ocrSourceJobId='';if(state.drafts[draftKey(p.id,projectId)]===draftSnapshot)clearEvidenceDraft(p.id,projectId);notify('근거가 저장되었습니다.');if(state.paper?.id===p.id&&state.projectId===projectId)await loadEvidence(p.id)}catch(err){error(err)}finally{btn.disabled=false;fields.forEach(x=>x.disabled=false)}};
if(p.file_id)openReaderViewer(p,n,readerGeneration).catch(err=>{const target=$('#pdf-viewer');if(target&&isCurrentReader(p.id,readerGeneration))target.textContent='PDF 뷰어를 불러오지 못했습니다: '+err.message});$('#refresh-page').onclick=()=>renderReader();$('#ocr-language').value=state.ocrLanguage||'ko';$('#ocr-language').onchange=e=>{state.ocrLanguage=e.target.value};if(state.ocrPending?.[`${p.id}:${n-1}`]){$('#ocr-language').disabled=true;$('#page-ocr').disabled=true}$('#page-ocr').onclick=()=>runOcr(p.id,n-1,$('#ocr-language').value);$('#ocr-history').onclick=()=>loadOcrHistory(p.id,n-1);if(hasPdf)try{const data=await api(`/api/papers/${encodeURIComponent(p.id)}/pages/${n-1}`);if(preferredOcrJobId){const selected=await api(`/api/ocr-results/${encodeURIComponent(preferredOcrJobId)}`);if(selected.paper_id!==p.id||selected.page_index!==n-1)throw Error('OCR 결과의 페이지가 다릅니다.');data.ocr=selected}if(state.readerGeneration!==readerGeneration||state.paper?.id!==p.id||state.page!==n||!$('#page-text'))return;state.pageText={key:`${p.id}:${n-1}`,text:data.text||''};$('#evidence-form').dataset.ocrJobId=data.ocr?.job_id||'';$('#page-text').innerHTML=`<p>상태: ${esc(({pending:'처리 대기 또는 진행 중',extracted:'텍스트 추출 완료',no_text:'텍스트 없음 · 스캔 여부를 원문에서 확인',failed:'추출 실패',error:'추출 오류'}[data.status]) || data.status || '알 수 없음')}${data.label?` · 페이지 라벨 ${esc(data.label)}`:''}</p>${data.text?`<details><summary>추출된 텍스트 보기</summary><p class="text-output">${esc(data.text)}</p></details>`:(data.status==='pending'?'<p>추출 결과를 기다리고 있습니다. 새로고침으로 상태를 확인하세요.</p>':'<p>추출 텍스트가 없습니다. 원본을 확인하고 페이지 메모를 남길 수 있습니다.</p>')}${data.ocr?`<p>OCR · ${esc(data.ocr.language)} · 원문 확인 필요</p><details><summary>OCR 결과 보기</summary><p class="text-output">${esc(data.ocr.text||'')}</p></details>`:''}`;if(data.extraction_details){const d=data.extraction_details;$('#page-text').insertAdjacentHTML('beforeend','<p class=\"help\">파서: '+esc(d.parser_version||'미상')+' · 이미지: '+esc(d.image_count??'미상')+'개</p>'+(d.warnings?.length?'<p class=\"help\">추출 확인 필요: '+esc(d.warnings.map(extractionWarning).join(' '))+' · 원본 페이지에서 확인하세요.</p>':''))}}catch(err){if(state.readerGeneration===readerGeneration&&state.paper?.id===p.id&&state.page===n&&$('#page-text'))$('#page-text').textContent=`페이지 상태를 불러오지 못했습니다: ${err.message}`};if(hasPdf)try{const jobs=await api('/api/jobs');const job=jobs.find(x=>x.target_id===p.id&&x.kind==='pdf_extract');if(job&&state.readerGeneration===readerGeneration&&state.paper?.id===p.id&&state.page===n&&$('#page-text'))$('#page-text').insertAdjacentHTML('beforeend',`<p>추출 작업: ${esc(job.status)}${job.error?` · ${esc(job.error)}`:''}</p>`)}catch{} await loadEvidence(p.id);
}
function setPaperHash(paperId,page){try{history.replaceState(null,'',`${location.pathname}${location.search}#/paper/${encodeURIComponent(paperId)}?page=${Number(page)}`)}catch{}}

function clearPaperHash(){try{if(/^#\/paper\//.test(location.hash))history.replaceState(null,'',location.pathname+location.search)}catch{}}
// Each loaded document gets a unique key, even when a browser tab is duplicated.
// Older drafts remain available for explicit recovery after a reload or crash.
const evidenceDraftSession = crypto.randomUUID();
function draftBaseKey(id,projectId=state.projectId){return `easyresearch-draft:${state.workspaceScope||'unavailable'}:${encodeURIComponent(projectId)}:${encodeURIComponent(id)}`}
function draftKey(id,projectId=state.projectId){return `${draftBaseKey(id,projectId)}:draft:${evidenceDraftSession}`}
function canSaveOcrDraft(form, evidencePage, visiblePage){return evidencePage===visiblePage&&!!form.dataset.ocrSourceJobId&&form.dataset.ocrSourceJobId===form.dataset.ocrJobId}
function saveEvidenceDraft(id){const form=$('#evidence-form');if(!form)return;const draft={page:$('#evidence-page').value,quote:$('#quote').value,note:$('#note').value,verified:$('#verify-original').checked,method:$('#capture-method').value,prefix:form.dataset.prefix||'',suffix:form.dataset.suffix||'',ocrSourceJobId:form.dataset.ocrSourceJobId||''};state.drafts[draftKey(id)]=draft;try{if(!state.workspaceScope)throw Error('workspace unavailable');localStorage.setItem(draftKey(id),JSON.stringify(draft))}catch{const info=$('#draft-info');if(info)info.textContent='이 브라우저에 임시 저장할 수 없습니다. 앱을 닫기 전에 저장해 주세요.'}}
function clearEvidenceDraft(id,projectId=state.projectId){delete state.drafts[draftKey(id,projectId)];try{localStorage.removeItem(draftKey(id,projectId))}catch{}}
function applyEvidenceDraft(draft){if(!draft||typeof draft!=='object')return;const form=$('#evidence-form');$('#evidence-page').value=String(draft.page||'');$('#quote').value=String(draft.quote||'');$('#note').value=String(draft.note||'');$('#verify-original').checked=draft.verified===true;$('#capture-method').value=['manual','pdf_selection','ocr'].includes(draft.method)?draft.method:'manual';form.dataset.prefix=String(draft.prefix||'');form.dataset.suffix=String(draft.suffix||'');form.dataset.ocrSourceJobId=String(draft.ocrSourceJobId||'')}
function restoreEvidenceDraft(id){let draft=state.drafts[draftKey(id)];if(!draft){try{const stored=localStorage.getItem(draftKey(id));if(stored)draft=JSON.parse(stored)}catch{}}if(draft)applyEvidenceDraft(draft);const recovery=$('#evidence-draft-recovery'),list=$('#evidence-draft-list');if(!recovery||!list||!state.workspaceScope)return;try{const base=draftBaseKey(id);for(let i=0;i<localStorage.length;i++){const key=localStorage.key(i);if(key!==base&&!(key?.startsWith(`${base}:draft:`)&&key!==draftKey(id)))continue;try{const old=JSON.parse(localStorage.getItem(key));if(!old||typeof old!=='object')continue;const option=document.createElement('option');option.value=key;option.textContent=`${old.page?`${old.page}쪽 · `:''}${String(old.quote||old.note||'(빈 기록)').replace(/\s+/g,' ').slice(0,60)}`;list.append(option)}catch{}}if(list.options.length)recovery.hidden=false;$('#evidence-draft-recover').onclick=()=>{try{const old=JSON.parse(localStorage.getItem(list.value));if(!old||typeof old!=='object')throw Error('임시 기록을 찾을 수 없습니다.');applyEvidenceDraft(old);saveEvidenceDraft(id);recovery.hidden=true;notify('선택한 임시 기록을 이 창으로 복사했습니다. 기존 임시 기록은 유지됩니다.')}catch(err){error(err)}};$('#evidence-draft-delete').onclick=()=>{const key=list.value;if(!key||!confirm('선택한 임시 기록을 삭제할까요? 이 기록을 사용 중인 다른 창이 있는지 확인하세요.'))return;try{localStorage.removeItem(key);const selected=[...list.options].find(x=>x.value===key);if(selected)selected.remove();if(!list.options.length)recovery.hidden=true;notify('선택한 임시 기록을 삭제했습니다.')}catch(err){error(err)}}}catch{}}
function captureLabel(x){return ({manual:'직접 입력',pdf_selection:'PDF에서 선택',ocr:'OCR에서 가져옴',legacy_unknown:'이전 기록 · 출처 미상'})[x]||'출처 미상'}
function ocrErrorLabel(code){return ({language_unavailable:'선택한 OCR 언어가 Windows에 설치되어 있지 않습니다.',language_mismatch:'요청한 언어와 실제 인식 언어가 다릅니다.',page_mismatch:'요청한 페이지와 결과 페이지가 다릅니다.',adapter_unavailable:'Windows OCR 또는 페이지 변환 도구를 사용할 수 없습니다.',adapter_timeout:'OCR 처리 시간이 초과되었습니다.',adapter_failed:'OCR 처리에 실패했습니다.',page_out_of_range:'페이지가 PDF 범위를 벗어났습니다.',missing_file:'원본 PDF를 찾을 수 없습니다.',invalid_pdf:'PDF 파일을 열 수 없습니다.',encrypted:'암호화된 PDF는 처리할 수 없습니다.'})[code]||'OCR 처리에 실패했습니다. 원본과 설치 상태를 확인하세요.'}
async function loadOcrHistory(paperId,pageIndex){const target=$('#ocr-history-list');if(!target)return;target.textContent='OCR 결과 목록을 불러오는 중입니다.';try{const data=await api(`/api/papers/${encodeURIComponent(paperId)}/pages/${pageIndex}/ocr-results`);if(!target.isConnected||state.paper?.id!==paperId||state.page!==pageIndex+1)return;target.innerHTML=(data.results.length?data.results.map(x=>`<button type="button" class="secondary" data-history-ocr="${esc(x.job_id)}">${esc(x.language)} · ${esc(x.created_at||'시간 미상')} 결과 보기</button>`).join(''):'<p class="help">이 페이지에 저장된 OCR 결과가 없습니다.</p>')+(data.truncated?'<p class="help">최근 결과 200개만 표시합니다.</p>':'');target.onclick=e=>{const button=e.target.closest('[data-history-ocr]');if(button&&state.paper?.id===paperId&&state.page===pageIndex+1)renderReader(button.dataset.historyOcr)}}catch(err){if(target.isConnected&&state.paper?.id===paperId&&state.page===pageIndex+1)target.textContent=`OCR 결과 목록을 불러오지 못했습니다: ${err.message}`}}
function extractionWarning(w){return ({'Text extraction found no text on a page containing images; OCR may help.':'이미지는 있지만 추출된 글자가 없습니다. OCR이 도움이 될 수 있습니다.','No extractable text was found; this page may be blank or need OCR.':'추출된 글자가 없습니다. 빈 페이지이거나 OCR이 필요할 수 있습니다.','This page has image resources; text may include an unverified OCR layer. Compare it with the original.':'이미지가 포함되어 있어 추출된 글자를 원문과 대조해야 합니다.','Some characters may be corrupted; check the original page.':'일부 글자가 깨졌을 수 있습니다.','Some characters use private font mappings; check symbols against the original page.':'일부 글꼴의 문자나 기호를 원문과 비교해야 합니다.','Non-printing control characters were found; check the original page.':'출력되지 않는 제어 문자가 포함되어 있습니다.','Reading order, tables and equations have not been verified.':'읽기 순서와 표·수식은 검증되지 않았습니다.','Text extraction failed for this page; the original may still be readable.':'페이지 글자 추출에 실패했습니다. PDF 원본은 읽을 수 있을 수 있습니다.'})[w]||'추출 과정에서 확인이 필요한 항목이 있습니다.'}
// A duplicated browser tab can inherit sessionStorage. Hold a browser lock for
// the document's lifetime so duplicated tabs cannot share one draft key.
async function projectNoteTabId(){
  if(state.noteTabIdPromise)return state.noteTabIdPromise;
  state.noteTabIdPromise=(async()=>{
    const sessionKey='easyresearch-note-tab';let previous=null;
    try{previous=sessionStorage.getItem(sessionKey)}catch{}
    let candidate=previous||crypto.randomUUID();
    if(navigator.locks?.request){
      const claim=async id=>{let resolve;const acquired=new Promise(r=>resolve=r);try{navigator.locks.request(`easyresearch-note-tab:${id}`,{ifAvailable:true},async lock=>{resolve(!!lock);if(lock)await new Promise(()=>{})}).catch(()=>resolve(false))}catch{resolve(false)}return acquired};
      if(!await claim(candidate)){candidate=crypto.randomUUID();if(!await claim(candidate))candidate=crypto.randomUUID()}
    }else candidate=crypto.randomUUID();
    try{sessionStorage.setItem(sessionKey,candidate)}catch{}
    return candidate;
  })();return state.noteTabIdPromise;
}
function renderTopics(list){const el=$('#paper-topics');if(!el)return;const items=Array.isArray(list)?list:[];el.innerHTML=items.length?`<div class="chip-row">${items.map(t=>`<span class="chip" title="${esc(t.subfield||t.field||'')}">${esc(t.name||t.topic_id||'주제')}</span>`).join('')}</div>`:'<p class="help">아직 가져온 OpenAlex 주제가 없습니다.</p>'}
function renderPaperCategories(p){
  const el=$('#paper-categories');if(!el)return;
  const cats=p.categories||[];
  el.innerHTML=cats.length?cats.map(c=>{
    const id=esc(c.id);
    const confirm=`<button class="ghost" data-cat-status="confirmed" data-cat-id="${id}">✓ 확정</button>`;
    const reject=`<button class="ghost" data-cat-status="rejected" data-cat-id="${id}">✕ 제외</button>`;
    const actions=c.status==='rejected'?confirm:(c.status==='confirmed'?reject:confirm+reject);
    const caption=c.status==='confirmed'?'확정됨':c.status==='rejected'?'제외됨':`추천 · ${esc(matchedText(c))}`;
    return `<div class="cat-row"><span class="chip ${c.status==='confirmed'?'confirmed':'suggested'}">${esc(c.name)}</span>${actions}<span class="section-caption">${caption}</span></div>`;
  }).join(''):'<p class="help">아직 분류된 분야가 없습니다. 분야 키워드와 제목·초록을 바탕으로 자동 분류합니다.</p>';
}
function renderPaperProjects(p){
  const el=$('#paper-projects');if(!el)return;
  const linked=p.projects||[];
  el.innerHTML=linked.length?linked.map(x=>`<div class="cat-row"><span class="badge">${esc(x.name)}</span>${x.id===state.projectId?'<span class="section-caption">현재 프로젝트</span>':''}<button class="ghost" data-unlink-project="${esc(x.id)}">연결 해제</button></div>`).join(''):'<p class="help">어떤 프로젝트에도 연결되지 않았습니다. 서재에는 그대로 남습니다.</p>';
  const select=$('#add-project-select');
  if(select){const free=state.projects.filter(x=>!linked.some(l=>l.id===x.id));select.innerHTML=free.length?free.map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join(''):'<option value="">추가할 프로젝트가 없습니다</option>';select.disabled=!free.length}
}
function renderPaperInfo(p){
  renderPaperCategories(p);renderPaperProjects(p);renderTopics(p.topics||[]);
  const reading=$('#reading-status');if(reading)reading.value=p.reading_status||'to_read';
  const unlink=$('#unlink-paper');if(unlink)unlink.hidden=!(state.projectId&&(p.projects||[]).some(x=>x.id===state.projectId));
}
async function refreshPaperInfo(p){const fresh=await reloadLibraryPaper(p.id);if(fresh&&fresh!==p)Object.assign(p,fresh);if(state.paper?.id===p.id)renderPaperInfo(p)}
function wirePaperInfo(p,projectId,linked){
  const reading=$('#reading-status');
  if(reading)reading.onchange=async e=>{const previous=p.reading_status||'to_read',value=e.target.value;try{await patchPaper(p.id,{reading_status:value});p.reading_status=value;updateCachedPaper(p.id,{reading_status:value});notify('읽기 상태를 저장했습니다. 모든 프로젝트와 서재에 공통으로 적용됩니다.')}catch(err){e.target.value=previous;error(err)}};
  $('#edit-metadata').onclick=()=>editMetadata(p);
  $('#duplicates').onclick=()=>showDuplicates(p).catch(error);
  if($('#pdf-versions'))$('#pdf-versions').onclick=()=>showVersions(p).catch(error);
  $('#unlink-paper').onclick=async()=>{if(!state.projectId||!confirm('이 프로젝트에서 논문을 제외하고 연결을 휴지통으로 이동할까요? 다른 프로젝트와 원본 PDF, 공통 기록은 유지됩니다.'))return;try{await api(`/api/projects/${encodeURIComponent(state.projectId)}/papers/${encodeURIComponent(p.id)}`,{method:'DELETE'});notify('프로젝트 연결을 휴지통으로 이동했습니다.');await refreshPaperInfo(p);await renderReader()}catch(err){error(err)}};
  $('#trash-paper').onclick=async()=>{try{const impact=await api(`/api/papers/${encodeURIComponent(p.id)}/impact`);const names=(impact.projects||[]).map(x=>x.name).join(', ')||'없음';if(!confirm(`논문을 전체 서재의 휴지통으로 이동할까요?\n연결 프로젝트: ${names}\n근거 ${impact.evidence_count}개가 함께 숨겨지며 복구할 수 있습니다. 원본 PDF와 기록은 삭제하지 않습니다.`))return;await api(`/api/papers/${encodeURIComponent(p.id)}`,{method:'DELETE'});state.paper=null;await refreshLibrary().catch(()=>{});await showLibrary();notify('논문을 휴지통으로 이동했습니다.')}catch(err){error(err)}};
  $('#classify-paper').onclick=async()=>{try{await post(`/api/papers/${encodeURIComponent(p.id)}/classify`,{});await refreshPaperInfo(p);notify('분야를 다시 분류했습니다. 새 제안은 점선으로 표시됩니다.')}catch(err){error(err)}};
  $('#fetch-topics').onclick=async e=>{const btn=e.currentTarget;btn.disabled=true;notify('OpenAlex에서 주제를 찾는 중입니다. 검색어(DOI 또는 제목)가 외부 서비스로 전송됩니다.');try{const r=await post(`/api/papers/${encodeURIComponent(p.id)}/topics/fetch`,{});const topics=Array.isArray(r)?r:(r?.topics||[]);p.topics=topics;renderTopics(topics);notify(topics.length?'OpenAlex 주제를 저장했습니다.':'OpenAlex에서 일치하는 주제를 찾지 못했습니다.')}catch(err){error(err)}finally{btn.disabled=false}};
  $('#paper-categories').onclick=async e=>{const b=e.target.closest('[data-cat-status]');if(!b)return;b.disabled=true;try{await api(`/api/papers/${encodeURIComponent(p.id)}/categories/${encodeURIComponent(b.dataset.catId)}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({status:b.dataset.catStatus})});await refreshPaperInfo(p);notify(b.dataset.catStatus==='confirmed'?'분야를 확정했습니다.':'분야를 제외했습니다. 다시 분류해도 나타나지 않습니다.')}catch(err){error(err);b.disabled=false}};
  $('#paper-projects').onclick=async e=>{const b=e.target.closest('[data-unlink-project]');if(!b)return;const pid=b.dataset.unlinkProject,name=state.projects.find(x=>x.id===pid)?.name||'';if(!confirm(`「${name}」 프로젝트에서 이 논문 연결을 휴지통으로 이동할까요? 원본 PDF와 기록은 유지되며 휴지통에서 복구할 수 있습니다.`))return;b.disabled=true;try{await api(`/api/projects/${encodeURIComponent(pid)}/papers/${encodeURIComponent(p.id)}`,{method:'DELETE'});await refreshPaperInfo(p);if(pid===state.projectId)await renderReader();notify('프로젝트 연결을 해제했습니다.')}catch(err){error(err);b.disabled=false}};
  $('#add-project-link').onclick=async()=>{const pid=$('#add-project-select').value;if(!pid){notify('추가할 프로젝트를 선택하세요.','error');return}try{await post(`/api/projects/${encodeURIComponent(pid)}/papers/${encodeURIComponent(p.id)}/link`,{});await refreshPaperInfo(p);if(pid===state.projectId)await renderReader();notify('프로젝트에 추가했습니다.')}catch(err){error(err)}};
  renderPaperInfo(p);
}
function isCurrentReader(paperId,generation){return state.readerGeneration===generation&&state.paper?.id===paperId}
function scheduleProgressSave(p,page){
  clearTimeout(state.progressTimer);
  state.progressTimer=setTimeout(async()=>{try{await patchPaper(p.id,{last_page:page-1});updateCachedPaper(p.id,{last_page:page-1,last_opened_at:new Date().toISOString()})}catch(err){notify(`읽은 위치를 저장하지 못했습니다: ${err.message}`,'error')}},600);
}
function gotoPage(n){
  const p=state.paper;if(!state.viewer||!p)return;
  const max=p.page_count||Infinity;
  const target=Math.max(1,Math.min(max,Math.trunc(Number(n))||1));
  const reduce=window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  state.viewer.scrollToPage(target,{behavior:reduce?'auto':'smooth'});
}
function setReaderZoom(paperId,zoom){
  const value=Math.round(Math.min(2,Math.max(.5,zoom))*100)/100;
  state.zooms[paperId]=value;
  state.viewer?.setZoom(value);
  const label=$('#zoom-label');if(label)label.textContent=`${Math.round(value*100)}%`;
}
function updateNavButtons(){
  const p=state.paper,prev=$('#prev-page'),next=$('#next-page');
  if(!p||!p.file_id||!prev||!next)return;
  prev.disabled=state.page<=1;
  next.disabled=!!(p.page_count&&state.page>=p.page_count);
}
function showSelectionButton(text){
  state.selectionText=text;
  const button=$('#selection-translate');if(!button)return;
  let rect=null;
  try{const sel=window.getSelection?.();rect=sel&&sel.rangeCount?sel.getRangeAt(0).getBoundingClientRect():null}catch{}
  if(!rect||(!rect.width&&!rect.height))return;
  button.style.left=`${Math.max(8,Math.min(window.innerWidth-120,rect.left+rect.width/2-40))}px`;
  button.style.top=`${Math.max(8,rect.top-44)}px`;
  button.hidden=false;
}
function switchReaderTab(name){
  $$('.side-panel .tab').forEach(b=>{const on=b.dataset.tab===name;b.classList.toggle('active',on);b.setAttribute('aria-selected',String(on))});
  $$('.tab-panel').forEach(panel=>{panel.hidden=panel.dataset.panel!==name});
  if(name==='translate')refreshTranslationStatus().catch(()=>{});
}
async function refreshTranslationStatus(){
  const el=$('#translate-availability');if(!el)return;
  if(!translation){el.textContent='번역 기능을 준비하는 중입니다.';return}
  const status=await translation.translatorAvailability('en','ko');
  const current=$('#translate-availability');if(current)current.textContent=TRANSLATE_LABELS[status]||TRANSLATE_LABELS.unavailable;
}
function translateSelectionNow(){
  // Called synchronously from the click handler: no await before translateText so Chrome can accept user activation for a model download.
  const text=(state.selectionText||'').trim();
  const button=$('#selection-translate');if(button)button.hidden=true;
  switchReaderTab('translate');
  const out=$('#translate-selection-result');if(!out)return;
  if(!text){out.innerHTML='<p class="help">번역할 글을 PDF에서 선택하세요.</p>';return}
  if(!translation){out.innerHTML='<p class="notice error">번역 기능을 불러오지 못했습니다. Chrome 138 이상 또는 지원되는 Edge에서 열어 주세요.</p>';return}
  out.innerHTML=`<div class="translate-pair"><div><p class="label">원문</p><p class="text-output">${esc(text)}</p></div><div><p class="label">번역 <span class="section-caption">기기 내 번역 · 원문과 대조하세요</span></p><p id="translate-selection-output" class="text-output muted">번역하는 중입니다...</p></div></div>`;
  const target=$('#translate-selection-output');
  translation.translateText(text,{source:'en',target:'ko',onProgress:value=>{if(target?.isConnected)target.textContent=`번역 모델을 내려받는 중입니다${typeof value==='number'?` (${Math.round(value*100)}%)`:''}...`}})
    .then(result=>{if(target?.isConnected){target.textContent=result;target.classList.remove('muted')}})
    .catch(err=>{if(target?.isConnected)target.innerHTML=`<span class="notice error">${esc(err?.message||'번역하지 못했습니다.')}</span>`});
}
async function translateCurrentPage(){
  const p=state.paper;if(!p||!p.file_id)return;
  const out=$('#translate-page-result'),status=$('#translate-status'),btn=$('#translate-page'),cancel=$('#translate-cancel');
  if(!out||!status||!btn||!cancel)return;
  const pageIndex=state.page-1,key=`${p.id}:${pageIndex}`;
  const run={cancelled:false};
  if(state.translationRun)state.translationRun.cancelled=true;
  state.translationRun=run;
  out.innerHTML='';
  if(!translation){status.innerHTML=`<span class="notice error">번역 기능을 불러오지 못했습니다. Chrome 138 이상 또는 지원되는 Edge에서 열어 주세요.</span>`;return}
  btn.disabled=true;cancel.hidden=false;
  cancel.onclick=()=>{run.cancelled=true;cancel.hidden=true;status.textContent='중단을 요청했습니다. 진행 중인 문단이 끝나면 멈춥니다.'};
  try{
    status.textContent='페이지 글을 확인하는 중입니다.';
    let text;
    if(state.pageText&&state.pageText.key===key)text=state.pageText.text;
    else{const data=await api(`/api/papers/${encodeURIComponent(p.id)}/pages/${pageIndex}`);text=data.text||''}
    // PDF text rarely keeps blank lines between paragraphs, so a whole page can
    // arrive as one block. Group sentences into ~600-character pieces so the
    // original and translation stay readable side by side.
    const paragraphs=translation.normalizePdfText(text).split(/\n\s*\n/).map(x=>x.replace(/\s*\n\s*/g,' ').trim()).filter(Boolean).flatMap(block=>{if(block.length<=700)return [block];const parts=[];let cur='';for(const s of block.match(/[^.!?]+[.!?]+(?:\s+|$)|[^.!?]+$/g)||[block]){if(cur&&(cur+s).length>600){parts.push(cur.trim());cur=''}cur+=s}if(cur.trim())parts.push(cur.trim());return parts});
    if(!paragraphs.length){status.textContent='이 페이지에서 번역할 글을 추출하지 못했습니다. 스캔 문서라면 OCR을 먼저 실행하세요.';return}
    for(let i=0;i<paragraphs.length;i++){
      if(run.cancelled)break;
      status.textContent=`${i+1} / ${paragraphs.length} 문단 번역 중`;
      const row=document.createElement('div');row.className='translate-row';
      row.innerHTML=`<div class="translate-pair"><div><p class="label">원문 ${i+1}</p><p class="text-output">${esc(paragraphs[i])}</p></div><div><p class="label">번역</p><p class="text-output translated muted">번역하는 중입니다...</p></div></div>`;
      out.append(row);
      const target=row.querySelector('.translated');
      try{const result=await translation.translateText(paragraphs[i],{source:'en',target:'ko'});target.textContent=result;target.classList.remove('muted')}
      catch(err){target.innerHTML=`<span class="notice error">${esc(err?.message||'번역하지 못했습니다.')}</span>`;status.textContent='번역을 멈췄습니다. 오류를 확인한 뒤 다시 시도하세요.';return}
    }
    status.textContent=run.cancelled?'중단했습니다. 번역된 문단은 화면에만 남습니다.':`완료 · ${paragraphs.length}개 문단. 기기 내 번역이며 저장되지 않습니다. 원문과 대조하세요.`;
  }catch(err){status.innerHTML=`<span class="notice error">${esc(err?.message||'페이지 글을 불러오지 못했습니다.')}</span>`}
  finally{if(state.translationRun===run){btn.disabled=false;cancel.hidden=true;cancel.onclick=null}refreshTranslationStatus().catch(()=>{})}
}
async function openReaderViewer(p,n,generation){
  if(!$('#pdf-viewer'))return;
  const viewer=await import('/assets/pdf-viewer.js');
  if(!isCurrentReader(p.id,generation))return;
  const controller=await viewer.renderPdfDocument($('#pdf-viewer'),p.id,{
    startPage:n,
    zoom:state.zooms[p.id]||1,
    onReady({pageCount}){
      if(!isCurrentReader(p.id,generation))return;
      p.page_count=pageCount;
      const total=$('#page-total');if(total)total.textContent=`/ ${pageCount}쪽`;
      const input=$('#page-number');if(input)input.max=pageCount;
      const evidence=$('#evidence-page');if(evidence)evidence.max=pageCount;
      updateNavButtons();
    },
    onPageChange(page){
      if(!isCurrentReader(p.id,generation))return;
      state.page=page;
      const input=$('#page-number');if(input)input.value=page;
      updateNavButtons();
      setPaperHash(p.id,page);
      scheduleProgressSave(p,page);
    },
    onSelection(text,page,context){
      if(!isCurrentReader(p.id,generation)||$('#quote')?.disabled)return;
      if(text.length>20000){notify('선택한 발췌가 너무 깁니다. 20,000자 이하로 선택하세요.','error');return}
      $('#quote').value=text;$('#evidence-page').value=page;
      $('#evidence-form').dataset.prefix=context?.prefix||'';$('#evidence-form').dataset.suffix=context?.suffix||'';
      $('#verify-original').checked=false;$('#capture-method').value='pdf_selection';$('#evidence-form').dataset.ocrSourceJobId='';
      saveEvidenceDraft(p.id);
      showSelectionButton(text);
      notify('선택한 발췌와 페이지를 입력했습니다. 원문과 내용을 확인해 저장하세요. 번역은 떠 있는 "번역" 버튼을 누르세요.');
    }
  });
  if(controller&&isCurrentReader(p.id,generation))state.viewer=controller;
}

async function setupPaperActions(p){
  const projectId=state.projectId, projectName=state.projects.find(x=>x.id===projectId)?.name||'현재 프로젝트';
  const linked=!!projectId&&(p.projects||[]).some(x=>x.id===projectId);
  wirePaperInfo(p,projectId,linked);
  if(!linked)return;
  $('#tab-record').insertAdjacentHTML('afterbegin',`<section class="note-card" id="project-note-card"><strong class="section-title">프로젝트별 메모 · ${esc(projectName)}</strong><span class="section-caption">이 프로젝트에서만 보이는 메모입니다. PDF 발췌는 논문을 공유하는 모든 프로젝트에서 보입니다.</span><label class="sr-only" for="project-paper-note">프로젝트별 메모</label><textarea id="project-paper-note" rows="3" placeholder="이 프로젝트에서만 볼 메모" disabled></textarea><p class="help" id="project-note-status">메모를 불러오는 중입니다.</p><div class="actions"><button class="secondary" id="save-project-note" disabled>프로젝트 메모 저장</button></div></section>`);
  const note=$('#project-paper-note'), status=$('#project-note-status'),save=$('#save-project-note');
  const baseKey=`easyresearch-project-note:${state.workspaceScope||'unavailable'}:${encodeURIComponent(projectId)}:${encodeURIComponent(p.id)}`;
  const tabId=await projectNoteTabId();if(!note.isConnected)return;
  const key=`${baseKey}:draft:${tabId}`,path=`/api/projects/${encodeURIComponent(projectId)}/papers/${encodeURIComponent(p.id)}/note`;
  let noteRevision=null,latest=null,awaitingReview=false,selectedLegacy=null;
  status.insertAdjacentHTML('afterend','<div id="project-note-conflict" hidden><p class="help">다른 곳에서 저장된 최신 메모입니다. 위 입력 내용은 보존됩니다. 두 내용을 비교한 후 현재 입력으로 저장할지 선택하세요.</p><textarea id="project-note-latest" rows="3" readonly aria-label="현재 저장된 최신 프로젝트 메모"></textarea><button class="secondary" id="project-note-review" type="button">최신 메모를 확인했고 현재 입력으로 저장하겠습니다</button></div><div id="project-note-recovery" hidden><label for="project-note-drafts">다른 창이나 이전 사용에서 남은 임시 메모</label> <select id="project-note-drafts"></select> <button class="secondary" id="project-note-recover" type="button">선택한 임시 메모 불러오기</button><p class="help">불러오면 이 창에 복사됩니다. 다른 임시 메모는 지우지 않습니다.</p></div>');
  const conflict=$('#project-note-conflict'),latestNote=$('#project-note-latest'),review=$('#project-note-review'),recovery=$('#project-note-recovery'),drafts=$('#project-note-drafts');
  function persistDraft(){try{if(!state.workspaceScope)throw Error('workspace unavailable');localStorage.setItem(key,JSON.stringify({value:note.value,baseRevision:noteRevision}));return true}catch{return false}}
  function decodeDraft(raw){try{const d=JSON.parse(raw);if(d&&typeof d==='object'&&typeof d.value==='string')return {value:d.value,baseRevision:typeof d.baseRevision==='string'?d.baseRevision:null}}catch{}return {value:raw,baseRevision:null}}
  function showConflict(data){latest=data;awaitingReview=true;latestNote.value=data.note||'';conflict.hidden=false;save.disabled=true;status.textContent='저장된 메모가 임시 기록을 작성할 때와 다릅니다. 아래에서 내용을 비교해 주세요.'}
  function applyDraft(d,data){note.value=d.value;noteRevision=d.baseRevision;if(d.baseRevision!==data.revision)showConflict(data);else{awaitingReview=false;conflict.hidden=true;save.disabled=false;status.textContent='저장하지 않은 임시 기록을 복원했습니다. 이 브라우저에만 보관되며 백업에는 포함되지 않습니다.'}}
  note.oninput=()=>{recovery.hidden=true;const stored=persistDraft();if(!awaitingReview)status.textContent=stored?'임시 기록은 이 브라우저에만 보관됩니다. 저장해야 백업에 포함됩니다.':'임시 저장할 수 없습니다. 앱을 닫기 전에 메모를 저장하세요.'};
  review.onclick=()=>{if(!latest)return;noteRevision=latest.revision;awaitingReview=false;conflict.hidden=true;save.disabled=false;status.textContent=persistDraft()?'최신 내용을 확인했습니다. 저장 버튼을 누르면 현재 입력으로 저장합니다.':'임시 저장할 수 없습니다. 저장 버튼으로 현재 입력을 저장하세요.'};
  save.onclick=async()=>{save.disabled=true;note.disabled=true;const savedValue=note.value,baseRevision=noteRevision;try{const result=await api(path,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({note:savedValue,expected_revision:baseRevision})});noteRevision=result.revision;try{const current=localStorage.getItem(key);if(current&&decodeDraft(current).value===savedValue)localStorage.removeItem(key);if(selectedLegacy&&localStorage.getItem(baseKey)===selectedLegacy)localStorage.removeItem(baseKey)}catch{}selectedLegacy=null;status.textContent='프로젝트 메모를 저장했습니다.';notify('프로젝트 메모가 저장되었습니다.')}catch(err){if(err.status===409){try{showConflict(await api(path))}catch(loadErr){status.textContent=`최신 메모를 불러오지 못했습니다. 임시 기록을 보존했습니다: ${loadErr.message}`;awaitingReview=true}}else{status.textContent=`저장하지 못했습니다. 입력 내용과 임시 기록을 보존했습니다: ${err.message}`;error(err)}}finally{save.disabled=awaitingReview;note.disabled=false}};
  try{const data=await api(path);if(!note.isConnected)return;noteRevision=data.revision;note.value=data.note||'';status.textContent='이 프로젝트에만 저장됩니다.';let draft=null;try{if(state.workspaceScope){draft=localStorage.getItem(key);const others=[];for(let i=0;i<localStorage.length;i++){const k=localStorage.key(i);if(k===baseKey||k?.startsWith(`${baseKey}:draft:`)&&k!==key)others.push(k)}for(const k of others){const raw=localStorage.getItem(k);if(raw===null)continue;const d=decodeDraft(raw),option=document.createElement('option');option.value=k;option.textContent=(d.value.replace(/\s+/g,' ').slice(0,60)||'(빈 메모)');drafts.append(option)}if(others.length&&!draft)recovery.hidden=false}}catch{}if(draft!==null)applyDraft(decodeDraft(draft),data);else save.disabled=false;note.disabled=false;
    $('#project-note-recover').onclick=async()=>{const selected=drafts.value;note.disabled=true;save.disabled=true;try{const raw=localStorage.getItem(selected);if(raw===null){status.textContent='선택한 임시 메모가 더 이상 없습니다.';return}const current=await api(path);if(!note.isConnected)return;applyDraft(decodeDraft(raw),current);selectedLegacy=selected===baseKey?raw:null;persistDraft();recovery.hidden=true}catch(err){status.textContent=`임시 메모를 불러오지 못했습니다: ${err.message}`}finally{note.disabled=false;save.disabled=awaitingReview}};
  }catch(err){if(note.isConnected)status.textContent=`메모를 불러오지 못했습니다: ${err.message}`}
}
function editMetadata(p){modal(`<div class="modal-head"><h2>논문 정보 수정</h2><button class="close" aria-label="닫기">×</button></div><p class="help">논문 정보는 이 논문이 연결된 모든 프로젝트에 적용됩니다. 저자는 줄마다 한 명씩 입력하세요.</p><form id="metadata-form"><div class="form-group"><label class="label" for="meta-title">제목</label><input id="meta-title" required maxlength="500" value="${esc(paperTitle(p))}"></div><div class="form-group"><label class="label" for="meta-authors">저자</label><textarea id="meta-authors" rows="3">${esc((p.authors||[]).join('\n'))}</textarea></div><div class="form-group"><label class="label" for="meta-year">연도</label><input id="meta-year" type="number" min="1" max="9999" value="${esc(p.year||'')}"></div><div class="form-group"><label class="label" for="meta-doi">DOI</label><input id="meta-doi" value="${esc(p.doi||'')}"></div><button class="primary">저장</button></form>`);const form=$('#metadata-form');form.onsubmit=async e=>{e.preventDefault();const button=$('button',form);button.disabled=true;try{const result=await patchPaper(p.id,{title:$('#meta-title').value.trim(),authors:$('#meta-authors').value.split('\n').map(x=>x.trim()).filter(Boolean),year:$('#meta-year').value?Number($('#meta-year').value):null,doi:$('#meta-doi').value.trim()||null});Object.assign(p,result);$('#modal').close();await renderReader();notify('논문 정보를 저장했습니다.')}catch(err){error(err)}finally{button.disabled=false}}}
async function showDuplicates(p){modal(`<div class="modal-head"><h2>중복 후보 확인</h2><button class="close" aria-label="닫기">×</button></div><p class="help">제목·저자·연도 또는 DOI로 찾은 후보입니다. 같은 논문인지 직접 확인하세요. 서로 다른 PDF는 자동으로 합치지 않습니다.</p><div id="duplicate-list">불러오는 중입니다.</div>`);const target=$('#duplicate-list');try{const data=await api(`/api/papers/${encodeURIComponent(p.id)}/duplicate-candidates`);if(!target.isConnected)return;const reason={doi:'DOI 일치',title:'제목 일치',similar_title:'제목 유사',shared_author:'공통 저자',year_same:'연도 일치',year_close:'연도 차이 1년 이내',year_unknown:'연도 미상'};target.innerHTML=(data.candidates.length?data.candidates.map(x=>`<div class="evidence"><strong>${esc(x.title)}</strong><p>${esc((x.authors||[]).join(', '))}${x.year?` · ${esc(x.year)}`:''}${x.doi?` · DOI ${esc(x.doi)}`:''}</p><span class="section-caption">후보 이유: ${esc((x.reasons||[]).map(r=>reason[r]||r).join(', '))}</span></div>`).join(''):'<p>중복 후보가 없습니다.</p>')+(data.truncated?'<p class="help">후보가 많아 일부만 표시했습니다.</p>':'')+(data.similarity_limited?'<p class="help">보관함이 커서 일부 논문만 유사 제목으로 비교했습니다.</p>':'')}catch(err){if(target.isConnected)target.textContent=`후보를 불러오지 못했습니다: ${err.message}`}}
async function showVersions(p){
  modal(`<div class="modal-head"><h2>다른 PDF 버전</h2><button class="close" aria-label="닫기">×</button></div><p class="help">기존 PDF와 저장된 근거는 그대로 유지됩니다. 추가 버전은 별도 파일로 열 수 있으며 발췌와 읽기 기록은 기존 PDF에 연결됩니다.</p><div id="version-list">불러오는 중입니다.</div><form id="version-form"><div class="form-group"><label class="label" for="version-file">추가할 PDF</label><input type="file" accept="application/pdf,.pdf" id="version-file" required></div><div class="form-group"><label class="label" for="version-label">버전 설명</label><input id="version-label" maxlength="200" placeholder="예: 출판본"></div><button class="primary">버전 추가</button><div id="version-result" aria-live="polite"></div></form>`);
  const target=$('#version-list'),form=$('#version-form');let versions=[],trashed=[];async function load(){const data=await api(`/api/papers/${encodeURIComponent(p.id)}/versions`);if(!target.isConnected)return;versions=data.versions||[];trashed=data.trashed_versions||[];target.innerHTML=`<div class="evidence"><strong>기본 원본</strong> · ${esc(formatBytes(data.primary.size))}</div>`+(versions.length?versions.map(v=>`<div class="evidence"><strong>${esc(v.label||'추가 버전')}</strong> · ${esc(formatBytes(v.size))}<br><a href="/api/papers/${encodeURIComponent(p.id)}/versions/${encodeURIComponent(v.id)}/file" target="_blank" rel="noopener">이 버전 열기 ↗</a> <button type="button" data-version-action="rename" data-version-id="${esc(v.id)}">이름 수정</button> <button type="button" data-version-action="trash" data-version-id="${esc(v.id)}">휴지통으로 이동</button></div>`).join(''):'<p class="help">추가된 버전이 없습니다.</p>')+(trashed.length?'<h3>버전 휴지통</h3>'+trashed.map(v=>`<div class="evidence"><strong>${esc(v.label||'추가 버전')}</strong> · ${esc(formatBytes(v.size))} <button type="button" data-version-action="restore" data-version-id="${esc(v.id)}">복구</button></div>`).join(''):'')}
  target.onclick=async e=>{const button=e.target.closest('[data-version-action]');if(!button)return;const action=button.dataset.versionAction,id=button.dataset.versionId,item=(action==='restore'?trashed:versions).find(v=>v.id===id);if(!item)return;let label;if(action==='rename'){label=prompt('버전 이름을 입력하세요.',item.label||'');if(label===null)return;label=label.trim();if(label.length>200){notify('버전 이름은 200자 이하여야 합니다.','error');return}}else if(action==='trash'&&!confirm('이 버전을 휴지통으로 이동할까요? PDF 파일과 기본 원본, 근거는 보존되며 복구할 수 있습니다.'))return;button.disabled=true;try{const base=`/api/papers/${encodeURIComponent(p.id)}/versions/${encodeURIComponent(id)}`,body={expected_revision:item.revision};if(action==='rename')body.label=label;await api(action==='restore'?base+'/restore':base,{method:action==='rename'?'PATCH':action==='trash'?'DELETE':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});target.textContent='목록을 갱신하는 중입니다.';try{await load()}catch{target.textContent='변경은 저장됐지만 목록을 불러오지 못했습니다. 이 창을 닫고 버전 목록을 다시 열어 주세요.';notify('변경은 저장됐지만 목록을 갱신하지 못했습니다.','error');return}notify(action==='rename'?'버전 이름을 저장했습니다.':action==='trash'?'버전을 휴지통으로 이동했습니다.':'버전을 복구했습니다.')}catch(err){if(err.status===409){notify('다른 창에서 버전이 변경되었습니다. 최신 목록을 확인하세요.','error');target.textContent='최신 목록을 불러오는 중입니다.';try{await load()}catch{target.textContent='최신 목록을 불러오지 못했습니다. 이 창을 닫고 다시 열어 주세요.'}}else error(err)}finally{button.disabled=false}};
  try{await load()}catch(err){if(target.isConnected)target.textContent=`버전을 불러오지 못했습니다: ${err.message}`}
  form.onsubmit=async e=>{e.preventDefault();const btn=$('button',form),file=$('#version-file',form),label=$('#version-label',form),result=$('#version-result',form);btn.disabled=true;file.disabled=true;label.disabled=true;const data=new FormData();data.append('file',file.files[0]);data.append('label',label.value.trim());try{const response=await api(`/api/papers/${encodeURIComponent(p.id)}/versions`,{method:'POST',body:data});result.textContent=response.trashed?'이 PDF는 버전 휴지통에 있습니다. 목록에서 복구하세요.':response.duplicate?'같은 PDF가 이미 등록되어 있습니다.':'추가 PDF를 보관했습니다.';file.value='';label.value='';try{await load()}catch{result.textContent+=' 목록은 갱신하지 못했습니다. 이 창을 닫고 다시 열어 주세요.';target.textContent='목록을 불러오지 못했습니다.'}}catch(err){result.textContent=`등록하지 못했습니다: ${err.message}`}finally{btn.disabled=false;file.disabled=false;label.disabled=false}};
}
async function showTrash(){
  modal(`<div class="modal-head"><h2>휴지통 및 복구</h2><button class="close" aria-label="닫기">×</button></div><p class="help">휴지통에 있는 원본 PDF와 연결된 기록은 보존됩니다. 프로젝트나 논문을 먼저 복구해야 연결이나 근거를 복구할 수 있습니다.</p><div id="purge-panel" aria-live="polite"></div><div id="trash-list" aria-live="polite">불러오는 중입니다.</div>`);
  const target=$('#trash-list');
  async function load(){try{const data=await api('/api/trash');if(!target.isConnected)return;const groups=[['projects','프로젝트',x=>`${x.name} · 논문 ${x.paper_count}편`],['papers','논문',x=>`${x.title} · 프로젝트 ${x.project_count}개 · 근거 ${x.evidence_count}개`],['links','프로젝트 연결',x=>`${x.project_name} / ${x.paper_title}`],['evidence','근거',x=>`${x.paper_title} · ${Number(x.page_index)+1}쪽 · ${(x.quote||x.note||'').slice(0,100)}`]];target.innerHTML=groups.map(([kind,title,label])=>`<h3 class="section-title">${title}</h3>${data[kind]?.length?data[kind].map(x=>`<div class="evidence"><p>${esc(label(x))}</p><span class="section-caption">${esc(x.deleted_at||'')}</span> <button data-restore-kind="${kind}" data-restore-id="${esc(x.id)}">복구</button> <button class="danger" data-purge-kind="${kind}" data-purge-id="${esc(x.id)}">영구 삭제</button></div>`).join(''):'<p class="help">항목이 없습니다.</p>'}`).join('')}catch(err){target.textContent=`휴지통을 불러오지 못했습니다: ${err.message}`}}
  target.onclick=async e=>{const button=e.target.closest('[data-restore-kind]');if(!button){const purge=e.target.closest('[data-purge-kind]');if(purge)purgePreview(purge.dataset.purgeKind,purge.dataset.purgeId,load).catch(error);return}button.disabled=true;try{await post(`/api/trash/${encodeURIComponent(button.dataset.restoreKind)}/${encodeURIComponent(button.dataset.restoreId)}/restore`,{});await refreshProjects();await refreshPapers();if(state.paper&&$('#evidence-list'))await loadEvidence(state.paper.id);else if(state.view==='library'&&!state.paper)showLibrary();await load();notify('항목을 복구했습니다.')}catch(err){error(err);button.disabled=false}};await load();
}
const purgeTableLabels={projects:'프로젝트',papers:'논문',paper_versions:'PDF 버전',project_papers:'프로젝트 연결',evidence:'근거',evidence_revisions:'근거 수정 이력',ideas:'아이디어',idea_evidence:'아이디어와 근거의 연결',pages:'추출된 본문',ocr_pages:'OCR 결과',files:'파일',project_paper_notes:'프로젝트별 메모',jobs:'처리 작업 기록',job_events:'처리 작업 이력',page_extraction_details:'추출 상세 정보',evidence_ocr_source:'근거의 OCR 출처',revision_ocr_source:'수정 이력의 OCR 출처',evidence_provenance:'근거 출처 기록',revision_provenance:'수정 이력 출처 기록',paper_version_state:'PDF 버전 상태',paper_version_trash:'PDF 버전 휴지통',project_trash:'프로젝트 휴지통 기록',evidence_trash:'근거 휴지통 기록',link_trash:'프로젝트 연결 휴지통 기록'};
const purgeBlockedLabels={idea_linked_evidence:'아이디어가 연결된 근거가 있어 삭제할 수 없습니다. 아이디어에서 연결을 먼저 해제하세요.',ocr_job_shared:'다른 기록이 이 OCR 결과를 사용합니다.',ocr_source_in_use:'다른 기록이 이 OCR 결과를 사용합니다.'};
async function purgePreview(kind,id,reload){
  const panel=$('#purge-panel');if(!panel)return;
  panel.innerHTML='<p class="help">삭제 미리보기를 불러오는 중입니다.</p>';
  const preview=await api(`/api/trash/${encodeURIComponent(kind)}/${encodeURIComponent(id)}/purge-preview`);
  if(!panel.isConnected)return;
  renderPurgePanel(panel,kind,id,preview,reload);
}
function renderPurgePanel(panel,kind,id,p,reload){
  const counts=Object.entries(p.counts||{}).filter(([,n])=>Number(n)>0);
  const blocked=Array.isArray(p.blocked_by)?p.blocked_by:[];
  const files=Array.isArray(p.deletable_files)?p.deletable_files:[];
  panel.innerHTML=`<div class="card card-pad" style="margin-bottom:18px"><h2 class="section-title">영구 삭제 확인</h2><p class="notice warning"><strong>${esc(p.title||'')}</strong><br>${esc(p.notice||'영구 삭제한 기록은 복구할 수 없습니다.')}</p><p class="help">함께 삭제될 기록</p><ul class="help">${counts.length?counts.map(([t,n])=>`<li>${esc(purgeTableLabels[t]||t)} ${esc(n)}개</li>`).join(''):'<li>삭제될 기록이 없습니다.</li>'}</ul>${blocked.map(b=>`<p class="notice error">${esc(purgeBlockedLabels[b?.reason]||'현재 상태에서는 삭제할 수 없습니다.')}</p>`).join('')}${files.length?`<label class="check-item"><input type="checkbox" id="purge-files"> 원본 PDF 파일 ${esc(files.length)}개도 삭제 (되돌릴 수 없음)</label>`:''}${p.retained_files_reason?`<p class="help">${esc(p.retained_files_reason)}</p>`:''}<form id="purge-form"><div class="form-group"><label class="label" for="purge-confirm-text">확인하려면 “삭제”라고 입력하세요</label><input id="purge-confirm-text" autocomplete="off"></div><div class="actions"><button type="button" class="secondary" id="purge-cancel">취소</button><button type="submit" class="danger" id="purge-submit" disabled>영구 삭제</button></div></form></div>`;
  const form=$('#purge-form'),text=$('#purge-confirm-text'),submit=$('#purge-submit'),cancel=$('#purge-cancel');
  const update=()=>{submit.disabled=blocked.length>0||text.value.trim()!=='삭제'};
  update();
  text.oninput=update;
  cancel.onclick=()=>{panel.innerHTML=''};
  let busy=false;
  form.onsubmit=async e=>{e.preventDefault();if(busy||submit.disabled)return;busy=true;const deleteFiles=files.length>0&&$('#purge-files')?.checked===true;submit.disabled=true;text.disabled=true;cancel.disabled=true;
    try{await post(`/api/trash/${encodeURIComponent(kind)}/${encodeURIComponent(id)}/purge`,{confirm_token:p.confirm_token,delete_files:deleteFiles});
      panel.innerHTML='';notify('기록을 영구 삭제했습니다.');
      await reload();await refreshProjects();await refreshPapers();
      if(state.paper?.id===id&&kind==='papers')state.paper=null;
      if(state.paper&&$('#evidence-list'))await loadEvidence(state.paper.id);else if(state.view==='library'&&!state.paper)showLibrary();
    }catch(err){
      if(err.status===409){notify('삭제 조건이 바뀌었습니다. 미리보기를 다시 불러옵니다.','error');try{await purgePreview(kind,id,reload)}catch(loadErr){error(loadErr)}}
      else{error(err);text.disabled=false;cancel.disabled=false;update()}
    }finally{busy=false}
  };
}
async function runOcr(paperId,pageIndex,language){const key=`${paperId}:${pageIndex}`;state.ocrPending ||= {};if(state.ocrPending[key])return;const pending={};state.ocrPending[key]=pending;const btn=$('#page-ocr'),selection=$('#ocr-language');btn.disabled=true;if(selection)selection.disabled=true;try{const result=await post(`/api/papers/${encodeURIComponent(paperId)}/pages/${pageIndex}/ocr`,{language});notify('OCR 작업을 요청했습니다. 처리 상태를 확인 중입니다.');let job;for(let i=0;i<120;i++){await new Promise(resolve=>setTimeout(resolve,1000));job=await api(`/api/jobs/${encodeURIComponent(result.job_id)}`);if(['completed','partial','failed','cancelled'].includes(job.status))break}if(job?.status==='completed'){if(state.ocrPending[key]===pending)delete state.ocrPending[key];if(state.view==='library'&&state.paper?.id===paperId&&state.page===pageIndex+1)await renderReader(result.job_id);notify('OCR 결과를 불러왔습니다. 원문과 대조해 주세요.')}else notify(job?.error?ocrErrorLabel(job.error):`OCR 상태: ${({queued:'대기 중',running:'처리 중',partial:'일부만 처리됨',cancelled:'취소됨',failed:'실패'}[job?.status]||'확인 불가')}`,'warning')}catch(err){error(err)}finally{if(state.ocrPending[key]===pending)delete state.ocrPending[key];if(btn.isConnected)btn.disabled=false;if(selection?.isConnected)selection.disabled=false;if(state.paper?.id===paperId&&state.page===pageIndex+1){const currentButton=$('#page-ocr'),currentSelection=$('#ocr-language');if(currentButton)currentButton.disabled=!!state.ocrPending[key];if(currentSelection)currentSelection.disabled=!!state.ocrPending[key]}}}
async function patchPaper(id,data){return api(`/api/papers/${encodeURIComponent(id)}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})}
function editTitle(p){modal(`<div class="modal-head"><h2>논문 제목 수정</h2><button class="close" aria-label="닫기">×</button></div><form id="title-form"><div class="form-group"><label class="label" for="paper-title-input">제목</label><input id="paper-title-input" required maxlength="500" value="${esc(paperTitle(p))}"></div><div class="actions"><button class="primary">저장</button></div></form>`);$('#title-form').onsubmit=async e=>{e.preventDefault();try{await patchPaper(p.id,{title:$('#paper-title-input').value.trim()});p.title=$('#paper-title-input').value.trim();$('#modal').close();await renderReader();notify('제목이 저장되었습니다.')}catch(err){error(err)}}}
function evidenceStatus(x){const labels={candidate:'추출 텍스트에서 한 곳이 일치함',possible_line_hyphenation:'줄 끝 하이픈을 제외하면 가능한 후보 · 원문 확인 필요',ambiguous:'같은 문구가 여러 곳에서 발견됨',not_found:'추출 텍스트에서 문구를 찾지 못함',context_mismatch:'저장된 앞뒤 문맥과 일치하지 않음',page_unverified:'페이지 텍스트 확인 전',ocr_unavailable:'OCR 결과 확인 불가',note_only:'페이지 메모',unverified:'추출 결과 또는 문구 확인 필요',page_out_of_range:'파일 페이지 범위 밖',invalid_page:'파일 페이지 범위 밖'};return labels[x.status]||`상태 확인 필요 (${x.status||'미상'})`}
function ocrSourceControl(item){if(item.capture_method!=='ocr')return '';return item.ocr_job_id?`<br><button type="button" data-ocr-source="${esc(item.ocr_job_id)}">저장 당시 OCR 결과 보기</button><pre class="text-output" hidden></pre>`:'<p class="help">이전 기록의 OCR 결과는 지정되지 않아 출처가 미상입니다.</p>'}
document.addEventListener('click',async e=>{const button=e.target.closest('[data-ocr-source]');if(!button)return;const output=button.nextElementSibling;if(!output)return;button.disabled=true;try{const result=await api(`/api/ocr-results/${encodeURIComponent(button.dataset.ocrSource)}`);output.textContent=result.text||'(텍스트 없음)';output.hidden=false}catch(err){output.textContent=`OCR 결과를 불러오지 못했습니다: ${err.message}`;output.hidden=false}finally{button.disabled=false}});
async function loadEvidence(id){try{const list=await api(`/api/papers/${encodeURIComponent(id)}/evidence`);if(!Array.isArray(list))throw new Error('근거 응답 형식을 확인할 수 없습니다.');if(state.paper?.id!==id||!$('#evidence-list'))return;state.evidence=list;$('#evidence-list').innerHTML=list.length?list.map(x=>`<div class="evidence"><button data-page="${Number(x.page_index)+1}">파일 ${Number(x.page_index)+1}쪽으로 이동 ↗</button>${x.quote?`<blockquote>${esc(x.quote)}</blockquote>`:''}${x.note?`<p>${esc(x.note)}</p>`:''}<span class="section-caption">${esc(evidenceStatus(x))} · ${esc(captureLabel(x.capture_method))} · ${x.original_checked===true?'사용자 원문 확인':x.original_checked===false?'사용자 원문 미확인':'원문 확인 여부 미상'} · 공통 기록 · 정확한 원문 위치는 확인되지 않음</span>${ocrSourceControl(x)}<br><button data-edit-evidence="${esc(x.id)}">수정 및 이전 기록 보기</button> <button data-trash-evidence="${esc(x.id)}">휴지통으로 이동</button></div>`).join(''):'<p>아직 저장된 기록이 없습니다.</p>'}catch(err){const target=$('#evidence-list');if(target)target.textContent=`기록을 불러오지 못했습니다: ${err.message}`}}
function showSearch(){
  const projectName=state.projects.find(x=>x.id===state.projectId)?.name||'';
  $('#content').innerHTML=heading('논문 찾기','연구 주제나 DOI로 외부 자료를 찾아 서재에 추가하세요. 프로젝트 선택은 필요하지 않습니다.')+`<form id="search-form" class="toolbar"><label class="sr-only" for="search-source">검색 출처</label><select id="search-source"><option value="openalex">OpenAlex</option><option value="arxiv">arXiv</option><option value="crossref">Crossref DOI 확인</option></select><label class="sr-only" for="search-query">검색어</label><input id="search-query" type="search" placeholder="검색어 또는 DOI를 입력하세요" required><button class="primary">검색</button></form><div class="toolbar"><label class="check-item"><input type="checkbox" id="search-add-project" ${state.projectId?'':'disabled'}> 현재 프로젝트에도 추가${projectName?` (${esc(projectName)})`:' · 프로젝트를 선택하면 사용할 수 있습니다'}</label></div><p class="help">검색은 선택한 외부 서비스에 검색어를 전송합니다. 결과는 원본 출처에서 확인할 수 있습니다. 공개 PDF 받기는 누를 때만 실행됩니다.</p><div id="search-errors" class="stack-list" style="margin:12px 0"></div><details class="card card-pad" style="margin:16px 0"><summary class="section-title">이전 검색 기록</summary><div id="search-history" class="help">불러오는 중...</div></details><div class="card" id="search-results">${empty('새로운 연구를 찾아보세요','OpenAlex, arXiv 또는 Crossref에서 검색할 수 있습니다.','⌕')}</div>`;
  loadSearchHistory();
  $('#search-form').onsubmit=async e=>{
    e.preventDefault();
    const q=$('#search-query').value.trim(),source=$('#search-source').value,btn=$('button',e.target);
    btn.disabled=true;$('#search-errors').innerHTML='';
    $('#search-results').innerHTML=empty('검색 중입니다','외부 서비스의 응답을 기다리고 있습니다.','⌕');
    try{
      const data=await api(`/api/search?q=${encodeURIComponent(q)}&source=${encodeURIComponent(source)}&project_id=${encodeURIComponent(state.projectId)}`);
      const list=Array.isArray(data)?data:(data?.results||[]);
      const failures=Array.isArray(data)?[]:(data?.errors||data?.source_errors||[]);
      if(!Array.isArray(list))throw new Error('검색 응답 형식을 확인할 수 없습니다.');
      state.results=list;
      $('#search-errors').innerHTML=failures.map(f=>`<p class="notice error">${esc(sourceLabel(f?.source||source))}: ${esc(typeof f==='string'?f:(f?.message||f?.detail||'응답하지 않았습니다.'))}</p>`).join('');
      renderSearchResults(source);
      await loadSearchHistory();
    }catch(err){$('#search-results').innerHTML=empty('검색하지 못했습니다',esc(err.message),'!')}
    finally{btn.disabled=false}
  };
}

async function editEvidence(id){
  const item=state.evidence?.find(e=>e.id===id);if(!item)return;
  modal(`<div class="modal-head"><h2>근거 수정</h2><button class="close" aria-label="닫기">×</button></div><p class="help">파일 페이지를 원문에서 확인하세요. 수정 전 내용은 이력에 보관됩니다.</p><form id="edit-evidence-form"><div class="form-group"><label class="label" for="edit-evidence-page">파일 페이지</label><input id="edit-evidence-page" type="number" min="1" value="${Number(item.page_index)+1}" required></div><div class="form-group"><label class="label" for="edit-evidence-quote">원문 발췌</label><textarea id="edit-evidence-quote">${esc(item.quote)}</textarea></div><div class="form-group"><label class="label" for="edit-evidence-note">메모</label><textarea id="edit-evidence-note">${esc(item.note)}</textarea></div><div class="form-group"><label class="label" for="edit-capture-method">발췌 출처</label><select id="edit-capture-method"><option value="legacy_unknown">이전 기록 · 출처 미상</option><option value="manual">직접 입력 또는 붙여넣기</option><option value="pdf_selection">PDF 화면에서 선택</option><option value="ocr">OCR 결과에서 가져옴</option></select></div><label class="check-item"><input id="edit-verify-original" type="checkbox"> 발췌를 원본 PDF에서 직접 확인했습니다.</label><div class="actions"><button class="primary">수정 저장</button></div></form><details><summary class="help">이전 기록 보기</summary><div id="revisions" class="help">불러오는 중...</div></details>`);
  const form=$('#edit-evidence-form'),method=$('#edit-capture-method'),verified=$('#edit-verify-original');method.value=item.capture_method||'legacy_unknown';verified.checked=item.original_checked===true;let verifyChanged=false;verified.onchange=()=>{verifyChanged=true};form.addEventListener('input',e=>{if(e.target.id==='edit-evidence-quote'||e.target.id==='edit-evidence-page'){verified.checked=false;verifyChanged=true;if(e.target.id==='edit-evidence-quote')method.value='manual'}});
  try{const revisions=await api(`/api/evidence/${encodeURIComponent(id)}/revisions`);const target=$('#revisions');if(target)target.innerHTML=revisions.length?revisions.map(r=>`<div class="evidence"><span>${Number(r.page_index)+1}쪽 · ${esc(r.created_at||'')} · ${esc(captureLabel(r.capture_method))} · ${r.original_checked===1?'원문 확인':r.original_checked===0?'원문 미확인':'원문 확인 여부 미상'}</span><blockquote>${esc(r.quote||'')}</blockquote><p>${esc(r.note||'')}</p>${ocrSourceControl(r)}</div>`).join(''):'이전 기록이 없습니다.'}catch(err){if($('#revisions'))$('#revisions').textContent=err.message}
  form.onsubmit=async e=>{e.preventDefault();const page=Number($('#edit-evidence-page').value),quote=$('#edit-evidence-quote').value.trim(),note=$('#edit-evidence-note').value.trim();if(!Number.isInteger(page)||page<1||(!quote&&!note)){notify('유효한 페이지와 발췌 또는 메모를 입력하세요.','error');return}const btn=$('button',form);btn.disabled=true;const unchanged=page-1===item.page_index&&quote===item.quote;if(method.value==='ocr'&&(!unchanged||item.capture_method!=='ocr')){btn.disabled=false;notify('다른 OCR 문구는 원문 페이지에서 확인한 뒤 새 근거로 저장해 주세요.','error');return}const body={page_index:page-1,quote,note,prefix:unchanged?(item.prefix||''):'',suffix:unchanged?(item.suffix||''):''};if(method.value!=='legacy_unknown')body.capture_method=method.value;if(verifyChanged)body.verified_with_original=verified.checked;try{await api(`/api/evidence/${encodeURIComponent(id)}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});$('#modal').close();if(state.paper)await loadEvidence(state.paper.id);notify('수정한 기록을 저장했습니다.')}catch(err){error(err)}finally{btn.disabled=false}};
}
function safeLink(url){if(!url)return '';try{const u=new URL(url);if(!['https:','http:'].includes(u.protocol))return '';return `<a class="result-link" href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">출처에서 보기 ↗</a>`}catch{return ''}}
function sourceLabel(s){return ({openalex:'OpenAlex',arxiv:'arXiv',crossref:'Crossref'})[s]||s||'출처'}
function renderSearchResults(source){
  const target=$('#search-results');if(!target)return;
  target.innerHTML=state.results.length?state.results.map((p,i)=>{const added=!!p.library_id;return `<article class="result"><div class="result-top"><div><span class="pill">${esc(sourceLabel(p.source||source))}</span><h3>${esc(p.title||'제목 없음')}</h3><p>${esc(paperAuthors(p))}${p.year?` · ${esc(p.year)}`:''}${p.doi?` · DOI ${esc(p.doi)}`:''}</p>${p.abstract?`<p>${esc(p.abstract.slice(0,450))}${p.abstract.length>450?'…':''}</p>`:''}${safeLink(p.url)}</div><div class="result-actions"><button class="secondary" data-add-result="${i}" ${added?'disabled':''}>${added?'서재에 있음':'서재에 추가'}</button><button class="secondary" data-fetch-pdf="${i}" ${added?'':'disabled'}>PDF 받기</button><button class="ghost" data-open-result="${i}" ${added?'':'disabled'}>열기</button></div></div></article>`}).join(''):empty('검색 결과가 없습니다','다른 검색어 또는 출처를 사용해 보세요.','⌕');
}

async function loadSearchHistory(){try{state.searchHistory=await api(`/api/search/history?project_id=${encodeURIComponent(state.projectId)}`);const el=$('#search-history');if(!el)return;el.innerHTML=state.searchHistory.length?state.searchHistory.map((run,i)=>`<div class="evidence"><button data-search-history="${i}">${esc(run.query)} · ${esc(run.source)} · ${esc(run.status)}</button><p>${esc(run.created_at||'')}${run.error?` · ${esc(run.error)}`:''}</p></div>`).join(''):'아직 검색 기록이 없습니다.'}catch(err){const el=$('#search-history');if(el)el.textContent=`검색 기록을 불러오지 못했습니다: ${err.message}`}}
function pdfErrorText(err){
  if(err?.status===404)return '공개된 PDF를 찾지 못했습니다. 출판사 페이지에서 직접 확인하거나 PDF를 직접 추가하세요.';
  if(err?.status===502)return 'PDF 서버에 연결하지 못했습니다. 잠시 후 다시 시도하거나 PDF를 직접 추가하세요.';
  return `PDF를 받지 못했습니다: ${err?.message||'알 수 없는 오류'}`;
}
async function addResult(i,btn){
  const item=state.results[i];if(!item)return;
  btn.disabled=true;
  try{
    const body={paper:item};
    if($('#search-add-project')?.checked&&state.projectId)body.project_id=state.projectId;
    const r=await post('/api/papers/from-search',body);
    item.library_id=r?.id||r?.paper_id||r?.paper?.id||null;
    try{await refreshLibrary()}catch{}
    renderSearchResults($('#search-source')?.value||'openalex');
    notify(item.library_id?'서재에 추가했습니다. 공개 PDF가 있으면 PDF 받기를 누르세요.':'서재에 추가했습니다.');
  }catch(err){error(err);btn.disabled=false}
}
async function fetchResultPdf(i,btn){
  const item=state.results[i];
  if(!item?.library_id){notify('먼저 서재에 추가하세요.','error');return}
  btn.disabled=true;
  notify('공개 PDF를 받는 중입니다. 파일 크기에 따라 시간이 걸릴 수 있습니다.');
  try{
    const body={};if(item.pdf_url)body.url=item.pdf_url;
    const r=await post(`/api/papers/${encodeURIComponent(item.library_id)}/fetch-open-pdf`,body);
    try{await refreshLibrary()}catch{}
    renderSearchResults($('#search-source')?.value||'openalex');
    notify(r?.duplicate?'같은 PDF가 이미 있어 기존 원본에 연결했습니다.':'공개 PDF를 서재에 연결했습니다.');
  }catch(err){notify(pdfErrorText(err),'error');btn.disabled=false}
}

function paperChecks(){return state.papers.length?`<div class="check-list">${state.papers.map(p=>`<label class="check-item"><input type="checkbox" name="paper" value="${esc(p.id)}"> ${esc(paperTitle(p))}</label>`).join('')}</div>`:'<p class="help">먼저 보관함에 논문을 추가하세요.</p>'}
function showAnalysis(){if(needProject())return;$('#content').innerHTML=heading('분석과 비교','저장된 근거를 바탕으로 질문하고, 논문 사이의 차이를 살펴봅니다.')+`<div class="notice warning">분석 결과는 원문을 확인할 수 있도록 근거와 함께 검토하세요. 근거가 없는 내용은 확인이 필요합니다.</div><div class="grid" style="margin-top:18px"><div class="card card-pad"><h2 class="section-title">연구 질문</h2><p class="help">질문에 사용할 논문을 선택하세요.</p><form id="analysis-form">${paperChecks()}<div class="form-group" style="margin-top:18px"><label class="label" for="question">질문</label><textarea id="question" required placeholder="선택한 논문에서 확인하고 싶은 내용을 입력하세요"></textarea></div><div class="form-group"><label class="label">직접 선택할 근거 <span class="muted">선택</span></label><p class="help">선택한 근거는 키워드와 무관하게 요청합니다. 추출 텍스트가 유일하게 일치한 발췌 또는 사용자가 원문과 대조한 OCR 발췌를 사용합니다. 선택하지 않으면 질문의 키워드로 찾습니다.</p><div id="analysis-evidence" class="check-list">논문을 선택하면 근거를 표시합니다.</div></div><div class="form-group"><label class="label" for="analysis-provider">분석 방식</label><select id="analysis-provider"><option value="extractive">로컬 발췌 검색</option><option value="openai">OpenAI 외부 분석</option></select><p class="help">외부 분석은 다음 단계에서 전송할 질문과 발췌를 확인한 뒤 직접 요청합니다. API 키는 서버 환경에서만 사용합니다.</p></div><div class="form-group" id="model-group" hidden><label class="label" for="analysis-model">OpenAI 모델 이름</label><input id="analysis-model" placeholder="사용할 모델 이름"></div><button class="primary">분석 요청</button></form></div><div class="card card-pad"><h2 class="section-title">논문 비교</h2><p class="help">비교할 논문을 선택하세요.</p><form id="comparison-form">${paperChecks()}<div class="actions"><button class="secondary">비교 요청</button></div></form></div></div><div class="card card-pad" style="margin-top:18px"><h2 class="section-title">결과</h2><div id="analysis-output" class="text-output muted">요청한 분석 결과가 여기에 표시됩니다.</div></div>`;$$('#analysis-form input[name=paper]').forEach(x=>x.onchange=loadAnalysisEvidence);$('#analysis-provider').onchange=e=>{$('#model-group').hidden=e.target.value!=='openai'};$('#analysis-form').onsubmit=e=>runAnalysis(e,'/api/analyses');$('#comparison-form').onsubmit=e=>runAnalysis(e,'/api/comparisons');}
function analysisResult(data){
  if(typeof data==='string')return `<p>${esc(data)}</p>`;
  const excerpts=items=>items?.length?items.map(x=>`<div class="evidence"><button data-open-evidence-paper="${esc(x.paper_id)}" data-evidence-page="${Number(x.page_index)+1}">원문 ${Number(x.page_index)+1}쪽 확인 ↗</button><blockquote>${esc(x.quote)}</blockquote>${x.verification==='user_verified_ocr'?'<span class="section-caption">OCR 발췌 · 사용자 원문 확인</span>':''}${x.truncated?'<span class="section-caption">발췌가 길어 일부만 표시됩니다.</span>':''}</div>`).join(''):'<p class="help">이 논문에서 표시할 발췌가 없습니다.</p>';
  const claims=data.claims?.length?`<div>${data.claims.map(x=>`<p>${esc(x.text)} <span class="section-caption">근거 ID: ${esc((x.evidence_ids||[]).join(', '))}</span></p>`).join('')}</div>`:'';
  const rows=data.rows?.length?data.rows.map(row=>`<div class="evidence"><strong>${esc(row.title||'논문')}</strong>${excerpts(row.excerpts)}</div>`).join(''):excerpts(data.excerpts);
  return `<p class="notice warning">${esc(data.message||'근거와 원문을 확인하세요.')}</p>${claims}${rows}`;
}async function loadAnalysisEvidence(){const ids=$$('#analysis-form input[name=paper]:checked').map(x=>x.value);const target=$('#analysis-evidence');if(!ids.length){target.textContent='논문을 선택하면 근거를 표시합니다.';return}const preserved=new Set($$('input[name=analysis-evidence]:checked',target).map(x=>x.value));target.textContent='근거를 불러오는 중입니다.';try{const groups=await Promise.all(ids.map(async id=>({paper:state.papers.find(p=>p.id===id),items:await api(`/api/papers/${encodeURIComponent(id)}/evidence`)})));if(!$('#analysis-evidence'))return;const items=groups.flatMap(g=>g.items.filter(e=>e.quote).map(e=>({paper:g.paper,evidence:e})));target.innerHTML=items.length?items.map(({paper,evidence:e})=>`<label class="check-item"><input type="checkbox" name="analysis-evidence" value="${esc(e.id)}" ${preserved.has(e.id)?'checked':''}><span><strong>${esc(paperTitle(paper))} · ${Number(e.page_index)+1}쪽</strong><br>${esc(e.quote.slice(0,200))}<br><span class="section-caption">저장 상태: ${esc(e.status||'확인 필요')}</span></span></label>`).join(''):'선택 가능한 원문 발췌가 없습니다.'}catch(err){target.textContent=`근거를 불러오지 못했습니다: ${err.message}`}}
async function runAnalysis(e,url){e.preventDefault();const ids=$$('input[name=paper]:checked',e.target).map(x=>x.value);if(!ids.length){notify('분석할 논문을 선택하세요.','error');return}const body={paper_ids:ids};if(url.endsWith('analyses')){body.question=$('#question').value.trim();const selectedEvidence=$$('input[name=analysis-evidence]:checked',$('#analysis-form')).map(x=>x.value);if(selectedEvidence.length>8){notify('근거는 최대 8개까지 선택할 수 있습니다.','error');return}if(selectedEvidence.length)body.evidence_ids=selectedEvidence;body.provider=$('#analysis-provider').value;if(body.provider==='openai'){body.model=$('#analysis-model').value.trim();if(!body.model){notify('사용할 OpenAI 모델 이름을 입력하세요.','error');return}return previewExternal(body)}}const btn=$('button',e.target);btn.disabled=true;$('#analysis-output').textContent='처리 중입니다...';try{const data=await post(url,body);$('#analysis-output').innerHTML=analysisResult(data);notify('결과를 불러왔습니다. 원문과 근거를 확인하세요.')}catch(err){$('#analysis-output').textContent='결과를 불러오지 못했습니다.';error(err)}finally{btn.disabled=false}}
async function previewExternal(body){const btn=$('#analysis-form button[type=submit],#analysis-form button:not([type])');btn.disabled=true;try{const preview=await post('/api/analyses/preview',body);const excerpts=preview.excerpts||[];modal(`<div class="modal-head"><h2>외부 전송 내용 확인</h2><button class="close" aria-label="닫기">×</button></div><p class="notice warning">아래 질문과 발췌 ${excerpts.length}개를 OpenAI에 전송합니다. 발췌와 답변은 원문에서 확인하세요.</p><p class="label">질문</p><p class="text-output">${esc(preview.question)}</p><p class="label">발췌</p><div class="check-list">${excerpts.length?excerpts.map(x=>`<div class="evidence"><span class="section-caption">${esc(state.papers.find(p=>p.id===x.paper_id)?.title||x.paper_id)} · 파일 ${Number(x.page_index)+1}쪽</span><blockquote>${esc(x.quote)}</blockquote>${x.verification==='user_verified_ocr'?'<span class="section-caption">OCR 발췌 · 사용자 원문 확인</span>':''}</div>`).join(''):'<p class="help">보낼 발췌가 없습니다. 근거를 확인하세요.</p>'}</div><div class="actions"><button class="secondary" id="external-cancel">취소</button><button class="primary" id="external-send" ${excerpts.length?'':'disabled'}>확인 후 분석 요청</button></div>`);$('#external-cancel').onclick=()=>$('#modal').close();$('#external-send').onclick=async e=>{e.target.disabled=true;try{const result=await post('/api/analyses',{...body,allow_external:true,preview_hash:preview.preview_hash});$('#modal').close();$('#analysis-output').innerHTML=analysisResult(result);notify('외부 분석 결과를 불러왔습니다. 원문과 근거를 확인하세요.')}catch(err){error(err)}finally{e.target.disabled=false}}}catch(err){error(err)}finally{btn.disabled=false}}
async function showIdeas(){if(needProject())return;$('#content').innerHTML=heading('아이디어','연구 질문과 다음에 탐색할 생각을 기록하세요.',`<button class="primary" id="new-idea">＋ 아이디어</button>`)+`<div id="ideas-list" class="card">${empty('불러오는 중입니다','기록을 확인하고 있습니다.','◇')}</div>`;$('#new-idea').onclick=()=>ideaDialog().catch(error);try{await refreshPapers();const groups=await Promise.all(state.papers.map(async p=>({paper:p,items:await api(`/api/papers/${encodeURIComponent(p.id)}/evidence`)})));const evidenceMap=new Map(groups.flatMap(g=>g.items.map(e=>[e.id,{paper:g.paper,evidence:e}])));state.ideas=await api(`/api/ideas?project_id=${encodeURIComponent(state.projectId)}`);if(!Array.isArray(state.ideas))throw new Error('아이디어 응답 형식을 확인할 수 없습니다.');$('#ideas-list').innerHTML=state.ideas.length?state.ideas.map(i=>`<article class="result"><h3>${esc(i.title)}</h3><span class="pill">${esc(({draft:'기록',exploring:'탐색 중',paused:'보류',completed:'완료'}[i.status])||i.status||'기록')}</span><div class="actions"><button class="secondary" data-edit-idea="${esc(i.id)}">수정</button><button class="secondary" data-delete-idea="${esc(i.id)}">삭제</button></div><p class="text-output">${esc(i.description||'')}</p><span class="section-caption">연결된 근거 ${(i.evidence_ids||[]).length}개</span>${(i.evidence_ids||[]).map(id=>{const item=evidenceMap.get(id);return item?`<div class="evidence"><button data-open-evidence-paper="${esc(item.paper.id)}" data-evidence-page="${Number(item.evidence.page_index)+1}">${esc(paperTitle(item.paper))} · ${Number(item.evidence.page_index)+1}쪽 ↗</button><p>${esc(item.evidence.quote||item.evidence.note||'페이지 기록')}</p></div>`:'<p class="help">연결된 근거를 찾을 수 없습니다.</p>'}).join('')}</article>`).join(''):empty('기록된 아이디어가 없습니다','새로운 질문이나 가설을 남겨보세요.','◇')}catch(err){$('#ideas-list').innerHTML=empty('아이디어를 불러오지 못했습니다',esc(err.message),'!')}}
async function ideaDialog(idea=null){
  const projectId=state.projectId;
  await refreshPapers();
  modal(`<div class="modal-head"><h2>${idea?'아이디어 수정':'아이디어 기록'}</h2><button class="close" aria-label="닫기">×</button></div><form id="idea-form"><div class="form-group"><label class="label" for="idea-title">제목</label><input id="idea-title" required maxlength="500" value="${esc(idea?.title||'')}"></div><div class="form-group"><label class="label" for="idea-desc">설명</label><textarea id="idea-desc" maxlength="20000">${esc(idea?.description||'')}</textarea></div>${idea?`<div class="form-group"><label class="label" for="idea-status">상태</label><select id="idea-status"><option value="draft">기록</option><option value="exploring">탐색 중</option><option value="paused">보류</option><option value="completed">완료</option></select></div>`:''}<div class="form-group"><label class="label">연결할 근거 <span class="muted">선택</span></label><div id="idea-evidence" class="check-list"><span class="help">근거를 불러오는 중입니다.</span></div></div><div class="actions"><button class="primary" type="submit" disabled>저장</button></div></form>`);
  if(idea) $('#idea-status').value=idea.status||'draft';
  const form=$('#idea-form'),btn=$('button[type=submit]',form);
  try { await loadIdeaEvidence(form,idea?.evidence_ids||[]); if(form.isConnected) btn.disabled=false; }
  catch(err) { if(form.isConnected) $('#idea-evidence',form).textContent=`근거를 불러오지 못해 저장할 수 없습니다: ${err.message}`; }
  form.onsubmit=async e=>{e.preventDefault();btn.disabled=true;const body={title:$('#idea-title',form).value.trim(),description:$('#idea-desc',form).value.trim(),evidence_ids:$$('input[name=idea-evidence]:checked',form).map(x=>x.value)};try{if(idea){body.status=$('#idea-status',form).value;await api(`/api/ideas/${encodeURIComponent(idea.id)}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})}else await post('/api/ideas',{project_id:projectId,...body});$('#modal').close();if(state.projectId===projectId&&state.view==='ideas')await showIdeas();notify('아이디어가 저장되었습니다.')}catch(err){error(err)}finally{btn.disabled=false}};
}
async function loadIdeaEvidence(form,selected=[]){const groups=await Promise.all(state.papers.map(async p=>({paper:p,items:await api(`/api/papers/${encodeURIComponent(p.id)}/evidence`)})));const entries=groups.flatMap(g=>g.items.map(x=>({paper:g.paper,evidence:x})));const el=$('#idea-evidence',form);if(!el)return;const selectedSet=new Set(selected),available=new Set(entries.map(({evidence})=>evidence.id));if(selected.some(id=>!available.has(id)))throw new Error('기존 연결을 찾을 수 없습니다. 보관함과 근거를 확인하세요.');el.innerHTML=entries.length?entries.map(({paper,evidence:e})=>`<label class="check-item"><input type="checkbox" name="idea-evidence" value="${esc(e.id)}" ${selectedSet.has(e.id)?'checked':''}><span><strong>${esc(paperTitle(paper))} · ${Number(e.page_index)+1}쪽</strong><br>${esc((e.quote||e.note||'페이지 기록').slice(0,160))}</span></label>`).join(''):'<span class="help">저장된 근거가 없습니다. 선택 없이 기록할 수 있습니다.</span>'}
function deleteIdeaDialog(idea){modal(`<div class="modal-head"><h2>아이디어 삭제</h2><button class="close" aria-label="닫기">×</button></div><p>「${esc(idea.title)}」을 삭제할까요? 연결된 근거와 논문은 보관됩니다.</p><div class="actions"><button class="secondary" id="idea-delete-cancel">취소</button><button class="primary" id="idea-delete-confirm">아이디어 삭제</button></div>`);$('#idea-delete-cancel').onclick=()=>$('#modal').close();$('#idea-delete-confirm').onclick=async e=>{e.target.disabled=true;try{await api(`/api/ideas/${encodeURIComponent(idea.id)}`,{method:'DELETE'});$('#modal').close();await showIdeas();notify('아이디어를 삭제했습니다.')}catch(err){error(err)}finally{e.target.disabled=false}}}
function experimentCard(experiment){
  const result=experiment.result||{};
  const kind=experiment.config?.kind;
  const kindLabel={fixed_baseline:'고정 평균 예측 기준선',isolated_code:'격리 코드 실행',codex_proposal:'Codex 제안'}[kind]||'실험';
  const status={completed:'완료',failed:'실패',blocked:'차단됨',cancelled:'중단됨'}[experiment.status]||experiment.status||'상태 미확인';
  let baseline=null;
  if(kind==='fixed_baseline'&&experiment.status==='completed'&&result.stdout){
    try{
      const output=JSON.parse(result.stdout);
      if(Number.isFinite(output?.test_rmse)&&Number.isInteger(output.train_count)&&Number.isInteger(output.test_count))baseline=output;
    }catch{/* Older records can still show the original output. */}
  }
  const output=result.stdout?`<pre class="text-output">${esc(result.stdout)}</pre>`:'';
  return `<article class="result"><span class="pill">${esc(status)}</span><h3>${esc(experiment.title||'실험')}</h3>
    <p>${esc(kindLabel)} · 시드 ${esc(experiment.config?.seed ?? '해당 없음')}</p>
    ${result.error?`<p class="notice error">${esc(result.error)}</p>`:''}
    ${result.proposal?`<pre class="text-output">${esc(result.proposal)}</pre>`:''}
    ${baseline?`<p><strong>평가 RMSE ${esc(baseline.test_rmse)}</strong> · 학습 ${esc(baseline.train_count)}개 · 평가 ${esc(baseline.test_count)}개</p>`:output}
    <details><summary class="help">${baseline?'재현 정보와 원시 출력 보기':'재현 정보 보기'}</summary>
      <p>데이터 SHA-256: ${esc(result.data_sha256||'확인 불가')}<br>코드 SHA-256: ${esc(result.code_sha256||'확인 불가')}</p>
      ${baseline?output:''}${result.stderr?`<pre class="text-output">${esc(result.stderr)}</pre>`:''}
    </details></article>`;
}
async function showExperiments(){if(needProject())return;$('#content').innerHTML=heading('실험','작은 실험의 요청과 실행 결과를 확인합니다.',`<div class="toolbar"><button class="secondary" id="codex-proposal">Codex 제안 요청</button><button class="secondary" id="isolated-experiment">격리 코드 실행</button><button class="primary" id="new-experiment">＋ 기준선 실행</button></div>`)+`<div class="notice warning">숫자 기준선이나 직접 검토한 코드를 실행할 수 있습니다. 제안은 자동 실행되지 않으며 결과는 별도 검증이 필요합니다.</div><div class="card" id="experiments-list" style="margin-top:18px">${empty('불러오는 중입니다','실험 기록을 확인하고 있습니다.','⌁')}</div>`;$('#new-experiment').onclick=experimentDialog;$('#codex-proposal').onclick=codexDialog;$('#isolated-experiment').onclick=isolatedDialog;try{state.experiments=await api(`/api/experiments?project_id=${encodeURIComponent(state.projectId)}`);if(!Array.isArray(state.experiments))throw new Error('실험 응답 형식을 확인할 수 없습니다.');$('#experiments-list').innerHTML=state.experiments.length?state.experiments.map(experimentCard).join(''):empty('실험 기록이 없습니다','실험을 시작하면 진행 상태와 결과가 이곳에 표시됩니다.','⌁')}catch(err){$('#experiments-list').innerHTML=empty('실험 기록을 불러오지 못했습니다',esc(err.message),'!')}}
function codexDialog(){modal(`<div class="modal-head"><h2>Codex 실험 제안</h2><button class="close" aria-label="닫기">×</button></div><p class="notice warning">입력한 요청만 Codex로 전송합니다. 제안은 자동으로 실행되지 않습니다.</p><form id="codex-form"><div class="form-group"><label class="label" for="codex-prompt">실험에 관해 요청할 내용</label><textarea id="codex-prompt" required></textarea></div><div id="codex-result" class="text-output" aria-live="polite"></div><div class="actions"><button class="primary">보낼 내용 확인</button></div></form>`);let preview=null;$('#codex-prompt').oninput=()=>{preview=null;$('#codex-form .primary').textContent='보낼 내용 확인'};$('#codex-form').onsubmit=async e=>{e.preventDefault();const btn=$('button',e.target);const prompt=$('#codex-prompt').value.trim();btn.disabled=true;try{if(!preview||preview.prompt!==prompt){const p=await post('/api/experiments/codex-proposal/preview',{project_id:state.projectId,prompt});preview={prompt,hash:p.preview_hash};$('#codex-result').textContent=`Codex로 보낼 내용:\n\n${p.sent_text}\n\n${p.note}\n\n내용이 맞으면 '이 내용으로 보내기'를 누르세요.`;btn.textContent='이 내용으로 보내기';return}$('#codex-result').textContent='요청 중입니다...';const r=await post('/api/experiments/codex-proposal',{project_id:state.projectId,prompt,user_requested:true,preview_hash:preview.hash});preview=null;btn.textContent='보낼 내용 확인';$('#codex-result').textContent=`상태: ${r.status||'확인 필요'}\n${r.proposal||r.error||''}`}catch(err){preview=null;btn.textContent='보낼 내용 확인';$('#codex-result').textContent=`요청하지 못했습니다: ${err.message}`}finally{btn.disabled=false}}}
function isolatedDialog(){modal(`<div class="modal-head"><h2>격리 코드 실행</h2><button class="close" aria-label="닫기">×</button></div><p class="notice warning">직접 확인한 코드만 실행하세요. 로컬 Docker 이미지 ID를 사용하며, 네트워크와 호스트 파일 연결을 차단합니다. 이미지를 자동 다운로드하지 않습니다.</p><form id="isolated-form"><div class="form-group"><label class="label" for="isolated-title">실험 이름</label><input id="isolated-title" required value="격리 코드 실험"></div><div class="form-group"><label class="label" for="isolated-values">숫자 데이터 2~10,000개</label><textarea id="isolated-values" required placeholder="예: 1, 2, 3, 4"></textarea></div><div class="form-group"><label class="label" for="isolated-seed">시드</label><input id="isolated-seed" type="number" min="0" max="4294967295" value="42" required></div><div class="form-group"><label class="label" for="isolated-image">로컬 Docker 이미지 ID</label><input id="isolated-image" required placeholder="sha256:..." pattern="sha256:[0-9a-f]{64}"></div><div class="form-group"><label class="label" for="isolated-code">검토한 Python 코드</label><textarea id="isolated-code" required rows="8"></textarea></div><div class="actions"><button class="primary">코드 실행 요청</button></div></form>`);$('#isolated-form').onsubmit=async e=>{e.preventDefault();const values=$('#isolated-values').value.trim().split(/[\s,]+/).map(Number);if(values.length<2||values.length>10000||values.some(x=>!Number.isFinite(x))){notify('유효한 숫자를 2~10,000개 입력하세요.','error');return}const btn=$('button',e.target);btn.disabled=true;try{const r=await post('/api/experiments/isolated',{project_id:state.projectId,title:$('#isolated-title').value.trim(),values,seed:Number($('#isolated-seed').value),code:$('#isolated-code').value,image_digest:$('#isolated-image').value.trim()});$('#modal').close();await showExperiments();notify(`실행 상태: ${r.status}${r.result?.error?' · '+r.result.error:''}`,r.status==='completed'?'notice':'warning')}catch(err){error(err)}finally{btn.disabled=false}}}
function experimentDialog(){modal(`<div class="modal-head"><h2>평균 예측 기준선</h2><button class="close" aria-label="닫기">×</button></div><p class="help">숫자 2~10,000개를 쉼표 또는 줄바꿈으로 구분해 입력하세요. 실행은 입력 데이터의 기준선 결과를 기록합니다.</p><form id="experiment-form"><div class="form-group"><label class="label" for="experiment-title">실험 이름</label><input id="experiment-title" required value="평균 예측 기준선"></div><div class="form-group"><label class="label" for="experiment-values">숫자 데이터</label><textarea id="experiment-values" required placeholder="예: 1, 2, 3, 4"></textarea></div><div class="form-group"><label class="label" for="experiment-seed">무작위 시드</label><input id="experiment-seed" type="number" min="0" max="4294967295" value="42" required></div><div class="actions"><button class="primary">기준선 실행</button></div></form>`);$('#experiment-form').onsubmit=async e=>{e.preventDefault();const raw=$('#experiment-values').value.trim().split(/[\s,]+/),values=raw.map(Number),seed=Number($('#experiment-seed').value);if(raw.length<2||raw.length>10000||values.some(x=>!Number.isFinite(x))){notify('유효한 숫자를 2~10,000개 입력하세요.','error');return}const btn=$('button',e.target);btn.disabled=true;try{await post('/api/experiments',{project_id:state.projectId,title:$('#experiment-title').value.trim(),values,seed});$('#modal').close();await showExperiments();notify('기준선 실행 결과를 저장했습니다.')}catch(err){error(err)}finally{btn.disabled=false}}}
function parseKeywords(text){return [...new Set(String(text||'').split(',').map(x=>x.trim()).filter(Boolean))]}
async function showCategories(){
  $('#content').innerHTML=heading('분야','논문을 분류하는 분야와 키워드를 관리합니다. 키워드는 쉼표로 구분하세요. 자동 분류는 제안만 하며 사용자가 확정합니다.',`<div class="toolbar"><button class="secondary" id="classify-all-categories">전체 다시 분류</button><button class="secondary" id="ai-classify-library">AI로 분류</button></div>`)+
    `<section class="card card-pad" style="margin-bottom:16px"><h2 class="section-title">새 분야 추가</h2><form id="category-add-form" class="add-cat"><div><label class="label" for="category-new-name">분야 이름</label><input id="category-new-name" required maxlength="80" placeholder="예: 경량화"></div><div><label class="label" for="category-new-keywords">키워드 <span class="muted">쉼표로 구분</span></label><input id="category-new-keywords" maxlength="1000" placeholder="예: pruning, quantization, distillation"></div><button class="primary">추가</button></form></section><div id="category-list" class="stack-list"><p class="help">분야를 불러오는 중입니다.</p></div>`;
  $('#classify-all-categories').onclick=()=>classifyAll().catch(error);
  $('#ai-classify-library').onclick=()=>research.aiClassifyLibrary(researchContext()).then(()=>loadCategoryList()).catch(error);
  $('#category-add-form').onsubmit=async e=>{e.preventDefault();const btn=$('button',e.target);btn.disabled=true;try{await post('/api/categories',{name:$('#category-new-name').value.trim(),keywords:parseKeywords($('#category-new-keywords').value)});$('#category-new-name').value='';$('#category-new-keywords').value='';notify('분야를 추가했습니다.');await loadCategoryList()}catch(err){error(err)}finally{btn.disabled=false}};
  await loadCategoryList();
}
async function loadCategoryList(){
  const target=$('#category-list');if(!target)return;
  try{await refreshCategories()}catch(err){target.innerHTML=empty('분야를 불러오지 못했습니다',esc(err.message),'!');return}
  if(!$('#category-list'))return;
  target.innerHTML=state.categories.length?state.categories.map(c=>`<article class="card cat-card" data-category="${esc(c.id)}"><div class="cat-card-head"><strong>${esc(c.name)}</strong><span class="section-caption">논문 ${Number(c.paper_count??c.count??0)}편</span></div><label class="label" for="cat-kw-${esc(c.id)}">키워드</label><input id="cat-kw-${esc(c.id)}" value="${esc((c.keywords||[]).join(', '))}" maxlength="1000"><div class="actions"><button class="danger ghost" data-delete-category="${esc(c.id)}">분야 삭제</button><button class="secondary" data-save-category="${esc(c.id)}">키워드 저장</button></div></article>`).join(''):empty('분야가 없습니다','새 분야를 추가하세요.','≡');
  target.onclick=async e=>{
    const save=e.target.closest('[data-save-category]'),del=e.target.closest('[data-delete-category]');
    if(save){
      const id=save.dataset.saveCategory,c=state.categories.find(x=>x.id===id),input=document.getElementById(`cat-kw-${id}`);
      save.disabled=true;
      try{await api(`/api/categories/${encodeURIComponent(id)}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({keywords:parseKeywords(input?.value)})});notify(`「${c?.name||'분야'}」 키워드를 저장했습니다. 다시 분류하면 서재에 반영됩니다.`);await loadCategoryList()}catch(err){error(err);save.disabled=false}
      return;
    }
    if(del){
      const id=del.dataset.deleteCategory,c=state.categories.find(x=>x.id===id);
      if(!confirm(`「${c?.name||'분야'}」 분야를 삭제할까요? 이 분야의 논문별 분류 기록이 함께 삭제되며 논문 자체는 유지됩니다.`))return;
      try{await api(`/api/categories/${encodeURIComponent(id)}`,{method:'DELETE'});notify('분야를 삭제했습니다.');await loadCategoryList()}catch(err){error(err)}
    }
  };
}
async function render(){
  notify('');
  if(!state.paper)clearPaperHash();
  setActiveNav(state.view);
  try{
    if(state.view==='library'){if(!state.paper)await showLibrary()}
    else if(state.view==='search')showSearch();
    else if(state.view==='categories')await showCategories();
    else if(state.view==='overview'){await refreshPapers();showOverview()}
    else if(state.view==='analysis'){await refreshPapers();showAnalysis()}
    else if(state.view==='ideas')await showIdeas();
    else if(state.view==='research-chat')await research.showChat(researchContext());
    else if(state.view==='gaps')await research.showGaps(researchContext());
    else if(state.view==='research-loop')await research.showResearchLoop(researchContext());
    else if(state.view==='claude-research')await showClaudeResearch(researchContext(), state.approvalId, state.cycleId, selectClaudeCycle);
    else if(state.view==='graph')await research.showGraph(researchContext());
    else if(state.view==='ai-settings')await research.showAISettings(researchContext());
    else await showExperiments();
  }catch(err){error(err);$('#content').innerHTML=heading(names[state.view]||'',esc('요청을 처리하지 못했습니다.'))}
}

$('#project-select').onchange=async e=>{if(state.paper)import('/assets/pdf-viewer.js').then(v=>v.closePdfViewer());state.projectId=e.target.value;localStorage.setItem('easyresearch-project',state.projectId);state.paper=null;syncProjects();await render()};
$$('.nav').forEach(b=>b.onclick=async()=>{if(state.paper)import('/assets/pdf-viewer.js').then(v=>v.closePdfViewer());if(location.hash.startsWith('#/claude-research'))history.replaceState(null,'',location.pathname+location.search);state.approvalId=null;state.cycleId=null;state.view=b.dataset.view;state.paper=null;const mobile=closeMobileNavigation();await render();if(mobile)$('#main').focus({preventScroll:true})});
$('#new-project').onclick=()=>{modal(`<div class="modal-head"><h2>프로젝트 만들기</h2><button class="close" aria-label="닫기">×</button></div><form id="project-form"><div class="form-group"><label class="label" for="project-name">이름</label><input id="project-name" required maxlength="200"></div><div class="form-group"><label class="label" for="project-description">설명 <span class="muted">선택</span></label><textarea id="project-description"></textarea></div><div class="actions"><button class="primary">만들기</button></div></form>`);$('#project-form').onsubmit=async e=>{e.preventDefault();const btn=$('button',e.target);btn.disabled=true;try{const p=await post('/api/projects',{name:$('#project-name').value.trim(),description:$('#project-description').value.trim()});state.projectId=p.id;localStorage.setItem('easyresearch-project',state.projectId);await refreshProjects();$('#modal').close();state.view='library';await render();notify('프로젝트를 만들었습니다.')}catch(err){error(err)}finally{btn.disabled=false}}};
$('#edit-project').onclick=()=>{const project=state.projects.find(p=>p.id===state.projectId);if(!project)return;modal(`<div class="modal-head"><h2>프로젝트 수정</h2><button class="close" aria-label="닫기">×</button></div><form id="project-edit-form"><div class="form-group"><label class="label" for="project-edit-name">이름</label><input id="project-edit-name" required maxlength="200" value="${esc(project.name)}"></div><div class="form-group"><label class="label" for="project-edit-description">설명</label><textarea id="project-edit-description">${esc(project.description||'')}</textarea></div><div class="actions"><button class="primary" type="submit">저장</button></div></form>`);$('#project-edit-form').onsubmit=async e=>{e.preventDefault();const btn=$('button[type=submit]',e.target);btn.disabled=true;try{await api(`/api/projects/${encodeURIComponent(project.id)}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('#project-edit-name').value.trim(),description:$('#project-edit-description').value.trim()})});await refreshProjects();$('#modal').close();await render();notify('프로젝트를 수정했습니다.')}catch(err){error(err)}finally{btn.disabled=false}}};
$('#delete-project').onclick=async()=>{const project=state.projects.find(p=>p.id===state.projectId);if(!project||!confirm(`“${project.name}” 프로젝트를 휴지통으로 이동할까요? 프로젝트 연결과 메모는 복구할 수 있고, 논문과 PDF는 보존됩니다.`))return;try{await api(`/api/projects/${encodeURIComponent(project.id)}`,{method:'DELETE'});state.projectId='';state.paper=null;localStorage.removeItem('easyresearch-project');await refreshProjects();await render();notify('프로젝트를 휴지통으로 이동했습니다.')}catch(err){error(err)}};
$('#trash-open').onclick=()=>showTrash().catch(error);
$('#content').addEventListener('click',async e=>{const button=e.target.closest('[data-trash-evidence]');if(!button)return;if(!confirm('이 공통 기록을 휴지통으로 이동할까요? 다른 프로젝트에서도 숨겨지며, 휴지통에서 복구할 수 있습니다.'))return;button.disabled=true;try{await api(`/api/evidence/${encodeURIComponent(button.dataset.trashEvidence)}`,{method:'DELETE'});if(state.paper)await loadEvidence(state.paper.id);notify('기록을 휴지통으로 이동했습니다.')}catch(err){error(err);button.disabled=false}});
function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '확인할 수 없음';
  const units = ['B', 'KiB', 'MiB', 'GiB'];
  let n = bytes, i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${i ? n.toFixed(1) : n} ${units[i]}`;
}

$('#backup-open').onclick = () => {
  modal(`<div class="modal-head"><h2>백업과 복원</h2><button class="close" aria-label="닫기">×</button></div>
    <p class="help">현재 보관함의 데이터베이스와 등록된 PDF를 함께 보관합니다. 프로젝트, 읽기 기록, 발췌와 메모가 포함되므로 백업 파일을 안전한 곳에 보관하세요.</p>
    <p class="help">현재 한도: PDF 최대 10,000개, 압축 전 데이터베이스와 PDF 합계 약 2 GiB, 백업 ZIP 최대 1 GiB. 파일 크기와 저장 공간에 따라 시간이 걸릴 수 있습니다.</p>
    <div id="backup-create-result" aria-live="polite"></div>
    <div class="actions"><button class="primary" id="backup-start">백업 만들기</button></div>
    <hr style="border:0;border-top:1px solid #e1e7e2;margin:22px 0">
    <h3>백업 확인과 복원</h3>
    <p class="help">먼저 파일 내용과 무결성을 확인합니다. 복원하면 검증된 사본이 별도 폴더에 만들어지며 현재 보관함을 덮어쓰지 않습니다.</p>
    <label class="label" for="backup-file">EasyResearch 백업 ZIP</label><input id="backup-file" type="file" accept=".zip,application/zip">
    <div class="actions"><button class="secondary" id="backup-inspect" disabled>선택한 백업 확인</button><button class="secondary" id="backup-restore" disabled>별도 폴더에 복원</button></div>
    <div id="backup-inspect-result" aria-live="polite"></div><div id="backup-restore-result" aria-live="polite"></div>`);
  const root = $('#modal-content');
  const create = $('#backup-start', root), fileInput = $('#backup-file', root);
  const inspect = $('#backup-inspect', root), restore = $('#backup-restore', root);
  const createResult = $('#backup-create-result', root), inspectResult = $('#backup-inspect-result', root), restoreResult = $('#backup-restore-result', root);
  let verifiedFile = null;
  const setBusy = busy => { fileInput.disabled = busy; inspect.disabled = busy || !fileInput.files.length; restore.disabled = busy || !verifiedFile; };
  create.onclick = async () => {
    create.disabled = true;
    createResult.innerHTML = '<div class="notice">백업을 만들고 검증하고 있습니다. 잠시 기다려 주세요.</div>';
    try {
      const r = await post('/api/backups', {});
      const link = typeof r.download_url === 'string' && /^\/api\/backups\/[0-9a-f-]+\/download$/.test(r.download_url) ? `<a href="${esc(r.download_url)}" download>백업 ZIP 다운로드</a>` : '';
      createResult.innerHTML = `<div class="notice">백업 생성 및 파일 검증 완료 · PDF ${esc(r.file_count)}개<br>${link || '다운로드 주소를 확인할 수 없습니다.'}<br>다운로드해 별도의 안전한 위치에도 보관하세요.</div>`;
    } catch (err) { createResult.innerHTML = `<div class="notice error">백업을 만들지 못했습니다. ${esc(err.message)} 저장 공간과 PDF 원본을 확인한 후 다시 시도하세요.</div>`; }
    finally { create.disabled = false; }
  };
  fileInput.onchange = () => { verifiedFile = null; inspectResult.innerHTML = ''; restoreResult.innerHTML = ''; setBusy(false); };
  inspect.onclick = async () => {
    const file = fileInput.files[0]; if (!file) return;
    verifiedFile = null; restoreResult.innerHTML = ''; setBusy(true);
    inspectResult.innerHTML = '<div class="notice">백업 내용을 확인하고 있습니다. 파일이 크면 시간이 걸릴 수 있습니다.</div>';
    const form = new FormData(); form.append('file', file);
    try {
      const r = await api('/api/backups/inspect', {method:'POST', body:form});
      if (r.status !== 'verified') throw new Error('백업 검증이 완료되지 않았습니다.');
      verifiedFile = file;
      const migration = r.requires_migration ? `<br>복원할 때 데이터 사본을 버전 ${esc(r.target_database_version)}으로 이관합니다. 백업 원본은 변경하지 않습니다.` : '';
      inspectResult.innerHTML = `<div class="notice"><strong>백업 확인 완료</strong><br>선택한 ZIP: ${esc(file.name)} (${esc(formatBytes(file.size))})<br>프로젝트 ${esc(r.project_count)}개 · 논문 ${esc(r.paper_count)}개 · 근거 ${esc(r.evidence_count)}개<br>PDF ${esc(r.file_count)}개 · PDF 크기 ${esc(formatBytes(r.total_file_bytes))}<br>백업 형식 ${esc(r.format)} · 데이터 버전 ${esc(r.database_version)}${migration}<br>확인 과정은 현재 보관함을 변경하지 않습니다.</div>`;
    } catch (err) { inspectResult.innerHTML = `<div class="notice error">백업을 확인하지 못했습니다. ${esc(err.message)} 올바른 EasyResearch 백업 파일인지 확인하세요.</div>`; }
    finally { setBusy(false); }
  };
  restore.onclick = async () => {
    const file = verifiedFile; if (!file) return;
    setBusy(true);
    restoreResult.innerHTML = '<div class="notice">백업을 다시 검증하고 별도 폴더에 복원하고 있습니다.</div>';
    const form = new FormData(); form.append('file', file);
    try {
      const r = await api('/api/backups/restore', {method:'POST', body:form});
      if (r.status !== 'verified' || typeof r.restore_path !== 'string') throw new Error('복원 결과를 확인할 수 없습니다.');
      const path = r.restore_path;
      restoreResult.innerHTML = `<div class="notice"><strong>별도 폴더 복원 완료</strong><br>PDF ${esc(r.file_count)}개 · 현재 보관함은 그대로 유지됩니다.<br>복원 번호: ${esc(r.id)}<br><label class="label" for="restore-path">복원 위치</label><input id="restore-path" type="text" readonly value="${esc(path)}"><p>복원본은 자동으로 열리지 않습니다. 현재 앱을 종료한 뒤 프로젝트 폴더의 <strong>복원 보관함 열기.cmd</strong>를 실행하고 복원 번호를 확인해 목록에서 선택하세요. 복원본에서 새로 기록한 내용은 현재 보관함과 별도로 저장됩니다.</p><p>원래 보관함으로 돌아가려면 복원본의 실행 창을 닫고 시작 파일을 평소처럼 다시 열면 됩니다.</p></div>`;
    } catch (err) { restoreResult.innerHTML = `<div class="notice error">복원하지 못했습니다. ${esc(err.message)} 백업 파일과 저장 공간을 확인하세요. 현재 보관함은 변경되지 않았습니다.</div>`; }
    finally { setBusy(false); }
  };
};
$('#content').addEventListener('click',e=>{const ideaEdit=e.target.closest('[data-edit-idea]');if(ideaEdit){const item=state.ideas.find(i=>i.id===ideaEdit.dataset.editIdea);if(item)ideaDialog(item).catch(error)}const ideaDelete=e.target.closest('[data-delete-idea]');if(ideaDelete){const item=state.ideas.find(i=>i.id===ideaDelete.dataset.deleteIdea);if(item)deleteIdeaDialog(item)}const paper=e.target.closest('[data-paper]');if(paper)openPaper(paper.dataset.paper);const page=e.target.closest('[data-page]');if(page)gotoPage(Number(page.dataset.page));const history=e.target.closest('[data-search-history]');if(history){const run=state.searchHistory[Number(history.dataset.searchHistory)];state.results=run.results||[];$('#search-query').value=run.query;$('#search-source').value=run.source;renderSearchResults(run.source);if(run.status!=='completed')notify(`이전 검색 실패: ${run.error||'원인 확인 필요'}`,'warning')}const edit=e.target.closest('[data-edit-evidence]');if(edit)editEvidence(edit.dataset.editEvidence);const add=e.target.closest('[data-add-result]');if(add)addResult(Number(add.dataset.addResult),add);const source=e.target.closest('[data-open-evidence-paper]');if(source)openPaper(source.dataset.openEvidencePaper,Number(source.dataset.evidencePage))});
function parsePaperHash(hash){
  const match=/^#\/paper\/([^?#]+)(?:\?([^#]*))?$/.exec(String(hash||''));
  if(!match)return null;
  let paperId='';try{paperId=decodeURIComponent(match[1])}catch{return {error:'링크의 논문 번호를 읽을 수 없습니다.'}}
  const params=new URLSearchParams(match[2]||''),projectId=params.get('project')||'',raw=params.get('page');
  if(!paperId)return {error:'링크에 논문 정보가 필요합니다.'};
  let page=null;
  if(raw!==null){if(!/^[1-9]\d*$/.test(raw)||!Number.isSafeInteger(Number(raw)))return {error:'링크의 페이지 번호는 1 이상의 정수여야 합니다.'};page=Number(raw)}
  return {paperId,projectId,page};
}
async function openDeepLink(hash){
  const approval = /^#\/claude-research(?:\/([0-9a-f-]{36}))?$/.exec(hash);
  const cycle = /^#\/claude-research\/cycle\/([0-9a-f-]{36})$/.exec(hash);
  if(approval || cycle){
    if(state.paper)import('/assets/pdf-viewer.js').then(v=>v.closePdfViewer()).catch(()=>{});
    state.paper=null;state.view='claude-research';state.approvalId=approval?.[1]||null;state.cycleId=cycle?.[1]||null;
    return render();
  }
  if(!hash && state.view==='claude-research' && (state.approvalId || state.cycleId)){
    state.approvalId=null;state.cycleId=null;
    return render();
  }
  const link=parsePaperHash(hash);if(!link)return;
  if(link.error){notify(link.error,'error');return}
  // The project parameter is optional and kept for older links; the paper opens either way.
  if(link.projectId){
    if(!state.projects.some(p=>p.id===link.projectId))await refreshProjects();
    if(state.projects.some(p=>p.id===link.projectId)&&state.projectId!==link.projectId){state.projectId=link.projectId;localStorage.setItem('easyresearch-project',link.projectId);syncProjects()}
  }
  state.paper=null;
  await openPaper(link.paperId,link.page);
}

function selectClaudeCycle(cycleId){
  state.approvalId=null;state.cycleId=cycleId;
  const hash=`#/claude-research/cycle/${encodeURIComponent(cycleId)}`;
  if(location.hash!==hash)history.pushState(null,'',`${location.pathname}${location.search}${hash}`);
  lastRoutedHash=hash;
}

function shortcutDialog(){modal(`<div class="modal-head"><h2>키보드 단축키</h2><button class="close" aria-label="닫기">×</button></div><ul class="help"><li><kbd>←</kbd> · <kbd>→</kbd> 논문 화면에서 이전·다음 페이지로 이동</li><li><kbd>?</kbd> 이 단축키 목록 열기</li></ul><p class="help">입력 칸에 커서가 있거나 다른 창이 열려 있을 때는 단축키가 동작하지 않습니다.</p>`)}
function readerKeyHandler(e){
  if(e.defaultPrevented||e.ctrlKey||e.metaKey||e.altKey)return;
  const t=e.target,tag=t?.tagName||'';
  if(t?.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(tag))return;
  if(document.querySelector('dialog[open]'))return;
  if(e.key==='Escape'&&closeMobileNavigation({restoreFocus:true})){e.preventDefault();return}
  if(e.key==='?'){e.preventDefault();shortcutDialog();return}
  if(!state.paper)return;
  const control=e.key==='ArrowLeft'?'#prev-page':e.key==='ArrowRight'?'#next-page':null;
  if(!control)return;
  const button=$(control);if(!button||button.disabled)return;
  e.preventDefault();button.click();
}
document.addEventListener('keydown',readerKeyHandler);
function syncDeepLinkFromHistory(){
  const hash=location.hash;
  if(hash===lastRoutedHash)return;
  lastRoutedHash=hash;
  openDeepLink(hash).catch(error);
}
window.addEventListener('hashchange',syncDeepLinkFromHistory);
window.addEventListener('popstate',syncDeepLinkFromHistory);
// Capture the deep link before the first render: rendering the library treats
// it as "leaving the reader" and clears a #/paper hash.
const initialHash=location.hash;
(async()=>{try{const health=await api('/api/health');state.workspaceScope=/^[a-f0-9]{64}$/.test(health.workspace_scope||'')?health.workspace_scope:null;$('#connection').textContent='로컬 서버 연결됨';await refreshProjects();await render();await openDeepLink(initialHash).catch(error)}catch(err){$('.status-dot').classList.add('offline');$('#connection').textContent='서버 연결 확인 필요';error(err);showLibrary()}})();



