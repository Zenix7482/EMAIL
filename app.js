const byId = id => document.getElementById(id);
let account = null;

function status(id, message = '', error = false) {
  const node = byId(id);
  node.textContent = message;
  node.dataset.error = String(error);
}

async function request(action, auth, fields = {}) {
  let response;
  let result;
  try {
    response = await fetch('/api/mail', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Mail-Request': '1' },
      cache: 'no-store',
      credentials: 'omit',
      redirect: 'error',
      body: JSON.stringify({ action, ...auth, ...fields })
    });
    result = await response.json();
  } catch {
    const message = action === 'send'
      ? 'Нет подтверждения отправки. Проверьте «Отправленные» в Gmail перед повтором.'
      : 'Нет связи с приложением. Попробуйте ещё раз.';
    throw new Error(message);
  }
  if (!response.ok) throw new Error(result.error || 'Запрос не выполнен.');
  return result;
}

function showMessage(message) {
  byId('empty').hidden = Boolean(message);
  byId('message').hidden = !message;
  byId('message-subject').textContent = message ? message.subject || 'Без темы' : '';
  byId('message-sender').textContent = message?.from || '';
  const date = new Date(message?.date || '');
  byId('message-date').textContent = Number.isNaN(date.getTime())
    ? message?.date || ''
    : date.toLocaleString('ru-RU');
  byId('message-body').textContent = message?.body || '';
}

function logout() {
  account = null;
  byId('login').reset();
  byId('compose').reset();
  byId('account').textContent = '';
  showMessage(null);
  status('login-status');
  status('send-status');
  status('inbox-status');
  byId('mail').hidden = byId('logout').hidden = true;
  byId('login-card').hidden = false;
}

byId('login').addEventListener('submit', async event => {
  event.preventDefault();
  const auth = { user: byId('user').value.trim(), password: byId('password').value };
  byId('password').value = '';
  byId('connect').disabled = true;
  status('login-status', 'Подключаю Gmail…');
  try {
    const result = await request('latest', auth);
    account = auth;
    byId('account').textContent = auth.user;
    showMessage(result.message);
    byId('login-card').hidden = true;
    byId('mail').hidden = byId('logout').hidden = false;
    status('login-status');
    byId('refresh').focus();
  } catch (error) {
    status('login-status', error.message, true);
    byId('password').focus();
  } finally {
    byId('connect').disabled = false;
  }
});

async function refresh() {
  if (!account || byId('refresh').disabled) return;
  const auth = account;
  byId('refresh').disabled = true;
  status('inbox-status', 'Проверяю входящие…');
  try {
    const result = await request('latest', auth);
    if (account !== auth) return;
    showMessage(result.message);
    status('inbox-status');
  } catch (error) {
    if (account === auth) status('inbox-status', error.message, true);
  } finally {
    byId('refresh').disabled = false;
  }
}

byId('compose').addEventListener('submit', async event => {
  event.preventDefault();
  if (!account) return;
  const auth = account;
  const fields = {
    to: byId('recipient').value.trim(),
    subject: byId('subject').value,
    body: byId('body').value
  };
  const controls = byId('compose').querySelectorAll('input, textarea, button');
  for (const control of controls) control.disabled = true;
  status('send-status', 'Отправляю…');
  try {
    await request('send', auth, fields);
    if (account !== auth) return;
    event.target.reset();
    status('send-status', 'Письмо отправлено.');
    refresh();
  } catch (error) {
    if (account === auth) status('send-status', error.message, true);
  } finally {
    for (const control of controls) control.disabled = false;
  }
});

byId('refresh').addEventListener('click', refresh);
byId('logout').addEventListener('click', () => {
  logout();
  byId('user').focus();
});
window.addEventListener('pageshow', event => {
  if (event.persisted) logout();
});

if (window.isSecureContext) {
  byId('connect').disabled = false;
} else {
  status('login-status', 'Откройте приложение по HTTPS.', true);
}
