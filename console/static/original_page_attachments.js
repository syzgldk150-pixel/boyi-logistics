/* Attachments picked and uploaded the way the original pages do it (2026-11-27). Each chosen file is
 * checked like the page checks it (count, size, 韵达 names and extensions, duplicates), 韵达 images over
 * 20KB are recompressed at quality 0.5 like the reply page, then uploaded at once through
 * /customer-service/problems/attachments/upload with the problem's business account; the list keeps
 * the descriptors the processing action sends back. Limits come from shared/original_page_attachments.py
 * (the server checks them again). Text only via textContent. */
(() => {
  const MB = 1024 * 1024;
  // (platform:purpose) -> [most files, largest file]; mirrors shared/original_page_attachments.LIMITS.
  const LIMITS = {
    'ronghui:problem_publish': [4, 30 * MB], 'yunda:problem_publish': [6, 5 * MB],
    'ronghui:work_order': [9, 200 * MB], 'ronghui:complaint_reply': [10, 20 * MB], 'ronghui:appeal': [20, 100 * MB],
    'ronghui:complaint_image': [1, 30 * MB], 'ronghui:complaint_form': [5, 30 * MB], 'yunda:problem_reply': [3, 5 * MB], 'yunda:transfer': [1, 2 * MB], 'yunda:cssp_reply': [3, 1 * MB], 'yunda:arbitration_image': [8, 10 * MB], 'yunda:arbitration_video': [3, 30 * MB], 'yunda:arbitration_audio': [2, 10 * MB]
  };
  const YUNDA_NAME = /^[a-zA-Z0-9\-._一-龥]+$/;
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const uuid = () => (window.crypto?.randomUUID ? window.crypto.randomUUID() : `${Date.now()}-${Math.random()}`);

  function compressImage(file) {
    // 韵达回复页：图片超过 20KB 先按质量 0.5 重新压缩再上传。
    return new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => {
        const image = new Image();
        image.onload = () => {
          const canvas = document.createElement('canvas');
          canvas.width = image.width;
          canvas.height = image.height;
          canvas.getContext('2d').drawImage(image, 0, 0);
          canvas.toBlob((blob) => resolve(blob ? new File([blob], file.name, { type: 'image/jpeg' }) : file), 'image/jpeg', 0.5);
        };
        image.onerror = () => resolve(file);
        image.src = reader.result;
      };
      reader.onerror = () => resolve(file);
      reader.readAsDataURL(file);
    });
  }

  // 请求结果不明时保留请求编号，发布草稿停在核对状态。
  async function upload(file, context, attempt = {}) {
    const body = new FormData();
    body.append('platform', context.platform);
    body.append('account_id', context.accountId);
    body.append('purpose', context.purpose);
    if (context.purpose === 'problem_publish') body.append('item', JSON.stringify(context.item));
    body.append('file', file, file.name);
    const fetcher = window.ConsoleUI?.pageRequest ? window.ConsoleUI.pageRequest() : window.fetch.bind(window);
    const response = await fetcher('/customer-service/problems/attachments/upload', {
      method: 'POST', headers: { 'X-Browser-Request-UUID': attempt.uuid || (attempt.uuid = uuid()) }, body
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok === false || !data.attachment) {
      if (data.ok === false && response.status >= 400 && response.status < 500 &&
          data.error_code !== 'WRITE_OUTCOME_UNKNOWN') delete attempt.uuid;
      throw new Error(data.message || `上传失败（${response.status}）`);
    }
    return data.attachment;
  }

  /** Render the picker into ``container``. ``context``: platform, accountId, purpose; ``items`` is the
   *  array of uploaded descriptors (kept by the caller's draft). */
  function render(container, context, items) {
    const [most, largest] = LIMITS[`${context.platform}:${context.purpose}`] || [3, 5 * MB];
    container.replaceChildren();
    const box = el('div', 'attach-box');
    const zone = el('label', 'attach-zone', `附件选择（最多${most}个，最大${Math.round(largest / MB)}M，支持拖拽）`);
    const input = el('input');
    input.type = 'file';
    input.multiple = true;
    input.hidden = true;
    zone.append(input);
    const message = el('div', 'attach-message');
    const list = el('ul', 'attach-list');
    const redraw = () => render(container, context, items);
    items.forEach((item, index) => {
      const row = el('li', 'attach-item');
      row.append(el('span', 'attach-name', item.file_name || item.old_name || '附件'));
      const remove = el('button', 'attach-remove', '删除');
      remove.type = 'button';
      remove.addEventListener('click', () => { items.splice(index, 1); redraw(); });
      row.append(remove);
      list.append(row);
    });
    async function take(files) {
      const chosen = Array.from(files || []);
      if (items.length + chosen.length > most) { message.textContent = `最多只能上传${most}个文件`; return; }
      for (const file of chosen) {
        if (file.size > largest && !(context.purpose === 'cssp_reply' && /^image\//.test(file.type))) { message.textContent = `单个文件最大${Math.round(largest / MB)}Mb`; return; }
        if (context.platform === 'yunda' && !YUNDA_NAME.test(file.name)) { message.textContent = '不支持文件名包含符号的文件'; return; }
        if (items.some((item) => (item.file_name || item.old_name) === file.name)) { message.textContent = `文件 ${file.name} 已存在`; return; }
      }
      for (const file of chosen) {
        message.textContent = `正在上传 ${file.name}…`;
        try {
          // 韵达问题件回复：图片超 20KB 按质量 0.5 压缩；快运工单回复处理：超 1MB 先压缩到 1MB 以内（原页 compressAccurately）。
          const compress = context.platform === 'yunda' && /^image\//.test(file.type)
            && ((context.purpose === 'problem_reply' && file.size > 20000) || (context.purpose === 'cssp_reply' && file.size > MB)
              || (context.purpose === 'arbitration_image' && file.size > 500 * 1024));
          const ready = compress ? await compressImage(file) : file;
          items.push(await upload(ready, context));
        } catch (error) {
          message.textContent = `${file.name}：${error.message || '上传失败'}`;
          redraw();
          container.querySelector('.attach-message').textContent = `${file.name}：${error.message || '上传失败'}`;
          return;
        }
      }
      redraw();
    }
    input.addEventListener('change', () => take(input.files));
    zone.addEventListener('dragover', (event) => { event.preventDefault(); zone.classList.add('is-over'); });
    zone.addEventListener('dragleave', () => zone.classList.remove('is-over'));
    zone.addEventListener('drop', (event) => { event.preventDefault(); zone.classList.remove('is-over'); take(event.dataTransfer?.files); });
    box.append(zone, message, list);
    container.append(box);
  }

  // 问题件录入只在确认发布后上传，预览使用本机文件。换账号、平台或单号后不复用旧图。
  function bindProblemPublish(form) {
    let most = 0, largest = 0, maxMB = 0;
    const box = form.querySelector('.publish-images');
    const pick = box.querySelector('.publish-image-pick');
    const input = box.querySelector('input[type=file]');
    const list = box.querySelector('.attach-list');
    const message = form.querySelector('[data-cs-publish-message]');
    let images = [];

    function draw() {
      list.replaceChildren();
      message.textContent = '';
      message.dataset.tone = '';
      pick.disabled = images.length >= most;
      for (const item of images) {
        const row = el('li', 'attach-item publish-image-item');
        const preview = el('img');
        preview.alt = '';
        const url = URL.createObjectURL(item.file);
        preview.onload = preview.onerror = (event) => {
          URL.revokeObjectURL(url);
          if (!list.contains(row) || !box.isConnected) return;
          item.invalid = event.type === 'error';
          if (item.invalid) message.textContent = `${item.file.name} 无法预览，请移除后重新选择图片。`;
        };
        preview.src = url;
        const remove = el('button', 'attach-remove', '移除');
        remove.type = 'button';
        remove.setAttribute('aria-label', `移除 ${item.file.name}`);
        remove.addEventListener('click', () => {
          images.splice(images.indexOf(item), 1);
          draw();
          pick.focus();
        });
        row.append(preview, el('span', 'attach-name', item.file.name), remove);
        list.append(row);
      }
    }

    function add(files) {
      if (box.hidden || input.matches(':disabled') || !files.length) return;
      if (!form.account_id.value || !form.bill_code.value.trim()) {
        message.textContent = '请先选择业务账号并填写单号。';
        return;
      }
      if (images.length + files.length > most) { message.textContent = `最多上传 ${most} 张图片。`; return; }
      const names = new Set(images.map(item => item.file.name));
      const batch = [];
      for (const file of files) {
        if (!/\.(jpe?g|png|gif)$/i.test(file.name) || (file.type && !/^image\/(jpe?g|png|gif)$/i.test(file.type))) {
          message.textContent = '请选择 JPG、JPEG、PNG 或 GIF 图片。';
          return;
        }
        if (!file.size || file.size > largest) { message.textContent = `图片不能为空，每张不超过 ${maxMB} MB。`; return; }
        // 连续粘贴的截图通常都叫 image.png，按选择顺序区分。
        if (form.platform.value === 'yunda' && !YUNDA_NAME.test(file.name)) {
          message.textContent = '韵达图片文件名只能使用中文、字母、数字、点、连字符和下划线。';
          return;
        }
        let name = file.name;
        for (let i = 2; names.has(name); i++) name = file.name.replace(/\.[^.]+$/, `-${i}$&`);
        names.add(name);
        batch.push({ file: name === file.name ? file : new File([file], name, { type: file.type }) });
      }
      images.push(...batch);
      draw();
    }

    pick.addEventListener('click', () => input.click());
    input.addEventListener('change', () => { add(input.files); input.value = ''; });
    box.addEventListener('dragover', event => { event.preventDefault(); box.classList.add('is-over'); });
    box.addEventListener('dragleave', () => box.classList.remove('is-over'));
    box.addEventListener('drop', event => {
      event.preventDefault();
      box.classList.remove('is-over');
      add(event.dataTransfer.files);
    });
    const paste = event => {
      if (box.hidden || !event.clipboardData?.files.length) return;
      event.preventDefault();
      add(event.clipboardData.files);
    };
    form.problem_cause.addEventListener('paste', paste);
    box.addEventListener('paste', paste);
    function reset() {
      images = [];
      input.value = '';
      const limits = LIMITS[form.platform.value + ':problem_publish'];
      [most, largest] = limits || [0, 0];
      maxMB = largest / MB;
      box.hidden = !limits;
      box.querySelector('.attach-note').textContent = `可拖放或粘贴，最多 ${most} 张，每张 ≤ ${maxMB} MB`;
      draw();
      return images;
    }
    return { reset, message, add };
  }

  window.OriginalPageAttachments = { render, bindProblemPublish, upload, LIMITS };
})();
