import assert from 'node:assert/strict';
import { appendFileSync } from 'node:fs';

const mode = process.env.SCANNER_RATE_TEST;
const exerciseButtons = mode === 'short';
const exercisePriority = mode === 'priority';
const log = event => appendFileSync(process.env.SCANNER_EVENTS, event + '\n');
let allowCatalog;
let allowEdit;
const firstEdit = new Promise(resolve => { allowCatalog = resolve; });
const firstPhoto = new Promise(resolve => { allowEdit = resolve; });
let edits = 0;
let photos = 0;
const success = result => Response.json({ ok: true, result });
const limited = delay => Response.json({ ok: false, parameters: { retry_after: delay } }, { status: 429 });

globalThis.fetch = async (url, options) => {
  const target = new URL(url);
  if (target.hostname === 'hungerstation.com' && target.pathname.includes('/category/')) {
    if (exerciseButtons) await firstEdit;
    const market = target.pathname.includes('/hmarket/');
    const props = {
      vendor: { externalId: market ? 'market' : 'othaim', isDarkstore: market },
      city: { name: { ar: 'الرياض' } },
      district: { name: { ar: market ? 'الربوة' : 'أم سليم' } },
      categories: exercisePriority && market ? [{ id: 'early' }, { id: 'later' }] : [{ id: 'section' }],
    };
    log(market ? 'catalog-market' : 'catalog-othaim');
    return new Response('<script id="__NEXT_DATA__">' + JSON.stringify({ props: { pageProps: props } }) + '</script>');
  }
  if (target.hostname === 'hungerstation.com') {
    const market = target.searchParams.get('vendorId') === 'market';
    if (exercisePriority) {
      const section = target.searchParams.get('categoryId');
      if (section === 'later') {
        await firstPhoto;
        log('later-section-read');
      }
      const skus = !market ? [['OTHER', 10]] : section === 'early'
        ? [['EARLY', 4.5]] : [['LOW', 4], ['HIGH', 1]];
      const items = skus.map(([sku, price]) => ({
        sku, name: sku, price, originalPrice: 10,
        images: [{ url: 'https://hungerstation.dhmedia.io/photo.png' }],
      }));
      return Response.json({ items, meta: { totalCount: items.length, isLastPage: true } });
    }
    const items = (market ? ['SKU01', 'SKU02'] : ['SKU01']).map(sku => ({
      sku, name: sku, price: 3.50, originalPrice: market ? 10 : 3.50,
      images: [{ url: 'https://hungerstation.dhmedia.io/photo.png' }],
    }));
    return Response.json({ items, meta: { totalCount: items.length, isLastPage: true } });
  }
  if (target.hostname === 'hungerstation.dhmedia.io') {
    return new Response('mock bytes', { headers: { 'content-type': 'image/png' } });
  }
  assert.equal(target.hostname, 'api.telegram.org');
  if (target.pathname.endsWith('/sendPhoto')) {
    photos++;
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
