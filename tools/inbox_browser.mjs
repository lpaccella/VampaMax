import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import { setTimeout as pause } from 'node:timers/promises';

const [size, phase] = process.argv.slice(2);
const mobile = size === 'mobile';
const width = mobile ? 390 : 1280;
const height = mobile ? 844 : 1000;
const scratch = process.env.VAMPAMAX_SECRETS_DIR;
const cases = JSON.parse(await fs.readFile(scratch + '/cases.json', 'utf8'));
const scenario = cases[size];
const { company, v1, v2, reason } = scenario;
const site = 'http://127.0.0.1:' + process.env.VAMPAMAX_WEB_PORT;
const endpoint = 'http://127.0.0.1:' + process.env.BROWSER_DEBUG_PORT;
const targets = await (await fetch(endpoint + '/json/list')).json();
const target = targets.find(item => item.type === 'page');
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, { once: true });
  socket.addEventListener('error', () => reject(Error('Chrome DevTools unavailable')), { once: true });
});
const waiting = new Map();
let sequence = 0;
socket.onmessage = ({ data }) => {
  const message = JSON.parse(data);
  const handler = waiting.get(message.id);
  if (!handler) return;
  waiting.delete(message.id);
  clearTimeout(handler.timer);
  message.error ? handler.reject(Error(message.error.message)) : handler.resolve(message.result);
};

function cdp(method, params = {}) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error('Chrome timeout: ' + method)), 15000);
    waiting.set(id, { resolve, reject, timer });
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function page(fn, ...args) {
  const reply = await cdp('Runtime.evaluate', {
    expression: '(' + fn + ')(...' + JSON.stringify(args) + ')', returnByValue: true,
  });
  if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception?.description);
  return reply.result.value;
}

async function check_layout(step) {
  const dimensions = await page(() => {
    const root = document.documentElement;
    const elements = document.querySelectorAll('header, main, footer, .table-wrap, form, article, section, dl');
    return [innerWidth, innerHeight, root.clientWidth, root.scrollWidth,
      [...elements].filter(el => el.getClientRects().length && el.scrollWidth > el.clientWidth)
        .map(el => el.className || el.tagName)];
  });
  assert.deepEqual(dimensions, [width, height, width, width, []], 'Horizontal overflow or viewport at ' + step);
}

// Wait for a new document even when the form redirects back to the same URL.
async function loaded(step) {
  const end = Date.now() + 10000;
  while (Date.now() < end) {
    try {
      if (await page(() => !window.leaving && document.readyState === 'complete' && !!document.querySelector('main'))) {
        await check_layout(step);
        assert.equal(await page(() => !!document.querySelector('[role=alert]')), false, step);
        return;
      }
    } catch (error) {
      if (!/context was destroyed|cannot find context|navigated/i.test(error.message)) throw error;
    }
    await pause(60);
  }
  throw Error('Navigation did not complete: ' + step);
}

async function visit(path) {
  assert.equal(new URL(path, site).origin, site);
  await page(() => { window.leaving = true; });
  const result = await cdp('Page.navigate', { url: site + path });
  assert(!result.errorText, 'Loopback navigation failed');
  await loaded(path);
}

async function visible(selector, ...parts) {
  const found = await page((query, expected) => {
    const el = document.querySelector(query);
    if (!el?.checkVisibility({ visibilityProperty: true, opacityProperty: true })) return false;
    const text = el.innerText.replace(/\s+/g, ' ');
    return expected.every(part => text.includes(part));
  }, selector, parts);
  assert(found, 'Missing visible content in ' + selector + ': ' + parts.join(', '));
}

