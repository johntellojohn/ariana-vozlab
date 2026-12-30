/* Ariana VozLab Platform — Console SPA */

let currentDays = 7;
let cachedProfiles = [];
let cachedVoicesCatalog = {};
let cachedKeys = [];

// Live Call Simulator state
let simWs = null;
let simAudioCtx = null;
let simStream = null;
let simProcessor = null;
let simSilentGain = null;
let simNextPlayTime = 0;
let simFramesSent = 0;

// STT Recorder state
let sttRecorder = null;
let sttChunks = [];
let sttRecStream = null;

function esc(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = '/login';
    throw new Error('Sesión expirada');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.message || `Error HTTP ${res.status}`);
  }
  return data;
}

function openModal(html) {
  document.getElementById('modalContent').innerHTML = html;
  document.getElementById('modalBackdrop').classList.add('open');
}

function closeModal() {
  document.getElementById('modalBackdrop').classList.remove('open');
}

document.getElementById('modalBackdrop').addEventListener('click', (e) => {
  if (e.target.id === 'modalBackdrop') closeModal();
});

document.getElementById('logoutBtn').addEventListener('click', async () => {
  await fetch('/api/admin/auth/logout', { method: 'POST' });
  window.location.href = '/login';
});

function switchView(name) {
  document.querySelectorAll('.nav-item[data-view]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.view === name);
  });
  document.querySelectorAll('.view-panel').forEach((panel) => {
    panel.classList.toggle('active', panel.id === `view-${name}`);
  });
  if (name === 'home') loadDashboard();
  if (name === 'profiles') loadProfiles();
  if (name === 'keys') loadKeys();
  if (name === 'billing') loadBilling();
  if (name === 'logs') loadLogs();
  if (name === 'playground') initPlaygroundSelects();
  if (name === 'oauth') loadOAuthSection();
  if (name === 'settings') loadServerConfig();
}

document.querySelectorAll('.nav-item[data-view]').forEach((btn) => {
  btn.addEventListener('click', () => switchView(btn.dataset.view));
});

async function loadOAuthSection() {
  try {
    const [ps, orgs, apps] = await Promise.all([
      api('/admin/api/platform-settings'),
      api('/admin/api/organizations'),
      api('/admin/api/oauth-clients'),
    ]);
    const s = ps.settings || {};
    const cb = document.getElementById('ps_allow_reg');
    const sel = document.getElementById('ps_eva_mode');
    if (cb) cb.checked = Boolean(s.allow_public_registration);
    if (sel) sel.value = s.default_eva_billing_mode || 'postpaid';

    const ob = document.getElementById('oauthOrgsBody');
    const orgItems = orgs.items || [];
    if (ob) {
      ob.innerHTML = orgItems.length ? orgItems.map((o) => `
        <tr>
          <td><strong>${esc(o.name)}</strong><div class="muted" style="font-size:11px;">${esc(o.slug)}</div></td>
          <td><span class="badge">${esc(o.account_type)}</span></td>
          <td class="mono">${esc(o.tenant_domain || '-')}</td>
          <td><span class="badge">${esc(o.billing_mode)}</span></td>
          <td>${o.members_count || 0}</td>
          <td>${o.active_keys_count || 0} / ${o.keys_count || 0}</td>
        </tr>
      `).join('') : '<tr><td colspan="6" class="muted">Sin organizaciones conectadas aún.</td></tr>';
    }

    const ab = document.getElementById('oauthClientsBody');
    const appItems = apps.items || [];
    if (ab) {
      ab.innerHTML = appItems.length ? appItems.map((a) => `
        <tr>
          <td><strong>${esc(a.name)}</strong><div class="muted" style="font-size:11px;">${esc(a.description || '')}</div></td>
          <td class="mono">${esc(a.client_id)}</td>
          <td class="mono" style="font-size:11px; max-width:340px; word-break:break-all;">${esc(a.allowed_redirect_patterns)}</td>
          <td><span class="badge">${a.is_first_party ? 'First-party (EVA)' : 'Externa'}</span></td>
          <td>${a.is_first_party ? '<span class="muted">Protegida</span>' : `<button class="btn btn-sm" onclick="deleteOAuthApp(${a.id})">Eliminar</button>`}</td>
        </tr>
      `).join('') : '<tr><td colspan="5" class="muted">Sin apps OAuth.</td></tr>';
    }
  } catch (err) {
    toast(err.message || 'Error cargando OAuth');
  }
}

async function savePlatformSettings() {
  try {
    await api('/admin/api/platform-settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        allow_public_registration: Boolean(document.getElementById('ps_allow_reg')?.checked),
        default_eva_billing_mode: document.getElementById('ps_eva_mode')?.value || 'postpaid',
      }),
    });
    toast('Políticas OAuth guardadas');
  } catch (err) {
    toast(err.message);
  }
}

function openCreateOAuthAppModal() {
  openModal(`
    <h3 style="margin-top:0;">Nueva Aplicación OAuth 2.0 Externa</h3>
    <div class="field" style="margin-bottom:10px;">
      <label>Nombre de la plataforma</label>
      <input id="oa_name" class="input" placeholder="Ej. Mi ERP / n8n" />
    </div>
    <div class="field" style="margin-bottom:10px;">
      <label>Descripción (opcional)</label>
      <input id="oa_desc" class="input" placeholder="Integración externa" />
    </div>
    <div class="field" style="margin-bottom:14px;">
      <label>Redirect URIs permitidos (separados por coma)</label>
      <input id="oa_redirects" class="input" placeholder="https://app.cliente.com/oauth/callback" />
    </div>
    <div style="display:flex; justify-content:flex-end; gap:8px;">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitCreateOAuthApp()">Crear App OAuth</button>
    </div>
  `);
}

async function submitCreateOAuthApp() {
  try {
    const res = await api('/admin/api/oauth-clients', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: document.getElementById('oa_name').value,
        description: document.getElementById('oa_desc').value,
        allowed_redirect_patterns: document.getElementById('oa_redirects').value,
      }),
    });
    const item = res.item;
    openModal(`
      <h3 style="margin-top:0;">App OAuth creada</h3>
      <p class="muted">Copia el <strong>Client Secret</strong> ahora. No volverá a mostrarse:</p>
      <div class="field" style="margin-bottom:8px;"><label>Client ID</label><input class="input mono" readonly value="${esc(item.client_id)}" /></div>
      <div class="field" style="margin-bottom:14px;"><label>Client Secret</label><input class="input mono" readonly value="${esc(item.client_secret)}" /></div>
      <div style="text-align:right;"><button class="btn btn-primary" onclick="closeModal(); loadOAuthSection();">Listo</button></div>
    `);
  } catch (err) {
    toast(err.message);
  }
}

async function deleteOAuthApp(id) {
  if (!confirm('¿Eliminar esta aplicación OAuth externa?')) return;
  try {
    await api(`/admin/api/oauth-clients/${id}`, { method: 'DELETE' });
    toast('Aplicación eliminada');
    loadOAuthSection();
  } catch (err) {
    toast(err.message);
  }
}

document.querySelectorAll('#rangePills .range-pill').forEach((btn) => {
  btn.addEventListener('click', () => {
    currentDays = Number(btn.dataset.days || 7);
    document.querySelectorAll('#rangePills .range-pill').forEach((b) => b.classList.toggle('active', b === btn));
    loadDashboard();
  });
});

function drawSparkline(svgId, values, color = '#10a37f') {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  const arr = (values && values.length ? values : [0, 0]).map((v) => Number(v || 0));
  const padded = arr.length === 1 ? [0, arr[0]] : arr;
  const max = Math.max(...padded, 0.0001);
  const w = 200;
  const h = 34;
  const step = w / Math.max(1, padded.length - 1);
  const pts = padded.map((v, i) => `${(i * step).toFixed(1)},${(h - (v / max) * (h - 6) - 3).toFixed(1)}`);
  const area = `0,${h} ${pts.join(' ')} ${w},${h}`;
  svg.innerHTML = `
    <polygon points="${area}" fill="${color}" fill-opacity="0.14" />
    <polyline points="${pts.join(' ')}" fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
  `;
}

function tierClass(provider) {
  const p = String(provider || 'default').toLowerCase();
  if (['kokoro', 'piper', 'openai', 'azure', 'elevenlabs', 'cartesia'].includes(p)) return `tier-${p}`;
  return 'tier-default';
}

function tierAbbr(provider) {
  const map = { kokoro: 'KKR', piper: 'PIP', openai: 'OAI', azure: 'AZR', elevenlabs: '11L', cartesia: 'CRT', default: 'DEF' };
  return map[String(provider || '').toLowerCase()] || 'VOZ';
}

