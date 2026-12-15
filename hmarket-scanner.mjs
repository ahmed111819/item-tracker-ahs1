import { spawnSync } from 'node:child_process';
import { appendFileSync, existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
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
  {
    key: 'panda', name: 'بندة', path: '/sa-ar/supermarkets/panda-59709', darkstore: false, callback: 'pd',
    category: 'خضروات-وفواكه-طازجة-1b7be4db-e9c2-4dda-ae08-000a5b539e2c',
  },
];
const safeSku = /^[A-Z\d]+(?:[-/][A-Z\d]+)*$/i;
const strongDiscountThreshold = 70;
const priceDropThreshold = 55;
const bulkAlertThreshold = 700;
const storeMessageDelay = 5000;
const othaimRecoveryFile = new URL('./hmarket-recover-239.json', import.meta.url);
const maxTelegramAttempts = 4;
const checkpointRetry = new Int32Array(new SharedArrayBuffer(4));
const saudiHour = new Intl.DateTimeFormat('en', { timeZone: 'Asia/Riyadh', hour: '2-digit', hourCycle: 'h23' });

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

function distinctQuantityOffers(offers) {
  const priced = new Set(offers.filter(offer => offer.bundlePrice || offer.percent).map(offer => offer.quantity));
  return [...new Map(offers
    .filter(offer => offer.bundlePrice || offer.percent || !priced.has(offer.quantity))
    .map(offer => [JSON.stringify(offer), offer])).values()]
    .sort((a, b) => a.quantity - b.quantity || a.bundlePrice - b.bundlePrice || a.percent - b.percent);
}

function readQuantityOffers(promotions) {
  if (!Array.isArray(promotions)) return [];
  const offers = [];
  for (const promotion of promotions) {
    const quantity = promotion?.quantity;
    if (!Number.isSafeInteger(quantity) || quantity < 2) continue;
    const bundlePrice = cents(promotion.bundlePrice);
    const value = promotion.discountValue;
    const percent = promotion.discountType === 'PERCENTAGE' && typeof value === 'number' &&
      value > 0 && value <= 100 ? value : null;
    offers.push({ quantity, bundlePrice, percent });
  }
  return distinctQuantityOffers(offers);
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
    quantityOffers: readQuantityOffers(item.activePromotions),
    image: item.images?.find(image => typeof image?.url === 'string' &&
      /^https:\/\/hungerstation\.dhmedia\.io\//.test(image.url))?.url ?? null,
  };
}

async function readSection(catalog, id, products, request, pace) {
  const seen = new Set();
  const changed = new Map();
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
      const previous = changed.get(item.sku) ?? products.get(product.sku);
      if (!previous || product.price < previous.price) {
        changed.set(product.sku, product);
      } else if (product.price === previous.price) {
        const quantityOffers = distinctQuantityOffers([...previous.quantityOffers, ...product.quantityOffers]);
        const image = previous.image ?? product.image;
        if (image !== previous.image || JSON.stringify(quantityOffers) !== JSON.stringify(previous.quantityOffers)) {
          const merged = { ...previous, image, quantityOffers };
          changed.set(product.sku, merged);
        }
      }
    }
    await sleep(pace);
    if (meta.isLastPage) {
      if (seen.size !== total) throw new Error(`Incomplete listing in section ${id}: ${seen.size}/${total}`);
      break;
    }
    if (seen.size <= before || seen.size >= total) throw new Error(`Pagination stalled in section ${id}`);
  }
  return changed;
}

