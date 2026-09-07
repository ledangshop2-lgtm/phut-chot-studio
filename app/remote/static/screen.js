'use strict';
/* =====================================================================
   PHÚT CHÓT · MÀN HÌNH TRỰC TIẾP + ĐIỀU KHIỂN CHUỘT/BÀN PHÍM
   ---------------------------------------------------------------------
   Ba quyết định định hình toàn bộ tệp này. Đọc trước khi sửa bất cứ gì:

   1. NẰM TRONG <dialog>, KHÔNG NẰM TRONG #content.
      app.js dựng lại #content mỗi ba giây. Thẻ <img> đang nhận luồng
      MJPEG mà bị dựng lại thì kết nối đứt và nối lại ba giây một lần —
      hình sẽ giật đúng nhịp đó và không ai hiểu vì sao. Hộp thoại nằm
      ngoài vùng bị dựng lại nên luồng hình sống liên tục.

   2. MẶC ĐỊNH LÀ BÀN DI, KHÔNG PHẢI CHẠM THẲNG.
      Màn hình máy rộng 3440 px hiện trên điện thoại rộng 390 px: một
      pixel ngón tay bằng gần chín pixel máy. Chạm thẳng thì không tài
      nào bấm trúng nút đóng cửa sổ. Bàn di (vuốt để đẩy con trỏ, chạm
      để bấm) cho phép rê chậm tới từng pixel — đúng như trackpad laptop.
      Ai muốn chạm thẳng thì đổi ở thanh dưới.

   3. CON TRỎ ĐƯỢC VẼ TRƯỚC, HÌNH VỀ SAU.
      Đây là mẹo quan trọng nhất về cảm giác mượt. Hình từ máy về mất
      khoảng 100-150 ms; nếu đợi hình mới thấy con trỏ nhúc nhích thì
      thao tác nào cũng như bị dính keo. Nên: ngón tay vừa nhích, con trỏ
      GIẢ trên điện thoại nhích ngay lập tức (0 ms), rồi mỗi lần máy trả
      lời thì kéo con trỏ giả về đúng chỗ con trỏ thật. Người dùng cảm
      thấy tức thì, dù đường truyền vẫn đúng chừng ấy độ trễ.

   Giao thức với máy chủ — xem app/remote/screen.py:
      GET  /api/screen/info                     máy có mấy màn, khoá chưa
      GET  /api/screen/stream?w&q&fps&mon       luồng MJPEG
      POST /api/input   {events:[…], mon}       một lô sự kiện
      POST /api/screen/unlock | /api/screen/lock
   ================================================================== */