/* ==================== HOME / DASHBOARD ==================== */
async function loadDashboard() {
  try {
    const data = await api(`/api/admin/dashboard?days=${currentDays}`);
    const m = data.metrics || {};
    const gpu = data.gpu || {};
    const prov = data.providers || {};
    cachedProfiles = data.profiles || [];

    document.getElementById('kpiTotalMinutes').textContent = `${Number(m.total_minutes || 0).toFixed(2)} min`;
    document.getElementById('kpiCallsSub').textContent = `${m.total_calls || 0} calls · ${m.total_transcriptions || 0} STT`;

    document.getElementById('kpiTotalRequests').textContent = Number(m.total_requests || 0).toLocaleString();
    document.getElementById('kpiLatencySub').textContent = `STT ${m.avg_stt_ms || 0}ms · TTS ${m.avg_tts_ms || 0}ms`;

    document.getElementById('kpiPeriodSpend').textContent = `$${Number(m.period_spend_usd || 0).toFixed(4)}`;
    document.getElementById('kpiAmountDue').textContent = `$${Number(m.postpaid_amount_due_usd || 0).toFixed(4)}`;
    document.getElementById('kpiKeysFoot').textContent = `${m.active_keys || 0} / ${m.total_keys || 0} API keys activas`;
    document.getElementById('kpiCreditBalance').textContent = `$${Number(m.prepaid_credit_balance_usd || 0).toFixed(4)}`;

    const series = m.series || [];
    drawSparkline('sparkMinutes', series.map((s) => s.minutes), '#10a37f');
    drawSparkline('sparkEvents', series.map((s) => s.events), '#7c5cff');
    drawSparkline('sparkSpend', series.map((s) => s.spend_usd), '#06b6d4');

    if (gpu.available && gpu.gpus && gpu.gpus.length) {
      const g = gpu.gpus[0];
      const usedGb = (g.memory_used_mb / 1024).toFixed(1);
      const totalGb = (g.memory_total_mb / 1024).toFixed(1);
      document.getElementById('kpiGpuMem').textContent = `${usedGb} / ${totalGb} GB VRAM`;
      document.getElementById('kpiGpuBar').style.width = `${Math.min(100, g.memory_used_pct || 0)}%`;
      document.getElementById('kpiGpuBadge').textContent = `${g.utilization_pct}% GPU`;
      document.getElementById('kpiGpuBadge').className = 'badge badge-green';
      document.getElementById('kpiGpuFoot').textContent = `${g.name} · ${g.temperature_c}°C`;
    } else {
      document.getElementById('kpiGpuMem').textContent = 'Modo CPU / Sin GPU';
      document.getElementById('kpiGpuBar').style.width = '0%';
      document.getElementById('kpiGpuBadge').textContent = 'CPU';
      document.getElementById('kpiGpuFoot').textContent = 'nvidia-smi no detectado en este host';
    }

    const tiles = [
      { title: 'STT (Transcripción)', ok: prov.stt_configured, val: `${prov.stt_provider || '-'} · ${prov.stt_model || '-'}` },
      { title: 'TTS por defecto', ok: prov.tts_local_ready || prov.azure_configured || prov.openai_configured || prov.elevenlabs_configured, val: `${prov.tts_provider || '-'} · ${prov.tts_default_voice || '-'}` },
      { title: 'Kokoro & Piper Local', ok: true, val: 'Activos ($0 marginal)' },
      { title: 'Azure Neural LATAM', ok: prov.azure_configured, val: prov.azure_configured ? `Región ${prov.azure_region}` : 'Sin API Key' },
      { title: 'OpenAI (LLM + TTS)', ok: prov.openai_configured, val: prov.openai_configured ? 'Configurada' : 'Sin API Key' },
      { title: 'ElevenLabs / Cartesia', ok: prov.elevenlabs_configured || prov.cartesia_configured, val: `${prov.elevenlabs_configured ? '11L OK' : '11L —'} · ${prov.cartesia_configured ? 'Cartesia OK' : 'Cartesia —'}` },
    ];
    document.getElementById('homeProvidersGrid').innerHTML = tiles.map((t) => `
      <div class="provider-tile">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
          <span style="font-size:12px; font-weight:600;">${esc(t.title)}</span>
          <span class="badge ${t.ok ? 'badge-green' : 'badge-amber'}">${t.ok ? 'Listo' : 'Pendiente'}</span>
        </div>
        <div class="mono muted" style="font-size:11.5px;">${esc(t.val)}</div>
      </div>
    `).join('');

    const rail = document.getElementById('homeProfilesRail');
    rail.innerHTML = cachedProfiles.map((p) => `
      <div class="model-rail-item" onclick="quickTestProfile('${esc(p.id)}')">
        <div class="model-badge-icon ${tierClass(p.tts_provider)}">${tierAbbr(p.tts_provider)}</div>
        <div style="min-width:0; flex:1;">
          <div style="font-size:13px; font-weight:600; display:flex; justify-content:space-between; gap:6px;">
            <span class="mono" style="overflow:hidden; text-overflow:ellipsis;">${esc(p.id)}</span>
            <span class="badge badge-green">v${p.current_price_version}</span>
          </div>
          <div class="muted" style="font-size:11.5px; margin-top:2px;">$${Number(p.current_call_price_per_min).toFixed(4)}/min · ${esc(p.default_voice)}</div>
        </div>
      </div>
    `).join('');
  } catch (err) {
    toast(err.message);
  }
}

function quickTestProfile(profileId) {
  switchView('playground');
  switchPgTab('tts');
  setTimeout(() => {
    const sel = document.getElementById('pgTtsProfile');
    if (sel) {
      sel.value = profileId;
      syncTtsVoices('pgTtsProfile', 'pgTtsVoice');
    }
  }, 150);
}

/* ==================== PROFILES & VERSIONED PRICING ==================== */
async function loadProfiles() {
  try {
    const data = await api('/api/admin/profiles');
    cachedProfiles = data.profiles || [];
    cachedVoicesCatalog = data.voices_catalog || {};
    const tbody = document.getElementById('profilesTableBody');
    tbody.innerHTML = cachedProfiles.map((p) => `
      <tr>
        <td>
          <div style="display:flex; align-items:center; gap:10px;">
            <div class="model-badge-icon ${tierClass(p.tts_provider)}">${tierAbbr(p.tts_provider)}</div>
            <div>
              <div class="mono" style="font-weight:700;">${esc(p.id)}</div>
              <div class="muted" style="font-size:11.5px;">${esc(p.display_name)}</div>
            </div>
          </div>
        </td>
        <td>
          <span class="badge badge-violet">${esc(p.tier_label || p.tts_provider)}</span>
          <div class="muted" style="font-size:11.5px; margin-top:4px; max-width:290px;">${esc(p.description)}</div>
        </td>
        <td>
          <div class="mono">${esc(p.tts_provider)}</div>
          <div class="muted mono" style="font-size:11px;">${esc(p.default_voice)}</div>
        </td>
        <td class="mono">$${Number(p.current_call_price_per_min).toFixed(4)}</td>
        <td class="mono">$${Number(p.current_stt_price_per_min).toFixed(4)}</td>
        <td class="mono">
          $${Number(p.current_tts_price_per_1k_chars).toFixed(4)}
          <div><span class="badge" style="margin-top:4px;">Tarifa v${p.current_price_version}</span></div>
        </td>
        <td><span class="badge ${p.is_active ? 'badge-green' : 'badge-rose'}">${p.is_active ? 'Activo' : 'Inactivo'}</span></td>
        <td>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button class="btn btn-accent btn-sm" onclick="openPriceModal('${esc(p.id)}')">Precio</button>
            <button class="btn btn-sm" onclick="openPriceHistoryModal('${esc(p.id)}')">Historial</button>
            <button class="btn btn-sm" onclick="openEditProfileModal('${esc(p.id)}')">Editar</button>
            <button class="btn btn-sm" onclick="quickTestProfile('${esc(p.id)}')">▶</button>
          </div>
        </td>
      </tr>
    `).join('');
  } catch (err) {
    toast(err.message);
  }
}

function openPriceModal(profileId) {
  const p = cachedProfiles.find((x) => x.id === profileId);
  if (!p) return;
  openModal(`
    <div class="modal-header">
      <h3>Nueva Tarifa Inmutable — <span class="mono">${esc(p.id)}</span></h3>
      <button class="btn btn-sm" onclick="closeModal()">✕</button>
    </div>
    <p class="muted" style="font-size:12.5px; margin-top:0;">Se creará la versión <strong>v${Number(p.current_price_version) + 1}</strong>. Todos los consumos históricos conservarán la tarifa anterior.</p>
    <div class="form-grid">
      <div class="field">
        <label>Llamada Realtime (USD / minuto)</label>
        <input id="mp_call" type="number" step="0.0001" min="0" class="input" value="${Number(p.current_call_price_per_min).toFixed(4)}" />
      </div>
      <div class="field">
        <label>Transcripción STT (USD / minuto)</label>
        <input id="mp_stt" type="number" step="0.0001" min="0" class="input" value="${Number(p.current_stt_price_per_min).toFixed(4)}" />
      </div>
      <div class="field full">
        <label>Síntesis TTS (USD / 1,000 caracteres)</label>
        <input id="mp_tts" type="number" step="0.0001" min="0" class="input" value="${Number(p.current_tts_price_per_1k_chars).toFixed(4)}" />
      </div>
      <div class="field full">
        <label>Motivo / Nota de versión</label>
        <input id="mp_notes" class="input" placeholder="Ej. Ajuste comercial Q1" />
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-accent" onclick="saveProfilePrice('${esc(p.id)}')">Guardar Tarifa v${Number(p.current_price_version) + 1}</button>
    </div>
  `);
}

