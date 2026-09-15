'use strict';
// Match UNO's JSEncrypt (RSA PKCS#1 v1.5). Passwords arrive only on stdin.
const { publicEncrypt, constants } = require('node:crypto');
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', data => { input += data; });
process.stdin.on('end', () => {
  try {
    const { publicKey, password } = JSON.parse(input);
    const encrypted = publicEncrypt({ key: publicKey, padding: constants.RSA_PKCS1_PADDING }, Buffer.from(password, 'utf8'));
    process.stdout.write(encrypted.toString('base64'));
  } catch (_) { process.exitCode = 1; }
});
