import green_promotion_tracker as g
import json
from promotion_digest import saving_for
from collections import Counter
seen=set()
prices={}
def header(h,body,title):
    print('TERMS',repr(h),repr(title),repr(body[body.find(h):body.find(h)+400] if h else body[500:900]))
def batch(items):
    prices.update({k:float(v[1]) for k,v in items.items()})
    print("ITEMS",json.dumps({k:float(v[1]) for k,v in items.items()}))
import time
for attempt in range(4):
    try:
        g.collect_products("https://www.amazon.sa/promotion/psp/A3B5D52TPMUQFP",batch,header,browser_channel='chrome',observed_asins=seen)
        break
    except g.PromotionPageUnavailable as e:
        print(str(e))
        if attempt==3 or '503' not in str(e): raise
        time.sleep(60)
print("TOTAL",len(seen),len(prices),"MISSING",sorted(seen-set(prices)))