/* DOMate 记忆库前端：无框架、无外部依赖，用户内容一律走 textContent */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var state = {
    items: [],
    stats: {},
    sites: [],
    tags: [],
    selectedId: null,
    mode: 'empty',       // empty | view | edit
    editingId: null,
    filter: { q: '', site: '', type: '', tag: '', all: false },
    loading: false,
    searchTimer: null,
    toastTimer: null
  };

  // ------------------------------------------------------------------ API
  function api(path, options) {
    options = options || {};
    var headers = { 'X-Requested-With': 'domate-memview' };
    var init = { method: options.method || 'GET', headers: headers };
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.body);
    }
    return fetch(path, init).then(function (res) {
      return res.json().catch(function () {
        return { ok: false, error: { message: 'HTTP ' + res.status } };
      }).then(function (data) {
        if (!res.ok || !data.ok) {
          var err = new Error((data.error && data.error.message) || ('HTTP ' + res.status));
          if (data.error) {
            err.code = data.error.code;
            err.hint = data.error.hint;
          }
          throw err;
        }
        return data.data;
      });
    });
  }

  // ------------------------------------------------------------------ 工具
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function fmtTime(ts) {
    if (!ts) return '-';
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '-';
    function p(n) { return n < 10 ? '0' + n : String(n); }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
      ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function kindLabel(type) { return type === 'fn' ? '函数' : '站点知识'; }

  function shortValue(value, limit) {
    limit = limit || 60;
    if (typeof value === 'string') {
      var text = value;
      if (text.length > limit) return JSON.stringify(text.slice(0, limit) + '…');
      if (text === '' || /\s|\$\{/.test(text)) return JSON.stringify(text);
      return text;
    }
    if (Array.isArray(value)) {
      var allOps = value.length && value.every(function (v) { return v && typeof v === 'object' && v.op; });
      if (allOps) return '[' + value.length + ' ops]';
      return JSON.stringify(value).slice(0, limit);
    }
    if (value && typeof value === 'object') return JSON.stringify(value).slice(0, limit);
    return JSON.stringify(value);
  }

  function formatOp(op, limit) {
    limit = limit || 200;
    if (!op || typeof op !== 'object') return String(op);
    var parts = [];
    Object.keys(op).forEach(function (key) {
      if (key === 'op') return;
      parts.push(key + '=' + shortValue(op[key]));
    });
    var text = (op.op || '?') + '(' + parts.join(', ') + ')';
    if (text.length > limit) text = text.slice(0, limit - 1) + '…';
    return text;
  }

  function buildCallCommand(item) {
    if (!item || item.type !== 'fn') return '';
    var cmd = 'python main.py mem call ' + (item.site || '') + '/' + (item.name || '');
    (item.params || []).forEach(function (p) {
      if (p.required !== false) cmd += ' --arg ' + p.name + '=...';
    });
    return cmd + ' --json';
  }

  function toast(message, kind) {
    var box = $('toast');
    box.textContent = message;
    box.className = 'toast' + (kind === 'err' ? ' err' : kind === 'ok' ? ' ok' : '');
    box.hidden = false;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () { box.hidden = true; }, 2600);
  }

  function copyText(text) {
    var done = function () { toast('已复制：' + text, 'ok'); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text, done); });
    } else {
      fallbackCopy(text, done);
    }
  }

  function fallbackCopy(text, done) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); done(); } catch (e) { toast('复制失败，请手动选择', 'err'); }
    document.body.removeChild(ta);
  }

  function findItem(id) {
    for (var i = 0; i < state.items.length; i++) {
      if (state.items[i].id === id) return state.items[i];
    }
    return null;
  }

  // ------------------------------------------------------------------ 渲染：统计
  function renderStats() {
    var s = state.stats || {};
    var cards = [
      ['全部记忆', s.total || 0, ''],
      ['站点', s.sites || 0, 'info'],
      ['函数', s.functions || 0, 'accent'],
      ['站点知识', s.notes || 0, 'info'],
      ['累计使用', s.uses || 0, 'cyan'],
      ['已禁用', s.disabled || 0, 'warn']
    ];
    var box = clear($('stats'));
    cards.forEach(function (row) {
      var card = el('div', 'stat');
      card.appendChild(el('div', 'k', row[0]));
      card.appendChild(el('div', 'v ' + row[2], row[1]));
      box.appendChild(card);
    });
  }

  // ------------------------------------------------------------------ 渲染：筛选控件
  function renderFilterOptions() {
    var siteSel = $('siteFilter');
    clear(siteSel);
    siteSel.appendChild(new Option('全部站点', ''));
    state.sites.forEach(function (site) {
      siteSel.appendChild(new Option(site, site));
    });
    siteSel.value = state.filter.site;

    var tagSel = $('tagFilter');
    clear(tagSel);
    tagSel.appendChild(new Option('全部标签', ''));
    state.tags.forEach(function (tag) {
      tagSel.appendChild(new Option('#' + tag, tag));
    });
    tagSel.value = state.filter.tag;

    var seg = $('typeSeg').querySelectorAll('button');
    for (var i = 0; i < seg.length; i++) {
      seg[i].classList.toggle('on', (seg[i].getAttribute('data-type') || '') === state.filter.type);
    }
  }

  // ------------------------------------------------------------------ 渲染：列表
  function hasFilters() {
    var f = state.filter;
    return !!(f.q || f.site || f.type || f.tag || f.all);
  }

  function renderList() {
    var box = clear($('list'));
    var emptyBox = $('listEmpty');
    $('listCount').textContent = state.items.length ? ('显示 ' + state.items.length + ' 条') : '';
    if (!state.items.length) {
      emptyBox.hidden = false;
      $('listEmptyText').textContent = hasFilters() ? '没有符合筛选条件的记忆' : '还没有任何记忆';
      $('emptyNewBtn').textContent = hasFilters() ? '新建记忆' : '创建第一条记忆';
      return;
    }
    emptyBox.hidden = true;
    state.items.forEach(function (item) {
      var card = el('div', 'card' + (item.id === state.selectedId ? ' active' : '') +
        (item.enabled ? '' : ' disabled'));
      card.tabIndex = 0;
      card.setAttribute('role', 'button');
      card.addEventListener('click', function () { selectItem(item.id); });
      card.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); selectItem(item.id); }
      });

      var top = el('div', 'card-top');
      top.appendChild(el('span', 'pill ' + item.type, kindLabel(item.type)));
      top.appendChild(el('span', 'card-title', item.title || item.name || '(无标题)'));
      card.appendChild(top);
      card.appendChild(el('div', 'card-site', item.site || '-'));
      if (item.type === 'fn' && item.signature) {
        card.appendChild(el('div', 'card-signature', item.signature));
      }

      var bottom = el('div', 'card-bottom');
      var tags = el('div', 'card-tags');
      (item.tags || []).slice(0, 4).forEach(function (tag) {
        tags.appendChild(el('span', 'pill tag', '#' + tag));
      });
      if ((item.tags || []).length > 4) {
        tags.appendChild(el('span', 'pill tag', '+' + (item.tags.length - 4)));
      }
      bottom.appendChild(tags);
      bottom.appendChild(el('span', '', '用 ' + (item.use_count || 0) + ' 次'));
      card.appendChild(bottom);
      box.appendChild(card);
    });
  }

  // ------------------------------------------------------------------ 渲染：详情
  function renderParamRow(param) {
    var row = el('div', 'param-row');
    row.appendChild(el('code', 'param-name', param.name || '?'));
    row.appendChild(el('span', 'pill type-pill', param.type || 'string'));
    if (param.required === false) {
      var note = '可选';
      if (Object.prototype.hasOwnProperty.call(param, 'default')) {
        note += '，默认 ' + JSON.stringify(param.default);
      }
      row.appendChild(el('span', 'muted small', note));
    } else {
      row.appendChild(el('span', 'pill warn', '必填'));
    }
    if (param.desc) row.appendChild(el('span', 'param-desc', param.desc));
    return row;
  }

  function fillDetail(item) {
    var isFn = item.type === 'fn';
    var pill = $('dType');
    pill.textContent = kindLabel(item.type);
    pill.className = 'pill ' + item.type;
    $('dTitle').textContent = item.title || item.name || '(无标题)';
    $('dDisabled').hidden = !!item.enabled;
    $('dSite').textContent = item.site || '-';
    $('dId').textContent = item.id;
    $('dNameCell').hidden = !isFn;
    $('dName').textContent = item.name || '-';

    var tagsBox = clear($('dTags'));
    if (item.tags && item.tags.length) {
      item.tags.forEach(function (tag) { tagsBox.appendChild(el('span', 'pill tag', '#' + tag)); });
    } else {
      tagsBox.appendChild(el('span', 'muted', '—'));
    }
    $('dUses').textContent = (item.use_count || 0) + ' 次';
    $('dLastUsed').textContent = fmtTime(item.last_used_at);
    $('dUpdated').textContent = fmtTime(item.updated_at);

    var doc = (item.doc || '').trim();
    $('dDocTitle').textContent = isFn ? '说明' : '正文';
    $('dDoc').textContent = doc || '（无）';

    $('dParamsBlock').hidden = !isFn;
    var paramsBox = clear($('dParams'));
    var params = item.params || [];
    if (!params.length) {
      paramsBox.appendChild(el('span', 'muted small', '（无参数）'));
    } else {
      params.forEach(function (param) { paramsBox.appendChild(renderParamRow(param)); });
    }

    var returns = item.returns || {};
    var returnKeys = Object.keys(returns);
    $('dReturnsBlock').hidden = !isFn || !returnKeys.length;
    $('dReturns').textContent = returnKeys.length ? JSON.stringify(returns, null, 2) : '';

    $('dOpsBlock').hidden = !isFn;
    $('dSignature').textContent = item.signature || '';
    var opsBox = clear($('dOps'));
    var ops = item.ops || [];
    $('dOpCount').textContent = ops.length ? '(' + ops.length + ' 条操作)' : '';
    ops.forEach(function (op) {
      var li = document.createElement('li');
      li.appendChild(el('code', '', formatOp(op)));
      opsBox.appendChild(li);
    });

    $('dCmd').textContent = 'python main.py mem show ' + item.id;
    $('dCallRow').hidden = !isFn;
    $('dCallCmd').textContent = buildCallCommand(item);
    $('toggleBtn').textContent = item.enabled ? '禁用' : '启用';
  }

  function renderDetail() {
    $('detailEmpty').hidden = state.mode !== 'empty';
    $('detailView').hidden = state.mode !== 'view';
    $('editForm').hidden = state.mode !== 'edit';
    if (state.mode === 'view') {
      var item = findItem(state.selectedId);
      if (!item) {
        state.mode = state.items.length ? 'view' : 'empty';
        if (!state.items.length) {
          $('detailView').hidden = true;
          $('detailEmpty').hidden = false;
          return;
        }
        state.selectedId = state.items[0].id;
        item = state.items[0];
        renderList();
      }
      fillDetail(item);
    }
  }

  // ------------------------------------------------------------------ 选择 / 编辑
  function selectItem(id) {
    state.selectedId = id;
    state.mode = 'view';
    renderList();
    renderDetail();
  }

  function ensureSelection() {
    if (state.mode === 'edit') return;
    if (state.selectedId && findItem(state.selectedId)) {
      state.mode = 'view';
      return;
    }
    state.selectedId = state.items.length ? state.items[0].id : null;
    state.mode = state.selectedId ? 'view' : 'empty';
  }

  function syncTypeFields() {
    var isFn = $('fType').value === 'fn';
    var nodes = document.querySelectorAll('.fn-only');
    for (var i = 0; i < nodes.length; i++) nodes[i].hidden = !isFn;
    $('fName').required = isFn;
    $('fOps').required = isFn;
  }

  function prettyJson(value, fallback) {
    if (value === undefined || value === null) return fallback;
    if (Array.isArray(value) && !value.length) return fallback;
    if (typeof value === 'object' && !Array.isArray(value) && !Object.keys(value).length) return fallback;
    return JSON.stringify(value, null, 2);
  }

  function fillForm(item) {
    $('formTitle').textContent = item ? ('编辑记忆  ' + item.id) : '新建记忆';
    $('fSite').value = item ? (item.site || '') : (state.filter.site || '');
    $('fType').value = item ? (item.type || 'note') : (state.filter.type || 'fn');
    $('fName').value = item ? (item.name || '') : '';
    $('fTitle').value = item ? (item.title || '') : '';
    $('fTags').value = item ? (item.tags || []).join(', ') : (state.filter.tag || '');
    $('fEnabled').checked = item ? !!item.enabled : true;
    $('fDoc').value = item ? (item.doc || '') : '';
    $('fParams').value = item ? prettyJson(item.params, '') : '';
    $('fReturns').value = item ? prettyJson(item.returns, '') : '';
    $('fOps').value = item ? prettyJson(item.ops, '') : '';
    $('formError').hidden = true;
    $('formError').textContent = '';
    syncTypeFields();
  }

  function openCreate() {
    state.mode = 'edit';
    state.editingId = null;
    fillForm(null);
    $('editForm').hidden = false;
    $('detailEmpty').hidden = true;
    $('detailView').hidden = true;
    renderList();
    $('fTitle').focus();
  }

  function openEdit(id) {
    var item = findItem(id);
    if (!item) return;
    state.mode = 'edit';
    state.editingId = id;
    fillForm(item);
    $('editForm').hidden = false;
    $('detailView').hidden = true;
    $('detailEmpty').hidden = true;
    $('fTitle').focus();
  }

  function cancelEdit() {
    state.editingId = null;
    state.mode = state.selectedId && findItem(state.selectedId) ? 'view' : 'empty';
    renderDetail();
  }

  function showFormError(message) {
    var box = $('formError');
    box.textContent = message || '保存失败';
    box.hidden = false;
  }

  function parseJsonField(id, label, fallback) {
    var raw = $(id).value.trim();
    if (!raw) return fallback;
    try {
      return JSON.parse(raw);
    } catch (e) {
      throw new Error(label + ' 不是合法 JSON：' + e.message);
    }
  }

  function submitForm(ev) {
    if (ev) ev.preventDefault();
    var site = $('fSite').value.trim();
    var title = $('fTitle').value.trim();
    var type = $('fType').value;
    var doc = $('fDoc').value;
    var tags = $('fTags').value.split(/[,，]/).map(function (s) { return s.trim(); })
      .filter(function (s) { return !!s; });
    var enabled = $('fEnabled').checked;

    if (!site) { showFormError('请填写站点（例如 example.com）'); $('fSite').focus(); return; }
    if (!title) { showFormError('请填写标题'); $('fTitle').focus(); return; }

    var payload = { site: site, title: title, type: type, doc: doc, tags: tags, enabled: enabled };
    if (type === 'fn') {
      var name = $('fName').value.trim();
      if (!name) { showFormError('函数记忆需要函数名（字母/数字/下划线）'); $('fName').focus(); return; }
      var params, returns, ops;
      try {
        params = parseJsonField('fParams', '参数 params', []);
        returns = parseJsonField('fReturns', '返回值 returns', {});
        ops = parseJsonField('fOps', '操作体 ops', []);
      } catch (e) {
        showFormError(e.message);
        return;
      }
      if (!Array.isArray(params)) { showFormError('参数 params 必须是 JSON 数组'); $('fParams').focus(); return; }
      if (typeof returns !== 'object' || Array.isArray(returns) || returns === null) {
        showFormError('返回值 returns 必须是 JSON 对象'); $('fReturns').focus(); return;
      }
      if (!Array.isArray(ops) || !ops.length) {
        showFormError('函数记忆至少需要一条操作（JSON 数组）'); $('fOps').focus(); return;
      }
      payload.name = name;
      payload.params = params;
      payload.returns = returns;
      payload.ops = ops;
    }

    var saveBtn = $('saveBtn');
    saveBtn.disabled = true;
    saveBtn.textContent = '保存中…';
    var editingId = state.editingId;
    var req = editingId
      ? api('/api/memories/' + encodeURIComponent(editingId), { method: 'PUT', body: payload })
      : api('/api/memories', { method: 'POST', body: payload });

    req.then(function (data) {
      var saved = data.memory;
      state.selectedId = saved.id;
      state.editingId = null;
      state.mode = 'view';
      toast('已保存：' + (saved.title || saved.name), 'ok');
      return loadList().then(function () {
        if (!findItem(saved.id)) {
          // 新保存的条目被当前筛选条件挡住时，清掉筛选让用户看到结果
          resetFilters();
          return loadList();
        }
      });
    }).catch(function (err) {
      showFormError(err.message + (err.hint ? '（' + err.hint + '）' : ''));
    }).then(function () {
      saveBtn.disabled = false;
      saveBtn.textContent = '保存';
    });
  }

  function deleteCurrent() {
    var item = findItem(state.selectedId);
    if (!item) return;
    if (!window.confirm('确定删除「' + (item.title || item.name) + '」？此操作不可撤销。')) return;
    api('/api/memories/' + encodeURIComponent(item.id), { method: 'DELETE' }).then(function () {
      toast('已删除：' + (item.title || item.name), 'ok');
      state.selectedId = null;
      state.mode = 'empty';
      return loadList();
    }).catch(function (err) {
      toast('删除失败：' + err.message, 'err');
    });
  }

  function toggleCurrent() {
    var item = findItem(state.selectedId);
    if (!item) return;
    api('/api/memories/' + encodeURIComponent(item.id), {
      method: 'PUT',
      body: { enabled: !item.enabled }
    }).then(function () {
      toast((item.enabled ? '已禁用：' : '已启用：') + (item.title || item.name), 'ok');
      return loadList();
    }).catch(function (err) {
      toast('操作失败：' + err.message, 'err');
    });
  }

  // ------------------------------------------------------------------ 加载
  // 服务端与本页使用的数据格式版本；不一致说明进程还是旧代码，给出明确提示
  var EXPECT_SCHEMA = 2;

  function checkVersion() {
    return api('/api/meta').then(function (meta) {
      var box = $('versionWarn');
      var stale = meta.schema !== EXPECT_SCHEMA;
      if (stale) {
        box.textContent = '后端与页面版本不一致（后端 schema=' + (meta.schema || '未知') +
          '，页面需要 ' + EXPECT_SCHEMA + '）：当前 mem serve 进程仍在运行旧代码。' +
          '请停止该进程后重新执行 python main.py mem serve，再刷新本页。';
      }
      box.hidden = !stale;
    }).catch(function () { /* meta 失败不阻塞列表加载 */ });
  }

  function queryString() {
    var f = state.filter;
    var params = [];
    if (f.q) params.push('q=' + encodeURIComponent(f.q));
    if (f.site) params.push('site=' + encodeURIComponent(f.site));
    if (f.type) params.push('type=' + encodeURIComponent(f.type));
    if (f.tag) params.push('tag=' + encodeURIComponent(f.tag));
    if (f.all) params.push('all=1');
    return params.length ? ('?' + params.join('&')) : '';
  }

  function loadList() {
    state.loading = true;
    return api('/api/memories' + queryString()).then(function (data) {
      state.items = data.items || [];
      state.stats = data.stats || {};
      state.sites = data.sites || [];
      state.tags = data.tags || [];
      state.loading = false;
      $('subtitle').textContent = (data.file || '') + ' · ' + (data.count || 0) + ' 条显示 / ' +
        ((data.stats && data.stats.total) || 0) + ' 条总计 · 更新于 ' + fmtTime(data.updated_at);
      renderStats();
      renderFilterOptions();
      ensureSelection();
      renderList();
      renderDetail();
    }).catch(function (err) {
      state.loading = false;
      toast('加载失败：' + err.message, 'err');
    });
  }

  function resetFilters() {
    state.filter = { q: '', site: '', type: '', tag: '', all: false };
    $('q').value = '';
    $('allChk').checked = false;
  }

  // ------------------------------------------------------------------ 事件绑定
  function bind() {
    $('refreshBtn').addEventListener('click', function () {
      state.mode = state.mode === 'edit' ? state.mode : 'view';
      loadList().then(function () { toast('已刷新', 'ok'); });
    });
    $('newBtn').addEventListener('click', openCreate);
    $('emptyNewBtn').addEventListener('click', openCreate);
    $('editBtn').addEventListener('click', function () { if (state.selectedId) openEdit(state.selectedId); });
    $('deleteBtn').addEventListener('click', deleteCurrent);
    $('toggleBtn').addEventListener('click', toggleCurrent);
    $('cancelBtn').addEventListener('click', cancelEdit);
    $('editForm').addEventListener('submit', submitForm);
    $('fType').addEventListener('change', syncTypeFields);

    $('copyCmdBtn').addEventListener('click', function () { copyText($('dCmd').textContent); });
    $('copyCallBtn').addEventListener('click', function () { copyText($('dCallCmd').textContent); });

    $('q').addEventListener('input', function (ev) {
      state.filter.q = ev.target.value.trim();
      if (state.searchTimer) clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(function () {
        if (state.mode === 'edit') return;
        loadList();
      }, 180);
    });
    $('siteFilter').addEventListener('change', function (ev) {
      state.filter.site = ev.target.value;
      if (state.mode !== 'edit') loadList();
    });
    $('tagFilter').addEventListener('change', function (ev) {
      state.filter.tag = ev.target.value;
      if (state.mode !== 'edit') loadList();
    });
    $('allChk').addEventListener('change', function (ev) {
      state.filter.all = ev.target.checked;
      if (state.mode !== 'edit') loadList();
    });
    $('typeSeg').addEventListener('click', function (ev) {
      var btn = ev.target.closest('button[data-type]');
      if (!btn) return;
      state.filter.type = btn.getAttribute('data-type') || '';
      if (state.mode !== 'edit') loadList();
    });

    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && state.mode === 'edit') {
        ev.preventDefault();
        cancelEdit();
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's' && state.mode === 'edit') {
        ev.preventDefault();
        $('editForm').requestSubmit();
        return;
      }
      var tag = (ev.target && ev.target.tagName || '').toLowerCase();
      if (ev.key === '/' && tag !== 'input' && tag !== 'textarea' && tag !== 'select') {
        ev.preventDefault();
        $('q').focus();
      }
    });
  }

  // ------------------------------------------------------------------ 启动
  bind();
  checkVersion();
  loadList();
})();
