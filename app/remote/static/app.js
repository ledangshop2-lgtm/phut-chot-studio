'use strict';

const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => [...root.querySelectorAll(s)];
const content = $('#content');
const connection = $('#connection');
const itemDialog = $('#item-dialog');
const createDialog = $('#create-dialog');
let state = null;
// more.js gắn thêm màn hình Cài đặt / Nuôi kênh / Thêm vào đây.
const extraViews = {};
let currentView = 'home';
let currentDetail = null;
let refreshing = false;
let refreshRequested = false;
let logRequest = 0;
let activeLogTab = 'events';
let toastTimer = null;

const statusText = {
  draft:'Nháp', pending:'Chờ', running:'Đang chạy', paused:'Tạm dừng', partial:'Một phần',
  completed:'Hoàn tất', completed_with_errors:'Xong có lỗi', failed:'Thất bại', cancelled:'Đã dừng',
  done:'Đã đăng', success:'Thành công', waiting_result:'Đợi kết quả', retry:'Thử lại'
};
const eventText = {
  item_start:'Bắt đầu mục', item_done:'Mục đã kết thúc', stage_start:'Bắt đầu công đoạn', stage_done:'Xong công đoạn',
  flow_progress:'Tiến độ Flow', edit_progress:'Tiến độ dựng', remote_run:'Điện thoại yêu cầu chạy',
  remote_cancel:'Điện thoại yêu cầu dừng', remote_stop_all:'Dừng tất cả', batch_start:'Bắt đầu chạy hàng loạt',
  batch_done:'Đã chạy xong hàng loạt', server_start:'Server đã sẵn sàng', http:'Kết nối điện thoại',
  http_error:'Yêu cầu lỗi', server_error:'Lỗi máy chủ', settings_saved:'Đã lưu cài đặt',
  items_renamed:'Đổi tên mục hàng loạt', item_created:'Tạo mục', item_updated:'Sửa mục',
  item_deleted:'Xóa mục', item_duplicated:'Nhân bản mục', profiles_synced:'Đồng bộ profile',
  nurture_toggle:'Bật/tắt nuôi kênh', nurture_channel_added:'Thêm kênh nuôi',
  nurture_channel_deleted:'Xóa kênh nuôi', queue_action:'Sửa hàng đợi đăng',
  graph_node_start:'Node bắt đầu', graph_node_done:'Node xong',
  graph_node_skipped:'Node dùng kết quả cũ', graph_node_waiting:'Node chờ suất'
};

