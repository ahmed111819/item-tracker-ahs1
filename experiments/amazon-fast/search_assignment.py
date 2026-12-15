"""Balance experimental search ownership using recorded scan durations."""

# The first scanner's beauty and healthcare searches took 529s and 411s
# in full run 41. Moving just these searches balances the observed workload.
SEARCH_TRANSFERS = (
    ("fast-test-bot1", "fast-test-bot2", 'https://www.amazon.sa/s?i=hpc&rh=n%3A12463276031%2Cp_n_deal_type%3A26902957031%2Cp_98%3A16895730031&s=price-asc-rank&dc&fs=true&ds=v1%3AIguX2am7OLTAxY9M0l2KsHRMdAuycTH0xTLcLbXem4o&qid=1794850219&ref=sr_ex_n_1', 411),
    ("fast-test-bot1", "fast-test-bot3", 'https://www.amazon.sa/s?i=beauty&rh=n%3A12462991031%2Cp_98%3A16895730031%2Cp_n_deal_type%3A26902957031&s=price-asc-rank&dc&fs=true&qid=1794215473&rnid=16641811031&ref=sr_nr_p_6_1&ds=v1%3AULawr2SSqh8hJX%2FW9QxwA4XqzREUlPihyVdD6tXZc7s', 529),
)


# Append after transfers so existing report link numbers stay unchanged.
EXTRA_SEARCHES = {
    # Today's Deals from SAR 31 through 150. Amazon's p_36 uses halalas.
    "fast-test-bot2": (
        "https://www.amazon.sa/s?i=merchant-items&me=A2XPWB6MYN7ZDK"
        "&rh=p_n_deal_type%3A26902956031%2Cp_36%3A3100-15000&s=exact-aware-popularity-rank&dc"
    ),
    # Beauty best sellers sold by Amazon.sa, using the original seller filter.
    "fast-test-bot3": (
        "https://www.amazon.sa/s?i=beauty&rh=n%3A12462991031%2Cp_98%3A16895730031"
        "%2Cp_n_deal_type%3A26902957031%2Cp_6%3AA2XPWB6MYN7ZDK&s=exact-aware-popularity-rank&dc&fs=true"
    ),
}


def assigned_search_urls(bot_id, urls):
    outgoing = {url for source, _destination, url, _estimate in SEARCH_TRANSFERS if source == bot_id}
    incoming = [url for _source, destination, url, _estimate in SEARCH_TRANSFERS if destination == bot_id]
    assigned = [url for url in urls if url not in outgoing] + incoming
    extra = EXTRA_SEARCHES.get(bot_id)
    if extra and extra not in assigned:
        assigned.append(extra)
    return assigned


def merge_product_history(current, incoming):
    if not current:
        return incoming.copy()
    older, newer = sorted((incoming, current), key=lambda product: product.get("last_seen") or "")
    appearances = {}
    for product in (older, newer):
        for appearance in (product.get("appearances") or ()):
            location = (appearance.get("search_url"), appearance.get("page"))
            previous = appearances.get(location, {})
            if (appearance.get("seen_at") or "") >= (previous.get("seen_at") or ""):
                appearances[location] = appearance
    ordered = sorted(appearances.values(), key=lambda appearance: appearance.get("seen_at") or "")
    return {**older, **newer, "appearances": ordered[-100:]}


def restore_moved_search_history(bot_id, state, load_state):
    """Copy history into the new owner's existing state before its first scan."""
    restored = state.setdefault("balanced_search_history", {})
    for source, destination, url, estimate in SEARCH_TRANSFERS:
        if destination != bot_id or restored.get(url) == source:
            continue

        previous = load_state(source)
        scan_state = previous.get("scan_state", {})
        if url in scan_state:
            state.setdefault("scan_state", {}).setdefault(url, scan_state[url])
        measured = previous.get("search_duration_seconds", {}).get(url)
        duration = measured if isinstance(measured, (int, float)) and measured > 0 else estimate
        state.setdefault("search_duration_seconds", {}).setdefault(url, duration)

        products = state.setdefault("products", {})
        for asin, record in previous.get("products", {}).items():
            if record.get("search_url") == url or any(
                appearance.get("search_url") == url for appearance in (record.get("appearances") or ())
            ):
                products[asin] = merge_product_history(products.get(asin), record)

        # The next normal checkpoint persists the merge and its marker together.
        restored[url] = source
        print(f"{bot_id}: restored tracking history for a reassigned search from {source}.")
