'use strict';
/* Bảng sơ đồ node trên điện thoại.

   Cùng dữ liệu và cùng luật với bảng trên máy: node vẽ theo đúng kích thước /
   màu / cổng của desktop, nối dây cấm vòng lặp và cấm trùng, tham số dựng từ
   chính SPEC của từng file node. Mọi thay đổi — kéo node, sửa tham số, thêm
   node, nối/xóa dây — được ghi xuống /api/items/<id>/update ngay, nên tắt máy
   mở lại vẫn còn. */

(() => {
  // Trùng khít với app/ui/graph_editor.py để hai màn hình nhìn giống nhau.
  const NODE_W = 172, HEADER_H = 30, ROW_H = 24, DETAIL_H = 24, PORT_R = 7;
  const CATEGORY_COLOR = {
    platform: '#2f6df6', source: '#0ea5a4', transform: '#d97706', other: '#7c5cff',
  };
  const STATUS_COLOR = {
    running: '#f59e0b', success: '#22c55e', failed: '#ef4444', reused: '#38bdf8',
    waiting: '#38bdf8', retry: '#f59e0b', pending: '#94a3b8',
  };
  const ROW_STATUS = {
    success: 'Thành công', pending: 'Chờ', failed: 'Thất bại', reused: 'Dùng lại',
    running: 'Đang chạy', cancelled: 'Đã dừng', retry: 'Thử lại',
  };

  const G = {
    id: null, item: null, status: {}, summary: null,
    view: { x: 0, y: 0, k: 1 },
    dirty: false, saving: false, saveAgain: false, saveTimer: null, savePromise: null,
    openRequest: 0, polling: false,
    link: null, selectedEdge: null, selectedNode: null,
    openNode: null, nodeTab: 'params', rows: {},
    voices: null, pollTimer: null, dragging: false,
  };

  const dlg = () => document.querySelector('#graph-dialog');
  const nodeDialog = () => document.querySelector('#node-dialog');
  const stage = () => document.querySelector('#graph-stage');
  const svgRoot = () => document.querySelector('#graph-root');
  const enc = encodeURIComponent;

  // -- tra cứu spec ------------------------------------------------------
  function specOf(type) {
    const found = (state?.node_types || []).find(n => n.type === type);
    return found || { type, label: type, category: 'other', params: [], inputs: [''], outputs: [''], swap: [] };
  }
  function inLabels(block) { return specOf(block.type).inputs || []; }
  function outLabels(block) {
    const spec = specOf(block.type);
    if (spec.branchable) {
      const custom = (block.params?.outputs || []).map(v => String(v).trim()).filter(Boolean);
      if (custom.length) return custom;
    }
    return (spec.outputs || ['']).length ? spec.outputs : [''];
  }
  function nodeHeight(block) {
    const rows = Math.max(inLabels(block).length, outLabels(block).length, 1);
    return HEADER_H + rows * ROW_H + DETAIL_H + 10;
  }
  function portPos(block, kind, index) {
    return {
      x: block.x + (kind === 'out' ? NODE_W : 0),
      y: block.y + HEADER_H + (index + 0.5) * ROW_H,
    };
  }
  function blockOf(id) { return (G.item?.blocks || []).find(b => b.id === id); }
  function producesImages(block) {
    return !!specOf(block.type).image_capable
      && ['image', 'img', 'ảnh', 'anh'].includes(String(block.params?.output_kind || 'txt').trim().toLowerCase());
  }
  function clip(text, max) {
    const value = String(text ?? '');
    return value.length > max ? value.slice(0, max - 1) + '…' : value;
  }

  // -- lưu ---------------------------------------------------------------
  function setSaveState(text, kind = '') {
    const el = document.querySelector('#graph-save');
    if (el) { el.textContent = text; el.className = kind; }
  }
  function markDirty() {
    G.dirty = true;
    setSaveState('Chưa lưu', 'pending');
    clearTimeout(G.saveTimer);
    G.saveTimer = setTimeout(saveGraph, 700);
  }
  function saveGraph() {
    clearTimeout(G.saveTimer);
    if (!G.item || !G.id) return Promise.resolve(false);
    if (G.saving) { G.saveAgain = true; return G.savePromise; }
    G.saving = true;
    G.savePromise = (async () => {
      do {
        G.saveAgain = false;
        G.dirty = false;
        setSaveState('Đang lưu…', 'pending');
        const itemId = G.id;
        const payload = structuredClone({
          name: G.item.name, output_dir: G.item.output_dir,
          blocks: G.item.blocks, edges: G.item.edges, retry_policy: G.item.retry_policy,
        });
        try {
          const result = await api(`/api/items/${enc(itemId)}/update`, {method:'POST', body:payload});
          if (G.id !== itemId) return false;
          if (result.item && !G.dirty && !G.saveAgain && !nodeDialog().open) adopt(result.item);
          setSaveState(G.dirty ? 'Chưa lưu' : 'Đã lưu', G.dirty ? 'pending' : 'ok');
        } catch (error) {
          G.dirty = true;
          setSaveState('Chưa lưu được', 'error');
          showToast(error.message, true);
          return false;
        }
      } while (G.dirty || G.saveAgain);
      return true;
    })().finally(() => { G.saving = false; G.savePromise = null; });
    return G.savePromise;
  }
  function adopt(item) {
    G.item = structuredClone(item);
    document.querySelector('#graph-name').textContent = G.item.name;
    render();
    if (nodeDialog().open && G.openNode && !blockOf(G.openNode)) nodeDialog().close();
  }

  // -- mở / đóng ---------------------------------------------------------
  async function openGraph(itemId) {
    const request = ++G.openRequest;
    if ((G.dirty || G.saving) && !await saveGraph()) return;
    try {
      const detail = await api(`/api/items/${enc(itemId)}`);
      if (request !== G.openRequest) return;
      clearTimeout(G.saveTimer);
      G.dirty = G.saveAgain = false;
      G.id = itemId;
      G.item = structuredClone(detail.item);
      G.status = Object.fromEntries((detail.nodes || []).map(n => [n.id, n]));
      G.summary = detail;
      G.selectedEdge = G.selectedNode = G.link = null;
      G.rows = {};
      document.querySelector('#graph-name').textContent = G.item.name;
      setSaveState('Đã lưu', 'ok');
      if (needsLayout()) { autoLayout(); markDirty(); }
      render();
      updateHeader(detail);
      if (!dlg().open) dlg().showModal();
      fitView();
      startPoll();
    } catch (error) { showToast(error.message, true); }
  }
  async function closeGraph() {
    if ((G.dirty || G.saving) && !await saveGraph()) return;
    ++G.openRequest;
    stopPoll();
    clearTimeout(G.saveTimer);
    if (nodeDialog().open) nodeDialog().close();
    dlg().close();
    G.id = null;
    if (typeof loadState === 'function') loadState(true);
  }
  function startPoll() { stopPoll(); G.pollTimer = setInterval(pollDetail, 4000); }
  function stopPoll() { clearInterval(G.pollTimer); G.pollTimer = null; }

  async function pollDetail() {
    if (!G.id || document.hidden || G.dragging || G.polling) return;
    const itemId = G.id;
    G.polling = true;
    try {
      const detail = await api(`/api/items/${enc(itemId)}`);
      if (G.id !== itemId || !dlg().open) return;
      G.status = Object.fromEntries((detail.nodes || []).map(n => [n.id, n]));
      G.summary = detail;
      updateHeader(detail);
      const mine = JSON.stringify([G.item.blocks, G.item.edges, G.item.name]);
      const theirs = JSON.stringify([detail.item.blocks, detail.item.edges, detail.item.name]);
      // Sơ đồ vừa bị sửa ở chỗ khác (máy tính, tab khác) và mình không có gì
      // chưa lưu — lấy bản của máy chủ về, không thì giữ nguyên bản đang sửa.
      if (mine !== theirs && !G.dirty && !G.saving && !nodeDialog().open) adopt(detail.item);
      else render();
    } catch (error) { /* mất sóng: lần sau thử lại */ }
    finally { G.polling = false; }
  }

  function updateHeader(detail) {
    const running = !!detail?.running;
    const button = document.querySelector('#graph-run');
    button.textContent = running ? '■' : '▶';
    button.classList.toggle('danger', running);
    button.setAttribute('aria-label', running ? 'Dừng mục' : 'Chạy mục');
  }

  // -- tự sắp xếp --------------------------------------------------------
  function needsLayout() {
    const blocks = G.item.blocks;
    return blocks.length > 1 && blocks.every(b => !Number(b.x) && !Number(b.y));
  }
  function autoLayout() {
    const blocks = G.item.blocks;
    const adjacency = {}, indegree = {};
    blocks.forEach(b => { adjacency[b.id] = []; indegree[b.id] = 0; });
    for (const edge of G.item.edges) {
      if (!adjacency[edge.source] || indegree[edge.target] === undefined) continue;
      adjacency[edge.source].push(edge.target);
      indegree[edge.target] += 1;
    }
    const depth = {}, remaining = { ...indegree };
    const queue = blocks.filter(b => !indegree[b.id]).map(b => b.id);
    queue.forEach(id => { depth[id] = 0; });
    while (queue.length) {
      const id = queue.shift();
      for (const next of adjacency[id] || []) {
        depth[next] = Math.max(depth[next] ?? 0, (depth[id] || 0) + 1);
        if (--remaining[next] === 0) queue.push(next);
      }
    }
    const columns = {};
    for (const block of blocks) {
      const column = depth[block.id] ?? 0;
      (columns[column] ||= []).push(block);
    }
    for (const [column, list] of Object.entries(columns)) {
      let y = 40;
      for (const block of list) {
        block.x = 40 + Number(column) * (NODE_W + 96);
        block.y = y;
        y += nodeHeight(block) + 34;
      }
    }
  }

  // -- vẽ ----------------------------------------------------------------
  function render() {
    if (!G.item) return;
    const parts = [];
    for (const edge of G.item.edges) {
      const path = edgePath(edge);
      if (!path) continue;
      const selected = G.selectedEdge === edge.id;
      parts.push(`<path class="gedge${selected ? ' on' : ''}" d="${path}"></path>`);
    }
    for (const edge of G.item.edges) {
      const path = edgePath(edge);
      if (path) parts.push(`<path class="gedge-hit" data-edge="${esc(edge.id)}" d="${path}"></path>`);
    }
    for (const block of G.item.blocks) parts.push(nodeSvg(block));
    parts.push('<path id="graph-temp-link" class="gedge temp" d=""></path>');
    svgRoot().innerHTML = parts.join('');
    applyView();
    renderSelectionBar();
    renderHint();
  }

  function edgePath(edge) {
    const source = blockOf(edge.source), target = blockOf(edge.target);
    if (!source || !target) return '';
    const a = portPos(source, 'out', Math.min(edge.source_port || 0, outLabels(source).length - 1));
    const b = portPos(target, 'in', Math.min(edge.target_port || 0, Math.max(inLabels(target).length - 1, 0)));
    return curve(a, b);
  }
  function curve(a, b) {
    const dx = Math.max(46, Math.abs(b.x - a.x) * 0.5);
    return `M ${a.x} ${a.y} C ${a.x + dx} ${a.y}, ${b.x - dx} ${b.y}, ${b.x} ${b.y}`;
  }

  function nodeSvg(block) {
    const spec = specOf(block.type);
    const ins = inLabels(block), outs = outLabels(block);
    const rows = Math.max(ins.length, outs.length, 1);
    const height = nodeHeight(block);
    const color = block.enabled ? (CATEGORY_COLOR[spec.category] || CATEGORY_COLOR.other) : '#6b7280';
    const info = G.status[block.id] || {};
    const dot = STATUS_COLOR[info.status] || '#94a3b8';
    const portColor = spec.branchable ? (producesImages(block) ? '#22c55e' : '#e5484d') : '#e2e8f0';
    const selected = G.selectedNode === block.id;
    const out = [`<g class="gnode${selected ? ' on' : ''}" data-node="${esc(block.id)}" transform="translate(${block.x},${block.y})">`];
    out.push(`<rect class="gnode-body" width="${NODE_W}" height="${height}" rx="13" fill="${color}" fill-opacity="${block.enabled ? 1 : .55}"></rect>`);
    out.push(`<rect width="${NODE_W}" height="${HEADER_H}" rx="13" fill="#ffffff" fill-opacity=".12"></rect>`);
    out.push(`<text class="gnode-title" x="11" y="20">${esc(clip(spec.label, 17))}</text>`);
    out.push(`<circle cx="${NODE_W - 15}" cy="15" r="6" fill="${dot}"></circle>`);
    if (!block.enabled) out.push(`<text class="gnode-off" x="${NODE_W - 30}" y="20" text-anchor="end">TẮT</text>`);

    for (let i = 0; i < rows; i++) {
      const y = HEADER_H + (i + 0.5) * ROW_H;
      if (i < ins.length) {
        out.push(`<circle class="gport" cx="0" cy="${y}" r="${PORT_R}" fill="#e2e8f0"></circle>`);
        out.push(`<circle class="gport-hit" data-port="in:${i}" data-node-id="${esc(block.id)}" cx="0" cy="${y}" r="19"></circle>`);
        if (ins[i]) out.push(`<text class="gnode-row" x="12" y="${y + 4}">${esc(clip(ins[i], 12))}</text>`);
      }
      if (i < outs.length) {
        out.push(`<circle class="gport" cx="${NODE_W}" cy="${y}" r="${PORT_R}" fill="${portColor}"></circle>`);
        out.push(`<circle class="gport-hit" data-port="out:${i}" data-node-id="${esc(block.id)}" cx="${NODE_W}" cy="${y}" r="19"></circle>`);
        if (outs[i]) out.push(`<text class="gnode-row" x="${NODE_W - 12}" y="${y + 4}" text-anchor="end">${esc(clip(outs[i], 12))}</text>`);
      }
    }
    const footY = height - DETAIL_H - 5;
    const label = info.detail ? clip(info.detail, 22) : 'Chi tiết';
    out.push(`<g data-detail="${esc(block.id)}"><rect x="8" y="${footY}" width="${NODE_W - 16}" height="${DETAIL_H}" rx="8" fill="#ffffff" fill-opacity=".16"></rect>`);
    out.push(`<text class="gnode-foot" x="${NODE_W / 2}" y="${footY + 16}" text-anchor="middle">${esc(label)}</text></g>`);
    out.push('</g>');
    return out.join('');
  }

  // -- khung nhìn --------------------------------------------------------
  function applyView() {
    svgRoot().setAttribute('transform', `translate(${G.view.x},${G.view.y}) scale(${G.view.k})`);
    const zoom = document.querySelector('#graph-zoom');
    if (zoom) zoom.textContent = `${Math.round(G.view.k * 100)}%`;
  }
  function bounds() {
    const blocks = G.item?.blocks || [];
    if (!blocks.length) return { x: 0, y: 0, w: NODE_W, h: 120 };
    const xs = blocks.map(b => b.x), ys = blocks.map(b => b.y);
    const x = Math.min(...xs), y = Math.min(...ys);
    const w = Math.max(...blocks.map(b => b.x + NODE_W)) - x;
    const h = Math.max(...blocks.map(b => b.y + nodeHeight(b))) - y;
    return { x, y, w, h };
  }
  function fitView() {
    const box = stage().getBoundingClientRect();
    const area = bounds();
    const k = Math.max(0.22, Math.min(1.3, Math.min((box.width - 36) / area.w, (box.height - 36) / area.h)));
    G.view.k = k;
    G.view.x = (box.width - area.w * k) / 2 - area.x * k;
    G.view.y = (box.height - area.h * k) / 2 - area.y * k;
    applyView();
  }
  function zoomBy(factor) {
    const box = stage().getBoundingClientRect();
    const k = Math.max(0.22, Math.min(2.6, G.view.k * factor));
    const cx = box.width / 2, cy = box.height / 2;
    G.view.x = cx - (cx - G.view.x) * (k / G.view.k);
    G.view.y = cy - (cy - G.view.y) * (k / G.view.k);
    G.view.k = k;
    applyView();
  }
  function toWorld(clientX, clientY) {
    const box = stage().getBoundingClientRect();
    return { x: (clientX - box.left - G.view.x) / G.view.k, y: (clientY - box.top - G.view.y) / G.view.k };
  }

  // -- chạm / kéo --------------------------------------------------------
  const pointers = new Map();
  let mode = null, moved = false, startClient = null, dragBlock = null, dragOffset = null, pinch = null;

  function onPointerDown(event) {
    if (!G.item) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinch = {
        distance: Math.hypot(a.x - b.x, a.y - b.y) || 1,
        center: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
        view: { ...G.view },
      };
      mode = 'pinch';
      G.dragging = true;
      return;
    }
    if (pointers.size > 2) return;
    startClient = { x: event.clientX, y: event.clientY };
    moved = false;
    stage().setPointerCapture?.(event.pointerId);

    const portEl = event.target.closest?.('[data-port]');
    const detailEl = event.target.closest?.('[data-detail]');
    const nodeEl = event.target.closest?.('[data-node]');
    const edgeEl = event.target.closest?.('[data-edge]');

    if (portEl) {
      const [kind, index] = portEl.dataset.port.split(':');
      const nodeId = portEl.dataset.nodeId;
      if (G.link && G.link.pending) { finishLink(nodeId, kind, Number(index)); mode = 'done'; return; }
      G.link = { node: nodeId, kind, index: Number(index), pending: false };
      mode = 'link';
      G.dragging = true;
      renderHint();
      return;
    }
    if (detailEl) { mode = 'detail'; dragBlock = detailEl.dataset.detail; return; }
    if (nodeEl) {
      dragBlock = blockOf(nodeEl.dataset.node);
      if (!dragBlock) return;
      const world = toWorld(event.clientX, event.clientY);
      dragOffset = { x: world.x - dragBlock.x, y: world.y - dragBlock.y };
      mode = 'node';
      return;
    }
    if (edgeEl) { mode = 'edge'; dragBlock = edgeEl.dataset.edge; return; }
    mode = 'pan';
  }

  function onPointerMove(event) {
    if (!pointers.has(event.pointerId)) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (mode === 'pinch' && pointers.size >= 2) {
      const [a, b] = [...pointers.values()];
      const distance = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const k = Math.max(0.22, Math.min(2.6, pinch.view.k * (distance / pinch.distance)));
      const box = stage().getBoundingClientRect();
      const cx = pinch.center.x - box.left, cy = pinch.center.y - box.top;
      G.view.k = k;
      G.view.x = cx - (cx - pinch.view.x) * (k / pinch.view.k);
      G.view.y = cy - (cy - pinch.view.y) * (k / pinch.view.k);
      applyView();
      return;
    }
    if (!startClient) return;
    const dx = event.clientX - startClient.x, dy = event.clientY - startClient.y;
    if (!moved && Math.hypot(dx, dy) < 7) return;
    moved = true;
    if (mode === 'pan') {
      G.view.x += event.clientX - pointers.get(event.pointerId).lastX || 0;
      G.view.x = G.view.x; // giữ nguyên; pan tính lại bên dưới cho mượt
    }
    if (mode === 'pan') {
      G.view.x += dx - (G._panDx || 0);
      G.view.y += dy - (G._panDy || 0);
      G._panDx = dx; G._panDy = dy;
      applyView();
      return;
    }
    if (mode === 'node' && dragBlock) {
      G.dragging = true;
      const world = toWorld(event.clientX, event.clientY);
      dragBlock.x = Math.round(world.x - dragOffset.x);
      dragBlock.y = Math.round(world.y - dragOffset.y);
      render();
      return;
    }
    if (mode === 'link' && G.link) {
      const source = blockOf(G.link.node);
      if (!source) return;
      const from = portPos(source, G.link.kind, G.link.index);
      const to = toWorld(event.clientX, event.clientY);
      const temp = document.querySelector('#graph-temp-link');
      if (temp) temp.setAttribute('d', G.link.kind === 'out' ? curve(from, to) : curve(to, from));
    }
  }

  function onPointerUp(event) {
    pointers.delete(event.pointerId);
    G._panDx = G._panDy = 0;
    if (mode === 'pinch') { if (pointers.size < 2) { mode = null; G.dragging = false; } return; }
    const finishedMode = mode;
    mode = null;
    G.dragging = false;
    if (finishedMode === 'node' && dragBlock) {
      if (moved) { markDirty(); render(); }
      else { G.selectedNode = dragBlock.id; G.selectedEdge = null; render(); openNodeSheet(dragBlock.id, 'params'); }
      dragBlock = null;
      return;
    }
    if (finishedMode === 'detail' && dragBlock && !moved) { openNodeSheet(dragBlock, 'rows'); dragBlock = null; return; }
    if (finishedMode === 'edge' && dragBlock && !moved) {
      G.selectedEdge = dragBlock; G.selectedNode = null;
      dragBlock = null; render(); return;
    }
    if (finishedMode === 'link' && G.link) {
      if (!moved) { G.link.pending = true; renderHint(); return; }
      const target = document.elementFromPoint(event.clientX, event.clientY);
      const portEl = target?.closest?.('[data-port]');
      const nodeEl = target?.closest?.('[data-node]');
      if (portEl) {
        const [kind, index] = portEl.dataset.port.split(':');
        finishLink(portEl.dataset.nodeId, kind, Number(index));
      } else if (nodeEl) {
        finishLink(nodeEl.dataset.node, G.link.kind === 'out' ? 'in' : 'out', 0);
      } else { G.link = null; render(); }
      return;
    }
    if (finishedMode === 'pan' && !moved) {
      G.selectedEdge = null; G.selectedNode = null; G.link = null; render();
    }
    dragBlock = null;
  }

  // -- nối dây -----------------------------------------------------------
  function finishLink(nodeId, kind, index) {
    const link = G.link;
    G.link = null;
    if (!link || !nodeId) { render(); return; }
    if (kind === link.kind) { showToast('Nối cổng ra vào cổng vào, không nối hai cổng cùng loại.', true); render(); return; }
    const from = link.kind === 'out' ? link : { node: nodeId, index };
    const to = link.kind === 'out' ? { node: nodeId, index } : link;
    connect(from.node, from.index, to.node, to.index);
  }
  function connect(sourceId, sourcePort, targetId, targetPort) {
    if (sourceId === targetId) { showToast('Không nối node vào chính nó.', true); render(); return; }
    if (createsCycle(sourceId, targetId)) { showToast('Không thể nối tạo thành vòng lặp.', true); render(); return; }
    const duplicate = G.item.edges.some(e => e.source === sourceId && e.target === targetId
      && (e.source_port || 0) === sourcePort && (e.target_port || 0) === targetPort);
    if (duplicate) { showToast('Hai cổng này đã nối rồi.'); render(); return; }
    G.item.edges.push({
      id: `edge_${crypto.randomUUID().replaceAll('-', '').slice(0, 12)}`,
      source: sourceId, target: targetId, source_port: sourcePort, target_port: targetPort,
    });
    markDirty();
    render();
    showToast('Đã nối dây');
  }
  function createsCycle(sourceId, targetId) {
    if (sourceId === targetId) return true;
    const adjacency = {};
    for (const edge of G.item.edges) (adjacency[edge.source] ||= []).push(edge.target);
    const seen = new Set();
    const stack = [targetId];
    while (stack.length) {
      const id = stack.pop();
      if (id === sourceId) return true;
      if (seen.has(id)) continue;
      seen.add(id);
      stack.push(...(adjacency[id] || []));
    }
    return false;
  }
  function pruneEdges() {
    G.item.edges = G.item.edges.filter(edge => {
      const source = blockOf(edge.source), target = blockOf(edge.target);
      if (!source || !target) return false;
      if ((edge.source_port || 0) >= outLabels(source).length) return false;
      return (edge.target_port || 0) < Math.max(inLabels(target).length, 1);
    });
  }

  // -- thanh chọn / gợi ý ------------------------------------------------
  function renderSelectionBar() {
    const bar = document.querySelector('#graph-select');
    if (G.selectedEdge) {
      const edge = G.item.edges.find(e => e.id === G.selectedEdge);
      if (edge) {
        const source = blockOf(edge.source), target = blockOf(edge.target);
        bar.hidden = false;
        bar.innerHTML = `<span>${esc(specOf(source?.type).label)} → ${esc(specOf(target?.type).label)}</span>`
          + '<button class="button small danger" data-graph-tool="drop-edge">Xóa dây</button>'
          + '<button class="button small ghost" data-graph-tool="clear-select">Bỏ chọn</button>';
        return;
      }
    }
    bar.hidden = true;
    bar.innerHTML = '';
  }
  function renderHint() {
    const hint = document.querySelector('#graph-hint');
    if (!G.link || !G.link.pending) { hint.hidden = true; hint.innerHTML = ''; return; }
    const source = blockOf(G.link.node);
    const labels = G.link.kind === 'out' ? outLabels(source) : inLabels(source);
    hint.hidden = false;
    hint.innerHTML = `<span>Đang nối từ <b>${esc(specOf(source?.type).label)}</b>`
      + `${labels[G.link.index] ? ' · ' + esc(labels[G.link.index]) : ''} — chạm cổng ${G.link.kind === 'out' ? 'vào' : 'ra'} của node khác</span>`
      + '<button class="button small ghost" data-graph-tool="cancel-link">Hủy</button>';
  }

  // -- thêm / sửa node ---------------------------------------------------
  function addNode(type) {
    const spec = specOf(type);
    const box = stage().getBoundingClientRect();
    const center = toWorld(box.left + box.width / 2, box.top + box.height / 2);
    const params = Object.fromEntries((spec.params || []).map(row => [row[0], structuredClone(row[3])]));
    if (spec.config_default && !params.path) params.path = spec.config_default;
    const block = {
      id: `blk_${crypto.randomUUID().replaceAll('-', '').slice(0, 12)}`,
      type, enabled: true, params,
      x: Math.round(center.x - NODE_W / 2), y: Math.round(center.y - 40),
    };
    G.item.blocks.push(block);
    G.selectedNode = block.id;
    markDirty();
    render();
    openNodeSheet(block.id, 'params');
  }
  function duplicateNode(id) {
    const source = blockOf(id);
    if (!source) return;
    const clone = structuredClone(source);
    clone.id = `blk_${crypto.randomUUID().replaceAll('-', '').slice(0, 12)}`;
    clone.x = source.x + 40; clone.y = source.y + 40;
    G.item.blocks.push(clone);
    markDirty(); render();
    showToast('Đã nhân bản node');
    openNodeSheet(clone.id, 'params');
  }
  function removeNode(id) {
    G.item.blocks = G.item.blocks.filter(b => b.id !== id);
    G.item.edges = G.item.edges.filter(e => e.source !== id && e.target !== id);
    if (G.openNode === id && nodeDialog().open) nodeDialog().close();
    markDirty(); render();
    showToast('Đã xóa node');
  }
  function swapNodeType(id, type) {
    const block = blockOf(id);
    if (!block || block.type === type) return;
    const keep = new Set((specOf(type).params || []).map(row => row[0]));
    const groupKeys = new Set();
    for (const other of specOf(block.type).swap || []) {
      for (const row of specOf(other).params || []) groupKeys.add(row[0]);
    }
    const params = {};
    for (const [key, value] of Object.entries(block.params || {})) {
      if (keep.has(key) || !groupKeys.has(key)) params[key] = value;
    }
    for (const row of specOf(type).params || []) if (!(row[0] in params)) params[row[0]] = structuredClone(row[3]);
    block.params = params;
    block.type = type;
    pruneEdges();
    markDirty(); render();
    renderNodeSheet();
  }

  // -- bảng tham số ------------------------------------------------------
  async function openNodeSheet(id, tab = 'params') {
    if (!blockOf(id)) return;
    G.openNode = id;
    G.nodeTab = tab;
    renderNodeSheet();
    if (!nodeDialog().open) nodeDialog().showModal();
    if (tab === 'rows') loadNodeRows(id);
    if (needsVoices(id) && G.voices === null) {
      G.voices = [];
      try { G.voices = (await api('/api/voices')).voices || []; renderNodeSheet(); } catch (error) { /* dùng ô gõ tay */ }
    }
  }
  function needsVoices(id) {
    const block = blockOf(id);
    return (specOf(block?.type).params || []).some(row => row[2] === 'voice');
  }

  function renderNodeSheet() {
    const block = blockOf(G.openNode);
    if (!block) return;
    const spec = specOf(block.type);
    const info = G.status[block.id] || {};
    document.querySelector('#node-title').textContent = spec.label;
    const tabs = [['params', 'Tham số'], ['links', 'Cổng & dây'], ['rows', 'Chi tiết chạy']];
    const head = `<div class="node-meta">
        <span class="status ${esc(info.status || 'pending')}">${esc(statusText[info.status] || info.status || 'Chưa chạy')}</span>
        <span class="node-kind ${esc(spec.category)}">${esc(spec.category)}</span>
        ${info.total ? `<span class="node-kind">${info.completed || 0}/${info.total}</span>` : ''}
      </div>
      ${info.detail ? `<p class="node-detail">${esc(info.detail)}</p>` : ''}
      ${spec.hint ? `<p class="node-hint">${esc(spec.hint)}</p>` : ''}
      <div class="node-toolbar">
        <button class="button small ${block.enabled ? '' : 'primary'}" data-node-action="toggle">${block.enabled ? 'Tắt node' : 'Bật node'}</button>
        ${(spec.swap || []).length > 1 ? `<select data-node-action="swap">${(spec.swap || []).map(t => `<option value="${esc(t)}" ${t === block.type ? 'selected' : ''}>${esc(specOf(t).label)}</option>`).join('')}</select>` : ''}
        <button class="button small" data-node-action="duplicate">Nhân bản</button>
        <button class="button small danger" data-node-action="delete">Xóa</button>
      </div>
      <div class="tabs">${tabs.map(([key, label]) => `<button class="tab-pill ${G.nodeTab === key ? 'on' : ''}" data-node-tab="${key}">${label}</button>`).join('')}</div>`;
    document.querySelector('#node-body').innerHTML = head + {
      params: paramsHtml(block, spec),
      links: linksHtml(block),
      rows: rowsHtml(block),
    }[G.nodeTab];
  }

  function paramsHtml(block, spec) {
    const rows = (spec.params || []).map(row => paramRowHtml(block, row)).join('');
    const branches = spec.branchable ? branchHtml(block) : '';
    return `<div class="param-form">${rows || '<div class="empty">Node này không có tham số.</div>'}${branches}</div>`;
  }

  function paramRowHtml(block, row) {
    const [key, label, kind, fallback, options] = row;
    const value = block.params?.[key] ?? fallback;
    const attr = `data-key="${esc(key)}" data-kind="${esc(kind)}"`;
    let control;
    if (kind === 'multiline') {
      control = `<textarea ${attr} rows="6">${esc(value ?? '')}</textarea>`;
    } else if (kind === 'int' || kind === 'float') {
      const step = kind === 'int' ? '1' : '0.1';
      control = `<input type="number" inputmode="decimal" step="${step}" ${attr} value="${esc(value ?? 0)}">`;
    } else if (kind === 'bool') {
      control = `<label class="switch"><input type="checkbox" ${attr} ${value ? 'checked' : ''}><span></span></label>`;
    } else if (kind === 'choice') {
      control = `<select ${attr}>${(options || []).map(option =>
        `<option value="${esc(option)}" ${String(option) === String(value) ? 'selected' : ''}>${esc(option)}</option>`).join('')}</select>`;
    } else if (kind === 'profile') {
      const profiles = state?.profiles || [];
      const known = profiles.some(p => p.id === value);
      control = `<select ${attr}><option value="">(chưa chọn)</option>${profiles.map(p =>
        `<option value="${esc(p.id)}" ${p.id === value ? 'selected' : ''}>${esc(p.name || p.id)} — ${esc(p.group_name || 'không nhóm')}</option>`).join('')}
        ${value && !known ? `<option value="${esc(value)}" selected>${esc(value)} (không thấy trong danh sách)</option>` : ''}</select>`;
    } else if (kind === 'voice') {
      const voices = G.voices || [];
      const known = voices.some(v => v.id === value);
      control = `<select ${attr}><option value="">(tự chọn theo ngôn ngữ)</option>${voices.map(v =>
        `<option value="${esc(v.id)}" ${v.id === value ? 'selected' : ''}>${v.favorite ? '★ ' : ''}${esc(v.name)} — ${esc(v.locale)}</option>`).join('')}
        ${value && !known ? `<option value="${esc(value)}" selected>${esc(value)}</option>` : ''}</select>`;
    } else if (kind === 'file' || kind === 'folder') {
      control = `<div class="path-row"><input type="text" ${attr} value="${esc(value ?? '')}" placeholder="Chưa chọn">
        <button class="button small" data-browse="${esc(kind)}" data-for="${esc(key)}">Chọn…</button></div>`;
    } else if (kind === 'files') {
      const list = (Array.isArray(value) ? value : []).map((path, index) =>
        `<li><span>${esc(path)}</span><button class="button small danger" data-drop-file="${esc(key)}" data-index="${index}">×</button></li>`).join('');
      control = `<div class="file-list" ${attr}><ul>${list || '<li class="muted">Chưa có tệp nào.</li>'}</ul>
        <button class="button small" data-browse="file" data-for="${esc(key)}" data-multi="1">＋ Thêm tệp</button></div>`;
    } else {
      control = `<input type="text" ${attr} value="${esc(value ?? '')}">`;
    }
    return `<label class="param-row"><span class="param-label">${esc(label)}</span>${control}</label>`;
  }

  function branchHtml(block) {
    const spec = specOf(block.type);
    const custom = (block.params?.outputs || []).map(v => String(v));
    const unit = producesImages(block) ? 'ảnh' : 'file .txt';
    const list = custom.map((name, index) =>
      `<li><input type="text" data-branch="${index}" value="${esc(name)}" placeholder="Nhánh ${index + 1}">
        <button class="button small danger" data-drop-branch="${index}">×</button></li>`).join('');
    return `<div class="editor-section"><h3>Nhánh ra (mỗi nhánh 1 ${unit})</h3>
      <p class="node-hint">Để trống là 1 nhánh mặc định: ${esc((spec.outputs || ['']).join(' · ') || 'một cổng ra')}.</p>
      <ul class="branch-list">${list || '<li class="muted">Đang dùng 1 nhánh mặc định.</li>'}</ul>
      <button class="button small" data-add-branch="1">＋ Thêm nhánh</button></div>`;
  }

  function linksHtml(block) {
    const ins = inLabels(block), outs = outLabels(block);
    const incoming = G.item.edges.filter(e => e.target === block.id);
    const outgoing = G.item.edges.filter(e => e.source === block.id);
    const line = (edge, direction) => {
      const other = blockOf(direction === 'in' ? edge.source : edge.target);
      const port = direction === 'in'
        ? (ins[edge.target_port || 0] || `vào ${(edge.target_port || 0) + 1}`)
        : (outs[edge.source_port || 0] || `ra ${(edge.source_port || 0) + 1}`);
      const otherPort = direction === 'in'
        ? (outLabels(other || {})[edge.source_port || 0] || `ra ${(edge.source_port || 0) + 1}`)
        : (inLabels(other || {})[edge.target_port || 0] || `vào ${(edge.target_port || 0) + 1}`);
      return `<li><div><b>${esc(specOf(other?.type).label)}</b><span>${esc(otherPort)} ${direction === 'in' ? '→' : '←'} ${esc(port)}</span></div>
        <button class="button small danger" data-drop-edge="${esc(edge.id)}">Bỏ nối</button></li>`;
    };
    return `<div class="editor-section"><h3>Dây vào (${incoming.length})</h3>
        <ul class="link-list">${incoming.map(e => line(e, 'in')).join('') || '<li class="muted">Chưa có dây vào.</li>'}</ul></div>
      <div class="editor-section"><h3>Dây ra (${outgoing.length})</h3>
        <ul class="link-list">${outgoing.map(e => line(e, 'out')).join('') || '<li class="muted">Chưa có dây ra.</li>'}</ul>
        <div class="toolbar">${outs.map((label, index) =>
          `<button class="button small" data-link-from="${index}">Nối từ ${esc(label || `cổng ${index + 1}`)}</button>`).join('')}</div></div>`;
  }

  function rowsHtml(block) {
    const rows = G.rows[block.id];
    if (!rows) return '<div class="loading"><div class="spinner"></div></div>';
    if (!rows.length) return '<div class="empty">Node này chưa có dữ liệu chạy.</div>';
    return `<div class="row-table">${rows.map(row => `<article class="row-card">
      <div class="row-head"><b>#${esc(row.index)}</b><span class="status ${esc(row.status || 'pending')}">${esc(ROW_STATUS[row.status] || row.status || '—')}</span></div>
      ${row.prompt || row.preview ? `<p>${esc(clip(row.prompt || row.preview, 260))}</p>` : ''}
      <div class="row-foot"><span>${esc((row.paths || []).map(p => p.split(/[\\/]/).pop()).join(' · ') || row.result || '—')}</span>${row.profile ? `<span>${esc(row.profile)}</span>` : ''}</div>
      ${row.error ? `<div class="error-box">${esc(row.error)}</div>` : ''}</article>`).join('')}</div>`;
  }

  async function loadNodeRows(id) {
    try {
      const detail = await api(`/api/items/${enc(G.id)}/nodes/${enc(id)}`);
      G.rows[id] = detail.rows || [];
      G.status[id] = detail;
      if (G.openNode === id && G.nodeTab === 'rows') renderNodeSheet();
    } catch (error) { showToast(error.message, true); }
  }

  // -- đọc giá trị từ ô nhập --------------------------------------------
  function writeParam(element) {
    const block = blockOf(G.openNode);
    if (!block) return;
    const key = element.dataset.key, kind = element.dataset.kind;
    if (!key) return;
    let value;
    if (kind === 'bool') value = element.checked;
    else if (kind === 'int') value = Math.round(Number(element.value) || 0);
    else if (kind === 'float') value = Number(element.value) || 0;
    else value = element.value;
    block.params = { ...(block.params || {}), [key]: value };
    if (kind === 'choice' && key === 'output_kind') render();
    markDirty();
  }

  function setBranches(block, names) {
    const cleaned = names.map(name => String(name).trim());
    if (cleaned.length >= 2 || (cleaned.length === 1 && cleaned[0])) block.params.outputs = cleaned;
    else delete block.params.outputs;
    pruneEdges();
    markDirty();
    render();
    renderNodeSheet();
  }

  // -- chọn đường dẫn trên máy ------------------------------------------
  let browseResolve = null, browseState = { path: '', kind: 'folder' };
  function browseFor(kind, current) {
    browseState = { path: current || '', kind };
    loadBrowse(current || '');
    document.querySelector('#browse-pick').textContent = kind === 'folder' ? 'Chọn thư mục này' : 'Chọn tệp đang mở';
    document.querySelector('#browse-dialog').showModal();
    return new Promise(resolve => { browseResolve = resolve; });
  }
  async function loadBrowse(path) {
    const body = document.querySelector('#browse-body');
    body.innerHTML = '<div class="loading"><div class="spinner"></div></div>';
    try {
      const data = await api(`/api/files?path=${enc(path || '')}`);
      browseState.path = data.path;
      document.querySelector('#browse-title').textContent = data.path || 'Máy tính';
      document.querySelector('#browse-path').innerHTML =
        (data.parent !== null && data.path ? `<button class="button small ghost" data-browse-go="${esc(data.parent)}">↑ Lên trên</button>` : '')
        + (data.places || []).map(place => `<button class="button small ghost" data-browse-go="${esc(place.path)}">${esc(place.name)}</button>`).join('');
      const entries = (data.entries || []).filter(entry => browseState.kind === 'folder' ? entry.dir : true);
      body.innerHTML = `<ul class="browse-list">${entries.map(entry =>
        `<li data-browse-${entry.dir ? 'go' : 'pick'}="${esc(entry.path)}"><span>${entry.dir ? '📁' : '📄'} ${esc(entry.name)}</span>${entry.dir ? '<i>›</i>' : `<i>${fmtSize(entry.size)}</i>`}</li>`).join('')
        || '<li class="muted">Thư mục trống.</li>'}</ul>`;
    } catch (error) { body.innerHTML = `<div class="empty">${esc(error.message)}</div>`; }
  }
  function fmtSize(bytes) {
    const value = Number(bytes) || 0;
    if (value > 1048576) return `${(value / 1048576).toFixed(1)} MB`;
    if (value > 1024) return `${Math.round(value / 1024)} KB`;
    return `${value} B`;
  }
  function endBrowse(value) {
    document.querySelector('#browse-dialog').close();
    const resolve = browseResolve;
    browseResolve = null;
    if (resolve) resolve(value);
  }

  // -- bảng chọn loại node ----------------------------------------------
  function openPicker() {
    document.querySelector('#picker-search').value = '';
    renderPicker('');
    document.querySelector('#picker-dialog').showModal();
  }
  function renderPicker(query) {
    const groups = { source: 'Nguồn dữ liệu', platform: 'Nền tảng (chạy trình duyệt)', transform: 'Biến đổi', other: 'Khác' };
    const needle = query.trim().toLowerCase();
    const types = (state?.node_types || []).filter(spec =>
      !needle || spec.label.toLowerCase().includes(needle) || spec.type.includes(needle));
    document.querySelector('#picker-body').innerHTML = Object.entries(groups).map(([category, title]) => {
      const list = types.filter(spec => spec.category === category);
      if (!list.length) return '';
      return `<div class="editor-section"><h3>${title}</h3><div class="picker-grid">${list.map(spec =>
        `<button class="picker-item ${esc(category)}" data-add-type="${esc(spec.type)}"><b>${esc(spec.label)}</b><span>${esc(spec.hint ? clip(spec.hint, 60) : spec.type)}</span></button>`).join('')}</div></div>`;
    }).join('') || '<div class="empty">Không có loại node nào khớp.</div>';
  }

  // -- gắn sự kiện -------------------------------------------------------
  function bind() {
    const area = stage();
    area.addEventListener('pointerdown', onPointerDown);
    area.addEventListener('pointermove', onPointerMove);
    area.addEventListener('pointerup', onPointerUp);
    area.addEventListener('pointercancel', onPointerUp);
    area.addEventListener('wheel', event => {
      event.preventDefault();
      zoomBy(event.deltaY < 0 ? 1.12 : 0.89);
    }, { passive: false });

    document.querySelector('#graph-close').addEventListener('click', closeGraph);
    dlg().addEventListener('cancel', event => { event.preventDefault(); closeGraph(); });
    document.querySelector('#graph-add').addEventListener('click', openPicker);
    document.querySelector('#graph-run').addEventListener('click', async () => {
      try {
        const running = !!G.summary?.running;
        await api(`/api/items/${enc(G.id)}/${running ? 'cancel' : 'run'}`, { method: 'POST', body: {} });
        showToast(running ? 'Đã gửi lệnh dừng' : 'Đã bắt đầu chạy');
        pollDetail();
      } catch (error) { showToast(error.message, true); }
    });

    document.addEventListener('click', async event => {
      const tool = event.target.closest('[data-graph-tool]')?.dataset.graphTool;
      if (tool === 'fit') fitView();
      if (tool === 'layout') { autoLayout(); markDirty(); render(); fitView(); showToast('Đã sắp xếp lại sơ đồ'); }
      if (tool === 'zoom-in') zoomBy(1.2);
      if (tool === 'zoom-out') zoomBy(0.83);
      if (tool === 'clear-select') { G.selectedEdge = null; render(); }
      if (tool === 'cancel-link') { G.link = null; render(); }
      if (tool === 'drop-edge') {
        G.item.edges = G.item.edges.filter(e => e.id !== G.selectedEdge);
        G.selectedEdge = null; markDirty(); render(); showToast('Đã xóa dây nối');
      }

      const addType = event.target.closest('[data-add-type]')?.dataset.addType;
      if (addType) { document.querySelector('#picker-dialog').close(); addNode(addType); }

      const nodeAction = event.target.closest('[data-node-action]')?.dataset.nodeAction;
      const block = blockOf(G.openNode);
      if (nodeAction === 'toggle' && block) { block.enabled = !block.enabled; markDirty(); render(); renderNodeSheet(); }
      if (nodeAction === 'duplicate' && block) duplicateNode(block.id);
      if (nodeAction === 'delete' && block && confirm('Xóa node này và mọi dây nối của nó?')) removeNode(block.id);

      const nodeTab = event.target.closest('[data-node-tab]')?.dataset.nodeTab;
      if (nodeTab) {
        G.nodeTab = nodeTab;
        renderNodeSheet();
        if (nodeTab === 'rows' && !G.rows[G.openNode]) loadNodeRows(G.openNode);
      }

      const dropEdge = event.target.closest('[data-drop-edge]')?.dataset.dropEdge;
      if (dropEdge) {
        G.item.edges = G.item.edges.filter(e => e.id !== dropEdge);
        markDirty(); render(); renderNodeSheet(); showToast('Đã bỏ nối');
      }
      const linkFrom = event.target.closest('[data-link-from]')?.dataset.linkFrom;
      if (linkFrom !== undefined && block) {
        G.link = { node: block.id, kind: 'out', index: Number(linkFrom), pending: true };
        nodeDialog().close();
        renderHint();
        showToast('Chạm cổng vào của node muốn nối');
      }

      if (event.target.closest('[data-add-branch]') && block) {
        const current = (block.params?.outputs || []).map(String);
        const spec = specOf(block.type);
        if (!current.length) current.push(...(spec.outputs || ['']).map((name, index) => name || `Nhánh ${index + 1}`));
        current.push(`Nhánh ${current.length + 1}`);
        setBranches(block, current);
      }
      const dropBranch = event.target.closest('[data-drop-branch]')?.dataset.dropBranch;
      if (dropBranch !== undefined && block) {
        const current = (block.params?.outputs || []).map(String);
        current.splice(Number(dropBranch), 1);
        setBranches(block, current);
      }
      const dropFile = event.target.closest('[data-drop-file]');
      if (dropFile && block) {
        const key = dropFile.dataset.dropFile;
        const list = [...(block.params?.[key] || [])];
        list.splice(Number(dropFile.dataset.index), 1);
        block.params[key] = list;
        markDirty(); renderNodeSheet();
      }

      const browse = event.target.closest('[data-browse]');
      if (browse && block) {
        const key = browse.dataset.for;
        const kind = browse.dataset.browse;
        const current = kind === 'file' && browse.dataset.multi ? '' : String(block.params?.[key] || '');
        const picked = await browseFor(kind, current);
        if (picked) {
          if (browse.dataset.multi) block.params[key] = [...(block.params?.[key] || []), picked];
          else block.params[key] = picked;
          markDirty(); renderNodeSheet();
        }
      }

      const goTo = event.target.closest('[data-browse-go]')?.dataset.browseGo;
      if (goTo !== undefined) loadBrowse(goTo);
      const pickFile = event.target.closest('[data-browse-pick]')?.dataset.browsePick;
      if (pickFile !== undefined) endBrowse(pickFile);
    });

    document.querySelector('#browse-pick').addEventListener('click', () => endBrowse(browseState.path));
    document.querySelector('#browse-cancel').addEventListener('click', () => endBrowse(null));
    document.querySelector('#browse-dialog').addEventListener('cancel', () => endBrowse(null));
    document.querySelector('#picker-search').addEventListener('input', event => renderPicker(event.target.value));

    const body = document.querySelector('#node-body');
    body.addEventListener('input', event => {
      const field = event.target.closest('[data-key]');
      if (field) { writeParam(field); return; }
      const branch = event.target.closest('[data-branch]');
      if (branch && blockOf(G.openNode)) {
        const block = blockOf(G.openNode);
        const current = (block.params?.outputs || []).map(String);
        current[Number(branch.dataset.branch)] = branch.value;
        block.params.outputs = current;
        markDirty();
        render();
      }
    });
    body.addEventListener('change', event => {
      const field = event.target.closest('[data-key]');
      if (field) writeParam(field);
      const swap = event.target.closest('[data-node-action="swap"]');
      if (swap) swapNodeType(G.openNode, swap.value);
    });
    nodeDialog().addEventListener('close', () => {
      if (G.dirty) saveGraph();
      G.openNode = null;
    });
  }

  window.addEventListener('beforeunload', event => {
    if (G.dirty || G.saving) { event.preventDefault(); event.returnValue = ''; }
  });
  window.openGraph = openGraph;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();
