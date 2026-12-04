'use strict';
const assert = require('node:assert/strict');
const http = require('node:http');
const { once } = require('node:events');
const { createGateway } = require('./gateway.cjs');
(async () => {
  let seen;
  const origin = http.createServer((req, res) => {
    seen = { path: req.url, auth: req.headers.authorization, cookie: req.headers.cookie, method: req.method };
    res.setHeader('content-type', 'application/json'); res.end('{"status":"healthy"}');
  });
  origin.listen(0, '127.0.0.1'); await once(origin, 'listening');
  const base = `http://127.0.0.1:${origin.address().port}/`;
  const token = 'a'.repeat(64);
  const gateway = createGateway({ token, vision: base, database: base });
  gateway.listen(0, '127.0.0.1'); await once(gateway, 'listening');
  const url = `http://127.0.0.1:${gateway.address().port}`;
  try {
    assert.equal((await fetch(url + '/health')).status, 404);
    assert.equal((await fetch(url + `/access/${'b'.repeat(64)}/vision/health`)).status, 404);
    assert.equal((await fetch(url + `/access/${token}/vision/health`)).status, 200);
    assert.equal((await fetch(url + `/access/${token}/vision/detect/people`)).status, 404);
    assert.equal((await fetch(url + `/access/${token}/database/auth/v1/admin/users`)).status, 404);
    assert.equal((await fetch(url + `/access/${token}/database/other/api`)).status, 404);
    const response = await fetch(url + `/access/${token}/database/rest/v1/maps?select=id`, {
      headers: { authorization: 'Bearer test-only', cookie: 'should-not-forward' },
    });
    assert.equal(response.status, 200);
    assert.deepEqual(seen, { path: '/rest/v1/maps?select=id', auth: 'Bearer test-only', cookie: undefined, method: 'GET' });
    const vision = await fetch(url + `/access/${token}/vision/encode/navigation`, { method: 'POST', body: 'test' });
    assert.equal(vision.status, 200);
    assert.equal(seen.path, '/encode/navigation');
    assert.equal((await fetch(url + `/access/${token}/vision/obstacles/health`)).status, 200);
    assert.equal(seen.path, '/obstacles/health');
    const obstacle = await fetch(url + `/access/${token}/vision/obstacles/analyze`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: '{"image":"test-only"}',
    });
    assert.equal(obstacle.status, 200);
    assert.equal(seen.path, '/obstacles/analyze');
    assert.equal(seen.method, 'POST');
    const lastAllowed = seen;
    for (const [method, path] of [['GET', '/obstacles/analyze'], ['POST', '/obstacles/health'],
      ['POST', '/obstacles/admin'], ['POST', '/obstacles/analyze/extra']]) {
      assert.equal((await fetch(url + `/access/${token}/vision${path}`, { method })).status, 404);
      assert.equal(seen, lastAllowed, 'Unsupported obstacle route must not reach the backend');
    }
    assert.equal((await fetch(url + `/access/${token}/database/relay-health`)).status, 200);
    const encoded = '/storage/v1/object/maps/%E5%8A%9E%E5%85%AC%E5%AE%A4.jpg';
    assert.equal((await fetch(url + `/access/${token}/database${encoded}`)).status, 200);
    assert.equal(seen.path, encoded);
    assert.equal((await fetch(url + `/access/${token}/database/rest/v1/%2Fadmin`)).status, 404);
    console.log('PASS: access credential, route isolation, admin rejection, auth forwarding, query preservation, vision and obstacle forwarding');
  } finally {
    gateway.close(); gateway.closeAllConnections(); origin.close(); origin.closeAllConnections();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
