'use strict';

// Private stdin/stdout bridge. No page scripts are executed and no credentials
// appear in arguments, files, errors, or the diagnostic trace.
const http = require('node:http');
const https = require('node:https');
const io = require('socket.io-client');
const { CookieJar, Cookie } = require('tough-cookie');

async function reserve(input) {
  const origin = new URL(input.origin);
  if (!['https:', 'http:'].includes(origin.protocol)) throw new Error('invalid origin');
  const jar = new CookieJar();
  const updates = [];
  const trace = [];
  for (const item of input.cookies || []) {
    const cookie = new Cookie({
      key: item.key, value: item.value, path: item.path || '/', secure: item.secure,
      httpOnly: item.httpOnly,
      domain: item.hostOnly ? undefined : item.domain,
      expires: item.expires == null ? 'Infinity' : new Date(item.expires * 1000),
    });
    const scheme = item.secure ? 'https:' : origin.protocol;
    jar.setCookieSync(cookie.toString(), `${scheme}//${item.domain}${cookie.path}`);
  }
  const Agent = origin.protocol === 'https:' ? https.Agent : http.Agent;
  class SessionAgent extends Agent {
    addRequest(req, options) {
      const host = options.hostname || options.host;
      const port = String(options.port || (origin.protocol === 'https:' ? 443 : 80));
      const expectedPort = origin.port || (origin.protocol === 'https:' ? '443' : '80');
      if (host !== origin.hostname || port !== expectedPort) throw new Error('origin mismatch');
      const url = new URL(options.path, origin).href;
      req.removeHeader('Cookie');
      const cookies = jar.getCookieStringSync(url);
      if (cookies) req.setHeader('Cookie', cookies);
      trace.push({ event: 'http', method: req.method });
      req.prependOnceListener('response', res => {
        const setCookie = res.headers['set-cookie'] || [];
        for (const cookie of setCookie) jar.setCookieSync(cookie, url, { ignoreError: true });
        if (setCookie.length) updates.push({ url, setCookie });
        trace.push({ event: 'response', status: res.statusCode, cookiesUpdated: setCookie.length });
        // The legacy XHR library follows redirects without carrying our agent.
        // Reject them instead of risking credentials or losing the shared jar.
        if (res.statusCode >= 300 && res.statusCode < 400) {
          res.statusCode = 502;
          delete res.headers.location;
        }
      });
      return super.addRequest(req, options);
    }
  }
  const agent = new SessionAgent({ keepAlive: true });
  return new Promise(resolve => {
    let emitted = false;
    let finished = false;
    const socket = io(origin.origin, {
      path: input.path, query: input.query,
      autoConnect: false, forceNew: true, reconnection: false,
      transports: ['polling'], upgrade: false, agent,
      extraHeaders: input.headers || {}, rejectUnauthorized: true,
      timeout: 15000, requestTimeout: 35000,
    });
    const finish = result => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      socket.disconnect();
      agent.destroy();
      resolve({ ...result, cookies: updates, trace });
    };
    const timer = setTimeout(() => finish({
      error: emitted ? '预约回执超时，结果待核实；请先查询排期再重试' : '预约通道连接超时，未发送预约事件',
    }), input.timeoutMs || 55000);
    socket.on('connect', () => {
      trace.push({ event: 'connect' });
      if (emitted) return;
      emitted = true;
      trace.push({ event: 'emit', name: 'yiqikong-reserv' });
      socket.emit('yiqikong-reserv', { form: input.form, ticket: input.ticket });
    });
    socket.on('yiqikong-reserv-reback', reply => {
      const expected = JSON.parse(input.form).uuid;
      if (!reply || typeof reply !== 'object' || Array.isArray(reply)) {
        finish({ error: '预约回执格式无效，结果待核实' });
      } else if (reply.uuid && reply.uuid !== expected) {
        trace.push({ event: 'ignored_unrelated_reply' });
      } else {
        trace.push({ event: 'reply', success: Boolean(reply.success) });
        finish({ reply });
      }
    });
    for (const event of ['connect_error', 'connect_timeout', 'error']) {
      socket.on(event, () => finish({ error: emitted
        ? '预约通道异常，结果待核实；请先查询排期再重试'
        : '预约通道连接失败，未发送预约事件' }));
    }
    socket.on('disconnect', () => {
      if (!finished) finish({ error: emitted ? '回执前连接断开，预约结果待核实' : '预约通道已断开，未发送预约事件' });
    });
    socket.connect();
    socket.io.engine.on('ping', () => trace.push({ event: 'ping' }));
    socket.io.engine.on('pong', () => trace.push({ event: 'pong' }));
  });
}

module.exports = { reserve };
if (require.main === module) {
  let input = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', chunk => { input += chunk; });
  process.stdin.on('end', async () => {
    try {
      const result = await reserve(JSON.parse(input));
      process.stdout.write(JSON.stringify(result), () => process.exit(0));
    } catch (_) {
      process.stdout.write(JSON.stringify({ error: 'Socket.IO 配置或运行异常，预约结果待核实' }), () => process.exit(0));
    }
  });
}
