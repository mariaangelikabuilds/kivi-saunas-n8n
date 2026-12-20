// MOCK APIs for the Kivi Saunas demo. NOT real Zoho.
//
// This small server imitates the parts of Zoho CRM (API v8), Zoho Books (API v3) and a chat
// webhook that the n8n workflows and scripts/zoho_bootstrap.py call, so the whole project runs
// offline with no accounts or API keys. Paths, envelopes and field names follow Zoho's public
// API docs: the OAuth refresh-token grant, the "Zoho-oauthtoken" header, CRM list calls that
// require `fields` and leave out line items, line items (Ordered_Items) only on the single-record
// call, Books invoices that need a customer_id and item_ids. Error codes and edge cases are
// simplified. The same workflows run against a real Zoho account by changing base URLs and
// credentials (see docs/zoho-setup.md).
//
// It also imitates the Claude Messages API (POST /llm/v1/messages) for workflows 08 and 11,
// answering from ai/enquiries.json and ai/questions.json so the AI steps run offline and
// repeatably. Some of those answers are deliberately wrong, to show the checks catching them.
// With a real key (see docs/ai-triage.md) the workflows call the real API instead.
//
// Zoho Books can be told to fail when a payment is created (an outage, the next N calls, or
// "saved it, then timed out", the case that makes blind retries dangerous) for workflow 12,
// and it sends Books-style webhooks to n8n when a payment is created or deleted, for workflow
// 13. /admin/books/* acts like someone using Books by hand (docs/books-sync.md).
//
// For workflows 14 and 15 it also has Zoho Books purchase orders and a made-up freight carrier
// (quotes, bookings with Idempotency-Key, 409/429/504 on request).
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
const LLM_KEY = process.env.LLM_API_KEY || 'local-llm-key';
const AI_FIXTURES = (() => {
  try { return JSON.parse(fs.readFileSync(process.env.AI_FIXTURES || path.join(__dirname, '..', 'ai', 'enquiries.json'), 'utf8')).enquiries; }
  catch (e) { return []; }
})();
const QUESTION_FIXTURES = (() => {
  try { return JSON.parse(fs.readFileSync(process.env.AI_QUESTION_FIXTURES || path.join(__dirname, '..', 'ai', 'questions.json'), 'utf8')).questions; }
  catch (e) { return []; }
})();
const SAMPLE = JSON.parse(fs.readFileSync(process.env.SAMPLE_DATA || path.join(__dirname, '..', 'zoho', 'sample_data.json'), 'utf8'));

const config = {
  tokenTtlSeconds: Number(process.env.TOKEN_TTL_SECONDS || 120),
  rateLimitEvery: Number(process.env.RATE_LIMIT_EVERY || 0), // every Nth CRM read returns 429 (0 = off)
  contactSearchDelayMs: 0, // set via /admin/config to reproduce the slow-CRM incident
  llmOverloaded: 0,         // the next N AI calls get HTTP 529 "overloaded", to test retries
  crmOutage: false,         // set via /admin/config to make CRM reads fail with 503
  // Zoho Books payment failures, for the retry queue (workflow 12):
  booksPaymentOutage: false,        // every new payment gets 503
  booksPaymentFailNext: 0,          // the next N new payments get 503
  booksPaymentSaveThenTimeout: 0,   // the next N payments are SAVED, then the answer is a 504 (the dangerous case)
  booksRetryAfterSeconds: 0,        // sent as Retry-After with those 503s (0 = no header)
  // Books webhooks (workflow 13): a payment created or deleted in Books is posted to n8n
  booksWebhooks: Boolean(process.env.BOOKS_WEBHOOK_URL),
  booksPoFailNext: 0,               // the next N purchase-order creations get 503 (workflow 14)
  // Freight carrier (workflow 15)
  freightQuoteTtlSeconds: 900,      // quotes expire; booking with an old one gets 409
  freightExpireNext: 0,             // the next N bookings get 409 quote_expired, as if the quote ran out
  freight429Next: 0,                // the next N bookings get 429 with Retry-After
  freightSaveThenTimeoutNext: 0,    // the next N bookings are SAVED, then the answer is a 504
  freightRejectPostcodes: [],       // postcodes the carrier won't take (422)
};
const FREIGHT_KEY = process.env.FREIGHT_API_KEY || 'local-freight-key';

const round2 = (n) => Math.round(n * 100) / 100;
let idSeq = 0;
const newId = (prefix) => `${prefix}${String(++idSeq).padStart(6, '0')}`;

