import assert from 'node:assert/strict';
import { appendFileSync, readFileSync } from 'node:fs';
import { createRequire, syncBuiltinESMExports } from 'node:module';

const mode = process.env.SCANNER_RATE_TEST;
const exerciseButtons = mode === 'short';
const exercisePriority = mode === 'priority';
const exerciseFallback = mode === 'photo-missing' || mode === 'photo-rejected';
const exerciseBulk = mode === 'bulk' || mode === 'bulk-below';
const bulkSections = mode === 'bulk' ? ['early', 'near', 'threshold', 'after'] : ['early', 'near'];
const log = event => appendFileSync(process.env.SCANNER_EVENTS, event + '\n');
let allowCatalog;
let allowEdit;
const firstEdit = new Promise(resolve => { allowCatalog = resolve; });
const firstPhoto = new Promise(resolve => { allowEdit = resolve; });
let edits = 0;
let photos = 0;
let warningSent = false;
let finishBulkScan;
const bulkHasSentOver40 = new Promise(resolve => { finishBulkScan = resolve; });
if (mode === 'bulk') {
  const timers = createRequire(import.meta.url)('node:timers/promises');
  const wait = timers.setTimeout;
  timers.setTimeout = (delay, ...args) => wait(delay === 5000 ? (warningSent ? 10 : 3500) :
    delay === 4500 && warningSent ? 10 : delay, ...args);
  syncBuiltinESMExports();
}
const success = result => Response.json({ ok: true, result });
const limited = delay => Response.json({ ok: false, parameters: { retry_after: delay } }, { status: 429 });

