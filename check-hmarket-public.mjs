import { chromium } from 'playwright-core';

// Use the same public samples as the direct Node.js check in run 2339.
const listings = {
  hmarket: 'https://hungerstation.com/cw-api/category-products?vendorId=6f2f8ff4-c375-49cb-8ea2-d1a8ed179900&isDarkstore=true&locale=ar-SA&page=1&perPage=100&categoryId=25b208c8-a78f-446e-abde-769171bb5028',
  othaim: 'https://hungerstation.com/cw-api/category-products?vendorId=f539b3d8-ab7c-472c-8240-e6b82b0b9e87&isDarkstore=false&locale=ar-SA&page=1&perPage=100&categoryId=a1c9933b-5394-4da0-9007-d7f52ebd9a00',
  panda: 'https://hungerstation.com/cw-api/category-products?vendorId=89cf69ce-dad6-4251-86c7-03d652a07b73&isDarkstore=false&locale=ar-SA&page=1&perPage=100&categoryId=a1c9933b-5394-4da0-9007-d7f52ebd9a00',
};

const browser = await chromium.launch({ channel: 'chrome', headless: true });
try {
  console.log('Chrome', browser.version(), 'on', process.platform);
  for (const [store, url] of Object.entries(listings)) {
    // A non-persistent, isolated browser context per store. No warm-up visit.
    const context = await browser.newContext();
    try {
      const page = await context.newPage();
      let firstRequest;
      let firstResponse;
      page.once('request', request => { firstRequest = request; });
      page.on('response', response => {
        if (response.request() === firstRequest) firstResponse = response;
      });
      const response = await page.goto(url, { waitUntil: 'commit', timeout: 20000 });
      if (!response || !firstResponse || firstRequest.method() !== 'GET' || firstRequest.url() !== url) {
        throw new Error('Unexpected first request');
      }
      const status = response.status();
      console.log('CHROME_FIRST', store, firstRequest.method(), firstResponse.status(),
        firstResponse.statusText(), 'sameUrl=' + (response.url() === url));
      const type = (await response.headerValue('content-type'))?.split(';')[0] || 'unknown';
      const challenge = (await response.headerValue('cf-mitigated')) === 'challenge';
      console.log('CHROME_FINAL', store, status, type, 'challenge=' + challenge);
      if (store === 'hmarket') {
        await page.waitForLoadState('domcontentloaded', { timeout: 5000 }).catch(() => {});
        await page.screenshot({ path: 'hmarket-public.png', timeout: 5000 })
          .catch(error => console.warn('Screenshot unavailable', error.name));
      }
      if (status !== 200 || type !== 'application/json' || challenge) {
        process.exitCode = 1;
        continue;
      }
      const data = await response.json();
      const items = Array.isArray(data?.items) ? data.items : [];
      const priced = items.filter(item => Number.isFinite(item?.price)).length;
      console.log('CHROME_ITEMS', store, JSON.stringify({
        items: items.length, priced, total: data?.meta?.totalCount, last: data?.meta?.isLastPage,
      }));
      if (!priced) process.exitCode = 1;
    } catch (error) {
      console.error('CHROME_ERROR', store, error.name, error.message.split('\n')[0].slice(0, 100));
      process.exitCode = 1;
    } finally {
      await context.close();
    }
  }
} finally {
  await browser.close();
}
