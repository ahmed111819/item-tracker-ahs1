"""Collect best-effort network diagnostics for the experimental Amazon scan."""

import hashlib
import hmac
import ipaddress
import json
import os
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path


DIRECTORY_ENV = "AMAZON_SCAN_NETWORK_DIR"


def clean(value, fallback="unavailable"):
    if not isinstance(value, str) or not value.strip():
        return fallback
    return re.sub(r"[^A-Za-z0-9 .,:_+()/-]", "?", value.strip())[:100]


def curl_small(*args):
    try:
        result = subprocess.run(
            ["curl", "-q", "--silent", "--fail", "--max-time", "3", "--max-filesize", "256", *args],
            capture_output=True, text=True, check=True, timeout=4,
        )
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def fingerprint(address, family, key, repository):
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return "unavailable"
    if parsed.version != family or not parsed.is_global:
        return "unavailable"
    message = f"amazon-scan-egress-v1:{repository}:{parsed}".encode()
    digest = hmac.new(key.encode(), message, "sha256").hexdigest() if key else hashlib.sha256(message).hexdigest()
    return digest[:24]


def collect():
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    key = os.environ.get("AMAZON_NETWORK_FINGERPRINT_KEY", "")
    with ThreadPoolExecutor(max_workers=3) as pool:
        ipv4 = pool.submit(curl_small, "--ipv4", "https://api.ipify.org")
        ipv6 = pool.submit(curl_small, "--ipv6", "https://api6.ipify.org")
        region = pool.submit(
            curl_small, "--noproxy", "*", "--header", "Metadata: true",
            "http://169.254.169.254/metadata/instance/compute/location?api-version=2021-02-01&format=text",
        )
    directory = Path(os.environ[DIRECTORY_ENV])
    directory.mkdir(parents=True, exist_ok=True)
    network = {
        "Measured at (UTC)": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "Runner": clean(os.environ.get("RUNNER_NAME")),
        "Operating system": clean(os.environ.get("RUNNER_OS")),
        "Runner region (Azure metadata when available)": clean(region.result()),
        "IPv4 fingerprint": fingerprint(ipv4.result(), 4, key, repository),
        "IPv6 fingerprint": fingerprint(ipv6.result(), 6, key, repository),
        "Fingerprint format": "keyed HMAC-SHA256" if key else "repository-scoped SHA-256",
        "Chrome": clean(chrome_version()),
    }
    (directory / "runner.json").write_text(json.dumps(network), encoding="utf-8")


def chrome_version():
    try:
        return subprocess.check_output(
            ["google-chrome", "--version"], text=True, stderr=subprocess.DEVNULL, timeout=2,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def record_response(bot, method, status, headers):
    directory = os.environ.get(DIRECTORY_ENV)
    if not directory or not isinstance(status, int):
        return
    entry = (
        method, status, clean(headers.get("x-amz-cf-pop"), "-"),
        clean(headers.get("x-cache"), "-"), clean(headers.get("retry-after"), "-"),
        clean(headers.get("x-amzn-waf-action"), "-"),
    )
    try:
        # Each bot writes its own append-only file so cancellation can preserve partial results.
        with (Path(directory) / f"{bot}.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def summarize():
    directory = Path(os.environ[DIRECTORY_ENV])
    try:
        network = json.loads((directory / "runner.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        network = {}
    totals = Counter()
    details = Counter()
    for path in sorted(directory.glob("fast-test-bot*.jsonl")):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    method, status, pop, cache, retry_after, action = json.loads(line)
                except (ValueError, TypeError):
                    continue
                totals[path.stem, method, status] += 1
                details[status, pop, cache, retry_after, action] += 1

    print("## Amazon.sa network diagnostics")
    print()
    if network:
        for label, value in network.items():
            print(f"- **{label}** {value}")
    else:
        print("Runner network measurement was unavailable.")
    print()
    print("Address fingerprints describe the runner's connection to ipify. "
          "Amazon's route can differ. Fingerprints use the same format across runs unless the key changes.")
    print()
    if not totals:
        print("No search-page HTTP responses were captured.")
        return

    total = sum(totals.values())
    count_503 = sum(count for (_, _, status), count in totals.items() if status == 503)
    print(f"Search-page HTTP responses recorded: **{total:,}**. HTTP 503: **{count_503:,} ({count_503 / total:.1%})**.")
    print()
    print("| Scanner | Method | HTTP status | Count |")
    print("| --- | --- | ---: | ---: |")
    for (bot, method, status), count in sorted(totals.items()):
        print(f"| {bot} | {method} | {status} | {count:,} |")
    print()
    print("| HTTP status | CloudFront PoP | X-Cache | Retry-After | WAF action | Count |")
    print("| ---: | --- | --- | --- | --- | ---: |")
    for (status, pop, cache, retry_after, action), count in sorted(details.items()):
        print(f"| {status} | {pop} | {cache} | {retry_after} | {action} | {count:,} |")


if __name__ == "__main__":
    {"collect": collect, "summary": summarize}[sys.argv[1]]()
