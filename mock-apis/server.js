// MOCK APIs for the Kivi Saunas demo. NOT real Zoho.
//
// This small server imitates the parts of Zoho CRM, Zoho Books and a chat webhook that the
// n8n workflows call, so the whole project runs offline with no accounts or API keys.
// Request and response shapes follow Zoho's public API docs where practical (OAuth refresh
// token flow, "Zoho-oauthtoken" auth header, CRM v2 record envelopes, Books v3 invoices),
// but field coverage and error codes are simplified. Swapping to real Zoho means changing
// base URLs and credentials, and re-testing against the real responses.
//
// It also serves the HTML status page at / (see public/).
// No dependencies: plain Node.js http module.

const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { URL } = require('url');

const PORT = Number(process.env.PORT || 8080);
const CLIENT_ID = process.env.ZOHO_CLIENT_ID || 'kivi-local-client';
const CLIENT_SECRET = process.env.ZOHO_CLIENT_SECRET || 'kivi-local-secret';
const REFRESH_TOKEN = process.env.ZOHO_REFRESH_TOKEN || 'kivi-local-refresh';
const BOOKS_ORG_ID = process.env.ZOHO_BOOKS_ORG_ID || '700000001';

const config = {
  tokenTtlSeconds: Number(process.env.TOKEN_TTL_SECONDS || 120),
  rateLimitEvery: Number(process.env.RATE_LIMIT_EVERY || 0), // every Nth CRM read returns 429 (0 = off)
  contactSearchDelayMs: 0, // set via /admin/config to reproduce the slow-CRM incident
  crmOutage: false,         // set via /admin/config to make CRM reads fail with 503
};

// ---------------- in-memory state ----------------
let state;
function resetState() {
  state = {
    tokens: new Map(),         // access_token -> expiry epoch ms
    crmReads: 0,
    requests: [],              // last 500 requests, for tests and debugging
    chat: [],                  // messages posted to the chat webhook
    invoices: new Map(),       // invoice_id -> invoice
    nextInvoice: 1,
    contacts: [
      { id: '5725767000000400001', Email: 'olivia.reid@example.com', Full_Name: 'Olivia Reid', Phone: '0412 555 101' },
      { id: '5725767000000400002', Email: 'accounts@harrisspas.example.com.au', Full_Name: 'Harris Spas Pty Ltd', Phone: '02 5550 1100' },
      { id: '5725767000000400003', Email: 'leo.hughes@example.com', Full_Name: 'Leo Hughes', Phone: '0433 555 303' },
    ],
    salesOrders: [
      so('5725767000002000101', 'SO Olivia Reid barrel sauna', 'Showroom', 'Delivered', 0, [['KS-BARREL-4', 1, 11990], ['KS-STONES-20', 2, 89]], '2026-12-15T10:20:00+11:00'),
      so('5725767000002000102', 'SO Harris Spas heaters', 'Trade', 'Approved', 1, [['KS-HTR-9KW', 4, 1946.50], ['KS-CTRL-PRO', 4, 671.50]], '2026-12-15T14:05:00+11:00'),
      so('5725767000002000103', 'SO Leo Hughes infrared', 'Phone', 'Approved', 2, [['KS-INFRA-1', 1, 3490]], '2026-12-16T09:40:00+11:00'),
      // references a product code that doesn't exist in our catalogue: the sync must report it, not crash
      so('5725767000002000104', 'SO Olivia Reid old model heater', 'Phone', 'Approved', 0, [['KS-HTR-OLD-8', 1, 1590]], '2026-12-16T11:15:00+11:00'),
      so('5725767000002000105', 'SO Harris Spas stones and lights', 'Trade', 'Approved', 1, [['KS-STONES-20', 20, 75.65], ['KS-LIGHT-LED', 6, 126.65]], '2026-12-17T08:30:00+11:00'),
    ],
  };
}

function so(id, subject, channel, status, contactIdx, items, modified) {
  // Product_Details mirrors the CRM line-item subform; amounts are ex GST
  const lines = items.map(([code, qty, price]) => ({
    product: { Product_Code: code, name: code },
    quantity: qty,
    list_price: price,
    total: Math.round(qty * price * 100) / 100,
  }));
  const sub = Math.round(lines.reduce((s, l) => s + l.total, 0) * 100) / 100;
  const tax = Math.round(sub * 10) / 100;
  return {
    id, Subject: subject, Sales_Channel: channel, Status: status,
    Contact_Index: contactIdx, Product_Details: lines,
    Sub_Total: sub, Tax: tax, Grand_Total: Math.round((sub + tax) * 100) / 100,
    Modified_Time: modified,
  };
}
resetState();

