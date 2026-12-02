/**
 * API 授权（凭证）界面：首次「连接交易所」与后续「授权管理」共用。
 *
 * 边界：
 * - 密钥只在提交时经本机接口写入 DPAPI 密文，界面永不回显；
 * - 列表只展示 Key 后四位与权限标签；
 * - 所有请求都带桌面壳注入的本机 token（与账户接口同源）。
 */
const API_BASE = '/api/v3/credentials';

let status = null;
let firstRun = false;

const LABEL_CLASS = { '只读': 'readonly', '可交易': 'trade', '无提现': 'nowithdraw' };

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function authHeaders() {
  const token = window.__OKE_TOKEN || '';
  return token ? { 'x-oke-token': token } : {};
}

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    cache: 'no-store',
    ...options,
    headers: { ...authHeaders(), ...(options.headers || {}) },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const error = new Error(`授权接口返回 ${res.status}`);
    error.detail = data.detail;
    throw error;
  }
  return data;
}

// ─── 弹层元素 ──────────────────────────────────────
function el(selector) {
  return document.querySelector(selector);
}

function overlay() { return document.getElementById('cred-overlay'); }

function showMsg(kind, text) {
  const box = el('[data-cred-msg]');
  if (!box) return;
  box.className = `cred-msg show ${kind}`;
  box.textContent = text;
}

function clearMsg() {
  const box = el('[data-cred-msg]');
  if (box) box.className = 'cred-msg';
}

function setBusy(busy) {
  const btn = el('[data-cred-submit]');
  if (btn) {
    btn.disabled = busy;
    btn.textContent = busy ? '验证中…' : '验证并启用';
  }
}

function profileBadges(profile) {
  const badges = (profile.labels || [])
    .map((label) => `<span class="cred-badge ${LABEL_CLASS[label] || ''}">${esc(label)}</span>`);
  const perms = profile.permissions || {};
  if (perms.withdraw) badges.push('<span class="cred-badge withdraw">含提现权限</span>');
  if (profile.active) badges.push('<span class="cred-badge active">使用中</span>');
  return badges.join('');
}

function profilesHtml() {
  const profiles = (status && status.profiles) || [];
  if (!profiles.length) {
    return '<div class="cred-empty">尚未接入任何凭证：实盘（只读）页不会出现，行情功能不受影响。</div>';
  }
  return profiles.map((profile) => `
    <div class="cred-profile ${profile.active ? 'active' : ''}">
      <span class="cred-name">${esc(profile.name || '未命名授权')}</span>
      <span class="cred-meta">Key 尾号 ${esc(profile.key_suffix || '----')}</span>
      ${profileBadges(profile)}
      <span class="cred-profile-actions">
        ${profile.active ? '' : `<button type="button" class="cred-btn ghost" data-cred-activate="${esc(profile.id)}">切换</button>`}
        <button type="button" class="cred-btn ghost" data-cred-rename="${esc(profile.id)}">改名</button>
        <button type="button" class="cred-btn danger" data-cred-remove="${esc(profile.id)}">移除授权</button>
      </span>
    </div>`).join('');
}

function render() {
  const panelTitle = el('[data-cred-title]');
  const sub = el('[data-cred-sub]');
  const disclaimer = el('[data-cred-disclaimer]');
  const skip = el('[data-cred-skip]');
  const storage = el('[data-cred-storage]');
  const profilesBox = el('[data-cred-profiles]');
  if (!status) return;

  const accepted = Boolean(status.disclaimer && status.disclaimer.accepted);
  if (panelTitle) panelTitle.textContent = firstRun ? '连接交易所' : '授权管理（API 凭证）';
  if (sub) {
    sub.textContent = firstRun
      ? '接入只读 API Key 后，可查看交易所的真实账户与持仓；也可以先跳过，只使用行情与分析功能。'
      : '可保存多套只读凭证并随时切换；切换或移除会清空当前账户缓存，避免串号。';
  }
  if (disclaimer) disclaimer.hidden = accepted;
  if (skip) skip.hidden = !firstRun;
  if (profilesBox) profilesBox.innerHTML = profilesHtml();
  if (storage) {
    storage.textContent = `凭证存储：${status.storage_dir || '本机'}（Windows DPAPI 加密，仅当前用户可解密；日志中的密钥只保留前后四位）`;
  }

  const entry = el('[data-credential-entry]');
  if (entry) entry.classList.toggle('has-active', Boolean(status.has_active));
}

function open(options = {}) {
  const box = overlay();
  if (!box) return;
  firstRun = Boolean(options.firstRun);
  clearMsg();
  box.hidden = false;
  render();
}

function close() {
  // 首次引导只要被关掉（跳过 / 关闭 / 点遮罩 / Esc）就视为已处理，
  // 重启不再弹出；设置里的「授权管理」不受影响。
  if (firstRun) void dismissFirstRun();
  const box = overlay();
  if (box) box.hidden = true;
  clearMsg();
}

async function dismissFirstRun() {
  try {
    const result = await request('/dismiss', { method: 'POST' });
    if (result && result.status) status = result.status;
  } catch (error) {
    // 标记写入失败时保持静默，下次启动最多再提示一次
  }
}

async function loadStatus() {
  status = await request('');
  render();
  return status;
}

async function ensureDisclaimer() {
  if (status && status.disclaimer && status.disclaimer.accepted) return;
  const checkbox = el('[data-cred-accept]');
  if (!checkbox || !checkbox.checked) {
    throw new Error('请先勾选确认只读授权说明');
  }
  const result = await request('/disclaimer', { method: 'POST' });
  status = result.status;
}

