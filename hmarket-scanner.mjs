import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

const origin = 'https://hungerstation.com';
const stores = [
  {
    key: 'hmarket', name: 'هنقرماركت', path: '/sa-ar/hmarket', darkstore: true, callback: 'hm',
    category: 'الفواكه-والخضروات-29404057-5f67-4280-90f5-5de9110f7abe',
  },
  {
    key: 'othaim', name: 'العثيم', path: '/sa-ar/supermarkets/al-othaim-65969', darkstore: false, callback: 'ot',
    category: 'خضروات-وفواكه-طازجة-1b7be4db-e9c2-4dda-ae08-000a5b539e2c',
  },
];
const safeSku = /^[A-Z\d]+(?:[-/][A-Z\d]+)*$/i;

export function readCatalog(html, store) {
  const match = html.match(/<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/);
  const props = match && JSON.parse(match[1]).props?.pageProps;
  if (!props?.vendor?.externalId || !props.district?.name?.ar || !props.categories?.length) {
    throw new Error('Catalog response is missing store, district, or categories');
  }
  if (store && props.vendor.isDarkstore !== store.darkstore) throw new Error('Unexpected catalog store type');
  const sections = new Set();
  function visit(node) {
    if (!node.id) throw new Error('Category is missing its ID');
    if (node.children?.length) node.children.forEach(visit);
    else sections.add(node.id);
  }
  props.categories.forEach(visit);
  return {
    vendor: props.vendor.externalId, darkstore: String(props.vendor.isDarkstore),
    district: props.district.name.ar, city: props.city?.name?.ar, sections: [...sections],
    ...(store ? { store } : {}),
  };
}

async function get(url) {
  for (let retry = 0; ; retry++) {
    let response;
    try {
      response = await fetch(url, { signal: AbortSignal.timeout(20000) });
    } catch (error) {
      if (retry >= 2) throw new Error('Catalog request failed', { cause: error });
    }
    if (response?.ok) return response;
    await response?.body?.cancel();
    if (retry >= 2 || (response && response.status < 500)) {
      throw new Error(`Catalog HTTP ${response?.status ?? 'unavailable'}`);
    }
    await sleep(1000 * (retry + 1));
  }
}

function cents(value) {
  const number = typeof value === 'number' ? value : Number.NaN;
  return Number.isFinite(number) && number > 0 ? Math.round(number * 100) : null;
}

