// 弹窗：展示连接状态，提供重连与设置入口
'use strict';

const $ = (id) => document.getElementById(id);
const t = (key, fallback) => chrome.i18n.getMessage(key) || fallback;

function localize() {
    document.querySelectorAll('[data-i18n]').forEach((el) => {
        el.textContent = t(el.dataset.i18n, el.textContent);
    });
}

async function refresh() {
    const settings = await chrome.storage.local.get({ host: '127.0.0.1', port: 8765, clientId: '' });
    $('server').textContent = settings.host + ':' + settings.port;
    $('cid').textContent = settings.clientId || '-';

    chrome.runtime.sendMessage({ type: 'domate-control', action: 'status' }, (resp) => {
        void chrome.runtime.lastError;
        const data = (resp && resp.data) || { connected: false };
        $('dot').className = 'dot' + (data.connected ? ' on' : '');
        $('state').textContent = data.connected
            ? t('popupConnected', '已连接')
            : t('popupDisconnected', '未连接');
        $('ver').textContent = data.version || '-';
        $('hint').textContent = data.connected
            ? t('popupHintConnected', '终端里执行：python main.py tab list')
            : t('popupHintDisconnected', '先启动本地服务：python main.py serve，然后点重新连接');
    });
}

$('reconnect').addEventListener('click', () => {
    $('state').textContent = t('popupConnecting', '连接中…');
    chrome.runtime.sendMessage({ type: 'domate-control', action: 'reconnect' }, () => {
        void chrome.runtime.lastError;
        setTimeout(refresh, 600);
    });
});

$('options').addEventListener('click', () => chrome.runtime.openOptionsPage());

localize();
refresh();
