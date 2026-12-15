import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmdirSync, unlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { dispatchNext } from '../hmarket-dispatch.mjs';
import { recordHealth, applyProductButton, formatAlert, productFrom, productKeyboard, readCatalog, reconcile, recoverOthaimAlerts, scanCatalog } from '../hmarket-scanner.mjs';

const catalog = { vendor: 'store-1', district: 'الربوة', city: 'الرياض', darkstore: 'true', sections: ['a', 'b'] };
const product = (price, original = 800) => ({
  sku: 'SKU01', name: 'منتج', price, original, image: 'https://hungerstation.dhmedia.io/test.png',
});
const scan = (state, item, store = catalog, now) => reconcile(state, store, new Map([[item.sku, item]]), { now });
const empty = { version: 1, vendors: {} };
const overnight = Date.parse('2026-12-07T05:00:00+03:00');
const othaimCatalog = { ...catalog, store: { key: 'othaim' } };

test('a drop of at least 55% uses the preceding price and triggers without a store discount', () => {
  let state = scan(empty, product(1000));
  state = scan(state, product(800));
  assert.deepEqual(state.vendors[catalog.vendor].pending, {});
  assert.deepEqual(scan(state, product(361)).vendors[catalog.vendor].pending, {});
  state = scan(state, product(360));
  const alert = state.vendors[catalog.vendor].pending.SKU01;
  assert.equal(alert.drop, 55);
  assert.equal(alert.previous, 800);
  assert.equal(alert.strong, false);
  assert.match(formatAlert(alert, catalog).caption, /55\.00%/);
  assert.match(formatAlert(alert, catalog).caption, /8\.00 SAR/);
  assert.match(formatAlert(alert, catalog).link, /\/product\/SKU01$/);
});

test('does not alert when a discount returns after a one-scan price increase', () => {
  const state = scan(empty, product(600), othaimCatalog, overnight);
  const baseline = state.vendors[catalog.vendor].prices;
  const higherPrice = new Map([['SKU01', product(1500)]]);
  let raised = reconcile(state, othaimCatalog, higherPrice, { baseline, keepUnseen: true, now: overnight });
  raised = reconcile(raised, othaimCatalog, higherPrice, { baseline, keepUnseen: true, now: overnight });
  assert.deepEqual(scan(raised, product(600), othaimCatalog, overnight).vendors[catalog.vendor].pending, {});
  const genuineDrop = scan(raised, product(270), othaimCatalog, overnight).vendors[catalog.vendor].pending.SKU01;
  assert.equal(genuineDrop.previous, 600);
  assert.equal(genuineDrop.drop, 55);
});

test('uses a price increase as the drop reference when seen in two scans', () => {
  let state = scan(empty, product(600), othaimCatalog, overnight);
  state = scan(state, product(1000), othaimCatalog, overnight);
  state = scan(state, product(1000), othaimCatalog, overnight + 15 * 60000);
  const alert = scan(state, product(400), othaimCatalog, overnight + 30 * 60000).vendors[catalog.vendor].pending.SKU01;
  assert.equal(alert.previous, 1000);
  assert.equal(alert.drop, 60);
});

test('scopes rise confirmation to Othaim and Panda between 02:00 and 07:00 in Riyadh', () => {
  for (const [key, time, suppressed] of [
    ['othaim', '01:59:59', false], ['othaim', '02:00:00', true],
    ['panda', '06:59:59', true], ['panda', '07:00:00', false],
    ['hmarket', '05:00:00', false],
  ]) {
    const now = Date.parse(`2026-12-07T${time}+03:00`);
    const store = { ...catalog, store: { key } };
    const raised = scan(scan(empty, product(400), store, now - 60000), product(1000), store, now);
    const returned = scan(raised, product(400), store, now + 60000);
    assert.equal(!returned.vendors[catalog.vendor].pending.SKU01, suppressed, `${key} at ${time}`);
  }
});

