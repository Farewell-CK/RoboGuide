'use strict';
// The HTTPS tunnel forwards only to this loopback listener. The URL prefix is
// a 256-bit bearer credential for the existing APK; never log request paths.
const http = require('node:http');
const crypto = require('node:crypto');
const fs = require('node:fs');
const { Transform } = require('node:stream');

function createGateway(config) {
  if (!/^[a-f0-9]{64}$/.test(config.token)) throw new Error('Invalid gateway credential');
  for (const base of [config.vision, config.database]) {
    const uri = new URL(base);
    if (uri.protocol !== 'http:' || uri.username || uri.password || uri.pathname !== '/' ||
        !/^(127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+)$/.test(uri.hostname)) {
      throw new Error('Only configured local NAVI backends are allowed');
    }
  }
  const agent = new http.Agent({ keepAlive: true, maxSockets: 6 });
  let active = 0;
  let tokens = 12;
  let refill = Date.now();
  const reply = (res, status, message) => {
    if (res.headersSent || res.destroyed) return;
    res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' });
    res.end(JSON.stringify({ message }));
  };
  const strip = original => {
    const headers = { ...original };
    const connection = String(headers.connection || '').toLowerCase().split(',').map(s => s.trim());
    for (const key of [...connection, 'host', 'connection', 'proxy-connection', 'keep-alive',
      'proxy-authorization', 'proxy-authenticate', 'te', 'trailer', 'transfer-encoding', 'upgrade',
      'forwarded', 'referer', 'cookie', 'set-cookie']) delete headers[key];
    for (const key of Object.keys(headers)) {
      if (key.startsWith('x-forwarded-') || key.startsWith('cf-')) delete headers[key];
    }
    return headers;
  };
  const server = http.createServer({ maxHeaderSize: 32768 }, (req, res) => {
    // Check raw path before URL normalization to reject traversal/encoded routes.
    const match = /^\/access\/([a-f0-9]{64})\/(vision|database)(\/[^?]*)(\?.*)?$/.exec(req.url || '');
    if (!match || !crypto.timingSafeEqual(Buffer.from(match[1]), Buffer.from(config.token))) {
      reply(res, 404, 'Not found'); req.resume(); return;
    }
    const [, , kind, path, query = ''] = match;
    let decodedPath;
    try { decodedPath = decodeURIComponent(path); } catch { decodedPath = null; }
    if (decodedPath === null || /%2f|%5c/i.test(path) || /[%\\\x00-\x1f\x7f]|\/\//.test(decodedPath) ||
        decodedPath.split('/').some(s => s === '..' || s === '.')) {
      reply(res, 404, 'Not found'); req.resume(); return;
    }
    const visionRoute = (req.method === 'GET' && ['/health', '/obstacles/health'].includes(path)) ||
      (req.method === 'POST' && ['/encode', '/encode/navigation', '/encode/preprocessed', '/obstacles/analyze'].includes(path));
    const databaseRoute = ((req.method === 'GET' && path === '/relay-health') || /^\/(auth\/v1|rest\/v1|storage\/v1)(\/|$)/.test(path)) &&
      !/^\/auth\/v1\/admin(\/|$)/.test(path) &&
      ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'].includes(req.method);
    if ((kind === 'vision' && !visionRoute) || (kind === 'database' && !databaseRoute)) {
      reply(res, 404, 'Not found'); req.resume(); return;
    }
    const now = Date.now();
    tokens = Math.min(12, tokens + (now - refill) * 0.006); refill = now;
    if (active >= 6 || tokens < 1) { reply(res, 429, 'Retry later'); req.resume(); return; }
    tokens--;
    const limit = kind === 'vision' ? 12 * 1024 * 1024 : 64 * 1024 * 1024;
    if (Number(req.headers['content-length']) > limit) {
      reply(res, 413, 'Upload too large'); req.resume(); return;
    }
    active++;
    let released = false;
    const release = () => { if (!released) { released = true; active--; } };
    const base = new URL(kind === 'vision' ? config.vision : config.database);
    const upstream = http.request({ hostname: base.hostname, port: base.port,
      method: req.method, path: path + query, headers: strip(req.headers), agent,
      timeout: kind === 'vision' ? 45000 : 180000 }, incoming => {
      const headers = strip(incoming.headers);
      headers['cache-control'] = 'no-store';
      headers['referrer-policy'] = 'no-referrer';
      res.writeHead(incoming.statusCode, headers);
      incoming.pipe(res);
      incoming.once('error', () => res.destroy());
    });
    upstream.once('timeout', () => upstream.destroy(new Error('timeout')));
    upstream.once('error', () => { release(); reply(res, 502, 'NAVI backend unavailable'); });
    let bytes = 0;
    const limiter = new Transform({ transform(chunk, encoding, done) {
      bytes += chunk.length;
      done(bytes > limit ? new Error('limit') : null, bytes > limit ? undefined : chunk);
    } });
    limiter.once('error', () => {
      req.unpipe(limiter); reply(res, 413, 'Upload too large'); upstream.destroy(); req.resume();
    });
    req.once('aborted', () => upstream.destroy());
    res.once('close', () => { release(); if (!res.writableFinished) upstream.destroy(); });
    req.pipe(limiter).pipe(upstream);
  });
  server.headersTimeout = 30000;
  server.requestTimeout = 180000;
  server.on('upgrade', (_req, socket) => socket.end('HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n'));
  server.on('clientError', (_error, socket) => socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n'));
  server.once('close', () => agent.destroy());
  return server;
}
module.exports = { createGateway };
if (require.main === module) {
  const config = JSON.parse(fs.readFileSync(process.argv[2], 'utf8').replace(/^\uFEFF/, ''));
  const server = createGateway(config);
  server.on('error', error => { console.error('Gateway failed:', error.code); process.exit(1); });
  server.listen(19000, '127.0.0.1', () => console.log('Protected NAVI gateway ready on loopback:19000'));
  for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => server.close(() => process.exit(0)));
}
