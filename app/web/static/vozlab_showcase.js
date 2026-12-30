/* Ariana VozLab — Interactive Vapor Sphere Showcase & Admin Login Modal */
(() => {
  'use strict';

  const VAPOR_COUNT = 76;
  const SLOTS = [-2, -1, 0, 1, 2];

  const state = {
    profiles: [],
    activeIndex: 0,
    publicBaseUrl: String(window.VOZLAB_PUBLIC_BASE_URL || window.location.origin).replace(/\/+$/, ''),
    theme: localStorage.getItem('vozlab_showcase_theme') || 'dark',
    pointer: { x: -9999, y: -9999 },
    dotPoints: [],
    orbEngines: new Map(), // slot -> engine state
    dragging: false,
    dragLast: { nx: 0, ny: 0 },
  };

  function esc(val) {
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function hashString(str) {
    let h = 2166136261 >>> 0;
    const s = String(str || 'vozlab');
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function seededRandom(seed) {
    let s = seed >>> 0;
    return () => {
      s = (s * 1664525 + 1013904223) >>> 0;
      return s / 4294967296;
    };
  }

  function hslToHex(h, s, l) {
    h = ((h % 360) + 360) % 360;
    s = Math.max(0, Math.min(100, s)) / 100;
    l = Math.max(0, Math.min(100, l)) / 100;
    const c = (1 - Math.abs(2 * l - 1)) * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = l - c / 2;
    let r = 0, g = 0, b = 0;
    if (h < 60) { r = c; g = x; }
    else if (h < 120) { r = x; g = c; }
    else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; }
    else if (h < 300) { r = x; b = c; }
    else { r = c; b = x; }
    const toHex = (n) => Math.round((n + m) * 255).toString(16).padStart(2, '0');
    return `#${toHex(r)}${toHex(g)}${toHex(b)}`;
  }

  function hexToRgb(hex) {
    const clean = String(hex || '#f97316').replace('#', '');
    const full = clean.length === 3 ? clean.split('').map((c) => c + c).join('') : clean.padEnd(6, '0').slice(0, 6);
    const num = parseInt(full, 16);
    return { r: (num >> 16) & 255, g: (num >> 8) & 255, b: num & 255 };
  }

  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    let h = 0, s = 0;
    const l = (max + min) / 2;
    if (max !== min) {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      switch (max) {
        case r: h = (g - b) / d + (g < b ? 6 : 0); break;
        case g: h = (b - r) / d + 2; break;
        default: h = (r - g) / d + 4; break;
      }
      h *= 60;
    }
    return { h, s: s * 100, l: l * 100 };
  }

  function buildVaporProfile(profile) {
    const code = String(profile?.code || 'vozlab');
    const power = Math.max(1, Math.min(5, Number(profile?.power) || 2));
    const callRate = Math.max(0.001, Number(profile?.call_rate) || 0.02);
    const h = hashString(code);

    let accentHex = profile?.accent_hex && /^#[0-9a-fA-F]{6}$/.test(String(profile.accent_hex))
      ? String(profile.accent_hex)
      : null;

    let baseHue;
    let baseSat;
    let baseLight;
    if (accentHex) {
      const rgb = hexToRgb(accentHex);
      const hsl = rgbToHsl(rgb.r, rgb.g, rgb.b);
      baseHue = hsl.h;
      baseSat = Math.max(66, Math.min(92, hsl.s));
      baseLight = Math.max(48, Math.min(64, hsl.l));
    } else {
      const huePalette = [168, 198, 224, 258, 286, 326, 22, 38, 146];
      baseHue = (huePalette[h % huePalette.length] + ((h >> 6) % 24) - 12 + 360) % 360;
      baseSat = 76 + ((h >> 12) % 14);
      baseLight = 54 + ((h >> 16) % 8);
      accentHex = hslToHex(baseHue, baseSat, baseLight);
    }

    const smokeCols = [
      hexToRgb(hslToHex(baseHue + 16, Math.min(95, baseSat + 6), Math.min(76, baseLight + 18))), // luminous core
      hexToRgb(accentHex),                                                                       // saturated body
      hexToRgb(hslToHex(baseHue - 34, Math.max(58, baseSat - 6), Math.max(30, baseLight - 18))), // deep mist
    ];

    const speedBase = 0.0042 + Math.min(0.0085, callRate * 0.095) + power * 0.0008;
    const densityFactor = 0.72 + power * 0.065; // active vapor density scale (1..5)

    return {
      ...profile,
      power,
      accentHex,
      smokeCols,
      speedBase,
      densityFactor,
      seed: h,
    };
  }

  function createParticles(seed) {
    const rand = seededRandom(seed);
    const particles = [];
    for (let i = 0; i < VAPOR_COUNT; i++) {
      const angle = rand() * Math.PI * 2;
      const dist = Math.sqrt(rand()) * 0.62;
      particles.push({
        baseAngle: angle,
        baseDist: dist,
        x: Math.cos(angle) * dist,
        y: Math.sin(angle) * dist,
        vx: 0,
        vy: 0,
        orbitSpeed: (0.4 + rand() * 0.85) * (rand() > 0.5 ? 1 : -1),
        phase: rand() * Math.PI * 2,
        wobble: 0.05 + rand() * 0.14,
        radius: 0.24 + rand() * 0.28,
        alpha: 0.11 + rand() * 0.16,
        colorIdx: i < 16 ? 0 : i < 46 ? 1 : 2,
      });
    }
    return particles;
  }

  function pushVaporGas(engine, nx, ny, forceX, forceY, radius = 0.68) {
    if (!engine || !engine.particles) return;
    for (let i = 0; i < engine.particles.length; i++) {
      const p = engine.particles[i];
      const dx = p.x - nx;
      const dy = p.y - ny;
      const d = Math.hypot(dx, dy);
      if (d < radius) {
        const falloff = 1 - d / radius;
        const radialX = d > 0.001 ? dx / d : Math.cos(p.phase);
        const radialY = d > 0.001 ? dy / d : Math.sin(p.phase);
        p.vx += (forceX * 0.68 + radialX * 0.045) * falloff;
        p.vy += (forceY * 0.68 + radialY * 0.045) * falloff;
      }
    }
  }

  function renderOrbEngine(engine, nowSec, isCenter) {
    const { canvas, ctx, vp, particles } = engine;
    if (!vp) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = canvas.getBoundingClientRect();
    const cssSize = Math.max(40, Math.round(rect.width));
    const targetSize = Math.round(cssSize * dpr);
    if (canvas.width !== targetSize || canvas.height !== targetSize) {
      canvas.width = targetSize;
      canvas.height = targetSize;
    }

    const w = canvas.width;
    const h = canvas.height;
    const cx = w / 2;
    const cy = h / 2;
    const R = w * 0.49;

    ctx.save();
    ctx.clearRect(0, 0, w, h);

    // Clip to sphere
    ctx.beginPath();
    ctx.arc(cx, cy, R, 0, Math.PI * 2);
    ctx.clip();

    // Base dark radial mist
    const baseGrad = ctx.createRadialGradient(cx, cy * 0.92, R * 0.05, cx, cy, R);
    baseGrad.addColorStop(0, `rgba(${vp.smokeCols[2].r}, ${vp.smokeCols[2].g}, ${vp.smokeCols[2].b}, 0.56)`);
    baseGrad.addColorStop(0.55, 'rgba(11, 14, 28, 0.92)');
    baseGrad.addColorStop(1, 'rgba(7, 9, 18, 0.96)');
    ctx.fillStyle = baseGrad;
    ctx.fillRect(0, 0, w, h);

    const activeCount = isCenter
      ? VAPOR_COUNT
      : Math.max(38, Math.round(VAPOR_COUNT * vp.densityFactor * 0.72));

    // Volumetric screen-blended clouds (ZERO polygons, ZERO lines, ZERO ripple rings)
    ctx.globalCompositeOperation = 'screen';

    const dtStep = vp.speedBase;
    for (let i = 0; i < activeCount; i++) {
      const p = particles[i];
      p.phase += dtStep * (1.2 + Math.abs(p.orbitSpeed));
      const angle = p.baseAngle + nowSec * vp.speedBase * 18 * p.orbitSpeed;
      const distTarget = p.baseDist + Math.sin(p.phase * 0.85) * p.wobble;
      const tx = Math.cos(angle) * distTarget;
      const ty = Math.sin(angle) * distTarget;

      // Soft return-to-orbit spring + damping (vx *= 0.94, vy *= 0.94)
      p.vx += (tx - p.x) * 0.012;
      p.vy += (ty - p.y) * 0.012;
      p.vx *= 0.94;
      p.vy *= 0.94;
      p.x += p.vx;
      p.y += p.vy;

      // Soft containment inside sphere (dist > 0.72)
      const distNow = Math.hypot(p.x, p.y);
      if (distNow > 0.72) {
        const pull = (distNow - 0.72) * 0.28;
        p.x -= (p.x / distNow) * pull;
        p.y -= (p.y / distNow) * pull;
        p.vx *= 0.82;
        p.vy *= 0.82;
      }

      const px = cx + p.x * R;
      const py = cy + p.y * R;
      const pr = p.radius * R;
      const col = vp.smokeCols[p.colorIdx];
      const alpha = Math.min(0.42, p.alpha * vp.densityFactor);

      const g = ctx.createRadialGradient(px, py, 0, px, py, pr);
      g.addColorStop(0, `rgba(${col.r}, ${col.g}, ${col.b}, ${alpha.toFixed(3)})`);
      g.addColorStop(0.5, `rgba(${col.r}, ${col.g}, ${col.b}, ${(alpha * 0.36).toFixed(3)})`);
      g.addColorStop(1, `rgba(${col.r}, ${col.g}, ${col.b}, 0)`);
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(px, py, pr, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.restore();
  }

  /* ---------- Reactive Dot-Matrix Background ---------- */
  const dotCanvas = document.getElementById('dotCanvas');
  const dotCtx = dotCanvas ? dotCanvas.getContext('2d') : null;

  function resizeDotCanvas() {
    if (!dotCanvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    dotCanvas.width = Math.round(window.innerWidth * dpr);
    dotCanvas.height = Math.round(window.innerHeight * dpr);
  }

  function drawDots() {
    if (!dotCtx || !dotCanvas) return;
    const w = dotCanvas.width;
    const h = dotCanvas.height;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    dotCtx.clearRect(0, 0, w, h);

    const step = Math.round(30 * dpr);
    const radius = 1.15 * dpr;
    const isLight = state.theme === 'light';
    const px = state.pointer.x * dpr;
    const py = state.pointer.y * dpr;
    const influence = 165 * dpr;
    const activeVp = getActiveProfile();
    const ac = activeVp ? hexToRgb(activeVp.accentHex) : { r: 249, g: 115, b: 22 };

    for (let y = step / 2; y < h; y += step) {
      for (let x = step / 2; x < w; x += step) {
        const d = Math.hypot(x - px, y - py);
        if (d < influence) {
          const t = 1 - d / influence;
          const rr = radius + t * 1.45 * dpr;
          const alpha = isLight ? 0.14 + t * 0.42 : 0.16 + t * 0.5;
          dotCtx.fillStyle = `rgba(${ac.r}, ${ac.g}, ${ac.b}, ${alpha.toFixed(3)})`;
          dotCtx.beginPath();
          dotCtx.arc(x, y, rr, 0, Math.PI * 2);
          dotCtx.fill();
        } else {
          dotCtx.fillStyle = isLight ? 'rgba(17, 24, 39, 0.11)' : 'rgba(148, 163, 196, 0.15)';
          dotCtx.beginPath();
          dotCtx.arc(x, y, radius, 0, Math.PI * 2);
          dotCtx.fill();
        }
      }
    }
  }

  /* ---------- Toast ---------- */
  function showToast(msg) {
    const el = document.getElementById('vlToast');
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(state._toastTimer);
    state._toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  /* ---------- Theme Toggle ---------- */
  function applyTheme(theme) {
    state.theme = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', state.theme);
    localStorage.setItem('vozlab_showcase_theme', state.theme);
    const sun = document.getElementById('iconSun');
    const moon = document.getElementById('iconMoon');
    if (sun && moon) {
      sun.style.display = state.theme === 'dark' ? 'block' : 'none';
      moon.style.display = state.theme === 'light' ? 'block' : 'none';
    }
  }

  /* ---------- Profile Helpers & Rendering ---------- */
  function getActiveProfile() {
    if (!state.profiles.length) return null;
    const idx = ((state.activeIndex % state.profiles.length) + state.profiles.length) % state.profiles.length;
    return state.profiles[idx];
  }

  function getProfileAtOffset(offset) {
    const len = state.profiles.length;
    if (!len) return null;
    if (offset !== 0 && len === 1) return null;
    if (Math.abs(offset) === 2 && len < 4) return null;
    const idx = ((state.activeIndex + offset) % len + len) % len;
    return state.profiles[idx];
  }

  function formatUsd(val, digits = 3) {
    const n = Number(val);
    if (!Number.isFinite(n)) return '$0.000';
    return `$${n.toFixed(digits)}`;
  }

  function updateAccentCss(accentHex) {
    document.documentElement.style.setProperty('--accent', accentHex || '#f97316');
  }

  function syncOrbSlots() {
    SLOTS.forEach((slot) => {
      const slotEl = document.querySelector(`.vl-orb-slot[data-slot="${slot}"]`);
      if (!slotEl) return;
      const vp = getProfileAtOffset(slot);
      if (!vp) {
        slotEl.classList.add('is-hidden');
        return;
      }
      slotEl.classList.remove('is-hidden');
      const label = slotEl.querySelector('.vl-orb-label');
      if (label) label.textContent = vp.name;
      slotEl.setAttribute('aria-label', vp.name);
      slotEl.setAttribute('title', slot === 0 ? 'Arrastra dentro de la esfera para mover el vapor' : `Ver ${vp.name}`);

      const engine = state.orbEngines.get(slot);
      if (engine && (!engine.vp || engine.vp.code !== vp.code || engine.vp.accentHex !== vp.accentHex || engine.vp.power !== vp.power)) {
        engine.vp = vp;
        engine.particles = createParticles(vp.seed + (slot + 5) * 97);
      }
    });
  }

  function renderActiveCard() {
    const vp = getActiveProfile();
    const card = document.getElementById('vlProfileCard');
    const nameEl = document.getElementById('vlActiveName');
    const tierTop = document.getElementById('vlActiveTier');

    if (!vp) {
      if (nameEl) nameEl.textContent = 'Sin perfiles activos';
      if (tierTop) tierTop.textContent = 'Configura perfiles desde la consola /app';
      if (card) card.innerHTML = '<div class="vl-empty">No hay perfiles de voz activos publicados en este momento.</div>';
      return;
    }

    updateAccentCss(vp.accentHex);
    if (nameEl) nameEl.textContent = vp.name;
    if (tierTop) tierTop.textContent = vp.tier;

    let barsHtml = '';
    for (let i = 1; i <= 5; i++) {
      barsHtml += `<span class="vl-power-seg${i <= vp.power ? ' active' : ''}"></span>`;
    }

    if (card) {
      card.innerHTML = `
        <div class="vl-card-top">
          <button type="button" class="vl-code-pill" id="vlCopyCodeBtn" title="Copiar código del perfil">
            <span class="vl-code-text">${esc(vp.code)}</span>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <rect x="9" y="9" width="13" height="13" rx="2"></rect>
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
            </svg>
          </button>
          <span class="vl-tier-badge">${esc(vp.tier)}</span>
        </div>
        <p class="vl-purpose">${esc(vp.purpose)}</p>
        <div class="vl-card-metrics">
          <div>
            <div class="vl-metric-label">Potencia y Naturalidad (${vp.power}/5)</div>
            <div class="vl-power-bars" aria-label="Potencia ${vp.power} de 5">${barsHtml}</div>
          </div>
          <div class="vl-rates-row">
            <div class="vl-rate-item">
              <span class="vl-metric-label" style="margin-bottom:0.16rem;">Llamada</span>
              <span class="vl-rate-val">${esc(formatUsd(vp.call_rate, 3))}<span class="vl-rate-unit">/min</span></span>
            </div>
            <div class="vl-rate-item">
              <span class="vl-metric-label" style="margin-bottom:0.16rem;">Síntesis TTS</span>
              <span class="vl-rate-val">${esc(formatUsd(vp.tts_rate_1k, 3))}<span class="vl-rate-unit">/1k</span></span>
            </div>
          </div>
        </div>
      `;

      const copyBtn = document.getElementById('vlCopyCodeBtn');
      if (copyBtn) {
        copyBtn.addEventListener('click', async () => {
          try {
            await navigator.clipboard.writeText(vp.code);
            showToast(`Código copiado: ${vp.code}`);
          } catch (_) {
            showToast(vp.code);
          }
        });
      }
    }
  }

  function renderQuickPills() {
    const bar = document.getElementById('vlPillsBar');
    if (!bar) return;
    if (!state.profiles.length) {
      bar.innerHTML = '';
      return;
    }
    bar.innerHTML = state.profiles.map((vp, idx) => `
      <button
        type="button"
        class="vl-pill${idx === state.activeIndex ? ' active' : ''}"
        style="--pill-accent:${esc(vp.accentHex)}"
        data-idx="${idx}"
      >
        <span class="vl-pill-dot"></span>
        <span>${esc(vp.name)}</span>
      </button>
    `).join('');

    bar.querySelectorAll('.vl-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.getAttribute('data-idx'));
        if (Number.isInteger(idx)) selectProfile(idx);
      });
    });
  }

  function selectProfile(nextIdx) {
    if (!state.profiles.length) return;
    const target = ((nextIdx % state.profiles.length) + state.profiles.length) % state.profiles.length;
    if (target === state.activeIndex && state.orbEngines.get(0)?.vp) return;
    state.activeIndex = target;
    syncOrbSlots();
    renderActiveCard();
    renderQuickPills();
  }

  function stepCarousel(delta) {
    selectProfile(state.activeIndex + delta);
  }

  function setProfiles(rawList) {
    const currentCode = getActiveProfile()?.code;
    const built = (Array.isArray(rawList) ? rawList : [])
      .filter((p) => p && p.code)
      .map(buildVaporProfile);

    state.profiles = built;
    if (!built.length) {
      state.activeIndex = 0;
    } else if (currentCode) {
      const found = built.findIndex((p) => p.code === currentCode);
      state.activeIndex = found >= 0 ? found : Math.min(state.activeIndex, built.length - 1);
    } else {
      state.activeIndex = built.length >= 3 ? Math.floor(built.length / 2) : 0;
    }

    syncOrbSlots();
    renderActiveCard();
    renderQuickPills();
  }

  async function refreshProfilesFromApi() {
    try {
      const res = await fetch('/api/public/profiles', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (data.public_base_url) {
        state.publicBaseUrl = String(data.public_base_url).replace(/\/+$/, '');
      }
      if (Array.isArray(data.profiles)) {
        setProfiles(data.profiles);
      }
    } catch (_) {
      // Keep initial SSR profiles silently
    }
  }

  /* ---------- Responsive Layout Observer (No @media queries) ---------- */
  function updateCarouselLayout() {
    const carousel = document.getElementById('vlCarousel');
    if (!carousel) return;
    const w = window.innerWidth;
    if (w < 680) carousel.setAttribute('data-layout', 'compact');
    else if (w < 960) carousel.setAttribute('data-layout', 'medium');
    else carousel.setAttribute('data-layout', 'wide');
  }

  /* ---------- Login Modal ---------- */
  function openModalById(id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.add('open');
    el.setAttribute('aria-hidden', 'false');
    if (id === 'loginModal') {
      setTimeout(() => document.getElementById('identifier')?.focus(), 80);
    }
  }

  function closeModalById(id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.remove('open');
    el.setAttribute('aria-hidden', 'true');
  }

  /* ---------- Init Orbs & Events ---------- */
  function initOrbEngines() {
    SLOTS.forEach((slot) => {
      const slotEl = document.querySelector(`.vl-orb-slot[data-slot="${slot}"]`);
      const canvas = slotEl?.querySelector('.vl-orb-canvas');
      if (!slotEl || !canvas) return;
      const ctx = canvas.getContext('2d');
      state.orbEngines.set(slot, {
        slot,
        slotEl,
        canvas,
        ctx,
        vp: null,
        particles: [],
      });

      if (slot === 0) {
        const toNormalized = (e) => {
          const rect = canvas.getBoundingClientRect();
          const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
          const ny = ((e.clientY - rect.top) / rect.height) * 2 - 1;
          return { nx, ny };
        };

        canvas.addEventListener('pointerdown', (e) => {
          state.dragging = true;
          const { nx, ny } = toNormalized(e);
          state.dragLast = { nx, ny };
          pushVaporGas(state.orbEngines.get(0), nx, ny, 0, 0, 0.72);
          try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
        });

        canvas.addEventListener('pointermove', (e) => {
          if (!state.dragging) return;
          const { nx, ny } = toNormalized(e);
          const fx = (nx - state.dragLast.nx) * 0.42;
          const fy = (ny - state.dragLast.ny) * 0.42;
          state.dragLast = { nx, ny };
          pushVaporGas(state.orbEngines.get(0), nx, ny, fx, fy, 0.72);
        });

        const endDrag = () => { state.dragging = false; };
        canvas.addEventListener('pointerup', endDrag);
        canvas.addEventListener('pointercancel', endDrag);
        canvas.addEventListener('pointerleave', endDrag);
      } else {
        slotEl.addEventListener('click', () => stepCarousel(slot));
      }
    });
  }

  function bindGlobalEvents() {
    document.getElementById('themeToggleBtn')?.addEventListener('click', () => {
      applyTheme(state.theme === 'dark' ? 'light' : 'dark');
    });

    document.getElementById('openLoginBtn')?.addEventListener('click', () => openModalById('loginModal'));
    document.getElementById('prevBtn')?.addEventListener('click', () => stepCarousel(-1));
    document.getElementById('nextBtn')?.addEventListener('click', () => stepCarousel(1));

    document.querySelectorAll('[data-close-modal]').forEach((btn) => {
      btn.addEventListener('click', () => closeModalById(btn.getAttribute('data-close-modal')));
    });

    document.querySelectorAll('.vl-modal-backdrop').forEach((backdrop) => {
      backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) closeModalById(backdrop.id);
      });
    });

    window.addEventListener('keydown', (e) => {
      const anyModalOpen = Boolean(document.querySelector('.vl-modal-backdrop.open'));
      if (e.key === 'Escape') {
        document.querySelectorAll('.vl-modal-backdrop.open').forEach((m) => closeModalById(m.id));
        return;
      }
      if (anyModalOpen) return;
      if (e.key === 'ArrowLeft') stepCarousel(-1);
      if (e.key === 'ArrowRight') stepCarousel(1);
    });

    window.addEventListener('pointermove', (e) => {
      state.pointer.x = e.clientX;
      state.pointer.y = e.clientY;
    }, { passive: true });

    window.addEventListener('pointerleave', () => {
      state.pointer.x = -9999;
      state.pointer.y = -9999;
    });

    window.addEventListener('resize', () => {
      resizeDotCanvas();
      updateCarouselLayout();
    });

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') refreshProfilesFromApi();
    });

    // Admin Login Form (preserves exact POST /api/admin/auth/login flow)
    const form = document.getElementById('loginForm');
    const errBox = document.getElementById('loginError');
    const btn = document.getElementById('loginBtn');
    if (form && errBox && btn) {
      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        errBox.style.display = 'none';
        btn.disabled = true;
        btn.textContent = 'Verificando...';
        try {
          const res = await fetch('/api/admin/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              identifier: document.getElementById('identifier').value.trim(),
              password: document.getElementById('password').value,
            }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.detail || 'Error al iniciar sesión');
          window.location.href = '/app';
        } catch (err) {
          errBox.textContent = err.message || 'Error al iniciar sesión';
          errBox.style.display = 'block';
          btn.disabled = false;
          btn.textContent = 'Continuar';
        }
      });
    }
  }

  function animate(nowMs) {
    const nowSec = nowMs / 1000;
    drawDots();
    state.orbEngines.forEach((engine, slot) => {
      if (!engine.slotEl.classList.contains('is-hidden')) {
        renderOrbEngine(engine, nowSec, slot === 0);
      }
    });
    requestAnimationFrame(animate);
  }

  // Bootstrap
  applyTheme(state.theme);
  resizeDotCanvas();
  updateCarouselLayout();
  initOrbEngines();
  bindGlobalEvents();
  setProfiles(window.VOZLAB_INITIAL_PROFILES || []);
  refreshProfilesFromApi();
  requestAnimationFrame(animate);
})();