test('store discount is strictly above 70% and stable prices do not send again', () => {
  let state = scan(empty, product(240));
  assert.equal(Object.keys(state.vendors[catalog.vendor].pending).length, 0);
  state = scan(state, product(239));
  assert.equal(state.vendors[catalog.vendor].pending.SKU01.strong, true);
  assert.equal(scan(state, product(239)).vendors[catalog.vendor].pending.SKU01.strong, true);
  delete state.vendors[catalog.vendor].pending.SKU01;
  state = scan(state, product(239));
  assert.deepEqual(state.vendors[catalog.vendor].pending, {});
  assert.equal(scan(state, product(238)).vendors[catalog.vendor].pending.SKU01.strong, true);
});

test('pending price drops stay queued at the same price and prices are scoped to the selected store', () => {
  let state = scan(empty, product(1000));
  state = scan(state, product(450));
  assert.equal(scan(state, product(450)).vendors[catalog.vendor].pending.SKU01.drop, 55);
  assert.deepEqual(scan(state, product(800)).vendors[catalog.vendor].pending, {});
  assert.deepEqual(scan(state, product(450), { ...catalog, vendor: 'store-2' }).vendors['store-2'].pending, {});
});

test('discards a queued drop below 55% unless another rule independently qualifies', () => {
  const item = product(600);
  const state = scan(empty, item);
  state.vendors[catalog.vendor].pending.SKU01 = { product: item, drop: 40, previous: 1000, strong: false };
  assert.deepEqual(scan(state, item).vendors[catalog.vendor].pending, {});
  const strong = scan(state, { ...item, original: 3000 }).vendors[catalog.vendor].pending.SKU01;
  assert.equal(strong.strong, true);
  assert.equal(strong.drop, null);
  assert.equal(strong.previous, null);
  assert.doesNotMatch(formatAlert(strong, catalog).caption, /الانخفاض منذ آخر رصد/);
});

test('discovers terminal categories and deduplicates complete pages across categories', async () => {
  const data = { props: { pageProps: {
    vendor: { externalId: catalog.vendor, isDarkstore: true },
    district: { name: { ar: catalog.district } }, city: { name: { ar: catalog.city } },
    categories: [{ id: 'parent', children: [{ id: 'a' }] }, { id: 'b' }, { id: 'a' }],
  } } };
  const scope = readCatalog(`<script id="__NEXT_DATA__">${JSON.stringify(data)}</script>`);
  assert.deepEqual(scope, catalog);
  const item = { sku: 'SKU01', name: 'صنف', price: 5, originalPrice: 10, images: [{ url: product(500).image }] };
  const request = async url => {
    const query = new URL(url).searchParams;
    const first = query.get('categoryId') === 'a';
    const secondPage = query.get('page') === '2';
    return { json: async () => ({
      items: [first && secondPage ? { ...item, sku: 'SKU02' } : { ...item, price: first ? 5 : 4 }],
      meta: { totalCount: first ? 2 : 1, isLastPage: !first || secondPage },
    }) };
  };
  const results = await scanCatalog(scope, { request, pace: 0 });
  assert.equal(results.size, 2);
  assert.equal(results.get('SKU01').price, 400);
  assert.equal(results.get('SKU01').image, item.images[0].url);
});

test('refuses to update from a partial section', async () => {
  const request = async () => ({ json: async () => ({ items: [], meta: { totalCount: 1, isLastPage: true } }) });
  await assert.rejects(scanCatalog(catalog, { request, pace: 0 }), /Incomplete listing/);
});

test('uses tested product link forms for hyphenated and slash-separated SKUs', () => {
  const item = { price: 5, originalPrice: 12, name: 'دريم ووتر علكات للنوم 1قطعة' };
  const link = sku => formatAlert({ product: productFrom({ ...item, sku }), strong: true, drop: null }, catalog).link;
  assert.match(decodeURIComponent(link('DW-002')), /\/دريم-ووتر-علكات-للنوم-1قطعة-DW-002$/);
  assert.match(link('FCC/570703'), /\/FCC%2F570703$/);
});

