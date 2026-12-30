import { readCatalog, scanCatalog } from './hmarket-scanner.mjs';
import { chromium } from 'playwright-core';

const entries = [
  [
    "hmarket",
    "https://hungerstation.com/sa-ar/hmarket/category/فواكه-dad25a53-3951-4094-bfac-7799c2a716b3"
  ],
  [
    "othaim",
    "https://hungerstation.com/sa-ar/supermarkets/al-othaim-65969/category/خضروات-وفواكه-طازجة-1b7be4db-e9c2-4dda-ae08-000a5b539e2c"
  ],
  [
    "panda",
    "https://hungerstation.com/sa-ar/supermarkets/panda-59709/category/خضروات-وفواكه-طازجة-1b7be4db-e9c2-4dda-ae08-000a5b539e2c"
  ]
];
const browser = await chromium.launch({ channel: 'chrome' });
try {
  for (const [name, url] of entries.slice(0,1)) {
    const page = await browser.newPage({viewport: {width: 1120, height: 710}});
    try {
      const response = await page.goto(url, { waitUntil: 'load', timeout: 30000 });
      console.log(name, 'public page', response.status(), 'challenge:', response.headers()['cf-mitigated'] === 'challenge');
      await page.waitForSelector('script#__NEXT_DATA__', { state: 'attached', timeout: 15000 }).catch(() => {});
      if (new URL(page.url()).origin !== 'https://hungerstation.com') throw Error('Unexpected site');
      const data = await page.content();
      console.log(name, 'finished loading, challenge page:', /<title>Just a moment/i.test(data), 'has site data:', data.includes('__NEXT_DATA__'));
      const png = await page.screenshot({path: 'hmarket-public.png'});
      console.log('Screenshot of the signed-out public page (PNG):');
      for (const chunk of png.toString('base64').match(/.{1,2000}/g)) console.log('SCREEN_PNG ' + chunk);
      const catalog = readCatalog(data);
      console.log(name, 'sections:', catalog.sections.length);
      const products = await scanCatalog(catalog, {
        limit: 1, request: async url => {
          const r = await page.request.get(url, {timeout: 20000});
          console.log(name, 'product listing', r.status(), 'challenge:', r.headers()['cf-mitigated'] === 'challenge');
          if (!r.ok()) throw Error('Listing unavailable');
          return r;
        },
      });
      console.log(name, 'priced items:', products.size);
    } catch (error) {
      console.error(name, 'catalog or products unavailable', error.name);
      process.exitCode = 1;
    } finally { await page.close(); }
  }
} finally { await browser.close(); }