async function saveProfilePrice(profileId) {
  try {
    await api(`/api/admin/profiles/${encodeURIComponent(profileId)}/price`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        call_price_per_min: Number(document.getElementById('mp_call').value || 0),
        stt_price_per_min: Number(document.getElementById('mp_stt').value || 0),
        tts_price_per_1k_chars: Number(document.getElementById('mp_tts').value || 0),
        notes: document.getElementById('mp_notes').value.trim(),
      }),
    });
    closeModal();
    toast('Nueva versión de tarifa publicada.');
    loadProfiles();
  } catch (err) {
    toast(err.message);
  }
}

async function openPriceHistoryModal(profileId) {
  try {
    const data = await api(`/api/admin/profiles/${encodeURIComponent(profileId)}/price-history`);
    const rows = (data.history || []).map((h) => `
      <tr>
        <td><span class="badge badge-violet">v${h.version}</span></td>
        <td class="mono">$${Number(h.call_price_per_min).toFixed(4)}</td>
        <td class="mono">$${Number(h.stt_price_per_min).toFixed(4)}</td>
        <td class="mono">$${Number(h.tts_price_per_1k_chars).toFixed(4)}</td>
        <td style="font-size:12px;">${esc(h.notes)}</td>
        <td class="mono muted">${esc(String(h.effective_from || '').replace('T', ' ').slice(0, 16))}</td>
      </tr>
    `).join('');
    openModal(`
      <div class="modal-header">
        <h3>Historial de Tarifas — <span class="mono">${esc(profileId)}</span></h3>
        <button class="btn btn-sm" onclick="closeModal()">✕</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Ver</th><th>Call/min</th><th>STT/min</th><th>TTS/1k</th><th>Nota</th><th>Vigente desde</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="6" class="muted">Sin registros</td></tr>'}</tbody>
        </table>
      </div>
      <div class="modal-footer"><button class="btn" onclick="closeModal()">Cerrar</button></div>
    `);
  } catch (err) {
    toast(err.message);
  }
}

function openEditProfileModal(profileId) {
  const p = cachedProfiles.find((x) => x.id === profileId);
  if (!p) return;
  openModal(`
    <div class="modal-header">
      <h3>Editar Perfil — <span class="mono">${esc(p.id)}</span></h3>
      <button class="btn btn-sm" onclick="closeModal()">✕</button>
    </div>
    <div class="form-grid">
      <div class="field">
        <label>Nombre visible</label>
        <input id="ep_name" class="input" value="${esc(p.display_name)}" />
      </div>
      <div class="field">
        <label>Etiqueta de Nivel</label>
        <input id="ep_tier" class="input" value="${esc(p.tier_label)}" />
      </div>
      <div class="field">
        <label>Voz por defecto</label>
        <input id="ep_voice" class="input" value="${esc(p.default_voice)}" />
      </div>
      <div class="field">
        <label>Estado</label>
        <select id="ep_active" class="select">
          <option value="true" ${p.is_active ? 'selected' : ''}>Activo</option>
          <option value="false" ${!p.is_active ? 'selected' : ''}>Inactivo</option>
        </select>
      </div>
      <div class="field full">
        <label>Descripción</label>
        <textarea id="ep_desc" class="textarea">${esc(p.description)}</textarea>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="saveProfileMeta('${esc(p.id)}')">Guardar cambios</button>
    </div>
  `);
}

