import { setActiveTab, getActiveTab } from '../stores/systemStore.js';

const LAST_TAB_KEY = 'oke.activeTab';
const SHORTCUT_TABS = ['overview', 'signals', 'mtf', 'flow', 'account'];

function visibleTabs() {
  return [...document.querySelectorAll('.tab')]
    .filter((el) => el.style.display !== 'none' && el.getAttribute('data-tab'));
}

export function initTabs() {
  document.querySelectorAll('.tab').forEach(tab => {
    tab.addEventListener('click', () => {
      const tabName = tab.getAttribute('data-tab');
      if (tabName) switchTab(tabName);
    });
  });

  // 刷新后回到上次停留的 Tab（目标不存在或不可见时保持默认）
  const saved = localStorage.getItem(LAST_TAB_KEY);
  if (saved && saved !== getActiveTab()) {
    const target = document.getElementById(`tab-${saved}`);
    const button = document.querySelector(`.tab[data-tab="${saved}"]`);
    const visible = button && button.offsetParent !== null;
    if (target && visible) switchTab(saved);
  }

  // 数字键 1–5 切前五个可见 Tab；输入框聚焦时不拦截
  document.addEventListener('keydown', (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const tag = (event.target && event.target.tagName) || '';
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || event.target.isContentEditable) return;
    const index = Number(event.key) - 1;
    if (!Number.isInteger(index) || index < 0 || index >= SHORTCUT_TABS.length) return;
    const button = document.querySelector(`.tab[data-tab="${SHORTCUT_TABS[index]}"]`);
    if (button && button.offsetParent !== null) {
      event.preventDefault();
      switchTab(SHORTCUT_TABS[index]);
    }
  });
}

export function switchTab(tabName) {
  document.querySelectorAll('.tab-content').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
  
  const content = document.getElementById(`tab-${tabName}`);
  if (content) content.classList.add('active');
  
  // 找到对应 tab 按钮并激活
  document.querySelectorAll('.tab').forEach(el => {
    if (el.getAttribute('data-tab') === tabName) {
      el.classList.add('active');
    }
  });
  
  setActiveTab(tabName);
  try {
    localStorage.setItem(LAST_TAB_KEY, tabName);
  } catch (e) {
    // 隐私模式下 localStorage 不可写时忽略
  }

  // 绩效页打开时立即刷新，避免等下个 30 秒轮询
  if (tabName === 'performance' && typeof window.__okeRefreshPerformance === 'function') {
    window.__okeRefreshPerformance();
  }

  // 研究页打开时立即刷新质量视图
  if (tabName === 'research' && typeof window.__okeRefreshResearch === 'function') {
    window.__okeRefreshResearch();
  }

  // 多周期页打开时立即拉一次缓存
  if (tabName === 'mtf' && typeof window.__okeRefreshMtf === 'function') {
    window.__okeRefreshMtf();
  }

  // 订单流页打开时立即拉一次缓存
  if (tabName === 'flow' && typeof window.__okeRefreshOrderflow === 'function') {
    window.__okeRefreshOrderflow();
  }

  // 实盘页打开时立即拉一次账户缓存（后端 token 校验，前端带 x-oke-token）
  if (tabName === 'account' && typeof window.__okeRefreshAccount === 'function') {
    window.__okeRefreshAccount();
  }

  // 通知 IDE 外壳同步顶部标签条与右侧详情
  window.dispatchEvent(new CustomEvent('oke:tabchange', { detail: { tab: tabName } }));
}

// 挂载到 window 供 HTML onclick 调用
window.switchTab = switchTab;