async function click(caption, scope = 'body', anchor = '') {
  const point = await page((label, parent, hash) => {
    const matches = [...document.querySelector(parent).querySelectorAll('a,button,summary')].filter(
      el => el.getClientRects().length && el.innerText.trim() === label,
    );
    if (matches.length !== 1) throw Error('Expected one visible target: ' + label);
    const el = matches[0];
    el.scrollIntoView({ block: 'center' });
    const bounds = el.getClientRects()[0];
    const x = bounds.x + bounds.width / 2, y = bounds.y + bounds.height / 2;
    if (!el.contains(document.elementFromPoint(x, y))) throw Error('Obstructed click: ' + label);
    const summary = el.matches('summary');
    if (!summary && !hash) window.leaving = true;
    return { x, y, summary };
  }, caption, scope, anchor);
  for (const type of ['mousePressed', 'mouseReleased']) {
    await cdp('Input.dispatchMouseEvent', { type, x: point.x, y: point.y, button: 'left', clickCount: 1 });
  }
  if (anchor) {
    assert.equal(await page(() => location.hash), anchor);
    await visible(anchor);
  }
  if (point.summary || anchor) await check_layout(caption);
  else await loaded(caption);
}

async function fill(name, value, scope = 'body') {
  await page((key, supplied, parent) => {
    const el = document.querySelector(parent).querySelector('[name="' + key + '"]');
    if (!el?.getClientRects().length) throw Error('Missing field: ' + key);
    el.value = supplied;
    if (el.value !== supplied) throw Error('Unexpected field value: ' + key);
    for (const type of ['input', 'change']) el.dispatchEvent(new Event(type, { bubbles: true }));
  }, name, value, scope);
}

async function has_session_cookie() {
  const { cookies } = await cdp('Network.getCookies', { urls: [site] });
  return cookies.some(cookie => cookie.name === 'sessionid');
}

async function login(path) {
  await visible('h1', 'Sign in to VampaMax');
  const markers = Object.values(cases).flatMap(item => [
    item.company, item.v1.version, item.v2.version, item.reason, item.description,
    'H-17.pdf', 'H-19.pdf', 'Assessment #', 'Provenance #', 'Preliminary assessment', 'High priority',
  ]);
  assert(await page((origin, destination, hidden) => {
    const url = new URL(location.href);
    return url.origin === origin && url.pathname === '/accounts/login/' &&
      url.searchParams.get('next') === destination &&
      document.querySelector('input[type=hidden][name=next]')?.value === destination &&
      !hidden.some(marker => document.documentElement.outerHTML.includes(marker));
  }, site, path, markers), 'Incorrect login destination or private data before authentication');
  await fill('username', 'browser-owner');
  await fill('password', (await fs.readFile(scratch + '/password', 'utf8')).trim());
  await click('Sign in');
  assert.equal(await page(() => location.href), site + path);
  assert(await has_session_cookie());
}

async function detail(version) {
  assert.equal(await page(() => location.href), site + version.path);
  await visible('.crumb', company);
  await visible('main > .prompt', 'Assessment #' + version.id + ' ·');
  await visible('h1', 'H-17.pdf');
  await visible('section', 'High priority', 'Low confidence', scenario.description,
    'Uncertainties', 'Suggested checks', version.version, 'Provenance #' + version.provenance, ' UTC');
  await visible('main > .section-head', 'Pending review', 'Review history (0)');
  assert.equal(await page(() => document.querySelector('[name=assessment_id]').value), String(version.id));
  assert.equal(await page(() => document.body.innerText.includes('Historical assessment.')), version === v1);
}