export function productFrom(item) {
  if (typeof item.sku !== 'string' || !safeSku.test(item.sku) || typeof item.name !== 'string') return null;
  const price = cents(item.price);
  if (!price) return null;
  return {
    sku: item.sku,
    name: item.name.trim().slice(0, 220),
    price,
    original: cents(item.originalPrice),
    image: item.images?.find(image => typeof image?.url === 'string' &&
      /^https:\/\/hungerstation\.dhmedia\.io\//.test(image.url))?.url ?? null,
  };
}

export async function scanCatalog(catalog, { request = get, pace = 275, limit, onProgress } = {}) {
  const products = new Map();
  const sections = limit ? catalog.sections.slice(0, limit) : catalog.sections;
  for (const [index, id] of sections.entries()) {
    const seen = new Set();
    let total;
    for (let page = 1; ; page++) {
      if (page > 100) throw new Error(`Too many pages in section ${id}`);
      const query = new URLSearchParams({
        vendorId: catalog.vendor, isDarkstore: catalog.darkstore, locale: 'ar-SA',
        page: String(page), perPage: '100', categoryId: id,
      });
      const response = await request(`${origin}/cw-api/category-products?${query}`);
      const { items, meta } = await response.json();
      if (!Array.isArray(items) || !Number.isSafeInteger(meta?.totalCount) ||
          typeof meta.isLastPage !== 'boolean' || (total !== undefined && total !== meta.totalCount)) {
        throw new Error(`Invalid product listing in section ${id}, page ${page}`);
      }
      total = meta.totalCount;
      const before = seen.size;
      for (const item of items) {
        if (typeof item.sku !== 'string' || !safeSku.test(item.sku)) {
          throw new Error(`Missing SKU in section ${id}, page ${page}`);
        }
        seen.add(item.sku);
        const product = productFrom(item);
        if (!product) continue;
        const previous = products.get(product.sku);
        if (!previous || product.price < previous.price ||
            (product.price === previous.price && product.image && !previous.image)) {
          products.set(product.sku, product);
        }
      }
      await sleep(pace);
      if (meta.isLastPage) {
        if (seen.size !== total) throw new Error(`Incomplete listing in section ${id}: ${seen.size}/${total}`);
        break;
      }
      if (seen.size <= before || seen.size >= total) throw new Error(`Pagination stalled in section ${id}`);
    }
    await onProgress?.(index + 1, sections.length, products.size);
  }
  if (!products.size) throw new Error('The scan did not return any priced products');
  return products;
}

const discount = (price, before) => (before - price) * 100 / before;

function storeBlocks(state) {
  return state.storeBlocks ?? { hmarket: state.blocks ?? {} };
}

export function reconcile(state, catalog, products) {
  const store = catalog.store ?? stores[0];
  const old = state.vendors[catalog.vendor] ?? { prices: {}, pending: {} };
  const prices = { ...old.prices };
  const pending = {};
  const blocks = { ...storeBlocks(state)[store.key] };
  for (const [sku, product] of products) {
    const previous = old.prices[sku];
    const strong = product.original !== null && product.price * 2 < product.original;
    prices[sku] = { price: product.price, strong };
    const block = Object.hasOwn(blocks, sku) ? blocks[sku] : null;
    if (block && product.price * 100 > block.price * 95) continue;
    if (block) delete blocks[sku];
    const isDrop = previous && product.price * 4 <= previous.price * 3;
    const isNewStrong = strong && (!previous?.strong || product.price < previous.price);
    const queued = old.pending[sku];
    const keepQueued = queued?.product.price === product.price && (queued.drop !== null || strong);
    const released = block ?? (queued?.released && product.price * 100 <= queued.released.price * 95 ? queued.released : null);
    if (keepQueued || isDrop || isNewStrong || released) {
      pending[sku] = {
        product,
        strong,
        drop: isDrop ? discount(product.price, previous.price) : (keepQueued ? queued.drop : null),
        previous: isDrop ? previous.price : (keepQueued ? queued.previous : null),
        ...(released ? { released } : {}),
      };
    }
  }
  const next = {
    ...state,
    storeBlocks: { ...storeBlocks(state), [store.key]: blocks },
    vendors: { ...state.vendors, [catalog.vendor]: { store: store.key, prices, pending } },
  };
  delete next.blocks;
  return next;
}

export function formatAlert({ product, strong, drop, previous, released }, catalog) {
  const store = catalog.store ?? stores[0];
  const money = value => `${(value / 100).toFixed(2)} SAR`;
  const slug = product.name.replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '');
  const productPath = product.sku.includes('-') ? `${slug}-${product.sku}` : product.sku;
  const link = `${origin}${store.path}/product/${encodeURIComponent(productPath)}`;
  return {
    link,
    caption: [
      ...(strong ? [`🔥 خصم قوي في ${store.name}`] : []),
      ...(drop !== null ? ['📉 انخفاض في السعر'] : []),
      ...(released ? ['🔔 رجع التنبيه بعد تحسن السعر'] : []),
      `🏪 المتجر: ${store.name}`,
      `📍 الفرع: ${[catalog.city, catalog.district].filter(Boolean).join('، ')}`,
      '', `📝 ${product.name}`, `💰 السعر الحالي: ${money(product.price)}`,
      ...(product.original > product.price ? [
        `🏷️ السعر السابق المعروض: ${money(product.original)}`,
        `🏷️ خصم ${store.name} الحالي: ${discount(product.price, product.original).toFixed(2)}%`,
      ] : []),
      ...(drop !== null ? [
        `🏷️ آخر سعر رصده البوت: ${money(previous)}`,
        `📉 الانخفاض منذ آخر رصد: ${drop.toFixed(2)}%`,
      ] : []),
      ...(released ? [`🔓 سعر الحجب: ${money(released.price)}`] : []),
      '', `🔗 ${link}`,
    ].join('\n'),
  };
}