// ---------------- helpers ----------------
function send(res, status, body, headers = {}) {
  const isString = typeof body === 'string';
  res.writeHead(status, {
    'Content-Type': isString ? 'text/html; charset=utf-8' : 'application/json',
    ...headers,
  });
  res.end(isString ? body : JSON.stringify(body));
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = '';
    req.on('data', (c) => (data += c));
    req.on('end', () => {
      const type = req.headers['content-type'] || '';
      if (!data) return resolve({});
      try {
        if (type.includes('application/json')) return resolve(JSON.parse(data));
        if (type.includes('application/x-www-form-urlencoded')) return resolve(Object.fromEntries(new URLSearchParams(data)));
      } catch (e) {
        return resolve({ __invalid: true });
      }
      resolve({ raw: data });
    });
  });
}

function requireToken(req, res) {
  const header = req.headers.authorization || '';
  const m = header.match(/^Zoho-oauthtoken\s+(\S+)$/);
  if (!m) {
    send(res, 401, { code: 'AUTHENTICATION_FAILURE', message: 'Authorization header missing or not in "Zoho-oauthtoken <token>" form' });
    return false;
  }
  const exp = state.tokens.get(m[1]);
  if (!exp || exp < Date.now()) {
    send(res, 401, { code: 'INVALID_TOKEN', message: 'invalid oauth token' });
    return false;
  }
  return true;
}

