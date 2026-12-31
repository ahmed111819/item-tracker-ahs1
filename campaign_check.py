import green_promotion_tracker as g
import time,json
from playwright.sync_api import sync_playwright
url="https://www.amazon.sa/promotion/psp/A3B5D52TPMUQFP"
with sync_playwright() as p:
    browser=p.chromium.launch(channel="chrome")
    page=browser.new_page(locale="en-US", timezone_id="Asia/Riyadh")
    for i in range(4):
        resp=page.goto(url,wait_until="domcontentloaded")
        print("STATUS",resp.status)
        if resp.ok:break
        if resp.status!=503 or i==3:raise RuntimeError(resp.status)
        time.sleep(60)
    page.wait_for_timeout(2500)
    for label in ["See terms","How to claim"]:
        obj=page.get_by_text(label,exact=True).first
        if obj.is_visible():
            obj.click(timeout=5000)
            page.wait_for_timeout(700)
            print("RULES",page.locator(".a-popover:visible,[role=dialog]:visible").all_inner_texts().__str__()[:1200])
            page.keyboard.press("Escape")
    for name in ["Beauty","Baby Product","Industrial, Scientific","Health and Beauty"]:
        btn=page.get_by_text(name,exact=True).filter(visible=True).last
        if not btn.count():continue
        try:
            btn.click(timeout=3500)
            page.wait_for_timeout(3500)
            for batch in range(45):
                cards=page.locator("[data-asin]").evaluate_all(g.READ_PRODUCT_CARDS)
                print("DEPT",name,len(cards))
                print("ITEMS",json.dumps({c['asin']:float(g.read_card_price(c) or 0) for c in cards}))
                if not g.load_next_promotion_batch(page,[c["asin"] for c in cards]):break
            if page.get_by_text("Department",exact=True).count():
                print("FILTER",page.locator('body').inner_text().split('Department')[-1][:160].replace("\n"," "))
            if not page.get_by_text("Industrial, Scientific",exact=True).filter(visible=True).count():
                if not page.goto(url,wait_until="domcontentloaded").ok: break
            else: btn.click(timeout=3000)
            page.wait_for_timeout(2700)
        except Exception as e:print("ERROR",str(e)[:90])
    for asin in ['B08CFWR2CC','B07T4JJZYN','B00TB00EGA']:
        resp=page.goto('https://www.amazon.sa/dp/'+asin,wait_until="domcontentloaded")
        print("DETAIL",asin,resp.status)
        if not resp.ok:break
        page.wait_for_timeout(2500)
        print("LABELS",page.locator('#promotions_feature_div,[id^=promoMessage],a[href*="/promotion/psp/"]').all_inner_texts().__str__()[:550],page.locator('a[href*="A3B5D52TPMUQFP"]').count())
    browser.close()