(function () {
  const DIALOG = '#screen-dialog';
  const q = (sel, root = document) => root.querySelector(sel);

  // Ba mức đánh đổi nét/mượt/tốn dữ liệu. Số đo thật trên máy 3440×1440:
  //   nét      1376px q70 12fps  →  ~19 hình/giây, ~8 Mbit/giây
  //   cân bằng 1146px q62 10fps  →   10 hình/giây, ~4,5 Mbit/giây
  //   tiết kiệm 860px q50  6fps  →    6 hình/giây, ~1,5 Mbit/giây
  // Mặc định "cân bằng": máy này còn phải chạy trình duyệt tự động, không
  // phải máy để phát hình.
  const PRESETS = {
    sharp: { w: 1376, q: 70, fps: 12, label: 'Nét' },
    balanced: { w: 1146, q: 62, fps: 10, label: 'Cân bằng' },
    thrifty: { w: 860, q: 50, fps: 6, label: 'Tiết kiệm' },
  };

  const S = {
    open: false,
    mode: localStorage.getItem('pc-screen-mode') || 'pad',
    preset: localStorage.getItem('pc-screen-preset') || 'balanced',
    mon: Number(localStorage.getItem('pc-screen-mon') || 1),
    monitors: [],
    unlocked: false,
    seconds: 0,
    cursor: { x: 0.5, y: 0.5 },     // tỉ lệ 0..1 trên màn đang xem
    queue: [],
    flying: false,
    timer: 0,
    mods: new Set(),
    view: { scale: 1, x: 0, y: 0 },
    stats: null,
    rtt: 0,
  };

  /* ===================================================================
     GỬI SỰ KIỆN — mỗi lúc chỉ một yêu cầu đang bay
     Hai yêu cầu cùng bay là hai yêu cầu có thể về sai thứ tự, và "nhả
     chuột" về trước "nhấn chuột" thì cú bấm biến thành cú kẹt nút. Nên:
     một cái đang bay thì cái sau xếp hàng, dồn lại rồi gửi một thể.
     =================================================================== */
  function push(event) {
    S.queue.push(event);
    if (!S.timer && !S.flying) S.timer = setTimeout(flush, 40);
  }

  // Gộp các bước dịch chuột liên tiếp thành một. Một cú vuốt sinh ra sáu
  // chục sự kiện pointermove; gửi cả sáu chục thì vừa tốn vừa chậm, mà
  // cộng chúng lại thì con trỏ vẫn tới đúng chỗ đó.
  function coalesce(events) {
    const out = [];
    for (const event of events) {
      const last = out[out.length - 1];
      if (event.t === 'moveBy' && last && last.t === 'moveBy') {
        last.dx += event.dx; last.dy += event.dy;
      } else if (event.t === 'wheel' && last && last.t === 'wheel') {
        last.dy += event.dy; last.dx += event.dx;
      } else if (event.t === 'move' && last && last.t === 'move') {
        last.x = event.x; last.y = event.y;
      } else out.push({ ...event });
    }
    return out;
  }

  async function flush() {
    S.timer = 0;
    if (S.flying || !S.queue.length || !S.open) return;
    const events = coalesce(S.queue.splice(0, 80));
    S.flying = true;
    const started = performance.now();
    try {
      const result = await api('/api/input', { method: 'POST', body: { events, mon: S.mon } });
      S.rtt = Math.round(performance.now() - started);
      S.stats = result.stats || S.stats;
      S.seconds = result.unlock_seconds || 0;
      if (!S.seconds) setLocked(true);
      // Kéo con trỏ giả về chỗ con trỏ thật — nhưng CHỈ khi ngón tay đã
      // rời màn hình. Đang vuốt mà kéo về thì hỏng: gói tin trả lời mang
      // vị trí của 100 ms trước, tức là ở PHÍA SAU chỗ ngón tay vừa đẩy
      // tới, nên con trỏ bị giật lùi liên tục suốt cú vuốt. Đợi nhấc tay
      // rồi mới chỉnh, lúc đó hai bên chênh nhau vài pixel là cùng.
      if (typeof result.x === 'number' && touch.points.size === 0) {
        S.cursor.x += (result.x - S.cursor.x) * 0.35;
        S.cursor.y += (result.y - S.cursor.y) * 0.35;
        drawCursor();
      }
      meta();
    } catch (error) {
      if (String(error.message || '').includes('khoá')) setLocked(true);
      else showToast(error.message || 'Không gửi được thao tác', true);
      S.queue.length = 0;
    } finally {
      S.flying = false;
      if (S.queue.length && !S.timer) S.timer = setTimeout(flush, 16);
    }
  }

  /* ===================================================================
     CON TRỎ GIẢ
     =================================================================== */
  function drawCursor() {
    const dot = q('#screen-cursor');
    if (!dot) return;
    dot.style.left = (S.cursor.x * 100).toFixed(3) + '%';
    dot.style.top = (S.cursor.y * 100).toFixed(3) + '%';
    // Chống phóng to: con trỏ phải giữ nguyên cỡ dù ảnh đang zoom mấy lần.
    dot.style.transform = `translate(-3px,-3px) scale(${(1 / S.view.scale).toFixed(3)})`;
  }

  function nudge(dxScreen, dyScreen) {
    const box = monitorBox();
    S.cursor.x = Math.max(0, Math.min(1, S.cursor.x + dxScreen / box.w));
    S.cursor.y = Math.max(0, Math.min(1, S.cursor.y + dyScreen / box.h));
    drawCursor();
  }

  function monitorBox() {
    const found = S.monitors.find(m => m.id === S.mon);
    return found || { w: 1920, h: 1080 };
  }

  /* ===================================================================
     CHẠM — máy trạng thái cử chỉ
     Một ngón: vuốt = đẩy con trỏ · chạm nhanh = bấm trái · giữ lâu = giữ
     chuột để kéo thả. Hai ngón: vuốt = cuộn · chạm nhanh = bấm phải ·
     bung/chụm = phóng to hình (chỉ phóng to phía điện thoại, không đụng
     tới máy).
     =================================================================== */
  const TAP_MS = 260;          // dưới ngần này và không dịch = một cú chạm
  const TAP_SLOP = 10;         // px xê dịch còn được tính là chạm
  const HOLD_MS = 450;         // giữ lâu hơn = bắt đầu kéo thả

  const touch = {
    points: new Map(),
    start: 0, moved: 0, holding: false, holdTimer: 0,
    twoFinger: false, gesture: '', baseDist: 0, baseScale: 1,
    twoStart: 0, lastCentre: null,
  };

  function stagePoint(event) {
    return { x: event.clientX, y: event.clientY, t: performance.now() };
  }

  function onDown(event) {
    const stage = q('#screen-stage');
    if (!stage) return;
    // Bắt con trỏ để ngón tay trượt ra ngoài khung hình vẫn tính là đang
    // kéo. Bọc try: setPointerCapture ném lỗi nếu con trỏ đã nhấc lên
    // trước khi tới được dòng này — chuyện có thật khi tay chạm rồi rút
    // rất nhanh, và để nó nổ thì cả cử chỉ coi như mất.
    try { stage.setPointerCapture(event.pointerId); } catch (_) {}
    touch.points.set(event.pointerId, stagePoint(event));
    if (touch.points.size === 1) {
      touch.start = performance.now();
      touch.moved = 0;
      touch.holding = false;
      touch.gesture = '';
      clearTimeout(touch.holdTimer);
      touch.holdTimer = setTimeout(startHold, HOLD_MS);
    } else if (touch.points.size === 2) {
      clearTimeout(touch.holdTimer);
      touch.twoFinger = true;
      touch.gesture = '';
      const [a, b] = [...touch.points.values()];
      touch.baseDist = Math.hypot(a.x - b.x, a.y - b.y);
      touch.baseScale = S.view.scale;
      touch.lastCentre = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      touch.twoStart = performance.now();
    }
  }

  function startHold() {
    if (touch.points.size !== 1 || touch.moved > TAP_SLOP) return;
    touch.holding = true;
    navigator.vibrate?.(18);      // báo tay: từ giờ là đang GIỮ chuột
    if (S.mode === 'direct') sendMoveToPointer();
    push({ t: 'down', b: 'left' });
    hint('Đang giữ chuột — thả tay để nhả');
  }

  function onMove(event) {
    const previous = touch.points.get(event.pointerId);
    if (!previous) return;
    const now = stagePoint(event);
    touch.points.set(event.pointerId, now);
    const dx = now.x - previous.x, dy = now.y - previous.y;
    touch.moved += Math.hypot(dx, dy);

    if (touch.points.size >= 2) {
      twoFingerMove();
      return;
    }
    if (touch.moved > TAP_SLOP) clearTimeout(touch.holdTimer);
    if (S.mode === 'direct') {
      if (touch.moved > TAP_SLOP) sendMoveToPointer(now);
      return;
    }
    // --- bàn di: đường cong tăng tốc ---------------------------------
    // Đây là con số quyết định cảm giác của cả tính năng, nên nói rõ.
    //
    // Cách hiển nhiên là buộc độ khuếch đại theo tỉ lệ ảnh/màn thật (màn
    // 3440 px hiện trên 375 px thì nhân 9,2 lần) để ngón tay đi tới đâu
    // con trỏ đi tới đó. ĐÃ THỬ VÀ SAI: vuốt chậm nhất vẫn nhảy ~3 pixel
    // máy cho mỗi pixel ngón tay, rê vào nút đóng cửa sổ là run tay.
    //
    // Cách đúng là bỏ tỉ lệ đi và học theo trackpad laptop — độ khuếch
    // đại chỉ phụ thuộc TỐC ĐỘ ngón tay:
    //     rê chậm  (0,05 px/ms) → ~1,4 lần   đủ chạm tới từng pixel
    //     vừa      (0,5  px/ms) → ~3,9 lần
    //     vuốt mạnh(2,0  px/ms) → ~12 lần    ba cú là hết màn ultrawide
    // Nhờ vậy cảm giác giống nhau trên điện thoại nhỏ lẫn máy tính bảng,
    // và không đổi khi xoay ngang màn hình.
    const speed = Math.hypot(dx, dy) / Math.max(1, now.t - previous.t);  // px/ms
    const gain = Math.max(1.1, Math.min(14, 1.1 + speed * 5.5)) / S.view.scale;
    nudge(dx * gain, dy * gain);
    push({ t: 'moveBy', dx: dx * gain, dy: dy * gain });
  }

  function twoFingerMove() {
    const [a, b] = [...touch.points.values()];
    if (!a || !b) return;
    const dist = Math.hypot(a.x - b.x, a.y - b.y);
    const centre = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    // Chốt kiểu cử chỉ trong 250 ms đầu rồi giữ nguyên tới hết. Không
    // chốt thì giữa chừng cuộn lại nhảy sang phóng to, tay chưa kịp hiểu
    // chuyện gì thì hình đã méo.
    if (!touch.gesture) {
      const changed = Math.abs(dist - touch.baseDist) / Math.max(1, touch.baseDist);
      if (changed > 0.15) touch.gesture = 'zoom';
      else if (performance.now() - touch.twoStart > 250 || Math.abs(centre.y - touch.lastCentre.y) > 12) {
        touch.gesture = 'scroll';
      }
    }
    if (touch.gesture === 'zoom') {
      S.view.scale = Math.max(1, Math.min(6, touch.baseScale * dist / Math.max(1, touch.baseDist)));
      applyView();
    } else if (touch.gesture === 'scroll') {
      const dy = centre.y - touch.lastCentre.y;
      const dx = centre.x - touch.lastCentre.x;
      if (Math.abs(dy) > 2 || Math.abs(dx) > 2) {
        // 46 px ngón tay ~ một nấc lăn chuột. Nhỏ hơn thì cuộn như tên lửa.
        push({ t: 'wheel', dy: dy / 46, dx: -dx / 46 });
      }
    }
    touch.lastCentre = centre;
  }

  // Nhấc hết ngón ra là XOÁ SẠCH cờ cử chỉ. Không có bước này thì một cử
  // chỉ hỏng dở (ngón trượt ra ngoài mép màn hình nên không bao giờ có
  // pointerup, hay trình duyệt huỷ chạm vì cuộc gọi đến) sẽ để lại cờ
  // "đang hai ngón" — và cú chạm KẾ TIẾP bị hiểu sai hoàn toàn: vuốt một
  // ngón lại thành cuộn, chạm lại thành bấm phải. Lỗi kiểu này hiếm khi
  // tái hiện được lúc ngồi thử, nhưng dùng thật thì gặp hoài.
  function resetGesture() {
    clearTimeout(touch.holdTimer);
    touch.points.clear();
    touch.holding = false;
    touch.twoFinger = false;
    touch.gesture = '';
    touch.moved = 0;
    hint('');
  }

  function onUp(event) {
    const point = touch.points.get(event.pointerId);
    touch.points.delete(event.pointerId);
    clearTimeout(touch.holdTimer);
    const empty = touch.points.size === 0;

    if (touch.holding) {
      touch.holding = false;
      push({ t: 'up', b: 'left' });
      hint('');
      if (empty) resetGesture();
      return;
    }
    if (touch.twoFinger) {
      // Hai ngón chạm nhanh mà không vuốt = bấm chuột phải. Chỉ tính ở
      // ngón NHẤC ĐẦU TIÊN, nếu không thì ngón thứ hai nhấc lên sẽ bắn
      // thêm một cú bấm phải nữa.
      if (!touch.gesture && performance.now() - touch.twoStart < TAP_MS) {
        push({ t: 'click', b: 'right' });
        navigator.vibrate?.(12);
        touch.gesture = 'done';
      }
      if (empty) resetGesture();
      return;
    }
    if (!empty) return;
    const quick = performance.now() - touch.start < TAP_MS && touch.moved <= TAP_SLOP;
    resetGesture();
    if (!quick) return;
    if (S.mode === 'direct') sendMoveToPointer(point);
    // Chạm hai lần KHÔNG gộp thành một lệnh "bấm đôi": cứ gửi hai cú bấm
    // rời, để chính Windows quyết định hai cú đó có đủ gần nhau để thành
    // bấm đôi hay không — đúng như bàn di laptop. Tự gộp thì lần chạm thứ
    // nhất đã gửi đi rồi, thành ra máy nhận ba cú bấm.
    push({ t: 'click', b: 'left', n: 1 });
    navigator.vibrate?.(10);
  }

  // Chạm thẳng: đổi toạ độ trên ảnh thành tỉ lệ 0..1 của màn hình máy.
  function sendMoveToPointer(point) {
    const image = q('#screen-live');
    const where = point || [...touch.points.values()][0];
    if (!image || !where) return;
    const box = image.getBoundingClientRect();
    const x = Math.max(0, Math.min(1, (where.x - box.left) / Math.max(1, box.width)));
    const y = Math.max(0, Math.min(1, (where.y - box.top) / Math.max(1, box.height)));
    S.cursor.x = x; S.cursor.y = y;
    drawCursor();
    push({ t: 'move', x, y });
  }

  function applyView() {
    const canvas = q('#screen-canvas');
    if (!canvas) return;
    const scale = S.view.scale;
    canvas.style.transform = `scale(${scale.toFixed(3)})`;
    // Phóng to thì bám theo con trỏ, để cái mình đang rê luôn nằm giữa
    // khung nhìn thay vì trôi ra ngoài mép.
    canvas.style.transformOrigin = `${(S.cursor.x * 100).toFixed(1)}% ${(S.cursor.y * 100).toFixed(1)}%`;
    drawCursor();
    const label = q('#screen-zoom');
    if (label) label.textContent = Math.round(scale * 100) + '%';
  }

  /* ===================================================================
     BÀN PHÍM
     Ô nhập ẩn để gọi bàn phím điện thoại lên. Nghe `input` chứ không chỉ
     `keydown`: bàn phím ảo Android phần lớn báo keyCode 229 vô nghĩa, còn
     `input` thì luôn có chữ thật — kể cả khi bộ gõ tiếng Việt ghép dấu.
     =================================================================== */
  function keyboardOn() {
    const field = q('#screen-input');
    if (!field) return;
    field.value = '';
    field.focus({ preventScroll: true });
  }

  function onInput(event) {
    const field = event.target;
    const type = event.inputType || '';
    if (type === 'deleteContentBackward') { push({ t: 'key', k: 'Backspace' }); field.value = ''; return; }
    if (type === 'insertLineBreak') { push({ t: 'key', k: 'Enter' }); field.value = ''; return; }
    if (type.startsWith('insertComposition')) return;   // đợi gõ xong dấu
    const value = field.value;
    if (!value) return;
    field.value = '';
    sendTyped(value);
  }

  function sendTyped(value) {
    // Đang bật phím bổ trợ thì mỗi chữ là một tổ hợp (Ctrl+C…), không
    // phải chữ để gõ ra.
    if (S.mods.size) {
      const mods = [...S.mods];
      for (const char of value) push({ t: 'key', k: char, mods });
      clearMods();
      return;
    }
    push({ t: 'text', s: value });
  }

  function onKeyDown(event) {
    const key = event.key || '';
    if (key.length > 1 && key !== 'Unidentified') {
      // Phím có tên (Enter, Tab, ArrowUp…): gửi thẳng, chặn không cho
      // trình duyệt tự xử lý (Tab sẽ nhảy tiêu điểm khỏi ô nhập).
      event.preventDefault();
      const mods = [...S.mods];
      push({ t: 'key', k: key, mods });
      if (mods.length) clearMods();
    }
  }

  function clearMods() {
    S.mods.clear();
    for (const button of document.querySelectorAll('[data-mod]')) button.classList.remove('on');
  }

  /* ===================================================================
     KHOÁ AN TOÀN
     =================================================================== */
  async function setUnlocked(want) {
    try {
      const result = await api(want ? '/api/screen/unlock' : '/api/screen/lock',
        { method: 'POST', body: {} });
      S.unlocked = !!result.unlocked;
      S.seconds = result.unlock_seconds || 0;
      setLocked(!S.unlocked);
    } catch (error) {
      showToast(error.message || 'Không đổi được trạng thái khoá', true);
    }
  }

  function setLocked(locked) {
    S.unlocked = !locked;
    const shield = q('#screen-locked');
    if (shield) shield.hidden = !locked;
    const button = q('#screen-lock');
    if (button) {
      button.classList.toggle('on', !locked);
      button.textContent = locked ? '🔒' : '🔓';
      button.setAttribute('aria-label', locked ? 'Mở khoá điều khiển' : 'Khoá điều khiển');
    }
    meta();
  }

  /* ===================================================================
     DÒNG TRẠNG THÁI
     =================================================================== */
  function meta() {
    const line = q('#screen-meta');
    if (!line) return;
    const parts = [];
    if (S.stats?.fps) parts.push(`${S.stats.fps} hình/giây`);
    if (S.rtt) parts.push(`${S.rtt} ms`);
    if (S.unlocked) parts.push(`mở khoá ${S.seconds}s`);
    else parts.push('đang khoá');
    line.textContent = parts.join(' · ');
  }

  function hint(message) {
    const box = q('#screen-hint');
    if (!box) return;
    box.textContent = message || '';
    box.hidden = !message;
  }

  /* ===================================================================
     LUỒNG HÌNH
     =================================================================== */
  function streamUrl() {
    const preset = PRESETS[S.preset] || PRESETS.balanced;
    return `/api/screen/stream?w=${preset.w}&q=${preset.q}&fps=${preset.fps}`
      + `&mon=${S.mon}&t=${Date.now()}`;
  }

  function startStream() {
    const image = q('#screen-live');
    if (!image) return;
    image.src = streamUrl();
  }

  function stopStream() {
    const image = q('#screen-live');
    if (!image) return;
    // Gán chuỗi rỗng là cách duy nhất chắc chắn cắt được kết nối MJPEG.
    // Chỉ ẩn thẻ đi thì trình duyệt vẫn tải tiếp, máy vẫn chụp tiếp, pin
    // điện thoại vẫn hết — chỉ là không ai nhìn.
    image.removeAttribute('src');
  }

  async function loadInfo() {
    const info = await api('/api/screen/info');
    if (!info.available) throw new Error(info.reason || 'Máy không hỗ trợ.');
    S.monitors = info.monitors || [];
    if (!S.monitors.some(m => m.id === S.mon)) S.mon = S.monitors[0]?.id ?? 1;
    S.stats = info.stats;
    setLocked(!info.unlocked);
    S.seconds = info.unlock_seconds || 0;
    return info;
  }

  /* ===================================================================
     MỞ / ĐÓNG
     =================================================================== */
  async function open() {
    const dialog = q(DIALOG);
    if (!dialog || S.open) return;
    try {
      await loadInfo();
    } catch (error) {
      showToast(error.message || 'Không mở được màn hình', true);
      return;
    }
    S.open = true;
    S.view.scale = 1;
    renderControls();
    dialog.showModal();
    applyView();
    drawCursor();
    startStream();
    meta();
  }

  function close() {
    const dialog = q(DIALOG);
    S.open = false;
    stopStream();
    S.queue.length = 0;
    clearTimeout(touch.holdTimer);
    // Đóng màn hình là khoá lại. Bỏ mở khoá lơ lửng thì lần sau lỡ tay
    // chạm vào là máy nhận lệnh thật — mà mình còn tưởng đang xem thôi.
    if (S.unlocked) api('/api/screen/lock', { method: 'POST', body: {} }).catch(() => {});
    S.unlocked = false;
    if (dialog?.open) dialog.close();
  }

  function renderControls() {
    const bar = q('#screen-bar');
    if (!bar) return;
    const monitorPicker = S.monitors.length > 1
      ? `<select id="screen-mon" aria-label="Chọn màn hình">${S.monitors.map(m =>
          `<option value="${m.id}"${m.id === S.mon ? ' selected' : ''}>${esc(m.label)}</option>`).join('')}</select>`
      : '';
    bar.innerHTML = `
      <button class="button small ${S.mode === 'pad' ? 'primary' : 'ghost'}" data-screen-mode="pad">Bàn di</button>
      <button class="button small ${S.mode === 'direct' ? 'primary' : 'ghost'}" data-screen-mode="direct">Chạm thẳng</button>
      ${monitorPicker}
      <select id="screen-preset" aria-label="Chất lượng hình">${Object.entries(PRESETS).map(([key, value]) =>
        `<option value="${key}"${key === S.preset ? ' selected' : ''}>${value.label}</option>`).join('')}</select>
      <span id="screen-zoom">100%</span>`;
  }

  /* ===================================================================
     NỐI DÂY
     =================================================================== */
  function bind() {
    const dialog = q(DIALOG);
    if (!dialog) return;
    const stage = q('#screen-stage');

    stage.addEventListener('pointerdown', event => {
      if (!S.unlocked) { showToast('Bấm ổ khoá ở trên để mở điều khiển'); return; }
      event.preventDefault();
      onDown(event);
    });
    stage.addEventListener('pointermove', event => { if (S.unlocked) onMove(event); }, { passive: true });
    for (const type of ['pointerup', 'pointercancel']) {
      stage.addEventListener(type, event => { if (S.unlocked) onUp(event); });
    }
    // Chặn menu chuột phải của trình duyệt: giữ lâu trên ảnh là lệnh KÉO
    // THẢ của mình, không phải lệnh "lưu ảnh" của Chrome.
    stage.addEventListener('contextmenu', event => event.preventDefault());

    q('#screen-close')?.addEventListener('click', close);
    q('#screen-lock')?.addEventListener('click', () => setUnlocked(!S.unlocked));
    q('#screen-keyboard')?.addEventListener('click', keyboardOn);
    q('#screen-input')?.addEventListener('input', onInput);
    q('#screen-input')?.addEventListener('keydown', onKeyDown);
    q('#screen-input')?.addEventListener('compositionend', event => {
      if (event.data) { sendTyped(event.data); event.target.value = ''; }
    });

    dialog.addEventListener('close', () => { S.open = false; stopStream(); });
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });

    document.addEventListener('click', event => {
      const mode = event.target.closest('[data-screen-mode]')?.dataset.screenMode;
      if (mode) {
        S.mode = mode;
        localStorage.setItem('pc-screen-mode', mode);
        renderControls();
        hint(mode === 'pad'
          ? 'Vuốt để đẩy con trỏ · chạm để bấm · giữ lâu để kéo'
          : 'Chạm thẳng vào chỗ muốn bấm');
        setTimeout(() => hint(''), 2600);
      }
      const key = event.target.closest('[data-key]')?.dataset.key;
      if (key) {
        const mods = [...S.mods];
        push({ t: 'key', k: key, mods });
        if (mods.length) clearMods();
        navigator.vibrate?.(8);
      }
      const mod = event.target.closest('[data-mod]');
      if (mod) {
        const name = mod.dataset.mod;
        if (S.mods.has(name)) S.mods.delete(name); else S.mods.add(name);
        mod.classList.toggle('on', S.mods.has(name));
      }
      const combo = event.target.closest('[data-combo]')?.dataset.combo;
      if (combo) {
        const [main, ...mods] = combo.split('+').reverse();
        push({ t: 'key', k: main, mods });
        navigator.vibrate?.(8);
      }
      if (event.target.closest('#screen-open')) open();
    });

    document.addEventListener('change', event => {
      if (event.target.id === 'screen-preset') {
        S.preset = event.target.value;
        localStorage.setItem('pc-screen-preset', S.preset);
        startStream();
      }
      if (event.target.id === 'screen-mon') {
        S.mon = Number(event.target.value);
        localStorage.setItem('pc-screen-mon', String(S.mon));
        S.cursor = { x: 0.5, y: 0.5 };
        startStream();
        drawCursor();
      }
    });

    // Điện thoại tắt màn hoặc chuyển app: cắt luồng hình. Không cắt thì
    // máy vẫn chụp 10 hình/giây để gửi cho một cái màn hình đang tắt.
    document.addEventListener('visibilitychange', () => {
      if (!S.open) return;
      if (document.hidden) stopStream(); else startStream();
    });

    q('#screen-live')?.addEventListener('error', () => {
      if (S.open && !document.hidden) setTimeout(startStream, 1200);
    });
  }

  window.openRemoteScreen = open;
  // Cửa sổ chẩn đoán: mở Console gõ `pcScreen.state()` là thấy ngay đang
  // ở chế độ nào, mấy ngón đang chạm, hàng đợi còn bao nhiêu sự kiện,
  // nhịp hình và độ trễ thật. Không có nó thì mọi lỗi cử chỉ đều phải
  // đoán mò, vì cử chỉ không để lại dấu vết gì trên màn hình.
  window.pcScreen = {
    state: () => ({
      open: S.open, mode: S.mode, mon: S.mon, preset: S.preset,
      unlocked: S.unlocked, seconds: S.seconds,
      fingers: touch.points.size, gesture: touch.gesture,
      twoFinger: touch.twoFinger, holding: touch.holding,
      queued: S.queue.length, flying: S.flying,
      cursor: S.cursor, zoom: S.view.scale, rtt: S.rtt, stats: S.stats,
    }),
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();
