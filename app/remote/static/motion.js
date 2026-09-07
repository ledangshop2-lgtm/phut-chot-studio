'use strict';
/* =====================================================================
   PHÚT CHÓT · lớp chuyển động — dựng trên anime.js v4.5.0
   Thư viện nằm ở /vendor/anime.umd.min.js, KHÔNG gọi CDN: máy chủ gửi
   `script-src 'self'`, và điện thoại thường mở trang này qua LAN nên
   không chắc có internet.

   Bản này đi theo đúng một câu: ÍT THỨ ĐỘNG HƠN, NHƯNG ĐỘNG CÓ NGHĨA HƠN.
   Bản trước cái gì cũng nhúc nhích — mọi thanh tiến độ đều quét sáng, mọi
   thẻ đổi trạng thái đều nháy vòng, mọi dòng chữ có số đều lăn, đổi màn là
   hai mươi hai khối cùng bay. Nhiều chuyển động cùng lúc thì mắt không biết
   nhìn đâu, nên hóa ra chẳng nhấn mạnh được gì cả. Luật mới:

   • NGÂN SÁCH CHUYỂN ĐỘNG. Mỗi lượt dựng lại chỉ được phép: 2 thanh quét
     sáng, 3 thẻ nháy, 5 thẻ mới hiện ra, 12 khối bay vào. Vượt thì thôi.
   • CHỈ DIỄN TRONG TẦM MẮT. Khối nằm ngoài màn hình thì hiện thẳng, không
     tốn khung hình và không tạo cảm giác "trang đang giật".
   • CHỈ SỐ MỚI LĂN. Số liệu thật (thống kê, phần trăm) mới chạy con lăn;
     câu chữ để yên.
   • CHUYỆN HIẾM MỚI ĐƯỢC DIỄN TO. Mục vừa xong, máy vừa mất kết nối —
     những lúc đó mới cho hiệu ứng đắt tiền, vì nó hiếm nên không gây rối.

   Năm luật xương sống, phá luật nào là giao diện hỏng luật đó:

   1. Trang TỰ DỰNG LẠI MỖI BA GIÂY (loadState → render). Cho nên hoạt
      cảnh "vào màn" chỉ được chạy khi ĐỔI MÀN. Nhịp nền chỉ được chạy
      hoạt cảnh "khác biệt": thanh tiến độ trượt tới số mới, con số lăn,
      thẻ mới vừa xuất hiện thì hiện ra.
   2. CSP `style-src 'self'` bỏ qua thuộc tính style= viết trong chuỗi
      HTML, nhưng KHÔNG chặn ghi qua CSSOM (el.style.x = …). anime.js đi
      đúng đường CSSOM nên chạy bình thường — cũng chính là lý do
      paintBars phải tồn tại.
   3. Bật "giảm chuyển động" trong hệ điều hành thì mọi thứ trả về đúng
      bản gốc: không hoạt cảnh, không vuốt đóng, không quét sáng.
   4. Hoạt cảnh nào GIẤU nội dung trước khi hiện lại thì BẮT BUỘC có chốt
      an toàn: hỏng đường nào cũng phải lòi chữ ra, không được để trang
      trắng. Xem hàm reveal().
   5. Tệp này chỉ BỌC NGOÀI các hàm sẵn có (render, paintBars, showToast,
      openGraph, renderDetail, renderLogs). Không sửa logic; gỡ thẻ
      <script> này ra là app chạy y như trước.

   Đồ nghề anime.js v4 dùng ở đây (bản cũ mới xài có một nửa):
      animate · stagger · spring · splitText   → đã có từ trước
      createTimeline   → mở app: xếp thứ tự thay vì ba hoạt cảnh giành nhau
      createDraggable  → vuốt xuống để đóng tấm trượt
      createAnimatable → vệt sáng thanh điều hướng bám tab mượt hơn
      onScroll         → danh sách dài hiện dần theo lúc cuộn tới
      scrambleText     → chữ đảo loạn rồi tự xếp lại, chỉ dùng cho tin hiếm
      svg.createDrawable → dây nối trong sơ đồ tự vẽ
      stagger({grid})  → bảng chọn node nở ra từ giữa
   ================================================================== */