async function saveProfileMeta(profileId) {
  try {
    await api(`/api/admin/profiles/${encodeURIComponent(profileId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        display_name: document.getElementById('ep_name').value.trim(),
        tier_label: document.getElementById('ep_tier').value.trim(),
        default_voice: document.getElementById('ep_voice').value.trim(),
        is_active: document.getElementById('ep_active').value === 'true',
        description: document.getElementById('ep_desc').value.trim(),
      }),
    });
    closeModal();
    toast('Perfil actualizado.');
    loadProfiles();
  } catch (err) {
    toast(err.message);
  }
}

/* ==================== API KEYS ==================== */
async function loadKeys() {
  try {
    if (!cachedProfiles.length) {
      const pData = await api('/api/admin/profiles');
      cachedProfiles = pData.profiles || [];
      cachedVoicesCatalog = pData.voices_catalog || {};
    }
    const data = await api('/api/admin/keys');
    cachedKeys = data.keys || [];
    syncKeyDropdowns();

    const tbody = document.getElementById('keysTableBody');
    if (!cachedKeys.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="muted" style="text-align:center; padding:26px;">No hay API Keys todavía. Crea tu primera clave <code>vl_live_...</code> para conectar EVA.</td></tr>';
      return;
    }

    tbody.innerHTML = cachedKeys.map((k) => {
      const statusCls = k.status === 'active' ? 'badge-green' : (k.status === 'paused' ? 'badge-amber' : 'badge-rose');
      const caps = [
        k.allow_realtime ? 'Calls' : null,
        k.allow_stt ? 'STT' : null,
        k.allow_tts ? 'TTS' : null,
      ].filter(Boolean).join(' · ');
      const profLabel = (k.allowed_profiles || []).includes('*') ? 'Todos los perfiles' : `${k.allowed_profiles.length} perfil(es)`;
      const moneyCell = k.billing_mode === 'prepaid'
        ? `<span class="mono" style="color:#67e8f9;">Saldo: $${Number(k.credit_balance_usd || 0).toFixed(4)}</span>`
        : `<span class="mono" style="color:#fbbf24;">Deuda: $${Number(k.amount_due_usd || 0).toFixed(4)}</span>`;
      const limits = [];
      if (k.spending_limit_usd != null) limits.push(`Max $${Number(k.spending_limit_usd).toFixed(2)}`);
      if (k.minutes_limit != null) limits.push(`Max ${Number(k.minutes_limit).toFixed(0)}m`);

      return `
        <tr>
          <td>
            <div style="font-weight:700;">${esc(k.name)}</div>
            <div class="muted" style="font-size:11.5px;">${esc(k.description || '—')}</div>
          </td>
          <td class="mono">${esc(k.key_prefix)}</td>
          <td>
            <span class="badge badge-violet">${esc(k.billing_mode)}</span>
            ${limits.length ? `<div class="muted mono" style="font-size:11px; margin-top:3px;">${esc(limits.join(' · '))}</div>` : ''}
          </td>
          <td>
            <div style="font-size:12px;">${esc(caps || 'Ninguno')}</div>
            <div class="muted" style="font-size:11.5px;">${esc(profLabel)}</div>
          </td>
          <td class="mono">
            <div>${Number(k.total_minutes || 0).toFixed(2)} min · ${k.total_calls || 0} calls</div>
            <div class="muted" style="font-size:11px;">$${Number(k.total_cost_usd || 0).toFixed(4)} · ${k.total_requests || 0} reqs</div>
          </td>
          <td>${moneyCell}</td>
          <td><span class="badge ${statusCls}">${esc(k.status)}</span></td>
          <td>
            <div style="display:flex; gap:5px; flex-wrap:wrap;">
              ${k.status === 'active'
                ? `<button class="btn btn-sm" onclick="setKeyStatus(${k.id},'paused')">Pausar</button>`
                : (k.status === 'paused' ? `<button class="btn btn-accent btn-sm" onclick="setKeyStatus(${k.id},'active')">Activar</button>` : '')}
              <button class="btn btn-sm" onclick="openEditKeyModal(${k.id})">Editar</button>
              <button class="btn btn-sm" onclick="openLedgerModal(${k.id})">$</button>
              ${k.status !== 'revoked' ? `<button class="btn btn-danger btn-sm" onclick="setKeyStatus(${k.id},'revoked')">Revocar</button>` : ''}
            </div>
          </td>
        </tr>
      `;
    }).join('');
  } catch (err) {
    toast(err.message);
  }
}

function syncKeyDropdowns() {
  const opts = '<option value="">Todos los clientes</option>' + cachedKeys.map((k) => `<option value="${k.id}">${esc(k.name)} (${esc(k.key_prefix)})</option>`).join('');
  const logSel = document.getElementById('logKeyFilter');
  if (logSel) {
    const prev = logSel.value;
    logSel.innerHTML = opts;
    logSel.value = prev;
  }
  syncBillingKeyComboLabel();
}

async function openCreateKeyModal() {
  if (!cachedProfiles.length) {
    const pData = await api('/api/admin/profiles');
    cachedProfiles = pData.profiles || [];
  }
  const profChecks = cachedProfiles.map((p) => `
    <label class="check-chip"><input type="checkbox" class="ck-profile" value="${esc(p.id)}" /><span>${esc(p.id)}</span></label>
  `).join('');

  openModal(`
    <div class="modal-header">
      <h3>Crear nueva API Key (<span class="mono">vl_live_...</span>)</h3>
      <button class="btn btn-sm" onclick="closeModal()">✕</button>
    </div>
    <div class="form-grid">
      <div class="field">
        <label>Nombre del cliente / entorno *</label>
        <input id="ck_name" class="input" placeholder="Ej. EVA Producción — Clínica Sancho" />
      </div>
      <div class="field">
        <label>Modo de cobro</label>
        <select id="ck_mode" class="select">
          <option value="postpaid">Post-pago (Factura al cierre)</option>
          <option value="prepaid">Pre-pago (Descuenta saldo de créditos)</option>
          <option value="demo">Demo / Prueba (Con tope de minutos/USD)</option>
        </select>
      </div>
      <div class="field full">
        <label>Descripción / Nota</label>
        <input id="ck_desc" class="input" placeholder="Ej. Token principal para WhatsApp Calls + Notas de Voz" />
      </div>
      <div class="field">
        <label>Crédito inicial USD (Pre-pago)</label>
        <input id="ck_credit" type="number" step="0.5" min="0" value="0" class="input" />
      </div>
      <div class="field">
        <label>Tope máximo USD (opcional)</label>
        <input id="ck_spend_lim" type="number" step="0.5" min="0" class="input" placeholder="Sin límite" />
      </div>
      <div class="field">
        <label>Tope máximo de minutos (opcional)</label>
        <input id="ck_min_lim" type="number" step="5" min="0" class="input" placeholder="Sin límite (ej. 60)" />
      </div>
      <div class="field">
        <label>Servicios habilitados</label>
        <div class="check-grid">
          <label class="check-chip"><input id="ck_rt" type="checkbox" checked /><span>Llamadas</span></label>
          <label class="check-chip"><input id="ck_stt" type="checkbox" checked /><span>STT Audios</span></label>
          <label class="check-chip"><input id="ck_tts" type="checkbox" checked /><span>TTS Voces</span></label>
        </div>
      </div>
      <div class="field full">
        <label>Perfiles de voz permitidos</label>
        <div class="check-grid">
          <label class="check-chip"><input id="ck_all_prof" type="checkbox" checked onchange="toggleAllProfiles(this.checked)" /><span><strong>Todos (*)</strong></span></label>
          ${profChecks}
        </div>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-accent" onclick="submitCreateKey()">Generar API Key</button>
    </div>
  `);
}

function toggleAllProfiles(checked) {
  document.querySelectorAll('.ck-profile').forEach((el) => {
    el.disabled = checked;
    if (checked) el.checked = false;
  });
}

async function submitCreateKey() {
  const name = document.getElementById('ck_name').value.trim();
  if (!name) { toast('Escribe un nombre para la API Key.'); return; }
  const allProf = document.getElementById('ck_all_prof').checked;
  const selected = Array.from(document.querySelectorAll('.ck-profile:checked')).map((el) => el.value);
  const allowed_profiles = allProf || !selected.length ? ['*'] : selected;
  const spendRaw = document.getElementById('ck_spend_lim').value.trim();
  const minRaw = document.getElementById('ck_min_lim').value.trim();

  try {
    const res = await api('/api/admin/keys', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name,
        description: document.getElementById('ck_desc').value.trim(),
        billing_mode: document.getElementById('ck_mode').value,
        allowed_profiles,
        allow_realtime: document.getElementById('ck_rt').checked,
        allow_stt: document.getElementById('ck_stt').checked,
        allow_tts: document.getElementById('ck_tts').checked,
        credit_balance_usd: Number(document.getElementById('ck_credit').value || 0),
        spending_limit_usd: spendRaw === '' ? null : Number(spendRaw),
        minutes_limit: minRaw === '' ? null : Number(minRaw),
      }),
    });
    closeModal();
    switchView('keys');
    const key = res.key;
    const banner = document.getElementById('newKeyBanner');
    banner.classList.remove('hidden');
    banner.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;">
        <div>
          <div style="font-weight:700; color:#34d399;">API Key creada para ${esc(key.name)} — Cópiala ahora (solo se muestra una vez)</div>
          <div class="mono" style="margin-top:6px; font-size:13.5px; color:#fff; word-break:break-all;">${esc(key.plaintext_key)}</div>
        </div>
        <div style="display:flex; gap:8px;">
          <button class="btn btn-primary btn-sm" onclick="copyText('${esc(key.plaintext_key)}')">📋 Copiar Key</button>
          <button class="btn btn-sm" onclick="document.getElementById('newKeyBanner').classList.add('hidden')">Ocultar</button>
        </div>
      </div>
    `;
    toast('API Key generada.');
    loadKeys();
  } catch (err) {
    toast(err.message);
  }
}

function copyText(txt) {
  navigator.clipboard.writeText(txt).then(() => toast('Copiado al portapapeles.'));
}

async function setKeyStatus(keyId, newStatus) {
  if (newStatus === 'revoked' && !confirm('¿Revocar permanentemente esta API Key? Dejará de autenticar inmediatamente.')) return;
  try {
    await api(`/api/admin/keys/${keyId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: newStatus }),
    });
    toast(`API Key marcada como '${newStatus}'.`);
    loadKeys();
  } catch (err) {
    toast(err.message);
  }
}

function openEditKeyModal(keyId) {
  const k = cachedKeys.find((x) => x.id === keyId);
  if (!k) return;
  const isAll = (k.allowed_profiles || []).includes('*');
  const profChecks = cachedProfiles.map((p) => {
    const chk = !isAll && (k.allowed_profiles || []).includes(p.id) ? 'checked' : '';
    return `<label class="check-chip"><input type="checkbox" class="ek-profile" value="${esc(p.id)}" ${chk} ${isAll ? 'disabled' : ''} /><span>${esc(p.id)}</span></label>`;
  }).join('');

  openModal(`
    <div class="modal-header">
      <h3>Editar API Key — ${esc(k.name)}</h3>
      <button class="btn btn-sm" onclick="closeModal()">✕</button>
    </div>
    <div class="form-grid">
      <div class="field">
        <label>Nombre</label>
        <input id="ek_name" class="input" value="${esc(k.name)}" />
      </div>
      <div class="field">
        <label>Modo cobro</label>
        <select id="ek_mode" class="select">
          <option value="postpaid" ${k.billing_mode === 'postpaid' ? 'selected' : ''}>Post-pago</option>
          <option value="prepaid" ${k.billing_mode === 'prepaid' ? 'selected' : ''}>Pre-pago</option>
          <option value="demo" ${k.billing_mode === 'demo' ? 'selected' : ''}>Demo</option>
        </select>
      </div>
      <div class="field full">
        <label>Descripción</label>
        <input id="ek_desc" class="input" value="${esc(k.description)}" />
      </div>
      <div class="field">
        <label>Tope USD (vacío = sin límite)</label>
        <input id="ek_spend" type="number" step="0.5" min="0" class="input" value="${k.spending_limit_usd ?? ''}" />
      </div>
      <div class="field">
        <label>Tope minutos (vacío = sin límite)</label>
        <input id="ek_min" type="number" step="5" min="0" class="input" value="${k.minutes_limit ?? ''}" />
      </div>
      <div class="field full">
        <label>Servicios habilitados</label>
        <div class="check-grid">
          <label class="check-chip"><input id="ek_rt" type="checkbox" ${k.allow_realtime ? 'checked' : ''} /><span>Llamadas Realtime</span></label>
          <label class="check-chip"><input id="ek_stt" type="checkbox" ${k.allow_stt ? 'checked' : ''} /><span>STT Audios</span></label>
          <label class="check-chip"><input id="ek_tts" type="checkbox" ${k.allow_tts ? 'checked' : ''} /><span>TTS Voces</span></label>
        </div>
      </div>
      <div class="field full">
        <label>Perfiles permitidos</label>
        <div class="check-grid">
          <label class="check-chip"><input id="ek_all" type="checkbox" ${isAll ? 'checked' : ''} onchange="document.querySelectorAll('.ek-profile').forEach(e=>{e.disabled=this.checked; if(this.checked) e.checked=false;})" /><span><strong>Todos (*)</strong></span></label>
          ${profChecks}
        </div>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitEditKey(${k.id})">Guardar cambios</button>
    </div>
  `);
}

async function submitEditKey(keyId) {
  const allP = document.getElementById('ek_all').checked;
  const sel = Array.from(document.querySelectorAll('.ek-profile:checked')).map((el) => el.value);
  const spendRaw = document.getElementById('ek_spend').value.trim();
  const minRaw = document.getElementById('ek_min').value.trim();
  try {
    await api(`/api/admin/keys/${keyId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: document.getElementById('ek_name').value.trim(),
        description: document.getElementById('ek_desc').value.trim(),
        billing_mode: document.getElementById('ek_mode').value,
        allowed_profiles: allP || !sel.length ? ['*'] : sel,
        allow_realtime: document.getElementById('ek_rt').checked,
        allow_stt: document.getElementById('ek_stt').checked,
        allow_tts: document.getElementById('ek_tts').checked,
        spending_limit_usd: spendRaw === '' ? null : Number(spendRaw),
        minutes_limit: minRaw === '' ? null : Number(minRaw),
      }),
    });
    closeModal();
    toast('API Key actualizada.');
    loadKeys();
  } catch (err) {
    toast(err.message);
  }
}

