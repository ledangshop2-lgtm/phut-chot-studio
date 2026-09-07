'use strict';
/* Ba màn hình còn thiếu của bản điện thoại: Cài đặt, Nuôi kênh, và Đổi tên
   hàng loạt.

   Cài đặt dựng từ /api/settings — mà API đó lại đọc thẳng bảng khai của hộp
   thoại Cài đặt trên máy, nên hai bên không bao giờ lệch nhau. Nuôi kênh làm
   đúng những việc cửa sổ "🌱 Nuôi kênh" làm: bật/tắt vòng nuôi, thêm/xóa kênh,
   gán profile-nước-chủ đề, chạy ngay, và xem nhật ký. */

(() => {
  const enc = encodeURIComponent;
  let settingsData = null;      // nhóm + giá trị máy chủ đang giữ
  let settingsDirty = {};       // path -> giá trị mới chưa lưu
  let settingsOpenGroup = 'exec';
  let nurtureData = null;
  let renameState = { plans: [], choices: [], format: '', fallback: '', date: '', move: true, chosen: null };

  // -- trang "Thêm" ------------------------------------------------------
  function renderMore() {
    const nurture = state?.nurture || {};
    content.innerHTML = pageHead('CÒN NỮA', 'Thêm', 'Nuôi kênh, cài đặt và nhật ký của máy')
      + `<div class="card-list">
        <button class="menu-card" data-view-jump="nurture"><b>🌱 Nuôi kênh</b>
          <span>${nurture.enabled ? 'Đang bật' : 'Đang tắt'} · ${(nurture.channels || []).length} kênh</span></button>
        <button class="menu-card" data-view-jump="settings"><b>⚙️ Cài đặt</b>
          <span>Thư mục, số luồng, Flow, Edit, VPN, nhịp nuôi kênh</span></button>
        <button class="menu-card" data-view-jump="logs"><b>≡ Nhật ký</b>
          <span>Sự kiện engine và app.log trên máy</span></button>
        <button class="menu-card" data-action="rename-items"><b>✎ Đổi tên mục hàng loạt</b>
          <span>Đặt tên theo kênh đăng + ngày: YT 001_${new Date().toLocaleDateString('vi-VN', {day: '2-digit', month: '2-digit'}).replace('/', '-')}</span></button>
        <button class="menu-card" data-action="sync-profiles"><b>⟳ Đồng bộ profile</b>
          <span>Đọc lại danh sách profile từ GPM</span></button>
      </div>`;
  }

  // -- Cài đặt -----------------------------------------------------------
  async function renderSettings() {
    if (!settingsData) {
      content.innerHTML = pageHead('MÁY', 'Cài đặt', 'Đang đọc cấu hình…')
        + '<div class="loading"><div class="spinner"></div></div>';
      try { settingsData = await api('/api/settings'); }
      catch (error) {
        if (currentView !== 'settings') return;
        content.innerHTML = pageHead('MÁY', 'Cài đặt', 'Không đọc được cấu hình')
          + `<div class="empty">${esc(error.message)}</div>`;
        return;
      }
    }
    if (currentView !== 'settings') return;
    const dirty = Object.keys(settingsDirty).length;
    const groups = settingsData.groups.map(group => {
      const open = settingsOpenGroup === group.key;
      const body = open
        ? `<div class="settings-body">${group.note ? `<p class="node-hint">${esc(group.note)}</p>` : ''}
           ${group.fields.map(fieldHtml).join('')}</div>`
        : '';
      return `<section class="settings-group ${open ? 'on' : ''}">
        <button class="settings-head" data-settings-group="${esc(group.key)}">
          <b>${esc(group.title)}</b><span>${group.fields.length} ô</span><i>${open ? '▾' : '▸'}</i></button>${body}</section>`;
    }).join('');
    content.innerHTML = pageHead('MÁY', 'Cài đặt',
      'Cùng những ô như Cài đặt trên máy — lưu là ghi vào config/settings.json',
      `<button class="button primary" data-action="save-settings" ${dirty ? '' : 'disabled'}>Lưu${dirty ? ` (${dirty})` : ''}</button>`)
      + `<p class="node-hint">${esc(settingsData.note || '')}</p>${groups}`;
  }

  function fieldValue(field) {
    return field.path in settingsDirty ? settingsDirty[field.path] : field.value;
  }

  function fieldHtml(field) {
    const value = fieldValue(field);
    const attr = `data-setting="${esc(field.path)}" data-kind="${esc(field.kind)}"`;
    const changed = field.path in settingsDirty ? ' changed' : '';
    let control;
    if (field.kind === 'bool') {
      control = `<label class="switch"><input type="checkbox" ${attr} ${value ? 'checked' : ''}><span></span></label>`;
    } else if (field.kind === 'choice') {
      control = `<select ${attr}>${(field.options || []).map(option =>
        `<option value="${esc(option)}" ${String(option) === String(value) ? 'selected' : ''}>${esc(option)}</option>`).join('')}</select>`;
    } else if (field.kind === 'int' || field.kind === 'float') {
      control = `<input type="number" inputmode="decimal" step="${field.kind === 'int' ? 1 : 0.1}" ${attr} value="${esc(value ?? 0)}">`;
    } else if (field.kind === 'range') {
      const [low, high] = Array.isArray(value) ? value : [0, 0];
      control = `<div class="range-row"><input type="number" inputmode="decimal" step="0.1" ${attr} data-edge="0" value="${esc(low)}">
        <span>→</span><input type="number" inputmode="decimal" step="0.1" ${attr} data-edge="1" value="${esc(high)}"></div>`;
    } else if (field.kind === 'folder' || field.kind === 'file') {
      control = `<div class="path-row"><input type="text" ${attr} value="${esc(value ?? '')}" placeholder="Chưa đặt">
        <button class="button small" data-setting-browse="${esc(field.kind)}" data-for="${esc(field.path)}">Chọn…</button></div>`;
    } else if (field.kind === 'multi') {
      const chosen = new Set((value || []).map(String));
      control = `<div class="chip-wrap" ${attr}>${(field.options || []).map(option =>
        `<button class="role-chip ${chosen.has(String(option)) ? 'on' : ''}" data-multi-option="${esc(option)}">${esc(option)}</button>`).join('')}</div>`;
    } else {
      control = `<input type="text" ${attr} value="${esc(value ?? '')}">`;
    }
    return `<label class="param-row${changed}"><span class="param-label">${esc(field.label)}</span>${control}</label>`;
  }

  function readSetting(element) {
    const path = element.dataset.setting, kind = element.dataset.kind;
    if (!path) return;
    if (kind === 'bool') settingsDirty[path] = element.checked;
    else if (kind === 'int') settingsDirty[path] = Math.round(Number(element.value) || 0);
    else if (kind === 'float') settingsDirty[path] = Number(element.value) || 0;
    else if (kind === 'range') {
      const row = element.closest('.range-row');
      settingsDirty[path] = [...row.querySelectorAll('input')].map(input => Number(input.value) || 0);
    } else settingsDirty[path] = element.value;
  }

  async function saveSettings() {
    if (!Object.keys(settingsDirty).length) return;
    try {
      await api('/api/settings', { method: 'POST', body: { values: settingsDirty } });
      settingsDirty = {};
      settingsData = null;
      showToast('Đã lưu cài đặt vào máy');
      renderSettings();
    } catch (error) { showToast(error.message, true); }
  }

  // -- Nuôi kênh ---------------------------------------------------------
  async function renderNurture(reload = true) {
    if (reload || !nurtureData) {
      try { nurtureData = await api('/api/nurture'); }
      catch (error) {
        if (currentView !== 'nurture') return;
        content.innerHTML = pageHead('KÊNH', 'Nuôi kênh', 'Không đọc được')
          + `<div class="empty">${esc(error.message)}</div>`;
        return;
      }
    }
    if (currentView !== 'nurture') return;
    const data = nurtureData;
    const profiles = state?.profiles || [];
    const channels = data.channels.map(channel => `
      <article class="channel-card" data-channel="${esc(channel.id)}">
        <div class="workflow-head"><div><h3>${esc(channel.profile_label)}</h3>
          <p>${channel.videos_watched || 0} video · ${channel.comments_posted || 0} comment · lượt sau ${when(channel.next_run_at)}</p></div>
          <label class="switch"><input type="checkbox" data-channel-field="enabled" ${channel.enabled ? 'checked' : ''}><span></span></label></div>
        ${channel.last_error ? `<div class="error-box">${esc(channel.last_error)}</div>` : ''}
        <label class="param-row"><span class="param-label">Profile (kênh)</span>
          <select data-channel-field="profile_id">${profiles.map(profile =>
            `<option value="${esc(profile.id)}" ${profile.id === channel.profile_id ? 'selected' : ''}>${esc(profile.name || profile.id)}</option>`).join('')
            || `<option value="">(chưa đồng bộ profile)</option>`}</select></label>
        <label class="param-row"><span class="param-label">Nước — quyết định tiếng đi tìm kiếm</span>
          <select data-channel-field="country">${data.countries.map(country =>
            `<option value="${esc(country.code)}" ${country.code === String(channel.country || '').toUpperCase() ? 'selected' : ''}>${esc(country.label)}</option>`).join('')}</select></label>
        <label class="param-row"><span class="param-label">Ngôn ngữ (trống = ${esc(channel.language_hint || '')})</span>
          <input type="text" data-channel-field="language" value="${esc(channel.language || '')}"></label>
        <label class="param-row"><span class="param-label">Chủ đề</span>
          <input type="text" data-channel-field="topic" value="${esc(channel.topic || '')}" placeholder="vd: kinh tế Hàn Quốc, nấu ăn tại nhà"></label>
        <div class="card-actions"><button class="button small primary" data-channel-action="run-now">▶ Chạy ngay</button>
          <button class="button small danger" data-channel-action="delete">Xóa kênh</button></div>
      </article>`).join('');
    const log = (data.log || []).slice(0, 60).map(row =>
      `<article class="event-card"><time>${fmtTime(row.at)}</time><b>${esc(row.kind || 'việc')}</b><p>${esc(row.title || '')} ${esc(row.detail || '')}</p></article>`).join('');
    content.innerHTML = pageHead('KÊNH', 'Nuôi kênh',
      `${data.running ? 'Vòng nuôi đang chạy' : 'Vòng nuôi đang tắt'} · ${data.active} kênh trong phiên`,
      `<button class="button ${data.running ? 'danger' : 'primary'}" data-action="nurture-power">${data.running ? '■ Tắt nuôi' : '▶ Bật nuôi'}</button>`)
      + (data.missing ? `<div class="error-box">${esc(data.missing)}</div>` : '')
      + `<div class="toolbar"><button class="button small" data-action="nurture-add">＋ Thêm kênh</button>
         <button class="button small ghost" data-action="nurture-reload">↻ Làm mới</button></div>
        <div class="card-list">${channels || '<div class="empty">Chưa có kênh nào. Bấm ＋ Thêm kênh.</div>'}</div>
        <section class="section"><div class="section-title"><h2>Nhật ký nuôi</h2></div>
          <div class="card-list">${log || '<div class="empty">Chưa có lượt nuôi nào.</div>'}</div></section>`;
  }

  function when(value) {
    return value ? fmtTime(value) : 'ngay lượt tới';
  }

  async function channelPatch(id, body) {
    try {
      await api(`/api/nurture/channels/${enc(id)}/update`, { method: 'POST', body });
      nurtureData = null;
    } catch (error) { showToast(error.message, true); }
  }

  // -- Đổi tên hàng loạt -------------------------------------------------
  async function openRename() {
    const today = new Date();
    renameState.date = renameState.date
      || `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
    renameState.chosen = renameState.chosen || new Set((state?.items || []).map(item => item.id));
    document.querySelector('#rename-dialog').showModal();
    await refreshRename();
  }

  async function refreshRename() {
    const body = document.querySelector('#rename-body');
    if (!renameState.plans.length) body.innerHTML = '<div class="loading"><div class="spinner"></div></div>';
    let preview;
    try {
      preview = await api('/api/rename/preview', {
        method: 'POST',
        body: {
          items: [...renameState.chosen], fallback: renameState.fallback,
          date_format: renameState.format || undefined,
          when: renameState.date ? new Date(`${renameState.date}T12:00:00`).getTime() / 1000 : undefined,
        },
      });
    } catch (error) { body.innerHTML = `<div class="empty">${esc(error.message)}</div>`; return; }
    renameState.plans = preview.plans;
    renameState.choices = preview.date_choices;
    renameState.format = renameState.format || preview.default_format;
    const byId = Object.fromEntries((state?.items || []).map(item => [item.id, item]));
    const rows = (state?.items || []).map(item => {
      const plan = renameState.plans.find(p => p.item_id === item.id);
      const on = renameState.chosen.has(item.id);
      const note = !on ? 'Không đổi'
        : plan?.running ? 'Đang chạy — bỏ qua'
        : plan?.reason ? plan.reason
        : !plan?.changed ? 'Đã đúng tên'
        : plan.source === 'profile' ? `theo kênh ${plan.profile_name}` : 'tên mặc định';
      return `<button class="rename-row ${on ? 'on' : ''}" data-rename-toggle="${esc(item.id)}">
        <i>${on ? '☑' : '☐'}</i>
        <div><b>${esc(item.name)}</b><span>${on && plan?.new_name ? '→ ' + esc(plan.new_name) : '—'} · ${esc(note)}</span></div></button>`;
    }).join('');
    const changing = renameState.plans.filter(p => p.changed && !p.running && renameState.chosen.has(p.item_id));
    body.innerHTML = `
      <p class="node-hint">Tên mới lấy theo <b>profile mà node Đăng YouTube đang trỏ tới</b> + ngày.
        Mục không có node đăng sẽ dùng tên mặc định bên dưới. Thư mục kết quả được dời theo tên mới.</p>
      <label class="param-row"><span class="param-label">Tên mặc định (mục không có kênh)</span>
        <input type="text" id="rename-fallback" value="${esc(renameState.fallback)}" placeholder="vd: nháp"></label>
      <label class="param-row"><span class="param-label">Dạng ngày</span>
        <select id="rename-format">${renameState.choices.map(choice =>
          `<option value="${esc(choice.format)}" ${choice.format === renameState.format ? 'selected' : ''}>${esc(choice.label)}</option>`).join('')}</select></label>
      <label class="param-row"><span class="param-label">Ngày dùng trong tên</span>
        <input type="date" id="rename-date" value="${esc(renameState.date)}"></label>
      <label class="param-row"><span class="param-label">Dời luôn thư mục kết quả (nên bật)</span>
        <label class="switch"><input type="checkbox" id="rename-move" ${renameState.move ? 'checked' : ''}><span></span></label></label>
      <div class="toolbar"><button class="button small ghost" data-rename-all="1">Chọn tất cả</button>
        <button class="button small ghost" data-rename-all="0">Bỏ chọn</button></div>
      <div class="rename-list">${rows || '<div class="empty">Chưa có mục nào.</div>'}</div>`;
    document.querySelector('#rename-count').textContent = `${changing.length} mục sẽ đổi tên`;
    document.querySelector('#rename-apply').disabled = !changing.length;
  }

  async function applyRename() {
    try {
      const result = await api('/api/rename/apply', {
        method: 'POST',
        body: {
          items: [...renameState.chosen], fallback: renameState.fallback,
          date_format: renameState.format, move_output: renameState.move,
          when: renameState.date ? new Date(`${renameState.date}T12:00:00`).getTime() / 1000 : undefined,
        },
      });
      document.querySelector('#rename-dialog').close();
      renameState.plans = [];
      showToast(`Đã đổi tên ${result.renamed} mục` + (result.moved ? `, dời ${result.moved} thư mục` : ''));
      if (result.errors?.length) showToast(result.errors[0], true);
      await loadState(true);
    } catch (error) { showToast(error.message, true); }
  }

  // -- sự kiện ------------------------------------------------------------
  document.addEventListener('click', async event => {
    const action = event.target.closest('[data-action]')?.dataset.action;
    if (action === 'save-settings') saveSettings();
    if (action === 'rename-items') openRename();
    if (action === 'nurture-reload') renderNurture(true);
    if (action === 'nurture-add') {
      try { await api('/api/nurture/channels', { method: 'POST', body: {} }); showToast('Đã thêm kênh'); renderNurture(true); }
      catch (error) { showToast(error.message, true); }
    }
    if (action === 'nurture-power') {
      try {
        await api('/api/nurture', { method: 'POST', body: { enabled: !nurtureData?.running } });
        showToast(nurtureData?.running ? 'Đã tắt vòng nuôi' : 'Đã bật vòng nuôi');
        renderNurture(true);
      } catch (error) { showToast(error.message, true); }
    }

    const group = event.target.closest('[data-settings-group]')?.dataset.settingsGroup;
    if (group) { settingsOpenGroup = settingsOpenGroup === group ? '' : group; renderSettings(); }

    const browse = event.target.closest('[data-setting-browse]');
    if (browse && typeof browseForPath === 'function') {
      const picked = await browseForPath(browse.dataset.settingBrowse,
        String(fieldValue({ path: browse.dataset.for, value: '' }) || ''));
      if (picked) { settingsDirty[browse.dataset.for] = picked; renderSettings(); }
    }

    const multi = event.target.closest('[data-multi-option]');
    if (multi) {
      const wrap = multi.closest('[data-setting]');
      const path = wrap.dataset.setting;
      const field = settingsData.groups.flatMap(g => g.fields).find(f => f.path === path);
      const current = new Set((fieldValue(field) || []).map(String));
      const option = multi.dataset.multiOption;
      current.has(option) ? current.delete(option) : current.add(option);
      settingsDirty[path] = (field.options || []).filter(value => current.has(String(value)));
      renderSettings();
    }

    const channelAction = event.target.closest('[data-channel-action]');
    if (channelAction) {
      const id = channelAction.closest('[data-channel]').dataset.channel;
      const kind = channelAction.dataset.channelAction;
      if (kind === 'delete' && !confirm('Bỏ kênh này khỏi danh sách nuôi?')) return;
      try {
        await api(`/api/nurture/channels/${enc(id)}/${kind}`, { method: 'POST', body: {} });
        showToast(kind === 'delete' ? 'Đã xóa kênh' : 'Kênh sẽ chạy ở lượt kế tiếp');
        renderNurture(true);
      } catch (error) { showToast(error.message, true); }
    }

    const toggle = event.target.closest('[data-rename-toggle]')?.dataset.renameToggle;
    if (toggle) {
      renameState.chosen.has(toggle) ? renameState.chosen.delete(toggle) : renameState.chosen.add(toggle);
      refreshRename();
    }
    const all = event.target.closest('[data-rename-all]')?.dataset.renameAll;
    if (all !== undefined) {
      renameState.chosen = all === '1' ? new Set((state?.items || []).map(item => item.id)) : new Set();
      refreshRename();
    }
  });

  document.addEventListener('change', event => {
    const setting = event.target.closest('[data-setting]');
    if (setting && setting.dataset.kind !== 'multi') {
      readSetting(setting);
      const head = document.querySelector('[data-action="save-settings"]');
      if (head) {
        head.disabled = false;
        head.textContent = `Lưu (${Object.keys(settingsDirty).length})`;
      }
      setting.closest('.param-row')?.classList.add('changed');
    }
    const channelField = event.target.closest('[data-channel-field]');
    if (channelField) {
      const id = channelField.closest('[data-channel]').dataset.channel;
      const key = channelField.dataset.channelField;
      const value = key === 'enabled' ? channelField.checked : channelField.value;
      channelPatch(id, { [key]: value });
    }
    if (event.target.id === 'rename-fallback') { renameState.fallback = event.target.value; refreshRename(); }
    if (event.target.id === 'rename-format') { renameState.format = event.target.value; refreshRename(); }
    if (event.target.id === 'rename-date') { renameState.date = event.target.value; refreshRename(); }
    if (event.target.id === 'rename-move') renameState.move = event.target.checked;
  });

  document.addEventListener('DOMContentLoaded', () => {
    document.querySelector('#rename-apply').addEventListener('click', applyRename);
  }, { once: true });
  if (document.readyState !== 'loading') {
    document.querySelector('#rename-apply').addEventListener('click', applyRename);
  }

  extraViews.more = renderMore;
  extraViews.settings = renderSettings;
  extraViews.nurture = () => renderNurture(true);
  window.openRenameSheet = openRename;
})();
