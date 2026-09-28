/* Local same-origin preview. The public screen does not connect to loopback data. */
const local = ['localhost', '127.0.0.1', '::1'].includes(location.hostname);
if (local) {
  const entry = document.createElement('section');
  entry.className = 'disease-preview-entry';
  entry.hidden = true;
  entry.innerHTML = '<header><strong>水产与种植病害预警</strong><span>独立演示</span></header><p class="disease-preview-summary">正在读取演示事件…</p><p class="disease-preview-evidence"></p><button type="button">查看预警详情</button>';
  document.querySelector('.alerts-panel')?.append(entry);
  const dialog = document.createElement('dialog');
  dialog.className = 'disease-preview-dialog';
  dialog.innerHTML = '<header><strong>病害预警与处置演示</strong><span>演示数据</span><button type="button">返回大屏</button></header><iframe title="水产与种植病害预警演示" src="/" loading="lazy"></iframe>';
  document.body.append(dialog);
  const detailButton = entry.querySelector('button');
  detailButton.addEventListener('click', () => { dialog.showModal(); void refresh(); });
  dialog.querySelector('button').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => detailButton.focus());
  const refresh = async () => {
    try {
      const response = await fetch('/api/state', {cache:'no-store', headers:{Accept:'application/json'}});
      if (!response.ok) return;
      const data = await response.json();
      if (data.source_type !== 'TEST_GENERATOR' || data.data_truth !== 'TEST_ONLY' || !Array.isArray(data.events) || !data.scenario?.label) return;
      entry.hidden = false;
      const active = data.events.filter(item => item.status === 'OPEN');
      const severe = active.some(item => item.severity === '标准条款不符合');
      entry.dataset.risk = severe ? 'warning' : active.length ? 'attention' : 'none';
      entry.querySelector('.disease-preview-summary').textContent = `${data.scenario.label} · ${active.length}项待处理 · ${data.sector === 'aquaculture' ? '水产' : '种植'}回放第${data.step}小时 · 不属于当前基地`;
      const breached = (data.rules || []).filter(item => item.status === 'breach');
      entry.querySelector('.disease-preview-evidence').textContent = breached.length
        ? breached.slice(0, 2).map(item => item.detail).join('  ') : '当前展示的标准条款未出现越界；病害环境线索请查看详情。';
    } catch { /* Local preview service unavailable. */ }
  };
  void refresh();
  setInterval(() => { if (!document.hidden) void refresh(); }, 5000);
}
