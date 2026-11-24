// 全局 JS：抽屉、表单校验、HTMX 扩展

// 就地提示滚动
document.addEventListener('htmx:afterSwap', function(event) {
  const alert = event.detail.target.querySelector('.alert-banner');
  if (alert) {
    alert.scrollIntoView({ block: 'nearest' });
  }
});

// 焦点管理：HTMX 交换后聚焦第一个可交互元素
document.addEventListener('htmx:afterSettle', function(event) {
  const firstInput = event.detail.target.querySelector('input:not([type=hidden]), button, select, textarea');
  if (firstInput && !firstInput.disabled) {
    firstInput.focus();
  }
});

// 确认对话框
function showConfirm(title, message, onConfirm) {
  const dialog = document.createElement('dialog');
  dialog.innerHTML = `
    <form method="dialog" style="padding: var(--s-24); max-width: 400px;">
      <h3 style="font-size: var(--t-18); margin-bottom: var(--s-12);">${title}</h3>
      <p style="color: var(--ink-2); margin-bottom: var(--s-24);">${message}</p>
      <div style="display: flex; gap: var(--s-12); justify-content: flex-end;">
        <button value="cancel" class="btn btn-secondary">取消</button>
        <button value="confirm" class="btn btn-primary">确认</button>
      </div>
    </form>
  `;
  document.body.appendChild(dialog);
  dialog.showModal();

  dialog.addEventListener('close', function() {
    if (dialog.returnValue === 'confirm') {
      onConfirm();
    }
    dialog.remove();
  });
}

// 进度条更新
function updateProgress(elementId, percent, text) {
  const fill = document.querySelector(`#${elementId} .progress-fill`);
  const label = document.querySelector(`#${elementId} .progress-text`);
  if (fill) fill.style.width = `${percent}%`;
  if (label) label.textContent = text;
}