export function productKeyboard(sku, price, state = 'open', store = stores[0]) {
  const button = (text, action, style) => ({
    text, callback_data: `${store.callback}:${action}:${sku}:${price}`, ...(style ? { style } : {}),
  });
  const row = state === 'edit'
    ? [button('✅ فك الحجب', 'unblock'), button('↩️ رجوع', 'back')]
    : state === 'blocked'
      ? [button('⏸ محجوب', 'noop'), button('⚙️ تعديل', 'edit')]
      : [button('⏳ حجب مؤقت', 'block', 'danger')];
  return { inline_keyboard: [row] };
}

export function applyProductButton(state, callback, env) {
  const message = callback.message;
  const [prefix, action, sku, value, extra] = String(callback.data ?? '').split(':');
  const store = stores.find(item => item.callback === prefix);
  const price = Number(value);
  if (!callback.id || String(message?.chat?.id) !== env.HMARKET_TELEGRAM_CHAT_ID ||
      (env.HMARKET_TELEGRAM_TOPIC_ID && String(message.message_thread_id) !== env.HMARKET_TELEGRAM_TOPIC_ID) ||
      !Number.isSafeInteger(message.message_id) || !store || extra !== undefined ||
      typeof sku !== 'string' || !safeSku.test(sku) || !Number.isSafeInteger(price) || price <= 0 ||
      !['block', 'noop', 'edit', 'unblock', 'back'].includes(action)) return null;
  state.storeBlocks = storeBlocks(state);
  delete state.blocks;
  const blocks = state.storeBlocks[store.key] ??= {};
  const block = Object.hasOwn(blocks, sku) ? blocks[sku] : null;
  let mode = block ? 'blocked' : 'open';
  let note = 'تم تحديث زر الحجب.';
  if (action === 'block') {
    if (!block) blocks[sku] = { price, messageId: message.message_id };
    for (const vendor of Object.values(state.vendors)) {
      if ((vendor.store ?? 'hmarket') === store.key) delete vendor.pending[sku];
    }
    mode = 'blocked';
    const resume = Math.floor(blocks[sku].price * 95 / 100);
    note = `حجب مؤقت. يرجع التنبيه عند ${(resume / 100).toFixed(2)} SAR أو أقل.`;
  } else if (action === 'edit' && block) {
    mode = 'edit';
  } else if (action === 'unblock') {
    delete blocks[sku];
    mode = 'open';
    note = block ? 'تم فك الحجب.' : 'المنتج متاح للتنبيه.';
  } else if (action === 'noop' && block) {
    note = 'المنتج محجوب مؤقتًا.';
  }
  return { note, markup: productKeyboard(sku, price, mode, store), messageId: message.message_id };
}

