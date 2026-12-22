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

  function kindLabel(type) { return type === 'shortcut' ? '快捷操作' : '站点知识'; }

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
      ['站点知识', s.notes || 0, 'info'],
      ['快捷操作', s.shortcuts || 0, 'accent'],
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
      top.appendChild(el('span', 'card-title', item.title || '(无标题)'));
      card.appendChild(top);
      card.appendChild(el('div', 'card-site', item.site || '-'));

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
  function fillDetail(item) {
    var pill = $('dType');
    pill.textContent = kindLabel(item.type);
    pill.className = 'pill ' + item.type;
    $('dTitle').textContent = item.title || '(无标题)';
    $('dDisabled').hidden = !!item.enabled;
    $('dSite').textContent = item.site || '-';
    $('dId').textContent = item.id;

    var tagsBox = clear($('dTags'));
    if (item.tags && item.tags.length) {
      item.tags.forEach(function (tag) { tagsBox.appendChild(el('span', 'pill tag', '#' + tag)); });
    } else {
      tagsBox.appendChild(el('span', 'muted', '—'));
    }
    $('dUses').textContent = (item.use_count || 0) + ' 次';
    $('dLastUsed').textContent = fmtTime(item.last_used_at);
    $('dUpdated').textContent = fmtTime(item.updated_at);

    var content = (item.content || '').trim();
    $('dContentBlock').hidden = !content;
    $('dContent').textContent = content;

    var isShortcut = item.type === 'shortcut';
    $('dStepsBlock').hidden = !isShortcut;
    var stepsBox = clear($('dSteps'));
    var steps = item.steps || [];
    $('dStepCount').textContent = steps.length ? '(' + steps.length + ' 步)' : '';
    steps.forEach(function (step) {
      var li = document.createElement('li');
      li.appendChild(el('code', '', step));
      stepsBox.appendChild(li);
    });

    var params = item.params || [];
    $('dParams').hidden = !params.length;
    $('dParams').textContent = params.length
      ? '参数：' + params.map(function (p) { return '--var ' + p + '=值'; }).join(' ')
      : '';

    $('dCmd').textContent = 'python main.py mem show ' + item.id;
    $('dRunRow').hidden = !isShortcut;
    if (isShortcut) {
      var runCmd = 'python main.py mem run ' + item.id;
      params.forEach(function (p) { runCmd += ' --var ' + p + '=...'; });
      $('dRunCmd').textContent = runCmd;
    }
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
    var isShortcut = $('fType').value === 'shortcut';
    $('fStepsField').hidden = !isShortcut;
    $('fSteps').required = isShortcut;
  }

  function fillForm(item) {
    $('formTitle').textContent = item ? ('编辑记忆  ' + item.id) : '新建记忆';
    $('fSite').value = item ? (item.site || '') : (state.filter.site || '');
    $('fTitle').value = item ? (item.title || '') : '';
    $('fType').value = item ? (item.type || 'note') : (state.filter.type || 'note');
    $('fTags').value = item ? (item.tags || []).join(', ') : (state.filter.tag || '');
    $('fEnabled').checked = item ? !!item.enabled : true;
    $('fContent').value = item ? (item.content || '') : '';
    $('fSteps').value = item ? (item.steps || []).join('\n') : '';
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

  function submitForm(ev) {
    if (ev) ev.preventDefault();
    var site = $('fSite').value.trim();
    var title = $('fTitle').value.trim();
    var type = $('fType').value;
    var content = $('fContent').value;
    var tags = $('fTags').value.split(/[,，]/).map(function (s) { return s.trim(); })
      .filter(function (s) { return !!s; });
    var steps = $('fSteps').value.split(/\r?\n/).map(function (s) { return s.trim(); })
      .filter(function (s) { return !!s && s.charAt(0) !== '#'; });
    var enabled = $('fEnabled').checked;

    if (!site) { showFormError('请填写站点（例如 example.com）'); $('fSite').focus(); return; }
    if (!title) { showFormError('请填写标题'); $('fTitle').focus(); return; }
    if (type === 'shortcut' && !steps.length) {
      showFormError('快捷操作至少需要一条步骤（每行一条 DOMate 命令）');
      $('fSteps').focus();
      return;
    }
    var payload = { site: site, title: title, type: type, content: content, tags: tags, enabled: enabled };
    if (type === 'shortcut') payload.steps = steps;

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
      toast('已保存：' + saved.title, 'ok');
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
    if (!window.confirm('确定删除「' + item.title + '」？此操作不可撤销。')) return;
    api('/api/memories/' + encodeURIComponent(item.id), { method: 'DELETE' }).then(function () {
      toast('已删除：' + item.title, 'ok');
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
      toast((item.enabled ? '已禁用：' : '已启用：') + item.title, 'ok');
      return loadList();
    }).catch(function (err) {
      toast('操作失败：' + err.message, 'err');
    });
  }

  // ------------------------------------------------------------------ 加载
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
    $('copyRunBtn').addEventListener('click', function () { copyText($('dRunCmd').textContent); });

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
  loadList();
})();
