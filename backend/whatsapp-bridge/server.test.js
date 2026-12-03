const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createBridge } = require('./server');

async function fixture(t, mode = 'live') {
  let sent = 0;
  const socket = { ev: new EventEmitter(), user: { id: '918650629360:1@s.whatsapp.net', name: 'Demo' },
    sendMessage: async () => { sent++; return { key: { id: 'real-id' } }; }, end() {} };
  const bridge = await createBridge({ mode, baileys: {
    default: () => socket, Browsers: { ubuntu: () => ['test', 'Chrome', '1'] },
    useMultiFileAuthState: async () => ({ state: {}, saveCreds() {} }),
    DisconnectReason: { loggedOut: 401, restartRequired: 515 },
  } });
  const server = bridge.app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  t.after(() => { bridge.close(); server.closeAllConnections(); server.close(); });
  const base = 'http://127.0.0.1:' + server.address().port;
  const post = (path, body) => fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  await bridge.connect();
  return { socket, post, sent: () => sent, status: async () => (await fetch(base + '/status')).json() };
}
const payload = { phone: '+917060200849', message: 'Demo notice' };
test('sandbox bridge blocks sends even with a connected socket', async t => {
  const f = await fixture(t, 'sandbox');
  f.socket.ev.emit('connection.update', { connection: 'open' });
  assert.equal((await f.post('/send', payload)).status, 403);
  assert.equal(f.sent(), 0);
});
test('socket must confirm connection, never invent sent results', async t => {
  const f = await fixture(t);
  assert.equal((await f.status()).connected, false);
  assert.equal((await f.post('/send', payload)).status, 409);
  assert.equal(f.sent(), 0);
  f.socket.ev.emit('connection.update', { connection: 'open' });
  assert.equal((await f.status()).connected, true);
  const sent = await (await f.post('/send', payload)).json();
  assert.equal(sent.status, 'sent');
  assert.equal(sent.message_id, 'real-id');
  f.socket.sendMessage = async () => { throw Error('provider down'); };
  const failed = await f.post('/send', payload);
  assert.equal(failed.status, 502);
  assert.equal((await failed.json()).success, false);
});
test('wrong sender and unconfigured recipients cannot send', async t => {
  const f = await fixture(t);
  f.socket.user.id = '919999999999@s.whatsapp.net';
  f.socket.ev.emit('connection.update', { connection: 'open' });
  assert.equal((await f.post('/send', payload)).status, 403);
  assert.equal((await f.post('/send', { ...payload, phone: '+919999999999' })).status, 400);
  assert.equal(f.sent(), 0);
});
test('QR derives from an actual transport event and is cleared on connect', async t => {
  const f = await fixture(t);
  f.socket.ev.emit('connection.update', { qr: 'fixture-whatsapp-qr' });
  for (let i = 0; i < 30 && !(await f.status()).qr_code; i++) await new Promise(resolve => setTimeout(resolve, 10));
  assert.match((await f.status()).qr_code, /^data:image\/png;base64,/);
  f.socket.ev.emit('connection.update', { connection: 'open' });
  assert.equal((await f.status()).qr_code, null);
});