async function afterMutation(result) {
  if (result && result.status) status = result.status;
  else await loadStatus();
  render();
  window.__okeSetHeaderAlert?.('auth', null);
  // 授权变化后重新判定实盘 Tab 是否展示（内部会刷新一次账户）
  if (typeof window.__okeInitAccountTab === 'function') {
    await window.__okeInitAccountTab();
  }
}

// ─── 表单提交 ──────────────────────────────────────
async function submit() {
  const apiKey = el('[data-cred-key]')?.value.trim() || '';
  const secretKey = el('[data-cred-secret]')?.value.trim() || '';
  const passphrase = el('[data-cred-pass]')?.value.trim() || '';
  const name = el('[data-cred-name]')?.value.trim() || '';
  if (!apiKey || !secretKey || !passphrase) {
    showMsg('error', '凭证不完整：API Key / Secret Key / Passphrase 都必须填写。');
    return;
  }
  try {
    await ensureDisclaimer();
  } catch (error) {
    showMsg('error', error.message || '请先确认只读授权说明');
    return;
  }

  setBusy(true);
  try {
    const result = await request('', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name, api_key: apiKey, secret_key: secretKey, passphrase,
      }),
    });
    const labels = (result.labels || []).join(' · ') || '只读';
    ['[data-cred-key]', '[data-cred-secret]', '[data-cred-pass]', '[data-cred-name]']
      .forEach((selector) => { const node = el(selector); if (node) node.value = ''; });
    await afterMutation(result);
    showMsg('ok', `验证通过（${labels}），授权已启用，正在刷新账户数据…`);
    setTimeout(close, 1200);
  } catch (error) {
    const detail = error.detail;
    const hint = detail && typeof detail === 'object' ? detail.error : null;
    if (hint) {
      const code = hint.code ? `（错误码 ${hint.code}）` : '';
      const extra = [];
      if (hint.category === 'ip' && hint.exit_ip) extra.push(`检测到的本机出口 IP：${hint.exit_ip}`);
      if (hint.category === 'clock' && hint.offset_seconds != null) {
        extra.push(`本机与服务器相差约 ${Math.abs(hint.offset_seconds)} 秒`);
      }
      const suffix = extra.length ? ` ${extra.join('；')}。` : '';
      showMsg('error', `${hint.message || '验证失败'} ${hint.next_step || ''}${suffix}${code}`.trim());
    } else {
      showMsg('error', typeof detail === 'string' ? detail : (error.message || '验证失败'));
    }
  } finally {
    setBusy(false);
  }
}

async function skip() {
  try {
    const result = await request('/skip', { method: 'POST' });
    await afterMutation(result);
    close();
  } catch (error) {
    showMsg('error', error.message || '保存跳过状态失败');
  }
}

async function activate(id) {
  if (!window.confirm('切换授权后，当前账户缓存会被清空并从新凭证重新读取，确认切换？')) return;
  try {
    const result = await request(`/${encodeURIComponent(id)}/activate`, { method: 'POST' });
    await afterMutation(result);
    showMsg('ok', '已切换授权，账户数据正在刷新…');
  } catch (error) {
    showMsg('error', error.message || '切换失败');
  }
}

async function rename(id) {
  const profile = (status?.profiles || []).find((item) => item.id === id);
  const name = window.prompt('授权名称', profile?.name || '');
  if (name === null) return;
  if (!name.trim()) {
    showMsg('error', '名称不能为空');
    return;
  }
  try {
    const result = await request(`/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name.trim() }),
    });
    await afterMutation(result);
  } catch (error) {
    showMsg('error', error.message || '改名失败');
  }
}

async function remove(id) {
  if (!window.confirm('移除授权会删除本机密文，之后需重新接入才能查看实盘数据。确认移除？')) return;
  try {
    const result = await request(`/${encodeURIComponent(id)}`, { method: 'DELETE' });
    await afterMutation(result);
    showMsg('ok', '授权已移除，本机密文已删除。');
  } catch (error) {
    showMsg('error', error.message || '移除失败');
  }
}

// ─── 初始化 ────────────────────────────────────────
function bindEvents() {
  const box = overlay();
  if (!box) return;
  el('[data-credential-entry]')?.addEventListener('click', () => open({ firstRun: false }));
  box.addEventListener('click', (event) => {
    if (event.target === box) close();
    const activateBtn = event.target.closest('[data-cred-activate]');
    if (activateBtn) return activate(activateBtn.getAttribute('data-cred-activate'));
    const renameBtn = event.target.closest('[data-cred-rename]');
    if (renameBtn) return rename(renameBtn.getAttribute('data-cred-rename'));
    const removeBtn = event.target.closest('[data-cred-remove]');
    if (removeBtn) return remove(removeBtn.getAttribute('data-cred-remove'));
  });
  el('[data-cred-submit]')?.addEventListener('click', submit);
  el('[data-cred-skip]')?.addEventListener('click', skip);
  el('[data-cred-close]')?.addEventListener('click', close);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && overlay() && !overlay().hidden) close();
  });
}

/** 启动时读取授权状态：仅本次安装尚未处理过引导时，自动打开一次「连接交易所」 */
export async function initCredentials() {
  if (!overlay()) return;
  bindEvents();
  try {
    await loadStatus();
  } catch (error) {
    // 非桌面壳打开（无本机 token）时不打扰用户，账户页会显示 403 原因
    return;
  }
  // 重装后即使运行数据仍保留（已有授权），也只提示这一次；此时按「授权管理」展示
  if (status?.first_run_pending) open({ firstRun: !status?.has_active });
}