test('puts the complete product name and unit in Telegram code and on the copy button', () => {
  const name = 'خبز يومي 🍞 & حليب 180 جرام';
  const alert = { product: { ...product(400), name }, strong: true, drop: 25, previous: 600 };
  const { caption, captionEntities } = formatAlert(alert, catalog);
  assert.equal(captionEntities.length, 1);
  const [{ type, offset, length }] = captionEntities;
  assert.equal(type, 'code');
  assert.equal(caption.slice(offset, offset + length), name);
  assert.match(caption.slice(0, offset), /\n\n$/);
  assert.match(caption.slice(offset + length), /^\n💰 /);
  assert.equal(caption.includes('📝'), false);
  assert.deepEqual(productKeyboard('SKU01', 400, 'open', undefined, name).inline_keyboard[1][0].copy_text,
    { text: name });
});

test('keeps the full copyable name when changing block buttons', () => {
  const name = 'فونتي خبز الحليب 180 جرام';
  const state = scan(empty, product(400, 2000));
  const alert = formatAlert({ product: { ...product(400), name }, strong: true, drop: null }, catalog);
  const result = applyProductButton(state, {
    id: 'button', data: 'hm:block:SKU01:400',
    message: { chat: { id: -10012345 }, message_thread_id: 43025, message_id: 17,
      text: alert.caption, entities: alert.captionEntities },
  }, { HMARKET_TELEGRAM_CHAT_ID: '-10012345', HMARKET_TELEGRAM_TOPIC_ID: '43025' });
  assert.equal(result.markup.inline_keyboard[0][0].text, '⏸ محجوب');
  assert.deepEqual(result.markup.inline_keyboard[1][0].copy_text, { text: name });
});

const telegramEnv = { HMARKET_TELEGRAM_CHAT_ID: '-10012345', HMARKET_TELEGRAM_TOPIC_ID: '43025' };
const press = (state, action, price = 1000, topic = 43025, prefix = 'hm') => applyProductButton(state, {
  id: 'button', data: `${prefix}:${action}:SKU01:${price}`,
  message: { chat: { id: -10012345 }, message_thread_id: topic, message_id: 17 },
}, telegramEnv);

test('uses the Amazon block menu and keeps only callbacks in the keyboard', () => {
  const state = scan(empty, product(1000, 4000));
  assert.equal(productKeyboard('SKU01', 1000).inline_keyboard[0][0].text, '⏳ حجب مؤقت');
  assert.equal(productKeyboard('SKU01', 1000).inline_keyboard.flat().some(button => button.url), false);
  assert.equal(press(state, 'block', 1000, 43026), null);
  assert.equal(state.vendors[catalog.vendor].pending.SKU01.product.price, 1000);
  assert.match(press(state, 'block').note, /9\.50 SAR/);
  assert.deepEqual(state.vendors[catalog.vendor].pending, {});
  assert.equal(press(state, 'block', 970).markup.inline_keyboard[0][0].text, '⏸ محجوب');
  assert.equal(state.storeBlocks.hmarket.SKU01.price, 1000);
  assert.equal(press(state, 'edit').markup.inline_keyboard[0][0].text, '✅ فك الحجب');
  assert.equal(press(state, 'back').markup.inline_keyboard[0][0].text, '⏸ محجوب');
  assert.equal(press(state, 'unblock').markup.inline_keyboard[0][0].text, '⏳ حجب مؤقت');
  assert.deepEqual(state.storeBlocks.hmarket, {});
});

test('blocks store discounts until exactly 5% below the saved block price and sends a release alert', () => {
  let state = scan(empty, product(1000, 4000));
  press(state, 'block');
  state = scan(state, product(951, 4000));
  assert.deepEqual(state.vendors[catalog.vendor].pending, {});
  assert.equal(state.vendors[catalog.vendor].prices.SKU01.price, 951);
  state = scan(state, product(950, 1000));
  assert.deepEqual(state.storeBlocks.hmarket, {});
  const alert = state.vendors[catalog.vendor].pending.SKU01;
  assert.deepEqual(alert.released, { price: 1000, messageId: 17 });
  assert.equal(alert.drop, null);
  assert.match(formatAlert(alert, catalog).caption, /رجع التنبيه بعد تحسن السعر/);
  assert.ok(scan(state, product(940, 1000)).vendors[catalog.vendor].pending.SKU01.released);
  delete state.vendors[catalog.vendor].pending.SKU01;
  assert.deepEqual(scan(state, product(950, 1000)).vendors[catalog.vendor].pending, {});
});

