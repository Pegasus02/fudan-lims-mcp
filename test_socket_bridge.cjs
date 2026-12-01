'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const socketIO = require('socket.io');
const { reserve } = require('./socket_bridge.cjs');

test('real EIO3 server: rotating cookies, one connection/event, heartbeat and correlated reply', async () => {
  const server = http.createServer();
  const io = socketIO(server, { path: '/socket.iov2', pingInterval: 60, pingTimeout: 1500 });
  let connects = 0;
  let emitted = 0;
  const observedCookies = [];
  server.prependListener('request', (req, res) => {
    observedCookies.push(req.headers.cookie || '');
    const writeHead = res.writeHead;
    res.writeHead = function(status, headers) {
      headers = { ...headers };
      if (!new URL(req.url, 'http://localhost').searchParams.has('sid')) {
        headers['Set-Cookie'] = [...[headers['Set-Cookie'] || []].flat(), 'route=backend-two; Path=/socket.iov2; HttpOnly'];
      }
      return writeHead.call(this, status, headers);
    };
  });
  io.on('connection', socket => {
    connects++;
    assert.equal(socket.handshake.query.ticket, 'a+b/c==');
    assert.equal(socket.handshake.query.userName, '测试用户');
    socket.on('yiqikong-reserv', data => {
      emitted++;
      assert.equal(data.ticket, 'event-ticket');
      socket.emit('yiqikong-reserv-reback', { uuid: 'other-request', success: true });
      setTimeout(() => socket.emit('yiqikong-reserv-reback', { uuid: 'test-request', success: true }), 250);
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const result = await reserve({
      origin: `http://127.0.0.1:${server.address().port}`, path: '/socket.iov2',
      query: { userName: '测试用户', ticket: 'a+b/c==' },
      ticket: 'event-ticket', form: JSON.stringify({ uuid: 'test-request' }),
      cookies: [{ key: 'session', value: 'initial', domain: '127.0.0.1', hostOnly: true, path: '/' }],
      timeoutMs: 3000,
    });
    assert.equal(result.error, undefined);
    assert.equal(result.reply.uuid, 'test-request');
    assert.equal(connects, 1);
    assert.equal(emitted, 1);
    assert.match(observedCookies[0], /session=initial/);
    assert.ok(observedCookies.slice(1).some(c => c.includes('route=backend-two')));
    assert.ok(result.cookies.some(c => c.setCookie.some(v => v.includes('route=backend-two'))));
    assert.ok(result.trace.some(e => e.event === 'ping'));
    assert.ok(result.trace.some(e => e.event === 'pong'));
    assert.ok(result.trace.some(e => e.event === 'ignored_unrelated_reply'));
    const diagnostic = JSON.stringify(result.trace);
    for (const secret of ['initial', 'a+b/c==', 'event-ticket', 'backend-two']) assert.ok(!diagnostic.includes(secret));
  } finally {
    await new Promise(resolve => io.close(resolve));
  }
});

test('timeout does not reconnect or repeat a reservation', async () => {
  const server = http.createServer();
  const io = socketIO(server, { path: '/socket.iov2' });
  let emits = 0;
  io.on('connection', socket => socket.on('yiqikong-reserv', () => { emits++; }));
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const result = await reserve({ origin: `http://127.0.0.1:${server.address().port}`,
      path: '/socket.iov2', query: {}, ticket: 'ticket', form: '{"uuid":"test"}', timeoutMs: 150 });
    assert.match(result.error, /结果待核实/);
    assert.equal(emits, 1);
  } finally { await new Promise(resolve => io.close(resolve)); }
});

test('HTTP proxy forwards Engine.IO polling with cookies and one reservation event', async () => {
  const server = http.createServer();
  const io = socketIO(server, { path: '/socket.iov2', pingInterval: 60, pingTimeout: 1500 });
  let connects = 0;
  let emitted = 0;
  const backendCookies = [];
  server.prependListener('request', (req, res) => {
    backendCookies.push(req.headers.cookie || '');
  });
  io.on('connection', socket => {
    connects++;
    socket.on('yiqikong-reserv', data => {
      emitted++;
      assert.equal(data.ticket, 'event-ticket');
      socket.emit('yiqikong-reserv-reback', { uuid: 'test-request', success: true, component_id: '99' });
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const backendPort = server.address().port;
  const seenProxyUrls = [];
  const proxy = http.createServer((req, res) => {
    seenProxyUrls.push(req.url);
    let target;
    try { target = new URL(req.url); } catch (err) {
      res.statusCode = 400;
      res.end('absolute URL required');
      return;
    }
    assert.equal(target.hostname, '127.0.0.1');
    assert.equal(target.port, String(backendPort));
    const headers = { ...req.headers, host: target.host };
    const upstream = http.request({
      hostname: target.hostname, port: target.port,
      path: target.pathname + target.search, method: req.method, headers,
    }, pres => {
      res.writeHead(pres.statusCode, pres.headers);
      pres.pipe(res);
    });
    upstream.on('error', err => {
      res.statusCode = 502;
      res.end(String(err));
    });
    req.pipe(upstream);
  });
  await new Promise(resolve => proxy.listen(0, '127.0.0.1', resolve));
  try {
    const result = await reserve({
      origin: `http://127.0.0.1:${backendPort}`, path: '/socket.iov2',
      proxy: `http://127.0.0.1:${proxy.address().port}`,
      query: { userName: '测试用户', ticket: 'a+b/c==' },
      ticket: 'event-ticket', form: JSON.stringify({ uuid: 'test-request' }),
      cookies: [{ key: 'session', value: 'initial', domain: '127.0.0.1', hostOnly: true, path: '/' }],
      timeoutMs: 3000,
    });
    assert.equal(result.error, undefined);
    assert.equal(result.reply.uuid, 'test-request');
    assert.equal(result.reply.component_id, '99');
    assert.equal(connects, 1);
    assert.equal(emitted, 1);
    assert.ok(seenProxyUrls.length > 0);
    assert.ok(seenProxyUrls.every(u => u.startsWith(`http://127.0.0.1:${backendPort}/`)));
    assert.match(backendCookies[0], /session=initial/);
    assert.ok(result.trace.some(e => e.event === 'proxy'));
    const diagnostic = JSON.stringify(result.trace);
    for (const secret of ['initial', 'a+b/c==', 'event-ticket']) assert.ok(!diagnostic.includes(secret));
  } finally {
    await new Promise(resolve => io.close(resolve));
    await new Promise(resolve => proxy.close(resolve));
  }
});