test('POST /send suppresses unrequested second QR, sends 1 image+caption when requested, and enforces idempotency', async t => {
  let calls = [];
  const socket = {
    ev: new EventEmitter(),
    user: { id: '918650629360:1@s.whatsapp.net', name: 'Demo' },
    sendMessage: async (jid, payload) => {
      calls.push({ jid, payload });
      return { key: { id: 'msg-' + calls.length } };
    },
    end() {},
  };
  const bridge = await createBridge({
    mode: 'live',
    baileys: {
      default: () => socket,
      Browsers: { ubuntu: () => ['test', 'Chrome', '1'] },
      useMultiFileAuthState: async () => ({ state: {}, saveCreds() {} }),
      DisconnectReason: { loggedOut: 401, restartRequired: 515 },
    },
  });
  const server = bridge.app.listen(0, '127.0.0.1');
  await new Promise(resolve => server.once('listening', resolve));
  t.after(() => { bridge.close(); server.closeAllConnections(); server.close(); });
  const base = 'http://127.0.0.1:' + server.address().port;
  await bridge.connect();
  socket.ev.emit('connection.update', { connection: 'open' });

  // Message containing payment link must NOT emit a 2nd unrequested QR image
  const r1 = await fetch(base + '/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      phone: '+917060200849',
      message: 'Verified link: https://pay.repayx.ai/inv/385057',
      idempotency_key: 'idem-text-1',
    }),
  });
  const d1 = await r1.json();
  assert.equal(d1.success, true);
  assert.equal(d1.qr_sent, false);
  assert.equal(calls.length, 1);
  assert.ok(calls[0].payload.text);

  // Repeating the same idempotency_key must NOT call socket.sendMessage again
  const rDup = await fetch(base + '/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      phone: '+917060200849',
      message: 'Verified link: https://pay.repayx.ai/inv/385057',
      idempotency_key: 'idem-text-1',
    }),
  });
  const dDup = await rDup.json();
  assert.equal(dDup.duplicate, true);
  assert.equal(dDup.message_id, 'msg-1');
  assert.equal(calls.length, 1);

  // Reconciliation status endpoint returns accepted state
  const st = await (await fetch(base + '/send/status/idem-text-1')).json();
  assert.equal(st.found, true);
  assert.equal(st.provider_id, 'msg-1');

  // Explicit QR request sends ONE media+caption message (not 2 separate messages)
  const rQr = await fetch(base + '/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      phone: '+917060200849',
      message: 'Verified QR for ₹8,500.00',
      send_qr: true,
      upi_uri: 'upi://pay?pa=repayx@icici&pn=RepayX&am=8500.00&cu=INR',
      idempotency_key: 'idem-qr-1',
    }),
  });
  const dQr = await rQr.json();
  assert.equal(dQr.qr_sent, true);
  assert.equal(calls.length, 2);
  assert.ok(Buffer.isBuffer(calls[1].payload.image));
  assert.equal(calls[1].payload.caption, 'Verified QR for ₹8,500.00');
});

test('messages.upsert forwards message_id, ignores fromMe, and never double-sends when backend dispatches', async t => {
  const http = require('node:http');
  const receivedHooks = [];
  const hookServer = http.createServer((req, res) => {
    let raw = '';
    req.on('data', chunk => { raw += chunk; });
    req.on('end', () => {
      receivedHooks.push(JSON.parse(raw));
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ success: true, dispatched_by_backend: true, auto_reply: true, reply_text: 'Ack' }));
    });
  });
  await new Promise(resolve => hookServer.listen(0, '127.0.0.1', resolve));
  const hookUrl = 'http://127.0.0.1:' + hookServer.address().port + '/webhook';

  let sentCount = 0;
  const socket = {
    ev: new EventEmitter(),
    user: { id: '918650629360:1@s.whatsapp.net', name: 'Demo' },
    sendMessage: async () => { sentCount++; return { key: { id: 'should-not-send' } }; },
    end() {},
  };
  const bridge = await createBridge({
    mode: 'live',
    webhookUrl: hookUrl,
    baileys: {
      default: () => socket,
      Browsers: { ubuntu: () => ['test', 'Chrome', '1'] },
      useMultiFileAuthState: async () => ({ state: {}, saveCreds() {} }),
      DisconnectReason: { loggedOut: 401, restartRequired: 515 },
    },
  });
  await bridge.connect();
  socket.ev.emit('connection.update', { connection: 'open' });
  t.after(() => { bridge.close(); hookServer.closeAllConnections(); hookServer.close(); });

  socket.ev.emit('messages.upsert', {
    type: 'notify',
    messages: [
      { key: { id: 'wamid-from-me', fromMe: true, remoteJid: '917060200849@s.whatsapp.net' }, message: { conversation: 'Hi' } },
      { key: { id: 'wamid-cust-1', fromMe: false, remoteJid: '917060200849@s.whatsapp.net' }, message: { conversation: 'Ok' }, messageTimestamp: 1796280000 },
    ],
  });
  await new Promise(resolve => setTimeout(resolve, 150));

  assert.equal(receivedHooks.length, 1);
  assert.equal(receivedHooks[0].message_id, 'wamid-cust-1');
  assert.equal(receivedHooks[0].phone, '+917060200849');
  assert.equal(receivedHooks[0].account_phone, '+918650629360');
  assert.equal(sentCount, 0); // bridge did not emit a duplicate send
});