test('keeps separate prices and block buttons for the same SKU in both stores', () => {
  const othaim = {
    ...catalog, vendor: 'store-2', darkstore: 'false', district: 'ام سليم',
    store: { key: 'othaim', name: 'العثيم', path: '/sa-ar/supermarkets/al-othaim-65969', callback: 'ot' },
  };
  let state = { ...empty, blocks: { LEGACY: { price: 1200, messageId: 8 } } };
  state = scan(state, product(1000, 4000));
  state = scan(state, product(800, 800), othaim);
  state = scan(state, product(360, 800), othaim);
  const alert = state.vendors[othaim.vendor].pending.SKU01;
  assert.equal(alert.drop, 55);
  assert.equal(alert.previous, 800);
  assert.equal(state.vendors[catalog.vendor].prices.SKU01.price, 1000);
  assert.equal(state.storeBlocks.hmarket.LEGACY.price, 1200);
  assert.match(formatAlert(alert, othaim).caption, /المتجر: العثيم/);
  assert.match(formatAlert(alert, othaim).link, /\/supermarkets\/al-othaim-65969\/product\/SKU01$/);
  assert.match(productKeyboard('SKU01', 360, 'open', othaim.store).inline_keyboard[0][0].callback_data, /^ot:/);
  press(state, 'block');
  assert.ok(state.vendors[othaim.vendor].pending.SKU01);
  press(state, 'block', 360, 43025, 'ot');
  assert.equal(state.storeBlocks.othaim.SKU01.price, 360);
  assert.equal(state.storeBlocks.hmarket.SKU01.price, 1000);
  assert.deepEqual(state.vendors[othaim.vendor].pending, {});
});