export async function scanCatalog(catalog, { request = get, pace = 275, limit, onProgress, onSection, onIncomplete } = {}) {
  const products = new Map();
  const sections = limit ? catalog.sections.slice(0, limit) : catalog.sections;
  for (const [index, id] of sections.entries()) {
    let changed;
    for (let attempt = 1; attempt <= 4; attempt++) {
      try {
        changed = await readSection(catalog, id, products, request, pace);
        break;
      } catch (error) {
        if (!/^(Incomplete listing|Invalid product listing|Pagination stalled|terminated)/.test(error.message) &&
            !(error instanceof SyntaxError)) throw error;
        if (attempt === 4) {
          if (!onIncomplete) throw error;
          onIncomplete(id, error);
          break;
        }
        console.warn(`Section ${id} attempt ${attempt}/4: ${error.message}`);
        await sleep(pace ? attempt * 1000 : 0);
      }
    }
    if (changed) {
      for (const [sku, product] of changed) products.set(sku, product);
      await onSection?.(changed);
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

export function reconcile(state, catalog, products, {
  baseline, keepUnseen = false, sent, now = Date.now(),
} = {}) {
  const store = catalog.store ?? stores[0];
  const overnightStore = store.key === 'othaim' || store.key === 'panda';
  const hour = Number(saudiHour.format(now));
  const confirmRise = overnightStore && hour >= 2 && hour < 7;
  const old = state.vendors[catalog.vendor] ?? { prices: {}, pending: {} };
  const prices = { ...old.prices };
  const pending = keepUnseen ? { ...old.pending } : {};
  const blocks = { ...storeBlocks(state)[store.key] };
  for (const [sku, product] of products) {
    const previous = (baseline ?? old.prices)[sku];
    // An overnight rise still needs to be reconciled on the first scan after the window.
    const overnightReference = overnightStore ? previous?.dropReferencePrice : undefined;
    const referencePrice = overnightReference ?? previous?.price;
    const unconfirmedRise = confirmRise && product.price > referencePrice &&
      (overnightReference === undefined || product.price !== previous.price);
    const strong = product.original > 0 &&
      product.price * 100 < product.original * (100 - strongDiscountThreshold);
    const offers = product.quantityOffers ?? [];
    const quantitySignature = offers.length ? JSON.stringify(offers) : null;
    prices[sku] = {
      price: product.price,
      strong,
      ...(unconfirmedRise ? { dropReferencePrice: referencePrice } : {}),
      ...(quantitySignature ? { quantitySignature } : {}),
    };
    const queued = old.pending[sku];
    delete pending[sku];
    const block = Object.hasOwn(blocks, sku) ? blocks[sku] : null;
    if (block && product.price * 100 > block.price * 95) continue;
    if (block) delete blocks[sku];
    const alreadySent = sent?.has(sku);
    const isDrop = !alreadySent && product.price * 100 <= referencePrice * (100 - priceDropThreshold);
    const isNewStrong = !alreadySent && strong && (!previous?.strong || product.price < previous.price);
    const queuedDrop = queued?.drop >= priceDropThreshold ? queued.drop : null;
    const keepQueued = !alreadySent && queued?.product.price === product.price && (queuedDrop !== null || strong);
    const quantityAlert = quantitySignature && quantitySignature !== sent?.get(sku) &&
      (quantitySignature !== previous?.quantitySignature || quantitySignature === queued?.quantitySignature);
    const released = block ?? (queued?.released && product.price * 100 <= queued.released.price * 95 ? queued.released : null);
    const photoRetryAt = queued?.product.price === product.price ? queued.photoRetryAt : null;
    if (keepQueued || isDrop || isNewStrong || released || quantityAlert) {
      pending[sku] = {
        product,
        strong: strong && (!alreadySent || Boolean(block)),
        drop: isDrop ? discount(product.price, referencePrice) : (keepQueued ? queuedDrop : null),
        previous: isDrop ? referencePrice : (keepQueued && queuedDrop !== null ? queued.previous : null),
        ...(released ? { released } : {}),
        ...(quantityAlert ? { quantitySignature, quantityOffers: offers } : {}),
        ...(photoRetryAt ? { photoRetryAt } : {}),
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

function isNewQueuedAlert(alert, previous) {
  return !previous || alert.product.price !== previous.product.price ||
    (alert.strong && !previous.strong) || (alert.drop !== null && previous.drop === null) ||
    (alert.released && !previous.released) ||
    (alert.quantitySignature && alert.quantitySignature !== previous.quantitySignature);
}

export function recoverOthaimAlerts(state, catalog, products, sent, recovery) {
  if (state.othaimRun239Recovered || catalog.vendor !== recovery.vendor) return [];
  const vendor = state.vendors[catalog.vendor];
  const blocks = storeBlocks(state)[catalog.store.key] ?? {};
  const restored = [];
  for (const [sku, saved] of Object.entries(recovery.products)) {
    const product = products.get(sku);
    if (!product || product.price !== saved.price || sent.has(sku) || vendor.pending[sku] || Object.hasOwn(blocks, sku)) continue;
    const strong = Boolean(saved.strong && vendor.prices[sku]?.strong);
    const drop = product.price * 100 <= saved.previous * (100 - priceDropThreshold)
      ? discount(product.price, saved.previous) : null;
    const quantityOffers = product.quantityOffers ?? [];
    const quantitySignature = saved.quantitySignature === JSON.stringify(quantityOffers) ? saved.quantitySignature : null;
    if (!strong && drop === null && !quantitySignature) continue;
    vendor.pending[sku] = {
      product, strong, drop, previous: drop === null ? null : saved.previous,
      ...(quantitySignature ? { quantitySignature, quantityOffers } : {}),
    };
    restored.push(sku);
  }
  state.othaimRun239Recovered = true;
  return restored;
}

export function formatAlert({ product, strong, drop, previous, released, quantityOffers = [] }, catalog) {
  const store = catalog.store ?? stores[0];
  const money = value => `${(value / 100).toFixed(2)} SAR`;
  const slug = product.name.replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '');
  const productPath = product.sku.includes('-') ? `${slug}-${product.sku}` : product.sku;
  const link = `${origin}${store.path}/product/${encodeURIComponent(productPath)}`;
  const namePrefix = [
    ...(strong ? [`🔥 خصم قوي في ${store.name}`] : []),
    ...(drop !== null ? ['📉 انخفاض في السعر'] : []),
    ...(released ? ['🔔 رجع التنبيه بعد تحسن السعر'] : []),
    ...(quantityOffers.length ? ['🛒 عرض كمية'] : []),
    `🏪 المتجر: ${store.name}`,
    `📍 الفرع: ${[catalog.city, catalog.district].filter(Boolean).join('، ')}`,
    '', '',
  ].join('\n');
  return {
    link,
    captionEntities: product.name.length
      ? [{ type: 'code', offset: namePrefix.length, length: product.name.length }]
      : [],
    caption: [
      namePrefix + product.name,
      `💰 ${quantityOffers.length ? 'سعر الوحدة' : 'السعر الحالي'}: ${money(product.price)}`,
      ...quantityOffers.map(({ quantity, bundlePrice, percent }) => {
        if (bundlePrice) return `🛒 اشترِ ${quantity} بسعر ${(bundlePrice / 100).toFixed(2)} ريال`;
        if (percent) return `🛒 اشترِ ${quantity} بخصم ${percent}%`;
        return `🛒 اشترِ ${quantity} • تحقّق من سعر العرض في التطبيق`;
      }),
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

export function productKeyboard(sku, price, state = 'open', store = stores[0], productName = '') {
  const button = (text, action, style) => ({
    text, callback_data: `${store.callback}:${action}:${sku}:${price}`, ...(style ? { style } : {}),
  });
  const row = state === 'edit'
    ? [button('✅ فك الحجب', 'unblock'), button('↩️ رجوع', 'back')]
    : state === 'blocked'
      ? [button('⏸ محجوب', 'noop'), button('⚙️ تعديل', 'edit')]
      : [button('⏳ حجب مؤقت', 'block', 'danger')];
  const copyName = productName.trim();
  const clipboard = copyName && copyName.length <= 256
    ? [[{ text: '📋 نسخ الاسم', copy_text: { text: copyName } }]]
    : [];
  return { inline_keyboard: [row, ...clipboard] };
}

function nameFromAlert(message) {
  const buttons = message.reply_markup?.inline_keyboard?.flat() ?? [];
  const copied = buttons.find(button => typeof button.copy_text?.text === 'string');
  if (copied) return copied.copy_text.text;
  const text = message.caption ?? message.text;
  const entities = message.caption_entities ?? message.entities;
  const name = entities?.find(entity => entity.type === 'code');
  return name && typeof text === 'string' ? text.slice(name.offset, name.offset + name.length) : '';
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
  return { note, markup: productKeyboard(sku, price, mode, store, nameFromAlert(message)), messageId: message.message_id };
}

class TelegramRateLimit extends Error {
  constructor(method, retryAfter) {
    const seconds = Number.isSafeInteger(retryAfter) && retryAfter >= 0 ? retryAfter : 10;
    super(`Telegram ${method} HTTP 429; retry after ${seconds}s`);
    this.retryAt = Date.now() + (seconds + 1) * 1000;
  }
}

class TelegramDeliveryUnconfirmed extends Error {
  constructor(message, safeToRetry = false) {
    super(message);
    this.safeToRetry = safeToRetry;
  }
}

class TelegramPhotoRejected extends Error {}

async function retryTelegram(request, signal, onLimit) {
  let waitBudget = 61000;
  for (let attempt = 0; ; attempt++) {
    try {
      return await request();
    } catch (error) {
      const rateLimited = error instanceof TelegramRateLimit;
      if (rateLimited) onLimit?.(error.retryAt);
      const connectionFailed = error instanceof TelegramDeliveryUnconfirmed && error.safeToRetry;
      const photoRejected = error instanceof TelegramPhotoRejected;
      if ((!rateLimited && !connectionFailed && !photoRejected) || attempt + 1 >= maxTelegramAttempts) throw error;
      const delay = rateLimited ? Math.max(0, error.retryAt - Date.now()) : photoRejected ? 1000 : 4000;
      if (delay > waitBudget) throw error;
      console.warn(error.message);
      waitBudget -= delay;
      await sleep(delay, undefined, { signal });
    }
  }
}

async function telegramApi(method, payload, env, signal) {
  const multipart = payload instanceof FormData;
  const isDelivery = method === 'sendPhoto' || method === 'sendMessage';
  const requestTimeout = AbortSignal.timeout(isDelivery ? 25000 : 20000);
  let response;
  try {
    response = await fetch(`https://api.telegram.org/bot${env.HMARKET_TELEGRAM_BOT_TOKEN}/${method}`, {
      method: 'POST',
      ...(multipart ? {} : { headers: { 'Content-Type': 'application/json' } }),
      body: multipart ? payload : JSON.stringify(payload),
      signal: signal ? AbortSignal.any([signal, requestTimeout]) : requestTimeout,
    });
  } catch (error) {
    const code = error?.cause?.code ?? error?.code ?? error?.name;
    const reason = typeof code === 'string' && /^[A-Z0-9_]{1,60}$/i.test(code) ? ` (${code})` : '';
    const message = `Telegram ${method} could not be reached${reason}`;
    if (isDelivery) {
      const preConnection = ['ENOTFOUND', 'EAI_AGAIN', 'ECONNREFUSED', 'UND_ERR_CONNECT_TIMEOUT'].includes(code);
      throw new TelegramDeliveryUnconfirmed(message, preConnection);
    }
    throw new Error(message);
  }
  const data = await response.json().catch(() => null);
  if (response.ok && data?.ok) return data.result;
  if (response.status === 429) throw new TelegramRateLimit(method, data?.parameters?.retry_after);
  const description = String(data?.description ?? '');
  if (response.status === 400 && (
    (method === 'answerCallbackQuery' && /query is too old|query id is invalid/i.test(description)) ||
    (method === 'editMessageReplyMarkup' && /message is not modified|message to edit not found|message can.t be edited/i.test(description))
  )) return null;
  if (method === 'sendPhoto' && response.status === 400 &&
      /PHOTO_INVALID_DIMENSIONS|IMAGE_PROCESS_FAILED|file is too big|wrong (?:remote )?file identifier|no photo in the request|caption is too long/i.test(description)) {
    throw new TelegramPhotoRejected('Telegram rejected the photo (HTTP 400)');
  }
  if (isDelivery && (response.ok || response.status >= 500)) {
    throw new TelegramDeliveryUnconfirmed(`Telegram ${method} delivery unconfirmed (HTTP ${response.status})`);
  }
  throw new Error(`Telegram ${method} HTTP ${response.status}`);
}

function editProductKeyboard(env, messageId, markup, signal) {
  return telegramApi('editMessageReplyMarkup', {
    chat_id: env.HMARKET_TELEGRAM_CHAT_ID, message_id: messageId, reply_markup: markup,
  }, env, signal);
}

async function pollProductButtons(currentState, path, env, signal, rememberLimit) {
  const updates = await retryTelegram(() => telegramApi('getUpdates', {
    offset: currentState().telegramOffset, timeout: 5, allowed_updates: ['callback_query'],
  }, env, signal), signal, rememberLimit);
  if (!Array.isArray(updates)) throw new Error('Invalid Telegram update response');
  for (const update of updates) {
    if (signal.aborted) return;
    if (!Number.isSafeInteger(update.update_id)) throw new Error('Invalid Telegram update ID');
    const callback = update.callback_query;
    const change = callback && applyProductButton(currentState(), callback, env);
    if (change) {
      checkpoint(path, currentState());
      try {
        await retryTelegram(() => telegramApi('answerCallbackQuery', {
          callback_query_id: callback.id, text: change.note,
        }, env, signal), signal, rememberLimit);
      } catch (error) {
        if (error instanceof TelegramRateLimit || signal.aborted) throw error;
        console.warn(error.message);
      }
      await retryTelegram(() => editProductKeyboard(env, change.messageId, change.markup, signal), signal, rememberLimit);
    }
    const state = currentState();
    const previous = state.telegramOffset;
    state.telegramOffset = update.update_id + 1;
    try {
      checkpoint(path, state);
    } catch (error) {
      state.telegramOffset = previous;
      throw error;
    }
  }
}

async function runButtonWorker(currentState, path, env, signal) {
  function rememberLimit(retryAt) {
    const state = currentState();
    state.telegramButtonRetryAt = retryAt;
    try {
      checkpoint(path, state);
    } catch (error) {
      console.warn(`Telegram button worker: ${error.message}`);
    }
  }
  while (!signal.aborted) {
    try {
      const cooldown = Math.max(0, (currentState().telegramButtonRetryAt ?? 0) - Date.now());
      if (cooldown) {
        await sleep(Math.min(cooldown, 60000), undefined, { signal });
        continue;
      }
      await pollProductButtons(currentState, path, env, signal, rememberLimit);
      const edit = currentState().telegramKeyboardEdits?.[0];
      if (edit && !signal.aborted) {
        const store = stores.find(item => item.key === edit.store);
        const markup = productKeyboard(edit.sku, edit.price, 'open', store, edit.name);
        await retryTelegram(() => editProductKeyboard(env, edit.messageId, markup, signal), signal, rememberLimit);
        const state = currentState();
        state.telegramKeyboardEdits.shift();
        try {
          checkpoint(path, state);
        } catch (error) {
          state.telegramKeyboardEdits.unshift(edit);
          throw error;
        }
      }
      await sleep(1000, undefined, { signal });
    } catch (error) {
      if (signal.aborted) return;
      console.warn(`Telegram button worker: ${error.message}`);
      if (error instanceof TelegramRateLimit) continue;
      await sleep(5000, undefined, { signal }).catch(() => {});
    }
  }
}

async function downloadAlertPhoto(imageUrl, canSend) {
  for (let attempt = 1; imageUrl && canSend() && attempt <= maxTelegramAttempts; attempt++) {
    try {
      const response = await fetch(imageUrl, { redirect: 'error', signal: AbortSignal.timeout(12000) });
      if (response.ok) {
        const photo = await response.blob();
        if (photo.type.startsWith('image/') && photo.size > 0 && photo.size <= 10_000_000) return photo;
      } else {
        await response.body?.cancel();
      }
    } catch {
      // Retry the public image download before falling back to the text alert.
    }
    if (attempt < maxTelegramAttempts) await sleep(attempt * 350);
  }
  return null;
}

async function sendProductAlert(alert, catalog, env, canSend) {
  const { caption, captionEntities } = formatAlert(alert, catalog);
  const keyboard = productKeyboard(
    alert.product.sku, alert.product.price, 'open', catalog.store, alert.product.name,
  );
  const destination = { chat_id: env.HMARKET_TELEGRAM_CHAT_ID, message_thread_id: env.HMARKET_TELEGRAM_TOPIC_ID || undefined };
  const confirm = (method, payload, mode) => retryTelegram(async () => {
    if (!canSend()) return null;
    const result = await telegramApi(method, payload, env);
    if (!result?.message_id) throw new TelegramDeliveryUnconfirmed(`Telegram ${method} delivery could not be confirmed`);
    return mode;
  });
  const photo = await downloadAlertPhoto(alert.product.image, canSend);
  if (photo) {
    const form = new FormData();
    form.set('chat_id', destination.chat_id);
    if (destination.message_thread_id) form.set('message_thread_id', destination.message_thread_id);
    form.set('photo', photo, 'product.' + (photo.type === 'image/png' ? 'png' : 'jpg'));
    form.set('caption', caption);
    if (captionEntities.length) form.set('caption_entities', JSON.stringify(captionEntities));
    form.set('reply_markup', JSON.stringify(keyboard));
    try {
      return await confirm('sendPhoto', form, 'photo');
    } catch (error) {
      if (!(error instanceof TelegramPhotoRejected)) throw error;
    }
  }
  return confirm('sendMessage', {
    ...destination, text: caption, entities: captionEntities, reply_markup: keyboard,
    link_preview_options: { is_disabled: true },
  }, 'text');
}

function loadState(path) {
  if (!existsSync(path)) return { version: 1, vendors: {} };
  const state = JSON.parse(readFileSync(path, 'utf8'));
  if (state.version !== 1 || !state.vendors || Array.isArray(state.vendors)) throw new Error('Invalid stored price state');
  return state;
}

function checkpoint(path, state) {
  const contents = JSON.stringify(state) + '\n';
  for (let attempt = 1; ; attempt++) {
    try {
      writeFileSync(`${path}.tmp`, contents);
      renameSync(`${path}.tmp`, path);
      break;
    } catch (error) {
      if (attempt >= 4) throw error;
      console.warn(`Local state write failed (attempt ${attempt}/4); retrying`);
      Atomics.wait(checkpointRetry, 0, 0, attempt * 100);
    }
  }
  if (process.env.HMARKET_CHECKPOINT_SCRIPT) {
    const result = spawnSync('bash', [process.env.HMARKET_CHECKPOINT_SCRIPT, path], { stdio: 'inherit' });
    if (result.status !== 0) throw new Error('Could not persist scanner state');
  }
}

export async function recordHealth(state, run, result, reason, save, notify) {
  if (!['success', 'failure'].includes(result) || !run) return;
  const last = state.scanHealth ?? { count: 0, notified: false };
  if (last.run === run || (result === 'success' && !last.count && !last.notified)) return;
  const count = result === 'failure' ? last.count + 1 : 0;
  const health = state.scanHealth = { run, count, notified: last.notified };
  save();
  if (count >= 3 && !health.notified) {
    await notify(`⚠️ تعذّر إكمال فحص هنقرستيشن ${count} جولات متتالية.\nآخر سبب: ${reason || 'تعذّر إكمال مهمة الفحص'}`);
    health.notified = true;
    save();
  } else if (!count && health.notified) {
    await notify('✅ عاد فحص هنقرستيشن للعمل واكتملت الجولة بنجاح.');
    health.notified = false;
    save();
  }
}

async function main() {
  const env = process.env;
  const buttonsOnly = process.argv.includes('--buttons-only');
  const healthOnly = process.argv.includes('--health');
  const restarted = process.argv.includes('--restarted');
  const live = restarted || healthOnly || buttonsOnly || process.argv.includes('--send');
  const path = env.HMARKET_STATE_PATH || 'hmarket-state.json';
  const limit = Number(env.HMARKET_SAMPLE_SECTIONS || 0);
  if (!Number.isSafeInteger(limit) || limit < 0 || (live && limit)) throw new Error('Invalid sample setting');
  if (live && (!env.HMARKET_TELEGRAM_BOT_TOKEN || !env.HMARKET_TELEGRAM_CHAT_ID)) {
    throw new Error('Configure HMARKET Telegram secrets before enabling delivery');
  }
  const session = { state: loadState(path) };
  if (healthOnly || restarted) {
    const notify = text => retryTelegram(() => telegramApi('sendMessage', {
        chat_id: env.HMARKET_TELEGRAM_CHAT_ID, message_thread_id: Number(env.HMARKET_TELEGRAM_TOPIC_ID),
        text: `${text}\n${env.GITHUB_SERVER_URL}/${env.GITHUB_REPOSITORY}/actions/runs/${env.GITHUB_RUN_ID}`,
        link_preview_options: { is_disabled: true },
      }, env));
    if (restarted) {
      if (!/^\d+$/.test(env.RECOVERED_RUN ?? '')) throw new Error('Invalid recovery run ID');
      const scanner = env.RECOVERED_SCANNER === 'amazon' ? 'أمازون' : 'هنقرستيشن';
      return notify(`🔄 أعاد المراقب تشغيل فحص ${scanner} بعد توقف الجولات التلقائية.`);
    }
    return recordHealth(session.state, env.GITHUB_RUN_ID, env.SCAN_RESULT, env.SCAN_REASON,
      () => checkpoint(path, session.state), notify);
  }
  const controller = new AbortController();
  if (live && !buttonsOnly) console.log('Telegram button worker started alongside scanning and delivery');
  const worker = live ? runButtonWorker(() => session.state, path, env, controller.signal) : null;
  try {
    if (buttonsOnly) {
      const deadline = Number(env.HMARKET_CALLBACK_DEADLINE) * 1000;
      if (!Number.isSafeInteger(deadline) || deadline <= 0) throw new Error('Invalid Telegram listener deadline');
      console.log('Listening for Telegram product buttons until the next scan');
      await sleep(Math.max(0, deadline - Date.now()));
    } else {
      await runScans(session, path, env, live, limit);
    }
  } finally {
    controller.abort();
    await worker;
  }
}

async function runScans(session, path, env, live, limit) {
  const failures = new Set();
  function failure(reason) {
    failures.add(reason);
    process.exitCode = 1;
  }
  const queue = new Map();
  const sentCounts = new Map();
  if (live && !session.state.bulkAlertVendors) {
    session.state.bulkAlertVendors = {};
    const recoveredVendor = Object.entries(session.state.vendors)
      .find(([, vendor]) => vendor.store === 'othaim' && Object.keys(vendor.pending).length);
    if (session.state.othaimRun239Recovered && recoveredVendor) session.state.bulkAlertVendors[recoveredVendor[0]] = true;
  }
  let scanning = true;
  const delivery = live ? runPhotoQueue(queue, sentCounts, () => scanning, session, path, env).catch(error => {
    console.error(`Telegram delivery paused: ${error.message}`);
    failure('تعذّر إرسال تنبيهات تلقرام');
  }) : null;
  for (const store of stores) {
    try {
      const override = store.key === 'hmarket' ? env.HMARKET_CATEGORY_URL : null;
      const url = new URL(override || `${store.path}/category/${store.category}`, origin);
      if (url.origin !== origin || !url.pathname.startsWith(`${store.path}/category/`)) {
        throw new Error('Invalid catalog URL');
      }
      console.log(`Loading ${store.name} catalog`);
      const catalog = readCatalog(await (await get(url)).text(), store);
      const scanStartedAt = Date.now();
      const previousVendor = session.state.vendors[catalog.vendor];
      const baseline = previousVendor?.prices ?? {};
      const previousPending = previousVendor?.pending ?? {};
      const guardBulkAlerts = store.key === 'othaim' || store.key === 'panda';
      const newAlerts = new Set();
      let bulkWarningQueued = false;
      const sent = new Map();
      const totalSections = limit ? Math.min(limit, catalog.sections.length) : catalog.sections.length;
      console.log(`Scanning ${totalSections} sections for ${store.name} / ${catalog.city} / ${catalog.district}`);
      let incomplete = 0;
      const products = await scanCatalog(catalog, {
        limit,
        onIncomplete(id, error) {
          incomplete++;
          console.error(`${store.name}: skipped section ${id} after 4 attempts: ${error.message}`);
          failure(`${store.name} — قسم ناقص بعد 4 محاولات (${id})`);
        },
        onSection: live ? changed => {
          session.state = reconcile(session.state, catalog, changed, {
            baseline, keepUnseen: true, sent, now: scanStartedAt,
          });
          const pending = session.state.vendors[catalog.vendor].pending;
          if (guardBulkAlerts && !bulkWarningQueued) {
            for (const sku of changed.keys()) {
              if (pending[sku] && isNewQueuedAlert(pending[sku], previousPending[sku])) newAlerts.add(sku);
            }
            if (newAlerts.size >= bulkAlertThreshold) {
              bulkWarningQueued = true;
              session.state.bulkAlertVendors[catalog.vendor] = true;
              const warnings = session.state.bulkAlertWarnings ??= {};
              warnings[store.key] ??= { store: store.name, district: catalog.district, count: newAlerts.size };
              console.warn(`${store.name}: ${newAlerts.size} new qualifying products; delivery will continue in batches`);
              checkpoint(path, session.state);
            }
          }
          for (const sku of changed.keys()) {
            const key = `${catalog.vendor}:${sku}`;
            if (pending[sku]) queue.set(key, { catalog, sku, sent });
            else queue.delete(key);
          }
        } : undefined,
        onProgress(completed, total, count) {
          if (completed === 1 || completed % 25 === 0 || completed === total) {
            console.log(`${store.name}: scanned ${completed}/${total} sections; ${count} unique priced products so far`);
          }
        },
      });
      if (!live) session.state = reconcile(session.state, catalog, products, { now: scanStartedAt, keepUnseen: !!incomplete });
      if (incomplete) console.warn(`${store.name}: retained unseen prices and pending alerts for ${incomplete} skipped sections`);
      const pending = session.state.vendors[catalog.vendor].pending;
      if (live) {
        for (const sku of Object.keys(pending)) {
          if (!incomplete && !products.has(sku)) delete pending[sku];
        }
        if (store.key === 'othaim' && !session.state.othaimRun239Recovered && existsSync(othaimRecoveryFile)) {
          const recovery = JSON.parse(readFileSync(othaimRecoveryFile, 'utf8'));
          const restored = recoverOthaimAlerts(session.state, catalog, products, sent, recovery);
          if (restored.length) session.state.bulkAlertVendors[catalog.vendor] = true;
          for (const sku of restored) queue.set(`${catalog.vendor}:${sku}`, { catalog, sku, sent });
          if (restored.length) console.log(`${store.name}: restored ${restored.length} eligible alerts from run 239`);
        }
      }
      const withPhoto = Object.values(pending).filter(alert => alert.product.image).length;
      console.log(`${store.name} / ${catalog.city} / ${catalog.district}: ${totalSections} sections, ${products.size} products, ${Object.keys(pending).length} alerts, ${withPhoto} with photos`);
      if (live) {
        checkpoint(path, session.state);
      } else {
        for (const alert of Object.values(pending).slice(0, 3)) {
          console.log(formatAlert(alert, catalog).caption, '\nPhoto:', alert.product.image || 'missing');
        }
      }
    } catch (error) {
      console.error(`${store.name}: ${error.message}`);
      const detail = error.message.match(/^(Catalog HTTP \d+|Catalog request failed|Could not persist scanner state)/)?.[0];
      failure(`${store.name} — ${detail || 'تعذّر إكمال الفحص'}`);
    }
  }
  scanning = false;
  await delivery;
  if (live && failures.size && env.GITHUB_OUTPUT) {
    const reason = [...failures].slice(0, 3).join('، ').replace(/[\r\n]/g, ' ').slice(0, 350);
    appendFileSync(env.GITHUB_OUTPUT, `reason=${reason}\n`);
  }
  if (!live) return;
  for (const vendor of Object.keys(session.state.bulkAlertVendors)) {
    if (!Object.keys(session.state.vendors[vendor]?.pending ?? {}).length) delete session.state.bulkAlertVendors[vendor];
  }
  checkpoint(path, session.state);
  for (const store of stores) {
    const pending = Object.values(session.state.vendors)
      .filter(vendor => (vendor.store ?? 'hmarket') === store.key)
      .reduce((count, vendor) => count + Object.keys(vendor.pending).length, 0);
    const sent = sentCounts.get(store.key) ?? { photo: 0, text: 0 };
    console.log(`${store.name}: sent ${sent.photo} Telegram photo alerts, ${sent.text} text alerts; ${pending} pending`);
  }
}

function alertPriority(alert) {
  const { product, strong, drop, released, quantityOffers = [] } = alert;
  return Math.max(
    product.original && (strong || !quantityOffers.length) ? discount(product.price, product.original) : 0,
    drop ?? 0,
    released ? discount(product.price, released.price) : 0,
    ...quantityOffers.map(offer => offer.bundlePrice
      ? discount(offer.bundlePrice, product.price * offer.quantity) : offer.percent ?? 0),
  );
}

function nextQueuedPhoto(queue, state, scanning, marketRemaining) {
  let best;
  for (const [key, entry] of queue) {
    const alert = state.vendors[entry.catalog.vendor]?.pending[entry.sku];
    if (!alert) { queue.delete(key); continue; }
    if ((!scanning && state.bulkAlertVendors[entry.catalog.vendor]) ||
        (!marketRemaining && entry.catalog.store.key === 'hmarket')) continue;
    if ((alert.photoRetryAt ?? 0) > Date.now()) continue;
    const priority = alertPriority(alert);
    if (!best || priority > best.priority) best = { ...entry, key, alert, priority };
  }
  return best;
}

async function runPhotoQueue(queue, sentCounts, isScanning, session, path, env) {
  const deadline = Date.now() + 22 * 60 * 1000;
  let marketRemaining = 120;
  let photoFailures = 0;
  const deferredWarnings = new Set();
  while (Date.now() < deadline) {
    if ((session.state.telegramSendRetryAt ?? 0) > Date.now()) {
      if (!isScanning()) return;
      await sleep(1000);
      continue;
    }
    const warnings = session.state.bulkAlertWarnings;
    const warningKey = Object.keys(warnings ?? {}).find(key => !deferredWarnings.has(key));
    if (warningKey) {
      const warning = warnings[warningKey];
      try {
        await retryTelegram(async () => {
          const result = await telegramApi('sendMessage', {
            chat_id: env.HMARKET_TELEGRAM_CHAT_ID,
            message_thread_id: env.HMARKET_TELEGRAM_TOPIC_ID || undefined,
            text: [
              `⚠️ دفعة تنبيهات كبيرة في ${warning.store} (${warning.district})`,
              `وصل الفحص إلى ${warning.count} منتجًا مؤهلًا لتنبيه جديد في جولة واحدة.`,
              'بتنرسل العروض تدريجيًا أثناء الفحص، والباقي يكمل مع الجولة التالية ما دام العرض ساريًا.',
            ].join('\n'),
          }, env);
          if (!result?.message_id) throw new TelegramDeliveryUnconfirmed('Telegram bulk alert warning delivery could not be confirmed');
        });
        delete warnings[warningKey];
        console.log(`${warning.store}: sent bulk alert warning`);
      } catch (error) {
        if (error instanceof TelegramRateLimit) session.state.telegramSendRetryAt = error.retryAt;
        else if (error instanceof TelegramDeliveryUnconfirmed && !error.safeToRetry) delete warnings[warningKey];
        else deferredWarnings.add(warningKey);
        console.warn(`${warning.store}: bulk alert warning: ${error.message}`);
      }
      if (!Object.keys(warnings).length) delete session.state.bulkAlertWarnings;
      checkpoint(path, session.state);
      await sleep(4500);
      continue;
    }
    const next = nextQueuedPhoto(queue, session.state, isScanning(), marketRemaining);
    if (!next) {
      if (!isScanning()) return;
      await sleep(200);
      continue;
    }
    const { key, catalog, sku, sent, alert, priority } = next;
    const store = catalog.store;
    const pending = () => session.state.vendors[catalog.vendor].pending;
    queue.delete(key);
    checkpoint(path, session.state);
    let result;
    try {
      result = await sendProductAlert(alert, catalog, env, () => pending()[sku] === alert &&
        (isScanning() || !session.state.bulkAlertVendors[catalog.vendor]));
    } catch (error) {
      if (error instanceof TelegramRateLimit) {
        session.state.telegramSendRetryAt = error.retryAt;
        if (pending()[sku] === alert) queue.set(key, { catalog, sku, sent });
        console.warn(`${error.message}; unsent alerts remain queued`);
      } else if (error instanceof TelegramDeliveryUnconfirmed) {
        if (pending()[sku] === alert) alert.photoRetryAt = Date.now() + 300000;
        photoFailures++;
        if (photoFailures >= 3) {
          session.state.telegramSendRetryAt = Date.now() + 120000;
          photoFailures = 0;
        }
        console.warn(`${store.name}: ${error.message}; alert ${sku} deferred`);
      } else throw error;
      checkpoint(path, session.state);
      await sleep(4500);
      continue;
    }
    if (result === null) continue;
    const current = pending()[sku];
    if (current?.quantitySignature && current.quantitySignature !== alert.quantitySignature) {
      current.strong = false;
      current.drop = null;
      current.previous = null;
    } else {
      delete pending()[sku];
      queue.delete(key);
    }
    sent.set(sku, alert.quantitySignature ?? null);
    photoFailures = 0;
    if (alert.released?.messageId) {
      session.state.telegramKeyboardEdits ??= [];
      session.state.telegramKeyboardEdits.push({
        messageId: alert.released.messageId, sku, price: alert.released.price, store: store.key, name: alert.product.name,
      });
    }
    checkpoint(path, session.state);
    const count = sentCounts.get(store.key) ?? { photo: 0, text: 0 };
    count[result]++;
    sentCounts.set(store.key, count);
    if (store.key === 'hmarket') marketRemaining--;
    const total = count.photo + count.text;
    if (result === 'text') console.log(`${store.name}: sent alert ${sku} without a photo`);
    if (total === 1 || total % 10 === 0) {
      console.log(`${store.name}: sent ${total} Telegram alerts; latest queued priority ${priority.toFixed(2)}%`);
    }
    await sleep(store.key === 'othaim' || store.key === 'panda' ? storeMessageDelay : 4500);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
