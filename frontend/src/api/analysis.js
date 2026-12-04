import { getJson, apiBase } from './okx.js';

export async function fetchSnapshot() {
  return getJson('/api/monitor/snapshot');
}

export async function fetchAnalysis(symbol) {
  return getJson(`/api/analysis/${symbol}`);
}

// ============ 添加/删除币种（可搜索下拉） ============
let availableCoins = [];
let selectedCoin = null;

export async function fetchAvailableCoins() {
  if (availableCoins.length > 0) return availableCoins;
  const resp = await fetch(`${apiBase}/api/coins/available`);
  if (!resp.ok) throw new Error(await resp.text());
  availableCoins = await resp.json();
  return availableCoins;
}

export async function loadAvailableCoins() {
  try {
    const coins = await fetchAvailableCoins();
    renderDropdown(coins);
  } catch (e) {
    console.warn("加载可用币种失败:", e);
  }
}

export function filterAvailableCoins(query) {
  const q = query.toUpperCase().trim();
  if (!q) { renderDropdown(availableCoins); return; }
  const filtered = availableCoins.filter(c => c.symbol.includes(q));
  renderDropdown(filtered);
}

function renderDropdown(coins) {
  const dd = document.getElementById("coin-dropdown");
  if (!dd) return;
  if (!coins.length) {
    dd.innerHTML = '<div class="coin-dropdown-empty">无匹配币种</div>';
    dd.classList.add("show");
    return;
  }
  dd.innerHTML = coins.slice(0, 50).map(c => `
    <div class="coin-dropdown-item${selectedCoin === c.symbol ? ' selected' : ''}"
         onclick="selectCoin('${c.symbol}')">
      <span class="sym">${c.symbol}</span>
      <span>
        <span class="price">${c.last ? '$' + c.last.toLocaleString() : '-'}</span>
        <span class="vol"> | 24h量: ${(c.vol24h / 1000000).toFixed(1)}M</span>
      </span>
    </div>
  `).join("");
  dd.classList.add("show");
}

export function selectCoin(symbol) {
  selectedCoin = symbol;
  document.getElementById("new-coin-search").value = symbol;
  const dd = document.getElementById("coin-dropdown");
  if (dd) dd.classList.remove("show");
}

export async function addCoin(symbol, timeframe = "15m") {
  const cleanSymbol = String(symbol || "").replace("-SWAP", "").trim().toUpperCase();
  if (!cleanSymbol) throw new Error("请选择或输入币种");
  const resp = await fetch(`${apiBase}/api/coins`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ symbol: cleanSymbol, alias: cleanSymbol, timeframe }),
  });
  if (!resp.ok) throw new Error(await resp.text());
  return cleanSymbol;
}

export async function deleteCoin(symbol) {
  const resp = await fetch(`${apiBase}/api/coins/${encodeURIComponent(symbol)}`, { method: "DELETE" });
  if (!resp.ok) throw new Error(await resp.text());
}

export async function addCoinFromSearch() {
  const symbol = selectedCoin || document.getElementById("new-coin-search").value.trim().toUpperCase();
  if (!symbol) { alert("请选择或输入币种"); return; }
  try {
    await addCoin(symbol);
    document.getElementById("new-coin-search").value = "";
    selectedCoin = null;
    const dd = document.getElementById("coin-dropdown");
    if (dd) dd.classList.remove("show");
    // 触发页面刷新（依赖全局 refresh）
    if (typeof refresh === "function") refresh();
  } catch (e) {
    alert("添加失败: " + e.message);
  }
}

export async function removeCoin(symbol) {
  if (!confirm(`确定删除 ${symbol}？`)) return;
  try {
    await deleteCoin(symbol);
    if (typeof refresh === "function") refresh();
  } catch (e) {
    alert("删除失败: " + e.message);
  }
}

// 挂载到 window 以供 HTML onclick 调用
window.loadAvailableCoins = loadAvailableCoins;
window.filterAvailableCoins = filterAvailableCoins;
window.addCoinFromSearch = addCoinFromSearch;
window.removeCoin = removeCoin;
window.selectCoin = selectCoin;
