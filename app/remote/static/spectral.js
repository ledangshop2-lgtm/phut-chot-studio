'use strict';
/* =====================================================================
   PHÚT CHÓT · lớp chuyển động "ẢO MA" — tầng ngoài cùng
   ---------------------------------------------------------------------
   Thứ tự nạp: anime → app → graph → more → control → motion → spectral.
   Tệp này KHÔNG sửa gì của motion.js, chỉ bọc thêm một lượt nữa. Gỡ thẻ
   <script> của nó ra là app quay về đúng bản "ít chuyển động mà có
   nghĩa" của motion.js; đổi theme sang Tối/Sáng/Tương phản thì nó tự
   ngủ, không tốn một khung hình nào.

   Ba câu hỏi tự đặt trước khi thêm bất cứ thứ gì vào đây:
     • Nó có nói điều gì THẬT không? (đang chạy, vừa xong, vừa chạm tay)
       — cực quang và bụi hồn là nền, còn lại phải bám dữ liệu thật.
     • Nó có sống sót qua nhịp dựng lại 3 giây không? DOM bị đập đi xây
       lại liên tục, nên hiệu ứng dài hơi phải nằm ở LỚP RIÊNG (canvas
       #pc-aether, nhóm SVG #pc-spirits) chứ không bám vào thẻ của app.
     • Máy yếu thì nó tự tắt chưa? Xem watchdog FPS ở cuối tệp.

   Đồ nghề anime.js v4 mà motion.js chưa đụng tới, tệp này dùng nốt:
     createTimer        → một vòng lặp rAF duy nhất cho canvas bụi hồn
     createScope        → gắn cả cụm vào media query, đổi là tự dọn
     createAnimatable   → bụi hồn trôi theo ngón tay, một tween sống mãi
     createSeededRandom → bụi rải ngẫu nhiên nhưng LẶP LẠI được giữa các lần mở
     createTimeline     → hoạt cảnh hiện hình lúc đổi sang theme này
     svg.createMotionPath → đốm hồn trôi dọc dây nối trong sơ đồ
     svg.morphTo        → hào quang node đang chạy phập phồng đổi hình
     waapi.animate      → gợn sóng lúc chạm: chạy thẳng trên compositor
     irregular          → nhịp chập chờn của nến, không phải của đèn nháy
     text.scrambleText  → nhãn in hoa tự xếp lại khi đổi màn
     utils.wrap/mapRange/clamp/cleanInlineStyles → toán và dọn dẹp

   Bốn món còn lại của thư viện — createDraggable (vuốt đóng tấm trượt),
   onScroll (danh sách dài hiện dần), svg.createDrawable (dây nối tự vẽ)
   và splitText (tiêu đề hiện từng chữ) — đã nằm trong motion.js; hai tệp
   cộng lại là dùng hết bộ đồ nghề, không chồng chéo món nào.
   ================================================================== */