function esc(value='') {
  return String(value).replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
}
function fmtTime(value) {
  if (!value) return '—';
  return new Date(Number(value)*1000).toLocaleString('vi-VN', {day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function queueTime(job) {
  const daily=job?.params?.pool_mode ? String(job.params.daily_publish_at||'').trim() : '';
  return daily ? `Mỗi ngày ${daily} · lượt tới ${fmtTime(job.run_at)}` : fmtTime(job.run_at);
}
function duration(seconds) {
  seconds = Number(seconds)||0;
  const h=Math.floor(seconds/3600), m=Math.floor((seconds%3600)/60), s=Math.floor(seconds%60);
  return h ? `${h}g ${m}p` : m ? `${m}p ${s}s` : `${s}s`;
}
function showToast(message, error=false) {
  const el=$('#toast'); el.textContent=message; el.className='toast show'+(error?' error':'');
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>el.className='toast',2600);
}
async function api(path, options={}) {
  const config={cache:'no-store',...options};
  if (config.body && typeof config.body !== 'string') {
    config.headers={...(config.headers||{}),'Content-Type':'application/json'};
    config.body=JSON.stringify(config.body);
  }
  const controller = new AbortController();
  const abort = () => controller.abort();
  const signal = config.signal;
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, {once:true});
  config.signal = controller.signal;
  const timer = setTimeout(abort, 60000);
  try {
    const response=await fetch(path,config);
    const data=await response.json().catch(()=>({ok:false,error:`HTTP ${response.status}`}));
    if (!response.ok || data.ok===false) throw new Error(data.error||`HTTP ${response.status}`);
    return data;
  } catch (error) {
    if (controller.signal.aborted) throw new Error('Yêu cầu hết thời gian hoặc bị hủy. Kiểm tra trạng thái trước khi thử lại.');
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

async function loadState(force=false) {
  if (refreshing) { refreshRequested ||= force; return; }
  refreshing=true;
  try {
    state=await api('/api/state');
    connection.textContent=`${state.host} · trực tuyến`;
    connection.className='online';
    const editing = document.activeElement?.matches('input, textarea, select, [contenteditable="true"]');
    if (force || (!document.querySelector('dialog[open]') && !editing)) render();
  } catch (error) {
    connection.textContent='Mất kết nối'; connection.className='offline';
    if (!state) content.innerHTML=`<div class="empty"><b>Không nói chuyện được với máy</b><p>${esc(error.message)}</p><button class="button primary" data-action="refresh">Thử lại</button></div>`;
  } finally {
    refreshing=false;
    if (refreshRequested) { refreshRequested=false; void loadState(true); }
  }
}

function pageHead(label,title,subtitle,action='') {
  return `<div class="page-head"><div><span class="eyebrow">${label}</span><h1>${title}</h1><p>${subtitle}</p></div>${action}</div>`;
}
function status(value) { return `<span class="status ${esc(value)}">${esc(statusText[value]||value)}</span>`; }

function render() {
  $$('.nav-item').forEach(b=>b.classList.toggle('active',b.dataset.view===currentView));
  if (!state) return;
  ({home:renderHome,items:renderItems,profiles:renderProfiles,queue:renderQueue,logs:renderLogs,...extraViews}[currentView]||renderHome)();
}

function renderHome() {
  const running=state.running.length, failed=state.status_counts.failed||0, completed=state.status_counts.completed||0;
  const recent=[...state.items].sort((a,b)=>b.updated_at-a.updated_at).slice(0,3);
  content.innerHTML=`
    <section class="hero"><div class="hero-top"><div><span class="eyebrow">TRẠM ĐIỀU KHIỂN</span><h1>Máy đang ${running?'chạy việc':'rảnh'}</h1><p>${state.items.length} mục · ${state.profiles.length} profile · bật ${duration(state.uptime)}</p></div><div class="health"><i class="dot ${state.profile_backend_ready?'ok':''}"></i>${state.profile_backend_ready?'Profile sẵn sàng':'Chưa có profile'}</div></div>
      <div class="hero-actions"><button class="button primary" data-action="run-all" ${state.batch.active?'disabled':''}>▶ Chạy tất cả</button><button class="button danger" data-action="stop-all" ${!running&&!state.batch.active?'disabled':''}>■ Dừng tất cả</button></div>
      ${state.batch.active?`<div class="batch"><b>Đang chạy hàng loạt</b> · ${state.batch.done}/${state.batch.total} xong · ${state.batch.queued} chờ</div>`:''}
    </section>
    <div class="stats"><div class="stat"><b>${running}</b><span>ĐANG CHẠY</span></div><div class="stat"><b>${completed}</b><span>HOÀN TẤT</span></div><div class="stat"><b>${failed}</b><span>THẤT BẠI</span></div><div class="stat"><b>${state.queue.filter(x=>x.status==='pending').length}</b><span>CHỜ ĐĂNG</span></div></div>
    <section class="section"><div class="section-title"><h2>Màn hình máy</h2><button class="button small ghost" data-action="screen">Chụp lại</button></div><div class="screen-card"><img id="screen-image" src="/api/screenshot?t=${Date.now()}" alt="Màn hình máy Windows"></div></section>
    <section class="section"><div class="section-title"><h2>Mục gần đây</h2><button class="button small ghost" data-view-jump="items">Xem tất cả</button></div><div class="card-list">${recent.length?recent.map(workflowCard).join(''):'<div class="empty">Chưa có mục nào.</div>'}</div></section>`;
}

function workflowCard(item) {
  const chips=item.blocks.slice(0,6).map(x=>`<span class="node-chip">${esc(x)}</span>`).join('');
  return `<article class="workflow-card" data-id="${esc(item.id)}"><div class="workflow-head"><div><h3>${esc(item.name)}</h3><p>${item.block_count} node · cập nhật ${fmtTime(item.updated_at)}</p></div>${status(item.status)}</div>
    <div class="node-line">${chips}${item.blocks.length>6?`<span class="node-chip">+${item.blocks.length-6}</span>`:''}</div>
    ${item.total?`<div class="progress"><i style="width:${item.progress}%"></i></div><div class="counts"><span>${item.done}/${item.total} thành công</span><span>${item.progress}%</span></div>`:'<div class="counts"><span>Chưa có dữ liệu chạy</span><span>—</span></div>'}
    <div class="counts"><span class="${item.done_on_disk?'done-proof on':'done-proof'}">${item.done_on_disk?'✓ Đã có kết quả đủ — Chạy tất cả sẽ bỏ qua':'○ Chưa có bằng chứng xong — Chạy tất cả sẽ chạy lại'}</span></div>
    ${item.last_error?`<div class="error-box"><b>${esc(item.last_step||'Lỗi')}</b><br>${esc(item.last_error)}</div>`:''}
    <div class="card-actions">${item.running?`<button class="button small danger" data-item-action="cancel">Dừng</button>`:`<button class="button small primary" data-item-action="run">Chạy tiếp</button><button class="button small" data-item-action="fresh">Chạy lại</button>`}<button class="button small" data-item-action="graph">Sơ đồ</button><button class="button small ghost" data-rename-one="${esc(item.id)}">Đổi tên</button><button class="button small ghost" data-item-action="detail">Chi tiết</button></div></article>`;
}

function renderItems() {
  content.innerHTML=pageHead('WORKFLOW','Các mục',`${state.items.length} mục trong dự án`,`<button class="button primary" data-action="create">＋ Mục mới</button>`)+
    `<div class="toolbar"><button class="button small" data-action="run-all">▶ Chạy tất cả</button><button class="button small danger" data-action="stop-all">■ Dừng</button><button class="button small" data-action="rename-items">✎ Đổi tên hàng loạt</button></div><div class="card-list items section">${state.items.length?state.items.map(workflowCard).join(''):'<div class="empty">Chưa có mục nào.</div>'}</div>`;
}

function renderProfiles() {
  const roles=['gpt','gemini','claude','flow','other'];
  const cards=state.profiles.map(p=>`<article class="profile-card" data-profile="${esc(p.id)}"><div><h3>${esc(p.name||p.id)}</h3><p>${esc(p.group_name||'Không nhóm')} · ${p.tasks_done||0} việc</p></div>${status(p.state)}<div class="role-row">${roles.map(r=>`<button class="role-chip ${(p.roles||[]).includes(r)?'on':''}" data-role="${r}">${r.toUpperCase()}</button>`).join('')}</div></article>`).join('');
  content.innerHTML=pageHead('TRÌNH DUYỆT','Profile',`${state.profiles.length} profile · ${state.gpm_online?'GPM trực tuyến':'GPM ngoại tuyến'}`,`<button class="button" data-action="sync-profiles">↻ Đồng bộ</button>`)+`<div class="card-list">${cards||'<div class="empty">Chưa có profile. Mở GPM rồi bấm Đồng bộ.</div>'}</div>`;
}

function renderQueue() {
  const jobs=state.queue;
  const cards=jobs.map(j=>{const name=(j.video_path||'').split(/[\\/]/).pop()||j.item_name||'Video'; return `<article class="queue-card" data-job="${esc(j.id)}"><div class="workflow-head"><div><h3>${esc(name)}</h3><p>${esc(j.item_name||'Không rõ mục')}</p></div>${status(j.status)}</div><div class="meta"><div>Giờ đăng<b>${esc(queueTime(j))}</b></div><div>Số lần thử<b>${j.attempts||0}</b></div></div>${j.error?`<div class="error-box">${esc(j.error)}</div>`:''}<div class="card-actions">${['pending','failed'].includes(j.status)?`<button class="button small primary" data-queue-action="post-now">Đăng ngay</button><button class="button small" data-queue-action="defer">Hoãn 30p</button>`:''}${j.status==='failed'?`<button class="button small success" data-queue-action="retry">Thử lại</button>`:''}${j.status!=='running'?`<button class="button small danger" data-queue-action="delete">Xóa</button>`:''}</div></article>`}).join('');
  content.innerHTML=pageHead('YOUTUBE','Hàng đợi đăng',`${jobs.length} việc gần nhất`)+`<div class="card-list">${cards||'<div class="empty">Hàng đợi đang trống.</div>'}</div>`;
}

async function renderLogs() {
  content.innerHTML=pageHead('THEO DÕI','Nhật ký','Sự kiện trực tiếp và log trên máy',`<button class="button" data-action="reload-logs">↻ Nạp lại</button>`)+`<div class="tabs"><button class="tab-pill on" data-log-tab="events">Sự kiện</button><button class="tab-pill" data-log-tab="file">app.log</button></div><div id="log-content"><div class="loading"><div class="spinner"></div></div></div>`;
  $$('[data-log-tab]').forEach(x=>x.classList.toggle('on',x.dataset.logTab===activeLogTab));
  activeLogTab==='file' ? renderFileLog() : renderEventLog();
}
function renderEventLog() {
  activeLogTab='events';
  const target=$('#log-content'), request=++logRequest;
  if (!target) return;
  api('/api/events?limit=400').then(data=>{
    if (!target.isConnected || request!==logRequest) return;
    // Bản cũ ghi cả lượt hỏi /api/state mỗi ba giây, nên sự kiện thật bị trôi
    // mất; giờ máy chủ chỉ ghi lượt hỏng, còn đây lọc nốt bản ghi cũ.
    const rows=[...data.events].filter(ev=>ev.type!=='http').reverse();
    $('#log-content').innerHTML=`<div class="card-list">${rows.map(ev=>`<article class="event-card"><time>${fmtTime(ev.at)}</time><b>${esc(eventText[ev.type]||ev.type||'Sự kiện')}</b><p>${esc(eventSummary(ev))}</p>${ev.item?`<i class="event-item">${esc(state.items.find(x=>x.id===ev.item)?.name||ev.item)}</i>`:''}</article>`).join('')||'<div class="empty">Chưa có sự kiện nào từ lúc mở server.</div>'}</div>`;
  }).catch(e=>showToast(e.message,true));
}
function eventSummary(ev) {
  const copy={...ev}; delete copy.seq; delete copy.at; delete copy.type; delete copy.trace;
  if (copy.message) return copy.message;
  if (copy.error) return copy.error;
  return Object.entries(copy).slice(0,8).map(([k,v])=>`${k}: ${typeof v==='object'?JSON.stringify(v):v}`).join(' · ');
}
async function renderFileLog() {
  activeLogTab='file';
  const target=$('#log-content'), request=++logRequest;
  if (!target) return;
  $('#log-content').innerHTML='<div class="loading"><div class="spinner"></div></div>';
  try { const data=await api('/api/logs?lines=500'); if (!target.isConnected || request!==logRequest) return; $('#log-content').innerHTML=`<pre class="log-box">${esc(data.text||'Log trống.')}</pre>`; }
  catch(e){showToast(e.message,true)}
}

async function openDetail(id) {
  try {
    currentDetail=await api(`/api/items/${encodeURIComponent(id)}`);
    $('#detail-title').textContent=currentDetail.item.name;
    renderDetail('graph'); itemDialog.showModal();
  } catch(e){showToast(e.message,true)}
}
function renderDetail(tab='graph') {
  const d=currentDetail, item=d.item;
  const tabs=`<div class="tabs"><button class="tab-pill ${tab==='graph'?'on':''}" data-detail-tab="graph">Sơ đồ</button><button class="tab-pill ${tab==='tasks'?'on':''}" data-detail-tab="tasks">Tác vụ (${d.tasks.length})</button><button class="tab-pill ${tab==='events'?'on':''}" data-detail-tab="events">Sự kiện</button></div>`;
  if(tab==='tasks') {
    $('#detail-body').innerHTML=tabs+`<div class="card-list">${d.tasks.map(t=>`<article class="event-card"><time>#${t.index}</time><b>${esc(t.platform||'Tác vụ')} · ${esc(statusText[t.status]||t.status)}</b><p>${esc(t.error||t.output_file||t.prompt||'')}</p></article>`).join('')||'<div class="empty">Chưa có tác vụ.</div>'}</div>`; return;
  }
  if(tab==='events') {
    $('#detail-body').innerHTML=tabs+`<div class="card-list">${[...d.events].reverse().map(ev=>`<article class="event-card"><time>${fmtTime(ev.at)}</time><b>${esc(eventText[ev.type]||ev.type)}</b><p>${esc(eventSummary(ev))}</p></article>`).join('')||'<div class="empty">Chưa có sự kiện trong phiên này.</div>'}</div>`; return;
  }
  const info=Object.fromEntries((d.nodes||[]).map(n=>[n.id,n]));
  const nodeRows=item.blocks.map((b,i)=>{const n=info[b.id]||{};return `<button class="node-row" data-open-node="${esc(b.id)}"><span class="node-row-index">${i+1}</span><div><b>${esc(nodeLabel(b.type))}</b><span>${esc(n.detail||(b.enabled?'Chưa chạy':'Đang tắt'))}</span></div>${status(n.status||'pending')}</button>`}).join('');
  $('#detail-body').innerHTML=tabs+`<label class="field">Tên mục<input id="edit-name" value="${esc(item.name)}" maxlength="120"></label><label class="field">Thư mục lưu riêng (để trống dùng mặc định)<input id="edit-output" value="${esc(item.output_dir||'')}"></label>
    <button class="button primary wide" data-item-dialog-action="graph">▦ Mở bảng sơ đồ</button>
    <div class="editor-section"><h3>${item.blocks.length} node · ${(item.edges||[]).length} dây nối</h3><div class="node-rows">${nodeRows||'<div class="empty">Sơ đồ chưa có node nào.</div>'}</div></div>
    <div class="editor-section"><h3>Bằng chứng hoàn tất</h3>
      <p class="node-hint">${d.done_on_disk?'Mục này đã có đủ kết quả trên đĩa, "Chạy tất cả" sẽ bỏ qua.':'"Chạy tất cả" chỉ bỏ qua mục khi tìm thấy kết quả của node đích trong thư mục mang đúng tên mục hiện tại. Mục chạy xong từ bản cũ chưa có dấu này — bấm nút dưới để app đọc lại file thật rồi ghi dấu.'}</p>
      <button class="button ${d.done_on_disk?'':'primary'}" data-item-dialog-action="mark-done" ${d.done_on_disk?'disabled':''}>✓ Đánh dấu đã xong</button></div>
    <div class="dialog-actions"><button class="button danger" data-item-dialog-action="delete">Xóa mục</button><button class="button" data-item-dialog-action="duplicate">Nhân bản</button><button class="button primary" data-item-dialog-action="save">Lưu thay đổi</button></div>`;
}
function nodeLabel(type){return state.node_types.find(n=>n.type===type)?.label||type}
function collectDetail() {
  const item=structuredClone(currentDetail.item);
  item.name=$('#edit-name').value.trim()||'Mục'; item.output_dir=$('#edit-output').value.trim()||null;
  return item;
}

document.addEventListener('click', async event=>{
  const nav=event.target.closest('[data-view]'); if(nav){currentView=nav.dataset.view;render();return}
  const jump=event.target.closest('[data-view-jump]'); if(jump){currentView=jump.dataset.viewJump;render();return}
  const action=event.target.closest('[data-action]')?.dataset.action;
  try {
    if(action==='refresh'){await loadState(true)}
    if(action==='screen'){const img=$('#screen-image'); if(img)img.src=`/api/screenshot?t=${Date.now()}`}
    if(action==='run-all'){await api('/api/run-all',{method:'POST',body:{skip_completed:true}});showToast('Đã xếp hàng chạy tất cả');await loadState(true)}
    if(action==='stop-all'){if(confirm('Dừng mọi mục đang chạy và bỏ hàng chờ?')){await api('/api/stop-all',{method:'POST',body:{}});showToast('Đã gửi lệnh dừng');await loadState(true)}}
    if(action==='create'){const data=await api('/api/templates');$('#create-template').innerHTML='<option value="">Prompt → GPT mặc định</option>'+data.templates.map(t=>`<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('');createDialog.showModal()}
    if(action==='sync-profiles'){await api('/api/profiles/sync',{method:'POST',body:{}});showToast('Đã đồng bộ profile');await loadState(true)}
    if(action==='reload-logs'){renderLogs()}
  }catch(e){showToast(e.message,true)}

  const cardAction=event.target.closest('[data-item-action]');
  if(cardAction){const card=cardAction.closest('[data-id]'),id=card.dataset.id,kind=cardAction.dataset.itemAction;try{if(kind==='detail')return openDetail(id);if(kind==='graph')return openGraph(id);if(kind==='cancel')await api(`/api/items/${encodeURIComponent(id)}/cancel`,{method:'POST',body:{}});else await api(`/api/items/${encodeURIComponent(id)}/run`,{method:'POST',body:{fresh:kind==='fresh'}});showToast(kind==='cancel'?'Đã gửi lệnh dừng':'Đã bắt đầu chạy');await loadState(true)}catch(e){showToast(e.message,true)}}

  const role=event.target.closest('[data-role]');
  if(role){const card=role.closest('[data-profile]'),profile=state.profiles.find(p=>p.id===card.dataset.profile),value=role.dataset.role;let roles=[...(profile.roles||[])];roles=roles.includes(value)?roles.filter(x=>x!==value):[...roles,value];try{await api(`/api/profiles/${encodeURIComponent(profile.id)}/roles`,{method:'POST',body:{roles}});showToast('Đã lưu vai trò');await loadState(true)}catch(e){showToast(e.message,true)}}

  const queueAction=event.target.closest('[data-queue-action]');
  if(queueAction){const id=queueAction.closest('[data-job]').dataset.job,kind=queueAction.dataset.queueAction;if(kind==='delete'&&!confirm('Xóa việc này khỏi hàng đợi?'))return;try{await api(`/api/queue/${encodeURIComponent(id)}/${kind}`,{method:'POST',body:{minutes:30}});showToast('Đã cập nhật hàng đợi');await loadState(true)}catch(e){showToast(e.message,true)}}

  const tab=event.target.closest('[data-log-tab]'); if(tab){$$('[data-log-tab]').forEach(x=>x.classList.toggle('on',x===tab));tab.dataset.logTab==='file'?renderFileLog():renderEventLog()}
  const detailTab=event.target.closest('[data-detail-tab]');if(detailTab)renderDetail(detailTab.dataset.detailTab);
  const renameOne=event.target.closest('[data-rename-one]');
  if(renameOne){const id=renameOne.dataset.renameOne,item=state.items.find(x=>x.id===id);const value=prompt('Tên mới cho mục',item?.name||'');if(value&&value.trim()&&value.trim()!==item?.name){try{const detail=await api(`/api/items/${encodeURIComponent(id)}`);const body={...detail.item,name:value.trim()};await api(`/api/items/${encodeURIComponent(id)}/update`,{method:'POST',body});showToast('Đã đổi tên mục');await loadState(true);if(typeof refreshGraphName==='function')refreshGraphName(value.trim());}catch(e){showToast(e.message,true)}}return}
  const openNode=event.target.closest('[data-open-node]');if(openNode){const id=currentDetail.item.id;itemDialog.close();openGraph(id,openNode.dataset.openNode);return}
  const dialogAction=event.target.closest('[data-item-dialog-action]');
  if(dialogAction){const kind=dialogAction.dataset.itemDialogAction,id=currentDetail.item.id;try{if(kind==='graph'){itemDialog.close();return openGraph(id)}if(kind==='mark-done'){const r=await api(`/api/items/${encodeURIComponent(id)}/mark-done`,{method:'POST',body:{}});showToast(r.message||'Đã đánh dấu xong');currentDetail=await api(`/api/items/${encodeURIComponent(id)}`);renderDetail('graph');await loadState(true);return}if(kind==='save'){const item=collectDetail();currentDetail=await api(`/api/items/${encodeURIComponent(id)}/update`,{method:'POST',body:item});currentDetail=await api(`/api/items/${encodeURIComponent(id)}`);showToast('Đã lưu mục');renderDetail('graph')}if(kind==='duplicate'){const r=await api(`/api/items/${encodeURIComponent(id)}/duplicate`,{method:'POST',body:{}});showToast('Đã nhân bản');itemDialog.close();await loadState(true);openDetail(r.item.id)}if(kind==='delete'&&confirm('Xóa mục và toàn bộ tác vụ/hàng đăng gắn với nó?')){await api(`/api/items/${encodeURIComponent(id)}/delete`,{method:'POST',body:{}});itemDialog.close();showToast('Đã xóa mục');await loadState(true)}}catch(e){showToast(e.message,true)}}
  if(event.target.closest('[data-close-create]'))createDialog.close();
});

$('#refresh').addEventListener('click',()=>loadState(true));
$('#create-form').addEventListener('submit',async e=>{e.preventDefault();try{const r=await api('/api/items',{method:'POST',body:{name:$('#create-name').value.trim(),template_id:$('#create-template').value}});createDialog.close();showToast('Đã tạo mục');await loadState(true);openDetail(r.item.id)}catch(err){showToast(err.message,true)}});
window.addEventListener('online',()=>loadState(true));
loadState(true);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)loadState(true)});
setInterval(()=>{if(!document.hidden)loadState(false)},3000);