async function listing() {
  await visit('/companies/');
  await login('/companies/');
  await visible('.directory', cases.desktop.company, cases.mobile.company);
  await click(company);
  await visible('h1', company);
  await click('Inbox');
  await visible('.crumb', company);
  await visible('tbody', 'H-16.pdf', 'H-17.pdf', 'H-19.pdf', '1 pending', ' UTC');
  await click('Filters and order');
  await fill('priority', 'high');
  await fill('review_state', 'pending');
  await click('Apply filters');
  await visible('tbody', 'H-17.pdf', 'High priority', 'Low confidence', 'Pending review');
  assert.equal(await page(() => document.querySelectorAll('tbody tr').length), 1);
  await visible('section', 'No pending requests on this page.');
  await click('H-17.pdf');
  await visible('main', 'Inventory for ' + company, 'Evidence timeline', 'H-17.pdf', ' UTC');
  assert.equal(await page(() => document.querySelectorAll('article[id^=observation-]').length), 2);
  await click('Companies', 'header');
  await click(company);
  await click('Inbox');
  await click('All references with pending requests');
  assert.equal(await page(() => document.querySelectorAll('tbody tr').length), 1);
  await visible('tbody', 'H-19.pdf', 'Reference only');
  await click('1 pending', 'tbody', '#request-' + scenario.request);
  await visible('#request-' + scenario.request, 'Awaiting download permission');
  await click('Download permission and history');
  await visible('main', 'Content request #' + scenario.request, company, 'H-19.pdf',
    'Awaiting an owner decision.', 'Allow once', 'No decisions recorded.');
  console.log(size, 'PASS directory, inbox filters, inventory timeline and pending permission');
}

async function browse() {
  await listing();
  await visit(v1.path);
  await detail(v1);
  await click('Open current assessment');
  await detail(v2);
  console.log(size, 'PASS valid session: exact historical alert and current pending assessment');
  await click('Sign out');
  await visible('h1', 'Sign in to VampaMax');
  assert.equal(await has_session_cookie(), false);
  await visit(v1.path);
  await login(v1.path);
  await detail(v1);
  console.log(size, 'PASS signed out: hidden evidence, login and exact return to v1');
}

async function review() {
  assert(await has_session_cookie(), 'Expired session must still have its browser cookie');
  await visit(v1.path);
  await login(v1.path);
  await detail(v1);
  console.log(size, 'PASS expired session: hidden evidence, login and exact return to v1');
  await click('Record a decision', 'main', '#review');
  await fill('state', 'in_review');
  await fill('reason', reason);
  await click('Save decision');
  assert.equal(await page(() => location.href), site + v1.path);
  await visible('main > .section-head', 'In review');
  await click('Review history (1)', 'main', '#history');
  await visible('article', 'Latest decision', 'browser-owner', ' UTC', reason);
  await click('Open current assessment');
  await detail(v2);
  await visible('main', 'No decisions recorded for this assessment.');
  console.log(size, 'PASS v1 decision and history, v2 still pending');
}

async function history() {
  await click('Notifications', 'header');
  await visible('main', 'Notification preferences', 'Disabled in this process');
  await click('Delivery history');
  await visible('#event-' + v1.event, 'Sent', 'Message ID 1', 'Assessment #' + v1.id);
  await fill('status', 'uncertain');
  await click('Apply filters');
  assert.deepEqual(await page(() => [...document.querySelectorAll('article')].map(el => el.id).sort()),
    Object.values(cases).map(item => 'event-' + item.v2.event).sort());
  const event = '#event-' + v2.event;
  await visible(event, 'Private chat ••••', ' UTC', 'Attempt 1 · Delivery uncertain',
    'Timeout after possible submission', 'Telegram receipt None', 'Review pending');
  await click('Review N-' + v2.event, event);
  await fill('reason', scenario.closure, event);
  await fill('verification', scenario.verification, event);
  await click('Close review without resending', event);
  await visible(event, 'Delivery uncertain', 'Review closed without resending',
    'Telegram receipt None', scenario.verification, 'Closing the review does not confirm delivery.');
  await click('Assessment #' + v2.id, event);
  await detail(v2);
  await click('Sign out');
  await visible('h1', 'Sign in to VampaMax');
  console.log(size, 'PASS uncertain delivery, closure without receipt, history link and layout');
}

try {
  await cdp('Page.enable');
  await cdp('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile });
  if (phase === 'browse') {
    const version = await (await fetch(endpoint + '/json/version')).json();
    console.log('BROWSER', version.Browser, size, width + 'x' + height);
    await browse();
  } else if (phase === 'expired') {
    await review();
    await history();
  } else {
    throw Error('Unknown browser phase');
  }
} finally {
  socket.close();
}
