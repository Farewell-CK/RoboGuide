'use strict';

// Server-only NAVI relay. Client credentials are streamed, never logged or persisted.
const http = require('node:http');
const https = require('node:https');
const tls = require('node:tls');
const { Transform } = require('node:stream');
const { observeAuthRequest } = require('./auth-trace.cjs');

const PROJECT = process.env.NAVI_SUPABASE_PROJECT;
if (!/^[a-z0-9]{20}$/.test(PROJECT || '')) {
  throw new Error('Set NAVI_SUPABASE_PROJECT to the Supabase project reference.');
}
const UPSTREAM = `${PROJECT}.supabase.co`;
const MAX_BODY = 64 * 1024 * 1024;
const bind = '127.0.0.1';

class ServerEgressAgent extends https.Agent {
  createConnection(options, callback) {
    // Establish the TLS connection before handing the socket to the request.
    // Fallback is safe here because no HTTP request has been transmitted yet.
    const socket = tls.connect({
      host: UPSTREAM, port: 443, servername: UPSTREAM, rejectUnauthorized: true,
    });
    const timer = setTimeout(() => socket.destroy(new Error('Direct TLS connection timed out')), 6000);
    const fallback = () => {
      clearTimeout(timer);
      socket.destroy();
      this.createProxyConnection(callback);
    };
    socket.once('error', fallback);
    socket.once('secureConnect', () => {
      clearTimeout(timer);
      socket.removeListener('error', fallback);
      callback(null, socket);
    });
  }

  createProxyConnection(callback) {
    let finished = false;
    const finish = (error, socket) => {
      if (finished) return;
      finished = true;
      callback(error, socket);
    };
    const connect = http.request({
      hostname: '127.0.0.1', port: 17997, method: 'CONNECT',
      path: `${UPSTREAM}:443`, headers: { host: `${UPSTREAM}:443` },
      agent: false,
    });
    connect.setTimeout(15000, () => connect.destroy(new Error('Proxy connection timed out')));
    connect.once('error', error => finish(error));
    connect.once('connect', (response, socket, head) => {
      connect.setTimeout(0);
      if (response.statusCode !== 200) {
        socket.destroy();
        finish(new Error('Local proxy refused the upstream connection'));
        return;
      }
      if (head.length) socket.unshift(head);
      const secureSocket = tls.connect({ socket, servername: UPSTREAM, rejectUnauthorized: true });
      secureSocket.setTimeout(15000, () => secureSocket.destroy(new Error('Upstream TLS timed out')));
      const earlyError = error => finish(error);
      secureSocket.once('error', earlyError);
      secureSocket.once('secureConnect', () => {
        secureSocket.setTimeout(0);
        secureSocket.removeListener('error', earlyError);
        finish(null, secureSocket);
      });
    });
    connect.end();
  }
}
const agent = new ServerEgressAgent({ keepAlive: true, maxSockets: 12, maxFreeSockets: 4 });

function headersWithoutHopByHop(headers) {
  const result = { ...headers };
  const nominated = String(result.connection || '').toLowerCase().split(',').map(value => value.trim());
  for (const key of [...nominated, 'connection', 'proxy-connection', 'keep-alive',
    'proxy-authorization', 'proxy-authenticate', 'te', 'trailer', 'transfer-encoding', 'upgrade']) {
    delete result[key];
  }
  return result;
}
function json(response, status, body) {
  if (response.destroyed || response.headersSent) return;
  response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  response.end(JSON.stringify(body));
}

function probe(response) {
  const request = https.request({ hostname: UPSTREAM, path: '/auth/v1/health',
    method: 'GET', agent, timeout: 20000 }, upstream => {
    upstream.resume();
    upstream.once('end', () => {
      // A 401 here is expected: this probe deliberately sends no API key.
      const ready = upstream.statusCode === 401;
      json(response, ready ? 200 : 502, { status: ready ? 'healthy' : 'unavailable',
        project: PROJECT, service: 'navi-database-relay', via: 'server-egress',
        upstream_status: upstream.statusCode });
    });
    upstream.once('error', () => json(response, 502, { status: 'unavailable' }));
  });
  request.once('timeout', () => request.destroy(new Error('Probe timed out')));
  request.once('error', () => json(response, 502, {
    status: 'unavailable', service: 'navi-database-relay', message: 'Check server egress connectivity.' }));
  request.end();
}

const server = http.createServer({ maxHeaderSize: 32768 }, (request, response) => {
  const authTrace = observeAuthRequest(request, response);
  if (request.url === '/relay-health' && request.method === 'GET') {
    probe(response);
    return;
  }
  // No arbitrary targets, management endpoints, or generic forward-proxy support.
  if (!/^\/(auth\/v1|rest\/v1|storage\/v1)(\/|\?|$)/.test(request.url || '') ||
      /^\/auth\/v1\/admin(?:\/|\?|$)/.test(request.url || '')) {
    json(response, 404, { message: 'This relay serves NAVI project APIs only.' });
    return;
  }
  if (!['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'].includes(request.method)) {
    json(response, 405, { message: 'Unsupported method.' });
    return;
  }
  if (Number(request.headers['content-length']) > MAX_BODY) {
    json(response, 413, { message: 'Upload exceeds the relay limit.' });
    request.resume();
    return;
  }
  const headers = headersWithoutHopByHop(request.headers);
  headers.host = UPSTREAM;
  delete headers.forwarded;
  for (const name of Object.keys(headers)) {
    if (name.startsWith('x-forwarded-')) delete headers[name];
  }
  const upstream = https.request({ hostname: UPSTREAM, port: 443, path: request.url,
    method: request.method, headers, agent, timeout: 180000 }, incoming => {
    authTrace?.observeUpstream(incoming);
    response.writeHead(incoming.statusCode, headersWithoutHopByHop(incoming.headers));
    incoming.pipe(response);
    incoming.once('error', () => response.destroy());
  });
  upstream.once('timeout', () => upstream.destroy(new Error('Upstream timed out')));
  upstream.once('error', error => {
    authTrace?.transportFailure(error.code);
    if (response.headersSent) response.destroy();
    else json(response, 502, { message: 'Database relay could not reach Supabase. Check server egress connectivity.' });
  });
  let size = 0;
  const limiter = new Transform({ transform(chunk, encoding, callback) {
    size += chunk.length;
    callback(size > MAX_BODY ? new Error('Upload limit exceeded') : null, chunk);
  } });
  limiter.once('error', () => {
    request.unpipe(limiter);
    upstream.destroy();
    json(response, 413, { message: 'Upload exceeds the relay limit.' });
    request.resume();
  });
  request.once('aborted', () => upstream.destroy());
  response.once('close', () => {
    if (!response.writableFinished) upstream.destroy();
  });
  request.pipe(limiter).pipe(upstream);
});
server.requestTimeout = 180000;
server.headersTimeout = 30000;
server.on('upgrade', (request, socket) => socket.end('HTTP/1.1 501 Not Implemented\r\nConnection: close\r\n\r\n'));
server.on('clientError', (error, socket) => socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n'));
server.on('error', error => {
  console.error(`Relay failed: ${error.code || 'startup error'}`);
  process.exit(1);
});
server.listen(18001, bind, () => console.log(`NAVI database relay ready on ${bind}:18001 (one project, through server egress)`));
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => {
  agent.destroy();
  server.close(() => process.exit(0));
});