function rateLimited(res) {
  state.crmReads += 1;
  if (config.rateLimitEvery > 0 && state.crmReads % config.rateLimitEvery === 0) {
    send(res, 429, { code: 'TOO_MANY_REQUESTS', message: 'API rate limit exceeded, retry later' }, { 'Retry-After': '1' });
    return true;
  }
  return false;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const round2 = (n) => Math.round(n * 100) / 100;

// ---------------- routes ----------------
async function handle(req, res) {
  const url = new URL(req.url, `http://${req.headers.host}`);
  const p = url.pathname;
  const body = ['POST', 'PUT'].includes(req.method) ? await readBody(req) : {};
  state.requests.push({ at: new Date().toISOString(), method: req.method, path: p, query: url.search });
  if (state.requests.length > 500) state.requests.shift();

  // --- Zoho Accounts: refresh-token grant ---
  if (req.method === 'POST' && p === '/oauth/v2/token') {
    const params = { ...Object.fromEntries(url.searchParams), ...body };
    if (params.grant_type !== 'refresh_token') return send(res, 400, { error: 'unsupported_grant_type' });
    if (params.client_id !== CLIENT_ID || params.client_secret !== CLIENT_SECRET) return send(res, 400, { error: 'invalid_client' });
    if (params.refresh_token !== REFRESH_TOKEN) return send(res, 400, { error: 'invalid_code' });
    const token = '1000.' + crypto.randomBytes(16).toString('hex');
    state.tokens.set(token, Date.now() + config.tokenTtlSeconds * 1000);
    return send(res, 200, { access_token: token, api_domain: `http://${req.headers.host}`, token_type: 'Bearer', expires_in: config.tokenTtlSeconds });
  }

  // --- Zoho CRM ---
  if (p === '/crm/v2/Sales_Orders' && req.method === 'GET') {
    if (!requireToken(req, res) || rateLimited(res)) return;
    if (config.crmOutage) return send(res, 503, { code: 'SERVICE_UNAVAILABLE', message: 'CRM is temporarily unavailable' });
    const since = req.headers['if-modified-since'] ? new Date(req.headers['if-modified-since']) : new Date(0);
    const page = Number(url.searchParams.get('page') || 1);
    const perPage = Number(url.searchParams.get('per_page') || 200);
    const all = state.salesOrders
      .filter((s) => new Date(s.Modified_Time) > since)
      .sort((a, b) => new Date(a.Modified_Time) - new Date(b.Modified_Time))
      .map(({ Contact_Index, ...rest }) => {
        const c = state.contacts[Contact_Index];
        return { ...rest, Contact_Name: { name: c.Full_Name, id: c.id }, Email: c.Email };
      });
    if (all.length === 0) { res.writeHead(204); return res.end(); } // CRM returns 204 when nothing matches
    const slice = all.slice((page - 1) * perPage, page * perPage);
    return send(res, 200, { data: slice, info: { page, per_page: perPage, count: slice.length, more_records: page * perPage < all.length } });
  }

  if (p === '/crm/v2/Contacts/search' && req.method === 'GET') {
    if (!requireToken(req, res) || rateLimited(res)) return;
    if (config.contactSearchDelayMs) await sleep(config.contactSearchDelayMs);
    const email = (url.searchParams.get('email') || '').trim().toLowerCase();
    const found = state.contacts.filter((c) => c.Email.toLowerCase() === email);
    if (!found.length) { res.writeHead(204); return res.end(); }
    return send(res, 200, { data: found, info: { count: found.length, more_records: false } });
  }

  // --- Zoho Books ---
  if (p === '/books/v3/invoices') {
    if (!requireToken(req, res)) return;
    if (url.searchParams.get('organization_id') !== BOOKS_ORG_ID) return send(res, 400, { code: 6041, message: 'Organization id is invalid or missing' });
    if (req.method === 'GET') {
      const ref = url.searchParams.get('reference_number');
      const list = [...state.invoices.values()].filter((i) => !ref || i.reference_number === ref);
      return send(res, 200, { code: 0, message: 'success', invoices: list });
    }
    if (req.method === 'POST') {
      if (body.__invalid) return send(res, 400, { code: 2, message: 'Invalid JSON' });
      const items = body.line_items || [];
      if (!body.customer_name || !body.reference_number || !items.length) {
        return send(res, 400, { code: 4, message: 'customer_name, reference_number and line_items are required' });
      }
      if ([...state.invoices.values()].some((i) => i.reference_number === body.reference_number)) {
        return send(res, 400, { code: 1001, message: `An invoice with reference ${body.reference_number} already exists` });
      }
      const subTotal = round2(items.reduce((s, l) => s + Number(l.rate) * Number(l.quantity), 0));
      const tax = round2(subTotal * 0.1);
      const n = state.nextInvoice++;
      const invoice = {
        invoice_id: String(4644900001000000 + n),
        invoice_number: `BK-INV-${String(n).padStart(5, '0')}`,
        reference_number: body.reference_number,
        customer_name: body.customer_name,
        date: body.date,
        line_items: items,
        sub_total: subTotal, tax_total: tax, total: round2(subTotal + tax),
        status: 'draft',
      };
      state.invoices.set(invoice.invoice_id, invoice);
      return send(res, 201, { code: 0, message: 'The invoice has been created.', invoice });
    }
  }

  // --- Chat incoming webhook (stands in for Slack / Zoho Cliq) ---
  if (p === '/chat/webhook' && req.method === 'POST') {
    if (!body.text) return send(res, 400, { ok: false, error: 'no_text' });
    state.chat.push({ at: new Date().toISOString(), text: body.text });
    return send(res, 200, { ok: true });
  }
  if (p === '/chat/messages' && req.method === 'GET') return send(res, 200, state.chat);

  // --- test helpers ---
  if (p === '/admin/config' && req.method === 'POST') { Object.assign(config, body); return send(res, 200, config); }
  if (p === '/admin/reset' && req.method === 'POST') {
    resetState();
    Object.assign(config, { contactSearchDelayMs: 0, crmOutage: false });
    return send(res, 200, { ok: true });
  }
  if (p === '/admin/requests' && req.method === 'GET') return send(res, 200, state.requests);
  if (p === '/admin/expire-tokens' && req.method === 'POST') { state.tokens.clear(); return send(res, 200, { ok: true }); }

  // --- status page ---
  if (p === '/' || p === '/index.html') return send(res, 200, fs.readFileSync(path.join(__dirname, 'public', 'index.html'), 'utf8'));
  if (p === '/config.js') {
    res.writeHead(200, { 'Content-Type': 'application/javascript' });
    return res.end(`window.KIVI_STATUS_URL = ${JSON.stringify(process.env.N8N_STATUS_URL || 'http://localhost:5678/webhook/ops-status')};`);
  }
  if (p === '/healthz') return send(res, 200, { ok: true });

  send(res, 404, { code: 'NOT_FOUND', message: `${req.method} ${p} is not part of this mock` });
}

http.createServer((req, res) => {
  handle(req, res).catch((e) => send(res, 500, { code: 'INTERNAL_ERROR', message: e.message }));
}).listen(PORT, () => console.log(`mock-apis listening on :${PORT} (MOCK Zoho CRM/Books, chat webhook, status page)`));
