// Makes a throwaway service-account key for the LOCAL demo only (gcp/local-service-account.json,
// not committed). The local token endpoint in mock-apis checks JWTs signed with it, so the
// signing code in workflow 10 is exercised for real. For Google Cloud, use your own key:
// docs/google-cloud.md
const crypto = require('crypto');
const fs = require('fs');
const out = process.argv[2] || '/gcp/local-service-account.json';
if (fs.existsSync(out)) process.exit(0);
const { privateKey } = crypto.generateKeyPairSync('rsa', { modulusLength: 2048 });
fs.writeFileSync(out, JSON.stringify({
  type: 'service_account',
  project_id: 'kivi-local',
  private_key_id: crypto.randomBytes(20).toString('hex'),
  private_key: privateKey.export({ type: 'pkcs8', format: 'pem' }),
  client_email: 'n8n-exporter@kivi-local.iam.gserviceaccount.com',
  token_uri: 'http://mock-apis:8080/gcp/token',
}, null, 2));
console.log(`wrote ${out}`);