/* ==================== BILLING & LEDGER ==================== */
let billComboInitialized = false;

function getBillingFilterParams() {
  return {
    api_key_id: (document.getElementById('billKeySelect')?.value || '').trim(),
    agent_id: (document.getElementById('billAgentFilter')?.value || '').trim(),
    profile_id: (document.getElementById('billProfileFilter')?.value || '').trim(),
    event_type: (document.getElementById('billEventFilter')?.value || '').trim(),
    status: (document.getElementById('billStatusFilter')?.value || '').trim(),
    date_from: (document.getElementById('billDateFrom')?.value || '').trim(),
    date_to: (document.getElementById('billDateTo')?.value || '').trim(),
  };
}

function buildBillingQueryString() {
  const params = getBillingFilterParams();
  const usp = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v) usp.set(k, v);
  });
  const str = usp.toString();
  return str ? `?${str}` : '';
}

function syncBillingKeyComboLabel() {
  const hidden = document.getElementById('billKeySelect');
  const input = document.getElementById('billKeySearch');
  const clearBtn = document.getElementById('billKeyClearBtn');
  if (!hidden || !input) return;
  const selId = hidden.value;
  if (!selId) {
    if (document.activeElement !== input) input.value = '';
    clearBtn?.classList.add('hidden');
    return;
  }
  const found = cachedKeys.find((k) => String(k.id) === String(selId));
  input.value = found ? `${found.name} (${found.key_prefix})` : `#${selId}`;
  clearBtn?.classList.remove('hidden');
}

function renderBillingKeyDropdown(query = '') {
  const dd = document.getElementById('billKeyDropdown');
  const hidden = document.getElementById('billKeySelect');
  if (!dd || !hidden) return;
  const q = String(query || '').trim().toLowerCase();
  const selectedId = String(hidden.value || '');

  const matches = cachedKeys.filter((k) => {
    if (!q) return true;
    const hay = `${k.name || ''} ${k.key_prefix || ''} ${k.billing_mode || ''}`.toLowerCase();
    return hay.includes(q);
  });

  let html = '';
  if (!q || 'todos los clientes'.includes(q)) {
    html += `
      <button type="button" class="combo-option${selectedId === '' ? ' active' : ''}" data-key-id="">
        <span class="combo-opt-name">Todos los clientes</span>
        <span class="combo-opt-meta">Sin filtro de cliente</span>
      </button>
    `;
  }

  if (matches.length) {
    html += matches.map((k) => `
      <button type="button" class="combo-option${selectedId === String(k.id) ? ' active' : ''}" data-key-id="${k.id}">
        <span class="combo-opt-name">${esc(k.name)}</span>
        <span class="combo-opt-meta">${esc(k.key_prefix)} · ${esc(k.billing_mode || 'postpaid')}</span>
      </button>
    `).join('');
  } else if (!html) {
    html = '<div class="combo-empty">Sin clientes que coincidan.</div>';
  }

  dd.innerHTML = html;
  dd.querySelectorAll('.combo-option').forEach((opt) => {
    opt.addEventListener('mousedown', (e) => {
      e.preventDefault();
      const id = opt.getAttribute('data-key-id') || '';
      hidden.value = id;
      dd.classList.add('hidden');
      syncBillingKeyComboLabel();
      loadBilling();
    });
  });
}

function initBillingControls() {
  if (billComboInitialized) return;
  const input = document.getElementById('billKeySearch');
  const dd = document.getElementById('billKeyDropdown');
  const hidden = document.getElementById('billKeySelect');
  const clearBtn = document.getElementById('billKeyClearBtn');
  const wrap = document.getElementById('billKeyCombo');
  if (!input || !dd || !hidden) return;
  billComboInitialized = true;

  input.addEventListener('focus', () => {
    renderBillingKeyDropdown(hidden.value ? '' : input.value);
    dd.classList.remove('hidden');
  });

  input.addEventListener('input', () => {
    if (!input.value.trim()) {
      hidden.value = '';
      clearBtn?.classList.add('hidden');
    }
    renderBillingKeyDropdown(input.value);
    dd.classList.remove('hidden');
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      dd.classList.add('hidden');
      syncBillingKeyComboLabel();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const first = dd.querySelector('.combo-option');
      if (first && !dd.classList.contains('hidden')) {
        hidden.value = first.getAttribute('data-key-id') || '';
        dd.classList.add('hidden');
        syncBillingKeyComboLabel();
        loadBilling();
      }
    }
  });

  clearBtn?.addEventListener('click', () => {
    hidden.value = '';
    input.value = '';
    clearBtn.classList.add('hidden');
    dd.classList.add('hidden');
    loadBilling();
  });

  document.addEventListener('click', (e) => {
    if (wrap && !wrap.contains(e.target)) {
      dd.classList.add('hidden');
      syncBillingKeyComboLabel();
    }
  });

  document.querySelectorAll('#billDatePresets .range-pill').forEach((pill) => {
    pill.addEventListener('click', () => applyBillingDatePreset(pill.dataset.preset));
  });
}