async function telegramApi(method, payload, env) {
  let response;
  try {
    response = await fetch(`https://api.telegram.org/bot${env.HMARKET_TELEGRAM_BOT_TOKEN}/${method}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload), signal: AbortSignal.timeout(20000),
    });
  } catch {
    throw new Error(`Telegram ${method} could not be reached`);
  }
  const data = await response.json().catch(() => null);
  if (response.ok && data?.ok) return data.result;
  const description = String(data?.description ?? '');
  if (response.status === 400 && (
    (method === 'answerCallbackQuery' && /query is too old|query id is invalid/i.test(description)) ||
    (method === 'editMessageReplyMarkup' && /message is not modified|message to edit not found|message can.t be edited/i.test(description))
  )) return null;
  throw new Error(`Telegram ${method} HTTP ${response.status}`);
}

function editProductKeyboard(env, messageId, markup) {
  return telegramApi('editMessageReplyMarkup', {
    chat_id: env.HMARKET_TELEGRAM_CHAT_ID, message_id: messageId, reply_markup: markup,
  }, env);
}

async function pollProductButtons(state, path, env, timeout = 0) {
  const updates = await telegramApi('getUpdates', {
    offset: state.telegramOffset, timeout, allowed_updates: ['callback_query'],
  }, env);
  if (!Array.isArray(updates)) throw new Error('Invalid Telegram update response');
  for (const update of updates) {
    if (!Number.isSafeInteger(update.update_id)) throw new Error('Invalid Telegram update ID');
    const callback = update.callback_query;
    const change = callback && applyProductButton(state, callback, env);
    if (change) {
      try {
        await telegramApi('answerCallbackQuery', { callback_query_id: callback.id, text: change.note }, env);
      } catch (error) {
        console.warn(error.message);
      }
      await editProductKeyboard(env, change.messageId, change.markup);
    }
    state.telegramOffset = update.update_id + 1;
    checkpoint(path, state);
  }
}

async function sendPhoto(alert, catalog, env) {
  if (!alert.product.image) return false;
  const { caption } = formatAlert(alert, catalog);
  let photo;
  try {
    const image = await fetch(alert.product.image, { redirect: 'error', signal: AbortSignal.timeout(20000) });
    if (!image.ok) return false;
    photo = await image.blob();
  } catch {
    return false;
  }
  if (!photo.type.startsWith('image/') || photo.size > 10_000_000) return false;
  const form = new FormData();
  form.set('chat_id', env.HMARKET_TELEGRAM_CHAT_ID);
  form.set('photo', photo, 'product.' + (photo.type === 'image/png' ? 'png' : 'jpg'));
  form.set('caption', caption);
  if (env.HMARKET_TELEGRAM_TOPIC_ID) form.set('message_thread_id', env.HMARKET_TELEGRAM_TOPIC_ID);
  form.set('reply_markup', JSON.stringify(productKeyboard(alert.product.sku, alert.product.price, 'open', catalog.store)));
  for (let attempt = 0; attempt < 2; attempt++) {
    let response;
    try {
      response = await fetch(`https://api.telegram.org/bot${env.HMARKET_TELEGRAM_BOT_TOKEN}/sendPhoto`, {
        method: 'POST', body: form, signal: AbortSignal.timeout(25000),
      });
    } catch {
      throw new Error('Telegram response could not be confirmed');
    }
    const result = await response.json().catch(() => null);
    if (response.ok && result?.ok && result.result?.message_id) return true;
    if (response.status === 429 && attempt === 0 && result?.parameters?.retry_after <= 60) {
      await sleep(1000 * (result.parameters.retry_after + 1));
      continue;
    }
    throw new Error(`Telegram sendPhoto HTTP ${response.status}`);
  }
}

function loadState(path) {
  if (!existsSync(path)) return { version: 1, vendors: {} };
  const state = JSON.parse(readFileSync(path, 'utf8'));
  if (state.version !== 1 || !state.vendors || Array.isArray(state.vendors)) throw new Error('Invalid stored price state');
  return state;
}

function checkpoint(path, state) {
  writeFileSync(`${path}.tmp`, JSON.stringify(state) + '\n');
  renameSync(`${path}.tmp`, path);
  if (process.env.HMARKET_CHECKPOINT_SCRIPT) {
    const result = spawnSync('bash', [process.env.HMARKET_CHECKPOINT_SCRIPT, path], { stdio: 'inherit' });
    if (result.status !== 0) throw new Error('Could not persist scanner state');
  }
}