function runRateLimitTest(mode) {
  const dir = mkdtempSync(join(tmpdir(), 'hmarket-rates-'));
  const statePath = join(dir, 'state.json');
  const logPath = join(dir, 'events.txt');
  try {
    const fixture = new URL('fixtures/hmarket-rate-limit.mjs', import.meta.url).href;
    const scanner = fileURLToPath(new URL('../hmarket-scanner.mjs', import.meta.url));
    const result = spawnSync(process.execPath, ['--import', fixture, scanner, '--send'], {
      timeout: 35000,
      encoding: 'utf8',
      env: {
        ...process.env,
        HMARKET_STATE_PATH: statePath,
        HMARKET_CHECKPOINT_SCRIPT: '',
        HMARKET_SAMPLE_SECTIONS: '',
        HMARKET_CATEGORY_URL: '',
        HMARKET_TELEGRAM_BOT_TOKEN: 'test-token',
        HMARKET_TELEGRAM_CHAT_ID: '-100123456',
        HMARKET_TELEGRAM_TOPIC_ID: '43025',
        SCANNER_EVENTS: logPath,
        SCANNER_RATE_TEST: mode,
      },
    });
    assert.equal(result.status, 0, result.error?.message ?? result.stderr);
    return {
      state: JSON.parse(readFileSync(statePath, 'utf8')),
      events: readFileSync(logPath, 'utf8').trim().split('\n'),
    };
  } finally {
    for (const file of [statePath, logPath]) {
      try { unlinkSync(file); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    }
    rmdirSync(dir);
  }
}

test('a button edit waiting on 429 does not block the scan or the next photo', () => {
  const { state, events } = runRateLimitTest('short');
  assert.deepEqual(events.filter(event => event.startsWith('send-')), ['send-429', 'send-429', 'send-429', 'send-ok']);
  assert.ok(events.indexOf('edit-429') < events.indexOf('catalog-market'));
  assert.ok(events.indexOf('catalog-market') < events.indexOf('edit-ok'));
  assert.equal(state.telegramOffset, 2);
  assert.equal(state.storeBlocks.hmarket.SKU01.price, 350);
  assert.deepEqual(state.vendors.market.pending, {});
});

test('a long Telegram 429 leaves photos queued for the following run', () => {
  const { state, events } = runRateLimitTest('long');
  assert.deepEqual(events.filter(event => event.startsWith('send-')), ['send-429']);
  assert.deepEqual(events.filter(event => event.startsWith('catalog-')), ['catalog-market', 'catalog-othaim', 'catalog-panda']);
  assert.ok(state.telegramSendRetryAt > Date.now());
  assert.deepEqual(Object.keys(state.vendors.market.pending), ['SKU01', 'SKU02']);
});

test('an unconfirmed photo is deferred while the next photo is delivered', () => {
  const { state, events } = runRateLimitTest('transport');
  assert.deepEqual(events.filter(event => event.startsWith('send-')), ['send-unconfirmed', 'send-ok']);
  assert.deepEqual(Object.keys(state.vendors.market.pending), ['SKU01']);
  const alert = state.vendors.market.pending.SKU01;
  assert.ok(alert.photoRetryAt > Date.now());
  const next = scan(state, alert.product, { ...catalog, vendor: 'market' });
  assert.equal(next.vendors.market.pending.SKU01.photoRetryAt, alert.photoRetryAt);
});

test('sends a text alert after four image download failures or Telegram photo rejections', () => {
  for (const [mode, failure] of [['photo-missing', 'photo-404'], ['photo-rejected', 'send-photo-rejected']]) {
    const { state, events } = runRateLimitTest(mode);
    assert.deepEqual(events.filter(event => !event.startsWith('catalog-')), [
      ...Array(4).fill(failure), 'send-text',
    ]);
    assert.deepEqual(state.vendors.market.pending, {});
  }
});

test('starts Telegram delivery during scanning and takes the biggest available discount next', () => {
  const { state, events } = runRateLimitTest('priority');
  assert.deepEqual(events.filter(event => event.startsWith('send-')), ['send-EARLY', 'send-HIGH', 'send-LOW']);
  assert.ok(events.indexOf('send-EARLY') < events.indexOf('later-section-read'));
  assert.deepEqual(state.vendors.market.pending, {});
});

test('warns at 700 new alerts, sends beyond 40 in priority order, and holds the rest after scanning', () => {
  const { state, events } = runRateLimitTest('bulk');
  const deliveries = events.filter(event => event.startsWith('send-'));
  assert.deepEqual(deliveries.slice(0, 3), ['send-EARLY', 'send-bulk-warning', 'send-THRESHOLD']);
  const othaimDeliveries = deliveries.filter(event => event !== 'send-bulk-warning' && event !== 'send-PANDA01');
  assert.ok(othaimDeliveries.length > 40);
  assert.ok(deliveries.includes('send-PANDA01'));
  assert.ok(events.indexOf('send-EARLY') < events.indexOf('threshold-section-read'));
  const pending = Object.keys(state.vendors.othaim.pending).length;
  assert.ok(pending > 0);
  assert.equal(pending + othaimDeliveries.length, 701);
  assert.equal(state.bulkAlertVendors.othaim, true);
  assert.equal(state.vendors.othaim.prices.AFTER.price, 200);
  assert.equal(state.bulkAlertWarnings, undefined);
});

test('does not stop a batch with 699 different products even when a SKU appears in two sections', () => {
  const { state, events } = runRateLimitTest('bulk-below');
  assert.deepEqual(events.filter(event => event.startsWith('send-')), ['send-EARLY']);
  assert.equal(Object.keys(state.vendors.othaim.pending).length, 699);
  assert.equal(state.bulkAlertWarnings, undefined);
});

test('recovers an incident alert once and skips a changed price and an already-sent product', () => {
  const products = new Map([['SKU01', product(200)], ['CHANGED', { ...product(900), sku: 'CHANGED' }],
    ['SENT', { ...product(200), sku: 'SENT' }], ['BELOW', { ...product(600), sku: 'BELOW' }]]);
  const state = reconcile(empty, othaimCatalog, products);
  state.vendors[catalog.vendor].pending = {};
  const recovery = { vendor: catalog.vendor, products: Object.fromEntries(
    [...products.keys()].map(sku => [sku, { price: sku === 'BELOW' ? 600 : 200, previous: 1000 }]),
  ) };
  const sent = new Map([['SENT', null]]);
  assert.deepEqual(recoverOthaimAlerts(state, othaimCatalog, products, sent, recovery), ['SKU01']);
  assert.equal(state.vendors[catalog.vendor].pending.SKU01.drop, 80);
  assert.deepEqual(recoverOthaimAlerts(state, othaimCatalog, products, sent, recovery), []);
});

test('scans Panda with the existing bot and uses its own caption, link, and block button', () => {
  const { state, events } = runRateLimitTest('panda');
  assert.deepEqual(events.filter(event => event.startsWith('send-')), ['send-panda']);
  assert.equal(state.vendors.panda.store, 'panda');
  assert.deepEqual(state.vendors.panda.pending, {});
  assert.equal(state.vendors.panda.prices.SKU01.price, 350);
  assert.equal(state.vendors.market.prices.SKU01.strong, false);
  assert.equal(state.vendors.othaim.prices.SKU01.strong, false);
  assert.ok(press(state, 'block', 350, 43025, 'pd'));
  assert.equal(state.storeBlocks.panda.SKU01.price, 350);
  assert.deepEqual(state.storeBlocks.hmarket, {});
  assert.deepEqual(state.storeBlocks.othaim, {});
});

test('quantity-only offers survive the queue and alert once until the promo changes', () => {
  const item = { sku: 'SKU01', name: 'منتج', price: 5.50, originalPrice: 5.50 };
  const offer = productFrom({ ...item, activePromotions: [{
    quantity: 2, discountType: null, discountValue: 0, weightedDiscountValue: 0,
  }] });
  let state = scan(empty, offer);
  let pending = state.vendors[catalog.vendor].pending;
  assert.equal(pending.SKU01.strong, false);
  assert.equal(pending.SKU01.drop, null);
  assert.match(formatAlert(pending.SKU01, catalog).caption, /تحقّق من سعر العرض في التطبيق/);
  state = scan(state, offer);
  pending = state.vendors[catalog.vendor].pending;
  assert.ok(pending.SKU01);
  delete pending.SKU01;
  state = scan(state, offer);
  assert.deepEqual(state.vendors[catalog.vendor].pending, {});
  state = scan(state, productFrom(item));
  state = scan(state, offer);
  assert.ok(state.vendors[catalog.vendor].pending.SKU01);
});

test('can alert on a quantity offer discovered after treating the same SKU as a normal discount', () => {
  const item = { sku: 'SKU01', name: 'منتج', price: 2.5, originalPrice: 10 };
  let state = scan(empty, productFrom(item));
  delete state.vendors[catalog.vendor].pending.SKU01;
  const sent = new Map([['SKU01', null]]);
  const offer = productFrom({ ...item, activePromotions: [{ quantity: 2 }] });
  state = reconcile(state, catalog, new Map([[offer.sku, offer]]), { baseline: {}, keepUnseen: true, sent });
  const queued = state.vendors[catalog.vendor].pending.SKU01;
  assert.equal(queued.strong, false);
  assert.equal(queued.quantityOffers[0].quantity, 2);
});

test('all three stores send quantity alerts with the correct known value or manual-check message', () => {
  const { state, events } = runRateLimitTest('quantity');
  assert.deepEqual(events.filter(event => event.startsWith('send-')).sort(), [
    'send-market-quantity', 'send-othaim-quantity', 'send-panda-quantity',
  ]);
  for (const vendor of Object.values(state.vendors)) {
    assert.deepEqual(vendor.pending, {});
    assert.ok(vendor.prices.SKU01.quantitySignature);
  }
});

test('stages bad pages separately, retries four times and continues with later sections', async () => {
  const calls = [], skipped = [], committed = [];
  const request = async url => {
    const id = new URL(url).searchParams.get('categoryId');
    calls.push(id);
    const complete = id === 'c' || (id === 'a' && calls.length === 4);
    return Response.json({ items: [{ sku: id, name: id, price: complete ? 7 : 1 }],
      meta: { totalCount: complete ? 1 : 2, isLastPage: true } });
  };
  const products = await scanCatalog({ ...catalog, sections: ['a', 'b', 'c'] }, {
    request, pace: 0, onIncomplete: id => skipped.push(id),
    onSection: items => committed.push(...items.values()),
  });
  assert.deepEqual(calls, [...'aaaabbbbc']);
  assert.deepEqual(skipped, ['b']);
  assert.deepEqual([...products.keys()], ['a', 'c']);
  assert.deepEqual(committed.map(p => p.price), [700, 700]);
});

test('one incident after three consecutive failures and one recovery across restarts', async () => {
  let state = {};
  const messages = [];
  for (const id of [1, 2, 3, 4, 5, 5, 6, 7, 8, 9]) {
    await recordHealth(state, String(id), id === 3 || id >= 8 ? 'success' : 'failure',
      'بندة', () => {}, text => messages.push([id, text]));
    state = structuredClone(state);
  }
  assert.deepEqual(messages.map(([id]) => id), [6, 8]);
  assert.match(messages[0][1], /بندة/);
  assert.match(messages[1][1], /بنجاح/);
});

const chain = { event: 'workflow_dispatch', display_title: 'HMarket continuous', id: 1, status: 'completed' };
test('dispatch retries transient errors with backoff and checks again for a queued successor', async () => {
  const waits = [];
  let calls = 0;
  const options = { current: '1', list: () => [chain], wait: ms => waits.push(ms),
    dispatch() { if (++calls < 4) throw new Error('HTTP 500'); } };
  await dispatchNext(options);
  assert.equal(calls, 4);
  assert.deepEqual(waits, [10000, 20000, 40000]);
  calls = 0;
  await dispatchNext({ ...options, list: () => calls ? [{ ...chain, id: 2, status: 'queued' }] : [chain] });
  assert.equal(calls, 1);
});

test('watchdog only resumes a stopped continuous chain', async () => {
  let calls = 0;
  const check = (...runs) => dispatchNext({ watchdog: true, current: '9', list: () => runs, dispatch: () => calls++ });
  await check();
  await check({ ...chain, status: 'in_progress' });
  await check({ ...chain, conclusion: 'cancelled' });
  await check({ ...chain, display_title: 'HMarket single scan' });
  assert.equal(calls, 0);
  await check({ ...chain, conclusion: 'failure' });
  assert.equal(calls, 1);
});

test('backup respects manual mode, cancellation, active scans and dispatch propagation', async () => {
  const calls = [];
  const check = (...runs) => dispatchNext({ watchdog: true, current: '99',
    list: () => runs, dispatch: id => calls.push(id) });
  const old = { ...chain, conclusion: 'success', updated_at: '2025-01-01T00:00:00Z' };
  await check({ ...old, id: 2, display_title: 'HMarket single scan' }, old);
  await check({ ...old, id: 2, conclusion: 'cancelled' }, old);
  await check({ ...old, id: 2, status: 'queued' }, old);
  await check({ ...old, updated_at: new Date().toISOString() });
  assert.deepEqual(calls, []);
  await check(old);
  await check({ ...old, id: 3, conclusion: 'timed_out' });
  assert.deepEqual(calls, ['1', '3']);
});

test('HungerStation recovers only an explicitly continuous Amazon run', async () => {
  const recovered = [];
  const run = { ...chain, display_title: 'Amazon fast continuous', conclusion: 'failure' };
  const check = (...runs) => dispatchNext({ amazon: true, watchdog: true, current: '999',
    list: () => runs, dispatch: id => recovered.push(id) });
  for (const status of ['pending', 'waiting', 'queued', 'in_progress']) {
    await check({ ...run, status, id: 2 }, run);
  }
  await check({ ...run, id: 2, conclusion: 'cancelled' }, run);
  await check({ ...run, id: 2, display_title: 'Amazon fast single scan' }, run);
  await check({ ...run, display_title: 'Amazon.sa fast scanners (test)' });
  await check({ ...run, display_title: 'HMarket continuous' });
  assert.deepEqual(recovered, []);
  await check(run);
  assert.deepEqual(recovered, ['1']);
});
