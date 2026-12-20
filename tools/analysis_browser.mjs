import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import { setTimeout as pause } from 'node:timers/promises';

const phase = process.argv[2];
const endpoint = `http://127.0.0.1:${process.env.BROWSER_DEBUG_PORT}`;
const site = `http://127.0.0.1:${process.env.VAMPAMAX_WEB_PORT}`;
const targets = await (await fetch(endpoint + '/json/list')).json();
const target = targets.find(item => item.type === 'page');
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, { once: true });
  socket.addEventListener('error', reject, { once: true });
});
const waiting = new Map();
let sequence = 0;
socket.onmessage = ({ data }) => {
  const message = JSON.parse(data);
  const handler = waiting.get(message.id);
  if (!handler) return;
  waiting.delete(message.id);
  message.error ? handler.reject(Error(message.error.message)) : handler.resolve(message.result);
};
function cdp(method, params = {}) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    waiting.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
async function page(fn, ...args) {
  const reply = await cdp('Runtime.evaluate', {
    expression: `(${fn})(...${JSON.stringify(args)})`, returnByValue: true,
  });
  if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception?.description);
  return reply.result.value;
}
async function shown(text) {
  const end = Date.now() + 10000;
  do {
    try {
      if (await page(value => document.body?.innerText.includes(value), text)) return;
    } catch (error) {
      if (!/context|navigat|frame/i.test(error.message)) throw error;
    }
    await pause(100);
  } while (Date.now() < end);
  throw Error(`Missing visible text: ${text}`);
}
async function click(caption, expected) {
  const point = await page(label => {
    const matches = [...document.querySelectorAll('a,button')].filter(
      element => element.innerText.trim() === label && element.getClientRects().length,
    );
    if (matches.length !== 1) throw Error(`Expected one visible target: ${label} (${matches.length})`);
    const element = matches[0];
    element.scrollIntoView({ block: 'center' });
    const bounds = element.getBoundingClientRect();
    const x = bounds.x + bounds.width/2, y = bounds.y + bounds.height/2;
    if (!element.contains(document.elementFromPoint(x, y))) throw Error('Obstructed click');
    return { x, y };
  }, caption);
  for (const type of ['mousePressed', 'mouseReleased']) {
    await cdp('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount: 1 });
  }
  await shown(expected);
  console.log('CLICK', caption, '=>', await page(() => location.pathname));
}
async function fill(name, value) {
  await page((key, supplied) => {
    const element = document.querySelector(`[name="${key}"]`);
    if (!element) throw Error('Missing field ' + key);
    element.value = supplied;
    element.dispatchEvent(new Event('input', { bubbles: true }));
    element.dispatchEvent(new Event('change', { bubbles: true }));
  }, name, value);
}
async function totals(expected) {
  const values = await page(() => Object.fromEntries([...document.querySelectorAll('main > dl:first-of-type dt')].map(
    dt => [dt.innerText, dt.nextElementSibling.innerText],
  )));
  for (const [label, amount] of Object.entries(expected)) assert.equal(Number(values[label]), amount, label);
  console.log('VISIBLE TOTALS', JSON.stringify(values));
}
async function capture(name = phase) {
  await page(() => scrollTo(0, 0));
  const shot = await cdp('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
  await fs.writeFile(`${process.env.BROWSER_EVIDENCE_DIR}/${name}.png`, Buffer.from(shot.data, 'base64'));
}

try {
  await cdp('Page.enable');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 1280, height: 1000, deviceScaleFactor: 1, mobile: false });
  if (phase === 'proposal') {
    const version = await (await fetch(endpoint + '/json/version')).json();
    console.log('BROWSER', version.Browser, 'fresh disposable profile');
    await cdp('Page.navigate', { url: site + '/companies/' });
    await shown('Sign in to VampaMax');
    await fill('username', 'browser-owner');
    await fill('password', 'FictionalBrowser6!');
    await click('Sign in', 'Fictional Stage Six');
    await click('Fictional Stage Six', 'Initial analysis batches');
    await click('Initial analysis batches', 'GitHub · Version 1');
    await click('GitHub · Version 1', 'Status: Pending');
    await click('Reject this batch version', 'Status: Rejected');
    await click('Request decision again on the same estimate', 'Status: Pending');
    await shown('GitHub · Version 2');
  } else if (phase === 'accept') {
    await shown('GitHub · Version 2');
    await click('Accept this batch version', 'Status: Accepted');
  } else if (phase === 'increase') {
    await click('Fictional Stage Six', 'Analysis budget');
    await click('Analysis budget', 'Available balance (USD)');
    await totals({ 'Limit (USD)': 10, 'Available balance (USD)': 4, 'Consumed (USD)': 6, 'Reserved (USD)': 0 });
    await capture('waiting');
    await fill('limit_usd', '13');
    await click('Increase limit', 'Available balance (USD)');
    // Saving redirects to the same URL. Wait for the new limit, not old text.
    const end = Date.now()+10000;
    while (Date.now() < end) {
      if (await page(() => [...document.querySelectorAll('dt')].find(x => x.innerText === 'Limit (USD)')?.nextElementSibling.innerText.startsWith('13'))) break;
      await pause(100);
    }
    await totals({ 'Limit (USD)': 13, 'Available balance (USD)': 7, 'Consumed (USD)': 6 });
  } else if (phase === 'complete') {
    await cdp('Page.reload');
    await shown('No pending budget reservations.');
    await totals({ 'Limit (USD)': 13, 'Available balance (USD)': 0, 'Consumed (USD)': 13, 'Reserved (USD)': 0 });
  } else {
    throw Error('Unknown browser phase');
  }
  await capture();
} finally {
  socket.close();
}