async function main() {
  const env = process.env;
  const buttonsOnly = process.argv.includes('--buttons-only');
  const live = buttonsOnly || process.argv.includes('--send');
  const path = env.HMARKET_STATE_PATH || 'hmarket-state.json';
  const limit = Number(env.HMARKET_SAMPLE_SECTIONS || 0);
  if (!Number.isSafeInteger(limit) || limit < 0 || (live && limit)) throw new Error('Invalid sample setting');
  if (live && (!env.HMARKET_TELEGRAM_BOT_TOKEN || !env.HMARKET_TELEGRAM_CHAT_ID)) {
    throw new Error('Configure HMARKET Telegram secrets before enabling delivery');
  }
  let state = loadState(path);
  let nextPoll = 0;
  async function serviceButtons(force = false, timeout = 0) {
    if (live && (force || Date.now() >= nextPoll)) {
      await pollProductButtons(state, path, env, timeout);
      nextPoll = Date.now() + 5000;
    }
  }
  if (buttonsOnly) {
    const deadline = Number(env.HMARKET_CALLBACK_DEADLINE) * 1000;
    if (!Number.isSafeInteger(deadline) || deadline <= 0) throw new Error('Invalid Telegram listener deadline');
    console.log('Listening for Telegram product buttons until the next scan');
    while (Date.now() + 1000 < deadline) {
      const timeout = Math.min(5, Math.floor((deadline - Date.now()) / 1000));
      await serviceButtons(true, timeout);
      await sleep(1000);
    }
    return;
  }
  const scanned = [];
  for (const store of stores) {
    try {
      const override = store.key === 'hmarket' ? env.HMARKET_CATEGORY_URL : null;
      const url = new URL(override || `${store.path}/category/${store.category}`, origin);
      if (url.origin !== origin || !url.pathname.startsWith(`${store.path}/category/`)) {
        throw new Error('Invalid catalog URL');
      }
      console.log(`Loading ${store.name} catalog`);
      const catalog = readCatalog(await (await get(url)).text(), store);
      await serviceButtons(true);
      const totalSections = limit ? Math.min(limit, catalog.sections.length) : catalog.sections.length;
      console.log(`Scanning ${totalSections} sections for ${store.name} / ${catalog.city} / ${catalog.district}`);
      const products = await scanCatalog(catalog, {
        limit,
        async onProgress(completed, total, count) {
          if (completed === 1 || completed % 25 === 0 || completed === total) {
            console.log(`${store.name}: scanned ${completed}/${total} sections; ${count} unique priced products so far`);
          }
          await serviceButtons();
        },
      });
      await serviceButtons(true);
      state = reconcile(state, catalog, products);
      const pending = state.vendors[catalog.vendor].pending;
      const withPhoto = Object.values(pending).filter(alert => alert.product.image).length;
      console.log(`${store.name} / ${catalog.city} / ${catalog.district}: ${totalSections} sections, ${products.size} products, ${Object.keys(pending).length} alerts, ${withPhoto} with photos`);
      if (live) {
        checkpoint(path, state);
        scanned.push(catalog);
      } else {
        for (const alert of Object.values(pending).slice(0, 3)) {
          console.log(formatAlert(alert, catalog).caption, '\nPhoto:', alert.product.image || 'missing');
        }
      }
    } catch (error) {
      console.error(`${store.name}: ${error.message}`);
      process.exitCode = 1;
    }
  }
  let remaining = 120;
  for (const catalog of scanned) {
    const store = catalog.store;
    const pending = state.vendors[catalog.vendor].pending;
    const scheduled = Math.min(Object.values(pending).filter(alert => alert.product.image).length, remaining);
    if (scheduled) console.log(`${store.name}: starting Telegram delivery for up to ${scheduled} photo alerts`);
    let sent = 0;
    for (const sku of Object.keys(pending)) {
      if (!remaining) break;
      await serviceButtons();
      const alert = pending[sku];
      if (!alert) continue;
      if (!(await sendPhoto(alert, catalog, env))) {
        console.warn(`${store.name}: waiting for product photo: ${sku}`);
        continue;
      }
      delete pending[sku];
      checkpoint(path, state);
      sent++;
      remaining--;
      if (sent === 1 || sent % 10 === 0) console.log(`${store.name}: sent ${sent}/${scheduled} Telegram photo alerts`);
      if (alert.released?.messageId) {
        try {
          await editProductKeyboard(env, alert.released.messageId, productKeyboard(sku, alert.released.price, 'open', store));
        } catch (error) {
          console.warn(error.message);
        }
      }
      await sleep(3200);
    }
    console.log(`${store.name}: sent ${sent} Telegram photo alerts; ${Object.keys(pending).length} pending`);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
