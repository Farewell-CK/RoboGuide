'use strict';
const { createHash, randomBytes } = require('node:crypto');

function observeAuthRequest(request, response, write = row => console.log(JSON.stringify(row))) {
  const path = String(request.url || '').split('?')[0];
  if (!['/auth/v1/signup', '/auth/v1/settings', '/auth/v1/token'].includes(path)) return null;
  const key = String(request.headers.apikey || '');
  const ua = String(request.headers['user-agent'] || '');
  const started = Date.now();
  const trace = {
    event: 'navi_auth_diagnostic', id: randomBytes(6).toString('hex'),
    path, method: request.method,
    client: /Dart/i.test(ua) ? 'dart' : /PowerShell/i.test(ua) ? 'powershell' : 'other',
    key_type: key.startsWith('sb_publishable_') ? 'publishable' : key.startsWith('eyJ') ? 'jwt' : key ? 'other' : 'missing',
    key_length: key.length,
    key_fingerprint: key ? createHash('sha256').update(key).digest('hex').slice(0, 12) : null,
  };
  const output = extra => write({ ...trace, time: new Date().toISOString(), ...extra });
  output({ phase: 'received' });
  let errorCode = null;
  let transportError = null;
  response.once('finish', () => output({ phase: 'completed', status: response.statusCode, error_code: errorCode, transport_error: transportError, elapsed_ms: Date.now() - started }));
  response.once('close', () => {
    if (!response.writableFinished) output({ phase: 'client_disconnected', elapsed_ms: Date.now() - started });
  });
  return {
    observeUpstream(incoming) {
      if (incoming.statusCode < 400) return;
      let size = 0;
      const chunks = [];
      incoming.on('data', chunk => {
        size += chunk.length;
        if (size <= 8192) chunks.push(Buffer.from(chunk));
      });
      incoming.once('end', () => {
        if (size > 8192) { errorCode = 'error_body_too_large'; return; }
        try {
          const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
          const code = body.error_code || body.code;
          if (typeof code === 'string' && /^[a-z0-9_]{1,64}$/i.test(code)) errorCode = code;
          else if (typeof code === 'number') errorCode = 'http_' + code;
          const message = String(body.message || body.msg || body.error_description || body.error || '').toLowerCase();
          if (message.includes('invalid api key') || message.includes('no api key')) errorCode = 'invalid_api_key';
          else if (message.includes('database error') || message.includes('saving new user')) errorCode = 'database_error';
          else if (message.includes('email address not authorized')) errorCode = 'email_address_not_authorized';
          else if (!errorCode) errorCode = 'unclassified_json_error';
        } catch { errorCode = 'non_json_error_response'; }
      });
    },
    transportFailure(code) {
      transportError = typeof code === 'string' && /^[a-z0-9_]{1,48}$/i.test(code) ? code : 'upstream_connection_error';
    },
  };
}
module.exports = { observeAuthRequest };
