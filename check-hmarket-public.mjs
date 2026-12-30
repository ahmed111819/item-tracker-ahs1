import { readCatalog, productFrom } from './hmarket-scanner.mjs';
import { chromium } from 'playwright-core';

const stores = [
  [
    "hmarket",
    "6f2f8ff4-c375-49cb-8ea2-d1a8ed179900",
    "07858e11-ebe7-4b9d-b273-fdfc8a93089f",
    "https://hungerstation.com/sa-ar/hmarket/category/فواكه-dad25a53-3951-4094-bfac-7799c2a716b3"
  ],
  [
    "othaim",
    "f539b3d8-ab7c-472c-8240-e6b82b0b9e87",
    "7f0c418a-dcfb-4a89-893f-7f4f4c7304d5",
    "https://hungerstation.com/sa-ar/supermarkets/al-othaim-65969/category/خضروات-وفواكه-طازجة-1b7be4db-e9c2-4dda-ae08-000a5b539e2c"
  ],
  [
    "panda",
    "89cf69ce-dad6-4251-86c7-03d652a07b73",
    "4d4868e2-9f97-4ac3-8fe2-cb531b248e9b",
    "https://hungerstation.com/sa-ar/supermarkets/panda-59709/category/خضروات-وفواكه-طازجة-1b7be4db-e9c2-4dda-ae08-000a5b539e2c"
  ]
];
const browser = await chromium.launch({ channel: 'chrome' });
try {
  for (const [name, vendorId, categoryId, url] of stores) {
    const page = await browser.newPage();
    try {
      const response = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 25000 });
      console.log(name, 'public page', response.status(), 'challenge:', response.headers()['cf-mitigated'] === 'challenge');
      if (response.ok()) {
        const catalog = readCatalog(await page.content());
        console.log(name, 'sections:', catalog.sections.length, 'same vendor:', catalog.vendor === vendorId);
      }
    } catch (error) { console.log(name, 'page', error.name); }
    finally { await page.close(); }
    const params = new URLSearchParams({vendorId, isDarkstore: String(name === 'hmarket'), locale: 'ar-SA', page: '1', perPage: '100', categoryId});
    try {
      const result = await fetch('https://hungerstation.com/cw-api/category-products?' + params, { signal: AbortSignal.timeout(20000) });
      console.log(name, 'product listing', result.status, 'challenge:', result.headers.get('cf-mitigated') === 'challenge');
      if (result.ok) {
        const data = await result.json();
        console.log(name, 'priced items:', data.items.map(productFrom).filter(Boolean).length, 'total:', data.meta.totalCount);
      }
    } catch (error) { console.log(name, 'products', error.name); }
  }
} finally { await browser.close(); }
