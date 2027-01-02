"""Parse each explicit offer independently and calculate its cost basis.

No stacking is inferred. Basket estimates assume equal-priced eligible units;
unverified eligibility, banking and membership terms require review.
"""
from __future__ import annotations

import json
import os
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from deal_parser_v2 import normalize_text, _price_markdown

NUM = r"\d+(?:\.\d{1,2})?"
AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?"
ITEM = r"(?:items?|products?|units?|pieces?|قطعة|قطع|القطع|منتج|منتجات|المنتجات|وحدة|وحدات|حبات|حبة)"
BUY = r"(?:buy|purchase|اشتر(?:ي|ِ)?|اشتري|اشتري|شراء)"
GET = r"(?:get|receive|واحصل(?:\s+عل[ىي])?|احصل(?:\s+عل[ىي])?|وخذ)"
COUPON = r"(?:coupon|voucher|(?:ال)?قسيم[ةه]|كوبون)"
CURRENCY = r"(?:SAR|SR|ريال(?:ا)?(?:\s*سعودي(?:ا)?)?|ر\.?\s*س\.?|﷼)"
UNVERIFIED_TERMS = re.compile(r"\b(?:up to|if you qualify|credit cards?|code(?=\s*:)|maximum|max\.?|bank|cardholders?|subscribe|subscription|cashback|prime|selected|minimum|members?\s+only|per\s+(?:item|unit)|each|first\s+order|new\s+customers?|exclusively|app\s+only|with\s+code|promo\s+code|tasheel|eligible|different|cheapest|lowest)\b|حتى|بحد\s*(?:اقصى|أقصى)|بنك|بطاقة|اشتراك|استرداد|برايم|مختار|مؤهل|الارخص|الأرخص|الاقل|الأقل|لكل\s*(?:قطعة|منتج)|الحد\s*الأدنى|لأول\s*طلب|رمز\s*الخصم", re.I)
_REPORTED = set()
_MISSED_BUNDLES = set()
_BUNDLE_HINT = re.compile(r'\d{1,2}\s*(?:for\s+(?:the\s+price\s+of\s+)?|بسعر\s*|بثمن\s*)\d{1,2}(?![\d.])', re.I)
# A fetched card uses textContent, so "Get 3 for 2FREE delivery" can be
# one string. Only a known fulfillment boundary may replace the end anchor.
OFFER_END = (
    r'(?=\s*(?:$|(?:FREE\s+)?(?:delivery|shipping|returns?)\b|'
    r'add\s+to\s+cart\b|only\s+\d+\s+left\b|tomorrow\b|'
    r'(?:ال)?توصيل\s+مجاني|شحن\s+مجاني|إضافة\s+إلى\s+عربة|غدا\b))'
)
# Shipping qualifiers belong to delivery, not to the preceding offer.
DELIVERY = re.compile(rf'(?:FREE\s+|{CURRENCY}\s*{AMOUNT}\s+)?(?:delivery|shipping)(?:\b|(?=This item|Temporarily))|(?:ال)?توصيل\s+مجاني|شحن\s+مجاني', re.I)
OTHER_SELLERS = re.compile(r'more buying choices|another way to buy|خيارات شراء أخرى|طرق أخرى للشراء', re.I)
PRICE_LABEL = re.compile(r'price,\s*product page|السعر[،,]\s*صفحة المنتج', re.I)
MORE = r'(?:\+|or\s+more|أو\s*أكثر|او\s*اكثر|فأكثر)'
ANY = r'(?:any\s+|أي\s*(?:من\s*)?)?'
CASH = rf'(?:{CURRENCY}\s*(?P<a>{AMOUNT})|(?P<b>{AMOUNT})\s*{CURRENCY})'
CHECKOUT = r'(?:(?:at|on)\s+checkout|عند\s*(?:الدفع|إتمام\s*الشراء|اتمام\s*الشراء))'
TERMINAL_NUMBER_DOT = re.compile(r'(?<=\d)\.' + OFFER_END, re.I)
PRIME_PRICE = (
    r'^(?:join\s+(?:amazon\s+)?prime\s+to\s+buy\s+this\s+(?:item|product)\s+(?:at|for)'
    r'|انضم\s+(?:إلى|الى)\s+(?:أمازون\s+|امازون\s+)?برايم\s+لشراء\s+هذا\s+المنتج\s+ب(?:سعر)?)\s*'
    rf'(?:{CURRENCY}\s*(?P<prime_a>{AMOUNT})|(?P<prime_b>{AMOUNT})\s*{CURRENCY})\s*\.?$'
)
QUANTITY_TIER = (
    rf'{BUY}\s*(?P<q>\d+)\s*(?:{ITEM}\s*)?(?:and\s*)?'
    rf'(?:get|save|وفر|و?احصل(?:\s+عل[ىي])?)\s*(?:خصم\s*)?'
    rf'(?P<rate>{NUM})\s*%\s*(?:off\b)?'
)
SAVINGS_BADGE = re.compile(rf'^(?:save|وفر|خصم)\s*(?P<rate>{NUM})\s*%\s*\.?$', re.I)
PARTIAL_QUANTITY = (
    rf'^{BUY}\s*(?P<q>\d+)\s*(?:{ITEM}\s*)?[,،]?\s*(?:and\s+)?'
    rf'(?:save|get|وفر|و?احصل(?:\s+عل[ىي])?)\s*(?:خصم\s*)?(?P<rate>{NUM})\s*%'
    rf'\s*(?:off\s*)?(?:on|على)\s*(?:the\s+)?(?:(?:cheapest|lowest-priced)\s+)?'
    rf'(?:(?P<discounted>\d+)\s*(?:{ITEM})?|(?:one|قطعة\s+واحدة|القطعة\s+الأرخص|القطعة\s+الارخص|cheapest\s+item))'
    r'(?:\s+(?P<same>of the same (?:item|product)|من نفس المنتج))?'
    r'(?:\s+(?:cheapest|lowest-priced|الأرخص|الارخص))?\s*\.?$'
)
CAPPED_QUANTITY = (
    rf'^(?:save|وفر|خصم)\s*(?P<rate>{NUM})\s*%\s*(?:on|على)\s*'
    rf'(?P<q>\d+)\s*(?:\+|or\s+more|أو\s*أكثر|او\s*اكثر)\s*(?:{ITEM})?'
    r'(?:\s*(?:from\s+(?:the\s+)?)?(?:UAE|UK|Germany|America|USA|الإمارات|الامارات|ألمانيا|المانيا|أمريكا|امريكا|بريطانيا))?'
    rf'\s*[,،]?\s*(?:up\s+to|maximum(?:\s+savings\s+of)?|بحد\s*أقصى|بحد\s*اقصى|حتى)\s*'
    rf'(?:{CURRENCY}\s*(?P<cap_a>{AMOUNT})|(?P<cap_b>{AMOUNT})\s*{CURRENCY})\s*\.?$'
)
SPEND_TIER = (
    rf'(?:save\s+(?P<en>{NUM})\s*%\s+when\s+you\s+(?:buy|spend)\s+'
    rf'{CURRENCY}\s*(?P<spend_en>{AMOUNT})(?:\s+or\s+more)?(?:\s+(?:of|on)\s+(?:select|selected|eligible)\s+{ITEM})?'
    rf'|خصم\s*(?:بنسبة\s*)?(?P<ar>{NUM})\s*%\s*(?:على\s*أي|عند\s*شراء\s*ب(?:قيمة|مبلغ))\s*'
    rf'(?P<spend_ar>{AMOUNT})\s*{CURRENCY})'
)