(function () {
  const A = window.anime;
  if (!A) { console.warn('[motion] Không nạp được anime.js — giao diện chạy không hoạt cảnh.'); return; }

  const animate = A.animate;
  const stagger = A.stagger;
  const U = A.utils || {};
  const setStyle = U.set || A.set;
  const cleanStyles = U.cleanInlineStyles || A.cleanInlineStyles || (() => {});
  const stopAnim = U.remove || A.remove || (() => {});
  // v4.5 đổi tên createSpring thành spring; giữ cả hai đường để bản cũ vẫn chạy.
  const makeSpring = A.spring || A.createSpring;
  const spring = (stiffness, damping) => makeSpring({ stiffness, damping });
  // Năm món dưới đây có thể vắng nếu ai đó thay bằng bản anime gọn hơn.
  // Thiếu món nào thì phần đó tự tắt, phần còn lại vẫn chạy.
  const createTimeline = A.createTimeline;
  const createDraggable = A.createDraggable;
  const createAnimatable = A.createAnimatable;
  const onScroll = A.onScroll;
  const scrambleText = (A.text && A.text.scrambleText) || A.scrambleText;

  // Nhịp hoạt cảnh tự ngủ khi người dùng chuyển app — đỡ pin điện thoại.
  if (A.engine) A.engine.pauseOnDocumentHidden = true;

  const media = window.matchMedia('(prefers-reduced-motion: reduce)');
  let OFF = media.matches;
  const syncMode = () => document.body.classList.toggle('pc-motion', !OFF);
  media.addEventListener?.('change', event => { OFF = event.matches; syncMode(); });
  syncMode();

  /* --- ngân sách chuyển động ------------------------------------------
     Đây là chỗ duy nhất cần vặn nếu sau này thấy còn rối mắt, hoặc ngược
     lại là quá tẻ. Giảm xuống là trang tĩnh hơn, tăng lên là nhộn hơn. */
  const BUDGET = {
    enter: 12,   // số khối được bay vào khi đổi màn
    pop: 5,      // số thẻ mới được hiện ra mỗi nhịp nền
    flash: 3,    // số thẻ được nháy viền mỗi nhịp nền
    sheen: 2,    // số thanh tiến độ được quét sáng cùng lúc
    grid: 36,    // số ô trong bảng chọn node được nở ra
  };

  const q = (sel, root = document) => root.querySelector(sel);
  const qa = (sel, root = document) => [...root.querySelectorAll(sel)];
  const contentEl = () => q('#content');
  // currentView là `let` cấp cao nhất của app.js: cùng phạm vi khai báo
  // toàn cục nên đọc thẳng được, nhưng vẫn bọc để không bao giờ nổ.
  function view() { try { return currentView; } catch (_) { return ''; } }
  function clearBox(target) {
    for (const node of (Array.isArray(target) ? target : [target])) {
      if (!node || !node.style) continue;
      node.style.transform = '';
      node.style.opacity = '';
      node.style.willChange = '';
    }
  }
  // Ngoài tầm mắt thì đừng diễn: vừa tốn khung hình vừa làm trang có cảm
  // giác lúc nào cũng đang cựa quậy ở đâu đó.
  function inView(el, pad = 60) {
    if (!el || !el.getBoundingClientRect) return false;
    const box = el.getBoundingClientRect();
    if (!box.height && !box.width) return false;
    return box.top < window.innerHeight + pad && box.bottom > -pad;
  }

  /* --- khóa nhận dạng phần tử qua các lần dựng lại --------------------
     DOM bị đập đi xây lại mỗi ba giây nên không giữ được tham chiếu.
     Khóa = đường đi rút gọn tới thẻ mang data-id/data-job/… gần nhất. */
  function keyOf(el) {
    const parts = [];
    let node = el, guard = 0;
    while (node && node !== document.body && node.id !== 'content' && guard++ < 14) {
      const data = node.dataset || {};
      const id = data.id || data.job || data.profile || data.node || data.compactOpen;
      if (id) { parts.push('@' + id); break; }
      const parent = node.parentElement;
      parts.push(node.tagName + ':' + (parent ? [...parent.children].indexOf(node) : 0));
      node = parent;
    }
    return view() + '|' + parts.reverse().join('>');
  }
  function zoneOf(el) {
    if (el.closest('#graph-dialog')) return 'graph';
    const dialog = el.closest('dialog');
    return dialog ? 'dlg:' + (dialog.id || '?') : view();
  }
  function barKey(el, index) {
    const host = el.closest('[data-id],[data-job],[data-profile],[data-node],[data-compact-open]');
    if (host) {
      const data = host.dataset;
      const id = data.id || data.job || data.profile || data.node || data.compactOpen;
      return zoneOf(el) + '|@' + id + '#' + qa('[data-bar],[data-fill]', host).indexOf(el);
    }
    return zoneOf(el) + '|bar#' + index;
  }

  /* === 1. Thanh tiến độ trượt thay vì nhảy ========================== */
  const memBar = new Map();
  const rawPaintBars = window.paintBars;

  function tweenBar(el, to, index, apply) {
    const key = barKey(el, index);
    const from = memBar.has(key) ? memBar.get(key) : 0;
    memBar.set(key, to);
    // Đặt ngay giá trị đầu: thanh vừa dựng lại chưa có bề rộng, mà <i>
    // là display:block nên mặc định đầy 100% — chờ khung hình đầu tiên
    // của anime là thấy nó lóe đầy rồi mới tụt xuống.
    apply(from);
    if (OFF || Math.abs(to - from) < 0.4) { apply(to); return; }
    const proxy = { v: from };
    animate(proxy, {
      v: to, duration: 700, ease: 'out(3)',
      onUpdate: () => apply(proxy.v),
      onComplete: () => apply(to),
    });
  }

  window.paintBars = function (root = document) {
    if (OFF) return rawPaintBars(root);
    qa('[data-bar]', root).forEach((el, i) => {
      const to = Math.max(0, Math.min(100, Number(el.dataset.bar) || 0));
      tweenBar(el, to, i, value => { el.style.width = value.toFixed(2) + '%'; });
    });
    qa('[data-fill]', root).forEach((el, i) => {
      const to = Math.max(0, Math.min(100, Number(el.dataset.fill) || 0));
      tweenBar(el, to, 1000 + i, value => el.style.setProperty('--p', value.toFixed(2) + '%'));
    });
  };

  /* === 2. Con số lăn thay vì nhảy ==================================== */
  // Danh sách này CỐ TÌNH HẸP. Bản trước gom cả `.hero p`, `.counts span`,
  // `.section-title span`, `.batch` — tức là gần như mọi dòng chữ có chứa
  // số đều tự chạy chữ mỗi ba giây, đọc một câu mà chữ nhảy dưới mắt.
  // Giữ đúng bốn chỗ là SỐ LIỆU THẬT, còn lại thay thẳng như cũ.
  const COUNTERS = '.stat b, .overview-top h2, .overview-pct, .compact-pct';
  const NUM = /-?\d+(?:[.,]\d+)?/g;

  function textCells() {
    const root = contentEl();
    return root ? qa(COUNTERS, root).filter(el => !el.children.length) : [];
  }
  function snapText() {
    const map = new Map();
    for (const el of textCells()) map.set(keyOf(el), el.textContent);
    return map;
  }
  function shape(text) { return text.replace(NUM, ' '); }
  function rollNumbers(el, oldText, newText) {
    if (!el || oldText === newText) return;
    const a = oldText.match(NUM), b = newText.match(NUM);
    if (!a || !b || a.length !== b.length || shape(oldText) !== shape(newText)) return;
    const from = a.map(s => parseFloat(s.replace(',', '.')));
    const to = b.map(s => parseFloat(s.replace(',', '.')));
    if (from.every((value, i) => value === to[i])) return;
    const decimals = b.map(s => (s.split(/[.,]/)[1] || '').length);
    const proxy = { t: 0 };
    animate(proxy, {
      t: 1, duration: 560, ease: 'out(3)',
      onUpdate: () => {
        let i = 0;
        el.textContent = newText.replace(NUM, () => {
          const value = from[i] + (to[i] - from[i]) * proxy.t;
          const digits = decimals[i++];
          return digits ? value.toFixed(digits) : String(Math.round(value));
        });
      },
      onComplete: () => { el.textContent = newText; },
    });
  }

  /* === 3. Hiện dần theo lúc cuộn tới (onScroll) ======================
     Chỉ dùng cho hai chỗ ỔN ĐỊNH — thân tấm trượt và danh sách nhật ký —
     vì hai chỗ này KHÔNG bị nhịp ba giây dựng lại. Nếu đem onScroll gắn
     vào màn Tổng quan thì cứ ba giây lại đẻ một mớ bộ theo dõi trỏ vào
     các thẻ đã bị vứt đi.

     Luật 4: hàm này giấu nội dung đi (opacity 0) rồi mới hiện lại, nên
     bắt buộc phải có chốt. Chốt gồm hai lớp:
       · onScroll hỏng / không có  → hiện thẳng, không giấu gì hết.
       · onScroll có mà không bắn → hẹn giờ 2,5 giây rồi tự lộ ra.
     Thà mất hiệu ứng còn hơn để người ta nhìn vào khoảng trắng. */
  let watchers = [];
  function dropWatchers() {
    for (const observer of watchers) { try { observer.revert?.(); } catch (_) {} }
    watchers = [];
  }
  function reveal(rows, container, start = 0) {
    if (!rows || !rows.length) return;
    const show = () => { for (const el of rows) { stopAnim(el); clearBox(el); } };
    if (OFF || !onScroll) { show(); return; }
    let observer;
    try { observer = onScroll(container ? { container, repeat: false } : { repeat: false }); }
    catch (_) { show(); return; }
    watchers.push(observer);
    setStyle(rows, { opacity: 0, translateY: 12 });
    try {
      animate(rows, {
        opacity: 1, translateY: 0, duration: 520, ease: 'outExpo',
        delay: stagger(34, { start }), autoplay: observer,
        onComplete: self => { cleanStyles(self); clearBox(rows); },
      });
    } catch (_) { show(); return; }
    // Chốt an toàn: sau 2,5 giây mà dòng nào vẫn còn bị giấu thì lôi ra
    // bằng tay. Mất hiệu ứng, nhưng không bao giờ mất chữ.
    setTimeout(() => {
      for (const el of rows) {
        if (el.isConnected && el.style.opacity === '0') { stopAnim(el); clearBox(el); }
      }
    }, 2500);
  }

  /* === 4. Vào màn: chỉ những gì đang nhìn thấy mới bay lên ===========
     Bản trước lấy tới 22 khối và cho cả ba thứ cùng chạy (mờ + trượt +
     phóng). Ba kênh biến đổi một lúc trên hai chục thẻ là công thức chuẩn
     của "rối mắt". Giờ còn hai kênh, quãng đường ngắn hơn, và tuyệt đối
     không đụng tới khối đang nằm ngoài màn hình. */
  const GROUPS = '.card-list, .stats, .rename-list, .node-rows, .picker-grid';
  function blocks() {
    const root = contentEl();
    if (!root) return [];
    const out = [];
    for (const child of root.children) {
      if (!inView(child)) continue;
      if (child.matches(GROUPS) && child.children.length) {
        for (const row of child.children) { if (inView(row)) out.push(row); }
      } else out.push(child);
      if (out.length >= BUDGET.enter) break;
    }
    return out.slice(0, BUDGET.enter);
  }

  function enterView() {
    dropWatchers();
    const rows = blocks();
    if (!rows.length) return;
    stopAnim(rows);
    setStyle(rows, { opacity: 0, translateY: 10 });
    animate(rows, {
      opacity: 1, translateY: 0,
      duration: 520, ease: 'outExpo',
      delay: stagger(28, { start: 20 }),
      onComplete: self => { cleanStyles(self); clearBox(rows); },
    });
    headline();
  }

  // Tiêu đề màn hiện lên từng chữ. Chỗ duy nhất dùng splitText, và chỉ cho
  // thẻ h1 của hộp điều khiển — h1 các màn khác đã đi chung nhịp bay ở
  // trên rồi, tách chữ thêm lần nữa là hai hoạt cảnh chồng lên một dòng.
  function headline() {
    const el = q('#content .hero h1');
    if (!el || typeof A.splitText !== 'function') return;
    try {
      const split = A.splitText(el, { chars: true });
      const chars = split.chars || [];
      if (!chars.length || chars.length > 48) { split.revert?.(); return; }
      setStyle(chars, { opacity: 0, translateY: 9 });
      animate(chars, {
        opacity: 1, translateY: 0,
        duration: 480, ease: 'outExpo', delay: stagger(11, { start: 90 }),
      });
    } catch (_) { /* chữ vẫn hiện bình thường, chỉ là không có hiệu ứng */ }
  }

  // Chữ đảo loạn rồi tự xếp lại. Đắt tiền, nên chỉ để dành cho tin HIẾM:
  // mất/nối lại kết nối, và câu "Máy đang chạy việc / rảnh" đổi vế. Đem
  // cái này rắc lên mọi nhãn là hỏng cả trang.
  function scramble(el, duration = 620) {
    if (!el || OFF || !scrambleText) return false;
    try {
      stopAnim(el);
      animate(el, { innerHTML: scrambleText(), duration, ease: 'linear' });
      return true;
    } catch (_) { return false; }
  }

  /* === 5. Nhịp nền: chỉ động vào chỗ vừa đổi ======================== */
  const CARDS = '#content [data-id], #content [data-job], #content [data-profile],'
    + ' #content [data-compact-open]';
  let memCards = new Set();

  function seedCards() { memCards = new Set(qa(CARDS).map(keyOf)); }

  function popNewCards() {
    const fresh = [];
    for (const el of qa(CARDS)) {
      const key = keyOf(el);
      if (memCards.has(key)) continue;
      memCards.add(key);
      if (inView(el)) fresh.push(el);
    }
    const rows = fresh.slice(0, BUDGET.pop);
    if (!rows.length) return;
    stopAnim(rows);
    setStyle(rows, { opacity: 0, translateY: 10 });
    animate(rows, {
      opacity: 1, translateY: 0, duration: 480, ease: 'outExpo', delay: stagger(40),
      onComplete: self => { cleanStyles(self); clearBox(rows); },
    });
  }

  function statusCells() { return qa('#content [data-id] .status, #content [data-job] .status'); }
  function snapStatus() {
    const map = new Map();
    for (const badge of statusCells()) map.set(keyOf(badge), badge.textContent);
    return map;
  }
  // Thẻ nào vừa đổi trạng thái thì đánh dấu cho mắt bắt được — nhưng nhẹ
  // tay: một vòng viền trong mờ dần, không còn quầng sáng nở 14px như cũ.
  // Riêng thẻ VỪA XONG thì được ưu ái hơn: vòng xanh + một nhịp nảy rất
  // nhỏ. Chuyện này hiếm nên diễn to được mà không thành ồn.
  function flashChanged(before) {
    if (!before) return;
    const hits = [];
    for (const badge of statusCells()) {
      const old = before.get(keyOf(badge));
      if (old === undefined || old === badge.textContent) continue;
      const card = badge.closest('[data-id],[data-job]');
      if (card && inView(card)) hits.push({ card, badge });
    }
    // Đổi hàng loạt (bấm "Chạy tất cả") thì im lặng: nháy mười lăm thẻ một
    // lúc chỉ tổ chói mắt, mà cũng chẳng chỉ ra được thẻ nào đáng nhìn.
    if (!hits.length || hits.length > BUDGET.flash) return;
    for (const hit of hits) {
      const card = hit.card;
      const done = /completed|success/.test(hit.badge.className);
      const cls = done ? 'pc-done' : 'pc-flash';
      card.classList.remove('pc-flash', 'pc-done');
      void card.offsetWidth;                  // ép trình duyệt chạy lại keyframe
      card.classList.add(cls);
      setTimeout(() => card.classList.remove(cls), 1200);
      if (done) {
        stopAnim(card);
        setStyle(card, { scale: 0.99 });
        animate(card, { scale: 1, duration: 760, ease: spring(180, 13), onComplete: () => clearBox(card) });
      }
    }
  }

  // Thanh tiến độ của mục ĐANG CHẠY được đánh dấu để CSS quét một vệt
  // sáng qua. Bản trước đánh dấu MỌI thanh đang chạy — mười mục chạy song
  // song là mười vệt sáng chạy loạn. Giờ chỉ hai thanh đầu tiên trong tầm
  // mắt: đủ để biết máy còn thở, mà không biến trang thành sàn nhảy.
  function markLive() {
    let budget = BUDGET.sheen;
    for (const bar of qa('.progress')) {
      const host = bar.closest('[data-id],[data-job],.compact-row,.graph-progress,.workflow-card')
        || bar.parentElement;
      const running = !!(host && host.querySelector('.status.running, .compact-dot.running, .stage-chip.running'));
      const live = running && budget > 0 && inView(bar, 0);
      if (live) budget--;
      bar.classList.toggle('live', live);
    }
  }

  /* === 6. Thanh điều hướng: vệt sáng bám theo tab ====================
     Năm ô của .bottom-nav là lưới 5 cột đều nhau, nên bề rộng vệt sáng
     KHÔNG bao giờ đổi — chỉ có vị trí ngang. Vì thế đặt cỡ một lần bằng
     CSS rồi giao riêng trục x cho createAnimatable: nó giữ sẵn một dòng
     chảy liên tục, bấm nhanh mấy tab liền nhau vẫn mượt chứ không phải
     dựng hoạt cảnh mới đè lên hoạt cảnh cũ. */
  let glowX = null;
  function navGlow() {
    const nav = q('.bottom-nav');
    if (!nav) return null;
    let glow = nav.querySelector('.nav-glow');
    if (!glow) { glow = document.createElement('i'); glow.className = 'nav-glow'; nav.prepend(glow); }
    return glow;
  }
  function moveGlow(animated) {
    const nav = q('.bottom-nav'), glow = navGlow();
    const active = nav && nav.querySelector('.nav-item.active');
    if (!nav || !glow || !active) return;
    const box = active.getBoundingClientRect(), frame = nav.getBoundingClientRect();
    const x = box.left - frame.left;
    glow.style.width = box.width + 'px';
    glow.style.height = box.height + 'px';
    glow.style.top = (box.top - frame.top) + 'px';
    if (OFF || !animated || !createAnimatable) {
      glowX = null;
      setStyle(glow, { x, opacity: 1 });
      return;
    }
    if (!glowX) {
      try { glowX = createAnimatable(glow, { x: { unit: 'px', duration: 520, ease: 'out(3)' } }); }
      catch (_) { glowX = null; }
      setStyle(glow, { opacity: 1 });
    }
    if (glowX) glowX.x(x); else setStyle(glow, { x, opacity: 1 });
    const icon = active.querySelector('span');
    if (icon) {
      stopAnim(icon);
      setStyle(icon, { scale: 0.86 });
      animate(icon, { scale: 1, duration: 620, ease: spring(260, 20), onComplete: () => clearBox(icon) });
    }
  }
  window.addEventListener('resize', () => { glowX = null; moveGlow(false); });

  /* === 7. Bọc render() ============================================== */
  const rawRender = window.render;
  let lastView = null;

  window.render = function () {
    const beforeText = OFF ? null : snapText();
    const beforeStatus = OFF ? null : snapStatus();
    const beforeHero = OFF ? '' : (q('#content .hero h1')?.textContent || '');
    rawRender();
    const now = view();
    const changed = now !== lastView;
    lastView = now;
    markLive();
    moveGlow(changed);
    if (OFF) return;
    if (changed) { seedCards(); enterView(); return; }
    popNewCards();
    flashChanged(beforeStatus);
    // "Máy đang chạy việc" ⇄ "Máy đang rảnh": mỗi ngày đổi vài lần, đúng
    // loại tin hiếm mà chữ đảo loạn xứng đáng được dùng.
    const hero = q('#content .hero h1');
    if (hero && beforeHero && hero.textContent !== beforeHero) scramble(hero, 560);
    for (const el of textCells()) rollNumbers(el, beforeText.get(keyOf(el)) ?? el.textContent, el.textContent);
  };

  // Dòng trạng thái kết nối nằm NGOÀI #content nên nhịp dựng lại không
  // đụng tới; theo dõi riêng bằng MutationObserver. Cờ `busy` để tránh
  // vòng lặp: chính scrambleText cũng ghi vào innerHTML.
  (function watchConnection() {
    const el = q('#connection');
    if (!el || !scrambleText || typeof MutationObserver !== 'function') return;
    let last = el.textContent, busy = false;
    new MutationObserver(() => {
      if (busy || OFF) { last = el.textContent; return; }
      const now = el.textContent;
      if (!now || now === last) return;
      last = now;
      busy = true;
      if (!scramble(el, 560)) { busy = false; return; }
      setTimeout(() => { busy = false; last = el.textContent; }, 760);
    }).observe(el, { childList: true, characterData: true, subtree: true });
  })();

  /* === 8. Toast bật lên ============================================== */
  const rawToast = window.showToast;
  let toastOut = null;
  window.showToast = function (message, error = false) {
    const el = q('#toast');
    if (OFF || !el) return rawToast(message, error);
    el.textContent = message;
    el.className = 'toast show' + (error ? ' error' : '');
    clearTimeout(toastOut);
    stopAnim(el);
    setStyle(el, { opacity: 0, translateX: '-50%', translateY: 26, scale: 0.96 });
    // Lò xo giảm chấn cao hơn bản cũ (17 → 24): vẫn có sức nảy nhưng thôi
    // rung ba bốn nhịp, vì cái này bật lên ngay tầm mắt.
    animate(el, { opacity: 1, translateY: 0, scale: 1, duration: 760, ease: spring(190, 24) });
    toastOut = setTimeout(() => {
      animate(el, {
        opacity: 0, translateY: 20, scale: 0.97, duration: 240, ease: 'inQuad',
        onComplete: () => { el.className = 'toast'; },
      });
    }, 2600);
  };

  /* === 9. Hộp thoại: trượt lên / nở ra / VUỐT XUỐNG ĐỂ ĐÓNG =========
     Chỉ ba hộp của màn chính mới có hoạt cảnh ĐÓNG. Các hộp trong trình
     sơ đồ đóng/mở lồng nhau theo luồng riêng (đóng node rồi mở lại ngay),
     làm chậm việc đóng ở đó là tự chuốc lỗi trạng thái. */
  const EXIT_OK = new Set(['item-dialog', 'create-dialog', 'rename-dialog']);
  const rawShow = HTMLDialogElement.prototype.showModal;
  const rawClose = HTMLDialogElement.prototype.close;

  /* --- vuốt xuống để đóng (createDraggable) ---------------------------
     Đây là món đáng giá nhất mang từ anime.js v4 về: tấm trượt cao 92%
     màn hình, mà nút ✕ nằm tít trên đầu — ngón cái với không tới. Kéo
     mép trên xuống là đóng, đúng thói quen của mọi app điện thoại.

     Ba điểm phải cẩn thận, sai chỗ nào là hỏng chỗ đó:
     · TAY CẦM CHỈ LÀ .sheet-head. Cho kéo cả tấm thì thân tấm hết cuộn.
     · Draggable và hoạt cảnh mở cùng ghi vào transform, nên chỉ bật
       draggable SAU khi hoạt cảnh mở chạy xong.
     · Hoạt cảnh mở đổi từ '16%' sang px, để đơn vị khớp với px của
       draggable — trộn hai hệ đo trong một transform là lệch tấm. */
  const DRAGS = new WeakMap();
  const SWIPE_OK = new Set(['item-dialog', 'rename-dialog', 'picker-dialog', 'node-dialog', 'browse-dialog']);

  function dismiss(dialog) {
    // #browse-dialog trả kết quả qua một Promise; đóng thẳng là treo lời
    // hứa đó. Bấm hộ nút Hủy để luồng chọn đường dẫn kết thúc tử tế.
    if (dialog.id === 'browse-dialog') { q('#browse-cancel')?.click(); return; }
    dialog.close();
  }

  function swipeOf(dialog) {
    if (DRAGS.has(dialog)) return DRAGS.get(dialog);
    if (!createDraggable || !SWIPE_OK.has(dialog.id)) { DRAGS.set(dialog, null); return null; }
    const head = dialog.querySelector('.sheet-head');
    if (!head) { DRAGS.set(dialog, null); return null; }
    let mark = 0, lastY = 0, speed = 0;
    let drag = null;
    try {
      drag = createDraggable(dialog, {
        trigger: head,
        x: false,
        // Kéo lên thì nặng tay hẳn: tấm đã chạm mép trên rồi, kéo nữa là
        // vô nghĩa — nhưng vẫn cho nhúc nhích một chút để tay biết là
        // mình đang cầm được nó.
        y: { modifier: v => (v < 0 ? v * 0.16 : v) },
        dragThreshold: 6,
        releaseStiffness: 130,
        releaseDamping: 26,
        onGrab: () => { mark = performance.now(); lastY = 0; speed = 0; },
        onDrag: self => {
          const now = performance.now(), dt = now - mark;
          if (dt < 16) return;
          speed = (self.y - lastY) / dt;        // px trên mỗi mili giây
          mark = now; lastY = self.y;
        },
        // Quá 130px, hoặc hất tay đủ nhanh, thì đóng. Hai điều kiện chứ
        // không một: kéo chậm mà xa cũng đóng, hất nhanh mà ngắn cũng đóng.
        onRelease: self => { if (self.y > 130 || speed > 0.75) dismiss(dialog); },
      });
    } catch (_) { drag = null; }
    DRAGS.set(dialog, drag);
    return drag;
  }
  function armSwipe(dialog) {
    if (OFF) return;
    const drag = swipeOf(dialog);
    if (!drag) return;
    try { drag.reset(); drag.enable(); } catch (_) {}
  }
  // Trả về quãng đường ngón tay đã kéo, để hoạt cảnh đóng đi tiếp từ đó
  // chứ không giật về 0 rồi mới rơi xuống.
  function stowSwipe(dialog) {
    const drag = DRAGS.get(dialog);
    if (!drag) return 0;
    const y = Number(drag.y) || 0;
    try { drag.stop(); drag.disable(); } catch (_) {}
    return y;
  }
  function resetSwipe(dialog) {
    const drag = DRAGS.get(dialog);
    if (!drag) return;
    try { drag.reset(); } catch (_) {}
  }

  HTMLDialogElement.prototype.showModal = function () {
    if (this.dataset.pcClosing) {          // đang đóng dở mà mở lại: dứt điểm trước
      delete this.dataset.pcClosing;
      stopAnim(this); clearBox(this);
      if (this.open) rawClose.call(this);
    }
    resetSwipe(this);
    rawShow.apply(this, arguments);
    if (OFF) return;
    enterDialog(this);
  };

  HTMLDialogElement.prototype.close = function () {
    const y = stowSwipe(this);
    if (OFF || !this.open || !EXIT_OK.has(this.id) || this.dataset.pcClosing) {
      const result = rawClose.apply(this, arguments);
      clearBox(this); resetSwipe(this);
      return result;
    }
    const args = arguments;
    this.dataset.pcClosing = '1';
    const done = () => {
      delete this.dataset.pcClosing;
      clearBox(this);
      rawClose.apply(this, args);
      resetSwipe(this);
    };
    stopAnim(this);
    animate(this, this.classList.contains('sheet')
      ? { opacity: 0, translateY: (y + 80) + 'px', duration: 200, ease: 'inQuad', onComplete: done }
      : { opacity: 0, scale: 0.95, duration: 165, ease: 'inQuad', onComplete: done });
  };

  function enterDialog(dialog) {
    stopAnim(dialog);
    if (dialog.classList.contains('graph-dialog')) {
      setStyle(dialog, { opacity: 0 });
      animate(dialog, { opacity: 1, duration: 220, ease: 'outQuad', onComplete: () => clearBox(dialog) });
      const chrome = [dialog.querySelector('.graph-top'), dialog.querySelector('.graph-bar')].filter(Boolean);
      if (chrome.length) {
        setStyle(chrome, { opacity: 0, translateY: 9 });
        animate(chrome, {
          opacity: 1, translateY: 0, duration: 460, ease: 'outExpo',
          delay: stagger(55, { start: 70 }), onComplete: () => clearBox(chrome),
        });
      }
      return;
    }
    if (dialog.classList.contains('sheet')) {
      setStyle(dialog, { opacity: 0, translateY: '96px' });
      animate(dialog, {
        opacity: 1, translateY: '0px', duration: 600, ease: spring(170, 24),
        onComplete: () => { clearBox(dialog); armSwipe(dialog); },
      });
      sheetBody(dialog, 110);
      if (dialog.id === 'picker-dialog') enterPicker(dialog);
      return;
    }
    setStyle(dialog, { opacity: 0, scale: 0.94, translateY: 8 });
    animate(dialog, {
      opacity: 1, scale: 1, translateY: 0, duration: 520, ease: spring(200, 22),
      onComplete: () => clearBox(dialog),
    });
  }

  // Tám dòng đầu bay vào ngay, phần còn lại chờ cuộn tới mới hiện — thân
  // tấm trượt tự nó là một khung cuộn nên onScroll nhận nó làm container.
  function sheetBody(dialog, start = 0) {
    const body = dialog && dialog.querySelector('.sheet-body');
    if (!body) return;
    const all = [...body.children];
    const rows = all.slice(0, 8);
    if (!rows.length) return;
    stopAnim(rows);
    setStyle(rows, { opacity: 0, translateY: 12 });
    animate(rows, {
      opacity: 1, translateY: 0, duration: 520, ease: 'outExpo', delay: stagger(34, { start }),
      onComplete: self => { cleanStyles(self); clearBox(rows); },
    });
    reveal(all.slice(8, 30), body);
  }

  // Bảng chọn node là lưới thật, nên cho nó nở ra từ giữa bằng
  // stagger({grid, from:'center'}) — hiệu ứng chữ ký của anime.js, mà lại
  // hợp cảnh: mắt đang tìm một ô trong lưới thì nhịp lan từ giữa ra dẫn
  // mắt tốt hơn là quét từ trên xuống. Chỉ chạy lúc MỞ hộp; gõ vào ô tìm
  // kiếm thì bảng dựng lại mà không diễn, không thì gõ chữ nào lưới nhảy
  // chữ đó.
  function enterPicker(dialog) {
    const cells = qa('.picker-item', dialog).slice(0, BUDGET.grid);
    if (cells.length < 4) return;
    const first = cells[0].offsetTop;
    let cols = 0;
    for (const cell of cells) { if (cell.offsetTop !== first) break; cols++; }
    cols = Math.max(1, cols);
    stopAnim(cells);
    setStyle(cells, { opacity: 0, scale: 0.94 });
    animate(cells, {
      opacity: 1, scale: 1, duration: 520, ease: 'outExpo',
      delay: stagger(24, { grid: [cols, Math.ceil(cells.length / cols)], from: 'center', start: 140 }),
      onComplete: self => { cleanStyles(self); clearBox(cells); },
    });
  }

  // Nút ✕ của các tấm trượt là <form method="dialog">: trình duyệt tự
  // đóng, không đi qua close() đã bọc. Chặn lại để kịp chạy hoạt cảnh —
  // chỉ cho ba hộp trong danh sách trên.
  document.addEventListener('submit', event => {
    const form = event.target;
    if (OFF || !form.matches || !form.matches('form[method="dialog" i]')) return;
    const dialog = form.closest('dialog');
    if (!dialog || !EXIT_OK.has(dialog.id) || dialog.dataset.pcClosing) return;
    event.preventDefault();
    dialog.close();
  }, true);
  // Phím Esc cũng vậy.
  document.addEventListener('cancel', event => {
    const dialog = event.target;
    if (OFF || !dialog.id || !EXIT_OK.has(dialog.id) || dialog.dataset.pcClosing) return;
    event.preventDefault();
    dialog.close();
  }, true);

  /* === 10. Bảng chi tiết đổi tab thì nội dung xếp lại ================ */
  const rawRenderDetail = window.renderDetail;
  if (typeof rawRenderDetail === 'function') {
    window.renderDetail = function () {
      const result = rawRenderDetail.apply(this, arguments);
      if (!OFF) sheetBody(q('#item-dialog'), 0);
      return result;
    };
  }

  /* === 11. Sơ đồ node: dây vẽ dần, node hiện dần ==================== */
  // CHỈ đụng vào opacity và nét vẽ. Các thẻ <g> node mang thuộc tính
  // transform="translate(x,y)"; ghi CSS transform lên chúng là node văng
  // hết về góc trái.
  const rawOpenGraph = window.openGraph;
  if (typeof rawOpenGraph === 'function') {
    window.openGraph = async function () {
      const result = await rawOpenGraph.apply(this, arguments);
      if (!OFF) requestAnimationFrame(() => { try { enterGraph(); } catch (_) {} });
      return result;
    };
  }
  function enterGraph() {
    const root = q('#graph-root');
    if (!root) return;
    const edges = qa('.gedge:not(.temp)', root);
    const nodes = qa('.gnode', root);
    const drawable = (A.svg && A.svg.createDrawable) || A.createDrawable;
    if (edges.length && edges.length <= 60 && drawable) {
      const drawables = edges.map(el => drawable(el));
      animate(drawables, {
        draw: ['0 0', '0 1'],
        duration: 600, ease: 'inOutQuad', delay: stagger(22),
        onComplete: () => edges.forEach(el => {
          // Bắt buộc dọn: kéo node chỉ đổi thuộc tính d, mà anime ghi nét
          // đứt bằng THUỘC TÍNH (không phải style) — để sót lại thì dây nối
          // sẽ vẽ theo độ dài cũ.
          el.removeAttribute('stroke-dasharray');
          el.removeAttribute('stroke-dashoffset');
        }),
      });
    }
    if (nodes.length && nodes.length <= 60) {
      setStyle(nodes, { opacity: 0 });
      animate(nodes, {
        opacity: 1, duration: 480, ease: 'outQuad', delay: stagger(28, { start: 60 }),
        onComplete: () => nodes.forEach(el => { el.style.opacity = ''; }),
      });
    }
  }

  /* === 12. Nhật ký: sáu dòng đầu bay vào, phần sau chờ cuộn tới ====== */
  // Đây là danh sách dài nhất trong app (tới 400 sự kiện) và là màn TỰ
  // QUẢN — nhịp ba giây không dựng lại nó. Đúng chỗ để onScroll làm việc:
  // cuộn tới đâu thẻ hiện tới đó, thay vì bốn trăm thẻ cùng nhảy một lần.
  function onceFilled(el, run) {
    if (!el) return;
    if (el.children.length && !el.querySelector('.loading')) { run(); return; }
    const observer = new MutationObserver(() => {
      if (el.querySelector('.loading') || !el.children.length) return;
      observer.disconnect(); clearTimeout(timer); run();
    });
    observer.observe(el, { childList: true, subtree: true });
    const timer = setTimeout(() => observer.disconnect(), 4000);
  }
  function enterLogList() {
    onceFilled(q('#log-content'), () => {
      if (OFF) return;
      dropWatchers();
      const rows = qa('#log-content .event-card, #log-content .log-box');
      if (!rows.length) return;
      const head = rows.slice(0, 6);
      stopAnim(head);
      setStyle(head, { opacity: 0, translateY: 12 });
      animate(head, {
        opacity: 1, translateY: 0, duration: 500, ease: 'outExpo', delay: stagger(30),
        onComplete: self => { cleanStyles(self); clearBox(head); },
      });
      reveal(rows.slice(6, 120), null);
    });
  }
  const rawRenderLogs = window.renderLogs;
  if (typeof rawRenderLogs === 'function') {
    window.renderLogs = function () {
      const result = rawRenderLogs.apply(this, arguments);
      if (!OFF) enterLogList();
      return result;
    };
  }
  document.addEventListener('click', event => {
    if (!OFF && event.target.closest('[data-log-tab]')) enterLogList();
  });

  /* === 13. Bấm đâu cũng có phản hồi ================================== */
  // Danh sách hẹp lại: chỉ những thứ THẬT SỰ bấm được mới lún xuống. Bản
  // trước gồm cả `.stat`, `.workflow-card`, `.queue-card`, `.profile-card`
  // — ba loại thẻ này bấm vào thân không ra gì, nên ngón tay chạm đâu
  // cũng thấy trang nhúc nhích mà chẳng dẫn tới đâu.
  const PRESSABLE = '.button, .icon-button, .nav-item, .menu-card, .compact-row, .node-row,'
    + ' .picker-item, .role-chip, .tab-pill, .overview-error, .rename-row, .settings-head';
  const pressed = new Set();
  function press(el, down) {
    // Không gọi stopAnim ở đây: anime v4 tự thay thế tween TRÙNG THUỘC
    // TÍNH, còn gỡ sạch thì thẻ đang bay vào sẽ kẹt lại ở opacity 0.
    if (OFF || !el) return;
    if (down) { pressed.add(el); animate(el, { scale: 0.972, duration: 130, ease: 'out(2)' }); return; }
    pressed.delete(el);
    // Giảm chấn 14 → 22: nhả tay ra là về chỗ, không nhún thêm ba nhịp nữa.
    animate(el, { scale: 1, duration: 520, ease: spring(300, 22), onComplete: () => clearBox(el) });
  }
  function releaseAll() { for (const el of [...pressed]) press(el, false); }
  document.addEventListener('pointerdown', event => {
    const el = event.target.closest(PRESSABLE);
    if (el && !el.disabled) press(el, true);
  }, { passive: true });
  for (const type of ['pointerup', 'pointercancel', 'pointerleave', 'dragend']) {
    document.addEventListener(type, releaseAll, { passive: true });
  }
  document.addEventListener('scroll', releaseAll, { passive: true, capture: true });

  /* === 14. Mở app: một dòng thời gian, không phải ba hoạt cảnh đua ===
     Bản trước chạy ba animate() rời nhau rồi lấy `delay` canh cho khớp —
     kiểu canh này hỏng ngay khi ai đó sửa một con số. createTimeline cho
     nói thẳng thứ tự: thanh trên rơi xuống trước, thanh dưới trồi lên sau
     nó 80ms, vệt sáng vào chỗ cuối cùng. */
  function boot() {
    const top = q('.topbar'), nav = q('.bottom-nav');
    if (!top && !nav) { moveGlow(false); return; }
    // Ở màn rộng, CSS đã đặt translateX(-50%) cho thanh dưới. Ghi đè
    // transform thì phải giữ lại nó, nếu không thanh lệch hẳn sang phải.
    const centred = nav && getComputedStyle(nav).transform !== 'none';
    const base = centred ? { translateX: '-50%' } : {};
    if (top) setStyle(top, { opacity: 0, translateY: -12 });
    if (nav) setStyle(nav, { ...base, opacity: 0, translateY: 20 });
    const finish = () => {
      // Xóa sạch style nội tuyến: luật translateX(-50%) của CSS nhận lại
      // việc căn giữa, nên xoay ngang máy không để lại thanh lệch nửa màn.
      clearBox([top, nav].filter(Boolean));
      moveGlow(false);
    };
    if (!createTimeline) {
      if (top) animate(top, { opacity: 1, translateY: 0, duration: 560, ease: 'outExpo' });
      if (nav) animate(nav, { ...base, opacity: 1, translateY: 0, duration: 620, ease: 'outExpo', delay: 80, onComplete: finish });
      else finish();
      return;
    }
    const tl = createTimeline({ defaults: { ease: 'outExpo', duration: 560 } });
    if (top) tl.add(top, { opacity: 1, translateY: 0 }, 0);
    if (nav) tl.add(nav, { ...base, opacity: 1, translateY: 0, duration: 620 }, 80);
    tl.call(finish);
  }

  if (OFF) moveGlow(false);
  else boot();
})();