// Fills a mock answer template from the query's rows: {{0.col}}, {{rows}}, {{each}}..{{/each}}, |money
function fillAnswer(tpl, rows) {
  const fmt = (v, f) => {
    if (v === null || v === undefined) return 'unknown';
    if (f === 'money') return '$' + Number(v).toLocaleString('en-AU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return String(v);
  };
  const one = (t, row) => t.replace(/\{\{(\w+)(?:\|(\w+))?\}\}/g, (_, c, f) => fmt(row[c], f));
  return tpl
    .replace(/\{\{each\}\}([\s\S]*?)\{\{\/each\}\}/g, (_, inner) => rows.map((r) => one(inner, r)).join('').replace(/;\s*$/, '.'))
    .replace(/\{\{rows\}\}/g, String(rows.length))
    .replace(/\{\{(\d+)\.(\w+)(?:\|(\w+))?\}\}/g, (_, i, c, f) => fmt((rows[Number(i)] || {})[c], f))
    .trim();
}

// ---------------- in-memory state ----------------
let state;
function emptyState() {
  return {
    tokens: new Map(),         // access_token -> expiry epoch ms
    crmReads: 0,
    requests: [],              // last 500 requests, for tests and debugging
    chat: [],                  // messages posted to the chat webhook
    crm: { Contacts: [], Products: [], Sales_Orders: [], Leads: [] },
    llmCalls: [],              // what the AI was asked (model, prompt size), for tests
    gcpTokens: [],             // Google access tokens handed out, for tests
    booksEvents: [],           // webhook events Books sent (or would have sent), with the delivery result
    books: {
      taxes: [{ tax_id: '700000000000001', tax_name: 'GST', tax_percentage: 10, tax_type: 'tax' }],
      contacts: [], items: [], invoices: [], customerpayments: [], purchaseorders: [], poEmails: [],
    },
    nextInvoice: 1,
    nextPurchaseOrder: 1,
    freight: { quotes: [], bookings: [], idempotency: new Map(), calls: [] },
  };
}

// Start with the sample CRM records (fixed ids, so tests can refer to them). Books starts with
// no items or customers: scripts/zoho_bootstrap.py creates the items from the Kivi catalogue,
// exactly as it would in a real Books organisation, and workflow 03 creates customers.
function resetState() {
  state = emptyState();
  const crm = state.crm;
  SAMPLE.contacts.forEach((c, i) => crm.Contacts.push({
    id: `57257670000004000${String(i + 1).padStart(2, '0')}`, ...c,
    Full_Name: `${c.First_Name} ${c.Last_Name}`.trim(), Modified_Time: '2026-12-01T09:00:00+11:00' }));
  const productId = (code, name, price) => {
    let p = crm.Products.find((x) => x.Product_Code === code);
    if (!p) {
      p = { id: `57257670000003000${String(crm.Products.length + 1).padStart(2, '0')}`, Product_Code: code,
            Product_Name: name || code, Unit_Price: price, Product_Active: true, Modified_Time: '2026-12-01T09:00:00+11:00' };
      crm.Products.push(p);
    }
    return p;
  };
  SAMPLE.crm_only_products.forEach((p) => productId(p.Product_Code, p.Product_Name, p.Unit_Price));
  SAMPLE.sales_orders.forEach((s, i) => {
    const contact = crm.Contacts.find((c) => c.Email === s.contact_email);
    crm.Sales_Orders.push(salesOrder(`57257670000020001${String(i + 1).padStart(2, '0')}`, {
      Subject: s.Subject, Sales_Channel: s.Sales_Channel, Status: s.Status,
      Contact_Name: { id: contact.id },
      Ordered_Items: s.lines.map(([code, qty, price]) => ({ Product_Name: { id: productId(code, code, price).id }, Quantity: qty, List_Price: price })),
    }, s.mock_modified));
  });
}

// Build a Sales Order the way CRM stores it: line totals, Sub_Total, Tax, Grand_Total (ex GST lines)
function salesOrder(id, rec, modified) {
  const items = (rec.Ordered_Items || []).map((l, n) => {
    const p = state.crm.Products.find((x) => x.id === (l.Product_Name && l.Product_Name.id));
    const total = round2(Number(l.Quantity) * Number(l.List_Price));
    return { id: `${id}${n + 1}`, Product_Name: p ? { name: p.Product_Name, id: p.id } : null,
             Quantity: Number(l.Quantity), List_Price: Number(l.List_Price), Total: total, Discount: 0,
             Total_After_Discount: total, Net_Total: total };
  });
  const sub = round2(items.reduce((s, l) => s + l.Total, 0));
  const tax = round2(sub * 0.1);
  return { id, Subject: rec.Subject, Sales_Channel: rec.Sales_Channel || null, Status: rec.Status || 'Created',
           Contact_Name: rec.Contact_Name || null, Ordered_Items: items,
           Sub_Total: sub, Tax: tax, Grand_Total: round2(sub + tax), Modified_Time: modified || nowSydney() };
}

// A Zoho Books webhook. In real Books this is a workflow rule on Customer Payments with a
// webhook action; its body and headers are what you configure there (docs/books-sync.md).
function booksEvent(type, payment, deliver = config.booksWebhooks) {
  const ev = { event_id: 'evt_' + crypto.randomBytes(8).toString('hex'), event_type: type,
               event_time: nowSydney(), organization_id: BOOKS_ORG_ID, data: { payment: { ...payment } } };
  const rec = { event: ev, deliveries: [] };
  state.booksEvents.push(rec);
  if (deliver) setTimeout(() => deliverBooksEvent(rec).catch(() => {}), 0);   // after Books has answered, like the real thing
  return rec;
}
async function deliverBooksEvent(rec) {
  const url = process.env.BOOKS_WEBHOOK_URL;
  if (!url) return { status: null, error: 'BOOKS_WEBHOOK_URL is not set' };
  let out;
  try {
    const r = await fetch(url, { method: 'POST', body: JSON.stringify(rec.event),
      headers: { 'Content-Type': 'application/json', 'X-Kivi-Books-Secret': process.env.BOOKS_WEBHOOK_SECRET || '' } });
    const text = await r.text();
    let body; try { body = JSON.parse(text); } catch (e) { body = text; }
    out = { at: new Date().toISOString(), status: r.status, body };
  } catch (e) { out = { at: new Date().toISOString(), status: null, error: e.message }; }
  rec.deliveries.push(out);
  return out;
}

function nowSydney() {
  // ISO time with the Sydney offset, like CRM returns for an Australian org
  const d = new Date();
  const parts = new Intl.DateTimeFormat('en-AU', { timeZone: 'Australia/Sydney', timeZoneName: 'longOffset' }).formatToParts(d);
  const off = (parts.find((x) => x.type === 'timeZoneName').value.replace('GMT', '') || '+00:00');
  const local = new Date(d.getTime() + (off.startsWith('-') ? -1 : 1) * (Number(off.slice(1, 3)) * 60 + Number(off.slice(4, 6))) * 60000);
  return local.toISOString().slice(0, 19) + off;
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

// CRM list/get calls return only the fields asked for (plus id). List calls never include
// subform line items; the single-record call returns them.
function pick(rec, fields) {
  const out = { id: rec.id };
  for (const f of fields) if (f in rec && f !== 'Ordered_Items') out[f] = rec[f];
  return out;
}
function withLookupNames(rec) {
  // CRM lookups come back as { name, id }
  if (rec.Contact_Name && rec.Contact_Name.id) {
    const c = state.crm.Contacts.find((x) => x.id === rec.Contact_Name.id);
    return { ...rec, Contact_Name: c ? { name: c.Full_Name, id: c.id } : rec.Contact_Name };
  }
  return rec;
}
const crmNoData = (res) => { res.writeHead(204); res.end(); };  // CRM answers 204 when nothing matches
const missingFields = (res) => send(res, 400, { code: 'REQUIRED_PARAM_MISSING', details: { param: 'fields' },
                                                message: 'One of the expected parameter is missing', status: 'error' });

// criteria=(Field:equals:value) or ((A:equals:x)and(B:equals:y)), equals only
function matchCriteria(rec, criteria) {
  const conds = [...criteria.matchAll(/\(([A-Za-z_]+):equals:([^()]*)\)/g)];
  return conds.length > 0 && conds.every(([, f, v]) => String(rec[f] ?? '').toLowerCase() === decodeURIComponent(v).toLowerCase());
}

function crmInsert(module, body, res) {
  const rows = Array.isArray(body.data) ? body.data : [];
  if (!rows.length) return send(res, 400, { code: 'INVALID_DATA', message: 'body must have a data array', status: 'error' });
  const data = rows.map((r) => {
    if (module === 'Products' && !r.Product_Name) return { code: 'MANDATORY_NOT_FOUND', details: { api_name: 'Product_Name' }, message: 'required field not found', status: 'error' };
    if ((module === 'Contacts' || module === 'Leads') && !r.Last_Name) return { code: 'MANDATORY_NOT_FOUND', details: { api_name: 'Last_Name' }, message: 'required field not found', status: 'error' };
    if (module === 'Sales_Orders' && (!r.Subject || !(r.Ordered_Items || []).length)) return { code: 'MANDATORY_NOT_FOUND', details: { api_name: !r.Subject ? 'Subject' : 'Ordered_Items' }, message: 'required field not found', status: 'error' };
    const id = newId('57257670009');
    const mod = nowSydney();
    let rec;
    if (module === 'Sales_Orders') rec = salesOrder(id, r, mod);
    else rec = { id, ...r, Modified_Time: mod, ...(['Contacts', 'Leads'].includes(module) ? { Full_Name: `${r.First_Name || ''} ${r.Last_Name}`.trim() } : {}) };
    state.crm[module].push(rec);
    return { code: 'SUCCESS', details: { id, Modified_Time: mod, Created_Time: mod }, message: 'record added', status: 'success' };
  });
  const status = data.every((d) => d.status === 'success') ? 201 : (data.some((d) => d.status === 'success') ? 207 : 400);
  return send(res, status, { data });
}

function crmRead(module, url, res, req) {
  if (!requireToken(req, res) || rateLimited(res)) return;
  if (config.crmOutage) return send(res, 503, { code: 'SERVICE_UNAVAILABLE', message: 'CRM is temporarily unavailable' });
  const fields = (url.searchParams.get('fields') || '').split(',').filter(Boolean);
  if (!fields.length) return missingFields(res);
  let list = state.crm[module];
  const ids = (url.searchParams.get('ids') || '').split(',').filter(Boolean);
  if (ids.length) list = list.filter((r) => ids.includes(r.id));
  const since = req.headers['if-modified-since'] ? new Date(req.headers['if-modified-since']) : null;
  if (since) list = list.filter((r) => new Date(r.Modified_Time) > since);
  list = [...list].sort((x, y) => new Date(x.Modified_Time) - new Date(y.Modified_Time));
  if (!list.length) return crmNoData(res);
  const page = Number(url.searchParams.get('page') || 1);
  const perPage = Math.min(Number(url.searchParams.get('per_page') || 200), 200);
  const slice = list.slice((page - 1) * perPage, page * perPage).map((r) => pick(withLookupNames(r), fields));
  return send(res, 200, { data: slice, info: { page, per_page: perPage, count: slice.length, more_records: page * perPage < list.length } });
}

function booksAuth(req, res, url) {
  if (!requireToken(req, res)) return false;
  if (url.searchParams.get('organization_id') !== BOOKS_ORG_ID) {
    send(res, 400, { code: 6041, message: 'Organization id is invalid or missing' });
    return false;
  }
  return true;
}
function booksPage(list, url, key) {
  const page = Number(url.searchParams.get('page') || 1);
  const perPage = Math.min(Number(url.searchParams.get('per_page') || 200), 200);
  return { code: 0, message: 'success', [key]: list.slice((page - 1) * perPage, page * perPage),
           page_context: { page, per_page: perPage, has_more_page: page * perPage < list.length } };
}

// ---------------- routes ----------------
async function handle(req, res) {
  const url = new URL(req.url, `http://${req.headers.host}`);
  const p = url.pathname;
  const body = ['POST', 'PUT'].includes(req.method) ? await readBody(req) : {};
  state.requests.push({ at: new Date().toISOString(), method: req.method, path: p, query: url.search });
  if (state.requests.length > 500) state.requests.shift();

  // --- Zoho Accounts: refresh-token and authorization-code grants ---
  // Like real Zoho, a bad client or token comes back as HTTP 200 with an "error" field.
  if (req.method === 'POST' && p === '/oauth/v2/token') {
    const params = { ...Object.fromEntries(url.searchParams), ...body };
    if (!['refresh_token', 'authorization_code'].includes(params.grant_type)) return send(res, 200, { error: 'unsupported_grant_type' });
    if (params.client_id !== CLIENT_ID || params.client_secret !== CLIENT_SECRET) return send(res, 200, { error: 'invalid_client' });
    if (params.grant_type === 'refresh_token' && params.refresh_token !== REFRESH_TOKEN) return send(res, 200, { error: 'invalid_code' });
    if (params.grant_type === 'authorization_code' && params.code !== 'kivi-local-grant-code') return send(res, 200, { error: 'invalid_code' });
    const token = '1000.' + crypto.randomBytes(16).toString('hex');
    state.tokens.set(token, Date.now() + config.tokenTtlSeconds * 1000);
    const out = { access_token: token, api_domain: `http://${req.headers.host}`, token_type: 'Bearer', expires_in: config.tokenTtlSeconds };
    if (params.grant_type === 'authorization_code') out.refresh_token = REFRESH_TOKEN;
    return send(res, 200, out);
  }

  // --- Zoho CRM v8 ---
  let m;
  if ((m = p.match(/^\/crm\/v8\/(Contacts|Products|Sales_Orders|Leads)\/search$/)) && req.method === 'GET') {
    if (!requireToken(req, res) || rateLimited(res)) return;
    if (m[1] === 'Contacts' && config.contactSearchDelayMs) await sleep(config.contactSearchDelayMs);
    const email = (url.searchParams.get('email') || '').trim().toLowerCase();
    const criteria = url.searchParams.get('criteria') || '';
    const found = state.crm[m[1]].filter((r) => (email ? String(r.Email || '').toLowerCase() === email : matchCriteria(r, criteria)));
    if (!found.length) return crmNoData(res);
    return send(res, 200, { data: found.map((r) => { const { Ordered_Items, ...rest } = withLookupNames(r); return rest; }),
                            info: { count: found.length, more_records: false } });
  }
  if ((m = p.match(/^\/crm\/v8\/(Contacts|Products|Sales_Orders|Leads)\/(\d+)$/)) && req.method === 'GET') {
    if (!requireToken(req, res) || rateLimited(res)) return;
    if (config.crmOutage) return send(res, 503, { code: 'SERVICE_UNAVAILABLE', message: 'CRM is temporarily unavailable' });
    const rec = state.crm[m[1]].find((r) => r.id === m[2]);
    if (!rec) return crmNoData(res);
    return send(res, 200, { data: [withLookupNames(rec)] });
  }
  if ((m = p.match(/^\/crm\/v8\/(Contacts|Products|Sales_Orders|Leads)$/))) {
    if (req.method === 'GET') return crmRead(m[1], url, res, req);
    if (req.method === 'POST') {
      if (!requireToken(req, res)) return;
      return crmInsert(m[1], body, res);
    }
  }
  if (p === '/crm/v8/settings/fields' && req.method === 'GET') {
    if (!requireToken(req, res)) return;
    if (url.searchParams.get('module') !== 'Sales_Orders') return send(res, 200, { fields: [] });
    return send(res, 200, { fields: ['Subject', 'Status', 'Contact_Name', 'Ordered_Items', 'Sub_Total', 'Grand_Total', 'Sales_Channel']
      .map((f) => ({ api_name: f, custom_field: f === 'Sales_Channel' })) });
  }

  // --- Zoho Books v3 ---
  if (p === '/books/v3/settings/taxes' && req.method === 'GET') {
    if (!booksAuth(req, res, url)) return;
    return send(res, 200, { code: 0, message: 'success', taxes: state.books.taxes });
  }
  if (p === '/books/v3/items') {
    if (!booksAuth(req, res, url)) return;
    if (req.method === 'GET') return send(res, 200, booksPage(state.books.items, url, 'items'));
    if (req.method === 'POST') {
      if (!body.name || body.rate === undefined) return send(res, 400, { code: 4, message: 'name and rate are required' });
      if (state.books.items.some((i) => i.name === body.name)) return send(res, 400, { code: 1001, message: `Item "${body.name}" already exists.` });
      const item = { item_id: newId('46449000010'), name: body.name, sku: body.sku || '', rate: Number(body.rate),
                     description: body.description || '', tax_id: body.tax_id || '', product_type: body.product_type || 'goods', status: 'active' };
      state.books.items.push(item);
      return send(res, 201, { code: 0, message: 'The item has been added.', item });
    }
  }
  if (p === '/books/v3/contacts') {
    if (!booksAuth(req, res, url)) return;
    if (req.method === 'GET') {
      const email = (url.searchParams.get('email') || '').toLowerCase();
      const name = url.searchParams.get('contact_name');
      const type = url.searchParams.get('contact_type');
      const list = state.books.contacts.filter((c) => (!email || c.email.toLowerCase() === email)
        && (!name || c.contact_name === name) && (!type || c.contact_type === type));
      return send(res, 200, booksPage(list, url, 'contacts'));
    }
    if (req.method === 'POST') {
      if (!body.contact_name) return send(res, 400, { code: 4, message: 'contact_name is required' });
      if (state.books.contacts.some((c) => c.contact_name === body.contact_name)) {
        return send(res, 400, { code: 3062, message: `The contact name "${body.contact_name}" already exists.` });
      }
      const person = (body.contact_persons || [])[0] || {};
      const contact = { contact_id: newId('46449000020'), contact_name: body.contact_name, contact_type: body.contact_type || 'customer',
                        email: person.email || '', status: 'active' };
      state.books.contacts.push(contact);
      return send(res, 201, { code: 0, message: 'The contact has been added.', contact });
    }
  }
  // Purchase orders (workflow 14). Like invoices, Books does not stop two POs sharing a
  // reference_number, so the workflow looks one up before creating it.
  if (p === '/books/v3/purchaseorders') {
    if (!booksAuth(req, res, url)) return;
    if (req.method === 'GET') {
      const ref = url.searchParams.get('reference_number');
      return send(res, 200, booksPage(state.books.purchaseorders.filter((x) => !ref || x.reference_number === ref), url, 'purchaseorders'));
    }
    if (req.method === 'POST') {
      if (config.booksPoFailNext > 0) { config.booksPoFailNext--; return send(res, 503, { code: 503, message: 'Service temporarily unavailable' }); }
      const vendor = state.books.contacts.find((c) => c.contact_id === body.vendor_id && c.contact_type === 'vendor');
      if (!vendor) return send(res, 400, { code: 4, message: 'Invalid value passed for vendor_id' });
      const lines = body.line_items || [];
      if (!lines.length) return send(res, 400, { code: 4, message: 'line_items is required' });
      let sub = 0;
      const items = [];
      for (const l of lines) {
        const item = state.books.items.find((i) => i.item_id === l.item_id);
        if (!item) return send(res, 400, { code: 1002, message: `Item does not exist: ${l.item_id}` });
        const amount = round2(Number(l.rate) * Number(l.quantity));
        sub = round2(sub + amount);
        items.push({ line_item_id: newId('4644900007'), item_id: item.item_id, name: item.name, sku: item.sku,
                     rate: Number(l.rate), quantity: Number(l.quantity), item_total: amount });
      }
      const n = state.nextPurchaseOrder++;
      const po = { purchaseorder_id: newId('46449000060'), purchaseorder_number: `PO-${String(n).padStart(5, '0')}`,
                   reference_number: body.reference_number || '', vendor_id: vendor.contact_id, vendor_name: vendor.contact_name,
                   date: body.date, delivery_date: body.delivery_date, line_items: items, sub_total: sub, total: sub, status: 'draft' };
      state.books.purchaseorders.push(po);
      return send(res, 201, { code: 0, message: 'Purchase Order has been created.', purchaseorder: po });
    }
  }
  const mpo = p.match(/^\/books\/v3\/purchaseorders\/(\d+)(\/status\/open|\/email)?$/);
  if (mpo) {
    if (!booksAuth(req, res, url)) return;
    const po = state.books.purchaseorders.find((x) => x.purchaseorder_id === mpo[1]);
    if (!po) return send(res, 404, { code: 1002, message: 'Purchase order does not exist.' });
    if (req.method === 'GET' && !mpo[2]) return send(res, 200, { code: 0, message: 'success', purchaseorder: po });
    if (req.method === 'POST' && mpo[2] === '/status/open') {
      if (po.status === 'draft') po.status = 'open';
      return send(res, 200, { code: 0, message: 'Purchase order status has been changed to Open.' });
    }
    if (req.method === 'POST' && mpo[2] === '/email') {
      if (!Array.isArray(body.to_mail_ids) || !body.to_mail_ids.length) return send(res, 400, { code: 4, message: 'to_mail_ids is required' });
      state.books.poEmails.push({ purchaseorder_id: po.purchaseorder_id, to: body.to_mail_ids, subject: body.subject, body: body.body });
      if (po.status === 'draft') po.status = 'open';
      return send(res, 200, { code: 0, message: 'Your purchase order has been sent.' });
    }
  }

  // one invoice, and marking it sent (Books won't take a payment against a draft invoice)
  let mb = p.match(/^\/books\/v3\/invoices\/(\d+)(\/status\/sent)?$/);
  if (mb) {
    if (!booksAuth(req, res, url)) return;
    const inv = state.books.invoices.find((i) => i.invoice_id === mb[1]);
    if (!inv) return send(res, 404, { code: 1002, message: 'Invoice does not exist.' });
    if (mb[2] && req.method === 'POST') {
      if (inv.status === 'draft') inv.status = 'sent';
      return send(res, 200, { code: 0, message: 'Invoice status has been changed to Sent.' });
    }
    if (req.method === 'GET') return send(res, 200, { code: 0, message: 'success', invoice: inv });
  }
  if (p === '/books/v3/customerpayments') {
    if (!booksAuth(req, res, url)) return;
    if (req.method === 'GET') {
      // Books filters the list by reference_number (exact match)
      const ref = url.searchParams.get('reference_number');
      return send(res, 200, booksPage(state.books.customerpayments.filter((x) => ref === null || x.reference_number === ref), url, 'customerpayments'));
    }
    if (req.method === 'POST') {
      if (config.booksPaymentOutage || config.booksPaymentFailNext > 0) {
        if (config.booksPaymentFailNext > 0) config.booksPaymentFailNext -= 1;
        if (config.booksRetryAfterSeconds) res.setHeader('Retry-After', String(config.booksRetryAfterSeconds));
        return send(res, 503, { code: 503, message: 'Service temporarily unavailable' });
      }
      const customer = state.books.contacts.find((c) => c.contact_id === body.customer_id);
      if (!customer) return send(res, 400, { code: 4, message: 'Invalid value passed for customer_id' });
      const amount = Number(body.amount);
      if (!(amount > 0)) return send(res, 400, { code: 4, message: 'Invalid value passed for amount' });
      const applied = body.invoices || [];
      let total = 0;
      for (const a of applied) {
        const inv = state.books.invoices.find((i) => i.invoice_id === a.invoice_id);
        if (!inv) return send(res, 400, { code: 1002, message: `Invoice does not exist: ${a.invoice_id}` });
        if (inv.customer_id !== body.customer_id) return send(res, 400, { code: 24016, message: 'The invoice does not belong to this customer.' });
        if (inv.status === 'draft') return send(res, 400, { code: 24017, message: 'Payments cannot be recorded for draft invoices.' });
        if (Number(a.amount_applied) > inv.balance + 0.001) return send(res, 400, { code: 24018, message: `Amount applied is more than the balance due for ${inv.invoice_number}.` });
        total = round2(total + Number(a.amount_applied));
      }
      if (total > amount + 0.001) return send(res, 400, { code: 24019, message: 'Amount applied to invoices is more than the payment amount.' });
      for (const a of applied) {
        const inv = state.books.invoices.find((i) => i.invoice_id === a.invoice_id);
        inv.balance = round2(inv.balance - Number(a.amount_applied));
        inv.status = inv.balance <= 0 ? 'paid' : 'partially_paid';
      }
      const payment = { payment_id: newId('46449000050'), payment_number: String(state.books.customerpayments.length + 1),
        customer_id: body.customer_id, customer_name: customer.contact_name, payment_mode: body.payment_mode || 'banktransfer',
        amount, unused_amount: round2(amount - total), date: body.date, reference_number: body.reference_number || '',
        description: body.description || '', invoices: applied.map((a) => ({ invoice_id: a.invoice_id, amount_applied: Number(a.amount_applied) })) };
      state.books.customerpayments.push(payment);
      booksEvent('customer_payment.created', payment);
      if (config.booksPaymentSaveThenTimeout > 0) {
        // Books saved it, but the answer never reaches the caller: a blind retry would pay twice
        config.booksPaymentSaveThenTimeout -= 1;
        return send(res, 504, { code: 504, message: 'Gateway Time-out' });
      }
      return send(res, 201, { code: 0, message: 'The payment has been created.', payment });
    }
  }
  if (p === '/books/v3/invoices') {
    if (!booksAuth(req, res, url)) return;
    if (req.method === 'GET') {
      // Real Books filters by reference_number; it does NOT stop two invoices sharing one
      const ref = url.searchParams.get('reference_number');
      return send(res, 200, booksPage(state.books.invoices.filter((i) => !ref || i.reference_number === ref), url, 'invoices'));
    }
    if (req.method === 'POST') {
      if (body.__invalid) return send(res, 400, { code: 2, message: 'Invalid JSON' });
      const lines = body.line_items || [];
      const customer = state.books.contacts.find((c) => c.contact_id === body.customer_id);
      if (!customer) return send(res, 400, { code: 4, message: 'Invalid value passed for customer_id' });
      if (!lines.length) return send(res, 400, { code: 4, message: 'line_items is required' });
      let sub = 0, tax = 0;
      const items = [];
      for (const l of lines) {
        const item = state.books.items.find((i) => i.item_id === l.item_id);
        if (!item) return send(res, 400, { code: 1002, message: `Item does not exist: ${l.item_id}` });
        const rate = l.rate !== undefined ? Number(l.rate) : item.rate;
        const amount = round2(rate * Number(l.quantity));
        const t = state.books.taxes.find((x) => x.tax_id === (l.tax_id || item.tax_id));
        sub = round2(sub + amount);
        tax = round2(tax + (t ? round2(amount * t.tax_percentage / 100) : 0));
        items.push({ line_item_id: newId('4644900003'), item_id: item.item_id, name: item.name, sku: item.sku, rate, quantity: Number(l.quantity), item_total: amount });
      }
      const n = state.nextInvoice++;
      const invoice = {
        invoice_id: newId('46449000040'), invoice_number: `INV-${String(n).padStart(6, '0')}`,
        reference_number: body.reference_number || '', customer_id: customer.contact_id, customer_name: customer.contact_name,
        date: body.date, line_items: items, sub_total: sub, tax_total: tax, total: round2(sub + tax), balance: round2(sub + tax), status: 'draft',
      };
      state.books.invoices.push(invoice);
      return send(res, 201, { code: 0, message: 'The invoice has been created.', invoice });
    }
  }

  // --- Claude Messages API (mock) ---
  // Same request and response shape as POST https://api.anthropic.com/v1/messages with
  // structured outputs (output_config.format = json_schema). Errors use Anthropic's envelope.
  if (p === '/llm/v1/messages' && req.method === 'POST') {
    const err = (status, type, message) => send(res, status, { type: 'error', error: { type, message } });
    if (req.headers['x-api-key'] !== LLM_KEY) return err(401, 'authentication_error', 'invalid x-api-key');
    if (!req.headers['anthropic-version']) return err(400, 'invalid_request_error', 'anthropic-version: header is required');
    if (config.llmOverloaded > 0) { config.llmOverloaded--; return err(529, 'overloaded_error', 'Overloaded'); }
    if (!body.model || !body.max_tokens || !Array.isArray(body.messages)) return err(400, 'invalid_request_error', 'model, max_tokens and messages are required');
    const fmt = body.output_config && body.output_config.format;
    if (!fmt || fmt.type !== 'json_schema' || !fmt.schema) return err(400, 'invalid_request_error', 'this mock only answers structured-output requests');
    const text = body.messages.map((msg) => (typeof msg.content === 'string' ? msg.content
      : (msg.content || []).map((c) => c.text || '').join(''))).join('\n');
    const props = (fmt.schema && fmt.schema.properties) || {};
    let answer, matched = null, kind = 'enquiry';
    if (props.sql || props.answer) {
      // Workflow 11: first call writes SQL for a question, second call writes the answer from the rows
      kind = props.sql ? 'sql' : 'answer';
      const fx = QUESTION_FIXTURES.find((f) => text.includes(`<question>\n${f.question}\n</question>`));
      matched = fx ? fx.id : null;
      if (kind === 'sql') {
        if (!fx) answer = { can_answer: false, sql: null, explanation: '', cannot_answer_reason: 'The local stand-in for the AI only knows the example questions in ai/questions.json.' };
        else if (fx.mock_cannot_answer) answer = { can_answer: false, sql: null, explanation: '', cannot_answer_reason: fx.mock_cannot_answer };
        else {
          const retry = text.includes('<previous_attempt>') && fx.mock_sql_retry;
          answer = { can_answer: true, sql: retry ? fx.mock_sql_retry : fx.mock_sql, explanation: retry ? 'Fixed the column name from the database error.' : 'Reads the reporting views.', cannot_answer_reason: null };
        }
      } else {
        const m = /<rows>\n([\s\S]*?)\n<\/rows>/.exec(text);
        let rows = [];
        try { rows = m ? JSON.parse(m[1]) : []; } catch (e) { rows = []; }
        answer = { answer: fx ? fillAnswer(fx.mock_answer || '', rows) : 'I can only describe the rows the query returned.' };
      }
    } else {
      const fx = AI_FIXTURES.find((f) => text.includes(f.message));
      matched = fx ? fx.id : null;
      const blank = Object.fromEntries(Object.keys(props).map((k) => [k, null]));
      answer = fx ? fx.mock_answer : { ...blank, intent: 'other', items: [], power_supply: 'unknown', install_location: 'unknown',
                                       summary: 'Could not tell what this enquiry is about.', confidence: 'low' };
    }
    const out = JSON.stringify(answer);
    state.llmCalls.push({ at: new Date().toISOString(), model: body.model, kind, prompt_chars: text.length + String(body.system || '').length,
                          matched, prompt_has_email: /[^@\s<]+@[^@\s>]+\.[a-z]{2,}/i.test(text) });
    return send(res, 200, { id: 'msg_mock_' + crypto.randomBytes(8).toString('hex'), type: 'message', role: 'assistant',
      model: body.model, content: [{ type: 'text', text: out }], stop_reason: 'end_turn', stop_sequence: null,
      usage: { input_tokens: Math.ceil((text.length + String(body.system || '').length) / 4), output_tokens: Math.ceil(out.length / 4) } });
  }
  if (p === '/admin/llm-calls' && req.method === 'GET') return send(res, 200, state.llmCalls);

  // --- Google OAuth token endpoint (mock) ---
  // Same contract as https://oauth2.googleapis.com/token for a service account: the caller
  // sends a JWT signed (RS256) with the service account's private key. This mock checks the
  // signature against the local key in gcp/local-service-account.json and the claims, so a
  // wrong signature, audience, scope or lifetime is refused just as Google refuses it.
  if (p === '/gcp/token' && req.method === 'POST') {
    const bad = (d) => send(res, 400, { error: 'invalid_grant', error_description: d });
    if (body.grant_type !== 'urn:ietf:params:oauth:grant-type:jwt-bearer') return send(res, 400, { error: 'unsupported_grant_type' });
    const parts = String(body.assertion || '').split('.');
    if (parts.length !== 3) return bad('Invalid JWT: Token must be a short-lived token and in a reasonable timeframe');
    let key;
    try { key = JSON.parse(fs.readFileSync(process.env.GCP_SA_KEY_FILE || '/gcp/local-service-account.json', 'utf8')); }
    catch (e) { return send(res, 500, { error: 'internal_failure', error_description: 'local service account key missing (run scripts/setup.sh)' }); }
    const ok = crypto.createVerify('RSA-SHA256').update(`${parts[0]}.${parts[1]}`)
      .verify(crypto.createPublicKey(key.private_key), Buffer.from(parts[2], 'base64url'));
    if (!ok) return bad('Invalid JWT Signature.');
    let claims;
    try { claims = JSON.parse(Buffer.from(parts[1], 'base64url').toString()); } catch (e) { return bad('Invalid JWT payload'); }
    const now = Math.floor(Date.now() / 1000);
    if (claims.iss !== key.client_email) return bad('Invalid issuer');
    if (claims.aud !== (process.env.GCP_TOKEN_AUD || 'http://mock-apis:8080/gcp/token')) return bad('Invalid audience');
    if (!/devstorage|cloud-platform/.test(claims.scope || '')) return bad('Invalid scope');
    if (!(claims.exp > now && claims.iat <= now + 60 && claims.exp - claims.iat <= 3600)) {
      return bad('Invalid JWT: Token must be a short-lived token (60 minutes) and in a reasonable timeframe.');
    }
    const token = 'ya29.mock-' + crypto.randomBytes(16).toString('hex');
    state.gcpTokens.push({ at: new Date().toISOString(), iss: claims.iss, scope: claims.scope });
    return send(res, 200, { access_token: token, expires_in: 3599, token_type: 'Bearer' });
  }
  if (p === '/admin/gcp-tokens' && req.method === 'GET') return send(res, 200, state.gcpTokens);

  // --- Chat incoming webhook (stands in for Slack / Zoho Cliq) ---
  if (p === '/chat/webhook' && req.method === 'POST') {
    if (!body.text) return send(res, 400, { ok: false, error: 'no_text' });
    state.chat.push({ at: new Date().toISOString(), text: body.text });
    return send(res, 200, { ok: true });
  }
  if (p === '/chat/messages' && req.method === 'GET') return send(res, 200, state.chat);

  // --- things a person does in the Zoho Books web app, which Books then reports by webhook ---
  if (p === '/admin/books/record-payment' && req.method === 'POST') {
    const inv = state.books.invoices.find((i) => i.invoice_number === body.invoice_number);
    if (!inv) return send(res, 404, { message: `no Books invoice ${body.invoice_number}` });
    const amount = round2(Number(body.amount !== undefined ? body.amount : inv.balance));
    if (inv.status === 'draft') inv.status = 'sent';   // the Books UI marks it sent when you record a payment
    inv.balance = round2(inv.balance - amount);
    inv.status = inv.balance <= 0 ? 'paid' : 'partially_paid';
    const customer = state.books.contacts.find((c) => c.contact_id === inv.customer_id) || {};
    const payment = { payment_id: newId('46449000050'), payment_number: String(state.books.customerpayments.length + 1),
      customer_id: inv.customer_id, customer_name: customer.contact_name || '', payment_mode: body.payment_mode || 'banktransfer',
      amount, unused_amount: 0, date: body.date || nowSydney().slice(0, 10), reference_number: body.reference_number || '',
      description: body.description || 'Recorded in Books', invoices: [{ invoice_id: inv.invoice_id, amount_applied: amount }] };
    state.books.customerpayments.push(payment);
    const rec = booksEvent('customer_payment.created', payment, false);
    const delivery = body.deliver === false ? null : await deliverBooksEvent(rec);
    return send(res, 200, { payment, event: rec.event, delivery });
  }
  if (p === '/admin/books/delete-payment' && req.method === 'POST') {
    const idx = state.books.customerpayments.findIndex((x) => x.payment_id === body.payment_id);
    if (idx < 0) return send(res, 404, { message: `no Books payment ${body.payment_id}` });
    const [payment] = state.books.customerpayments.splice(idx, 1);
    for (const a of payment.invoices) {
      const inv = state.books.invoices.find((i) => i.invoice_id === a.invoice_id);
      if (!inv) continue;
      inv.balance = round2(inv.balance + a.amount_applied);
      inv.status = inv.balance >= inv.total ? 'sent' : 'partially_paid';
    }
    const rec = booksEvent('customer_payment.deleted', payment, false);
    const delivery = body.deliver === false ? null : await deliverBooksEvent(rec);
    return send(res, 200, { payment, event: rec.event, delivery });
  }
  if (p === '/admin/books/deliver' && req.method === 'POST') {   // send (or send again) a stored event
    const rec = state.booksEvents.find((r) => r.event.event_id === body.event_id);
    if (!rec) return send(res, 404, { message: `no event ${body.event_id}` });
    return send(res, 200, await deliverBooksEvent(rec));
  }
  if (p === '/admin/books/events' && req.method === 'GET') return send(res, 200, state.booksEvents);

  // --- Freight carrier (mock, workflow 15) ---
  // A made-up carrier API in the usual shape: quotes that expire, bookings that need an
  // Idempotency-Key, 409 for a stale quote, 429 with Retry-After, and lookup by our reference.
  if (p.startsWith('/freight/v1/')) {
    if ((req.headers.authorization || '') !== `Bearer ${FREIGHT_KEY}`) return send(res, 401, { error: 'unauthorized' });
    state.freight.calls.push({ at: new Date().toISOString(), method: req.method, path: p, key: req.headers['idempotency-key'] || null });
    const priceFor = (b) => round2(95 + 160 * Number(b.volume_m3 || 0) + 0.35 * Number(b.weight_kg || 0)
      + ({ 2: 0, 3: 140, 4: 220, 5: 260, 6: 420, 7: 300 }[String(b.to_postcode || '')[0]] || 0));
    if (p === '/freight/v1/quotes' && req.method === 'POST') {
      if (!/^\d{4}$/.test(String(body.to_postcode || '')) || !(Number(body.volume_m3) > 0)) {
        return send(res, 422, { error: 'invalid_request', message: 'to_postcode (4 digits) and volume_m3 > 0 are required' });
      }
      if (config.freightRejectPostcodes.includes(String(body.to_postcode))) {
        return send(res, 422, { error: 'no_service', message: `We don't deliver to ${body.to_postcode}` });
      }
      const q = { quote_id: 'Q-' + crypto.randomBytes(5).toString('hex'), from_postcode: body.from_postcode, to_postcode: String(body.to_postcode),
                  volume_m3: Number(body.volume_m3), weight_kg: Number(body.weight_kg || 0), price: priceFor(body), currency: 'AUD',
                  expires_at: new Date(Date.now() + config.freightQuoteTtlSeconds * 1000).toISOString() };
      state.freight.quotes.push(q);
      return send(res, 201, q);
    }
    if (p === '/freight/v1/bookings' && req.method === 'GET') {
      const ref = url.searchParams.get('reference');
      return send(res, 200, { bookings: state.freight.bookings.filter((b) => !ref || b.reference === ref) });
    }
    if (p === '/freight/v1/bookings' && req.method === 'POST') {
      const key = req.headers['idempotency-key'];
      if (!key) return send(res, 400, { error: 'idempotency_key_required', message: 'Send an Idempotency-Key header' });
      const fingerprint = JSON.stringify([body.quote_id, body.reference, body.pickup_date]);
      const seen = state.freight.idempotency.get(key);
      if (seen) {
        if (seen.fingerprint !== fingerprint) return send(res, 422, { error: 'idempotency_key_reused', message: 'This key was used for a different booking' });
        return send(res, seen.status, seen.body, { 'Idempotent-Replayed': 'true' });
      }
      if (config.freight429Next > 0) { config.freight429Next--; return send(res, 429, { error: 'rate_limited' }, { 'Retry-After': '30' }); }
      const q = state.freight.quotes.find((x) => x.quote_id === body.quote_id);
      if (!q) return send(res, 404, { error: 'unknown_quote' });
      if (config.freightExpireNext > 0 || Date.parse(q.expires_at) < Date.now()) {
        if (config.freightExpireNext > 0) config.freightExpireNext--;
        return send(res, 409, { error: 'quote_expired', message: 'Ask for a new quote' });
      }
      const booking = { booking_ref: 'FX-' + String(100000 + state.freight.bookings.length + 1), reference: body.reference,
                        quote_id: q.quote_id, to_postcode: q.to_postcode, price: q.price, pickup_date: body.pickup_date,
                        status: 'booked', created_at: new Date().toISOString() };
      state.freight.bookings.push(booking);
      state.freight.idempotency.set(key, { fingerprint, status: 201, body: booking });
      if (config.freightSaveThenTimeoutNext > 0) {
        config.freightSaveThenTimeoutNext--;
        return send(res, 504, { error: 'gateway_timeout' });   // saved, but the caller never hears it
      }
      return send(res, 201, booking);
    }
    const mfb = p.match(/^\/freight\/v1\/bookings\/(FX-\d+)$/);
    if (mfb && req.method === 'DELETE') {
      const b = state.freight.bookings.find((x) => x.booking_ref === mfb[1]);
      if (!b) return send(res, 404, { error: 'unknown_booking' });
      b.status = 'cancelled';
      return send(res, 200, b);
    }
    return send(res, 404, { error: 'not_found' });
  }
  if (p === '/admin/freight' && req.method === 'GET') {
    return send(res, 200, { quotes: state.freight.quotes.length, bookings: state.freight.bookings, calls: state.freight.calls });
  }
  if (p === '/admin/books/purchaseorders' && req.method === 'GET') {
    return send(res, 200, { purchaseorders: state.books.purchaseorders, emails: state.books.poEmails,
                            vendors: state.books.contacts.filter((c) => c.contact_type === 'vendor') });
  }

  // --- test helpers ---
  if (p === '/admin/config' && req.method === 'POST') { Object.assign(config, body); return send(res, 200, config); }
  if (p === '/admin/reset' && req.method === 'POST') {
    resetState();
    Object.assign(config, { contactSearchDelayMs: 0, crmOutage: false, llmOverloaded: 0, booksPaymentOutage: false,
                            booksPaymentFailNext: 0, booksPaymentSaveThenTimeout: 0, booksRetryAfterSeconds: 0,
                            booksPoFailNext: 0, freightQuoteTtlSeconds: 900, freightExpireNext: 0, freight429Next: 0,
                            freightSaveThenTimeoutNext: 0, freightRejectPostcodes: [],
                            booksWebhooks: Boolean(process.env.BOOKS_WEBHOOK_URL) });
    return send(res, 200, { ok: true });
  }
  // Empty CRM and Books, to test scripts/zoho_bootstrap.py from scratch
  if (p === '/admin/empty-zoho' && req.method === 'POST') {
    const keep = { tokens: state.tokens, requests: state.requests, chat: state.chat, llmCalls: state.llmCalls, gcpTokens: state.gcpTokens,
                   booksEvents: state.booksEvents, freight: state.freight };
    state = { ...emptyState(), ...keep };
    return send(res, 200, { ok: true });
  }
  if (p === '/admin/zoho' && req.method === 'GET') {
    return send(res, 200, { crm: Object.fromEntries(Object.entries(state.crm).map(([k, v]) => [k, v.length])),
                            books: { contacts: state.books.contacts.length, items: state.books.items.length, invoices: state.books.invoices.length,
                                     customerpayments: state.books.customerpayments.length, purchaseorders: state.books.purchaseorders.length } });
  }
  if (p === '/admin/requests' && req.method === 'GET') return send(res, 200, state.requests);
  if (p === '/admin/expire-tokens' && req.method === 'POST') { state.tokens.clear(); return send(res, 200, { ok: true }); }

  // --- status page ---
  if (p === '/' || p === '/index.html') return send(res, 200, fs.readFileSync(path.join(__dirname, 'public', 'index.html'), 'utf8'));
  const font = p.match(/^\/fonts\/(plex-sans-(?:400|500|600)\.woff2)$/);
  if (font) {
    res.writeHead(200, { 'Content-Type': 'font/woff2', 'Cache-Control': 'public, max-age=86400' });
    return res.end(fs.readFileSync(path.join(__dirname, 'public', 'fonts', font[1])));
  }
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