def number(value):
    try:
        n = Decimal(str(value).replace(',', ''))
        return n if n.is_finite() and n >= 0 else None
    except Exception:
        return None


def money(value):
    return float(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def calculated(kind, description, unit, quantity=1, *, paid_quantity=None,
               percent=None, amount=None, total=None, stated=None):
    """All verified percentages derive from regular_total and payable_total."""
    price = number(unit)
    qty = number(quantity)
    if not price or not qty or qty != qty.to_integral_value() or qty > 1000:
        return None
    regular = price * qty
    if paid_quantity is not None:
        pay = price * Decimal(paid_quantity)
    elif percent is not None:
        p = number(percent)
        if p is None or not 0 < p <= 100:
            return None
        pay = regular * (1 - p / 100)
    elif amount is not None:
        a = number(amount)
        if a is None:
            return None
        pay = regular - a
    else:
        pay = number(total)
    if pay is None or not 0 <= pay < regular:
        return None
    saving = regular - pay
    rate = saving / regular * 100
    # Keep the exact rate for threshold comparisons, even when display rounds up.
    return dict(type=kind, description=description, quantity=int(qty),
                regular_total=money(regular), pay_price=money(pay), saving=money(saving),
                discount_percent=money(rate), effective_basket_discount_percent=money(rate),
                actual_rate=float(rate),
                stated_discount_percent=float(stated) if stated is not None else money(rate),
                calculation=f'({money(regular)} - {money(pay)}) / {money(regular)} * 100',
                quantity_condition=int(qty) > 1, equal_price_assumption=int(qty) > 1)


def classify_offers(current_price, reference_price, card_text, *, regular_price_verified=True,
                    estimate_campaign_basket=False):
    # Preserve sentence boundaries before whitespace normalization. A percent
    # elsewhere in a card must never be attributed to a nearby coupon marker.
    raw = str(card_text or '')
    # Prices and badges after another seller's heading do not belong to the
    # featured price. Preserve a lone price card following a seller list.
    primary = OTHER_SELLERS.split(raw, maxsplit=1)[0]
    if PRICE_LABEL.search(primary):
        raw = primary
    # Amazon may wrap an attached coupon phrase onto two adjacent lines.
    raw = re.sub(rf'(%|{CURRENCY})\s*\n\s*((?:with|مع|باستخدام)\s*(?:a\s+|the\s+)?{COUPON})', r'\1 \2', raw, flags=re.I)
    raw = re.sub(rf'({COUPON}\s*(?:خصم|بقيمة|بخصم|of|for)?)[ \t]*\n\s*(?=\d)', r'\1 ', raw, flags=re.I)
    raw = re.sub(rf'({BUY}\s*\d+\s*[,،]?)\s*\n\s*(?=save|وفر|و?احصل|get)', r'\1 ', raw, flags=re.I)
    raw = re.sub(rf'(save|وفر|خصم)\s*\n\s*(?={CURRENCY}|\d)', r'\1 ', raw, flags=re.I)
    raw = re.sub(r'ر\s*\.\s*س\.?', 'ريال ', raw)
    raw = re.sub(r'(عند\s*شراء|على\s*أي)\s*قطعتين', r'\1 2 قطع', raw)
    # Inline product-page links delimit independent badges, e.g. a checkout
    # saving followed by a sign-in-only bank promotion. Keep trailing caps
    # and eligibility wording attached unless another badge clearly starts.
    raw = re.sub(r'\s+(?:Shop qualifying items|Shop items\s*\|\s*Terms|Terms|تسوق المنتجات المؤهلة)'
                 r'(?=\s*(?:$|Sign in to redeem\b|Save\s+\d|وفر\s*\d|سجل الدخول))',
                 '\n', raw, flags=re.I)
    raw = re.sub(r'\bCoupon:\s*Apply\s+(?=(?:SAR\s*)?\d+(?:\.\d+)?\s*%?\s*coupon\b)', '', raw, flags=re.I)
    # An explicit "apply" label can precede a value without a second coupon word.
    raw = re.sub(rf'({COUPON})\s*[:：]\s*(?:apply|clip|تطبيق|طبّق|طبق)\s+'
                 rf'(?=(?:{CURRENCY}\s*)?\d)', r'\1: ', raw, flags=re.I)
    clauses = [normalize_text(t) for t in re.split(r'[\n;؛]|(?<=[%!?])\s*\.\s*|(?<!\d)\.(?!\d)', raw)]
    clauses = [t for t in clauses if t]
    offers, unknown = [], []
    price_drop = _price_markdown(current_price, reference_price)

    def add(candidate):
        if candidate and candidate['quantity_condition'] and not regular_price_verified:
            unknown.append(dict(text=candidate['description'][:500], reason='unit_price_unverified'))
            return
        if candidate and not any((x['type'],x['quantity'],x['pay_price'],x['stated_discount_percent']) ==
                                 (candidate['type'],candidate['quantity'],candidate['pay_price'],candidate['stated_discount_percent']) and
                                 x.get('minimum_spend') == candidate.get('minimum_spend') and
                                 x.get('maximum_saving') == candidate.get('maximum_saving') for x in offers):
            offers.append(candidate)

    for text in clauses:
        # Amazon ends quantity badges with a full stop, sometimes glued to
        # "FREE delivery". Only strip it at a verified end, never in 2.50.
        # The fast fetcher flattens titles, prices, badges and shipping into one line.
        labels = list(PRICE_LABEL.finditer(text))
        if labels:
            text = text[labels[0].end():labels[1].start() if len(labels) > 1 else None].strip()
        if not re.search(r'\bprime members?\b|برايم', text, re.I):
            text = DELIVERY.split(text, maxsplit=1)[0].strip()
        text = re.sub(r'\s*(?:add\s+to\s+cart|only\s+\d+\s+left\b|إضافة\s+إلى\s+عربة).*$', '', text, flags=re.I)
        if not text:
            continue
        # Amazon appends an optional assembly service after the offer badge.
        text = re.sub(r'\s+Service:\s*Assembly\s*$', '', text, flags=re.I)
        text = TERMINAL_NUMBER_DOT.sub('', text)
        text = re.sub(rf'({BUY})\s*(?:قطعتين|منتجين|اثنين|اثنتين)\b', r'\1 2 قطع', text, flags=re.I)
        text = re.sub(rf'({BUY})\s*(?:خمسة|خمس)\b', r'\1 5', text, flags=re.I)
        text = re.sub(rf'({BUY}|{GET})\s*(?:ثلاثة|ثلاث|three)\b', r'\1 3', text, flags=re.I)
        text = re.sub(rf'({BUY}|{GET})\s*(?:two|قطعتين|منتجين)\b', r'\1 2', text, flags=re.I)
        text = re.sub(rf'({BUY}|{GET})\s*(?:one|واحد(?:ة)?|قطعة)\b', r'\1 1', text, flags=re.I)
        # Amazon may put the ordinal free item in place of its count.
        text = re.sub(rf'({BUY}\s*2\s*(?:{ITEM}\s*)?[,،]?\s*)(?:واحصل على\s*|و\s*)الثالثة\s*(?:مجانا|مجانية)' + OFFER_END,
                      r'\1واحصل على 1 مجانا', text, flags=re.I)
        badge = SAVINGS_BADGE.fullmatch(text)
        if badge and price_drop:
            advertised = number(badge['rate'])
            calculated_rate = number(price_drop['discount_percent'])
            if advertised == calculated_rate.quantize(advertised, rounding=ROUND_HALF_UP):
                continue

        prime = re.fullmatch(PRIME_PRICE, text, re.I)
        if prime:
            member_price = number(prime['prime_a'] or prime['prime_b'])
            regular_price = number(current_price) if regular_price_verified else None
            if regular_price and member_price and member_price < regular_price:
                offer = calculated('prime_price_promotion', text, regular_price, total=member_price)
                offer['discount_percent'] = float((regular_price - member_price) / regular_price * 100)
                add(offer)
            else:
                unknown.append(dict(text=text[:500], reason='prime_regular_price_unverified'))
            continue

        tiers = list(re.finditer(QUANTITY_TIER, text, re.I))
        if len(tiers) >= 2:
            remainder = re.sub(QUANTITY_TIER, '', text[tiers[0].start():], flags=re.I)
            remainder = re.sub(r'add\s+to\s+cart.*$', '', remainder, flags=re.I)
            remainder = re.sub(r'(?:off\s+)?on\s+toys|على\s*(?:الالعاب|الألعاب)', '', remainder, flags=re.I)
            if not remainder.strip(' ,،.') and not UNVERIFIED_TERMS.search(text):
                candidates = [
                    calculated('quantity_tier_promotion', text, current_price,
                               int(tier['q']), percent=tier['rate'])
                    for tier in tiers
                ]
                if all(candidates):
                    for candidate in candidates:
                        add(candidate)
                else:
                    unknown.append(dict(text=text[:500], reason='missing_price_or_invalid_equation'))
            else:
                unknown.append(dict(text=text[:500], reason='unverified_quantity_tiers'))
            continue

        extra = re.fullmatch(
            rf'(?:buy\s*&?\s*get\s+(?:extra|additional)\s+|اشتر(?:ي)?\s*واحصل\s*على\s*خصم\s*إضافي\s*)'
            rf'(?P<rate>{NUM})\s*%\s*(?:off)?', text, re.I
        )
        if extra:
            candidate = calculated('checkout_promotion', text, current_price, percent=extra['rate'])
            if candidate:
                add(candidate)
            else:
                unknown.append(dict(text=text[:500], reason='missing_price_or_invalid_equation'))
            continue

        occupied = []
        review_start = len(unknown)

        def scan(pattern, factory, *, reviewed_terms=False):
            for match in re.finditer(pattern, text, re.I):
                if any(match.start() < b and match.end() > a for a,b in occupied):
                    continue
                occupied.append(match.span())
                # Restrictions alter the equation or eligibility: never infer
                # them from an unrelated displayed unit price.
                if not reviewed_terms and UNVERIFIED_TERMS.search(text):
                    unknown.append(dict(text=text[:500], reason='conditional_or_capped_offer'))
                    continue
                candidate = factory(match)
                if candidate and 'review_reason' in candidate:
                    unknown.append(dict(text=text[:500], reason=candidate['review_reason'],
                                        maximum_basket_discount_percent=candidate['maximum_basket_discount_percent']))
                elif candidate:
                    add(candidate)
                else:
                    unknown.append(dict(text=match.group(0)[:500], reason='missing_price_or_invalid_equation'))

        def partial_quantity(match):
            quantity = int(match['q'])
            discounted = int(match['discounted'] or 1)
            rate = number(match['rate'])
            if not rate or rate > 100 or not 0 < discounted < quantity:
                return None
            upper_bound = rate * discounted / quantity
            # Only the verified campaign summary labels its examples as
            # equal-price estimates. Keep this out of product threshold checks.
            if not match.groupdict().get('same') and not estimate_campaign_basket:
                return dict(review_reason='cheapest_items_require_basket_prices',
                            maximum_basket_discount_percent=money(upper_bound))
            return calculated('partial_quantity_promotion', match[0], current_price, quantity,
                              percent=upper_bound, stated=rate)

        def capped_quantity(match):
            rate = number(match['rate'])
            cap = number(match['cap_a'] or match['cap_b'])
            price = number(current_price)
            quantity = int(match['q'])
            if not price or not rate or rate > 100 or not cap or not 2 <= quantity <= 1000:
                return None
            saving = min(price * quantity * rate / 100, cap)
            result = calculated('capped_quantity_promotion', match[0], price, quantity,
                                amount=saving, stated=rate)
            if result:
                result['maximum_saving'] = money(cap)
            return result

        def spend_tier(match):
            # A clean clause may contain several tiers separated by commas.
            # Extra terms could change eligibility or cap the saving.
            remainder = re.sub(SPEND_TIER, '', text, flags=re.I).strip(' .,،')
            if remainder:
                return None
            rate = number(match['en'] or match['ar'])
            spend = number(match['spend_en'] or match['spend_ar'])
            result = calculated('spend_tier_promotion', match[0], spend, percent=rate)
            if result:
                result['minimum_spend'] = money(spend)
            return result

        scan(PARTIAL_QUANTITY, partial_quantity, reviewed_terms=True)
        # "Save 50% on 1 when you buy 2" discounts only one item. Without
        # prices for the eligible basket, report the bound for review only.
        scan(rf'^(?:save|وفر|خصم)\s*(?P<rate>{NUM})\s*%\s*(?:on|على)\s*'
             rf'(?P<discounted>\d+)\s*(?:{ITEM}\s*)?(?:when you buy|عند شراء)\s*'
             rf'(?P<q>\d+)\s*(?:{ITEM})?\.?$', partial_quantity, reviewed_terms=True)
        scan(CAPPED_QUANTITY, capped_quantity, reviewed_terms=True)
        scan(SPEND_TIER, spend_tier, reviewed_terms=True)

        # Match both orders before a coupon or a flat saving can consume the amount.
        group = rf'{ANY}(?P<q>\d+)(?!\d|[,.]\d)\s*(?:{ITEM}\s*)?(?:{MORE}\s*)?'
        buy = rf'{BUY}\s*{group}'
        saving = rf'(?:save|(?:و)?وفر|(?:و)?خصم|(?:and\s+)?{GET}\s*(?:a\s+)?(?:discount\s+of\s+|خصم\s*(?:بقيمة\s*)?)?)'
        join = r'[,،:–-]?\s*(?:and\s+|و\s*)?'
        end = rf'\s*(?:off\s*)?(?:{CHECKOUT}\s*)?\.?{OFFER_END}'

        def fixed_group(match):
            quantity = int(match['q'])
            if quantity < 2:
                return None
            return calculated('quantity_cash_promotion', match[0], current_price, quantity,
                              amount=match['a'] or match['b'])

        scan(rf'{buy}{join}{saving}\s*{CASH}{end}', fixed_group)
        scan(rf'(?:save|get|وفر|خصم)\s*{CASH}\s*(?:off\s+)?(?:when\s+you\s+buy|on|عند\s*شراء|على)\s*{group}{end}', fixed_group)

        def spend_saving(match):
            minimum = number(match['minimum_a'] or match['minimum_b'])
            result = calculated('spend_tier_promotion', match[0], minimum, amount=match['a'] or match['b'])
            if result:
                result['minimum_spend'] = money(minimum)
            return result

        scan(rf'(?:save|وفر|خصم)\s*{CASH}\s*(?:when you spend|عند (?:إنفاق|انفاق|شراء (?:منتجات )?بقيمة))\s*'
             rf'(?:{CURRENCY}\s*(?P<minimum_a>{AMOUNT})|(?P<minimum_b>{AMOUNT})\s*{CURRENCY}){end}', spend_saving)

        # X items for the price of Y items (the Y is not a currency amount).
        scan(rf'(?:{BUY}\s*|{GET}\s*)?{group}(?:for\s+(?:the\s+)?price\s+of|بسعر|بثمن)\s*(?P<p>\d+)(?![\d.])(?:\s*{ITEM})?{end}',
             lambda m: calculated('quantity_price_offer',m[0],current_price,int(m['q']),paid_quantity=int(m['p'])) if 0 < int(m['p']) < int(m['q']) else None)
        scan(rf'(?<![\d.,])(?P<q>\d+)\s+for\s+(?P<p>\d+){OFFER_END}',
             lambda m: calculated('quantity_price_offer',m[0],current_price,int(m['q']),paid_quantity=int(m['p'])) if 0 < int(m['p']) < int(m['q']) else None)

        # Buy X, get Y free; Arabic written-one/two variants are normalized
        # above before this clause reaches the matcher.
        scan(rf'{BUY}\s*{ANY}(?P<paid>\d+)\s*(?:{ITEM}\s*)?(?:{MORE}\s*)?[,،+]?\s*(?:and\s*)?{GET}\s*(?:an?\s+)?(?P<free>\d+)\s*(?:{ITEM}\s*)?(?:free|مجانا|مجانية|مجاني){end}',
             lambda m: calculated('free_items_promotion',m[0],current_price,int(m['paid'])+int(m['free']),paid_quantity=int(m['paid'])) if int(m['paid']) and int(m['free']) else None)
        scan(rf'(?:{BUY}\s*1\s*{join}{GET}\s*(?:الثانية|الثاني)|(?:القطعة\s+)?الثانية)\s*(?:مجانا|مجانية)|\bBOGO\s+free\b',
             lambda m: calculated('free_items_promotion',m[0],current_price,2,paid_quantity=1))

        scan(rf'(?<![\d.,+])(?:{BUY}\s*)?(?P<paid>\d+)\s*\+\s*(?P<free>\d+)\s*(?:free|مجانا|مجانية){end}',
             lambda m: calculated('free_items_promotion', m[0], current_price,
                                  int(m['paid']) + int(m['free']), paid_quantity=int(m['paid']))
             if int(m['paid']) and int(m['free']) else None)

        # A fixed total for a bundle must contain currency to distinguish
        # '2 for the price of 1' from '2 for SAR 1'.
        scan(rf'(?:{BUY}\s*|{GET}\s*)?{group}(?:for|مقابل|بسعر|بـ?)\s*{CASH}{end}',
             lambda m: calculated('bundle_offer',m[0],current_price,int(m['q']),total=m['a'] or m['b']) if int(m['q']) >= 2 else None)

        # Only the second unit is discounted. The basket contains both units.
        second = rf'(?:the\s+)?(?:second|2nd)\s+{ITEM}|(?:القطعة|القطعه|المنتج|الوحدة|الوحده)\s*(?:الثانية|الثانيه|الثاني)'
        def second_offer(m):
            p = number(m['rate'])
            if p is None or not 0 < p <= 100:
                return None
            result = calculated('second_item_promotion',m[0],current_price,2,percent=p/2,stated=p)
            if result:
                result['discount_basis'] = 'second_item'
            return result
        scan(rf'(?P<rate>{NUM})\s*%\s*(?:off|discount|خصم)?\s*(?:on|for|على|عند\s*شراء)?\s*(?:{second})', second_offer)
        scan(rf'(?:{second})\s*(?:بخصم|خصم|off|discount)?\s*(?P<rate>{NUM})\s*%', second_offer)

        # A quantity condition attached to a coupon needs a separate basket calculation.
        coupon_condition = (
            rf'{buy}{join}{saving}\s*(?:{CASH}|{NUM}\s*%)\s*(?:off\s*)?(?:with\s+|مع\s*)?{COUPON}'
            rf'|{COUPON}\s*(?:when\s+you\s+(?:buy|spend)|on\s+any|عند\s*(?:شراء|إنفاق)|على\s*أي)'
        )
        if re.search(coupon_condition, text, re.I) or (
                re.search(COUPON, text, re.I) and
                re.search(r'when you (?:buy|spend)|on orders|minimum spend|عند شراء|عند إنفاق|عند انفاق', text, re.I)):
            unknown.append(dict(text=text[:500], reason='quantity_coupon_terms_unverified'))
            continue

        # Coupon values must be syntactically attached to their own marker.
        # Extract these first so a quantity rate cannot borrow a coupon rate.
        scan(rf'(?:you\s+pay|pay|تدفع|ادفع)\s*(?:{CURRENCY}\s*)?(?P<a>{AMOUNT})\s*(?:{CURRENCY}\s*)?(?:with|مع|باستخدام)\s*(?:a\s+|the\s+)?{COUPON}',
             lambda m: calculated('you_pay_coupon',m[0],current_price,total=m['a']))
        scan(rf'{COUPON}\s*[:：،-]?\s*(?:خصم|بقيمة|بخصم|of|for|save|off|applied)?\s*[:،-]?\s*(?P<rate>{NUM})\s*%',
             lambda m: calculated('percent_coupon',m[0],current_price,percent=m['rate']))
        scan(rf'(?P<rate>{NUM})\s*%\s*(?:off\s*)?(?:extra\s*|additional\s*|إضافي(?:ة)?\s*)?(?:with\s*(?:a\s+|the\s+)?|مع\s*|باستخدام\s*|خصم\s*)?{COUPON}(?:\s*applied)?',
             lambda m: calculated('percent_coupon',m[0],current_price,percent=m['rate']))
        scan(rf'(?:{CURRENCY}\s*(?P<a>{AMOUNT})|(?P<b>{AMOUNT})\s*{CURRENCY})\s*(?:off\s*)?(?:(?:with\s*(?:a\s+|the\s+)?|مع\s*|باستخدام\s*))?{COUPON}(?:\s*applied)?',
             lambda m: calculated('cash_coupon',m[0],current_price,amount=m['a'] or m['b']))
        scan(rf'{COUPON}\s*[:：]?\s*(?:خصم|بقيمة|بخصم|of|for)?\s*(?:{CURRENCY}\s*(?P<a>{AMOUNT})|(?P<b>{AMOUNT})\s*{CURRENCY})',
             lambda m: calculated('cash_coupon',m[0],current_price,amount=m['a'] or m['b']))

        # Percent applies to all N items, in either word order.
        qty = rf'(?:on\s+(?:any\s+(?:of\s+)?)?|when\s+you\s+buy\s+|عند\s*شراء\s*|على\s*(?:أي\s*(?:من\s*)?)?)(?P<q>\d+)(?![\d,.]|\s*{CURRENCY})\s*(?:{ITEM})?\s*(?:{MORE})?'
        # Campaign names may contain percentages, dates and seller codes
        # ("Save 15% on 15%"). Require a complete quantity or a new badge.
        qty_end = rf'(?:{OFFER_END}|(?=\s*(?:save|وفر|خصم|{COUPON})\s*[:\d]))'
        scan(rf'(?P<rate>{NUM})\s*%\s*(?:off\s*)?{qty}{qty_end}',
             lambda m: calculated('quantity_promotion',m[0],current_price,int(m['q']),percent=m['rate'])
             if int(m['q']) >= 2 else None)
        scan(rf'{buy}{join}(?:get|save|وفر|واحصل(?:\s+عل[ىي])?|احصل(?:\s+عل[ىي])?|تحصل(?:\s+عل[ىي])?)\s*(?:a\s*)?(?:discount\s*(?:of\s*)?|خصم\s*)?(?P<rate>{NUM})\s*%'
             r'(?!\s*(?:off\s*)?(?:on|for|على|the\b|\d))',
             lambda m: calculated('quantity_promotion',m[0],current_price,int(m['q']),percent=m['rate']))

        scan(rf'(?:(?:save|خصم|وفر|get(?:\s+extra)?|احصل\s+على\s+خصم)\s*|(?<![\d.,])(?={NUM}\s*%\s*off))(?P<rate>{NUM})\s*%\s*(?:off\s*)?{CHECKOUT}\.?{OFFER_END}',
             lambda m: calculated('checkout_promotion',m[0],current_price,percent=m['rate']))

        scan(rf'(?:save|وفر|خصم)\s*{CASH}\s*{CHECKOUT}{OFFER_END}',
             lambda m: calculated('checkout_promotion', m[0], current_price, amount=m['a'] or m['b']))

        # A flat saving must not consume a fragment of a quantity offer.
        if re.search(rf'{buy}{join}{saving}\s*{CASH}', text, re.I):
            if not occupied:
                unknown.append(dict(text=text[:500], reason='unverified_quantity_terms'))
            continue
        scan(rf'(?:save|وفر|خصم)\s*(?:{CURRENCY}\s*(?P<a>{AMOUNT})|(?P<b>{AMOUNT})\s*{CURRENCY})(?:\s*(?:on\s+this\s+(?:item|product)|على\s*هذا\s*المنتج))?\s*\.?$',
             lambda m: calculated('cash_promotion',m[0],current_price,amount=m['a'] or m['b']))

        # An unspecified gift has no verifiable price or basket value.
        if re.search(r'\bfree\s+gift\b|هدية\s+مجانية', text, re.I):
            unknown.append(dict(text=text[:500], reason='gift_value_unverified'))

        if not occupied and re.search(r'\b(?:promo code|if you qualify|credit cards?)\b|رمز الخصم|بطاقة ائتمان', text, re.I):
            unknown.append(dict(text=text[:500], reason='conditional_or_capped_offer'))

        if re.search(r'\d+\s*%\s*off\s+(?:promotion available|SAR\s*[\d,.]+\s+purchase from this seller)', text, re.I):
            unknown.append(dict(text=text[:500], reason='promotion_details_required'))

        # Even with one recognized offer, retain a second unexplained one.
        residual = ''.join(' ' if any(a <= i < b for a,b in occupied) else c for i,c in enumerate(text))
        residual = re.sub(r'\bfree\s+(?:delivery|shipping|returns?)\b|(?:توصيل|شحن|ارجاع|إرجاع)\s*مجاني', '', residual, flags=re.I)
        if len(unknown) == review_start and re.search(rf'{COUPON}|\b(?:buy|free|offer)\b|(?:save|get|discount|خصم|وفر)\s*(?:(?:SAR|SR)\s*)?\d|\d+\s*%\s*off\b|مجانا|اشتر|احصل',residual,re.I):
            unknown.append(dict(text=text[:500],reason='unrecognized_offer_terms'))

    coupons = [o for o in offers if 'coupon' in o['type']]
    promos = [o for o in offers if 'coupon' not in o['type']]
    if not any(o['type'] in ('quantity_price_offer', 'bundle_offer') for o in promos):
        for clause in clauses:
            hint = _BUNDLE_HINT.search(clause)
            if hint:
                unknown.append(dict(text=clause[max(0, hint.start()-65):hint.end()+100],
                                    reason='unresolved_bundle'))
                break
    return dict(price_drop=price_drop,
                coupon=max(coupons,key=offer_rate,default=None),
                promotion=max(promos,key=offer_rate,default=None),
                offers=offers, unrecognized=unknown)


def offer_rate(offer):
    return offer.get('actual_rate', offer['discount_percent'])


def select_qualifying_offer(deals, coupon_threshold, promotion_threshold):
    eligible = [o for o in deals.get('offers',[]) if offer_rate(o) >=
                (coupon_threshold if 'coupon' in o['type'] else promotion_threshold)]
    return max(eligible, key=offer_rate, default=None)


def reviewed_promotion_details(offer):
    """Return separate eligibility and discount lines for reviewed basket offers."""
    kind = offer['type']
    if kind == 'quantity_tier_promotion':
        return (f"🛒 الكمية المطلوبة للشريحة: {offer['quantity']} قطع\n"
                f"🏷️ خصم الشريحة على الإجمالي: {offer['discount_percent']:.2f}%\n")
    if kind == 'spend_tier_promotion':
        return (f"🛒 الحد الأدنى للمنتجات المؤهلة: {offer['minimum_spend']:.2f} SAR\n"
                f"🏷️ خصم هذه الشريحة: {offer['discount_percent']:.2f}%\n")
    if kind == 'capped_quantity_promotion':
        return (f"🛒 الكمية المؤهلة: {offer['quantity']} قطع أو أكثر\n"
                f"💵 سقف التوفير: {offer['maximum_saving']:.2f} SAR\n"
                f"🏷️ خصم {offer['quantity']} من هذا المنتج بعد السقف: {offer['discount_percent']:.2f}%\n")
    if kind == 'partial_quantity_promotion':
        return (f"🏷️ نسبة الخصم على القطع المشمولة: {offer['stated_discount_percent']:.2f}%\n"
                f"🛒 التوفير على الإجمالي: {offer['discount_percent']:.2f}%\n")
    return ""


def offer_payable_details(offer):
    """Display the calculated payable amount and its purchase conditions."""
    if not offer or offer.get('pay_price') is None:
        return ""
    amount = offer['pay_price']
    kind = offer['type']
    quantity = offer.get('quantity', 1)
    if 'coupon' in kind:
        return f"💳 السعر بعد الكوبون: {amount:.2f} SAR\n"
    if kind == 'prime_price_promotion':
        return f"💳 السعر لأعضاء برايم: {amount:.2f} SAR\n"
    if kind == 'spend_tier_promotion':
        return f"💳 إجمالي السلة بعد خصم الشريحة: {amount:.2f} SAR (عند شراء {offer['minimum_spend']:.2f} SAR)\n"
    if quantity > 1:
        label = "الإجمالي التقديري" if offer.get('equal_price_assumption') and kind != 'partial_quantity_promotion' else "الإجمالي"
        return f"💳 {label} لـ{quantity} قطع بعد العرض: {amount:.2f} SAR\n"
    return f"💳 السعر بعد العرض: {amount:.2f} SAR\n"


def record_unrecognized(asin, bot_id, deals):
    """Bounded diagnostic artifact only; no Telegram messages or credentials."""
    folder = os.environ.get('UNKNOWN_OFFERS_DIR','').strip()
    if not folder:
        return
    for case in deals.get('unrecognized',[]):
        # Reserve separate space for bundle evidence even when early searches
        # fill the ordinary sample budget before the last beauty link runs.
        bundle = case['reason'] == 'unresolved_bundle'
        seen, limit = (_MISSED_BUNDLES, 50) if bundle else (_REPORTED, 100)
        key = (str(bot_id), asin if bundle else None, case['text'], case['reason'])
        if key in seen or len(seen) >= limit:
            continue
        seen.add(key)
        try:
            dest = Path(folder)
            dest.mkdir(parents=True,exist_ok=True)
            with (dest / f'{bot_id}.jsonl').open('a',encoding='utf-8') as out:
                out.write(json.dumps(dict(asin=asin,**case),ensure_ascii=False)+'\n')
        except OSError as exc:
            print(f'Unrecognized-offer diagnostic save failed ({type(exc).__name__}).')