function isoDateLocal(dateObj) {
  const y = dateObj.getFullYear();
  const m = String(dateObj.getMonth() + 1).padStart(2, '0');
  const d = String(dateObj.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function applyBillingDatePreset(preset) {
  const fromEl = document.getElementById('billDateFrom');
  const toEl = document.getElementById('billDateTo');
  if (!fromEl || !toEl) return;

  const now = new Date();
  const today = isoDateLocal(now);

  if (preset === 'today') {
    fromEl.value = today;
    toEl.value = today;
  } else if (preset === '7d') {
    const start = new Date(now);
    start.setDate(start.getDate() - 6);
    fromEl.value = isoDateLocal(start);
    toEl.value = today;
  } else if (preset === '30d') {
    const start = new Date(now);
    start.setDate(start.getDate() - 29);
    fromEl.value = isoDateLocal(start);
    toEl.value = today;
  } else if (preset === 'month') {
    const start = new Date(now.getFullYear(), now.getMonth(), 1);
    fromEl.value = isoDateLocal(start);
    toEl.value = today;
  } else {
    fromEl.value = '';
    toEl.value = '';
  }

  document.querySelectorAll('#billDatePresets .range-pill').forEach((p) => {
    p.classList.toggle('active', p.dataset.preset === preset);
  });
  loadBilling();
}

function onBillingDateInput() {
  const fromVal = document.getElementById('billDateFrom')?.value || '';
  const toVal = document.getElementById('billDateTo')?.value || '';
  document.querySelectorAll('#billDatePresets .range-pill').forEach((p) => {
    p.classList.toggle('active', !fromVal && !toVal && p.dataset.preset === 'all');
  });
  loadBilling();
}

function syncBillingSelectOptions(selectId, values, defaultLabel) {
  const sel = document.getElementById(selectId);
  if (!sel) return;
  const prev = sel.value;
  const list = Array.isArray(values) ? [...values] : [];
  if (prev && !list.includes(prev)) list.unshift(prev);
  sel.innerHTML = `<option value="">${esc(defaultLabel)}</option>` + list.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
  sel.value = prev;
}

function removeBillingFilter(key) {
  if (key === 'api_key_id') {
    const h = document.getElementById('billKeySelect');
    const i = document.getElementById('billKeySearch');
    if (h) h.value = '';
    if (i) i.value = '';
    syncBillingKeyComboLabel();
  } else if (key === 'agent_id') {
    document.getElementById('billAgentFilter').value = '';
  } else if (key === 'profile_id') {
    document.getElementById('billProfileFilter').value = '';
  } else if (key === 'event_type') {
    document.getElementById('billEventFilter').value = '';
  } else if (key === 'status') {
    document.getElementById('billStatusFilter').value = '';
  } else if (key === 'date_from') {
    document.getElementById('billDateFrom').value = '';
  } else if (key === 'date_to') {
    document.getElementById('billDateTo').value = '';
  }
  const f = getBillingFilterParams();
  if (!f.date_from && !f.date_to) {
    document.querySelectorAll('#billDatePresets .range-pill').forEach((p) => {
      p.classList.toggle('active', p.dataset.preset === 'all');
    });
  }
  loadBilling();
}

function clearAllBillingFilters() {
  const h = document.getElementById('billKeySelect');
  const i = document.getElementById('billKeySearch');
  if (h) h.value = '';
  if (i) i.value = '';
  syncBillingKeyComboLabel();
  document.getElementById('billAgentFilter').value = '';
  document.getElementById('billProfileFilter').value = '';
  document.getElementById('billEventFilter').value = '';
  document.getElementById('billStatusFilter').value = '';
  document.getElementById('billDateFrom').value = '';
  document.getElementById('billDateTo').value = '';
  document.querySelectorAll('#billDatePresets .range-pill').forEach((p) => {
    p.classList.toggle('active', p.dataset.preset === 'all');
  });
  loadBilling();
}

function renderBillingFilterChips() {
  const bar = document.getElementById('billActiveChips');
  if (!bar) return;
  const f = getBillingFilterParams();
  const chips = [];

  if (f.api_key_id) {
    const found = cachedKeys.find((k) => String(k.id) === String(f.api_key_id));
    chips.push({ key: 'api_key_id', label: 'Cliente', value: found ? found.name : `#${f.api_key_id}` });
  }
  if (f.agent_id) chips.push({ key: 'agent_id', label: 'Agente IA', value: f.agent_id });
  if (f.profile_id) chips.push({ key: 'profile_id', label: 'Perfil', value: f.profile_id });
  if (f.event_type) chips.push({ key: 'event_type', label: 'Servicio', value: f.event_type });
  if (f.status) chips.push({ key: 'status', label: 'Estado', value: f.status });
  if (f.date_from) chips.push({ key: 'date_from', label: 'Desde', value: f.date_from });
  if (f.date_to) chips.push({ key: 'date_to', label: 'Hasta', value: f.date_to });

  if (!chips.length) {
    bar.innerHTML = '';
    bar.classList.add('hidden');
    return;
  }

  bar.classList.remove('hidden');
  bar.innerHTML = chips.map((c) => `
    <span class="filter-chip">
      <span>${esc(c.label)}: <strong>${esc(c.value)}</strong></span>
      <button type="button" class="filter-chip-x" onclick="removeBillingFilter('${c.key}')" title="Quitar filtro" aria-label="Quitar ${esc(c.label)}">×</button>
    </span>
  `).join('') + (chips.length >= 2
    ? '<button type="button" class="filter-chip-clear" onclick="clearAllBillingFilters()">Limpiar todo</button>'
    : '');
}

async function loadBilling() {
  try {
    initBillingControls();
    if (!cachedKeys.length) await loadKeys();
    const qs = buildBillingQueryString();
    renderBillingFilterChips();
    const data = await api(`/api/admin/billing/statement${qs}`);
    const st = data.statement || {};
    const keys = st.keys || [];
    const opts = st.filter_options || {};

    syncBillingSelectOptions('billAgentFilter', opts.agents || [], 'Todos los agentes');
    syncBillingSelectOptions('billProfileFilter', opts.profiles || [], 'Todos los perfiles');
    syncBillingSelectOptions('billEventFilter', opts.event_types || [], 'Todos los servicios');
    syncBillingKeyComboLabel();

    const ft = st.filtered_totals || {};
    const useFiltered = Boolean(st.has_usage_filters);

    const totalMinutes = useFiltered
      ? Number(ft.minutes || 0)
      : keys.reduce((a, k) => a + Number(k.total_minutes || 0), 0);
    const totalConsumed = useFiltered
      ? Number(ft.cost_usd || 0)
      : keys.reduce((a, k) => a + Number(k.total_cost_usd || 0), 0);
    const totalPaid = keys.reduce((a, k) => a + Number(k.paid_usd || 0), 0);
    const totalDue = keys.reduce((a, k) => a + Number(k.amount_due_usd || 0), 0);
    const totalCredit = keys.reduce((a, k) => a + (k.billing_mode === 'prepaid' ? Number(k.credit_balance_usd || 0) : 0), 0);

    document.getElementById('billMinutes').textContent = `${totalMinutes.toFixed(2)} min`;
    document.getElementById('billConsumed').textContent = `$${totalConsumed.toFixed(4)}`;
    document.getElementById('billPaid').textContent = `$${totalPaid.toFixed(4)}`;
    document.getElementById('billDueOrCredit').textContent = `$${totalDue.toFixed(4)} / $${totalCredit.toFixed(2)}`;

    const pBody = document.getElementById('billProfileBody');
    const byProf = st.by_profile || [];
    pBody.innerHTML = byProf.length ? byProf.map((r) => `
      <tr>
        <td class="mono">${esc(r.profile_id || '—')}</td>
        <td><span class="badge badge-cyan">${esc(r.event_type)}</span></td>
        <td class="mono">${r.events || 0}</td>
        <td class="mono">${Number(r.minutes || 0).toFixed(2)} min</td>
        <td class="mono">${Number(r.tts_chars || 0).toLocaleString()}</td>
        <td class="mono" style="color:#34d399;">$${Number(r.cost_usd || 0).toFixed(6)}</td>
      </tr>
    `).join('') : '<tr><td colspan="6" class="muted" style="text-align:center;">Sin consumo para los filtros seleccionados.</td></tr>';

    const lBody = document.getElementById('billLedgerBody');
    const ledger = st.ledger || [];
    lBody.innerHTML = ledger.length ? ledger.map((l) => `
      <tr>
        <td class="mono muted">${esc(String(l.created_at || '').replace('T', ' ').slice(0, 19))}</td>
        <td>${esc(l.api_key_name || `#${l.api_key_id}`)}</td>
        <td><span class="badge badge-violet">${esc(l.entry_type)}</span></td>
        <td class="mono">$${Number(l.amount_usd || 0).toFixed(4)}</td>
        <td>${esc(l.notes || '—')}</td>
        <td class="muted">${esc(l.created_by || 'admin')}</td>
      </tr>
    `).join('') : '<tr><td colspan="6" class="muted" style="text-align:center;">Sin movimientos financieros registrados.</td></tr>';
  } catch (err) {
    toast(err.message);
  }
}

function openLedgerModal(preselectedKeyId = null) {
  if (!cachedKeys.length) {
    toast('Primero crea una API Key.');
    return;
  }
  const opts = cachedKeys.map((k) => `<option value="${k.id}" ${Number(preselectedKeyId) === k.id ? 'selected' : ''}>${esc(k.name)} (${esc(k.billing_mode)})</option>`).join('');
  openModal(`
    <div class="modal-header">
      <h3>Registrar Pago / Recarga de Créditos</h3>
      <button class="btn btn-sm" onclick="closeModal()">✕</button>
    </div>
    <div class="form-grid">
      <div class="field full">
        <label>Cliente / API Key</label>
        <select id="lg_key" class="select">${opts}</select>
      </div>
      <div class="field">
        <label>Tipo de movimiento</label>
        <select id="lg_type" class="select">
          <option value="credit_topup">Recarga de créditos (Pre-pago)</option>
          <option value="payment">Pago de factura (Post-pago)</option>
          <option value="adjustment">Ajuste manual (+/-)</option>
        </select>
      </div>
      <div class="field">
        <label>Monto USD</label>
        <input id="lg_amount" type="number" step="0.5" value="20" class="input" />
      </div>
      <div class="field full">
        <label>Referencia / Nota</label>
        <input id="lg_notes" class="input" placeholder="Ej. Transferencia Banco Pichincha #1234" />
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-accent" onclick="submitLedger()">Registrar movimiento</button>
    </div>
  `);
}

async function submitLedger() {
  const keyId = document.getElementById('lg_key').value;
  try {
    await api(`/api/admin/keys/${keyId}/ledger`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        entry_type: document.getElementById('lg_type').value,
        amount_usd: Number(document.getElementById('lg_amount').value || 0),
        notes: document.getElementById('lg_notes').value.trim(),
      }),
    });
    closeModal();
    toast('Movimiento registrado correctamente.');
    loadKeys();
    loadBilling();
  } catch (err) {
    toast(err.message);
  }
}

function exportBillingCsv() {
  const qs = buildBillingQueryString();
  window.location.href = `/api/admin/billing/export.csv${qs}`;
}

/* ==================== LOGS & AUDIT ==================== */
async function loadLogs() {
  try {
    if (!cachedKeys.length) await loadKeys();
    const params = new URLSearchParams({ limit: '120' });
    const keyId = document.getElementById('logKeyFilter').value;
    const ev = document.getElementById('logEventFilter').value;
    const st = document.getElementById('logStatusFilter').value;
    const ten = document.getElementById('logTenantFilter').value.trim();
    if (keyId) params.set('api_key_id', keyId);
    if (ev) params.set('event_type', ev);
    if (st) params.set('status', st);
    if (ten) params.set('tenant', ten);

    const data = await api(`/api/admin/logs?${params.toString()}`);
    const logs = data.logs || [];
    const tbody = document.getElementById('logsTableBody');
    tbody.innerHTML = logs.length ? logs.map((r) => `
      <tr>
        <td class="mono muted">${esc(String(r.created_at || '').replace('T', ' ').slice(0, 19))}</td>
        <td>
          <div style="font-weight:600;">${esc(r.api_key_name || '—')}</div>
          <div class="muted mono" style="font-size:11px;">${esc(r.tenant || '—')}</div>
        </td>
        <td>
          <span class="badge badge-cyan">${esc(r.event_type)}</span>
          <div class="muted mono" style="font-size:11px; margin-top:3px;">${esc(r.profile_id || '—')} · ${esc(r.voice || '')}</div>
        </td>
        <td class="mono">
          ${r.duration_seconds ? `${Number(r.duration_seconds).toFixed(1)}s` : '—'}
          ${r.tts_chars ? `<div class="muted" style="font-size:11px;">${r.tts_chars} chars</div>` : ''}
        </td>
        <td class="mono">${r.stt_ms || 0} / ${r.llm_ms || 0} / ${r.tts_ms || 0} ms</td>
        <td class="mono" style="color:${Number(r.cost_usd) > 0 ? '#34d399' : 'var(--text-soft)'};">$${Number(r.cost_usd || 0).toFixed(6)}</td>
        <td><span class="badge ${r.status === 'ok' ? 'badge-green' : 'badge-rose'}">${esc(r.status)}</span></td>
        <td style="font-size:12px; max-width:260px;">${esc(r.error || r.summary || '')}</td>
      </tr>
    `).join('') : '<tr><td colspan="8" class="muted" style="text-align:center; padding:24px;">No hay eventos con esos filtros.</td></tr>';
  } catch (err) {
    toast(err.message);
  }
}

/* ==================== VOICE PLAYGROUND ==================== */
function switchPgTab(tab) {
  document.querySelectorAll('.pg-tab').forEach((b) => b.classList.toggle('active', b.dataset.pg === tab));
  document.querySelectorAll('.pg-panel').forEach((p) => p.classList.toggle('active', p.id === `pg-${tab}`));
}

async function initPlaygroundSelects() {
  if (!cachedProfiles.length || !Object.keys(cachedVoicesCatalog).length) {
    const data = await api('/api/admin/profiles');
    cachedProfiles = data.profiles || [];
    cachedVoicesCatalog = data.voices_catalog || {};
  }
  const opts = cachedProfiles.map((p) => `<option value="${esc(p.id)}">${esc(p.id)} (${esc(p.tts_provider)})</option>`).join('');
  ['pgTtsProfile', 'simProfile'].forEach((id) => {
    const sel = document.getElementById(id);
    if (sel && !sel.options.length) {
      sel.innerHTML = opts;
    }
  });
  syncTtsVoices('pgTtsProfile', 'pgTtsVoice');
  syncTtsVoices('simProfile', 'simVoice');
}

function syncTtsVoices(profileSelectId, voiceSelectId) {
  const pId = document.getElementById(profileSelectId)?.value;
  const p = cachedProfiles.find((x) => x.id === pId);
  const prov = p ? (p.tts_provider === 'default' ? 'kokoro' : p.tts_provider) : 'kokoro';
  const cat = cachedVoicesCatalog[prov] || cachedVoicesCatalog.kokoro || { voices: [{ id: 'ef_dora', label: 'Dora ES' }] };
  const vSel = document.getElementById(voiceSelectId);
  if (!vSel) return;
  vSel.innerHTML = (cat.voices || []).map((v) => `<option value="${esc(v.id)}">${esc(v.label)}</option>`).join('');
  if (p && p.default_voice) {
    const exists = Array.from(vSel.options).some((o) => o.value === p.default_voice);
    if (exists) vSel.value = p.default_voice;
  }
}

async function runPlaygroundTts() {
  const btn = document.getElementById('pgTtsBtn');
  const text = document.getElementById('pgTtsText').value.trim();
  if (!text) { toast('Escribe un texto para sintetizar.'); return; }
  btn.disabled = true;
  btn.textContent = 'Sintetizando...';
  try {
    const data = await api('/api/admin/playground/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model: document.getElementById('pgTtsProfile').value,
        voice: document.getElementById('pgTtsVoice').value,
        speed: Number(document.getElementById('pgTtsSpeed').value || 1.0),
        text,
      }),
    });
    const audio = document.getElementById('pgTtsAudio');
    audio.src = `data:${data.mime_type || 'audio/wav'};base64,${data.audio_base64}`;
    audio.play().catch(() => {});
    document.getElementById('pgTtsMeta').textContent = `Motor: ${data.provider} · ${data.tts_chars} chars · Latencia: ${data.latency_ms} ms`;
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '▶ Sintetizar y Escuchar';
  }
}

async function sendAudioToPlaygroundStt(blob, filename) {
  const fd = new FormData();
  fd.append('file', blob, filename);
  fd.append('language', document.getElementById('pgSttLang').value.trim() || 'es');
  const out = document.getElementById('pgSttOutput');
  out.innerHTML = '<div class="muted">Transcribiendo con Faster-Whisper...</div>';
  try {
    const data = await api('/api/admin/playground/stt', { method: 'POST', body: fd });
    out.innerHTML = `<div class="msg assistant">${esc(data.text || '(No se detectó habla en el audio)')}</div>`;
    document.getElementById('pgSttMeta').textContent = `Motor: ${data.provider}:${data.model} · Audio: ${data.duration_seconds}s · Latencia: ${data.latency_ms} ms`;
  } catch (err) {
    out.innerHTML = `<div class="msg error">${esc(err.message)}</div>`;
  }
}

async function runPlaygroundSttFile() {
  const file = document.getElementById('pgSttFile').files?.[0];
  if (!file) { toast('Selecciona primero un archivo de audio.'); return; }
  await sendAudioToPlaygroundStt(file, file.name);
}

async function startSttRecording() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    toast('Tu navegador requiere HTTPS y permiso de micrófono.');
    return;
  }
  try {
    sttRecStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    sttChunks = [];
    sttRecorder = new MediaRecorder(sttRecStream);
    sttRecorder.ondataavailable = (e) => { if (e.data && e.data.size > 0) sttChunks.push(e.data); };
    sttRecorder.onstop = async () => {
      const mime = sttRecorder.mimeType || 'audio/webm';
      const ext = mime.includes('ogg') ? 'ogg' : 'webm';
      const blob = new Blob(sttChunks, { type: mime });
      sttRecStream?.getTracks().forEach((t) => t.stop());
      sttRecStream = null;
      await sendAudioToPlaygroundStt(blob, `nota.${ext}`);
    };
    sttRecorder.start();
    document.getElementById('pgRecStartBtn').classList.add('hidden');
    document.getElementById('pgRecStopBtn').classList.remove('hidden');
  } catch (err) {
    toast('No se pudo acceder al micrófono: ' + err.message);
  }
}

function stopSttRecording() {
  if (sttRecorder && sttRecorder.state !== 'inactive') {
    sttRecorder.stop();
  }
  document.getElementById('pgRecStartBtn').classList.remove('hidden');
  document.getElementById('pgRecStopBtn').classList.add('hidden');
}

/* --- Live WebSocket Mic Call --- */
function appendSimMsg(role, text) {
  const box = document.getElementById('simTranscript');
  const div = document.createElement('div');
  div.className = `msg ${role}`;
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function floatToPcm24Base64(floatSamples, inputRate) {
  const ratio = inputRate / 24000;
  const outLen = Math.max(1, Math.floor(floatSamples.length / ratio));
  const pcm = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(floatSamples.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
    let acc = 0;
    for (let j = start; j < end; j++) acc += floatSamples[j];
    const s = Math.max(-1, Math.min(1, acc / (end - start)));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
  }
  const bytes = new Uint8Array(pcm.buffer);
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin);
}

function playPcm24Base64(b64) {
  if (!simAudioCtx) return;
  const bin = atob(b64);
  const buf = new ArrayBuffer(bin.length);
  const view = new Uint8Array(buf);
  for (let i = 0; i < bin.length; i++) view[i] = bin.charCodeAt(i);
  const pcm = new Int16Array(buf);
  const audioBuf = simAudioCtx.createBuffer(1, pcm.length, 24000);
  const ch = audioBuf.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768.0;
  const src = simAudioCtx.createBufferSource();
  src.buffer = audioBuf;
  src.connect(simAudioCtx.destination);
  const now = simAudioCtx.currentTime;
  if (simNextPlayTime < now) simNextPlayTime = now;
  src.start(simNextPlayTime);
  simNextPlayTime += audioBuf.duration;
}

async function startLiveCall() {
  document.getElementById('simTranscript').innerHTML = '';
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    appendSimMsg('error', 'Tu navegador requiere HTTPS y permiso de micrófono.');
    return;
  }
  simFramesSent = 0;
  simAudioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (simAudioCtx.state === 'suspended') await simAudioCtx.resume();
  simNextPlayTime = simAudioCtx.currentTime;

  try {
    simStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch (err) {
    appendSimMsg('error', 'No se pudo acceder al micrófono: ' + err.message);
    stopLiveCall();
    return;
  }

  const profile = document.getElementById('simProfile').value || 'vozlab-kokoro-gratis';
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  simWs = new WebSocket(`${proto}//${location.host}/ws/web-call?model=${encodeURIComponent(profile)}`);

  simWs.onopen = () => {
    document.getElementById('simStatus').textContent = `Estado: conectado (${profile})`;
    document.getElementById('simStartBtn').classList.add('hidden');
    document.getElementById('simStopBtn').classList.remove('hidden');
    simWs.send(JSON.stringify({
      type: 'session.update',
      session: {
        instructions: document.getElementById('simInstructions').value.trim(),
        audio: {
          output: {
            voice: document.getElementById('simVoice').value,
            speed: Number(document.getElementById('simSpeed').value || 1.0),
          },
        },
      },
    }));

    const source = simAudioCtx.createMediaStreamSource(simStream);
    simProcessor = simAudioCtx.createScriptProcessor(4096, 1, 1);
    simSilentGain = simAudioCtx.createGain();
    simSilentGain.gain.value = 0;
    simProcessor.onaudioprocess = (ev) => {
      if (!simWs || simWs.readyState !== 1) return;
      const input = ev.inputBuffer.getChannelData(0);
      let peak = 0;
      for (let i = 0; i < input.length; i += 8) peak = Math.max(peak, Math.abs(input[i]));
      document.getElementById('simLevel').value = Math.min(100, Math.round(peak * 300));
      if (document.getElementById('simEchoGuard').checked && simAudioCtx.currentTime < simNextPlayTime + 0.25) return;
      simWs.send(JSON.stringify({ type: 'input_audio_buffer.append', audio: floatToPcm24Base64(input, simAudioCtx.sampleRate) }));
      simFramesSent += 1;
    };
    source.connect(simProcessor);
    simProcessor.connect(simSilentGain);
    simSilentGain.connect(simAudioCtx.destination);
  };

  simWs.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === 'response.output_audio.delta' && msg.delta) {
      document.getElementById('simStatus').textContent = 'Estado: Ariana hablando...';
      playPcm24Base64(msg.delta);
    } else if (msg.type === 'input_audio_buffer.speech_started') {
      document.getElementById('simStatus').textContent = 'Estado: escuchando tu voz...';
      if (simAudioCtx) simNextPlayTime = simAudioCtx.currentTime;
    } else if (msg.type === 'input_audio_buffer.speech_stopped') {
      document.getElementById('simStatus').textContent = 'Estado: transcribiendo y pensando...';
    } else if (msg.type === 'conversation.item.input_audio_transcription.completed') {
      appendSimMsg('user', msg.transcript);
    } else if (msg.type === 'response.output_audio_transcript.done') {
      document.getElementById('simStatus').textContent = 'Estado: micrófono activo (habla cuando quieras)';
      appendSimMsg('assistant', msg.transcript);
    } else if (msg.type === 'error') {
      appendSimMsg('error', msg.error?.message || 'Error');
    }
  };
  simWs.onerror = () => appendSimMsg('error', 'Error de conexión WebSocket en /ws/web-call.');
  simWs.onclose = () => stopLiveCall();
}

function stopLiveCall() {
  if (simProcessor) { simProcessor.disconnect(); simProcessor = null; }
  if (simSilentGain) { simSilentGain.disconnect(); simSilentGain = null; }
  if (simStream) { simStream.getTracks().forEach((t) => t.stop()); simStream = null; }
  if (simAudioCtx) { simAudioCtx.close().catch(() => {}); simAudioCtx = null; }
  if (simWs && simWs.readyState <= 1) simWs.close();
  simWs = null;
  document.getElementById('simStatus').textContent = 'Estado: desconectado';
  document.getElementById('simLevel').value = 0;
  document.getElementById('simStartBtn').classList.remove('hidden');
  document.getElementById('simStopBtn').classList.add('hidden');
}

/* ==================== SERVER CONFIG & PASSWORD ==================== */
async function loadServerConfig() {
  try {
    const data = await api('/api/admin/config');
    const c = data.config || {};
    document.getElementById('cfg_stt_provider').value = c.stt?.provider || 'local';
    document.getElementById('cfg_stt_model').value = c.stt?.model || 'large-v3-turbo';
    document.getElementById('cfg_stt_language').value = c.stt?.language || 'es';
    const sttOk = (c.stt?.provider === 'local') || c.stt?.api_key_configured;
    document.getElementById('cfgSttBadge').textContent = c.stt?.provider === 'local' ? 'Local GPU ($0)' : (sttOk ? 'Clave OK' : 'Sin clave');
    document.getElementById('cfgSttBadge').className = `badge ${sttOk ? 'badge-green' : 'badge-amber'}`;

    document.getElementById('cfg_llm_provider').value = c.llm?.provider || 'openai';
    document.getElementById('cfg_llm_model').value = c.llm?.model || 'gpt-4o-mini';
    document.getElementById('cfg_ollama_base_url').value = c.llm?.ollama_base_url || 'http://127.0.0.1:11434/v1';
    const llmOk = c.llm?.provider === 'ollama' || c.llm?.openai_api_key_configured || c.llm?.deepseek_api_key_configured;
    document.getElementById('cfgLlmBadge').textContent = llmOk ? 'Configurado' : 'Opcional (EVA envía clave)';
    document.getElementById('cfgLlmBadge').className = `badge ${llmOk ? 'badge-green' : 'badge-amber'}`;

    const ttsProv = c.tts?.provider || 'kokoro';
    document.getElementById('cfg_tts_provider').value = ttsProv;
    document.getElementById('cfg_tts_model').value = c.tts?.model || 'kokoro-v1.0';
    document.getElementById('cfg_tts_default_voice').value = c.tts?.default_voice || 'ef_dora';
    document.getElementById('cfg_azure_region').value = c.tts?.azure_region || 'eastus';
    const ttsLocal = ['kokoro', 'piper', 'local'].includes(ttsProv);
    const ttsOk = ttsLocal || (ttsProv === 'azure' && c.tts?.azure_api_key_configured) || (ttsProv === 'elevenlabs' && c.tts?.elevenlabs_api_key_configured) || (ttsProv === 'cartesia' && c.tts?.cartesia_api_key_configured) || (ttsProv === 'openai' && c.llm?.openai_api_key_configured);
    document.getElementById('cfgTtsBadge').textContent = ttsLocal ? 'Local ($0)' : (ttsOk ? 'Clave OK' : 'Sin clave');
    document.getElementById('cfgTtsBadge').className = `badge ${ttsOk ? 'badge-green' : 'badge-amber'}`;

    document.getElementById('cfg_vad_threshold').value = c.latency?.vad_threshold ?? 0.5;
    document.getElementById('cfg_vad_min_silence_ms').value = c.latency?.vad_min_silence_ms ?? 300;
    document.getElementById('cfg_barge_in_enabled').value = String(c.latency?.barge_in_enabled ?? true);
    document.getElementById('cfg_allowed_cors').value = c.integration?.allowed_cors_origins || '*';
    document.getElementById('cfg_eva_base_url').value = c.integration?.eva_base_url || '';
  } catch (err) {
    toast(err.message);
  }
}

async function saveServerConfig() {
  try {
    await api('/api/admin/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        integration: {
          eva_base_url: document.getElementById('cfg_eva_base_url').value.trim(),
          allowed_cors_origins: document.getElementById('cfg_allowed_cors').value.trim() || '*',
        },
        latency: {
          vad_threshold: Number(document.getElementById('cfg_vad_threshold').value || 0.5),
          vad_min_silence_ms: Number(document.getElementById('cfg_vad_min_silence_ms').value || 300),
          barge_in_enabled: document.getElementById('cfg_barge_in_enabled').value === 'true',
        },
        stt: {
          provider: document.getElementById('cfg_stt_provider').value,
          model: document.getElementById('cfg_stt_model').value.trim(),
          language: document.getElementById('cfg_stt_language').value.trim(),
          api_key: document.getElementById('cfg_stt_api_key').value.trim(),
        },
        llm: {
          provider: document.getElementById('cfg_llm_provider').value,
          model: document.getElementById('cfg_llm_model').value.trim(),
          ollama_base_url: document.getElementById('cfg_ollama_base_url').value.trim(),
          openai_api_key: document.getElementById('cfg_openai_api_key').value.trim(),
          deepseek_api_key: document.getElementById('cfg_deepseek_api_key').value.trim(),
        },
        tts: {
          provider: document.getElementById('cfg_tts_provider').value,
          model: document.getElementById('cfg_tts_model').value.trim(),
          default_voice: document.getElementById('cfg_tts_default_voice').value.trim(),
          azure_region: document.getElementById('cfg_azure_region').value.trim() || 'eastus',
          azure_api_key: document.getElementById('cfg_azure_api_key').value.trim(),
          elevenlabs_api_key: document.getElementById('cfg_elevenlabs_api_key').value.trim(),
          cartesia_api_key: document.getElementById('cfg_cartesia_api_key').value.trim(),
        },
      }),
    });
    ['cfg_stt_api_key', 'cfg_openai_api_key', 'cfg_deepseek_api_key', 'cfg_azure_api_key', 'cfg_elevenlabs_api_key', 'cfg_cartesia_api_key'].forEach((id) => {
      document.getElementById(id).value = '';
    });
    toast('Configuración guardada y cifrada.');
    loadServerConfig();
  } catch (err) {
    toast(err.message);
  }
}

async function changeAdminPassword() {
  try {
    await api('/api/admin/password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        current_password: document.getElementById('sec_cur_pass').value,
        new_username: document.getElementById('sec_new_user').value.trim() || null,
        new_password: document.getElementById('sec_new_pass').value,
      }),
    });
    document.getElementById('sec_cur_pass').value = '';
    document.getElementById('sec_new_pass').value = '';
    toast('Credenciales de administrador actualizadas.');
  } catch (err) {
    toast(err.message);
  }
}

// Initial boot
loadDashboard();