(function () {
  const A = window.anime;
  if (!A) return;                       // không có thư viện thì thôi, im lặng

  const {
    animate, stagger, utils: U, createTimer, createTimeline, createAnimatable,
    createScope, createSeededRandom, svg, waapi, text,
  } = A;
  const scrambleText = (text && text.scrambleText) || A.scrambleText;
  const irregular = A.irregular;

  const root = document.documentElement;
  const reduceQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  const q = (sel, scope = document) => scope.querySelector(sel);
  const qa = (sel, scope = document) => [...scope.querySelectorAll(sel)];

  // Dấu phiên bản + công tắc tay: mở Console gõ `pcSpectral.lite(true)` là
  // ép chế độ nhẹ, `pcSpectral.off()` là tắt hẳn lớp này trong phiên đó.
  window.pcSpectral = {
    version: '2026-09-03-a',
    lite(on = true) { root.classList.toggle('pc-lite', on); teardown(); sync(false); },
    off() { forced = false; teardown(); },
    on() { forced = true; sync(); },
    // `pcSpectral.state()` — một dòng để biết vì sao màn hình đang trông
    // như thế: lớp có sống không, có đang ở chế độ nhẹ không, hệ điều
    // hành có bảo giảm chuyển động không.
    state() {
      return { live, lite: lite(), calm: calm(), theme: root.dataset.theme, forced };
    },
  };

  let forced = null;        // null = theo theme, true/false = ép tay
  let live = false;         // lớp ảo ma đang chạy hay không
  let scope = null;         // createScope: nơi mọi animation dài hơi sống
  const stops = [];         // hàm dọn dẹp, gọi ngược khi tắt

  function wanted() {
    if (forced !== null) return forced;
    return root.dataset.theme === 'spectral';
  }
  function lite() { return root.classList.contains('pc-lite'); }
  function calm() { return reduceQuery.matches; }

  /* ===================================================================
     1 · BỤI HỒN — canvas #pc-aether
     Một canvas duy nhất, một vòng lặp createTimer duy nhất. Mỗi đốm là
     một sprite vẽ sẵn (drawImage) chứ không phải createRadialGradient
     mỗi khung hình: khác nhau khoảng mười lần chi phí trên điện thoại.
     =================================================================== */
  function aether() {
    if (lite() || calm()) return () => {};
    const canvas = document.createElement('canvas');
    canvas.id = 'pc-aether';
    canvas.setAttribute('aria-hidden', 'true');
    document.body.appendChild(canvas);
    const ctx = canvas.getContext('2d', { alpha: true });
    if (!ctx) { canvas.remove(); return () => {}; }

    // Hai sprite đốm sáng, vẽ sẵn một lần rồi chỉ còn là phép dán ảnh.
    // Cố tình KHÔNG dùng ctx.filter='hue-rotate()' để đổi màu từng đốm:
    // canvas filter bắt trình duyệt dựng lại cả tầng vẽ mỗi lần đổi, đắt
    // hơn hẳn so với việc giữ sẵn hai tấm sprite.
    function makeSprite(mid, out) {
      const cv = document.createElement('canvas');
      cv.width = cv.height = 64;
      const c = cv.getContext('2d');
      const g = c.createRadialGradient(32, 32, 0, 32, 32, 32);
      g.addColorStop(0, 'rgba(226,255,250,.95)');
      g.addColorStop(.35, mid);
      g.addColorStop(1, out);
      c.fillStyle = g;
      c.fillRect(0, 0, 64, 64);
      return cv;
    }
    const sprites = {
      cyan: makeSprite('rgba(126,247,221,.45)', 'rgba(126,247,221,0)'),
      violet: makeSprite('rgba(167,139,250,.42)', 'rgba(167,139,250,0)'),
    };

    // Hạt giống cố định: cùng một máy mở lại thì bụi rơi y như cũ, nên
    // lúc chỉnh tay không phải đoán xem mình vừa đổi cái gì.
    const rnd = createSeededRandom ? createSeededRandom(0x50435043) : Math.random;
    const dust = [];
    let w = 0, h = 0, dpr = 1;

    let refit = 0;
    function fit() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = window.innerWidth; h = window.innerHeight;
      // Trang mở trong tab chưa được bố cục (đang ở nền, hoặc trong khung
      // xem thu nhỏ) thì innerWidth có thể là 0 — đo lúc đó là được một
      // canvas 0x0 câm lặng suốt phiên. Hẹn đo lại thay vì tin số đó.
      if (!w || !h) { clearTimeout(refit); refit = setTimeout(fit, 400); return; }
      canvas.width = Math.floor(w * dpr); canvas.height = Math.floor(h * dpr);
      canvas.style.width = w + 'px'; canvas.style.height = h + 'px';
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      // Mật độ theo diện tích màn, chặn trên 46: điện thoại dọc ra
      // khoảng 18–22 đốm, màn hình máy tính khoảng 40.
      const want = U.clamp(Math.round((w * h) / 26000), 12, 46);
      while (dust.length > want) dust.pop();
      while (dust.length < want) dust.push(seed(true));
    }
    function seed(anywhere) {
      const r = () => (typeof rnd === 'function' ? rnd() : Math.random());
      return {
        x: r() * w,
        y: anywhere ? r() * h : h + 30,
        size: U.mapRange(r(), 0, 1, 10, 46),
        drift: U.mapRange(r(), 0, 1, -9, 9),   // px/giây theo trục ngang
        rise: U.mapRange(r(), 0, 1, 7, 26),    // px/giây bay lên
        phase: r() * Math.PI * 2,
        sway: U.mapRange(r(), 0, 1, 6, 26),
        alpha: U.mapRange(r(), 0, 1, .12, .5),
        hue: r() < .26 ? 'violet' : 'cyan',
      };
    }

    fit();
    window.addEventListener('resize', fit, { passive: true });

    // Cực quang và bụi hồn trôi nhẹ theo ngón tay — createAnimatable giữ
    // một tween sống mãi, mỗi lần chạm chỉ đẩy đích tới chứ không dựng
    // animation mới (dựng mới mỗi pointermove là cách chắc chắn nhất để
    // làm nóng máy).
    const glide = createAnimatable ? createAnimatable(canvas, {
      x: { duration: 900, ease: 'out(3)' },
      y: { duration: 900, ease: 'out(3)' },
    }) : null;
    function follow(event) {
      if (!glide) return;
      const nx = (event.clientX / window.innerWidth - .5) * 2;
      const ny = (event.clientY / window.innerHeight - .5) * 2;
      glide.x(nx * 18).y(ny * 14);
    }
    window.addEventListener('pointermove', follow, { passive: true });

    let seconds = 0;
    const timer = createTimer({
      onUpdate: self => {
        const dt = Math.min(self.deltaTime, 48) / 1000;   // nhảy khung thì bỏ qua
        seconds += dt;
        ctx.clearRect(0, 0, w, h);
        ctx.globalCompositeOperation = 'lighter';
        for (let i = 0; i < dust.length; i++) {
          const p = dust[i];
          p.y -= p.rise * dt;
          p.x += (p.drift + Math.sin(seconds * .6 + p.phase) * p.sway) * dt;
          p.x = U.wrap(p.x, -60, w + 60);
          if (p.y < -60) Object.assign(p, seed(false));
          // Đốm mờ dần ở hai đầu màn hình: không có ai "biến mất" đột ngột.
          const fade = U.clamp(U.mapRange(p.y, -40, h * .25, 0, 1), 0, 1)
                     * U.clamp(U.mapRange(p.y, h + 40, h * .8, 0, 1), 0, 1);
          ctx.globalAlpha = p.alpha * fade;
          const s = p.size;
          ctx.drawImage(sprites[p.hue], p.x - s / 2, p.y - s / 2, s, s);
        }
        ctx.globalAlpha = 1;
        ctx.globalCompositeOperation = 'source-over';
      },
    });

    return () => {
      timer.pause();
      clearTimeout(refit);
      window.removeEventListener('resize', fit);
      window.removeEventListener('pointermove', follow);
      canvas.remove();
    };
  }

  /* ===================================================================
     2 · CHẠM TAY — gợn sóng lân tinh
     waapi.animate chạy thẳng trên compositor: kể cả lúc luồng chính đang
     bận dựng lại trang thì vòng sóng vẫn nở đều, không giật.
     =================================================================== */
  const SWEEPABLE = '.button, .icon-button, .nav-item, .menu-card, .control-key,'
    + ' .picker-item, .theme-card, .tab-pill';
  function touchLayer() {
    function onDown(event) {
      const target = event.target.closest(SWEEPABLE);
      if (target && !target.disabled) {
        target.classList.add('pc-sweep');
        setTimeout(() => target.classList.remove('pc-sweep'), 700);
      }
      if (calm() || lite()) return;
      ripple(event.clientX, event.clientY);
    }
    function ripple(x, y) {
      if (!Number.isFinite(x)) return;
      const ring = document.createElement('div');
      // CSP chặn thuộc tính style= viết trong chuỗi HTML, nhưng ghi qua
      // CSSOM thì không sao — đây cũng là đường anime.js đi.
      Object.assign(ring.style, {
        position: 'fixed', left: (x - 9) + 'px', top: (y - 9) + 'px',
        width: '18px', height: '18px', borderRadius: '50%', zIndex: '90',
        pointerEvents: 'none',
        border: '1px solid rgba(126,247,221,.85)',
        boxShadow: '0 0 22px rgba(126,247,221,.55), inset 0 0 12px rgba(167,139,250,.5)',
      });
      document.body.appendChild(ring);
      const done = () => ring.remove();
      if (waapi && waapi.animate) {
        waapi.animate(ring, {
          scale: [1, 7], opacity: [.85, 0],
          duration: 620, ease: 'out(3)', onComplete: done,
        });
      } else {
        animate(ring, { scale: [1, 7], opacity: [.85, 0], duration: 620, ease: 'out(3)', onComplete: done });
      }
      setTimeout(done, 1200);   // chốt an toàn: không bao giờ để rác lại
    }
    document.addEventListener('pointerdown', onDown, { passive: true, capture: true });
    return () => document.removeEventListener('pointerdown', onDown, true);
  }

  /* ===================================================================
     3 · NHỊP NỀN — đánh dấu thứ ĐANG CHẠY
     App dựng lại #content mỗi ba giây, nên đây là một lượt quét rẻ tiền
     chạy sau mỗi lần dựng: thẻ nào có nhãn "Đang chạy" thì đeo vòng
     sáng, thanh tiến độ của nó thì có dòng chảy. Không đụng nội dung.
     =================================================================== */
  const CARDS = ['.workflow-card', '.queue-card', '.profile-card', '.row-card',
    '.incident-card', '.compact-row', '.event-card'];
  // Dấu hiệu "đang chạy" trong app có hai kiểu viết: nhãn chữ .status.running
  // (thẻ to) và chấm màu .compact-dot.running (dòng gọn). Bắt cả hai.
  const BUSY = '.status.running, .status.working, .compact-dot.running';
  function markRunning() {
    if (!live) return;
    for (const card of qa(CARDS.map(sel => '#content ' + sel).join(','))) {
      card.classList.toggle('pc-run', !!card.querySelector(BUSY));
    }
    // Thanh tiến độ KHÔNG đánh dấu ở đây: motion.js đã gắn lớp .live cho
    // tối đa hai thanh đang chạy và nằm trong tầm mắt. Spectral chỉ tô lại
    // lớp .live đó cho sáng hơn — thêm cơ chế thứ hai song song là cách
    // chắc chắn nhất để hai bên đá nhau về sau.
  }

  // Nhãn nhỏ in hoa (HỆ THỐNG, LUỒNG GẦN ĐÂY…) là chỗ DUY NHẤT được đảo
  // chữ: nó ngắn, không ai đang đọc dở, và motion.js đã giữ chỗ h1 rồi.
  // Ba nhãn một lượt, chỉ khi vừa ĐỔI MÀN.
  function hauntLabels() {
    if (!live || calm() || !scrambleText) return;
    const labels = qa('#content .eyebrow').filter(el => !el.children.length).slice(0, 3);
    for (const el of labels) {
      try {
        U.remove(el);
        animate(el, { innerHTML: scrambleText(), duration: 620, ease: 'linear' });
      } catch (_) { /* chữ vẫn nằm đó, chỉ là không đảo */ }
    }
  }

  /* ===================================================================
     4 · SƠ ĐỒ — lớp hồn nằm ngoài vùng bị dựng lại
     graph.js ghi đè innerHTML của #graph-root mỗi lần poll, nên mọi thứ
     nhét vào trong đó sống được đúng hai giây. Lớp này là một <g> ANH EM
     của #graph-root, chỉ soi gương thuộc tính transform của nó, nên hào
     quang và đốm hồn cứ trôi liên tục qua các lần dựng lại.
     =================================================================== */
  const RUNNING_FILL = '#f59e0b';        // STATUS_COLOR.running trong graph.js
  const NODE_W = 172;                    // hằng số bố cục của graph.js

  function spirits() {
    const svgEl = q('#graph-svg');
    const gRoot = q('#graph-root');
    if (!svgEl || !gRoot) return () => {};

    const layer = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    layer.id = 'pc-spirits';
    layer.setAttribute('pointer-events', 'none');
    svgEl.appendChild(layer);
    // Kho hình đích cho morphTo: các <path> ẩn, không bao giờ được vẽ.
    const defs = document.createElementNS('http://www.w3.org/2000/svg', 'defs');
    layer.appendChild(defs);

    let signature = '';
    let timers = [];

    function clear() {
      for (const item of timers) { try { item.revert ? item.revert() : item.pause(); } catch (_) {} }
      timers = [];
      while (layer.childNodes.length > 1) layer.removeChild(layer.lastChild);
      while (defs.firstChild) defs.removeChild(defs.firstChild);
    }

    function make(tag, attrs) {
      const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const key in attrs) el.setAttribute(key, attrs[key]);
      return el;
    }
    // Chữ nhật bo góc viết bằng path để morphTo có cái mà nắn.
    function roundRect(x, y, w, h, r) {
      const k = Math.min(r, w / 2, h / 2);
      return `M ${x + k} ${y} H ${x + w - k} A ${k} ${k} 0 0 1 ${x + w} ${y + k}`
        + ` V ${y + h - k} A ${k} ${k} 0 0 1 ${x + w - k} ${y + h}`
        + ` H ${x + k} A ${k} ${k} 0 0 1 ${x} ${y + h - k}`
        + ` V ${y + k} A ${k} ${k} 0 0 1 ${x + k} ${y} Z`;
    }

    function resync() {
      if (!live) return;
      layer.setAttribute('transform', gRoot.getAttribute('transform') || '');
      const edges = qa('.gedge:not(.temp)', gRoot);
      const hot = qa('.gnode', gRoot).filter(node =>
        [...node.querySelectorAll('circle')].some(c => (c.getAttribute('fill') || '').toLowerCase() === RUNNING_FILL));
      const next = edges.map(e => e.getAttribute('d')).join('|') + '#' + hot.map(n => n.dataset.node).join(',');
      if (next === signature) return;   // sơ đồ không đổi: đừng dựng lại gì cả
      signature = next;
      clear();
      if (calm() || lite()) return;

      /* --- hào quang node đang chạy: phập phồng đổi hình bằng morphTo --- */
      for (const node of hot.slice(0, 6)) {
        const body = node.querySelector('.gnode-body');
        if (!body) continue;
        const height = Number(body.getAttribute('height')) || 60;
        const move = /translate\(\s*(-?[\d.]+)[ ,]+(-?[\d.]+)/.exec(node.getAttribute('transform') || '');
        const x = move ? Number(move[1]) : 0, y = move ? Number(move[2]) : 0;
        const halo = make('path', {
          class: 'pc-halo', d: roundRect(x - 5, y - 5, NODE_W + 10, height + 10, 17), opacity: '.42',
        });
        layer.appendChild(halo);
        const morph = (svg && svg.morphTo) || A.morphTo;
        const beat = { opacity: [.42, .12], duration: 2200, ease: 'inOutSine', loop: true, alternate: true };
        if (morph) {
          // Hình đích nằm trong <defs> nên không bao giờ được vẽ ra; nó chỉ
          // tồn tại để morphTo có cái mà nắn tới — hào quang vì thế phồng
          // lên xẹp xuống như khối sương chứ không phải cái khung nhấp nháy.
          const target = make('path', { d: roundRect(x - 11, y - 11, NODE_W + 22, height + 22, 28) });
          defs.appendChild(target);
          beat.d = morph(target);
        }
        try { timers.push(animate(halo, beat)); } catch (_) { halo.remove(); }
      }

      /* --- đốm hồn trôi dọc dây nối ------------------------------------
         Sáu dây một lúc là đủ: mắt không đếm được nhiều hơn, mà mỗi đốm
         là một tween sống mãi. Dây nào cắm vào node đang chạy được ưu
         tiên, vì đó mới là chỗ dữ liệu ĐANG thật sự chảy qua. */
      const motion = (svg && svg.createMotionPath) || A.createMotionPath;
      if (!motion || !edges.length) return;
      const hotIds = new Set(hot.map(n => n.dataset.node));
      const ranked = edges.slice().sort((a, b) => score(b) - score(a)).slice(0, 6);
      function score(edge) {
        const id = edge.dataset.edgeLine || '';
        return [...hotIds].some(nid => id.includes(nid)) ? 1 : 0;
      }
      ranked.forEach((edge, index) => {
        let path;
        try { path = motion(edge); } catch (_) { return; }
        const orb = make('circle', { class: 'pc-orb', r: '3.4', cx: '0', cy: '0' });
        layer.appendChild(orb);
        timers.push(animate(orb, {
          translateX: path.translateX,
          translateY: path.translateY,
          opacity: [{ to: .9, duration: 260 }, { to: .9, duration: 1900 }, { to: 0, duration: 340 }],
          duration: 2500 + index * 190,
          delay: index * 320,
          ease: 'inOutQuad',
          loop: true,
        }));
      });
    }

    // graph.js dựng lại toàn bộ khi poll (childList) và đổi transform khi
    // kéo/zoom (attributes). Bắt cả hai, gộp lại bằng requestAnimationFrame
    // để một lần kéo tay không gọi sync sáu chục lần.
    let queued = 0;
    const observer = new MutationObserver(() => {
      if (queued) return;
      queued = setTimeout(() => { queued = 0; try { resync(); } catch (_) {} }, 50);
    });
    observer.observe(gRoot, { childList: true, attributes: true, attributeFilter: ['transform'] });
    resync();

    return () => { observer.disconnect(); clear(); layer.remove(); };
  }

  /* ===================================================================
     5 · HIỆN HÌNH — dòng thời gian lúc bật theme
     Một createTimeline, ba nhịp: màn sáng lóe lên, thanh trên/dưới thở
     ra, các khối trong màn dâng lên so le. Chỉ chạy lúc BẬT, không chạy
     mỗi lần dựng lại.
     =================================================================== */
  function materialize() {
    // Hoạt cảnh này GIẤU nội dung rồi mới cho hiện lại, nên chỉ chạy khi
    // trang đang thật sự được vẽ. Tab ở nền thì anime.js ngủ (motion.js
    // bật pauseOnDocumentHidden) và nội dung sẽ nằm im trong vô hình cho
    // tới lúc chốt an toàn dọn hộ — thà không diễn còn hơn.
    if (calm() || document.visibilityState !== 'visible') return;
    const veil = document.createElement('div');
    Object.assign(veil.style, {
      position: 'fixed', inset: '0', zIndex: '95', pointerEvents: 'none', opacity: '0',
      background: 'radial-gradient(circle at 50% 45%, rgba(126,247,221,.28), rgba(167,139,250,.16) 45%, transparent 72%)',
    });
    document.body.appendChild(veil);

    // CỐ TÌNH không đụng vào .topbar và .bottom-nav: boot() của motion.js
    // đang thả hai thanh đó vào chỗ bằng dòng thời gian riêng. Hai lớp
    // cùng giành một thuộc tính là kiểu lỗi chỉ hiện ra trên máy chậm.
    const cards = lite() ? [] : qa('#content > *').slice(0, 6);
    const tl = createTimeline ? createTimeline({ defaults: { ease: 'outExpo' } }) : null;
    if (!tl) { veil.remove(); return; }

    tl.add(veil, { opacity: [0, .9, 0], duration: 1150, ease: 'inOutQuad' }, 0)
      .call(() => veil.remove(), 1200);
    if (cards.length) {
      tl.add(cards, {
        opacity: [0, 1], translateY: [14, 0], filter: ['blur(9px)', 'blur(0px)'],
        duration: 720, delay: stagger(46),
        onComplete: self => { U.cleanInlineStyles(self); for (const el of cards) el.style.filter = ''; },
      }, 160);
    }
    // Chốt an toàn của luật số 4 trong motion.js: hỏng đường nào thì sau
    // 2,5 giây mọi thứ vẫn phải lòi ra, không được để màn hình trắng.
    setTimeout(() => {
      veil.remove();
      for (const el of cards) {
        if (!el || !el.style) continue;
        el.style.opacity = ''; el.style.filter = ''; el.style.transform = '';
      }
    }, 2500);
  }

  /* ===================================================================
     6 · CHẬP CHỜN — ngọn nến, không phải đèn nháy
     eases.irregular cho nhịp lệch tự nhiên: sáng đều một lúc rồi hụt đi
     một cái rất ngắn. Chỉ đeo cho logo và chấm kết nối — hai thứ luôn
     nằm ở góc mắt, không ai nhìn thẳng.
     =================================================================== */
  function candle() {
    const marks = [q('.brand img'), q('#connection')].filter(Boolean);
    if (!marks.length || calm() || lite()) return () => {};
    const ease = irregular ? irregular(14, 1.4) : 'inOutSine';
    const anim = animate(marks, {
      opacity: [{ to: .78 }, { to: 1 }],
      duration: 5200, ease, loop: true, alternate: true, delay: stagger(400),
    });
    return () => { try { anim.revert(); } catch (_) {} };
  }

  /* ===================================================================
     7 · BẬT / TẮT
     =================================================================== */
  // `flash` = có diễn hoạt cảnh hiện hình không. Đổi theme thì có; còn
  // dựng lại vì watchdog hạ cấp hay vì bật chế độ nhẹ thì KHÔNG — nháy cả
  // màn hình đúng lúc máy đang đuối là kiểu "hiệu ứng" tệ nhất có thể.
  function build(flash) {
    if (live) return;
    live = true;
    // createScope buộc cả cụm vào một media query: người dùng bật "giảm
    // chuyển động" giữa chừng là anime tự gọi hàm dọn, không cần mình
    // ngồi canh từng animation một.
    const run = () => {
      stops.push(aether());
      stops.push(touchLayer());
      stops.push(candle());
      markRunning();
      if (flash) materialize();
    };
    if (createScope) {
      scope = createScope({ mediaQueries: { calm: '(prefers-reduced-motion: reduce)' } })
        .add(self => { run(); return () => { while (stops.length) safely(stops.pop()); }; });
    } else { run(); }
  }
  function safely(fn) { try { fn && fn(); } catch (_) {} }

  function teardown() {
    if (!live) return;
    live = false;
    while (stops.length) safely(stops.pop());
    if (scope) { safely(() => scope.revert()); scope = null; }
    safely(dropSpirits);
    for (const el of qa('.pc-run, .pc-sweep')) el.classList.remove('pc-run', 'pc-sweep');
  }

  let dropSpirits = () => {};
  // Gọi từ trình quan sát theme và từ các mốc khởi động thì `flash` là
  // một Event/MutationRecord (truthy) hoặc undefined — đều được diễn.
  // Chỉ chỗ nào cố tình truyền false mới dựng lại trong im lặng.
  function sync(flash) {
    if (wanted()) build(flash !== false); else teardown();
  }

  /* --- bám vào các hàm sẵn có, đúng kiểu bọc ngoài của motion.js ----- */
  const rawRender = window.render;
  if (typeof rawRender === 'function') {
    window.render = function () {
      const result = rawRender.apply(this, arguments);
      if (live) markRunning();
      return result;
    };
  }
  const rawPaintBars = window.paintBars;
  if (typeof rawPaintBars === 'function') {
    window.paintBars = function () {
      const result = rawPaintBars.apply(this, arguments);
      if (live) markRunning();
      return result;
    };
  }
  const rawOpenGraph = window.openGraph;
  if (typeof rawOpenGraph === 'function') {
    window.openGraph = async function () {
      const result = await rawOpenGraph.apply(this, arguments);
      if (live) {
        safely(dropSpirits);
        // Nhường motion.js vẽ xong dây nối cái đã; hẹn giờ chứ không
        // dùng rAF, để tab đang bị ghìm nhịp vẫn dựng được lớp hồn.
        setTimeout(() => { if (live) dropSpirits = spirits(); }, 80);
      }
      return result;
    };
  }
  // Đóng sơ đồ thì gỡ lớp hồn: sáu tween trôi vô tận không việc gì phải
  // sống tiếp khi hộp thoại đã đóng.
  const graphDialog = q('#graph-dialog');
  if (graphDialog) {
    graphDialog.addEventListener('close', () => { safely(dropSpirits); dropSpirits = () => {}; });
  }
  // Đổi màn: đảo chữ nhãn. `data-view` là thuộc tính của nút điều hướng.
  document.addEventListener('click', event => {
    if (!live) return;
    if (event.target.closest('.nav-item, [data-view]')) setTimeout(hauntLabels, 90);
  });

  /* --- theo dõi theme: đổi sang Tối/Sáng/Tương phản là tự ngủ -------- */
  new MutationObserver(sync).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  reduceQuery.addEventListener?.('change', () => { teardown(); sync(); });

  /* ===================================================================
     8 · WATCHDOG — máy đuối thì tự hạ cấp
     Đo khung hình trong 1,6 giây đầu. Dưới 42 FPS là máy đang vật lộn
     với blur + cực quang, bật pc-lite: bỏ nền động, giữ nguyên bảng màu
     và mọi hiệu ứng bấm. Đo một lần mỗi lần mở trang, không đo lại.
     =================================================================== */
  function watchdog(attempt = 0) {
    if (!live || calm() || lite()) return;
    // Máy ít RAM thì khỏi đo, hạ cấp luôn.
    if ((navigator.deviceMemory || 8) <= 2) { root.classList.add('pc-lite'); teardown(); sync(false); return; }
    let frames = 0;
    let stalled = document.visibilityState !== 'visible';
    const start = performance.now();
    (function tick() {
      frames++;
      if (document.visibilityState !== 'visible') stalled = true;
      const spent = performance.now() - start;
      if (spent < 1600) { requestAnimationFrame(tick); return; }
      const fps = frames / (spent / 1000);
      // Tab bị ẩn, hoặc trình duyệt ghìm nhịp vì trang đang ở nền, thì rAF
      // chỉ chạy vài lần một giây — đó KHÔNG phải máy yếu. Số dưới 20
      // khung hình trong 1,6 giây là dấu hiệu bị ghìm, không phải dấu
      // hiệu đuối sức: đo lại lần nữa rồi mới dám kết luận.
      if (stalled || frames < 20) {
        if (attempt < 2) setTimeout(() => watchdog(attempt + 1), 3000);
        return;
      }
      if (fps >= 42) return;
      root.classList.add('pc-lite');
      teardown(); sync(false);     // dựng lại ở chế độ nhẹ, không nháy màn
      console.info('[spectral] ' + Math.round(fps) + ' FPS — chuyển sang chế độ nhẹ (pc-lite).');
    })();
  }

  /* --- khởi động ------------------------------------------------------
     control.js áp theme trong bind() của nó, mà bind() có thể chạy ngay
     hoặc phải đợi DOMContentLoaded — tùy trang đã phân tích xong chưa.
     Nên gọi sync() ở CẢ BA mốc; build() tự chặn gọi trùng bằng cờ `live`.

     Cố tình KHÔNG dùng requestAnimationFrame để khởi động: tab chưa được
     vẽ (đang ở nền, hoặc trong khung xem thu nhỏ) thì trình duyệt ghìm
     rAF lại, và cả lớp này sẽ không bao giờ chạy — lỗi rất khó thấy vì
     mở tab lên nhìn thì mọi thứ "có vẻ" bình thường, chỉ thiếu hiệu ứng. */
  sync();
  document.addEventListener('DOMContentLoaded', sync);
  window.addEventListener('load', sync);
  setTimeout(() => { sync(); watchdog(); }, 900);
})();