globalThis.fetch = async (url, options) => {
  const target = new URL(url);
  if (target.hostname === 'hungerstation.com' && target.pathname.includes('/category/')) {
    if (exerciseButtons) await firstEdit;
    const market = target.pathname.includes('/hmarket/');
    const vendor = market ? 'market' : target.pathname.includes('/panda-59709/') ? 'panda' : 'othaim';
    const props = {
      vendor: { externalId: vendor, isDarkstore: market },
      city: { name: { ar: 'الرياض' } },
      district: { name: { ar: { market: 'الربوة', othaim: 'أم سليم', panda: 'المعذر الشمالي' }[vendor] } },
      categories: exerciseBulk && vendor === 'othaim' ? bulkSections.map(id => ({ id })) :
        exercisePriority && market ? [{ id: 'early' }, { id: 'later' }] : [{ id: 'section' }],
    };
    log(`catalog-${vendor}`);
    return new Response('<script id="__NEXT_DATA__">' + JSON.stringify({ props: { pageProps: props } }) + '</script>');
  }
  if (target.hostname === 'hungerstation.com') {
    const vendor = target.searchParams.get('vendorId');
    const market = vendor === 'market';
    assert.equal(target.searchParams.get('isDarkstore'), String(market));
    if (exerciseBulk) {
      if (mode === 'bulk' && vendor === 'panda') await bulkHasSentOver40;
      const section = target.searchParams.get('categoryId');
      const page = Number(target.searchParams.get('page'));
      let totalCount = 1;
      let skus = [vendor === 'panda' ? 'PANDA01' : 'EARLY'];
      if (vendor === 'othaim' && section === 'near') {
        await firstPhoto;
        totalCount = 699;
        const first = (page - 1) * 100;
        skus = Array.from({ length: Math.min(100, totalCount - first) }, (_, index) =>
          first + index ? `BULK${first + index}` : 'EARLY');
      } else if (vendor === 'othaim' && section === 'threshold') {
        const saved = JSON.parse(readFileSync(process.env.HMARKET_STATE_PATH, 'utf8'));
        assert.equal(saved.bulkAlertWarnings, undefined);
        skus = ['THRESHOLD'];
        log('threshold-section-read');
      } else if (vendor === 'othaim' && section === 'after') {
        skus = ['AFTER'];
      }
      const items = skus.map(sku => ({
        sku, name: sku, price: sku === 'THRESHOLD' ? 1 : 2, originalPrice: market ? 2 : 10,
        images: [{ url: 'https://hungerstation.dhmedia.io/photo.png' }],
      }));
      return Response.json({ items, meta: { totalCount, isLastPage: page * 100 >= totalCount } });
    }
    if (exercisePriority) {
      const section = target.searchParams.get('categoryId');
      if (section === 'later') {
        await firstPhoto;
        log('later-section-read');
      }
      const skus = !market ? [['OTHER', 10]] : section === 'early'
        ? [['EARLY', 2.9]] : [['LOW', 2.5], ['HIGH', 1]];
      const items = skus.map(([sku, price]) => ({
        sku, name: sku, price, originalPrice: 10,
        images: [{ url: 'https://hungerstation.dhmedia.io/photo.png' }],
      }));
      return Response.json({ items, meta: { totalCount: items.length, isLastPage: true } });
    }
    const discountStore = mode === 'panda' ? vendor === 'panda' : market;
    const items = (market && !exerciseFallback ? ['SKU01', 'SKU02'] : ['SKU01']).map(sku => ({
      sku, name: sku, price: 3.50, originalPrice: mode !== 'quantity' && discountStore ? 14 : 3.50,
      images: [{ url: 'https://hungerstation.dhmedia.io/photo.png' }],
      activePromotions: mode === 'quantity' && sku === 'SKU01' ? [{
        market: { quantity: 2, discountType: null, discountValue: 0 },
        othaim: { quantity: 3, discountType: 'PERCENTAGE', discountValue: 15 },
        panda: { quantity: 4, bundlePrice: 11.99 },
      }[vendor]] : [],
    }));
    return Response.json({ items, meta: { totalCount: items.length, isLastPage: true } });
  }
  if (target.hostname === 'hungerstation.dhmedia.io') {
    if (mode === 'photo-missing') {
      log('photo-404');
      return new Response(null, { status: 404 });
    }
    return new Response('mock bytes', { headers: { 'content-type': 'image/png' } });
  }
  assert.equal(target.hostname, 'api.telegram.org');
  if (target.pathname.endsWith('/sendPhoto')) {
    photos++;
    const plainCaption = options.body.get('caption');
    const [name] = JSON.parse(options.body.get('caption_entities'));
    assert.equal(name.type, 'code');
    const title = plainCaption.split('\n\n')[1].split('\n')[0];
    assert.equal(plainCaption.slice(name.offset, name.offset + name.length), title);
    const copy = JSON.parse(options.body.get('reply_markup')).inline_keyboard[1][0];
    assert.deepEqual(copy.copy_text, { text: title });
    if (exerciseBulk) {
      log(`send-${title}`);
      allowEdit();
      if (photos >= 46) finishBulkScan();
      return mode === 'bulk-below' ? limited(120) : success({ message_id: photos });
    }
    if (mode === 'photo-rejected') {
      log('send-photo-rejected');
      return Response.json({ ok: false, description: 'Bad Request: IMAGE_PROCESS_FAILED' }, { status: 400 });
    }
    if (mode === 'quantity') {
      const caption = options.body.get('caption');
      assert.match(caption, /عرض كمية/);
      if (caption.includes('المتجر: هنقرماركت')) {
        assert.match(caption, /اشترِ 2 • تحقّق من سعر العرض في التطبيق/);
        log('send-market-quantity');
      } else if (caption.includes('المتجر: العثيم')) {
        assert.match(caption, /اشترِ 3 بخصم 15%/);
        log('send-othaim-quantity');
      } else {
        assert.match(caption, /المتجر: بندة/);
        assert.match(caption, /اشترِ 4 بسعر 11\.99 ريال/);
        log('send-panda-quantity');
      }
      return success({ message_id: photos });
    }
    if (mode === 'panda') {
      const caption = options.body.get('caption');
      assert.match(caption, /المتجر: بندة/);
      assert.match(caption, /المعذر الشمالي/);
      assert.match(caption, /\/supermarkets\/panda-59709\/product\/SKU01/);
      assert.match(JSON.parse(options.body.get('reply_markup')).inline_keyboard[0][0].callback_data, /^pd:block:/);
      assert.equal(options.body.get('photo').type, 'image/png');
      log('send-panda');
      return success({ message_id: photos });
    }
    if (exercisePriority) {
      const sku = options.body.get('caption').match(/\/product\/(EARLY|LOW|HIGH)/)?.[1];
      assert.ok(sku);
      log(`send-${sku}`);
      allowEdit();
      return success({ message_id: photos });
    }
    const expectedSku = exerciseButtons || photos > 1 && mode === 'transport' ? 'SKU02' : 'SKU01';
    assert.match(options.body.get('caption'), new RegExp(`/product/${expectedSku}`));
    if (mode === 'transport' && photos === 1) {
      log('send-unconfirmed');
      throw new DOMException('simulated timeout after starting upload', 'TimeoutError');
    }
    const rateLimited = mode === 'long' || exerciseButtons && photos <= 3;
    log(rateLimited ? 'send-429' : 'send-ok');
    allowEdit();
    return rateLimited ? limited(mode === 'long' ? 120 : 0) : success({ message_id: 20 });
  }
  const payload = JSON.parse(options.body);
  if (target.pathname.endsWith('/sendMessage')) {
    if (mode === 'bulk') {
      assert.equal(String(payload.chat_id), '-100123456');
      assert.equal(String(payload.message_thread_id), '43025');
      assert.match(payload.text, /العثيم.*أم سليم/);
      assert.match(payload.text, /700 منتج/);
      assert.equal(payload.reply_markup, undefined);
      log('send-bulk-warning');
      warningSent = true;
      return success({ message_id: 30 });
    }
    assert.ok(exerciseFallback);
    assert.equal(String(payload.chat_id), '-100123456');
    assert.equal(String(payload.message_thread_id), '43025');
    assert.match(payload.text, /\/product\/SKU01/);
    const [name] = payload.entities;
    assert.equal(name.type, 'code');
    assert.equal(payload.text.slice(name.offset, name.offset + name.length), 'SKU01');
    assert.equal(payload.link_preview_options.is_disabled, true);
    const [[block], [copy]] = payload.reply_markup.inline_keyboard;
    assert.equal(block.callback_data, 'hm:block:SKU01:350');
    assert.deepEqual(copy.copy_text, { text: 'SKU01' });
    log('send-text');
    return success({ message_id: 30 });
  }
  if (target.pathname.endsWith('/getUpdates')) {
    return success(!exerciseButtons || payload.offset === 2 ? [] : [{ update_id: 1, callback_query: {
      id: 'cb', data: 'hm:block:SKU01:350',
      message: { chat: { id: -100123456 }, message_thread_id: 43025, message_id: 17 },
    } }]);
  }
  if (target.pathname.endsWith('/answerCallbackQuery')) return success(true);
  assert.ok(target.pathname.endsWith('/editMessageReplyMarkup'));
  assert.equal(payload.message_id, 17);
  assert.equal(payload.reply_markup.inline_keyboard[0][0].text, '⏸ محجوب');
  edits++;
  if (edits > 1) await firstPhoto;
  log(edits === 1 ? 'edit-429' : 'edit-ok');
  if (edits === 1) allowCatalog();
  return edits === 1 ? limited(1) : success(true);
};
