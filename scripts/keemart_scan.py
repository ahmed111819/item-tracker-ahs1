import os
names_probe = os.environ.get("KEEMART_NAMES_PROBE") == "true"
import pathlib
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from decimal import Decimal

ui_started = time.monotonic()
node_parents = {}
app = "com.sankuai.sailor.afooddelivery"
permission_packages = {"com.android.permissioncontroller", "com.google.android.permissioncontroller"}
temp_xml = "/sdcard/keeta-smoke-ui.xml"
category_swipe_probe = os.environ["KEETA_SWIPE_PROBE"] == "true"
flower_check = category_swipe_probe or os.environ['KEETA_FLOWER_CHECK'] == 'true'
mode = 'catalog-alerts' if flower_check else os.environ["KEETA_CHECK_MODE"]
speed_check = os.environ["KEETA_SPEED_CHECK"] == "true"
tab_theme_check = os.environ["KEETA_TAB_THEME_CHECK"] == "true"
navigation_check = tab_theme_check or os.environ["KEETA_NAVIGATION_CHECK"] == "true"
full_scan = speed_check or navigation_check or os.environ["KEETA_FULL_SCAN"] == "true"
sequential_ribbon_check = os.environ["KEETA_SEQUENTIAL_RIBBON_CHECK"] == "true"
ribbon_mobile_check = os.environ.get("KEETA_RIBBON_MOBILE_CHECK") == "true"
ribbon_inventory_check = os.environ.get("KEETA_RIBBON_INVENTORY_CHECK") == "true"
ten_category_pilot = os.environ.get("KEETA_TEN_CATEGORY_PILOT") == "true"
reader_benchmark = os.environ.get("KEETA_READER_BENCHMARK") == "true"
queue_benchmark = os.environ.get("KEETA_QUEUE_BENCHMARK") == "true"
full_queue_scan = os.environ.get("KEETA_FULL_QUEUE_SCAN") == "true"
alert_probe = os.environ.get("KEEMART_ALERT_PROBE") == "true"
ribbon_part = int(os.environ.get("KEETA_RIBBON_PART", "0"))
ribbon_part_count = int(os.environ.get("KEETA_RIBBON_PART_COUNT", "2"))
speed_validation = os.environ.get("KEEMART_SPEED_VALIDATION") == "true"
paired_validation = os.environ.get("KEEMART_PAIRED_VALIDATION") == "true"
detail_pilot = os.environ.get("KEEMART_DETAIL_PILOT") == "true"
product_link_probe = os.environ.get("KEEMART_LINK_PROBE") == "true"
sku_alert_scan = os.environ.get("KEEMART_SKU_ALERTS") == "true"
skin_pilot = os.environ.get("KEEMART_SKIN_SPLIT") == "true"
direct_scan = skin_pilot and os.environ.get("KEEMART_QUEUE_MODE") == "direct"
coverage_only = skin_pilot and (direct_scan or ribbon_part < 8)
recovery_groups = json.loads(os.environ.get("KEEMART_RECOVERY_GROUPS", "[]"))
fast_grid = speed_validation and ribbon_part % 2 == 1
use_fast_controls = speed_validation and not paired_validation
use_profiled_capture = paired_validation or sku_alert_scan
resume_offset = int(os.environ.get("KEETA_RIBBON_RESUME_OFFSET", "0"))
minimum_discount = int(os.environ["KEEMART_MIN_DISCOUNT"])
high_discount_number = rf"[{minimum_discount // 10}-9]\d"
optimize_grid = ten_category_pilot or reader_benchmark or queue_benchmark or full_queue_scan
onboarding_steps = os.environ["KEETA_ONBOARDING_STEPS"] == "true"
if onboarding_steps:
    mode = "locale-probe"
elif speed_check or navigation_check or sequential_ribbon_check:
    mode = "catalog-alerts"
full_alerts = os.environ["KEETA_FULL_ALERTS"] == "true"
legal = re.compile(r"by continuing|i agree|i accept|بالمتابعة|أوافق|أقرّ", re.I)
setup = re.compile(r"welcome|language|country|region|english|العربية|اللغة|البلد|الدولة|المنطقة|أهل", re.I)

onboarding_frames = []
onboarding_seen = set()

def capture_onboarding(stage, labels=()):
    if not onboarding_steps or stage in onboarding_seen:
        return
    try:
        png = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
        if not png.startswith(b"\x89PNG\r\n\x1a\n"):
            return
        directory = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-issues"
        directory.mkdir(mode=0o700, exist_ok=True)
        filename = f"onboarding-{len(onboarding_frames) + 1:02d}-{stage}.png"
        (directory / filename).write_bytes(png)
        onboarding_seen.add(stage)
        onboarding_frames.append({"stage": stage, "file": filename.removesuffix(".png") + ".encrypted.json",
                                  "labels": list(labels)[:20]})
        print(f"- Onboarding image {len(onboarding_frames):02d}: {stage}", flush=True)
    except (OSError, subprocess.SubprocessError):
        print(f"- Could not save the onboarding image for {stage}.", flush=True)

def dismiss_keeta_notification_dialog(nodes):
    controls = [node for node in nodes if node.get("package") in permission_packages]
    labels = " ".join(node.get("text", "") for node in controls)
    if not re.search(r"keeta|كيتا", labels, re.I) or not re.search(
        r"send you notifications|إرسال الإشعارات|إرسال إشعارات", labels, re.I
    ):
        return False
    for node in controls:
        if not re.fullmatch(r"allow|سماح|السماح", node.get("text", "").strip(), re.I):
            continue
        bounds = [int(value) for value in re.findall(r"\d+", node.get("bounds", ""))]
        if len(bounds) == 4 and bounds[0] < bounds[2] and bounds[1] < bounds[3]:
            capture_onboarding("notification-permission")
            result = subprocess.run(
                ["adb", "shell", "input", "tap", str((bounds[0] + bounds[2]) // 2),
                 str((bounds[1] + bounds[3]) // 2)], timeout=5, capture_output=True,
            )
            if result.returncode == 0:
                print("- Dismissed the Keeta notification permission prompt.", flush=True)
                return True
    return False

def snapshot(compressed_only=False, dump_timeout=16, dismiss_notifications=True):
    modes = [["--compressed"]] if compressed_only else [[], ["--compressed"]]
    for extra in modes:
        try:
            result = subprocess.run(
                ["adb", "shell", "uiautomator", "dump", *extra, temp_xml],
                capture_output=True, timeout=dump_timeout, check=True,
            )
            if b"dumped to" not in result.stdout:
                continue
            xml = subprocess.check_output(["adb", "exec-out", "cat", temp_xml], timeout=8)
            root = ET.fromstring(xml)
            node_parents.clear()
            node_parents.update({child: parent for parent in root.iter() for child in parent})
            nodes = list(root.iter("node"))
            if dismiss_notifications and dismiss_keeta_notification_dialog(nodes):
                time.sleep(0.6)
                return snapshot(compressed_only, dump_timeout, dismiss_notifications=False)
            return nodes
        except (ET.ParseError, subprocess.SubprocessError):
            time.sleep(1)
    return []

def caption(node):
    return " ".join((node.get("text") or node.get("content-desc") or "").split())

def pull_to_refresh(nodes):
    rectangles = [[int(number) for number in re.findall(r"\d+", node.get("bounds", ""))]
                  for node in nodes if node.get("package") == app]
    rectangles = [shape for shape in rectangles if len(shape) == 4 and
                  shape[0] < shape[2] and shape[1] < shape[3]]
    if not rectangles:
        return False
    left, top, right, bottom = max(rectangles, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    center = (left + right) // 2
    height = bottom - top
    subprocess.run(["adb", "shell", "input", "swipe", str(center), str(top + height * 28 // 100),
                    str(center), str(top + height * 78 // 100), "600"], timeout=8, check=True)
    return True

def tap(nodes, pattern, used, action, *, prefer_last=False, pause=5):
    if action in used:
        return False
    candidates = reversed(nodes) if prefer_last else iter(nodes)
    for node in candidates:
        if not re.fullmatch(pattern, caption(node), re.I):
            continue
        bounds = [int(number) for number in re.findall(r"\d+", node.get("bounds", ""))]
        if len(bounds) == 4 and bounds[0] < bounds[2] and bounds[1] < bounds[3]:
            x1, y1, x2, y2 = bounds
            stage = {
                "approved Keeta privacy acknowledgement": "welcome",
                "virtual location permission": "location-permission",
                "Saudi Arabia": "country-before-selection",
                "approved Saudi Arabia delivery region": "confirm-saudi-arabia",
                "Saudi Arabia confirmation retry": "confirm-saudi-arabia-again",
                "zoom delivery map": "map-before-zoom",
                "confirm delivery map location": "map-confirm-location",
                "confirm address popup": "address-popup",
                "confirm address popup after current location": "address-confirm-retry",
                "Keeta account tab": "home-before-account",
                "Keeta Language": "account-language-setting",
                "Keeta Arabic": "choose-arabic",
                "Yes to changing Keeta language": "confirm-language-change",
            }.get(action)
            if onboarding_steps and stage:
                capture_onboarding(stage, (caption(node),))
            subprocess.run(["adb", "shell", "input", "tap", str((x1 + x2) // 2),
                            str((y1 + y2) // 2)], timeout=8, check=True)
            used.add(action)
            print(f"- Selected {action}")
            time.sleep(pause)
            return True
    return False

def recover_keeta_dialog(current, used, stage, url=None):
    dialog = [node for node in current if node.get("package") in {"android", app}]
    labels = " ".join(map(caption, dialog))
    action = f"recover Keeta during {stage}"
    if action in used or not re.search(r"keeta.{0,20}(?:isn.t responding|is not responding|لا يستجيب)|"
                                       r"كيتا.{0,20}لا يستجيب", labels, re.I):
        return False
    used.add(action)
    try:
        subprocess.run(["adb", "shell", "am", "force-stop", app], timeout=12, check=True)
        if url:
            command = ["adb", "shell", "am", "start", "-a", "android.intent.action.VIEW",
                       "-c", "android.intent.category.BROWSABLE", "-d", url]
        else:
            command = ["adb", "shell", "monkey", "-p", app, "-c",
                       "android.intent.category.LAUNCHER", "1"]
        subprocess.run(command, capture_output=True, timeout=20, check=True)
        time.sleep(6)
        print(f"- Reopened Keeta after Android reported it was not responding during {stage}.", flush=True)
        return True
    except subprocess.SubprocessError:
        print(f"- Android could not reopen Keeta during {stage}.", flush=True)
        return False

def address_selector_is_visible(nodes):
    labels = " ".join(map(caption, nodes))
    return "homepage address selector popup" in labels.lower() or bool(
        re.search(r"confirm address|تأكيد العنوان", labels, re.I) and
        re.search(r"use current location|delivery address|new address|استخدم الموقع الحالي|عنوان التوصيل", labels, re.I)
    )

def complete_keeta_address(nodes, used):
    nodes = [node for node in nodes if node.get("package") == app]
    labels = " ".join(map(caption, nodes))
    in_selector = address_selector_is_visible(nodes)
    in_map = bool(re.search(r"google map|خرائط جوجل|map marker|علامة الخريطة", labels, re.I))
    if in_selector:
        confirm = r"confirm address|تأكيد العنوان"
        if tap(nodes, confirm, used, "confirm address popup", pause=5):
            return True
        if tap(nodes, r"use (?:my )?current location|استخدم الموقع الحالي|استخدم موقعي الحالي|استخدم موقعي",
               used, "resolve Riyadh from current location", pause=5):
            return True
        if "resolve Riyadh from current location" in used:
            return tap(nodes, confirm, used, "confirm address popup after current location", pause=5)
        return False
    if in_map:
        capture_onboarding("delivery-map", visible_labels_for_capture(nodes))
        if tap(nodes, r"zoom in|zoom|تكبير(?: الخريطة)?", used, "zoom delivery map", pause=2):
            return True
        return tap(nodes, r"confirm(?: delivery)? location|use this location|deliver here|"
                          r"تأكيد الموقع|استخدم هذا الموقع|التوصيل هنا",
                   used, "confirm delivery map location", pause=6)
    return False

def visible_labels_for_capture(nodes):
    return list(dict.fromkeys(value for node in nodes if (value := caption(node))))

def set_keeta_arabic(initial_nodes=None):
    print("\n### Keeta in-app language", flush=True)
    language_actions = set()
    language_control = r"(?:app |change )?language(?:\s*[:(]?\s*english[)]?)?|اللغة|لغة التطبيق|تغيير اللغة"
    ui_arabic = r"الصفحة الرئيسية|الرئيسية|الطلبات|الحساب|حسابي|مركز المساعدة|الإعدادات|لغة التطبيق"
    app_only = ([node for node in initial_nodes if node.get("package") == app] if initial_nodes is not None
                else [node for node in snapshot() if node.get("package") == app])
    labels = [caption(node) for node in app_only]
    if sum(bool(re.fullmatch(ui_arabic, label)) for label in dict.fromkeys(labels)) >= 2:
        capture_onboarding("arabic-interface-verified", labels)
        print("- Confirmed Arabic Keeta interface: " + " | ".join(label for label in labels if label)[:500], flush=True)
        return True

    opened = tap(app_only, r"account|my account|الحساب|حسابي",
                 language_actions, "Keeta account tab", pause=4)
    if not opened and re.search(r"homepage address bar|homepage header searchbar|search for stores or items",
                                " ".join(labels), re.I):
        display = subprocess.check_output(["adb", "shell", "wm", "size"], text=True, timeout=8)
        sizes = re.findall(r"(\d+)x(\d+)", display)
        if sizes:
            width, height = map(int, sizes[-1])
            # Account is bottom-right in the verified English home layout.
            subprocess.run(["adb", "shell", "input", "tap", str(width * 265 // 320),
                            str(height * 566 // 640)], timeout=8, check=True)
            time.sleep(4)
            opened = True
            print("- Opened Account using the English home navigation position.", flush=True)
    if not opened:
        capture_onboarding("account-entry-blocked", labels)
        print("- Keeta Account was not available on this screen: "
              + " | ".join(label for label in labels if label)[:600], flush=True)
        return False

    app_only = [node for node in snapshot() if node.get("package") == app]
    address_controls = set()
    for attempt in range(5):
        if not address_selector_is_visible(app_only):
            break
        capture_onboarding("address-over-account", visible_labels_for_capture(app_only))
        print("- Address selection reopened while entering Account; confirming it before trying Account again.", flush=True)
        if not complete_keeta_address(app_only, address_controls):
            break
        for _ in range(3):
            app_only = [node for node in snapshot(compressed_only=True, dump_timeout=6)
                        if node.get("package") == app]
            if visible_labels_for_capture(app_only):
                break
            time.sleep(1)
        if address_selector_is_visible(app_only):
            continue
        if any(re.fullmatch(language_control, caption(node), re.I) for node in app_only):
            break
        tap(app_only, r"account|my account|الحساب|حسابي", set(), "Keeta account tab after address confirmation", pause=3)
        app_only = [node for node in snapshot() if node.get("package") == app]
    capture_onboarding("account-screen", visible_labels_for_capture(app_only))
    account_text = " | ".join(dict.fromkeys(caption(node) for node in app_only if caption(node)))
    print("- Keeta Account screen: " + account_text[:600], flush=True)
    if not any(re.fullmatch(language_control, caption(node), re.I) for node in app_only):
        settings = [node for node in app_only
                    if re.fullmatch(r"settings|app settings|الإعدادات|اعدادات", caption(node), re.I)
                    or re.search(r"(?:^|[:/_])(?:settings?|preferences)(?:$|_icon$)",
                                 node.get("resource-id", ""), re.I)]
        if settings and tap(settings[:1], re.escape(caption(settings[0])),
                            language_actions, "Keeta settings", pause=3):
            app_only = [node for node in snapshot() if node.get("package") == app]
    if not tap(app_only, language_control, language_actions, "Keeta Language", pause=3):
        print("- Keeta Language control was not visible.", flush=True)
        return False
    arabic_option = r"arabic|العربية|العربيّة|arabic\s*العربية|العربية\s*arabic"
    for attempt in range(4):
        language_nodes = [node for node in snapshot(compressed_only=attempt < 3, dump_timeout=6)
                          if node.get("package") == app]
        if any(re.fullmatch(arabic_option, caption(node), re.I) for node in language_nodes):
            break
        time.sleep(1)
    capture_onboarding("language-options", visible_labels_for_capture(language_nodes))
    languages = " | ".join(dict.fromkeys(caption(node) for node in language_nodes if caption(node)))
    print("- Keeta Language screen: " + languages[:450], flush=True)
    if not tap(language_nodes, arabic_option, language_actions, "Keeta Arabic", pause=3):
        return False

    relaunched = False
    for attempt in range(7):
        current = [node for node in snapshot() if node.get("package") == app]
        visible = list(dict.fromkeys(caption(node) for node in current if caption(node)))
        if tap(current, r"yes|نعم", language_actions, "Yes to changing Keeta language", pause=5):
            continue
        if sum(bool(re.fullmatch(ui_arabic, label)) for label in visible) >= 2:
            capture_onboarding("arabic-interface-verified", visible)
            print("- Confirmed Arabic Keeta interface: " + " | ".join(visible)[:600], flush=True)
            return True
        if attempt >= 2 and not visible and not relaunched and "Yes to changing Keeta language" in language_actions:
            relaunched = True
            # The language confirmation can close Keeta before Android restarts it.
            try:
                subprocess.run(["adb", "shell", "monkey", "-p", app, "-c",
                                "android.intent.category.LAUNCHER", "1"], capture_output=True,
                               timeout=15, check=True)
                print("- Reopened Keeta after confirming the language.", flush=True)
            except subprocess.SubprocessError:
                print("- Android could not reopen Keeta after the language change.", flush=True)
        time.sleep(3)
    print("- Keeta language selected, but the Arabic interface was not confirmed: "
          + " | ".join(visible)[:600], flush=True)
    return False

actions = set()
capture_onboarding("app-first-screen")
probe_arabic = False
nodes = []
refresh_rounds = 0
empty_rounds = 0
for page in range(24 if mode in {"locale-probe", "catalog-alerts"} else 17):
    all_nodes = snapshot()
    if recover_keeta_dialog(all_nodes, actions, "setup"):
        continue
    if not all_nodes:
        empty_rounds += 1
        if empty_rounds <= (7 if mode == "locale-probe" else 4):
            time.sleep(3)
            continue
        print("- Android accessibility remained unavailable after four retries.", flush=True)
        break
    nodes = [node for node in all_nodes if node.get("package") == app or
             node.get("package") in permission_packages]
    labels = list(dict.fromkeys(label for node in nodes if (label := caption(node))))
    print(f"- Screen {page + 1}: " + " | ".join(label[:200] for label in labels[:22]), flush=True)
    if not labels and mode == "catalog-benchmark" and "confirm test location" in actions:
        break
    if (not labels and empty_rounds == 4 and mode in {"catalog-alerts", "locale-probe"}
            and "approved Saudi Arabia delivery region" in actions
            and "reopened Keeta after country setup" not in actions):
        actions.add("reopened Keeta after country setup")
        try:
            subprocess.run(["adb", "shell", "am", "force-stop", app], timeout=10, check=True)
            subprocess.run(["adb", "shell", "monkey", "-p", app, "-c",
                            "android.intent.category.LAUNCHER", "1"],
                           capture_output=True, timeout=20, check=True)
            print("- Reopened Keeta after the country setup screen became blank.", flush=True)
            empty_rounds = 0
            time.sleep(5)
            continue
        except subprocess.SubprocessError:
            print("- Android could not reopen Keeta after the country setup.", flush=True)
    if not labels and empty_rounds < (7 if mode in {"locale-probe", "catalog-alerts"} else 3):
        empty_rounds += 1
        time.sleep(5)
        continue
    if labels:
        empty_rounds = 0
    screen = " ".join(labels)

    delivery_country = re.search(r"delivery country/region|دولة/منطقة التوصيل|بلد التوصيل", screen, re.I)
    if delivery_country:
        if re.search(r"you will be redirected|by proceeding|ستتم إعادة توجيهك", screen, re.I):
            confirm_nodes = [node for node in nodes if re.fullmatch(r"confirm|تأكيد", caption(node), re.I)]
            print(f"- Region confirmation controls: {len(confirm_nodes)}", flush=True)
            if tap(nodes, r"confirm|تأكيد", actions, "approved Saudi Arabia delivery region",
                   prefer_last=True, pause=15):
                continue
        if "approved Saudi Arabia delivery region" in actions:
            if tap(nodes, r"(?:kingdom of )?saudi arabia|المملكة العربية السعودية|السعودية",
                   actions, "Saudi Arabia after first confirmation"):
                continue
            if tap(nodes, r"confirm|تأكيد", actions, "Saudi Arabia confirmation retry",
                   prefer_last=True, pause=15):
                continue
    if legal.search(screen):
        known_privacy_screen = re.search(r"welcome to keeta|(?:مرحب[ًا]*|أهل[اً]*) بك في (?:كيتا|Keeta)", screen, re.I)
        if known_privacy_screen and re.search(r"privacy policy|سياسة الخصوصية|سياسة خصوصية", screen, re.I):
            if tap(nodes, r"continue|استمرار|متابعة", actions, "approved Keeta privacy acknowledgement"):
                continue
        print("- Stopped at a different legal or consent prompt.")
        break
    if "Keemart" in actions:
        if tap(nodes, r"vegetables|الخضار", actions, "vegetables category"):
            continue
        prices = [label for label in labels if re.search(r"(?:SAR|ر\.?س\.?|ريال|⃁)\s*\d|\d\s*(?:SAR|ر\.?س\.?|ريال|⃁)|^\d+\.\d{2}$", label, re.I)]
        if prices and ("vegetables category" in actions or re.search(r"fresh|products|add to cart|طازج|المنتجات|أضف إلى السلة", screen, re.I)):
            (pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-prices-shown").touch()
            print("- Keemart visible prices: " + " | ".join(prices[:10]))
            break
    if address_selector_is_visible(nodes) or re.search(r"google map|خرائط جوجل|map marker", screen, re.I):
        if complete_keeta_address(nodes, actions):
            continue
        if onboarding_steps:
            capture_onboarding("address-control-blocked", labels)
    if mode in {"locale-probe", "catalog-alerts"} and (
        any(re.fullmatch(r"account|my account|الحساب|حسابي", label, re.I) for label in labels)
        or re.search(r"homepage address bar|homepage header searchbar|search for stores or items", screen, re.I)
    ):
        capture_onboarding("home-after-address", labels)
        probe_arabic = set_keeta_arabic(nodes)
        if probe_arabic or not onboarding_steps:
            break
        if "retried onboarding account language" in actions:
            break
        actions.add("retried onboarding account language")
        time.sleep(3)
        continue
    if tap(nodes, r"keemart|كيمارت|كي مارت", actions, "Keemart"):
        continue
    home_screen = re.search(r"homepage address bar|homepage header searchbar|search for stores or items", screen, re.I)
    if home_screen and mode in {"catalog-benchmark", "catalog-alerts"} and "confirm test location" in actions:
        break
    if home_screen and any(re.fullmatch(r"refresh|تحديث|إعادة المحاولة", caption(node), re.I) for node in nodes):
        selected_olaya = bool(re.search(r"العليا|al[ -]?olaya|riyadh|الرياض", screen, re.I))
        print(f"- Al Olaya / Riyadh address visible: {selected_olaya}", flush=True)
        if refresh_rounds == 3:
            print("- Home still offers Refresh after three refresh-and-swipe rounds.", flush=True)
            break
        refresh_rounds += 1
        if not tap(nodes, r"refresh|تحديث|إعادة المحاولة", actions, f"Refresh {refresh_rounds}", pause=6):
            break
        after_refresh = snapshot()
        if not after_refresh:
            print("- Screen could not be read after pressing Refresh.", flush=True)
            break
        home_labels = " ".join(caption(node) for node in after_refresh if node.get("package") == app)
        if re.search(r"homepage address bar|homepage header searchbar|search for stores or items", home_labels, re.I):
            if pull_to_refresh(after_refresh):
                print(f"- Pull-to-refresh gesture {refresh_rounds} completed.", flush=True)
                time.sleep(6)
        continue
    location_permission = [node for node in nodes if node.get("package") in permission_packages]
    if location_permission and re.search(r"send you notifications|إرسال الإشعارات|إرسال إشعارات", screen, re.I):
        if tap(location_permission, r"allow|سماح|السماح", actions, "virtual Android notifications"):
            continue
    if location_permission and re.search(r"location|الموقع", screen, re.I):
        if tap(location_permission, r"while using the app|أثناء استخدام التطبيق", actions, "virtual location permission"):
            subprocess.run(["adb", "emu", "geo", "fix", "46.6753758", "24.7118668"], timeout=8, check=True)
            installed_permissions = subprocess.check_output(["adb", "shell", "dumpsys", "package", app],
                                                           text=True, timeout=10)
            granted = re.findall(r"android\.permission\.ACCESS_(FINE|COARSE)_LOCATION: granted=(true|false)",
                                 installed_permissions)
            print("- Keeta Android location permissions: " + ", ".join(f"{kind}={value}" for kind, value in granted))
            time.sleep(2)
            continue
    if mode in {"locale-probe", "catalog-alerts"} and complete_keeta_address(nodes, actions):
        continue
    if tap(nodes, r"use (?:my |current )?location|use my current location|current location|locate me|استخدم موقعي|استخدم الموقع الحالي", actions, "test landmark location"):
        continue
    if tap(nodes, r"confirm(?: delivery)? location|use this location|deliver here|تأكيد الموقع|استخدم هذا الموقع|التوصيل هنا", actions, "confirm test location"):
        continue
    if re.search(r"deliver|location|address|التوصيل|العنوان|الموقع", screen, re.I):
        if tap(nodes, r"enable location|turn on location|set delivery location|set your location|تمكين الموقع|فعّل الموقع|حدد موقعك", actions, "delivery location controls"):
            continue
    if setup.search(screen) and tap(nodes, r"(?:kingdom of )?saudi arabia|المملكة العربية السعودية|السعودية", actions, "Saudi Arabia"):
        continue
    if setup.search(screen) and tap(nodes, r"continue|استمرار|متابعة", actions, "Continue"):
        continue
    if "confirm test location" in actions and "Keemart" not in actions:
        if tap(nodes, r"close|skip|not now|إغلاق|تخطي|ليس الآن", actions, "optional startup popup"):
            continue
    if re.search(r"log.?in|sign.?in|phone number|verify|تسجيل الدخول|رقم الجوال|رمز التحقق", screen, re.I):
        print("- Stopped at the sign-in or verification screen.")
    else:
        print("- No supported next control was visible.")
    break
print(f"- Timing: initial Keeta setup ended after {time.monotonic() - ui_started:.1f}s", flush=True)
issue_paths = {}

def record_issue(kind, category=None, capture=None):
    identity = (kind, category)
    if identity in issue_paths:
        return issue_paths[identity]
    slug = re.sub(r"[^A-Za-z0-9]+", "-", category or "catalog").strip("-").lower()
    filename = f"{len(issue_paths) + 1:03d}-{kind}-{slug}.png"
    try:
        if capture is None:
            capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=4)
        if not capture.startswith(b"\x89PNG\r\n\x1a\n"):
            return None
        directory = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-issues"
        directory.mkdir(mode=0o700, exist_ok=True)
        (directory / filename).write_bytes(capture)
        issue_paths[identity] = filename
        print(f"- Captured {kind} screen for {category or 'catalog'}: {filename}", flush=True)
        return filename
    except (OSError, subprocess.SubprocessError):
        print(f"- Could not capture {kind} screen for {category or 'catalog'}.", flush=True)
        return None

def try_android_input(*args):
    try:
        subprocess.run(["adb", "shell", "input", *args], timeout=8, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except subprocess.SubprocessError:
        print("- Android UI input stalled: " + args[0], flush=True)
        return False

def settle_address_after_language():
    used = set()
    for attempt in range(7):
        time.sleep(2)
        nodes = [node for node in snapshot(compressed_only=True, dump_timeout=7)
                 if node.get("package") == app]
        labels = visible_labels_for_capture(nodes)
        if address_selector_is_visible(nodes):
            capture_onboarding("address-popup-after-arabic", labels)
            if complete_keeta_address(nodes, used):
                capture_onboarding("after-pressing-confirm-address")
            continue
        if any(re.fullmatch(r"account|الحساب|homepage address bar|homepage header searchbar", label, re.I)
               for label in labels):
            capture_onboarding("arabic-home-ready", labels)
            return True
    capture_onboarding("address-after-arabic-still-blocked")
    return False

def save_onboarding_report(arabic_ui, address_ready, arabic_catalog=None):
    report = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-onboarding-steps.json"
    report.write_text(json.dumps({
        "arabic_verified": arabic_ui, "address_ready_after_language": address_ready,
        "arabic_catalog_verified": arabic_catalog, "steps": onboarding_frames,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

check_onboarding_catalog = False
address_ready_after_language = False
if mode == "locale-probe":
    if not probe_arabic and not any(re.fullmatch(r"account|my account|الحساب|حسابي", caption(node), re.I)
                                    for node in nodes):
        for attempt in range(3):
            time.sleep(4)
            current = [node for node in snapshot() if node.get("package") == app]
            if any(re.fullmatch(r"account|my account|الحساب|حسابي", caption(node), re.I)
                   for node in current):
                probe_arabic = set_keeta_arabic(current)
                break
    if onboarding_steps:
        final_nodes = [node for node in snapshot() if node.get("package") == app]
        capture_onboarding("arabic-final" if probe_arabic else "blocked-final", visible_labels_for_capture(final_nodes))
        if probe_arabic:
            address_ready_after_language = settle_address_after_language()
        save_onboarding_report(probe_arabic, address_ready_after_language)
        check_onboarding_catalog = probe_arabic
    print(f"- Verified Arabic interface in dedicated Keeta language probe: {probe_arabic}", flush=True)
    if not check_onboarding_catalog:
        raise SystemExit(0)

arabic_selected = probe_arabic
def launch_arabic_home():
    subprocess.run(["adb","shell","am","force-stop",app],timeout=8,check=True)
    subprocess.run(["adb","shell","cmd","locale","set-app-locales",app,"--user","0","--locales","ar-SA"],
                   timeout=8,check=False,capture_output=True)
    subprocess.run(["adb","shell","monkey","-p",app,"-c","android.intent.category.LAUNCHER","1"],
                   timeout=15,check=True,capture_output=True)
    time.sleep(4)

def prefer_arabic_home():
    for attempt in range(1,4):
        print(f"- Keeta Arabic home attempt {attempt}/3",flush=True)
        try:
            if attempt > 1:
                launch_arabic_home()
            used = set()
            for step in range(4):
                current = snapshot(compressed_only=step<2,dump_timeout=6)
                if recover_keeta_dialog(current,used,"language settings"):
                    continue
                nodes = [node for node in current if node.get("package")==app]
                greeting = " ".join(caption(n) for n in nodes)
                if re.search(r"welcome to keeta|(?:مرحب[ًا]*|أهل[اً]*) بك في (?:كيتا|Keeta)",greeting,re.I) and re.search(r"privacy policy|سياسة الخصوصية|سياسة خصوصية",greeting,re.I):
                    if tap(nodes,r"continue|استمرار|متابعة",used,"approved Keeta privacy acknowledgement"):
                        continue
                if complete_keeta_address(nodes,used):
                    continue
                if any(re.search(r"homepage address bar|homepage header searchbar|search for stores or items|^(?:my account|account|حسابي|الحساب|الرئيسية|الطلبات)$",caption(n),re.I) for n in nodes):
                    if set_keeta_arabic(nodes):
                        return True
                    break
                time.sleep(1.5)
        except (subprocess.SubprocessError,OSError):
            print("- Arabic app launch interrupted.",flush=True)
    return False

if direct_scan and not arabic_selected:
    arabic_selected = prefer_arabic_home()
    print("- Verified Arabic home:",arabic_selected,flush=True)
elif mode == "catalog-alerts" and not arabic_selected:
    for attempt in range(4):
        language_snapshot = snapshot()
        if recover_keeta_dialog(language_snapshot, actions, "language settings"):
            language_snapshot = snapshot()
        current = [node for node in language_snapshot if node.get("package") == app]
        if complete_keeta_address(current, actions):
            continue
        labels = " ".join(map(caption, current))
        if re.search(r"homepage address bar|homepage header searchbar|search for stores or items", labels, re.I) or any(
            re.fullmatch(r"account|my account|الحساب|حسابي", caption(node), re.I) for node in current
        ):
            arabic_selected = set_keeta_arabic(current)
            if arabic_selected:
                break
        if attempt < 3:
            time.sleep(3)
    print(f"- Keeta Arabic interface verified before catalog entry: {arabic_selected}", flush=True)

if full_scan and arabic_selected:
    address_ready_after_language = settle_address_after_language()

shared_started = time.monotonic()
print("\n### Keeta share link", flush=True)
print(f"- Riyadh address confirmed before opening: {'confirm test location' in actions}")
link = "https://url.mykeeta.com/M9M8Gs0z"
opened = subprocess.run(
    ["adb", "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
     "-c", "android.intent.category.BROWSABLE", "-d", link],
    capture_output=True, text=True, timeout=35,
)
print(f"- Android URL launch exit code: {opened.returncode}", flush=True)
for line in opened.stdout.splitlines():
    if line.startswith(("Status:", "Activity:")):
        print(f"- {line}")
time.sleep(4 if mode in {"catalog-benchmark", "catalog-alerts"} else 10)
def dismiss_chrome_notifications(current):
    chrome = [node for node in current if node.get("package") == "com.android.chrome"]
    labels = " ".join(map(caption, chrome))
    if not re.search(r"chrome notifications make things easier|notifications.{0,30}chrome|إشعارات.{0,25}كروم",
                     labels, re.I):
        return False
    return tap(chrome, r"no thanks|not now|لا شكر[ًاا]*|ليس الآن", set(),
               "Chrome No thanks for notifications", pause=3)

link_nodes = snapshot()
if dismiss_chrome_notifications(link_nodes):
    link_nodes = snapshot()
web_controls = [node for node in link_nodes if node.get("package") in
                {"com.android.chrome", "com.android.browser", "com.android.intentresolver"}]
if tap(web_controls, r"use without an account|continue without signing in|"
       r"استخدام بدون حساب|المتابعة بدون تسجيل الدخول",
       actions, "Chrome without signing in", pause=8):
    link_nodes = snapshot()
    web_controls = [node for node in link_nodes if node.get("package") == "com.android.chrome"]
if dismiss_chrome_notifications(link_nodes):
    link_nodes = snapshot()
    web_controls = [node for node in link_nodes if node.get("package") == "com.android.chrome"]
if web_controls:
    tap(web_controls, r"open (?:the )?(?:keeta )?app|app installed|already installed|"
        r"open in keeta|open keeta|افتح التطبيق|التطبيق مثبت|فتح في كيتا",
        actions, "share page open-app button", pause=12)
    link_nodes = snapshot()
def product_is_visible(current):
    return any(node.get("package") == app and
               re.search(r"candy plum cherry tomato|طماطم الكرز", caption(node), re.I)
               for node in current)

def address_button_tile(png):
    import io
    from PIL import Image

    with Image.open(io.BytesIO(png)) as original:
        screen = original.convert("RGB")
        width, height = screen.size
        band = screen.crop((width * 24 // 100, height * 531 // 640,
                            width * 76 // 100, height * 570 // 640))
        yellow = sum(1 for x in range(band.width)
                     if (pixel := band.getpixel((x, band.height // 2)))[0] > 210
                     and pixel[1] > 150 and pixel[2] < 120)
        if yellow < band.width * 0.6:
            return None
        tile = band.convert("L").resize((band.width * 4, band.height * 4), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        tile.save(buf, format="PNG")
        return buf.getvalue(), width // 2, height * 550 // 640

def confirm_address_prompt(current, used, *, capture=None, visually_check=False):
    app_nodes = [node for node in current if node.get("package") == app]
    if address_selector_is_visible(app_nodes):
        record_issue("confirm-address-visible", capture=capture)
        return True, complete_keeta_address(app_nodes, used)
    if capture is None and not visually_check:
        return False, False
    try:
        if capture is None:
            capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
        tile = address_button_tile(capture)
        if tile is None:
            return False, False
        bitmap, tap_x, tap_y = tile
        result = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "7", "-l", "ara+eng"],
                                input=bitmap, capture_output=True, timeout=5, check=True,
                                env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        label = " ".join(result.stdout.decode(errors="replace").split())
        if not re.search(r"\bconfirm address\b|ت[أا]كيد العنوان", label, re.I):
            return False, False
        record_issue("confirm-address-visible", capture=capture)
        if "visual confirm address" not in used and try_android_input("tap", str(tap_x), str(tap_y)):
            used.add("visual confirm address")
            print("- Pressed the visible Confirm address button.", flush=True)
            time.sleep(3)
            return True, True
        return True, False
    except (ImportError, OSError, subprocess.SubprocessError):
        return False, False

def wait_for_shared_item(current, *, allow_storefront=False):
    address_attempts = set()
    for attempt in range(9):
        if recover_keeta_dialog(current, actions, "share link", link):
            current = snapshot()
        address_visible, tapped_address = confirm_address_prompt(current, address_attempts, visually_check=product_is_visible(current))
        if address_visible:
            if not tapped_address:
                time.sleep(2)
            current = snapshot()
            continue
        if product_is_visible(current) or (allow_storefront and storefront_is_visible(current)):
            return current
        app_nodes = [node for node in current if node.get("package") == app]
        app_text = " ".join(map(caption, app_nodes))
        permission_nodes = [node for node in current if node.get("package") in permission_packages]
        if any(re.search(r"send you notifications|إرسال الإشعارات", caption(node), re.I)
               for node in permission_nodes):
            tap(permission_nodes, r"allow|سماح|السماح", actions,
                "share link notification prompt", pause=3)
        elif permission_nodes and tap(
            permission_nodes, r"while using the app|أثناء استخدام التطبيق",
            actions, "share link location permission", pause=4
        ):
            subprocess.run(["adb", "emu", "geo", "fix", "46.6753758", "24.7118668"],
                           timeout=8, check=True)
        elif re.search(r"welcome to keeta|مرحب(?:ا|ًا).*كيتا", app_text, re.I) and legal.search(app_text):
            tap(app_nodes, r"continue|استمرار|متابعة", actions,
                "share link approved Keeta welcome", pause=5)
        elif re.search(r"delivery country/region|دولة/منطقة التوصيل|بلد التوصيل", app_text, re.I):
            if legal.search(app_text) or re.search(r"you will be redirected|ستتم إعادة توجيهك", app_text, re.I):
                tap(app_nodes, r"confirm|تأكيد", actions,
                    "share link approved Saudi Arabia confirmation", prefer_last=True, pause=4)
            else:
                if not tap(app_nodes, r"(?:kingdom of )?saudi arabia|المملكة العربية السعودية|السعودية",
                           actions, "share link Saudi Arabia region", pause=4):
                    tap(app_nodes, r"confirm|تأكيد", actions,
                        "share link region continue", prefer_last=True, pause=4)
        elif any(node.get("package") == "com.android.chrome" for node in current):
            if dismiss_chrome_notifications(current):
                current = snapshot()
                continue
            chrome_nodes = [node for node in current if node.get("package") == "com.android.chrome"]
            if not tap(chrome_nodes, r"use without an account|continue without signing in|"
                       r"استخدام بدون حساب|المتابعة بدون تسجيل الدخول",
                       actions, "late Chrome guest mode", pause=5):
                tap(chrome_nodes, r"open (?:the )?(?:keeta )?app|app installed|already installed|"
                    r"open in keeta|open keeta|افتح التطبيق|التطبيق مثبت|فتح في كيتا",
                    actions, "late share page open Keeta", pause=5)
        elif "homepage address selector popup" in app_text.lower():
            if not tap(app_nodes, r"use current location|استخدم الموقع الحالي|استخدم موقعي",
                       actions, "share link use public test location", pause=4):
                if re.search(r"al olaya|riyadh|العليا|الرياض", app_text, re.I):
                    tap(app_nodes, r"confirm address|تأكيد العنوان", actions,
                        "share link confirm Riyadh address", pause=4)
        elif tap(app_nodes, r"confirm location|confirm delivery location|تأكيد الموقع",
                 actions, "share link test address confirmation", pause=4):
            print("- Confirmed the public Riyadh test address from the shared item flow.")
        if attempt < 8:
            time.sleep(5)
            current = snapshot()
    return current

link_nodes = wait_for_shared_item(link_nodes)
if not product_is_visible(link_nodes):
    print("- Reopening the share link on the same emulator.", flush=True)
    reopen = subprocess.run(
        ["adb", "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
         "-c", "android.intent.category.BROWSABLE", "-d", link],
        capture_output=True, text=True, timeout=35,
    )
    print(f"- Second Android URL launch exit code: {reopen.returncode}", flush=True)
    time.sleep(7)
    link_nodes = snapshot()
    if dismiss_chrome_notifications(link_nodes):
        link_nodes = snapshot()
    web_controls = [node for node in link_nodes if node.get("package") in
                    {"com.android.chrome", "com.android.browser", "com.android.intentresolver"}]
    if tap(web_controls, r"open (?:the )?(?:keeta )?app|app installed|already installed|"
           r"open in keeta|open keeta|افتح التطبيق|التطبيق مثبت|فتح في كيتا",
           actions, "reopened share page open-app button", pause=6):
        link_nodes = snapshot()
    link_nodes = wait_for_shared_item(link_nodes)
strict_arabic = full_scan or flower_check or sequential_ribbon_check
if strict_arabic and not arabic_selected and not category_swipe_probe and not speed_check and not optimize_grid:
    # The first shared view can load while the home screen is still finishing address setup.
    print("- Returning to Keeta home to finish the delivery address and select Arabic before scanning.", flush=True)
    language_recovery = set()
    try:
        subprocess.run(["adb", "shell", "am", "force-stop", app], timeout=8, check=True)
        subprocess.run(["adb", "shell", "monkey", "-p", app, "-c", "android.intent.category.LAUNCHER", "1"],
                       capture_output=True, timeout=18, check=True)
    except subprocess.SubprocessError:
        print("- Could not relaunch Keeta home while restoring Arabic.", flush=True)
    for attempt in range(8):
        time.sleep(4)
        current = [node for node in snapshot() if node.get("package") == app]
        labels = " | ".join(dict.fromkeys(caption(node) for node in current if caption(node)))
        print("- Language recovery screen: " + labels[:500], flush=True)
        if complete_keeta_address(current, language_recovery):
            continue
        if tap(current, r"confirm(?: delivery)? location|تأكيد الموقع", language_recovery,
               "confirm Riyadh test location", pause=5):
            continue
        if any(re.fullmatch(r"account|my account|الحساب|حسابي|homepage address bar|homepage header searchbar",
                            caption(node), re.I) for node in current):
            arabic_selected = set_keeta_arabic(current)
            if arabic_selected:
                break
    # Relaunching home invalidated the old shared-product screen even if switching language failed.
    subprocess.run(["adb", "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                    "-c", "android.intent.category.BROWSABLE", "-d", link],
                   capture_output=True, text=True, timeout=35)
    time.sleep(4)
    link_nodes = wait_for_shared_item(snapshot())
packages = sorted({node.get("package") for node in link_nodes if node.get("package")})
link_labels = list(dict.fromkeys(text for node in link_nodes if (text := caption(node))))
print("- Visible Android packages: " + (", ".join(packages) or "unavailable"))
print("- Share-link screen: " + " | ".join(text[:160] for text in link_labels[:24]), flush=True)
def keeta_ui(compressed_only=False, dump_timeout=16):
    return [node for node in snapshot(compressed_only, dump_timeout) if node.get("package") == app]

def visible_labels(current):
    return list(dict.fromkeys(label for node in current if (label := caption(node))))

def summarize(label, current, limit=70):
    labels = visible_labels(current)
    print(f"- {label}: " + (" | ".join(text[:120] for text in labels[:limit]) or "no visible labels"), flush=True)
    return labels

def cart_screen_is_visible(nodes):
    labels = visible_labels(nodes)
    return any(re.fullmatch(r"(?:your )?cart is empty|empty cart|السلة فارغة|سلة التسوق فارغة|review order|مراجعة الطلب",
                            label, re.I) for label in labels)

def welcome_offers_are_visible(nodes):
    labels = visible_labels(nodes)
    return any(re.search(r"استمتع بهديتك الترحيبية|enjoy your welcome gift|welcome gift|welcome rewards", label, re.I)
               for label in labels) or (
        any(re.search(r"اختر واحد|choose one|pick one", label, re.I) for label in labels)
        and any(re.search(r"عرض\s*[١1]\s*ريال|\b1\s*(?:sar|riyal)\s+(?:offer|deal)", label, re.I)
                for label in labels)
    )

def storefront_is_visible(current):
    if address_selector_is_visible(current) or cart_screen_is_visible(current) or welcome_offers_are_visible(current):
        return False
    labels = visible_labels(current)
    storefront_text = " ".join(labels)
    free_delivery = bool(re.search(
        r"التوصيل مجان|توصيل مجان|free delivery", storefront_text, re.I
    ))
    delivery_eta = bool(re.search(r"min(?:ute)?\s+delivery|دقيقة", storefront_text, re.I))
    current_location = any(re.fullmatch(r"current location|الموقع الحالي", label, re.I) for label in labels)
    start_controls = any(re.fullmatch(
        r"GO|بحث|اذهب|انطلق|تسوق الآن|متابعة", label, re.I
    ) for label in labels)
    catalog_departments = sum(bool(re.fullmatch(
        r"all|الكل|coffee|القهوة|beauty|الجمال|electronics|الإلكترونيات|health|الصحة",
        label, re.I
    )) for label in labels)
    discovery = any(re.fullmatch(r"discover more|اكتشف المزيد", label, re.I) for label in labels)
    return (start_controls and (delivery_eta or free_delivery or discovery)) or (
        free_delivery and (discovery or catalog_departments >= 2 or (delivery_eta and current_location))
    )

def open_storefront(current, sizes):
    storefront = []
    address_controls = set()
    for entry_attempt in range(1, 4):
        address_visible, tapped_address = confirm_address_prompt(current, address_controls, visually_check=product_is_visible(current))
        if address_visible:
            if tapped_address:
                current = snapshot()
                address_visible, _ = confirm_address_prompt(current, address_controls, visually_check=product_is_visible(current))
            if address_visible:
                print("- Address confirmation is still covering the shared product.", flush=True)
                current = []
        if storefront_is_visible(current):
            return current
        if product_is_visible(current) and sizes:
            width, height = map(int, sizes[-1])
            arabic_product = any("طماطم الكرز" in caption(node) for node in current)
            close_x = 296 if arabic_product else 24
            print(f"- Keeta product text in Arabic: {arabic_product}", flush=True)
            if not tap(current, r"close|إغلاق", set(), "shared product close", pause=3):
                try_android_input("tap", str(width * close_x // 320), str(height * 48 // 640))
                time.sleep(3)
            storefront = keeta_ui()
            while address_selector_is_visible(storefront) and complete_keeta_address(storefront, address_controls):
                storefront = keeta_ui()
            if sku_alert_scan:
                # The app can briefly return to Home while it resolves the emulator location.
                for _ in range(3):
                    labels = " ".join(visible_labels(storefront))
                    if not re.search(r"locating|determining location|جار[ٍي]?\s+تحديد الموقع", labels, re.I):
                        break
                    try:
                        subprocess.run(["adb", "emu", "geo", "fix", "46.6753758", "24.7118668"],
                                       timeout=6, check=False, capture_output=True)
                    except subprocess.SubprocessError:
                        pass
                    time.sleep(3)
                    storefront = keeta_ui(compressed_only=True, dump_timeout=6)
                    if address_selector_is_visible(storefront) and complete_keeta_address(storefront, address_controls):
                        storefront = keeta_ui(compressed_only=True, dump_timeout=6)
            if welcome_offers_are_visible(storefront):
                record_issue("welcome-offers-instead-of-catalog")
                if try_android_input("keyevent", "KEYCODE_BACK"):
                    time.sleep(2)
                    storefront = keeta_ui()
            if storefront_is_visible(storefront):
                break
            if product_is_visible(storefront):
                try_android_input("keyevent", "KEYCODE_BACK")
                time.sleep(3)
                storefront = keeta_ui()
                if storefront_is_visible(storefront):
                    break
            if tap(storefront, r"keemart|كيمارت|كي مارت|كيتا مارت", set(), "Keemart storefront entry", pause=4):
                storefront = keeta_ui()
                if storefront_is_visible(storefront):
                    break
            summarize(f"Storefront recovery screen {entry_attempt}", storefront, limit=15)
        if entry_attempt < 3:
            try:
                opened = subprocess.run(
                    ["adb", "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                     "-c", "android.intent.category.BROWSABLE", "-d", link],
                    capture_output=True, text=True, timeout=35,
                )
            except subprocess.SubprocessError:
                print(f"- Storefront entry retry {entry_attempt}: Android did not respond.", flush=True)
                current = []
                continue
            print(f"- Storefront entry retry {entry_attempt}: URL exit code {opened.returncode}", flush=True)
            time.sleep(4)
            current = wait_for_shared_item(snapshot(), allow_storefront=True)
    return storefront

def foreground_is_keeta():
    try:
        state = subprocess.check_output(["adb", "shell", "dumpsys", "activity", "activities"],
                                        text=True, timeout=4, stderr=subprocess.DEVNULL)
    except subprocess.SubprocessError:
        return None
    resumed = [line for line in state.splitlines()
               if re.search(r"\b(?:topResumedActivity|mResumedActivity)\s*[:=]", line)]
    return any(app in line for line in resumed) if resumed else None

def recover_storefront(sizes):
    if foreground_is_keeta() is False:
        record_issue("keeta-not-in-foreground")
        print("- Reopening the Keemart share link from outside the app.", flush=True)
        return open_storefront([], sizes)
    controls_used = set()
    nodes = keeta_ui(compressed_only=True, dump_timeout=6)
    if storefront_is_visible(nodes):
        return nodes
    for attempt in range(3):
        labels = " ".join(visible_labels(nodes))
        if cart_screen_is_visible(nodes):
            record_issue("unexpected-cart")
            print("- Returned from the cart through the Keemart share link.", flush=True)
            return open_storefront([], sizes)
        if re.search(r"network (?:connection )?error|(?:check|verify).{0,18}network|خطأ في اتصال الشبكة|خطأ في الشبكة", labels, re.I):
            record_issue("keeta-home-network-error")
            print("- Bypassing the Keeta home error by opening the Keemart share link.", flush=True)
            return open_storefront([], sizes)
        try:
            if complete_keeta_address(nodes, controls_used):
                nodes = keeta_ui(compressed_only=True, dump_timeout=6)
                if storefront_is_visible(nodes):
                    return nodes
        except subprocess.SubprocessError:
            pass
        if tap(nodes, r"keemart|كيمارت|كي مارت|كيتا مارت", controls_used, "reopen Keemart from home", pause=3):
            nodes = keeta_ui(compressed_only=True, dump_timeout=6)
            if storefront_is_visible(nodes):
                return nodes
        time.sleep(3)
        nodes = keeta_ui(compressed_only=True, dump_timeout=6)
        if storefront_is_visible(nodes):
            return nodes
    return open_storefront(nodes, sizes)

def retry_arabic_ribbon_storefront(sizes):
    try:
        subprocess.run(["adb", "shell", "am", "force-stop", app], timeout=8, check=True, capture_output=True)
        subprocess.run(["adb", "shell", "monkey", "-p", app, "-c", "android.intent.category.LAUNCHER", "1"],
                       timeout=15, check=True, capture_output=True)
    except subprocess.SubprocessError:
        return []
    used = set()
    for attempt in range(6):
        time.sleep(2.5)
        nodes = keeta_ui(compressed_only=True, dump_timeout=7)
        if address_selector_is_visible(nodes):
            complete_keeta_address(nodes, used)
            continue
        if not any(re.fullmatch(r"account|my account|الحساب|حسابي|homepage address bar|homepage header searchbar",
                               caption(node), re.I) for node in nodes):
            continue
        if set_keeta_arabic(nodes):
            settle_address_after_language()
            return open_storefront([], sizes)
    return []

def storefront_has_arabic_ui(nodes):
    if not storefront_is_visible(nodes):
        return False
    phrases = set()
    for label in visible_labels(nodes):
        if re.search(r"دقيقة ويوصلك|دقائق ويوصلك|يوصلك خلال", label):
            phrases.add("delivery_eta")
        if re.search(r"توصيل مجاني|التوصيل مجاني", label):
            phrases.add("free_delivery")
        if re.search(r"الفواكه والورود|المنتجات الطازجة|المتاجر المميزة|ابحث عن كل ما تحتاج",label):
            phrases.add("arabic_catalog")
        if re.search(r"اكتشف المزيد|تسوق|العروض|^الكل$|^الموقع الحالي$", label):
            phrases.add("navigation")
    return len(phrases) >= 2

def try_pilot_arabic_from_home():
    address_taps = set()
    home_controls = r"account|my account|الحساب|حسابي|homepage address bar|homepage header searchbar"
    language_options = r"language|arabic|english|اللغة|العربية|الإنجليزية"
    for _ in range(7):
        nodes = keeta_ui(compressed_only=True, dump_timeout=6)
        if complete_keeta_address(nodes, address_taps):
            continue
        if any(re.fullmatch(home_controls, caption(node), re.I) for node in nodes):
            return set_keeta_arabic(nodes)
        if storefront_is_visible(nodes) or product_is_visible(nodes) or any(
            re.fullmatch(language_options, caption(node), re.I) for node in nodes
        ):
            try_android_input("keyevent", "KEYCODE_BACK")
        time.sleep(2)
    return False

def prepare_pilot_language(storefront, sizes):
    if storefront_has_arabic_ui(storefront):
        return storefront
    for attempt in range(1, 5):
        if attempt == 4:
            print("- Arabic attempt 4/4: closing Keeta and opening the Keemart share link.", flush=True)
            try:
                subprocess.run(["adb", "shell", "am", "force-stop", app], timeout=8, check=True)
            except subprocess.SubprocessError:
                print("- Keeta could not close before the last Arabic attempt.", flush=True)
            storefront = open_storefront([], sizes)
            if storefront_has_arabic_ui(storefront):
                return storefront
        else:
            print(f"- Arabic attempt {attempt}/4: opening Account and Language in Keeta.", flush=True)
        if try_pilot_arabic_from_home():
            settle_address_after_language()
            storefront = open_storefront([], sizes)
            if storefront_has_arabic_ui(storefront):
                return storefront
    return open_storefront([], sizes)

display = subprocess.check_output(["adb", "shell", "wm", "size"], text=True, timeout=8)
sizes = re.findall(r"(\d+)x(\d+)", display)
if check_onboarding_catalog:
    storefront = open_storefront(link_nodes, sizes)
    labels = visible_labels(storefront)
    localized = storefront_is_visible(storefront) and any(re.search(r"توصيل|تسوق|العروض", label) for label in labels)
    capture_onboarding("arabic-keemart-verified" if localized else "keemart-entry-blocked", labels)
    save_onboarding_report(probe_arabic, address_ready_after_language, localized)
    print(f"- Onboarding verification: Arabic app={probe_arabic}, address={address_ready_after_language}, Arabic Keemart={localized}", flush=True)
    raise SystemExit(0)
if mode == "reuse-smoke":
    print("\n### Keemart storefront reuse trial", flush=True)
    storefront = open_storefront(link_nodes, sizes)

    successful_reads = 0
    observed_uptimes = []
    if sizes and "GO" in visible_labels(storefront):
        width, height = map(int, sizes[-1])
        for cycle in range(1, 4):
            cycle_started = time.monotonic()
            os.kill(int(os.environ["KEETA_EMULATOR_PID"]), 0)
            if cycle > 1:
                subprocess.run(["adb", "shell", "input", "swipe", str(width * 155 // 320),
                                str(height * 215 // 640), str(width * 155 // 320),
                                str(height * 479 // 640), "650"], timeout=8, check=True)
                time.sleep(5)
                storefront = keeta_ui()
            labels = summarize(f"Cycle {cycle} storefront after refresh or initial load", storefront, limit=28)
            if "GO" in labels and any(re.search(r"free delivery|min delivery|discover more", text, re.I)
                                      for text in labels):
                successful_reads += 1
            uptime = subprocess.run(["adb", "shell", "cat", "/proc/uptime"],
                                    capture_output=True, text=True, timeout=8)
            observed_uptimes.append(uptime.stdout.split()[0] if uptime.stdout.split() else "unavailable")
            print(f"- Cycle {cycle} completed in {time.monotonic() - cycle_started:.1f} seconds.", flush=True)
            if cycle < 3:
                time.sleep(8)
    else:
        summarize("Storefront entry blocked before reuse trial", storefront or link_nodes)
    print(f"- Shared emulator process: {os.environ['KEETA_EMULATOR_PID']}", flush=True)
    print(f"- Android uptime across cycles (seconds): {', '.join(observed_uptimes)}", flush=True)
    print(f"- Storefront checks passed: {successful_reads}/3", flush=True)
elif mode in {"catalog-benchmark", "catalog-alerts"}:
    print("\n### Keemart product scan benchmark", flush=True)
    storefront = open_storefront(link_nodes, sizes)
    print(f"- Timing: share link to storefront took {time.monotonic() - shared_started:.1f}s", flush=True)
    arabic_catalog = any(re.search(r"توصيل|تسوق|العروض", label) for label in visible_labels(storefront))
    if sequential_ribbon_check:
        arabic_catalog = storefront_has_arabic_ui(storefront)
        if direct_scan and not arabic_catalog:
            for _ in range(2):
                time.sleep(1)
                fresh = keeta_ui(compressed_only=True,dump_timeout=6)
                if storefront_has_arabic_ui(fresh):
                    storefront, arabic_catalog = fresh, True
                    break
            if not arabic_catalog:
                record_issue("arabic-storefront-fallback")
        elif optimize_grid and not arabic_catalog:
            storefront = prepare_pilot_language(storefront, sizes)
            arabic_catalog = storefront_has_arabic_ui(storefront)
        elif not arabic_catalog:
            print("- Retrying the in-app Arabic setting before visiting any category.", flush=True)
            localized_storefront = retry_arabic_ribbon_storefront(sizes)
            if localized_storefront:
                storefront = localized_storefront
            arabic_catalog = storefront_has_arabic_ui(storefront)
    print(f"- Keemart storefront Arabic verified before reading categories: {arabic_catalog}", flush=True)
    if speed_validation and not arabic_catalog:
        raise SystemExit("Keemart comparison requires the same Arabic storefront in every task.")
    if ten_category_pilot and not arabic_catalog and storefront_is_visible(storefront):
        print("- The pilot will continue in English; Telegram messages use Arabic.", flush=True)
    if full_scan and not arabic_catalog:
        record_issue("arabic-unavailable")
        print("- Arabic was unavailable. Continuing the full catalog scan in English.", flush=True)
    if sizes and storefront_is_visible(storefront) and (
        arabic_catalog or not strict_arabic or category_swipe_probe or full_scan or optimize_grid
    ):
        storefront_labels = visible_labels(storefront)
        print("- Confirmed Keemart storefront: " + " | ".join(storefront_labels[:18]), flush=True)
        scan_started = time.monotonic()
        width, height = map(int, sizes[-1])
        discount_badge = re.compile(
            r"(?:(\d{1,2})\s*[%٪]\s*off|خصم\s*[%٪]?\s*(\d{1,2})\s*[%٪]?|"
            r"(\d{1,2})\s*[%٪]\s*خصم|[-−]\s*(\d{1,2})\s*[%٪])", re.I,
        )
        normalized_digits = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
        discount_title_exclusions = re.compile(
            r"out of stock|free delivery|only \d|day low|add to cart|options|select|sold out|per unit|"
            r"first.order|voucher|combo deals|buy\s+\d+|متبق|نفد|غير متوفر|خيارات|أضف إلى السلة|"
            r"توصيل مجاني|الطلب الأول|قسيمة|اشتر\s+\d+|[أا]قل\s+سعر|سعر\s+\d+\s+يوم|lowest price", re.I,
        )

        first_order_pattern = re.compile(r"first[\s-]*order|الطلب الأول|أول طلب|ل[أا]ول", re.I)

        def text_price_pair(prices, percent):
            positive = sorted({price for price in prices if price > 0})
            if len(positive) == 1:
                return str(positive[0]), ""
            if len(positive) == 2:
                current, original = positive
                if abs((original - current) * 100 / original - percent) <= 1:
                    return str(current), str(original)
            return None
        currency_price = re.compile(r"(?:SAR|﷼|⃁|ر\.?س\.?)?\s*(\d+\.\d{2})\s*(?:SAR|﷼|⃁|ر\.?س\.?)?", re.I)

        def prices_in(labels):
            values = []
            for label in labels:
                label = re.sub(r"[\u200e\u200f\u2066-\u2069]", "", label).replace("٫", ".")
                match = currency_price.fullmatch(label)
                if match:
                    values.append(Decimal(match.group(1)))
            return values
        listing_names = set()
        qualifying = set()
        verified_alerts = set()
        verified_alert_photos = {}
        verified_alert_fingerprints = {}
        verified_alert_colors = {}
        verified_alert_details = {}
        alert_report = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-verified-alerts.json"

        def card_product_panel(image):
            image = image.convert("RGB")
            pixels = image.load()
            width = image.width
            top, bottom = width * 30 // 100, min(image.height, width * 60 // 100)
            edges = [
                x for x in range(width) if sum(
                    219 <= min(pixels[x, y]) <= 249 and max(pixels[x, y]) - min(pixels[x, y]) <= 14
                    for y in range(top, bottom)
                ) >= width // 12
            ]
            if not edges or edges[-1] - edges[0] < width * .65:
                return None
            left, right = edges[0], edges[-1]
            span = right - left
            return image.crop((left + span // 4, width // 10,
                               left + span * 4 // 5, min(image.height, width * 82 // 100)))

        def card_fingerprint(image):
            panel = card_product_panel(image)
            if panel is None:
                return None
            grid = list(panel.convert("L").resize((9, 8), Image.Resampling.LANCZOS).getdata())
            signature = sum(
                (grid[y * 9 + x] > grid[y * 9 + x + 1]) << (y * 8 + x)
                for y in range(8) for x in range(8)
            )
            return f"{signature:016x}" if 5 <= signature.bit_count() <= 59 else None

        def card_color_profile(image):
            from base64 import b64encode
            panel = card_product_panel(image)
            return b64encode(panel.resize((12, 12), Image.Resampling.BOX).tobytes()).decode() if panel else None

        def save_alert_photos(capture, offers, card_bounds):
            import hashlib

            with Image.open(io.BytesIO(capture)) as source:
                w, h = source.size
                for item in sorted(offers):
                    if item in verified_alert_photos or item[4] or item not in card_bounds:
                        continue
                    x0, y0, x1, y1 = card_bounds[item]
                    y1 = min(y1, h * 541 // 640)
                    if not (0 <= x0 < x1 <= w and h * 145 // 640 <= y0 < y1
                            and w * .16 <= x1 - x0 <= w * .505 and h * .10 <= y1 - y0 <= h * .45):
                        continue
                    try:
                        card = source.crop((x0, y0, x1, y1)).convert("RGB")
                        png = io.BytesIO()
                        card.save(png, format="PNG", compress_level=4)
                        original = png.getvalue()
                        name = hashlib.sha256(original).hexdigest() + ".png"
                        directory = alert_report.parent / "keeta-alert-images"
                        directory.mkdir(mode=0o700, exist_ok=True)
                        (directory / name).write_bytes(original)
                        verified_alert_fingerprints[item] = card_fingerprint(card)
                        verified_alert_colors[item] = card_color_profile(card)
                        card.thumbnail((290, 540), Image.Resampling.LANCZOS)
                        preview = alert_report.parent / "keeta-alert-previews"
                        preview.mkdir(mode=0o700, exist_ok=True)
                        card.save(preview / name, format="PNG", compress_level=4)
                        verified_alert_photos[item] = name
                    except OSError:
                        print("- Could not save the product card photo; the alert can use text.", flush=True)

        def publish_verified_alerts():
            if names_probe:
                return
            pending = alert_report.with_suffix(".tmp")
            rows = [{"name": item[0], "current": item[1], "original": item[2] or None,
                     "percent": item[3], "first_order": item[4], "photo": verified_alert_photos.get(item),
                     "visual": verified_alert_fingerprints.get(item), "visual_colors": verified_alert_colors.get(item),
                     "details": verified_alert_details.get(item), "link_required": sku_alert_scan and not skin_pilot}
                    for item in sorted(verified_alerts, key=lambda item: (not item[4], item))]
            pending.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            pending.replace(alert_report)

        skipped_badges = 0

        diagnostic = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-benchmark-category.png"
        from PIL import Image
        import io

        ocr_card_count = 0

        arabic_category_aliases = {
            "Fruits & Flowers": "الفواكه والورود|الفواكة والورود|الفواكه والزهور",
            "Vegetables": "الخضار|الخضروات",
            "Poultry": "الدواجن|دواجن",
            "Beef&Lamb": "لحم البقر والغنم|لحم البقر والضأن|اللحوم",
            "Dairy & Eggs": "الألبان والبيض|ألبان وبيض",
            "Cheese & Butter": "الجبن والزبدة|الأجبان والزبدة",
            "Milk": "الحليب",
            "Bread & Bakery": "الخبز والمخبوزات|المخبوزات",
            "Deli delights": "أطعمة ديلي|أطعمة الديلي|ديلي|مأكولات مختارة",
            "Ready to Eat": "جاهز للأكل|أكل جاهز|الأطعمة الجاهزة",
            "Seafood": "المأكولات البحرية|الأسماك والمأكولات البحرية|بحريات",
            "Imports": "المستوردات|المنتجات المستوردة|منتجات مستوردة",
            "Frozen Food": "الأطعمة المجمدة|المجمدات",
            "Frozen Poultry & Meat": "الدواجن واللحوم المجمدة|لحوم ودواجن مجمدة|لحوم مجمدة",
            "Pasta, Rice & Grains": "المعكرونة والأرز والحبوب|المكرونة والأرز والحبوب|المكرونة والرز والحبوب",
            "Cooking Needs": "مستلزمات الطبخ|احتياجات الطبخ|أساسيات الطبخ",
            "Sauces & Dressings": "الصلصات والتتبيلات|الصلصات",
            "Spices & Seasoning": "البهارات والتوابل|التوابل والبهارات",
            "Spread, Honey & Jam": "العسل والمربى|الأطعمة القابلة للدهن والعسل والمربى|منتجات قابلة للدهن",
            "Flour & Baking Needs": "الدقيق ومستلزمات الخبز",
            "Canned Food": "المعلبات|الأطعمة المعلبة",
            "Instant Foods": "الأطعمة سريعة التحضير|وجبات سريعة التحضير",
            "Breakfast": "الإفطار|الفطور|القطور",
            "Organic & Healthy Food": "الأطعمة العضوية والصحية|الأطعمة الصحية والعضوية",
            "Water & lce": "المياه والثلج|الماء والثلج",
            "Juices": "العصائر|العصير",
            "Soft Drinks": "المشروبات الغازية|مشروبات غازية|المشروب الغازي",
            "Energy Drinks & Malt": "مشروبات الطاقة والشعير",
            "Specialty Coffee": "القهوة المختصة",
            "Coffee": "القهوة",
            "Tea": "الشاي",
            "Healthy Drinks": "المشروبات الصحية",
            "Chocolate": "الشوكولاتة|الشوكولاته",
            "Biscuits & Cookies": "البسكويت والكوكيز",
            "Cake&Bread": "الكيك والخبز",
            "Candies & Gums": "الحلوى والعلكة",
            "Sweets": "الحلويات",
            "Ice Cream": "الآيس كريم|المثلجات",
            "Salty Snacks": "الوجبات الخفيفة المالحة|السناكات المالحة",
            "Nuts & Dried Fruits": "المكسرات والفواكه المجففة",
            "Korean Beauty": "الجمال الكوري|العناية الكورية|جمال كوري",
            "Makeup": "المكياج|مكياج|الميك اب",
            "Lenses": "العدسات|عدسات|العدسات اللاصقة",
            "Makeup Tools & Accessories": "أدوات وإكسسوارات المكياج|أدوات المكياج وإكسسواراته|أدوات وملحقات المكياج|أدوات المكياج|أدوات و إكسسوارات المكياج",
            "Perfumes": "العطور",
            "Skin & Face Care": "العناية بالبشرة والوجه|العناية بالوجه والبشرة|العناية بالبشرة",
            "Hair Care": "العناية بالشعر",
            "Body & Shower": "العناية بالجسم والاستحمام|العناية بالجسم|الجسم والاستحمام",
            "Deodorants": "مزيلات العرق",
            "Oral Care": "العناية بالفم|العناية بالقم",
            "Shaving Care": "العناية بالحلاقة|أدوات الحلاقة",
            "Feminine Care": "العناية النسائية|المستلزمات النسائية|المستلزمات التسائية",
            "Supplements": "المكملات|المكملات الغذائية",
            "Self Medications": "أدوية العناية الذاتية|الأدوية الذاتية",
            "المستلزمات الطبية": "المستلزمات الطبية|المستلزمات الطب",
            "First Aid": "الإسعافات الأولية|اسعافات اولية|الإسعاف الأولي|الإسعافات الاوليه",
            "Medical Devices": "الأجهزة الطبية",
            "Family Care & Planning": "العناية بالأسرة وتنظيمها|رعاية الأسرة وتنظيمها|العناية العائلية|العتاية العائلية",
            "Sports & Nutrition": "الرياضة والتغذية",
            "Elderly Care": "العناية بكبار السن|رعاية كبار السن",
            "Pain Relief": "مسكنات الألم|مسكنات",
            "Formula": "حليب الأطفال|الحليب الصناعي",
            "Baby Food": "أغذية الأطفال|طعام الأطفال|أطعمة الأطفال",
            "Diapers & Wipes": "الحفاضات والمناديل|الحفاظات والمناديل",
            "Toiletries & Accessories": "مستلزمات العناية والإكسسوارات|أدوات العناية والإكسسوارات|العناية بالأطفال",
            "Laundry": "الغسيل|غسيل|غسل الملابس|العناية بالغسيل|مستلزمات الغسيل",
            "Cleaning": "التنظيف|المنظفات",
            "Tissues & Rolls": "المناديل واللفائف|المناديل|المتاديل",
            "Disposables": "مستلزمات الاستخدام الواحد|المستلزمات أحادية الاستخدام|المنتجات الاستهلاكية",
            "Household Care": "العناية بالمنزل",
            "Kitchen Tools": "أدوات المطبخ",
            "Outdoor": "الأماكن الخارجية|المستلزمات الخارجية|مستلزمات خارجية|الأنشطة الخارجية",
            "Stationery": "القرطاسية",
            "Pet Food": "طعام الحيوانات الأليفة|طعام الحيوانات",
            "Pet Treat": "مكافآت الحيوانات الأليفة|مكافآت الحيوانات",
            "Pet Supplies": "مستلزمات الحيوانات الأليفة|مستلزمات الحيوانات",
            "Mobile & Computer Accessories": "إكسسوارات الجوال والكمبيوتر|ملحقات الجوال والكمبيوتر|مستلزمات الجوال|مستلزمات الجوال واللابتوب",
            "Headphones & Speakers": "سماعات الرأس ومكبرات الصوت|السماعات|سماعات الرأس",
            "Kitchen Appliances": "أجهزة المطبخ|اجهزة المطبخ",
            "Home Appliances": "الأجهزة المنزلية|أجهزة المنزل|اجهزة المنزل",
        }
        category_patterns = {
            name: re.escape(name) + "|" + aliases for name, aliases in arabic_category_aliases.items()
        }
        category_patterns["Fruits & Flowers"] += r"|fruits\s*(?:&|and)\s*flowers"
        progress = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-full-scan.json"
        deadline = time.monotonic() + 5 * 60 * 60
        coverage = {"planned_categories": list(arabic_category_aliases), "categories": {},
                    "arabic_verified": arabic_catalog, "observed_category_names": {},
                    "storefront_name_candidates": [],
                    "storefront_language": "ar" if arabic_catalog else "en", "status": "running"}

        preserved_category_reads = {}

        def save_progress():
            # Keep price observations even when a later navigation attempt fails.
            for name, summary in coverage["categories"].items():
                cards = summary.get("cards", ())
                if cards:
                    preserved = preserved_category_reads.setdefault(name, {})
                    for card in cards:
                        key = (card["name"], tuple(card["prices_as_read"]))
                        preserved[key] = card
                if name in preserved_category_reads:
                    summary["cards"] = list(preserved_category_reads[name].values())
            coverage["elapsed_seconds"] = round(time.monotonic() - scan_started, 1)
            pending = progress.with_suffix(".tmp")
            pending.write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(progress)

        if full_scan or flower_check:
            save_progress()

        def selected_tab_underline(image):
            width, height = image.size
            longest = ()
            # Both themes show a contiguous underline at the bottom of the top tab strip.
            for y in range(height * 118 // 640, height * 125 // 640):
                start = None
                for x in range(width + 1):
                    red, green, blue = image.getpixel((x, y)) if x < width else (0, 0, 0)
                    green_ink = green >= 145 and green - red >= 70 and green - blue >= 55
                    pink_ink = red >= 224 and 170 <= green <= 236 and red - green >= 18 and blue - green >= 12
                    blue_ink = blue >= 182 and blue - red >= 65 and blue - green >= 42
                    pale_green_ink = green >= 240 and 214 <= red <= 246 and green - red >= 13 and green - blue >= 32
                    accent = False
                    if x < width and max(red, green, blue) - min(red, green, blue) >= 35:
                        above = image.getpixel((x, max(0, y - max(3, height * 4 // 640))))
                        below = image.getpixel((x, min(height-1, y + max(3, height * 4 // 640))))
                        accent = min(
                            sum(abs(a-b) for a, b in zip((red, green, blue), neighbor))
                            for neighbor in (above, below)
                        ) >= 85
                    if green_ink or pink_ink or blue_ink or pale_green_ink or accent:
                        if start is None:
                            start = x
                    elif start is not None:
                        if not longest or x - start > longest[1] - longest[0]:
                            longest = (start, x)
                        start = None
            return longest if longest and width * 0.035 <= longest[1]-longest[0] <= width * 0.60 else ()

        def selected_category_tab(capture=None):
            try:
                if capture is None:
                    capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=8)
                with Image.open(io.BytesIO(capture)) as full:
                    w, h = full.size
                    screen = full.convert("RGB")
                    bounds = selected_tab_underline(screen)
                    if not bounds:
                        return ""
                    left, right = bounds
                    tile = screen.crop((max(0, left - w * 3 // 100), h * 88 // 640,
                                        min(w, right + w * 3 // 100), h * 118 // 640)).convert("L")
                    tile = tile.resize((tile.width * 4, tile.height * 4), Image.Resampling.LANCZOS)
                    buffer = io.BytesIO()
                    tile.save(buffer, format="PNG")
                result = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "7", "-l", "ara+eng"],
                                        input=buffer.getvalue(), capture_output=True, timeout=4, check=True,
                                        env={**os.environ, "OMP_THREAD_LIMIT": "1"})
                label = result.stdout.decode(errors="replace")
                return " ".join(re.sub(r"[\u200e\u200f\u2066-\u2069]", "", label).split())
            except (subprocess.SubprocessError, OSError):
                return ""


        def category_key(label):
            return re.sub(r"[^\w]", "", label.casefold().replace("&", " and "))

        english_categories = {category_key(name): name for name in category_patterns}
        english_categories["waterandice"] = "Water & lce"
        arabic_letters = str.maketrans("أإآٱى", "ااااي")

        def arabic_tab_key(value):
            return category_key(value.translate(arabic_letters).replace("ـ", ""))

        arabic_labels = {}
        for name, alternatives in arabic_category_aliases.items():
            for label in alternatives.split("|"):
                if re.fullmatch(r"[\w\s]+", label):
                    arabic_labels.setdefault(arabic_tab_key(label), set()).add(name)

        def category_for_tab(label, *, tolerate_ocr=False):
            key = category_key(label)
            exact = english_categories.get(key) or next(
                (name for name, pattern in category_patterns.items()
                 if re.fullmatch(pattern, label, re.I)), None
            )
            arabic_matches = arabic_labels.get(arabic_tab_key(label), ())
            if exact:
                return exact
            if len(arabic_matches) == 1:
                return next(iter(arabic_matches))
            if not tolerate_ocr or len(key) < 8:
                return None
            from difflib import SequenceMatcher
            ranked = sorted(
                (max(SequenceMatcher(None, key, category_key(alias)).ratio()
                     for alias in [name, *aliases.split("|")]), name)
                for name, aliases in arabic_category_aliases.items()
            )
            score, closest = ranked[-1]
            return closest if score >= 0.86 and score - ranked[-2][0] >= 0.09 else None

        def remember_category_name(category, label, source):
            if not category or not label:
                return
            label = " ".join(label.split())
            names = coverage["observed_category_names"].setdefault(category, {})
            places = names.setdefault(label, [])
            if source not in places:
                places.append(source)

        def category_grid_is_visible(category, *, wait_for_load=False):
            wait_until = time.monotonic() + (12 if wait_for_load else 0)
            address_taps = set()
            while True:
                try:
                    capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
                except subprocess.SubprocessError:
                    capture = None
                if capture and address_button_tile(capture) is not None:
                    screen_nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                    visible, tapped = confirm_address_prompt(screen_nodes, address_taps, capture=capture)
                    if visible:
                        if tapped:
                            wait_until = max(wait_until, time.monotonic() + 7)
                        if time.monotonic() < wait_until:
                            time.sleep(0.75)
                            continue
                        print(f"- Address prompt still covers {category}.", flush=True)
                        return False
                label = selected_category_tab(capture)
                selected = category_for_tab(label, tolerate_ocr=True)
                matches = selected == category or bool(
                    sequential_ribbon_check and category not in arabic_category_aliases and label
                    and arabic_tab_key(category) == arabic_tab_key(label)
                )
                if matches or time.monotonic() >= wait_until:
                    if matches:
                        remember_category_name(category, label, "active_tab")
                    print(f"- Active grid tab for {category}: {label or 'unreadable'}", flush=True)
                    return matches
                time.sleep(0.75)

        def strip_image():
            capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=8)
            with Image.open(io.BytesIO(capture)) as screen:
                x, y = screen.size
                return screen.crop((0, y * 83 // 640, x, y * 126 // 640)).convert("RGB"), y

        def visible_tabs(strip, screen_height, *, read_accessibility=True):
            import csv

            recognized = {}
            accessibility_nodes = keeta_ui(compressed_only=True, dump_timeout=5) if read_accessibility else ()
            for node in accessibility_nodes:
                category = category_for_tab(caption(node))
                bounds = [int(part) for part in re.findall(r"\d+", node.get("bounds", ""))]
                if category and len(bounds) == 4 and bounds[0] < bounds[2]:
                    x = (bounds[0] + bounds[2]) // 2
                    y = (bounds[1] + bounds[3]) // 2
                    if screen_height * 85 // 640 < y < screen_height * 121 // 640:
                        remember_category_name(category, caption(node), "category_strip")
                        recognized[category] = (x, y)
            scaled = strip.convert("L").resize((strip.width * 4, strip.height * 4), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            scaled.save(buffer, format="PNG")
            output = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11", "-l", "ara+eng", "tsv"],
                                    input=buffer.getvalue(), capture_output=True, timeout=4, check=True,
                                    env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            words = [word for word in csv.DictReader(io.StringIO(output.stdout.decode(errors="replace")),
                                                     delimiter="\t")
                     if word["level"] == "5" and word["text"] and float(word["conf"]) >= 30]
            words.sort(key=lambda word: int(word["left"]))
            best = {}
            for index, word in enumerate(words):
                left = int(word["left"])
                right = left + int(word["width"])
                labels = []
                for item in words[index:index + 6]:
                    x = int(item["left"])
                    if x - right > strip.width * 4 * 0.04:
                        break
                    right = x + int(item["width"])
                    labels.append(re.sub(r"[\u200e\u200f\u2066-\u2069]", "", item["text"]))
                    for raw in (" ".join(labels), " ".join(reversed(labels))):
                        name = category_for_tab(raw.strip(" |"))
                        if name and len(labels) >= best.get(name, 0):
                            remember_category_name(name, raw.strip(" |"), "category_strip_ocr")
                            best[name] = len(labels)
                            recognized.setdefault(name, ((left + right) // 8, screen_height * 104 // 640))
            return recognized

        def open_category_from_strip(category, *, reverse_first=False):
            started = time.monotonic()
            stop = min(deadline, started + (35 if reverse_first else 23))
            prefer_right = arabic_catalog != reverse_first
            tried = set()
            swipes = 0
            for moving_right in (prefer_right, not prefer_right):
                last_strip = None
                for index in range(14):
                    if index % 3 == 0 and foreground_is_keeta() is False:
                        return False
                    if time.monotonic() >= stop:
                        break
                    try:
                        strip, screen_height = strip_image()
                        fingerprint = strip.convert("L").resize((80, 12)).tobytes()
                        settled = fingerprint == last_strip
                        tabs = visible_tabs(strip, screen_height, read_accessibility=False)
                        if category not in tabs and (not swipes or settled) and time.monotonic() + 6 < stop:
                            tabs.update(visible_tabs(strip, screen_height, read_accessibility=True))
                    except (OSError, subprocess.SubprocessError, ValueError):
                        break
                    if category in tabs and fingerprint not in tried:
                        tried.add(fingerprint)
                        x, y = tabs[category]
                        if try_android_input("tap", str(x), str(y)):
                            time.sleep(1.5)
                            if category_grid_is_visible(category, wait_for_load=True):
                                print(f"- Opened {category} from the top strip after {swipes} swipes in {time.monotonic()-started:.1f}s.", flush=True)
                                return True
                    if settled:
                        break
                    last_strip = fingerprint
                    from_x, to_x = (19, 81) if moving_right else (81, 19)
                    y = screen_height * 104 // 640
                    if not try_android_input("swipe", str(strip.width * from_x // 100), str(y),
                                             str(strip.width * to_x // 100), str(y), "320"):
                        break
                    swipes += 1
                    time.sleep(0.45)
            print(f"- Top-strip search for {category}: {swipes} swipes in {time.monotonic()-started:.1f}s.", flush=True)
            return False

        def probe_category_strip(current_category):
            probe_file = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-category-strip.json"
            before, screen_height = strip_image()
            baseline = visible_tabs(before, screen_height)
            result = {"starting_category": current_category, "before": list(baseline), "gestures": [], "opened": None}
            print(f"- Category strip before swiping: {list(baseline)}", flush=True)
            if not baseline:
                probe_file.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                raise SystemExit("Visible category tabs could not be read before swiping.")
            recent = before
            for moving_right in (True, True, False, False, False):
                from_x, to_x = (18, 82) if moving_right else (82, 18)
                y = screen_height * 104 // 640
                if not try_android_input("swipe", str(before.width * from_x // 100), str(y),
                                         str(before.width * to_x // 100), str(y), "500"):
                    continue
                time.sleep(1.5)
                recent, screen_height = strip_image()
                tabs = visible_tabs(recent, screen_height)
                revealed = [name for name in tabs if name != current_category and name not in baseline]
                direction = "right" if moving_right else "left"
                result["gestures"].append({"direction": direction, "visible": list(tabs), "new": revealed})
                print(f"- Category strip after moving {direction}: {list(tabs)}; newly visible: {revealed}", flush=True)
                if not revealed:
                    continue
                target = revealed[0]
                x, y = tabs[target]
                if try_android_input("tap", str(x), str(y)):
                    time.sleep(3)
                    if category_grid_is_visible(target):
                        result["opened"] = target
                        break
                    break
            proof = Image.new("RGB", (before.width, before.height * 2), "white")
            proof.paste(before, (0, 0))
            proof.paste(recent, (0, before.height))
            proof.save(probe_file.with_suffix(".png"))
            probe_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"- Category opened from the newly revealed tabs: {result['opened']}", flush=True)
            raise SystemExit(0 if result["opened"] else 1)

        def verify_cards(listing_nodes, *, card_bounds=None):
            page_candidates = set()
            category_seen = set()
            skipped_badges = 0
            for node in listing_nodes:
                badge = discount_badge.fullmatch(caption(node).translate(normalized_digits))
                if not badge:
                    continue
                percent = int(next(group for group in badge.groups() if group is not None))
                ancestor = node
                paired = False
                for depth in range(6):
                    ancestor = node_parents.get(ancestor)
                    if ancestor is None:
                        break
                    cluster = visible_labels(list(ancestor.iter("node")))
                    if len(cluster) > 12:
                        break
                    if sum(bool(discount_badge.fullmatch(label.translate(normalized_digits)))
                           for label in cluster) != 1:
                        continue
                    pair = text_price_pair(prices_in(cluster), percent)
                    if not pair:
                        continue
                    names = [label for label in cluster if len(label) >= 4
                             and not discount_badge.fullmatch(label.translate(normalized_digits))
                             and not discount_title_exclusions.search(label)
                             and re.search(r"[A-Za-z\u0600-\u06ff]{3}", label)
                             and not re.fullmatch(r"\d+\s*(?:ml|kg|g|pc|غ|مل)", label, re.I)]
                    if len(names) != 1:
                        continue
                    item = (names[0], *pair, percent, any(first_order_pattern.search(label) for label in cluster))
                    category_seen.add(item)
                    if minimum_discount <= percent <= 99 and not item[4]:
                        page_candidates.add(item)
                        if card_bounds is not None:
                            box = [int(value) for value in re.findall(r"\d+", ancestor.get("bounds", ""))]
                            if len(box) == 4:
                                card_bounds[item] = tuple(box)
                    paired = True
                    break
                if minimum_discount <= percent <= 99 and not paired:
                    skipped_badges += 1
            return category_seen, page_candidates, skipped_badges

        def grid_columns(screen):
            # The aisle can switch layouts on the same tab. Measure white vertical gutters.
            w,h = screen.size
            px = screen.load()
            def ink(x):
                return sum(min(px[x,y][:3]) < 252 for y in range(h*185//640,h*530//640,max(1,h//320)))
            mid = ink(w//2)
            thirds = (ink(w//3)+ink(w*2//3))/2
            return 2 if mid+12 < thirds and mid < .58*thirds else 3

        def colored_discount_badges(image, column, columns=3):
            width, height = image.size
            left, right = column * width // columns, (column + 1) * width // columns
            span = right - left
            pixels = image.load()
            blocks = []
            reach = span * 36 // 100
            for edge in (left, right - reach):
                active = []
                for y in range(height * 170 // 640, height * 548 // 640 + 1):
                    colored = [
                        x for x in range(edge, edge + reach)
                        if y < height * 548 // 640
                        and (p := pixels[x, y])[0] >= 175
                        and p[0] >= p[1] + 66 and p[0] >= p[2] + 72 and p[1] < 155
                    ]
                    if len(colored) >= max(8, span * 11 // 100):
                        active.append((y, min(colored), max(colored)))
                    elif active and (y - active[-1][0] > 2 or y == height * 548 // 640):
                        badge_height = active[-1][0] - active[0][0] + 1
                        if span * 14 // 100 <= badge_height <= span * 44 // 100:
                            blocks.append((min(item[1] for item in active), active[0][0],
                                           max(item[2] for item in active) + 1, active[-1][0] + 1))
                        active = []
            return (left, right), sorted(blocks, key=lambda bounds: bounds[1])

        def title_line(value):
            value = " ".join(value.translate(normalized_digits).replace("\u200f","").replace("\u200e","").split()).strip(" .…|»«<>")
            if (not value or first_order_pattern.search(value) or discount_title_exclusions.search(value)
                    or re.search(r"خصم|[٪%]|العرض ينتهي|ينتهي اليوم|عرض خاص|عروض الكومبو|وفر الآن|(?:14|30)\s*(?:يوم|days?)|(?:أقل|اقل|آقل)\s+(?:سعر|[a-z]{2,4})|(?:day|days?)\s+(?:low|lowest)|deal ends|flash sale|special offer|كوبون|أضف للسلة|توصيل مجاني|إضافة للسلة|نفد المخزون",value,re.I)
                    or re.fullmatch(r"[\d\s.,×x-]+(?:مل|جرام|غرام(?:ًا|ا)?|جم|حبة|كجم|لتر|غ|kg|g|ml|l|pcs?)?",value,re.I)):
                return ""
            return value if re.search(r"[^\W\d_]{2}",value) else ""

        def title_mask(tile):
            # Only dark, neutral ink. Red offer chips, faded quantities and colored stock labels stay white.
            from PIL import ImageChops
            r,g,b = tile.convert("RGB").split()
            hi = ImageChops.lighter(ImageChops.lighter(r,g),b)
            lo = ImageChops.darker(ImageChops.darker(r,g),b)
            tint = ImageChops.subtract(hi,lo).point(lambda p: 255 if p>32 else 0)
            return ImageChops.lighter(hi.point(lambda p: min(255,max(0,(p-75)*4))), tint)

        def isolated_title(image, left, right, badge_top, stop):
            from PIL import ImageOps
            span = right-left
            top = badge_top+round(span*(1.075 if span>image.width*.4 else 1.135))
            bottom = min(stop,badge_top+round(span*(1.39 if span>image.width*.4 else 1.91)),image.height*541//640)
            if bottom-top < span*.09:
                return []
            mask = title_mask(image.crop((left+span//55,top,right-span//55,bottom)))
            ink = ImageOps.invert(mask).point(lambda p: 255 if p>100 else 0)
            runs = []
            for y in range(ink.height):
                if ink.crop((0,y,ink.width,y+1)).histogram()[255] < max(2,span//100):
                    continue
                if not runs or y-runs[-1][1] > span*.036:
                    runs.append([y,y])
                else:
                    runs[-1][1]=y
            lines = []
            for first,last in runs:
                if last-first < span*.043:
                    continue
                if lines and first-lines[-1][1] > span*.145:
                    break
                lines.append((first,last))
                if len(lines)==3:
                    break
            if not lines:
                return []
            crop = ImageOps.expand(mask.crop((0,max(0,lines[0][0]-3),mask.width,min(mask.height,lines[-1][1]+4))),border=9,fill=255)
            import csv
            votes = []
            for scale,lang in ((2,"ara" if arabic_catalog else "eng"),(1,"ara+eng" if arabic_catalog else "eng"),(2,"ara+eng" if arabic_catalog else "eng")):
                buf=io.BytesIO()
                crop.resize((crop.width*scale,crop.height*scale),Image.Resampling.LANCZOS).save(buf,format="PNG")
                raw = recognize_card_bitmap(buf.getvalue(),lang,6,"")
                if raw is None:
                    raw = subprocess.run(["tesseract","stdin","stdout","--psm","6","-l",lang,"tsv"],
                                         input=buf.getvalue(),capture_output=True,check=True,timeout=6,
                                         env={**os.environ,"OMP_THREAD_LIMIT":"1"}).stdout.decode(errors="replace")
                if not raw:
                    continue
                grouped = {}
                for word in csv.DictReader(io.StringIO(raw),delimiter="\t"):
                    if word["level"]=="5" and word["text"].strip():
                        grouped.setdefault((word["block_num"],word["par_num"],word["line_num"]),[]).append(word["text"])
                label = " ".join(filter(None,(title_line(" ".join(row)) for row in grouped.values())))
                if len(arabic_tab_key(label))>=4:
                    votes.append(label)
                if len(votes)>1 and arabic_tab_key(votes[0])==arabic_tab_key(votes[1]):
                    break
            return votes

        def listing_title(nodes, box):
            x,y,right,bottom = box
            span = right-x
            found = {}
            for n in nodes:
                rect = list(map(int,re.findall(r"\d+",n.get("bounds",""))))
                if len(rect)!=4:
                    continue
                l,t,r,b = rect
                if l<x-4 or r>right+4 or t<y+span*1.11 or b>bottom+4 or b<=t:
                    continue
                label = title_line(caption(n))
                if len(arabic_tab_key(label))>=4 and not re.search(r"\d+[.٫]\d{2}|ريال|SAR",label,re.I):
                    found[label]=t
            return next(iter(found)) if len(found)==1 else None

        def parse_badge_card_lines(lines, span, percent, *, displayed_pair=None):
            price = re.compile(r"(?<![\d.])\d{1,4}\.\d{2}(?![\d.])")
            pairs = [(y, text, price.findall(text)) for y, text in lines if 0 <= y <= span * 0.55]
            anchor = next((i for i, (_, _, values) in enumerate(pairs) if values), None)
            if displayed_pair is not None:
                pair = displayed_pair
                price_y = pairs[anchor][0] if anchor is not None else span * 0.20
            else:
                if anchor is None:
                    return None
                price_y, _, values = pairs[anchor]
                values = list(values)
                for y, _, row_values in pairs[anchor + 1:]:
                    if y - price_y > span * 0.063:
                        break
                    values.extend(row_values)
                pair = text_price_pair([Decimal(value) for value in values], percent)
                if not pair:
                    return None
            names = []
            first_order = False
            for y, label in lines:
                if y <= price_y + span * 0.063:
                    continue
                if y - price_y > span * 0.83:
                    break
                if first_order_pattern.search(label):
                    first_order = True
                    continue
                if price.search(label) or re.search(r"[%٪]", label):
                    break
                if discount_title_exclusions.search(label) or re.match(r"^[\d\W]+(?:pcs?|kg|mg|g|ml|قطعة|غ|جرام)?\s*$", label, re.I):
                    if names:
                        break
                    continue
                if re.search(r"[A-Za-z\u0621-\u064a]{3}", label):
                    names.append(label.strip(" .…|"))
                if len(names) >= 2:
                    break
            if names:
                return (" ".join(names), *pair, percent, first_order)
            return None

        def discount_badge_tile(screen, bounds, *, lower=False):
            from PIL import ImageOps
            x0, y0, x1, y1 = bounds
            middle = y0 + (y1 - y0) * 47 // 100
            top, bottom = (middle, y1 - 2) if lower else (y0 + 3, middle)
            tile = screen.crop((x0 + 1, top, x1, bottom)).convert("L")
            return ImageOps.expand(tile.point(lambda value: 0 if value > 208 else 255), border=4, fill=255)

        def visible_first_order_chip(screen, left, right, badge_y):
            span = right - left
            pixels = screen.load()
            tinted_rows = 0
            for y in range(badge_y + int(span * 1.10),
                           min(screen.height, badge_y + int(span * 1.60))):
                warm = 0
                for x in range(left + 5, right - 5):
                    red, green, blue = pixels[x, y]
                    if (red >= 245 and 218 <= green <= 246 and 215 <= blue <= 245
                            and 7 <= red - green <= 35 and 1 <= green - blue <= 22):
                        warm += 1
                tinted_rows = tinted_rows + 1 if warm >= span * .45 else 0
                if tinted_rows >= 5:
                    return True
            return False

        def card_analysis_image(image):
            if image.width <= 320:
                return image
            return image.resize((320, round(image.height * 320 / image.width)), Image.Resampling.BOX)

        card_ocr_process = None
        from threading import Lock
        card_ocr_lock = Lock()

        def recognize_card_bitmap(bitmap, lang, mode, whitelist):
            if not full_queue_scan:
                return None
            from base64 import b64encode
            global card_ocr_process
            request = {"image": b64encode(bitmap).decode(), "lang": lang, "mode": str(mode), "whitelist": whitelist}
            with card_ocr_lock:
                if card_ocr_process is None or card_ocr_process.poll() is not None:
                    script = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-card-ocr" / "reader.cjs"
                    card_ocr_process = subprocess.Popen(
                        ["node", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        text=True, encoding="utf-8",
                    )
                try:
                    card_ocr_process.stdin.write(json.dumps(request) + "\n")
                    card_ocr_process.stdin.flush()
                    response = card_ocr_process.stdout.readline()
                    if response:
                        return json.loads(response)
                except (OSError, ValueError) as error:
                    raise RuntimeError("Verified card OCR stopped responding") from error
                raise RuntimeError("Verified card OCR stopped responding")

        def full_card_bottom(screen, left, right, badge_top, next_badge):
            span = right - left
            footer = screen.height * 541 // 640
            if span > screen.width*.4:
                stop = min(next_badge-2,badge_top+round(span*1.47),footer)
                return stop if stop >= badge_top+round(span*1.32) else None
            expected = badge_top + span * 220 // 100
            stop = min(next_badge - 2, expected)
            # A pale thumbnail immediately below the text marks the next card.
            pixels = screen.load()
            pale_rows = 0
            for y in range(badge_top + span * 172 // 100, min(stop, footer)):
                pale = sum(
                    222 <= min(pixels[x, y]) <= 250 and max(pixels[x, y]) - min(pixels[x, y]) <= 14
                    for x in range(left + span // 8, right - span // 8)
                )
                pale_rows = pale_rows + 1 if pale >= span * .55 else 0
                if pale_rows >= 3:
                    return y - 2
            # Keep the weight line without the next row. Short cards often end before the floating banner.
            if stop > footer:
                if footer < badge_top + span * 198 // 100:
                    return None
                gap = 0
                for y in range(footer-1,badge_top + span * 197 // 100,-1):
                    blank = all(min(pixels[x,y]) > 228 for x in range(left+5,right-5,2))
                    gap = gap+1 if blank else 0
                    if gap >= max(4,span//40):
                        return y+gap
                return None
            return stop

        def read_colored_card_offers(capture, *, card_bounds=None, followup=None, rejections=None):
            import csv
            from collections import Counter
            from concurrent.futures import ThreadPoolExecutor

            def recognize(tile, scale, page_mode, *, numeric=None):
                enlarged = tile.resize((tile.width * scale, tile.height * scale), Image.Resampling.LANCZOS)
                source = io.BytesIO()
                enlarged.save(source, format="PNG")
                lang = "eng" if numeric or not arabic_catalog else "ara+eng"
                cmd = ["tesseract", "stdin", "stdout", "--psm", str(page_mode), "-l", lang, "tsv"]
                whitelist = ("0123456789%" if numeric == "badge" else "0123456789.") if numeric else ""
                bitmap = source.getvalue()
                tsv = recognize_card_bitmap(bitmap, lang, page_mode, whitelist)
                if tsv is None:
                    if whitelist:
                        cmd[-1:-1] = ["-c", f"tessedit_char_whitelist={whitelist}"]
                    result = subprocess.run(cmd, input=bitmap, capture_output=True, timeout=5, check=True,
                                            env={**os.environ, "OMP_THREAD_LIMIT": "1"})
                    tsv = result.stdout.decode(errors="replace")
                pairs = {}
                for word in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
                    token = word["text"].translate(normalized_digits)
                    if word["level"] != "5" or not token:
                        continue
                    if not numeric and float(word["conf"]) < 44 and not re.fullmatch(r"[#﷼⃁]+\d{1,4}\.\d{2}", token):
                        continue
                    key = tuple(word[part] for part in ("block_num", "par_num", "line_num"))
                    row = pairs.setdefault(key, [int(word["top"]) / scale, []])
                    row[0] = min(row[0], int(word["top"]) / scale)
                    row[1].append(token)
                return sorted((y, " ".join(words).strip("\u200e\u200f\u2066\u2067\u2068\u2069"))
                              for y, words in pairs.values())

            def choose_visible_price_pair(observations):
                votes = Counter(pair for pair in observations if pair)
                if len(votes) == 1:
                    pair, votes_for = next(iter(votes.items()))
                    if votes_for >= 2:
                        return pair
                return None

            def numeric_prices(tile, scale, count):
                text = "".join(line for _, line in recognize(tile, scale, 7, numeric="price"))
                values = re.findall(r"\d{1,4}\.\d{2}", text)
                return [Decimal(value) for value in values] if len(values) == count else []

            def split_native_pair(image,box,percent):
                # Strike-through can hide the decimal point. Require two reads per region;
                # exact decimals must also be present on the native detail page before delivery.
                from PIL import ImageOps
                tile = image.crop(box)
                px = tile.load()
                red = [x for x in range(tile.width) if any(
                    (p:=px[x,y])[0]>170 and p[0]-p[1]>55 and p[0]-p[2]>55 for y in range(tile.height))]
                if not red:
                    return None
                start,end=min(red),max(red)+1
                if start>tile.width-end:
                    old = tile.crop((0,0,start,tile.height))
                else:
                    old = tile.crop((end,0,tile.width,tile.height))
                if old.width<tile.width*.14:
                    return None
                now = tile.crop((start,0,end,tile.height))
                def amount(part,previous):
                    tile2 = ImageOps.expand(ImageOps.autocontrast(part.convert("L")),border=9,fill=255)
                    votes=Counter()
                    for scale in (1,3,2):
                        raw = "".join(label for _,label in recognize(tile2,scale,7,numeric="price")).strip()
                        if previous and re.fullmatch(r"\d{3,6}",raw):
                            raw=raw[:-2]+"."+raw[-2:]
                        if re.fullmatch(r"\d{1,4}\.\d{2}",raw):
                            votes[Decimal(raw)]+=1
                            if votes[Decimal(raw)]>=2:
                                return Decimal(raw)
                    return None
                current=amount(now,False)
                previous=amount(old,True) if current else None
                if not previous or previous<=current:
                    return None
                rate=(previous-current)*100/previous
                if percent is None:
                    percent=int(rate+Decimal("0.5"))
                if not minimum_discount<=percent<=99 or abs(rate-percent)>1:
                    return None
                return (str(current),str(previous)),percent

            def separated_current_price(band):
                from PIL import ImageOps

                groups = []
                for y in range(band.height):
                    red = [x for x in range(band.width)
                           if (pixel := band.getpixel((x, y)))[0] >= 170
                           and pixel[0] >= pixel[1] + 50 and pixel[0] >= pixel[2] + 55]
                    if len(red) < max(5, band.width // 18):
                        continue
                    if not groups or y > groups[-1][-1][0] + 1:
                        groups.append([])
                    groups[-1].append((y, min(red), max(red)))
                if not groups:
                    return None
                group = max(groups, key=len)
                left = max(0, min(row[1] for row in group) - 2)
                right = min(band.width, max(row[2] for row in group) + 3)
                top = max(0, group[0][0] - 3)
                bottom = min(band.height, group[-1][0] + 4)
                tile = ImageOps.expand(band.crop((left, top, right, bottom)).convert("L"), border=4, fill=255)
                first, second = (numeric_prices(tile, scale, 1) for scale in (3, 6))
                return first[0] if first and first == second else None

            def independent_old_price(band, current):
                gray = band.convert("L")
                gray.putdata([
                    255 if r >= 145 and r >= g + 25 and r >= b + 25 else intensity
                    for (r, g, b), intensity in zip(band.getdata(), gray.getdata())
                ])
                options = Counter()
                for scale in (3, 5, 6):
                    values = numeric_prices(gray, scale, 1)
                    if values and values[0] > current:
                        options[values[0]] += 1
                if len(options) == 1:
                    previous, votes = next(iter(options.items()))
                    if votes >= 2:
                        return previous
                return None

            def same_item_in_followup(screen, bounds):
                if not followup:
                    return None
                try:
                    with Image.open(io.BytesIO(followup)) as image:
                        repeated = card_analysis_image(image.convert("RGB"))
                    if repeated.size == screen.size and repeated.crop(bounds).tobytes() == screen.crop(bounds).tobytes():
                        return repeated
                except OSError:
                    pass
                return None

            with Image.open(io.BytesIO(capture)) as shot:
                columns = grid_columns(card_analysis_image(shot.convert("RGB")))
            def inspect_column(column):
                with Image.open(io.BytesIO(capture)) as original:
                    source_width, source_height = original.size
                    native_screen = original.convert("RGB")
                    screen = card_analysis_image(native_screen)
                (left, right), badges = colored_discount_badges(screen, column, columns)
                span = right - left
                checked = {}
                rejected = Counter()
                for x0, y0, x1, y1 in badges:
                    if columns==2 and min(x0-left,right-x1)>span*.09:
                        continue
                    if visible_first_order_chip(screen, left, right, y0):
                        rejected["first_order_or_special_chip"] += 1
                        continue
                    percent = None
                    for lower in (False, True):
                        badge = discount_badge_tile(screen, (x0, y0, x1, y1), lower=lower)
                        discounts = []
                        for scale in (4, 5):
                            words = " ".join(line for _, line in recognize(badge, scale, 7, numeric="badge"))
                            match = re.search(r"(?<!\d)(\d{1,2})\s*[%٪]|[%٪]\s*(\d{1,2})(?!\d)", words)
                            if match:
                                discounts.append(int(next(value for value in match.groups() if value)))
                        if len(discounts) == 2 and discounts[0] == discounts[1]:
                            percent = discounts[0]
                            break
                    if percent is not None and percent < minimum_discount:
                        rejected["badge_below_threshold"] += 1
                        continue
                    stop_y = next((badge[1] for badge in badges if badge[1] > y0 + span * 1.25),
                                  screen.height * 557 // 640)
                    text_top = y0 + int(span * 0.78)
                    text_bottom = min(stop_y, y0 + int(span * 2.05))
                    if text_bottom - text_top < span * 0.35:
                        continue
                    region = screen.crop((left, text_top, right, text_bottom)).convert("L")
                    price_box = (left, y0 + int(span * .91), right, y0 + int(span * 1.16))
                    if columns==2:
                        price_box = (left+span//4 if arabic_catalog else left,y0+round(span*.94),
                                     right if arabic_catalog else right-span//4,y0+round(span*1.08))
                    price_band = screen.crop(price_box)
                    body_cache = {}
                    def body_lines(scale):
                        if scale not in body_cache:
                            body_cache[scale] = recognize(region, scale, 11)
                        return body_cache[scale]

                    split_cache=[]
                    def split_prices():
                        if not split_cache:
                            sx=source_width/screen.width
                            sy=source_height/screen.height
                            box=(round(left*sx),round((y0+round(span*.92))*sy),
                                 round(right*sx),round((y0+round(span*1.09))*sy))
                            split_cache.append(split_native_pair(native_screen,box,percent) if direct_scan else None)
                        return split_cache[0]

                    if percent is None:
                        current = separated_current_price(price_band)
                        previous = independent_old_price(price_band, current) if current else None
                        if previous is not None:
                            rate = (previous - current) * 100 / previous
                            inferred = int(rate + Decimal("0.5"))
                            full_band_reads = [numeric_prices(price_band.convert("L"), scale, 2) for scale in (3, 5, 6)]
                            if sum(sorted(read) == [current, previous] for read in full_band_reads) >= 2:
                                percent = inferred
                        if percent is None:
                            fallback=split_prices()
                            if not fallback:
                                rejected["badge_unreadable_and_prices_unconfirmed"] += 1
                                continue
                            percent=fallback[1]
                        if percent < minimum_discount:
                            rejected["calculated_discount_below_threshold"] += 1
                            continue

                    price_reads = [text_price_pair(numeric_prices(price_band.convert("L"), scale, 2), percent)
                                   for scale in (3, 6)]
                    displayed_pair = choose_visible_price_pair(price_reads)
                    if displayed_pair is None:
                        price_reads.extend(text_price_pair(numeric_prices(price_band.convert("L"), scale, 2), percent)
                                           for scale in (4, 5))
                        displayed_pair = choose_visible_price_pair(price_reads)
                    if displayed_pair is None:
                        current = separated_current_price(price_band)
                        if current:
                            original_votes = Counter()
                            for scale in (3, 4, 5, 6):
                                possible = set()
                                for y, label in body_lines(scale):
                                    if not span * .10 <= y <= span * .44:
                                        continue
                                    for word in re.findall(r"\d{1,4}\.\d{2}", label):
                                        previous = Decimal(word)
                                        if previous > current:
                                            pair = text_price_pair([current, previous], percent)
                                            if pair in price_reads:
                                                possible.add(pair)
                                if len(possible) == 1:
                                    original_votes.update(possible)
                            if len(original_votes) == 1:
                                pair, votes = next(iter(original_votes.items()))
                                if votes >= 2:
                                    displayed_pair = pair
                    if displayed_pair is None:
                        current = separated_current_price(price_band)
                        previous = independent_old_price(price_band, current) if current else None
                        if previous is not None:
                            pair = text_price_pair([current, previous], percent)
                            if pair in price_reads:
                                displayed_pair = pair
                    if displayed_pair is None:
                        identity_box = (left + span // 6, y0 + span // 7,
                                        right - span // 4, y0 + span * 2 // 3)
                        second_frame = same_item_in_followup(screen, identity_box)
                        if second_frame is not None:
                            if visible_first_order_chip(second_frame, left, right, y0):
                                rejected["first_order_or_special_chip"] += 1
                                continue
                            repeated_price = second_frame.crop(price_box).convert("L")
                            repeated_reads = [text_price_pair(numeric_prices(repeated_price, scale, 2), percent)
                                              for scale in (3, 6)]
                            repeated_pair = choose_visible_price_pair(repeated_reads)
                            if repeated_pair in price_reads:
                                displayed_pair = repeated_pair
                    if not displayed_pair or not displayed_pair[1]:
                        fallback=split_prices()
                        if fallback:
                            displayed_pair,percent=fallback
                    if displayed_pair is None or not displayed_pair[1]:
                        rejected["displayed_prices_unconfirmed"] += 1
                        continue

                    if any(first_order_pattern.search(label) for scale in (3,4) for _,label in body_lines(scale)):
                        rejected["first_order_label"] += 1
                        continue
                    votes = isolated_title(native_screen,left*source_width//screen.width,
                                           right*source_width//screen.width,y0*source_height//screen.height,
                                           stop_y*source_height//screen.height)
                    counts = Counter(map(arabic_tab_key,votes))
                    verified_name = max(votes,key=lambda name:(counts[arabic_tab_key(name)],len(name)),default=None)
                    if not verified_name:
                        rejected["product_name_unconfirmed"] += 1
                        continue
                    offer = (verified_name, *displayed_pair, percent, False)
                    photo_top = max(screen.height * 145 // 640, y0 - max(2, span // 45))
                    photo_bottom = full_card_bottom(screen, left, right, y0, stop_y)
                    if photo_bottom is None:
                        rejected["card_bottom_covered"] += 1
                    checked[offer] = None if photo_bottom is None else (
                        left * source_width // screen.width, photo_top * source_height // screen.height,
                        right * source_width // screen.width, photo_bottom * source_height // screen.height,
                    )
                return checked, rejected

            try:
                checked = {}
                with ThreadPoolExecutor(max_workers=3) as workers:
                    for column_offers, reasons in workers.map(inspect_column, range(columns)):
                        checked.update(column_offers)
                        if rejections is not None:
                            for reason, count in reasons.items():
                                rejections[reason] = rejections.get(reason, 0) + count
                if card_bounds is not None:
                    card_bounds.update({offer: bounds for offer, bounds in checked.items() if bounds})
                return set(checked)
            except (OSError, subprocess.SubprocessError, ValueError):
                if rejections is not None:
                    rejections["ocr_error"] = rejections.get("ocr_error", 0) + 1
                return set()

        def confirm_visible_ocr_offers(capture, *, card_bounds=None):
            import csv
            from concurrent.futures import ThreadPoolExecutor

            def inspect_column(column):
                with Image.open(io.BytesIO(capture)) as image:
                    width, height = image.size
                    left, right = column * width // 3, (column + 1) * width // 3
                    top, bottom = height * 174 // 640, height * 586 // 640
                    tile = image.crop((left, top, right, bottom)).convert("L")
                transcripts = []
                for scale in (3, 4):
                    enlarged = tile.resize((tile.width * scale, tile.height * scale), Image.Resampling.LANCZOS)
                    bitmap = io.BytesIO()
                    enlarged.save(bitmap, format="PNG")
                    result = subprocess.run(
                        ["tesseract", "stdin", "stdout", "--psm", "11", "-l", "ara+eng" if arabic_catalog else "eng", "tsv"],
                        input=bitmap.getvalue(), capture_output=True, timeout=5, check=True,
                        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                    )
                    lines = {}
                    for word in csv.DictReader(io.StringIO(result.stdout.decode(errors="replace")), delimiter="\t"):
                        if word["level"] != "5" or not word["text"] or float(word["conf"]) < 55:
                            continue
                        identity = tuple(word[key] for key in ("block_num", "par_num", "line_num"))
                        top, labels = lines.setdefault(identity, (int(word["top"]) // scale, []))
                        labels.append(word["text"].translate(normalized_digits))
                    labels = sorted((top, " ".join(words).strip("\u200e\u200f\u2066\u2067\u2068\u2069"))
                                    for top, words in lines.values())
                    offers = {}
                    for index, (y, label) in enumerate(labels):
                        price_strings = re.findall(r"(?<![\d.])\d{1,4}\.\d{2}(?![\d.])", label)
                        if not price_strings:
                            continue
                        # Require the discount close to this price, in this column, with
                        # no intervening price, title or checkout/marketing banner.
                        region = [(y, label)]
                        for yy, line in reversed(labels[max(0, index - 2):index]):
                            if y - yy > tile.height * 0.075 or re.search(r"\d+\.\d{2}", line):
                                break
                            region.append((yy, line))
                        matches = []
                        for yy, line in region:
                            discount = re.search(
                                rf"(?:(?<!\d)({high_discount_number})\s*[%٪]\s*(?:off\b|خصم)|"
                                rf"(?:خصم\s*[%٪]?|[-−])\s*({high_discount_number})\s*[%٪])",
                                line, re.I,
                            )
                            if discount and not discount_title_exclusions.search(line):
                                percent = int(next(group for group in discount.groups() if group))
                                if percent >= minimum_discount:
                                    matches.append(percent)
                        if len(matches) != 1:
                            continue
                        pair = text_price_pair([Decimal(price) for price in price_strings], matches[0])
                        if not pair:
                            continue
                        for yy, name in labels[index + 1:index + 4]:
                            if yy - y > tile.height * 0.095 or re.search(r"[٪%]|\d+\.\d{2}", name):
                                break
                            if not discount_title_exclusions.search(name) and re.search(r"[A-Za-z\u0621-\u064a]{4}", name):
                                prefix = " ".join(line for _, line in labels[index:index + 4])
                                offer = (name.strip(" .…|"), *pair, matches[0], bool(first_order_pattern.search(prefix)))
                                offers[offer] = (left, max(top, top + y - (right-left)),
                                                 right, min(bottom, top + yy + (right-left) // 5))
                                break
                    transcripts.append(offers)
                return {offer: transcripts[0][offer] for offer in transcripts[0].keys() & transcripts[1].keys()}

            try:
                checked = {}
                with ThreadPoolExecutor(max_workers=3) as workers:
                    for column_offers in workers.map(inspect_column, range(3)):
                        checked.update(column_offers)
                if card_bounds is not None:
                    card_bounds.update(checked)
                return set(checked)
            except (OSError, subprocess.SubprocessError, ValueError):
                return set()

        def official_product_share(labels):
            from urllib.parse import parse_qs, urlsplit
            for label in labels:
                for value in re.findall(r"https://[^\s<>'\"\u200e\u200f]+", label):
                    value = value.rstrip(".,؛…)")
                    parsed = urlsplit(value)
                    host = (parsed.hostname or "").lower()
                    if host not in {"mykeeta.com", "keeta.com", "keeta-global.com"} and not host.endswith((".mykeeta.com", ".keeta.com", ".keeta-global.com")):
                        continue
                    if parsed.username or parsed.password:
                        continue
                    ids = parse_qs(parsed.query)
                    if host == "m.keeta-global.com" and parsed.path == "/marketing/applaunch/index.html":
                        embedded = urlsplit(ids.get("inner_url", [""])[0])
                        embedded_params = parse_qs(embedded.query)
                        if (embedded.scheme == "sailorc" and embedded.hostname == "www.keeta-global.com"
                                and embedded.path == "/marketTransfer/osg/machpro"
                                and embedded_params.get("mach_bundle_name") == ["mach_pro_osg_sku_detail"]):
                            ids = embedded_params
                    for key in ("productId", "product_id", "skuId", "sku_id"):
                        field = ids.get(key, [])
                        if len(field) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{5,48}", field[0]):
                            return value, ("sku:" if key.lower().startswith("sku") else "product:") + field[0]
                    return value, None
            return None, None

        def native_product_details(nodes, offer):
            from difflib import SequenceMatcher
            labels = visible_labels(nodes)
            normalized = [label.translate(normalized_digits) for label in labels]
            prices = {Decimal(match) for line in normalized
                      for match in re.findall(r"(?<![\d.])\d{1,4}\.\d{2}(?![\d.])", line)}
            expected = arabic_tab_key(offer[0])
            if len(expected)<4 or not {Decimal(offer[1]),Decimal(offer[2])} <= prices:
                return None
            if not any(re.search(r"أضف إلى السلة|إضافة إلى السلة|أضف للسلة|اضف الى السلة|add to cart|add to basket",x,re.I) for x in labels):
                return None
            titles = []
            for label in labels:
                if len(label)>240 or "…" in label or "..." in label or re.search(r"https?://",label,re.I):
                    continue
                key = arabic_tab_key(title_line(label))
                if len(key)<4:
                    continue
                similarity = SequenceMatcher(None,expected,key).ratio()
                if len(expected)>=8 and len(key)>len(expected):
                    similarity = max(similarity,SequenceMatcher(None,expected,key[:len(expected)]).ratio())
                if key==expected or (len(expected)>=6 and similarity>=.82):
                    titles.append((similarity,len(key),label))
            if not titles:
                return None
            title = max(titles)[2]
            quantity = re.compile(r"(?<![\d.])(?:\d+\s*[×x]\s*)?\d+(?:[.,]\d+)?\s*(?:مل(?:ليلتر)?|مليلتر|لتر|جرام|غرام|جم|كجم|كيلو(?:جرام)?|ملغ|غ|قطعة|ml|kg|g|mg|l)(?![A-Za-z\u0621-\u064a])", re.I)
            def parse_size(text):
                return " ".join(quantity.search(text.translate(normalized_digits)).group().split()) if quantity.search(text.translate(normalized_digits)) else None
            size = parse_size(title)
            if not size:
                selected_sizes = {parse_size(caption(node)) for node in nodes if node.get("selected") == "true"}
                selected_sizes.discard(None)
                listed_sizes = {line for line in normalized if quantity.fullmatch(line)}
                if len(selected_sizes) == 1:
                    size = next(iter(selected_sizes))
                elif not selected_sizes and len(listed_sizes) == 1:
                    size = next(iter(listed_sizes))
            link, product_id = official_product_share(labels)
            if not product_id:
                for line in normalized:
                    explicit = re.fullmatch(r"(?:SKU|product\s*(?:ID|code)|رمز المنتج|رقم المنتج)\s*[:#\-]?\s*([A-Za-z0-9_-]{5,48})", line, re.I)
                    if explicit:
                        product_id = "sku:" + explicit[1] if line.upper().startswith("SKU") else "product:" + explicit[1]
                        break
            return {"name": title, "size": size, "product_id": product_id, "share_link": link}

        def detail_share_icon(capture):
            with Image.open(io.BytesIO(capture)) as shot:
                width, height = shot.size
                screen = card_analysis_image(shot.convert("L"))
                if screen.size != (320, 640):
                    return None
            template = (
                "0000000000000000", "0000000000000000", "0000000000000000",
                "0000111001110000", "0001111001111000", "0001111000011000",
                "0001111100011000", "0000001100011000", "0000000000011000",
                "0001100000011000", "0001100000011000", "0001111111111000",
                "0000111111110000", "0000000000000000", "0000000000000000", "0000000000000000",
            )
            reference = [value == "1" for row in template for value in row]
            for left, mirrored in ((98, False), (194, True)):
                patch = screen.crop((left, 34, left + 28, 62)).resize((16, 16), Image.Resampling.BOX)
                if mirrored:
                    patch = patch.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                pixels = [value < 210 for value in patch.getdata()]
                if sum(a != b for a, b in zip(reference, pixels)) <= 16:
                    return (left + 14) * width // 320, 48 * height // 640
            return None

        def tap_node_center(node):
            bounds = [int(value) for value in re.findall(r"\d+", node.get("bounds", ""))]
            if len(bounds) != 4 or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                return False
            return try_android_input("tap", str((bounds[0] + bounds[2]) // 2), str((bounds[1] + bounds[3]) // 2))

        def detail_copy_icon(capture):
            if not capture:
                return None
            with Image.open(io.BytesIO(capture)) as shot:
                screen = shot.convert("L").resize((960, 1920), Image.Resampling.BOX)
                width, height = shot.size
            template = (
                "0000000000000000", "0000000000000000", "0000000001111000", "0000000011111100",
                "0000000111001100", "0000001110001100", "0000001110001100", "0000001011011000",
                "0001101101000000", "0011100101000000", "0011000011000000", "0011000110000000",
                "0011111100000000", "0001111000000000", "0000000000000000", "0000000000000000",
            )
            reference = [value == "1" for row in template for value in row]
            for x in (829, 131):
                for y in (1576, 1540, 1612):
                    if screen.getpixel((x, y + 190)) < 245:
                        continue
                    patch = screen.crop((x - 54, y - 54, x + 54, y + 54)).resize((16, 16), Image.Resampling.BOX)
                    if sum(expected != (value < 180) for expected, value in zip(reference, patch.getdata())) <= 16:
                        return x * width // 960, y * height // 1920
            return None

        def catalog_clip(mode, term=""):
            from base64 import urlsafe_b64encode
            if mode not in ("clear", "product", "query"):
                raise ValueError("Invalid clipboard action")
            package = "local.catalog.clip"
            def device(*args):
                return subprocess.run(["adb", *args], timeout=8, capture_output=True, check=False)
            if device("shell", "run-as", package, "rm", "-f", "files/result").returncode:
                return ""
            command = ["shell", "am", "start", "-n", package + "/.CatalogClip", "--es", "mode", mode]
            if mode == "query":
                command += ["--es", "term", urlsafe_b64encode(term.encode()).decode()]
            if device(*command).returncode:
                return ""
            for _ in range(20):
                time.sleep(.15)
                data = device("exec-out", "run-as", package, "cat", "files/result")
                value = data.stdout.decode("utf-8", errors="replace").strip()
                if data.returncode or not value:
                    continue
                if mode == "product":
                    if "https://" not in value and value != "empty":
                        continue
                elif value != {"query": "ready", "clear": "cleared"}[mode]:
                    continue
                if foreground_is_keeta() is True:
                    return value
            return ""

        def read_copied_product_link(category):
            return official_product_share([catalog_clip("product")])

        def inspect_product_share(nodes, category, reopened_chooser=None):
            if not reopened_chooser and catalog_clip("clear") != "cleared":
                return None, None, False, False
            if reopened_chooser:
                chooser = reopened_chooser
            else:
                chooser = None
            time.sleep(1.5)
            share = next((node for node in nodes if re.fullmatch(
                r"share(?: product| item)?|مشاركة(?: المنتج)?", caption(node), re.I)
                or re.fullmatch(r"(?:btn_|iv_|ic_|product_)?share(?:_button|_icon|_layout)?",
                                node.get("resource-id", "").rsplit("/", 1)[-1], re.I)), None)
            opened = bool(chooser or (share and tap_node_center(share)))
            if not opened and (product_link_probe or sku_alert_scan):
                position = detail_share_icon(capture_scan_screen(timeout=6))
                if position:
                    opened = try_android_input("tap", *map(str, position))
            if not opened:
                return None, None, False, False
            if not chooser:
                time.sleep(1)
                chooser = capture_scan_screen(timeout=6)
            if product_link_probe or detail_pilot:
                record_issue("verified-product-share", category, chooser)
            if sku_alert_scan and not product_link_probe:
                position = detail_copy_icon(chooser)
                if not position:
                    time.sleep(1)
                    position = detail_copy_icon(capture_scan_screen(timeout=6))
                if position and try_android_input("tap", *map(str, position)):
                    time.sleep(.45)
                    copied, copied_id = read_copied_product_link(category)
                    time.sleep(.5)
                    returned = capture_scan_screen(timeout=6)
                    with Image.open(io.BytesIO(returned)) as shot:
                        dark_header = shot.convert("L").resize((32,64)).getpixel((16,4)) < 160
                    if detail_copy_icon(returned) or dark_header:
                        try_android_input("keyevent", "KEYCODE_BACK")
                        time.sleep(.7)
                    return copied, copied_id, True, True
            share_nodes = snapshot(compressed_only=False, dump_timeout=7)
            labels = visible_labels(share_nodes)
            link, product_id = official_product_share(labels)
            copy = next((node for node in share_nodes if re.fullmatch(
                r"copy(?: share)? link|نسخ(?: الرابط)?|انسخ الرابط|copy", caption(node), re.I)), None)
            if product_link_probe or sku_alert_scan:
                pressed = bool(copy and tap_node_center(copy))
                if not pressed:
                    position = detail_copy_icon(chooser)
                    if position:
                        pressed = try_android_input("tap", *map(str, position))
                if pressed:
                    time.sleep(.45)
                    record_issue("verified-product-copy-feedback", category)
                    copied, copied_id = read_copied_product_link(category)
                    return copied or link, copied_id or product_id, True, True
            if copy or any(re.search(r"share via|مشاركة عبر|nearby share|quick share", label, re.I) for label in labels):
                try_android_input("keyevent", "KEYCODE_BACK")
                time.sleep(.8)
            return link, product_id, True, False

        def share_preview(url):
            from urllib.parse import urlsplit, urlunsplit
            if not url:
                return None
            split = urlsplit(url)
            return urlunsplit((split.scheme, split.netloc, split.path, "", ""))

        def save_detail_photo(capture):
            import hashlib
            if not detail_share_icon(capture):
                return None
            with Image.open(io.BytesIO(capture)) as source:
                photo = source.crop((0, source.height * 9 // 192, source.width,
                                     source.height * 184 // 192)).convert("RGB")
                image = io.BytesIO()
                photo.save(image, format="PNG", compress_level=4)
            data = image.getvalue()
            filename = hashlib.sha256(data).hexdigest() + ".png"
            folder = alert_report.parent / "keeta-alert-previews"
            folder.mkdir(mode=0o700, exist_ok=True)
            (folder / filename).write_bytes(data)
            originals = alert_report.parent / "keeta-alert-images"
            originals.mkdir(mode=0o700, exist_ok=True)
            (originals / filename).write_bytes(data)
            if detail_pilot:
                record_issue("verified-product-photo", capture=data)
            return filename

        def same_offer_viewport(before, after):
            if same_grid_content(before, after):
                return True
            # Allow small redraws while requiring every column to stay at the same rows.
            return all(sum(abs(before[i] - after[i]) > 20
                           for i in range(len(before)) if i % 48 // 16 == column) <= 24
                       for column in range(3))

        def nearby_offer_viewport(anchor, fresh, category):
            current = grid_fingerprint(fresh)
            scores = []
            for shift in range(-8, 9):
                low, high = max(0, -shift), min(72, 72 - shift)
                pairs = [(anchor[y * 48 + x], current[(y + shift) * 48 + x])
                         for y in range(low, high) for x in range(48)
                         if min(anchor[y * 48 + x], current[(y + shift) * 48 + x]) < 220]
                if len(pairs) >= 420:
                    scores.append((sum(abs(a - b) <= 18 for a, b in pairs) / len(pairs), shift))
            scores.sort(reverse=True)
            if not scores or scores[0][0] < .9:
                return False
            best, offset = scores[0]
            if any(best - score < .02 for score, other in scores[1:] if abs(offset - other) > 2):
                return False
            return category_for_tab(selected_category_tab(fresh), tolerate_ocr=True) == category

        def inspect_visible_offer(capture, offer, bounds, category):
            anchor = grid_fingerprint(capture)
            if offer:
                listing = keeta_ui(compressed_only=True, dump_timeout=5)
                name = listing_title(listing, bounds)
                if names_probe:
                    print("- Title check OCR / listing:", offer[0], "/", name, flush=True)
                    record_issue("title-card-"+str(offer[1]), category, capture)
                if name:
                    offer = (name, *offer[1:])
            current = capture_scan_screen(timeout=6)
            if not same_grid_content(anchor, grid_fingerprint(current)):
                nearby = nearby_offer_viewport(anchor, current, category)
                return None, nearby, current if nearby else None
            left, top, right, _ = bounds
            if not try_android_input("tap", str((left + right) // 2), str(top + (right - left) * 42 // 100)):
                return None, False, None
            time.sleep(1.6)
            details = None
            nodes = []
            try:
                for detail_attempt in range(4 if direct_scan else 3):
                    nodes = keeta_ui(compressed_only=detail_attempt<2, dump_timeout=6)
                    details = native_product_details(nodes, offer)
                    if names_probe and (details or detail_attempt == 3):
                        print("- Title check detail:", details and details["name"], "labels:", len(visible_labels(nodes)), flush=True)
                        record_issue("title-detail-"+str(offer[1]), category, capture_scan_screen(timeout=6))
                    if details:
                        break
                    time.sleep(1)
                if details and (detail_pilot or sku_alert_scan):
                    detail_screen = capture_scan_screen(timeout=6)
                    if detail_pilot:
                        record_issue("verified-product-details", category, detail_screen)
                    if sku_alert_scan:
                        details["photo"] = save_detail_photo(detail_screen)
                        if direct_scan and not details["photo"]:
                            for _ in range(2):
                                time.sleep(.7)
                                details["photo"] = save_detail_photo(capture_scan_screen(timeout=6))
                                if details["photo"]:
                                    break
                if details and (product_link_probe or sku_alert_scan or not details["share_link"]):
                    link_started = time.monotonic()
                    try:
                        link, product_id, opened, copied = inspect_product_share(nodes, category)
                    except (subprocess.SubprocessError,OSError,ValueError):
                        link, product_id, opened, copied = None,None,False,False
                    if direct_scan:
                        initial = details.get("product_id") or ""
                        if not link and not details.get("share_link"):
                            try:
                                latest = capture_scan_screen(timeout=6)
                                chooser = latest if detail_copy_icon(latest) else None
                                if chooser or detail_share_icon(latest):
                                    link, product_id, opened, copied = inspect_product_share(nodes, category, reopened_chooser=chooser)
                            except (subprocess.SubprocessError,OSError,ValueError):
                                print("- Copy unavailable, retaining verified detail image.",flush=True)
                        if initial.startswith("sku:") and product_id and product_id != initial:
                            print("- Rejected conflicting product ID.",flush=True)
                            link, product_id = None, None
                            details.update(product_id=None,share_link=None)
                    details.update(share_link=link or details["share_link"], product_id=product_id or details["product_id"],
                                   share_control_opened=opened, copy_link_pressed=copied,
                                   link_seconds=round(time.monotonic() - link_started, 2))
                    if product_link_probe and copied and link and foreground_is_keeta() is True:
                        returned = capture_scan_screen(timeout=6)
                        chooser_open = bool(detail_copy_icon(returned))
                        print(f"- Keemart repeat copy: share sheet still open={chooser_open}.", flush=True)
                        if chooser_open or detail_share_icon(returned):
                            repeated, second_id, _, pressed_again = inspect_product_share(
                                nodes, category, reopened_chooser=returned if chooser_open else None)
                            details["second_copy_pressed"] = pressed_again
                            details["second_product_id"] = second_id
                            details["same_link_twice"] = bool(repeated and repeated == link)
                            details["same_product_id_twice"] = bool(product_id and second_id == product_id)
            finally:
                restored = False
                aligned_capture = None
                for remaining in range(4):
                    fresh = capture_scan_screen(timeout=6)
                    if same_offer_viewport(anchor, grid_fingerprint(fresh)):
                        restored = True
                        break
                    if nearby_offer_viewport(anchor, fresh, category):
                        restored = True
                        aligned_capture = fresh
                        break
                    if remaining == 3:
                        break
                    if detail_copy_icon(fresh) or detail_share_icon(fresh):
                        try_android_input("keyevent", "KEYCODE_BACK")
                        time.sleep(.85)
                        continue
                    visible = keeta_ui(compressed_only=True, dump_timeout=5)
                    inside_product = bool(native_product_details(visible, offer))
                    sharing = any(re.search(r"share with friends|شارك مع الأصدقاء|نسخ الرابط|copy link", label, re.I)
                                  for label in visible_labels(visible))
                    if (inside_product or sharing) and try_android_input("keyevent", "KEYCODE_BACK"):
                        time.sleep(.85)
                        continue
                    if remaining == 0 and foreground_is_keeta() is False:
                        try_android_input("keyevent", "KEYCODE_BACK")
                    time.sleep(.6)
            return details, restored, aligned_capture

        def best_visible_details(capture, offer, bounds, category):
            best = None
            score = 0
            restored, aligned = False, None
            for attempt in range(1,4):
                try:
                    # Each tap rechecks the original card viewport and both native detail prices.
                    item, restored, aligned = inspect_visible_offer(capture, offer, bounds, category)
                except (OSError, subprocess.SubprocessError, ValueError):
                    item, restored, aligned = None, False, None
                if item and item.get("name"):
                    linked = bool(item.get("share_link") and re.fullmatch(r"sku:[0-9]{5,20}",item.get("product_id") or ""))
                    rank = 1 + 2*int(linked) + int(bool(item.get("photo")))
                    other = item
                    if rank>score:
                        other,best,score = best,item,rank
                    if other and other["name"] == best["name"] and not best.get("photo") and other.get("photo") and (
                            not other.get("product_id") or best.get("product_id")==other["product_id"]):
                        best = dict(best,photo=other["photo"])
                        score += 1
                    if score==4:
                        break
                if not direct_scan:
                    break
                print("- Detail attempt",attempt,"of 3 incomplete",category,flush=True)
                if attempt<3:
                    time.sleep(.6)
            return best, restored, aligned

        def collect_visible_alerts(capture, eligible, card_bounds, *, followup=None, rejections=None):
            eligible.clear()
            card_bounds.clear()
            eligible.update(read_colored_card_offers(capture, card_bounds=card_bounds,
                                                     followup=followup, rejections=rejections))
            eligible.intersection_update(card_bounds)
            if detail_pilot or sku_alert_scan:
                return eligible
            new_offers = eligible - verified_alerts
            if new_offers:
                save_alert_photos(capture, new_offers, card_bounds)
                verified_alerts.update(new_offers)
                publish_verified_alerts()
            return eligible

        def grid_rows_from_words(words):
            lines = {}
            for word in words:
                if not word["text"] or word["level"] != "5" or float(word["conf"]) < 32:
                    continue
                line_id = tuple(word[key] for key in ("block_num", "par_num", "line_num"))
                line = lines.setdefault(line_id, [int(word["top"]), []])
                line[0] = min(line[0], int(word["top"]))
                value = word["text"].strip("\u200e\u200f\u2066\u2067\u2068\u2069")
                if re.search(r"\d[.٫]\d{2}", value) and float(word["conf"]) < 78:
                    continue
                line[1].append(value)
            ordered = sorted((top, " ".join(words)) for top, words in lines.values())
            rows = set()
            for index, (top, text) in enumerate(ordered):
                digits = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
                prices = tuple(dict.fromkeys(re.findall(r"(?<![\d.])\d{1,4}\.\d{2}(?![\d.])", digits)))
                if not prices:
                    continue
                title = []
                for next_top, next_text in ordered[index + 1:index + 5]:
                    if next_top - top > 206 or re.search(r"\d+[.٫]\d{2}|[٪%]", next_text):
                        break
                    if re.search(r"[A-Za-z\u0621-\u064a]{2}", next_text) and not re.search(
                        r"out of stock|only \d|free delivery|توصيل|متبق|نفد|^\d+\s*(?:kg|ml|g|pc)\b",
                        next_text, re.I
                    ):
                        clean = title_line(re.sub(r"^.{0,24}(?:14|30)\s*يوم\s*", "", next_text))
                        if clean:
                            title.append(clean)
                    if len(title) == 3:
                        break
                if title:
                    rows.add((" ".join(title), prices))
            return rows

        def read_grid_price_column(tile):
            import csv
            tile = tile.convert("L")
            if tile.width < 200:
                tile = tile.resize((tile.width * 3, tile.height * 3), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            tile.save(buffer, format="PNG")
            try:
                result = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11", "-l",
                                         "ara+eng" if arabic_catalog else "eng", "tsv"],
                                        input=buffer.getvalue(), capture_output=True, timeout=9, check=True,
                                        env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            except subprocess.SubprocessError:
                return set()
            return grid_rows_from_words(csv.DictReader(io.StringIO(result.stdout.decode(errors="replace")), delimiter="\t"))

        def read_queued_price_rows(capture):
            from concurrent.futures import ThreadPoolExecutor

            with Image.open(io.BytesIO(capture)) as source:
                # Preserve native glyphs instead of downsampling and enlarging the same text.
                image = source if source.size == (960,1920) else card_analysis_image(source)
                w, h = image.size
                count = grid_columns(image.convert("RGB"))
                tiles = [image.crop((i * w // count, h * 230 // 640,
                                     (i + 1) * w // count, h * 560 // 640))
                         for i in range(count)]
            with ThreadPoolExecutor(max_workers=3) as columns:
                return set().union(*columns.map(read_grid_price_column, tiles))

        def complete_png(capture):
            return capture.startswith(b"\x89PNG\r\n\x1a\n") and capture.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")

        profiled_screen_format = None

        def grab_grid_png(timeout):
            global profiled_screen_format
            png_cmd = ["adb", "exec-out", "screencap", "-p"]
            def raw_capture():
                from struct import unpack_from
                raw = subprocess.check_output(png_cmd[:-1], timeout=timeout, stderr=subprocess.DEVNULL)
                if len(raw) < 16:
                    raise OSError("Short raw Android frame")
                width, height, pixel_format, _ = unpack_from("<IIII", raw)
                if not (320 <= width <= 2000 and 640 <= height <= 3000 and pixel_format in (1, 2)
                        and len(raw) == 16 + width * height * 4):
                    raise OSError("Unsupported raw Android frame")
                frame = Image.frombytes("RGB", (width, height), raw[16:], "raw", "RGBX")
                buffer = io.BytesIO()
                frame.save(buffer, format="PNG", compress_level=0)
                return buffer.getvalue()

            if use_profiled_capture and (fast_grid or sku_alert_scan):
                if profiled_screen_format is None:
                    times = {"png": [], "raw": []}
                    try:
                        compatible = False
                        for _ in range(3):
                            start = time.monotonic()
                            image = subprocess.check_output(png_cmd, timeout=timeout, stderr=subprocess.DEVNULL)
                            if not complete_png(image):
                                raise OSError("Incomplete PNG during capture profiling")
                            times["png"].append(time.monotonic() - start)
                            start = time.monotonic()
                            raw = raw_capture()
                            times["raw"].append(time.monotonic() - start)
                            with Image.open(io.BytesIO(image)) as png_frame, Image.open(io.BytesIO(raw)) as raw_frame:
                                compatible |= (png_frame.size == raw_frame.size and
                                               png_frame.convert("RGB").tobytes() == raw_frame.convert("RGB").tobytes())
                        profiled_screen_format = "raw" if compatible and sum(times["raw"]) + .15 < sum(times["png"]) else "png"
                        print(f"- Keemart capture profiling: {profiled_screen_format}; totals {times}.", flush=True)
                    except (OSError, subprocess.SubprocessError, ValueError):
                        profiled_screen_format = "png"
                if profiled_screen_format == "raw":
                    try:
                        return raw_capture()
                    except (OSError, subprocess.SubprocessError, ValueError):
                        profiled_screen_format = "png"
            return subprocess.check_output(png_cmd, timeout=timeout, stderr=subprocess.DEVNULL)

        def capture_scan_screen(timeout=8):
            try:
                capture = grab_grid_png(timeout)
                if complete_png(capture):
                    return capture
            except subprocess.SubprocessError:
                if not full_queue_scan:
                    raise
            if not full_queue_scan:
                raise OSError("Android screen capture is not a PNG")

            print("- Android screen capture interrupted; reconnecting the emulator.", flush=True)
            for attempt in range(2):
                try:
                    subprocess.run(["adb", "reconnect", "offline"], capture_output=True, timeout=5, check=False)
                    subprocess.run(["adb", "wait-for-device"], capture_output=True, timeout=24, check=True)
                    time.sleep(2)
                    capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"],
                                                      timeout=timeout, stderr=subprocess.DEVNULL)
                    if complete_png(capture):
                        print("- Android screen capture recovered.", flush=True)
                        return capture
                except subprocess.SubprocessError:
                    if attempt == 0:
                        time.sleep(2)
            raise OSError("Android screen capture did not recover")

        def read_category_image(category, *, near_flowers=False, capture=None, read_cache=None, read_products=True):
            from concurrent.futures import ThreadPoolExecutor
            import csv

            started = time.monotonic()
            try:
                if capture is None:
                    capture = capture_scan_screen()
                if not diagnostic.exists():
                    diagnostic.write_bytes(capture)
                with Image.open(io.BytesIO(capture)) as source:
                    native_width, native_height = source.size
                    full = card_analysis_image(source)
                    screen_w, screen_h = full.size
                    body = full.crop((0, screen_h * 190 // 640, screen_w, screen_h * 617 // 640))
                    if read_cache is not None:
                        cache_key = (near_flowers, body.size, body.tobytes())
                        if cache_key == read_cache.get("key"):
                            read_cache["hits"] += 1
                            rows, frame, buttons, flowers, discount = read_cache["value"]
                            return rows, frame, buttons, flowers, capture, discount
                    tiles = [full.crop((column * screen_w // 3, screen_h * 230 // 640,
                                        (column + 1) * screen_w // 3, screen_h * 560 // 640))
                             for column in range(3)]
            except (subprocess.SubprocessError, OSError):
                print(f"- Grid {category}: screenshot unavailable.", flush=True)
                return set(), None, [], False, None, False

            def find_more_buttons():
                top = screen_h * 190 // 640
                gray_body = body.convert("L")
                thumbnail = gray_body.resize((48, 72)).tobytes()
                control_x = screen_w * 21 // 100 if fast_grid and use_fast_controls else 0
                controls = gray_body.crop((control_x, 0, screen_w - control_x, gray_body.height))
                scaled = controls.resize((controls.width * 3, controls.height * 3), Image.Resampling.LANCZOS)
                buffer = io.BytesIO()
                scaled.save(buffer, format="PNG")
                try:
                    result = subprocess.run(
                        ["tesseract", "stdin", "stdout", "--psm", "11", "-l", "ara+eng", "tsv"],
                        input=buffer.getvalue(), capture_output=True, timeout=9, check=True,
                        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                    )
                except subprocess.SubprocessError:
                    return thumbnail, [], False, False
                lines = {}
                for word in csv.DictReader(io.StringIO(result.stdout.decode(errors="replace")), delimiter="\t"):
                    if word["level"] != "5" or not word["text"] or float(word["conf"]) < 60:
                        continue
                    line_id = tuple(word[key] for key in ("block_num", "par_num", "line_num"))
                    lines.setdefault(line_id, []).append(word)
                buttons = []
                natural_flowers = False
                possible_high_discount = False
                for line in lines.values():
                    label = " ".join(word["text"] for word in line)
                    label = re.sub(r"[\u200e\u200f\u2066-\u2069]|[›»<>⌄▼]", "", label).strip()
                    screen_digits = label.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
                    possible_high_discount |= bool(re.search(rf"(?<!\d){high_discount_number}\s*[%٪]|[%٪]\s*{high_discount_number}(?!\d)", screen_digits))
                    natural_flowers |= bool(re.search(r"(?:ورد|ورود|زهور)\s+طبيعي(?:ة)?|natural flowers?|fresh flowers?", label, re.I))
                    if not re.fullmatch(r"(?:عرض |إظهار |اظهار )?المزيد|عرض منتجات أكثر|"
                                        r"(?:show |view |see |load )?more", label, re.I):
                        continue
                    left = min(int(word["left"]) for word in line)
                    right = max(int(word["left"]) + int(word["width"]) for word in line)
                    upper = min(int(word["top"]) for word in line)
                    lower = max(int(word["top"]) + int(word["height"]) for word in line)
                    buttons.append((control_x + (left + right) // 6, top + (upper + lower) // 6))
                if not buttons and (natural_flowers or near_flowers):
                    center_x = screen_w * 29 // 100
                    center = gray_body.crop((center_x, 0, screen_w - center_x, gray_body.height))
                    center = center.resize((center.width * 4, center.height * 4), Image.Resampling.LANCZOS)
                    bitmap = io.BytesIO()
                    center.save(bitmap, format="PNG")
                    try:
                        result = subprocess.run(
                            ["tesseract", "stdin", "stdout", "--psm", "11", "-l",
                             "ara+eng" if arabic_catalog else "eng", "tsv"],
                            input=bitmap.getvalue(), capture_output=True, timeout=5, check=True,
                            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                        )
                        for word in csv.DictReader(io.StringIO(result.stdout.decode(errors="replace")),
                                                   delimiter="\t"):
                            if word["level"] != "5" or float(word["conf"]) < 52:
                                continue
                            name = re.sub(r"[^\w]", "", word["text"])
                            if not re.fullmatch(r"more|المزيد", name, re.I):
                                continue
                            x = center_x + (int(word["left"]) * 2 + int(word["width"])) // 8
                            y = top + (int(word["top"]) * 2 + int(word["height"])) // 8
                            if abs(x - screen_w // 2) <= screen_w * 12 // 100 and y < screen_h * 542 // 640:
                                buttons.append((x, y))
                    except (OSError, subprocess.SubprocessError, ValueError):
                        pass
                if not buttons:
                    # The free-delivery banner can hide the upper part of the More control.
                    footer_y = body.height - screen_h * 22 // 640
                    footer_x = screen_w * 30 // 100
                    footer = gray_body.crop((footer_x, footer_y, screen_w - footer_x, gray_body.height))
                    footer = footer.resize((footer.width * 4, footer.height * 4), Image.Resampling.LANCZOS)
                    buffer = io.BytesIO()
                    footer.save(buffer, format="PNG")
                    try:
                        result = subprocess.run(
                            ["tesseract", "stdin", "stdout", "--psm", "7", "-l", "ara+eng"],
                            input=buffer.getvalue(), capture_output=True, timeout=6, check=True,
                            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                        )
                        label = result.stdout.decode(errors="replace").strip()
                        label = re.sub(r"[\u200e\u200f\u2066-\u2069›»<>⌄▼✓∨]", "", label).strip()
                        if re.fullmatch(r"more|المزيد|عرض المزيد", label, re.I):
                            buttons.append((screen_w // 2, screen_h * 603 // 640))
                    except subprocess.SubprocessError:
                        pass
                return thumbnail, sorted(buttons, key=lambda point: point[1]), natural_flowers, possible_high_discount

            if read_products:
                with ThreadPoolExecutor(max_workers=4) as workers:
                    control_scan = workers.submit(find_more_buttons)
                    rows = set().union(*workers.map(read_grid_price_column, tiles))
                    frame, buttons, natural_flowers, possible_high_discount = control_scan.result()
            else:
                rows = set()
                frame, buttons, natural_flowers, possible_high_discount = find_more_buttons()
            print(f"- Grid {category}: read {len(rows)} named price cards in "
                  f"{time.monotonic() - started:.1f}s.", flush=True)
            buttons = [(x * native_width // screen_w, y * native_height // screen_h) for x, y in buttons]
            if read_cache is not None:
                read_cache.update(key=cache_key, value=(rows, frame, buttons, natural_flowers, possible_high_discount))
            return rows, frame, buttons, natural_flowers, capture, possible_high_discount

        if tab_theme_check:
            targets = ("Fruits & Flowers", "Vegetables", "Poultry", "Cake&Bread",
                       "Home Appliances", "Kitchen Appliances")
        elif speed_check:
            targets = ("Fruits & Flowers", "Milk", "Frozen Food", "Frozen Poultry & Meat",
                       "Pasta, Rice & Grains", "Cooking Needs")
        else:
            targets = tuple(arabic_category_aliases) if full_scan else ("Fruits & Flowers",)
        coverage["planned_categories"] = list(targets)
        department_names = {
            "beauty": r"beauty|الجمال",
            "health": r"health|الصحة",
            "electronics": r"electronics|الإلكترونيات|الالكترونيات",
        }
        grouped_categories = list(arabic_category_aliases)
        departments_by_category = {
            **dict.fromkeys(grouped_categories[grouped_categories.index("Korean Beauty"):
                                               grouped_categories.index("Supplements")], "beauty"),
            **dict.fromkeys(grouped_categories[grouped_categories.index("Supplements"):
                                               grouped_categories.index("Formula")], "health"),
            **dict.fromkeys(grouped_categories[grouped_categories.index("Mobile & Computer Accessories"):], "electronics"),
        }
        inventory_candidates = set()

        def has_keemart_header(capture):
            with Image.open(io.BytesIO(capture)) as frame:
                screen = frame.convert("RGB")
                w, h = screen.size
                blue_rows = 0
                for y in (h * 8 // 640, h * 22 // 640, h * 66 // 640, h * 79 // 640):
                    blue = sum(1 for x in range(0, w, 3)
                               if (p := screen.getpixel((x, y)))[2] >= 155 and p[2]-p[0] >= 55
                               and p[2]-p[1] >= 46)
                    if blue > (w + 2) // 3 * 0.62:
                        blue_rows += 1
                return blue_rows >= 2

        def storefront_still_visible(nodes):
            if address_selector_is_visible(nodes) or cart_screen_is_visible(nodes) or welcome_offers_are_visible(nodes):
                return False
            if foreground_is_keeta() is False:
                return False
            if storefront_is_visible(nodes):
                return True
            try:
                capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=4)
                return has_keemart_header(capture) and address_button_tile(capture) is None
            except (OSError, subprocess.SubprocessError):
                return False

        def collect_storefront_labels(nodes, source="storefront"):
            for node in nodes:
                name = caption(node)
                if not name:
                    continue
                bounds = [int(part) for part in re.findall(r"\d+", node.get("bounds", ""))]
                if len(bounds) != 4:
                    continue
                x0, y0, x1, y1 = bounds
                if not (0 <= x0 < x1 <= width and height * 86 // 640 <= (y0 + y1) // 2 <= height * 534 // 640):
                    continue
                matched = category_for_tab(name)
                if matched:
                    remember_category_name(matched, name, source)
                elif (3 <= len(name) <= 48 and x1 - x0 <= width * 0.29 and y1-y0 <= height * 0.10
                      and not re.search(r"\d|[%٪﷼]|delivery|توصيل|الموقع|more|المزيد", name, re.I)
                      and len(name.split()) <= 5 and re.search(r"[A-Za-z\u0600-\u06ff]{3}", name)):
                    if len(inventory_candidates) < 250:
                        inventory_candidates.add(name)

        def select_catalog_department(nodes, department):
            if department is None:
                return nodes, False
            name_pattern = department_names[department]
            for _ in range(7):
                labels = visible_labels(nodes)
                collect_storefront_labels(nodes)
                has_department_row = sum(bool(re.fullmatch(
                    r"all|coffee|beauty|electronics|health|الكل|القهوة|الجمال|الإلكترونيات|الالكترونيات|الصحة",
                    label, re.I
                )) for label in labels) >= 3
                if has_department_row:
                    row = []
                    for node in nodes:
                        if not re.fullmatch(name_pattern, caption(node), re.I):
                            continue
                        bounds = [int(part) for part in re.findall(r"\d+", node.get("bounds", ""))]
                        if len(bounds) == 4 and height * 105 // 640 <= (bounds[1]+bounds[3]) // 2 <= height * 210 // 640:
                            row.append(node)
                    if tap(row, name_pattern, set(), f"open {department} catalog department", pause=2):
                        opened = keeta_ui(compressed_only=True, dump_timeout=6)
                        collect_storefront_labels(opened, department)
                        record_issue("department-catalog", department)
                        return opened, True
                if not storefront_still_visible(nodes) or not try_android_input(
                    "swipe", str(width // 2), str(height * 179 // 640), str(width // 2),
                    str(height * 494 // 640), "325"
                ):
                    break
                time.sleep(0.75)
                nodes = keeta_ui(compressed_only=True, dump_timeout=6)
            return nodes, False

        def safe_storefront_category_link(node, category):
            if category_for_tab(caption(node)) != category:
                return False
            bounds = [int(part) for part in re.findall(r"\d+", node.get("bounds", ""))]
            if len(bounds) != 4:
                return False
            x0, y0, x1, y1 = bounds
            center_y = (y0 + y1) // 2
            return (0 <= x0 < x1 <= width and height * 86 // 640 <= center_y <= height * 528 // 640
                    and x1 - x0 <= width * 0.68 and y0 < y1 <= height)

        def grid_fingerprint(capture):
            with Image.open(io.BytesIO(capture)) as shot:
                w, h = shot.size
                return shot.crop((0, h * 190 // 640, w, h * 617 // 640)).convert("L").resize((48, 72)).tobytes()

        def same_grid_content(before, after):
            return sum(abs(left - right) > 16 for left, right in zip(before, after)) * 100 < len(after)

        def short_swipe_for_card_photo(capture):
            with Image.open(io.BytesIO(capture)) as source:
                screen = card_analysis_image(source.convert("RGB"))
            # A badge entering this band can cross from partly obscured to too high in one long swipe.
            return any(screen.height * 300 // 640 <= top <= screen.height * 410 // 640
                       for count in [grid_columns(screen)] for column in range(count)
                       for _, top, _, _ in colored_discount_badges(screen, column,count)[1])

        def verified_scroll_overlap(before, after):
            if not after:
                return False
            def grid_pixels(capture):
                with Image.open(io.BytesIO(capture)) as source:
                    view = card_analysis_image(source.convert("L"))
                    return view.crop((16, 220, 304, 540)).resize((32, 160), Image.Resampling.BOX).tobytes()
            first, second = grid_pixels(before), grid_pixels(after)
            matches = []
            for shift in range(24, 86):
                length = (160 - shift) * 32
                offset = shift * 32
                comparisons = [(a, b) for a, b in zip(first[offset:], second[:length]) if min(a, b) < 220]
                if len(comparisons) >= 220:
                    matches.append((sum(abs(a - b) <= 24 for a, b in comparisons) / len(comparisons), shift))
            matches.sort(reverse=True)
            if not matches or matches[0][0] < .80:
                return False
            confidence, shift = matches[0]
            return all(confidence - score >= .04 for score, other in matches[1:] if abs(shift - other) > 4)

        def wait_for_grid_to_settle(previous):
            started = time.monotonic()
            latest = None
            observed = None
            time.sleep(0.30 if fast_grid else 0.40)
            while True:
                try:
                    latest = grab_grid_png(5 if use_profiled_capture else 3)
                    if not complete_png(latest):
                        raise OSError("Incomplete Android screenshot")
                    fingerprint = grid_fingerprint(latest)
                except (OSError, subprocess.SubprocessError):
                    return None, time.monotonic() - started, False
                elapsed = time.monotonic() - started
                # A short non-flinging swipe can use its first moved, fully loaded frame.
                if ((full_queue_scan or (observed is not None and fingerprint == observed))
                        and not same_grid_content(previous, fingerprint)
                        and sum(level < 180 for level in fingerprint) >= 120):
                    return latest, elapsed, True
                if elapsed >= 1.2:
                    return latest, elapsed, False
                observed = fingerprint
                time.sleep(min(0.18, 1.2 - elapsed))

        def benchmark_grid_readers(capture, baseline_rows, baseline_seconds):
            import csv

            with Image.open(io.BytesIO(capture)) as screenshot:
                w, h = screenshot.size
                y0, y1 = h * 230 // 640, h * 560 // 640
                grid = screenshot.crop((0, y0, w, y1)).convert("L")
            baseline = {(category_key(name), tuple(sorted(prices))) for name, prices in baseline_rows}

            def measure(method, rows, started, **extra):
                names = {(category_key(name), tuple(sorted(prices))) for name, prices in rows}
                return {
                    "method": method, "seconds": round(time.monotonic() - started, 4),
                    "rows": len(names), "matching_baseline": len(names & baseline), **extra,
                }

            results = [{"method": "column_ocr_with_controls", "seconds": round(baseline_seconds, 4),
                        "rows": len(baseline), "matching_baseline": len(baseline)}]
            for scale, stacked in ((2, False), (3, False), (3, True)):
                started = time.monotonic()
                block_height = (grid.height + 18) * scale
                if stacked:
                    tile = Image.new("L", (((grid.width + 2) // 3) * scale, block_height * 3), "white")
                    for column in range(3):
                        cropped = grid.crop((column * grid.width // 3, 0,
                                             (column + 1) * grid.width // 3, grid.height))
                        enlarged = cropped.resize((cropped.width * scale, cropped.height * scale),
                                                  Image.Resampling.LANCZOS)
                        tile.paste(enlarged, (0, column * block_height))
                else:
                    tile = grid.resize((grid.width * scale, grid.height * scale), Image.Resampling.LANCZOS)
                method = "stacked_ocr_3x" if stacked else f"single_ocr_{scale}x"
                buffer = io.BytesIO()
                tile.save(buffer, format="PNG")
                words_by_column = [[], [], []]
                try:
                    output = subprocess.run(
                        ["tesseract", "stdin", "stdout", "--psm", "11", "-l",
                         "ara+eng" if arabic_catalog else "eng", "tsv"],
                        input=buffer.getvalue(), capture_output=True, timeout=9, check=True,
                        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                    )
                    for word in csv.DictReader(io.StringIO(output.stdout.decode(errors="replace")), delimiter="\t"):
                        if word["level"] != "5" or not word["text"]:
                            continue
                        top = int(word["top"])
                        if stacked:
                            column, top = divmod(top, block_height)
                        else:
                            x = int(word["left"]) + int(word["width"]) // 2
                            column = min(2, x * 3 // tile.width)
                        word["top"] = str(top * 3 // scale)
                        words_by_column[column].append(word)
                    rows = set().union(*(grid_rows_from_words(words) for words in words_by_column))
                    results.append(measure(method, rows, started))
                except subprocess.SubprocessError:
                    results.append(measure(method, set(), started, failed=True))

            started = time.monotonic()
            xml_rows = [[], [], []]
            xml_prices, xml_labels, more_labels = 0, 0, 0
            for i, node in enumerate(keeta_ui(compressed_only=True, dump_timeout=5)):
                label = caption(node).translate(normalized_digits)
                bounds = [int(value) for value in re.findall(r"\d+", node.get("bounds", ""))]
                if not label or len(bounds) != 4:
                    continue
                left, top, right, bottom = bounds
                if re.fullmatch(r"(?:عرض )?المزيد|(?:show |view |see |load )?more", label, re.I):
                    more_labels += 1
                x, y = (left + right) // 2, (top + bottom) // 2
                if not (y0 <= y < y1 and 0 <= x < w and right - left <= w * .38):
                    continue
                found_price = bool(re.search(r"\d+[.]\d{2}", label))
                xml_prices += found_price
                xml_labels += 1
                if found_price and not re.fullmatch(r"[^\d]*\d[\d .﷼⃁]*", label):
                    continue
                xml_rows[min(2, x * 3 // w)].append({
                    "text": label, "top": str((y - y0) * 3), "level": "5", "conf": "100",
                    "block_num": str(i), "par_num": "0", "line_num": "0",
                })
            rows = set().union(*(grid_rows_from_words(words) for words in xml_rows))
            results.append(measure("android_ui_xml", rows, started, accessible_price_labels=xml_prices,
                                   accessible_grid_labels=xml_labels, accessible_more_labels=more_labels))
            return results

        def run_queue_reader_benchmark(category):
            import csv
            import ctypes as ct
            from contextlib import contextmanager
            from ctypes.util import find_library
            from concurrent.futures import ThreadPoolExecutor
            from queue import Queue
            from statistics import median

            os.environ["OMP_THREAD_LIMIT"] = "1"
            language = "ara+eng" if arabic_catalog else "eng"
            library = ct.CDLL(find_library("tesseract") or "libtesseract.so.5")
            pointer = ct.c_void_p
            integer = ct.c_int
            string = ct.c_char_p
            for name, arguments, result in (
                ("TessBaseAPICreate", [], pointer),
                ("TessBaseAPIInit3", [pointer, string, string], integer),
                ("TessBaseAPISetPageSegMode", [pointer, integer], None),
                ("TessBaseAPISetImage", [pointer, string, integer, integer, integer, integer], None),
                ("TessBaseAPIGetTsvText", [pointer, integer], pointer),
                ("TessDeleteText", [pointer], None),
                ("TessBaseAPIClear", [pointer], None),
                ("TessBaseAPIClearAdaptiveClassifier", [pointer], None),
                ("TessBaseAPIDelete", [pointer], None),
            ):
                api = getattr(library, name)
                api.argtypes = arguments
                api.restype = result

            class PersistentReader:
                def __enter__(self):
                    self.handle = library.TessBaseAPICreate()
                    if not self.handle or library.TessBaseAPIInit3(self.handle, None, language.encode()) != 0:
                        self.__exit__(None, None, None)
                        raise RuntimeError("Could not initialize the persistent OCR reader")
                    library.TessBaseAPISetPageSegMode(self.handle, 11)
                    return self

                def __exit__(self, exc_type, exc_value, traceback):
                    if self.handle:
                        library.TessBaseAPIDelete(self.handle)

                def read(self, image):
                    pixels = image.tobytes()
                    library.TessBaseAPISetImage(self.handle, pixels, image.width, image.height, 1, image.width)
                    result = library.TessBaseAPIGetTsvText(self.handle, 0)
                    if not result:
                        raise RuntimeError("OCR returned no TSV")
                    try:
                        data = ct.string_at(result).decode(errors="replace")
                    finally:
                        library.TessDeleteText(result)
                        library.TessBaseAPIClear(self.handle)
                        library.TessBaseAPIClearAdaptiveClassifier(self.handle)
                    if not data.startswith("level\t"):
                        data = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\t"
                                "width\theight\tconf\ttext\n" + data)
                    return grid_rows_from_words(csv.DictReader(io.StringIO(data), delimiter="\t"))

            def column_tiles(capture):
                with Image.open(io.BytesIO(capture)) as image:
                    w, h = image.size
                    for i in range(3):
                        tile = image.crop((i*w//3, h*230//640, (i+1)*w//3, h*560//640)).convert("L")
                        yield tile.resize((tile.width*3, tile.height*3), Image.Resampling.LANCZOS)

            def read_cli(image):
                bitmap = io.BytesIO()
                image.save(bitmap, format="PNG")
                result = subprocess.run(
                    ["tesseract", "stdin", "stdout", "--psm", "11", "-l", language, "tsv"],
                    input=bitmap.getvalue(), capture_output=True, timeout=9, check=True,
                )
                return grid_rows_from_words(csv.DictReader(
                    io.StringIO(result.stdout.decode(errors="replace")), delimiter="\t"
                ))

            acquisition = {"seconds": 0.0, "more_presses": 0, "end_seen": False}
            snapshots = []

            def capture_stream():
                pending = None
                previous = None
                unchanged = 0
                expansion_frame = None
                last_flowers = -10
                for index in range(44):
                    started = time.monotonic()
                    _, frame, buttons, flowers, capture, _ = read_category_image(
                        category, near_flowers=index - last_flowers <= 5, capture=pending, read_products=False
                    )
                    if frame is None or address_button_tile(capture) is not None:
                        record_issue("queue-benchmark-capture-interrupted", category, capture)
                        return
                    if flowers:
                        last_flowers = index
                    unchanged = (unchanged + 1 if previous is not None and same_grid_content(previous, frame) else 0)
                    previous = frame
                    snapshots.append((index, capture))
                    yield index, capture
                    if buttons and (expansion_frame is None or not same_grid_content(expansion_frame, frame)):
                        x, y = buttons[0]
                        if try_android_input("tap", str(x), str(y)):
                            acquisition["more_presses"] += 1
                            expansion_frame = frame
                            unchanged = 0
                            previous = pending = None
                            time.sleep(4)
                            acquisition["seconds"] += time.monotonic() - started
                            continue
                    if unchanged >= 2:
                        acquisition["end_seen"] = True
                        return
                    stop_y = 449 if index - last_flowers <= 5 and unchanged == 0 else 260
                    if not try_android_input("swipe", str(width * 155 // 320), str(height * 505 // 640),
                                             str(width * 155 // 320), str(height * stop_y // 640), "490"):
                        record_issue("queue-benchmark-swipe-failed", category, capture)
                        return
                    pending, _, _ = wait_for_grid_to_settle(frame)
                    acquisition["seconds"] += time.monotonic() - started

            @contextmanager
            def native_frame_reader():
                with PersistentReader() as reader:
                    yield lambda capture: set().union(*(reader.read(tile) for tile in column_tiles(capture)))

            @contextmanager
            def cli_frame_reader():
                with ThreadPoolExecutor(max_workers=3) as columns:
                    yield lambda capture: set().union(*columns.map(read_cli, column_tiles(capture)))

            def pipeline(source, workers, senders=1, *, open_reader=native_frame_reader):
                inputs = Queue(maxsize=4)
                outputs = Queue(maxsize=4)
                rows_by_viewport = {}
                durations = []
                delays = []
                failures = []
                started = time.monotonic()

                def read():
                    try:
                        with open_reader() as read_frame:
                            for job in iter(inputs.get, None):
                                index, capture, queued = job
                                began = time.monotonic()
                                try:
                                    rows = read_frame(capture)
                                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                                    failures.append(type(error).__name__)
                                    rows = set()
                                outputs.put((index, rows, queued, began, time.monotonic()))
                    except RuntimeError as error:
                        failures.append(str(error))
                        for _ in iter(inputs.get, None):
                            pass

                def simulated_delivery():
                    for index, rows, queued, began, finished in iter(outputs.get, None):
                        if rows:
                            time.sleep(0.1)
                        rows_by_viewport[index] = rows
                        durations.append(finished - began)
                        delays.append(time.monotonic() - queued)

                blocked = 0.0
                with ThreadPoolExecutor(max_workers=workers) as readers, ThreadPoolExecutor(max_workers=senders) as sinks:
                    readers_done = [readers.submit(read) for _ in range(workers)]
                    sinks_done = [sinks.submit(simulated_delivery) for _ in range(senders)]
                    try:
                        for index, capture in source:
                            now = time.monotonic()
                            inputs.put((index, capture, now))
                            blocked += time.monotonic() - now
                    finally:
                        for _ in readers_done:
                            inputs.put(None)
                        for reader_done in readers_done:
                            reader_done.result()
                        for _ in sinks_done:
                            outputs.put(None)
                        for sink_done in sinks_done:
                            sink_done.result()
                return rows_by_viewport, {
                    "readers": workers, "simulated_senders": senders, "frames": len(rows_by_viewport),
                    "wall_seconds": round(time.monotonic() - started, 3),
                    "reader_seconds": round(sum(durations), 3),
                    "median_frame_latency": round(median(delays), 3) if delays else None,
                    "capture_blocked_seconds": round(blocked, 3), "errors": failures,
                }

            live_rows, live = pipeline(capture_stream(), 1, open_reader=cli_frame_reader)
            if not snapshots:
                raise RuntimeError("No Keemart frames were captured for the queue benchmark")
            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=3) as columns:
                baseline = {index: set().union(*columns.map(read_cli, column_tiles(capture)))
                            for index, capture in snapshots}
            benchmark = {
                "category": category, "language": language, "cpu_count": len(os.sched_getaffinity(0)),
                "captured_frames": len(snapshots), "capture": acquisition,
                "cli_columns_wall_seconds": round(time.monotonic() - started, 3),
                "cli_price_rows": sum(map(len, baseline.values())), "replays": [],
            }
            for label, answers, measures in (
                ("live_cli_one_reader", live_rows, live),
                *((f"replay_cli_{workers}_readers_{senders}_senders",
                   *pipeline(snapshots, workers, senders, open_reader=cli_frame_reader))
                  for workers, senders in ((1, 1), (2, 1), (2, 2))),
                *((f"replay_native_{workers}_readers_1_senders", *pipeline(snapshots, workers))
                  for workers in (1, 2)),
            ):
                measures["configuration"] = label
                measures["price_rows"] = sum(map(len, answers.values()))
                measures["matches_cli"] = sum(len(rows & baseline[index]) for index, rows in answers.items())
                measures["extra_rows"] = sum(len(rows - baseline[index]) for index, rows in answers.items())
                benchmark["replays"].append(measures)
            print("- Queue reader benchmark: " + json.dumps(benchmark, separators=(",", ":")), flush=True)
            coverage["queue_reader_benchmark"] = benchmark
            save_progress()

        skin_section_labels = [
            ("لوشنات وكريمات", "لوشنات و كريمات", "lotions & creams", "lotions and creams"),
            ("أقنعة", "اقنعة", "masks"),
        ]

        def visible_skin_sections(capture):
            import csv
            from collections import defaultdict
            with Image.open(io.BytesIO(capture)) as shot:
                sw, sh = shot.size
                strip = shot.crop((0, sh * 129 // 640, sw, sh * 166 // 640)).convert("RGB")
                icons = shot.crop((0, sh * 133 // 640, sw, sh * 186 // 640)).convert("RGB")
                labels = shot.crop((0, sh * 188 // 640, sw, sh * 225 // 640)).convert("RGB")

            def read_words(tile, psm):
                scaled = tile.convert("L").resize((tile.width * 2, tile.height * 2), Image.Resampling.LANCZOS)
                bitmap = io.BytesIO()
                scaled.save(bitmap, format="PNG")
                try:
                    result = subprocess.run(["tesseract", "stdin", "stdout", "--psm", str(psm), "-l", "ara+eng", "tsv"],
                                            input=bitmap.getvalue(), capture_output=True, timeout=6, check=True)
                except subprocess.SubprocessError:
                    return []
                return [word for word in csv.DictReader(io.StringIO(result.stdout.decode(errors="replace")), delimiter="\t")
                        if word["level"] == "5" and arabic_tab_key(word["text"])]

            alternatives = {arabic_tab_key(text): slot for slot, labels in enumerate(skin_section_labels) for text in labels}
            matches = {}
            lines = defaultdict(list)
            for word in read_words(strip, 11):
                lines[tuple(word[k] for k in ("block_num", "par_num", "line_num"))].append(word)
            for words in lines.values():
                words.sort(key=lambda w: int(w["left"]), reverse=arabic_catalog)
                for i in range(len(words)):
                    for count in range(1, min(4, len(words) - i) + 1):
                        label_words = words[i:i + count]
                        key = arabic_tab_key(" ".join(w["text"] for w in label_words))
                        if key in alternatives:
                            x0 = min(int(w["left"]) for w in label_words)
                            x1 = max(int(w["left"]) + int(w["width"]) for w in label_words)
                            slot = alternatives[key]
                            matches[slot] = (slot, (x0 + x1) // 4, sh * 149 // 640, False)

            # Isolate the selected chip's text from its green border.
            borders = []
            for y0, y1 in ((1, strip.height // 3), (strip.height * 2 // 3, strip.height - 1)):
                best = (0, 0, 0, 0)
                for y in range(y0, y1):
                    start = None
                    for x in range(sw + 1):
                        red, green, blue = strip.getpixel((x, y)) if x < sw else (0, 0, 0)
                        is_border = green >= 95 and green - red >= 40 and green - blue >= 20
                        if is_border and start is None:
                            start = x
                        if not is_border and start is not None:
                            if x - start > best[0]:
                                best = (x - start, start, x, y)
                            start = None
                borders.append(best)
            top, bottom = borders
            overlap = min(top[2], bottom[2]) - max(top[1], bottom[1])
            if overlap >= sw * .065:
                left, right = max(0, min(top[1], bottom[1]) - sw * 3 // 100), min(sw, max(top[2], bottom[2]) + sw * 3 // 100)
                margin = max(2, strip.height // 9)
                tile = strip.crop((left, top[3] + margin, right, bottom[3] - margin))
                words = sorted(read_words(tile, 7), key=lambda w: int(w["left"]), reverse=arabic_catalog)
                key = arabic_tab_key(" ".join(w["text"] for w in words))
                if key in alternatives:
                    slot = alternatives[key]
                    matches[slot] = (slot, (left + right) // 2, sh * 149 // 640, True)
            if not any(item[3] for item in matches.values()):
                # The expanded ribbon puts the labels below the icon row.
                expanded = dict(alternatives)
                expanded[arabic_tab_key("لوشنات")] = 0
                expanded[arabic_tab_key("lotions")] = 0
                for word in read_words(labels, 11):
                    slot = expanded.get(arabic_tab_key(word["text"]))
                    if slot is None:
                        continue
                    x = (2 * int(word["left"]) + int(word["width"])) // 4
                    def border_at(y0, y1):
                        for row in range(y0, y1):
                            pixels = [icons.getpixel((col, row)) for col in range(max(0, x - sw // 32), min(sw, x + sw // 32))]
                            if sum(g >= 75 and g - r >= 36 and g - b >= 19 for r, g, b in pixels) >= sw // 38:
                                return True
                        return False
                    active = border_at(0, icons.height // 7) and border_at(icons.height * 6 // 7, icons.height)
                    matches[slot] = (slot, x, sh * 149 // 640, active)
            return list(matches.values())

        def position_anchor(capture):
            from base64 import b64encode
            from zlib import compress
            with Image.open(io.BytesIO(capture)) as shot:
                w, h = shot.size
                grid = shot.crop((w // 25, h * 220 // 640, w * 24 // 25, h * 566 // 640))
                grid = grid.convert("L").resize((36, 56), Image.Resampling.BILINEAR)
                return b64encode(compress(grid.tobytes(), 3)).decode("ascii")

        def scan_product_grid(category, category_started, *, entered_from_strip, retry=False, grid_deadline, position_checkpoint=None):
            global ocr_card_count, skipped_badges
            grid_started = time.monotonic()
            split_skin = bool(coverage_only and demo and category == "Skin & Face Care")
            from_middle = split_skin and position_checkpoint.current_job[0].endswith("#tail")
            seeking_middle = from_middle
            stop_at_middle = split_skin and not from_middle
            section_probe = {}
            category_cards = set()
            previous_frame = None
            previous_expansion = None
            unchanged = 0
            expansions = 0
            last_flowers = -10
            prior_capture = None
            pre_expansion = set()
            footer_tapped = False
            different_category = None
            rows_before_first_more = None
            more_result_rows = 0
            more_result_pages = 0
            unreadable_tab_frames = 0
            grid_address_taps = set()
            high_discount_views = 0
            verified_category_alerts = set()
            detail_attempted = set()
            detail_retries = {}
            remembered_links_path = alert_report.parent / "keeta-known-links.json"
            try:
                remembered_links = set(json.loads(remembered_links_path.read_text(encoding="utf-8"))) if sku_alert_scan else set()
            except (OSError, ValueError, TypeError):
                remembered_links = set()

            def linked_card_signature(offer):
                import hashlib
                image = verified_alert_fingerprints.get(offer)
                colors = verified_alert_colors.get(offer)
                if not image or not colors:
                    return None
                title = offer[0].casefold().translate(normalized_digits).translate(arabic_letters)
                words = sorted(re.findall(r"[^\W\d_]+|\d+", title))
                if not words:
                    return None
                return hashlib.sha256(json.dumps([category, words, *offer[1:3], image, colors],
                                                 ensure_ascii=False).encode()).hexdigest()

            detail_seconds = 0.0
            detail_link_seconds = 0.0
            detail_links = 0
            completed_detail_checks = 0
            alert_rejections = {}
            stop_reason = "viewport_limit"
            pending_capture = None
            read_cache = {"hits": 0} if optimize_grid else None
            settle_times = []
            benchmark_samples = []
            guarded_swipes = 0
            guarded_backfills = 0
            remember_position = position_checkpoint is not None and coverage_only
            def ribbon_signature(png):
                with Image.open(io.BytesIO(png)) as shot:
                    w,h = shot.size
                    return shot.crop((0,h*88//640,w,h*125//640)).convert("L").resize((180,20)).tobytes()

            def matches_ribbon(png):
                if not original_ribbon:
                    return True
                current = ribbon_signature(png)
                return sum(abs(a-b)>24 for a,b in zip(current,original_ribbon)) < len(current)*.05

            original_ribbon = ribbon_signature(capture_scan_screen(timeout=6)) if coverage_only else None
            after_tap = False
            blocked_buttons = set()
            boundary_seen = False
            position_key = category + ("#tail" if from_middle else "")
            trace = []
            rows_by_page = {}
            candidates_seen = set()
            previous_trace, position_sha = position_checkpoint.load_position(position_key) if remember_position else ([], None)
            replayed_actions = 0
            saved_actions = len(previous_trace)
            save_time = time.monotonic()

            def save_position(force=False):
                nonlocal position_sha, saved_actions, save_time
                if not remember_position or not trace or (not force and
                        (len(trace) - saved_actions < (40 if direct_scan else 24) or time.monotonic() - save_time < 40)):
                    return
                ready = []
                for page_id, digest, gesture in trace:
                    if page_id not in rows_by_page:
                        break
                    ready.append([digest, list(gesture), rows_by_page[page_id]])
                if len(ready) <= saved_actions:
                    return
                updated = position_checkpoint.write_position(position_key, ready, position_sha)
                if updated:
                    position_sha, saved_actions, save_time = updated, len(ready), time.monotonic()
            if remember_position and previous_trace:
                import numpy as np
                import zlib, base64
                def decode(value):
                    return np.frombuffer(zlib.decompress(base64.b64decode(value)), dtype=np.uint8).reshape(56,36).astype(np.int16)

                def closest(old, fresh):
                    # Compare the common rows of product thumbnails and text after vertical alignment.
                    best = np.full(len(old), 256.)
                    for shift in range(-14,15):
                        low, high = max(2, 2-shift), min(54, 54-shift)
                        left, right = old[:, low:high], fresh[low+shift:high+shift]
                        ink = np.minimum(left, right) < 225
                        delta = np.abs(left-right)
                        score = (np.minimum(delta,60)*ink).sum((1,2)) / np.maximum(1, ink.sum((1,2)))
                        score[ink.sum((1,2)) < 170] = 256.
                        best = np.minimum(score, best)
                    index = int(best.argmin())
                    return index, round(float(best[index]),2)


                saved_grids = np.stack([decode(step[0]) for step in previous_trace])
                cursor = 0
                attempts = 0
                unmatched = []
                # Reacquire the saved product rows despite small differences in scroll distance.
                while cursor < len(previous_trace) and attempts < len(previous_trace) * 2:
                    fresh = capture_scan_screen(timeout=6)
                    pending_capture = fresh
                    if address_button_tile(fresh) is not None or has_keemart_header(fresh) or not matches_ribbon(fresh):
                        break
                    high = min(cursor + 6, len(previous_trace))
                    tap_at = next((i for i in range(cursor, high) if previous_trace[i][1][0] == "tap"), None)
                    if tap_at is not None:
                        high = tap_at + 1
                    offset, score = closest(saved_grids[cursor:high], decode(position_anchor(fresh)))
                    index = cursor + offset
                    if score > 13:
                        if len(unmatched) >= 5 or tap_at == cursor:
                            break
                        unmatched.append(fresh)
                        gesture = previous_trace[cursor][1]
                    else:
                        unmatched.clear()
                        for old_index in range(cursor, index):
                            digest, action, old_rows = previous_trace[old_index]
                            page_id = old_index - len(previous_trace)
                            trace.append((page_id, digest, action))
                            rows_by_page[page_id] = old_rows
                            category_cards.update((name, tuple(prices)) for name, prices in old_rows)
                        cursor = index
                        replayed_actions = cursor
                        gesture = previous_trace[index][1]
                        # Re-read the last two positions and rediscover any More button on screen.
                        if index >= len(previous_trace) - 2 or gesture[0] == "tap":
                            break
                    if gesture[0] != "swipe" or not try_android_input(*gesture):
                        break
                    if not unmatched:
                        digest, action, old_rows = previous_trace[cursor]
                        page_id = cursor - len(previous_trace)
                        trace.append((page_id, digest, action))
                        rows_by_page[page_id] = old_rows
                        category_cards.update((name, tuple(prices)) for name, prices in old_rows)
                        if from_middle and category_cards:
                            seeking_middle = False
                        cursor += 1
                        replayed_actions = cursor
                    attempts += 1
                    pending_capture = None
                    time.sleep(.7)
                if unmatched:
                    # Revisit any uncertain interval through the normal reader.
                    for _ in unmatched:
                        try_android_input("swipe", str(width // 2), str(height * 290 // 640),
                                          str(width // 2), str(height * 535 // 640), "520")
                        time.sleep(.7)
                    pending_capture = None
                print(f"- Position resume {category}: {replayed_actions}/{len(previous_trace)} movements, "
                      f"{len(category_cards)} prior reads, {len(unmatched)} unmatched.", flush=True)

            if optimize_grid:
                from itertools import count
                pages = range(36 if category=="Vegetables" else 24) if names_probe else count()
            else:
                pages = range(4 if speed_check else 70 if full_scan else 28)
            from collections import deque
            from concurrent.futures import ThreadPoolExecutor
            from contextlib import nullcontext

            queue = deque()
            queue_metrics = {"frames": 0, "duplicate_frames_skipped": 0, "wait_events": 0,
                             "wait_seconds": 0.0, "reader_seconds": 0.0, "max_pending": 0, "errors": 0}

            def recognize_queued_frame(capture, native_results, card_bounds, followup):
                began = time.monotonic()
                rows = read_queued_price_rows(capture)
                observed, eligible, skipped = native_results
                if full_alerts:
                    collect_visible_alerts(capture, eligible, card_bounds, followup=followup,
                                           rejections=alert_rejections)
                if coverage_only and not direct_scan and eligible:
                    submit_cards(capture, eligible, card_bounds)
                return rows, observed, eligible, skipped, time.monotonic() - began

            def collect_queued_frame(*, measure_wait=False):
                global skipped_badges
                nonlocal more_result_rows
                future, capture, page_number, after_more, high_discount_hint = queue.popleft()
                waiting = measure_wait and not future.done()
                began = time.monotonic()
                try:
                    rows, observed, eligible, skipped, reading_seconds = future.result()
                except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as error:
                    queue_metrics["errors"] += 1
                    record_issue("queued-reader-failed", category, capture)
                    print(f"- Grid {category}: queued reader failed: {type(error).__name__}.", flush=True)
                    return
                finally:
                    if waiting:
                        queue_metrics["wait_events"] += 1
                        queue_metrics["wait_seconds"] += time.monotonic() - began
                queue_metrics["reader_seconds"] += reading_seconds
                listing_names.update(observed)
                qualifying.update(eligible)
                verified_category_alerts.update(eligible)
                skipped_badges += skipped
                if full_alerts and high_discount_hint and not eligible:
                    record_issue("unconfirmed-discount", category, capture)
                new_rows = rows - category_cards
                if after_more:
                    more_result_rows += len(new_rows)
                category_cards.update(rows)
                if remember_position:
                    rows_by_page[page_number] = sorted(new_rows)
                if skin_pilot:
                    candidates_seen.update(eligible)
                print(f"- Grid {category} page {page_number}: {len(new_rows)} new price cards.", flush=True)
                return eligible

            with (ThreadPoolExecutor(max_workers=1) if full_queue_scan else nullcontext()) as price_reader:
                for page in pages:
                    if coverage_only and time.monotonic() >= position_checkpoint.renew_at:
                        if not queue_api.settle("categories",*position_checkpoint.current_job,renew=True,seconds=420):
                            raise SystemExit(75)
                        position_checkpoint.renew_at = time.monotonic()+(165 if direct_scan else 95)
                    if time.monotonic() >= grid_deadline:
                        stop_reason = "job_time_budget"
                        break
                    near_flowers = category == "Fruits & Flowers" and page - last_flowers <= 5
                    read_started = time.monotonic()
                    cache_hits = read_cache["hits"] if read_cache is not None else 0
                    rows, frame, more_buttons, natural_flowers, capture, high_discount_hint = read_category_image(
                        category, near_flowers=near_flowers, capture=pending_capture, read_cache=read_cache,
                        read_products=not full_queue_scan
                    )
                    read_seconds = time.monotonic() - read_started
                    pending_capture = None
                    if frame is None:
                        stop_reason = "unreadable_screen"
                        record_issue("unreadable-grid", category)
                        print(f"- Grid {category}: scan stopped at an unreadable screen.", flush=True)
                        break
                    if address_button_tile(capture) is not None:
                        prompt_nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                        address_visible, tapped_address = confirm_address_prompt(
                            prompt_nodes, grid_address_taps, capture=capture
                        )
                        if address_visible:
                            if not tapped_address:
                                stop_reason = "address_popup_blocked"
                                record_issue("address-popup-blocked", category, capture)
                                break
                            if optimize_grid:
                                previous_frame = None
                                unchanged = 0
                            continue
                    else:
                        grid_address_taps.clear()
                    if coverage_only and not matches_ribbon(capture):
                        time.sleep(.65)
                        fresh = capture_scan_screen(timeout=6)
                        if matches_ribbon(fresh):
                            pending_capture = fresh
                            continue
                        record_issue("changed-ribbon", category, fresh)
                        if after_tap:
                            after_tap = False
                            blocked_buttons.add(previous_expansion)
                            try_android_input("keyevent","KEYCODE_BACK")
                            time.sleep(1)
                            pending_capture = capture_scan_screen(timeout=6)
                            if matches_ribbon(pending_capture):
                                continue
                        stop_reason = "active_category_changed"
                        break
                    after_tap = False
                    if full_queue_scan and has_keemart_header(capture):
                        stop_reason = "returned_to_storefront"
                        record_issue("grid-returned-to-storefront", category, capture)
                        break
                    if (reader_benchmark and rows - category_cards and len(benchmark_samples) < 16
                            and (not benchmark_samples or page + 1 - benchmark_samples[-1]["viewport"] >= 3)):
                        sample = benchmark_grid_readers(capture, rows, read_seconds)
                        benchmark_samples.append({"viewport": page + 1, "more_detected": len(more_buttons), "methods": sample})
                        print("- Reader benchmark sample: " + json.dumps(benchmark_samples[-1], separators=(",", ":")), flush=True)
                    if strict_arabic and page > 0 and not optimize_grid:
                        active_category = category_for_tab(selected_category_tab(capture), tolerate_ocr=True)
                        if active_category and active_category != category:
                            if active_category == different_category:
                                stop_reason = "active_category_changed"
                                print(f"- Grid {category}: moved into {active_category}.", flush=True)
                                break
                            different_category = active_category
                            time.sleep(1)
                            continue
                        different_category = None
                        if not active_category:
                            unreadable_tab_frames += 1
                            if page % 5 == 0 and not keeta_ui(compressed_only=True, dump_timeout=5):
                                stop_reason = "keeta_ui_unavailable"
                                record_issue("keeta-ui-unavailable", category, capture)
                                break
                    active_section = None
                    if seeking_middle or stop_at_middle:
                        with Image.open(io.BytesIO(capture)) as ribbon_shot:
                            band = ribbon_shot.crop((0, height * 129 // 640, width, height * 166 // 640))
                            band = band.convert("RGB").resize((64, 12)).tobytes()
                        if band not in section_probe:
                            section_probe[band] = next((tab[0] for tab in visible_skin_sections(capture) if tab[3]), None)
                        active_section = section_probe[band]
                        if active_section == 0 and not boundary_seen:
                            boundary_seen = True
                            record_issue("skin-overlap",category,capture)
                        if seeking_middle and active_section == 0:
                            seeking_middle = False
                            print("- Reached the lotions and creams section by vertical scrolling.", flush=True)
                    if seeking_middle and remember_position:
                        rows_by_page[page + 1] = []
                    if full_queue_scan and not seeking_middle:
                        while queue and queue[0][0].done():
                            collect_queued_frame()
                        duplicate = read_cache["hits"] > cache_hits
                        if duplicate:
                            queue_metrics["duplicate_frames_skipped"] += 1
                            if remember_position:
                                rows_by_page[page + 1] = []
                        else:
                            inspect_frame = detail_pilot
                            if sku_alert_scan and (direct_scan or not coverage_only) and not inspect_frame:
                                with Image.open(io.BytesIO(capture)) as source:
                                    badge_screen = card_analysis_image(source.convert("RGB"))
                                cols = grid_columns(badge_screen)
                                inspect_frame = any(colored_discount_badges(badge_screen, column,cols)[1] for column in range(cols))
                                if names_probe:
                                    print("- Layout",category,page,cols,inspect_frame,flush=True)
                                    if category=="Vegetables":
                                        record_issue("layout-"+str(page),category,capture)
                            if inspect_frame:
                                while queue:
                                    collect_queued_frame(measure_wait=True)
                            if len(queue) >= 4:
                                collect_queued_frame(measure_wait=True)
                            native = (set(), set(), 0)
                            native_boxes = {}
                            followup = None
                            if full_alerts and high_discount_hint:
                                high_discount_views += 1
                                try:
                                    repeated = capture_scan_screen(timeout=5)
                                    if address_button_tile(repeated) is None:
                                        followup = repeated
                                except (OSError, subprocess.SubprocessError):
                                    pass
                            after_more = rows_before_first_more is not None and more_result_pages < 4
                            future = price_reader.submit(recognize_queued_frame, capture,
                                                         native, native_boxes, followup)
                            queue.append((future, capture, page + 1, after_more, high_discount_hint))
                            queue_metrics["frames"] += 1
                            queue_metrics["max_pending"] = max(queue_metrics["max_pending"], len(queue))
                            if inspect_frame:
                                offers = collect_queued_frame() or set()
                                candidates = sorted((offer for offer in offers if offer not in verified_alerts
                                                     and detail_retries.get(offer, 0) < (1 if detail_pilot else 2)),
                                                    key=lambda item: (-item[3], item))
                                aligned_capture = None
                                restored = True
                                for offer in candidates:
                                    if detail_pilot and (completed_detail_checks >= 3 or len(detail_attempted) >= 6):
                                        break
                                    detail_attempted.add(offer)
                                    detail_retries[offer] = detail_retries.get(offer, 0) + 1
                                    save_alert_photos(capture, {offer}, native_boxes)
                                    if direct_scan and not new_direct_offer(offer):
                                        continue
                                    signature = linked_card_signature(offer) if sku_alert_scan else None
                                    if signature and signature in remembered_links:
                                        print("- Previously verified card skipped while restoring this category.", flush=True)
                                        restored = True
                                        continue
                                    print(f"- Keemart detail trial candidate {len(detail_attempted)}: "
                                          f"{offer[1]}/{offer[2]} SAR at {offer[3]}%.", flush=True)
                                    detail_started = time.monotonic()
                                    try:
                                        details, restored, aligned_capture = best_visible_details(capture, offer, native_boxes[offer], category)
                                    except (OSError, subprocess.SubprocessError, ValueError):
                                        details, restored = None, False
                                    elapsed = time.monotonic() - detail_started
                                    detail_seconds += elapsed
                                    detail_link_seconds += details.get("link_seconds", 0) if details else 0
                                    linked = bool(details and details["share_link"] and re.fullmatch(r"sku:[0-9]{5,20}", details["product_id"] or ""))
                                    detail_links += int(linked)
                                    if names_probe:
                                        print("- Complete alert",category,linked, bool(details and details.get("photo")),flush=True)
                                    if direct_scan and (not linked or not details.get("photo")):
                                        if details:
                                            verified_alert_details[offer] = details if linked else dict(details,share_link=None,product_id=None)
                                        verified_alerts.add(offer)
                                        publish_verified_alerts()
                                        print("- Sending best available verified data",category,flush=True)
                                    elif details and offer in verified_alert_photos and (linked or not sku_alert_scan):
                                        completed_detail_checks += 1
                                        verified_alert_details[offer] = details
                                        verified_alerts.add(offer)
                                        publish_verified_alerts()
                                        if signature:
                                            remembered_links.add(signature)
                                            memory_pending = remembered_links_path.with_suffix(".tmp")
                                            memory_pending.write_text(json.dumps(sorted(remembered_links)), encoding="utf-8")
                                            memory_pending.replace(remembered_links_path)
                                        print("- Keemart detail trial result: " + json.dumps({
                                            "name": details["name"], "size": details["size"],
                                            "product_id_exposed": bool(details["product_id"]),
                                            "product_id": details["product_id"] if product_link_probe or skin_pilot else None,
                                            "official_link_exposed": bool(details["share_link"]),
                                            "share_control_opened": details.get("share_control_opened", False),
                                            "copy_link_pressed": details.get("copy_link_pressed", False),
                                            "copied_link": share_preview(details["share_link"]) if product_link_probe else None,
                                            "same_link_twice": details.get("same_link_twice", False),
                                            "second_copy_pressed": details.get("second_copy_pressed", False),
                                            "second_product_id": details.get("second_product_id"),
                                            "same_product_id_twice": details.get("same_product_id_twice", False),
                                            "detail_seconds": round(elapsed, 2),
                                            "link_seconds": details.get("link_seconds"),
                                            "detail_photo": details.get("photo"),
                                            "previous": offer[2], "current": offer[1], "percent": offer[3],
                                            "image": verified_alert_photos[offer],
                                        }, ensure_ascii=False), flush=True)
                                    else:
                                        print(f"- Keemart detail trial could not verify the required product data after {elapsed:.1f}s.", flush=True)
                                    if not restored or aligned_capture is not None:
                                        break
                                if names_probe and len(detail_attempted)>=2:
                                    stop_reason = "title_probe_complete"
                                    break
                                if detail_pilot and (completed_detail_checks >= 3 or len(detail_attempted) >= 6):
                                        stop_reason = "detail_pilot_complete"
                                        break
                                if aligned_capture is not None:
                                    pending_capture = aligned_capture
                                    unchanged = 0
                                    read_cache.pop("key", None)
                                    print("- Re-reading the overlapping list viewport after product details.", flush=True)
                                    continue
                                if candidates and not restored:
                                    stop_reason = "detail_grid_not_restored"
                                    record_issue(stop_reason, category)
                                    break
                    elif not full_queue_scan and full_alerts and high_discount_hint:
                        high_discount_views += 1
                        native_boxes = {}
                        observed, eligible, skipped = verify_cards(keeta_ui(compressed_only=True, dump_timeout=6),
                                                                   card_bounds=native_boxes)
                        collect_visible_alerts(capture, eligible, native_boxes)
                        if not eligible:
                            record_issue("unconfirmed-discount", category, capture)
                        listing_names.update(observed)
                        qualifying.update(eligible)
                        verified_category_alerts.update(eligible)
                        skipped_badges += skipped
                        print(f"- Grid {category}: {len(eligible)} offers verified on cards in a high-discount viewport.", flush=True)
                    expanded_previous_view = prior_capture is not None
                    flower_card = any(re.search(r"\brose\b|\bcarnation\b|\bbouquet\b|باقة\s+ورد|ورد\s+(?:طبيعي|أبيض|أحمر)",
                                                name, re.I) for name, _ in rows)
                    if natural_flowers or flower_card:
                        last_flowers = page
                        print(f"- Grid {category}: flower section detected on page {page + 1}.", flush=True)
                        if expansions == 0:
                            diagnostic.write_bytes(capture)
                    if prior_capture is not None:
                        with Image.open(io.BytesIO(prior_capture)) as before, Image.open(io.BytesIO(capture)) as after:
                            proof = Image.new("RGB", (before.width + after.width, max(before.height, after.height)), "white")
                            proof.paste(before, (0, 0))
                            proof.paste(after, (before.width, 0))
                            proof.save(diagnostic)
                        prior_capture = None
                        print(f"- Grid {category}: {len(rows - pre_expansion)} additional card reads after waiting four seconds on the same page.", flush=True)
                    after_expansion = rows_before_first_more is not None and more_result_pages < 4
                    if after_expansion:
                        more_result_pages += 1
                    if not full_queue_scan:
                        new_rows = rows - category_cards
                        if after_expansion:
                            more_result_rows += len(new_rows - rows_before_first_more)
                        category_cards.update(rows)
                        print(f"- Grid {category} page {page + 1}: {len(new_rows)} new price cards.", flush=True)
                        for name, prices in sorted(new_rows):
                            print(f"- Grid card {category}: {name} | SAR {', '.join(prices)}", flush=True)
                    if optimize_grid and previous_frame is not None:
                        same_content = same_grid_content(previous_frame, frame)
                    else:
                        same_content = frame == previous_frame
                    unchanged = unchanged + 1 if same_content else 0
                    previous_frame = frame
                    if more_buttons:
                        print(f"- Grid {category}: {len(more_buttons)} More controls on page {page + 1}.", flush=True)
                    if not more_buttons and not footer_tapped and 0 <= page - last_flowers <= 2:
                        with Image.open(io.BytesIO(capture)) as full:
                            footer = full.convert("L")
                            pixels = [footer.getpixel((width * x // 320, height * 600 // 640))
                                      for x in range(108, 213)]
                            sides = [footer.getpixel((width * x // 320, height * 600 // 640))
                                     for x in (80, 90, 230, 240)]
                            light_fill = sum(215 <= level <= 248 for level in pixels) >= 77
                            dark_label = any(level < 125 for level in pixels[24:83])
                            if light_fill and dark_label and min(sides) > 247:
                                more_buttons = [(width // 2, height * 606 // 640)]
                                footer_tapped = True
                                print("- Located the flower More footer below the delivery banner.", flush=True)
                    if coverage_only and more_buttons:
                        # A More control is centered below all columns, never between two cards.
                        valid = [(x,y) for x,y in more_buttons if abs(x-width//2) <= width*.105]
                        if not valid:
                            record_issue("off-center-more", category, capture)
                        more_buttons = valid
                    if more_buttons and frame != previous_expansion and frame not in blocked_buttons:
                        x, y = more_buttons[0]
                        previous_expansion = frame
                        if try_android_input("tap", str(x), str(y)):
                            after_tap = True
                            if coverage_only:
                                record_issue("selected-more",category,capture)
                            expansions += 1
                            prior_capture = capture
                            pre_expansion = rows
                            if rows_before_first_more is None:
                                rows_before_first_more = set(category_cards)
                            print(f"- Grid {category}: selected Show more ({expansions}).", flush=True)
                            if remember_position:
                                trace.append((page + 1, position_anchor(capture), ("tap", str(x), str(y))))
                                save_position()
                            if ten_category_pilot:
                                previous_frame = None
                                unchanged = 0
                            time.sleep(4)
                            continue
                    if stop_at_middle and boundary_seen and active_section == 1:
                        stop_reason = "skin_middle_boundary"
                        record_issue("skin-middle-boundary", category, capture)
                        break
                    if unchanged >= 2:
                        stop_reason = "skin_middle_not_seen" if seeking_middle else "no_screen_movement"
                        print(f"- Grid {category}: no screen movement after two scrolls.", flush=True)
                        break
                    reading_expansion = rows_before_first_more is not None and more_result_pages < 4
                    swipe_end = 449 if expanded_previous_view or (full_scan and reading_expansion) else (
                        449 if near_flowers else 407 if page - last_flowers <= 4 else 260
                    )
                    if optimize_grid and unchanged == 1:
                        swipe_end = 260
                    if full_queue_scan and full_alerts:
                        minimum_end = 375
                        if fast_grid and not paired_validation and swipe_end <= 325 and not short_swipe_for_card_photo(capture):
                            minimum_end = 325
                        long_swipe_eligible = swipe_end <= 325
                        swipe_end = max(minimum_end, swipe_end)
                    else:
                        long_swipe_eligible = swipe_end <= 325
                    guarded = paired_validation and fast_grid and long_swipe_eligible and not (
                        more_buttons or reading_expansion or near_flowers or unchanged or high_discount_hint
                        or short_swipe_for_card_photo(capture))
                    if guarded:
                        swipe_end = 344
                    gesture = ("swipe", str(width * 155 // 320), str(height * 505 // 640),
                               str(width * 155 // 320), str(height * swipe_end // 640), "490")
                    moved = try_android_input(*gesture)
                    if not moved and full_queue_scan:
                        try:
                            after_failure = capture_scan_screen()
                            moved = (not same_grid_content(frame, grid_fingerprint(after_failure))
                                     or try_android_input(*gesture))
                        except (OSError, subprocess.SubprocessError):
                            pass
                    if not moved:
                        stop_reason = "swipe_failed"
                        record_issue("grid-swipe-failed", category, capture)
                        break
                    if remember_position:
                        if skin_pilot and ribbon_part == 0 and not trace:
                            record_issue("initial-saved-position", category, capture)
                        trace.append((page + 1, position_anchor(capture), gesture))
                        save_position()
                    if optimize_grid:
                        pending_capture, seconds, early = wait_for_grid_to_settle(frame)
                        settle_times.append((round(seconds, 4), early))
                        if guarded:
                            guarded_swipes += 1
                            if pending_capture and same_grid_content(grid_fingerprint(capture), grid_fingerprint(pending_capture)):
                                continue
                            if not verified_scroll_overlap(capture, pending_capture):
                                guarded_backfills += 1
                                reverse = ("swipe", str(width * 155 // 320), str(height * 340 // 640),
                                           str(width * 155 // 320), str(height * 503 // 640), "520")
                                origin = grid_fingerprint(capture)
                                if try_android_input(*reverse):
                                    time.sleep(.65)
                                    returned = capture_scan_screen(timeout=6)
                                    if same_grid_content(origin, grid_fingerprint(returned)):
                                        safe = ("swipe", str(width * 155 // 320), str(height * 505 // 640),
                                                str(width * 155 // 320), str(height * 375 // 640), "490")
                                        if try_android_input(*safe):
                                            pending_capture, seconds, early = wait_for_grid_to_settle(origin)
                                            settle_times.append((round(seconds, 4), early))
                                            continue
                                stop_reason = "scroll_overlap_unverified"
                                record_issue(stop_reason, category, pending_capture)
                                break
                    else:
                        time.sleep(1.2)
                else:
                    if not speed_check:
                        record_issue("viewport-limit", category, capture)
                    print(f"- Grid {category}: reached the viewport limit.", flush=True)
                drain_started = time.monotonic()
                while queue:
                    collect_queued_frame()
                queue_metrics["final_drain_seconds"] = round(time.monotonic() - drain_started, 3)
            save_position(force=True)
            if names_probe:
                print("- Probe rejects",category,alert_rejections,flush=True)
                print("- Title check finished",category, len(detail_attempted), "attempts",detail_links,"links",flush=True)
                raise SystemExit(0)
            if skin_pilot:
                print("- Skin lane result: " + json.dumps({
                    "role": "coverage" if coverage_only else "links", "worker": ribbon_part,
                    "state": stop_reason, "cards": len(category_cards), "more": expansions,
                    "candidates": len(candidates_seen), "verified_links": detail_links,
                    "resumed_movements": replayed_actions, "saved_movements": saved_actions,
                    "seconds": round(time.monotonic() - grid_started, 1),
                }), flush=True)
            if category == "Fruits & Flowers" and last_flowers >= 0 and not expansions and not speed_check:
                record_issue("more-not-found", category)
            print(f"- Grid {category}: {expansions} Show more buttons selected.", flush=True)
            ocr_card_count += len(category_cards)
            if full_scan or flower_check or optimize_grid:
                coverage["categories"][category] = {
                    "status": stop_reason, "products_visible": bool(category_cards), "seconds": round(time.monotonic()-category_started, 1),
                    "attempt": 2 if retry else 1,
                    "entered_via": "category_strip" if entered_from_strip else "storefront",
                    "navigation_seconds": round(grid_started-category_started, 1),
                    "reading_seconds": round(time.monotonic()-grid_started, 1),
                    "viewports": page + 1, "more_presses": expansions,
                    "new_card_reads_after_more": more_result_rows,
                    "unreadable_tab_frames": unreadable_tab_frames,
                    "possible_high_discount_viewports": high_discount_views,
                    "verified_alert_count": len(verified_category_alerts),
                    "alert_rejections": alert_rejections,
                    "resumed_movements": replayed_actions,
                    "saved_movements": saved_actions,
                    "detail_checks": completed_detail_checks,
                    "detail_attempts": len(detail_attempted),
                    "detail_links": detail_links,
                    "detail_seconds": round(detail_seconds, 2),
                    "detail_link_seconds": round(detail_link_seconds, 2),
                    "guarded_swipes": guarded_swipes,
                    "guarded_backfills": guarded_backfills,
                    "scroll_settle": {
                        "swipes": len(settle_times), "seconds": round(sum(t for t, _ in settle_times), 2),
                        "settled_early": sum(early for _, early in settle_times),
                        "identical_reads_reused": read_cache["hits"] if read_cache is not None else 0,
                    },
                    "reader_benchmark_samples": benchmark_samples,
                    "reader_queue": queue_metrics if full_queue_scan else None,
                    "cards": [{"name": name, "prices_as_read": list(prices)} for name, prices in sorted(category_cards)],
                }
                save_progress()
            if optimize_grid:
                print("- Grid settling: " + json.dumps(coverage["categories"][category]["scroll_settle"]), flush=True)
            if full_queue_scan:
                print(f"- Reader queue {category}: " + json.dumps(queue_metrics), flush=True)
                if alert_rejections:
                    print(f"- Alert rejections {category}: " + json.dumps(alert_rejections), flush=True)
            if speed_validation:
                from hashlib import sha256
                def digest(parts):
                    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]
                sizes = []
                for offer in verified_category_alerts:
                    name = verified_alert_photos.get(offer)
                    if name:
                        with Image.open(alert_report.parent / "keeta-alert-images" / name) as photo:
                            sizes.append([photo.width, photo.height])
                report = {
                    "category": category, "fast": fast_grid, "arabic": arabic_catalog, "end": stop_reason,
                    "seconds": round(time.monotonic() - grid_started, 1), "more": expansions,
                    "after_more": more_result_rows, "captures": queue_metrics["frames"], "errors": queue_metrics["errors"],
                    "cards": sorted({digest((category_key(name), prices)) for name, prices in category_cards if category_key(name)}),
                    "price_rows": sorted({digest(prices) for _, prices in category_cards}),
                    "offers": sorted({digest(offer[1:4]) for offer in verified_category_alerts}),
                    "photos": sizes,
                }
                print("- Keemart speed comparison " + json.dumps(report, separators=(",", ":")), flush=True)
            print(f"- Timing: {category} grid took {time.monotonic() - category_started:.1f}s; "
                  f"observed price cards: {len(category_cards)}", flush=True)
            print(f"- {category} timing split: {grid_started-category_started:.1f}s navigation, "
                  f"{time.monotonic()-grid_started:.1f}s reading.", flush=True)

        def balanced_ribbon_parts(names, workers=4):
            # Planning estimates in seconds from prior scan timings and saved card counts.
            # Wall seconds including navigation and all attempts in run 49283555259.
            category_seconds = {
                "Body & Shower": 4010,
                "Cooking Needs": 2866,
                "Sauces & Dressings": 2479,
                "Skin & Face Care": 2181,
                "Biscuits & Cookies": 2167,
                "Perfumes": 2157,
                "Breakfast": 2057,
                "Salty Snacks": 1942,
                "Makeup": 1845,
                "Hair Care": 1671,
                "Chocolate": 1445,
                "Frozen Food": 1272,
                "Pet Food": 1259,
                "Imports": 1205,
                "Candies & Gums": 1204,
                "Cleaning": 953,
                "Nuts & Dried Fruits": 901,
                "Diapers & Wipes": 901,
                "Cheese & Butter": 865,
                "Coffee": 808,
                "Bread & Bakery": 787,
                "Sweets": 786,
                "Healthy Drinks": 765,
                "Canned Food": 759,
                "Deodorants": 737,
                "Oral Care": 734,
                "Juices": 718,
                "Soft Drinks": 704,
                "Milk": 696,
                "Laundry": 691,
                "Spices & Seasoning": 668,
                "Baby Food": 656,
                "Pasta, Rice & Grains": 646,
                "Disposables": 609,
                "Dairy & Eggs": 597,
                "Flour & Baking Needs": 566,
                "Pet Supplies": 563,
                "Cake&Bread": 551,
                "Formula": 548,
                "Organic & Healthy Food": 544,
                "Toiletries & Accessories": 539,
                "Ice Cream": 518,
                "Specialty Coffee": 509,
                "Spread, Honey & Jam": 493,
                "Mobile & Computer Accessories": 481,
                "Korean Beauty": 476,
                "Fruits & Flowers": 471,
                "Feminine Care": 457,
                "Vegetables": 437,
                "المستلزمات الطبية": 432,
                "Lenses": 427,
                "Tea": 413,
                "Stationery": 392,
                "Kitchen Appliances": 382,
                "Instant Foods": 379,
                "Deli delights": 359,
                "Elderly Care": 353,
                "Water & lce": 336,
                "Tissues & Rolls": 335,
                "Frozen Poultry & Meat": 322,
                "Energy Drinks & Malt": 314,
                "Home Appliances": 297,
                "Poultry": 290,
                "Supplements": 290,
                "Makeup Tools & Accessories": 277,
                "First Aid": 267,
                "Ready to Eat": 265,
                "Sports & Nutrition": 254,
                "Outdoor": 246,
                "Kitchen Tools": 243,
                "Household Care": 221,
                "Family Care & Planning": 218,
                "Pain Relief": 218,
                "Shaving Care": 215,
                "Headphones & Speakers": 198,
                "Pet Treat": 191,
                "Beef&Lamb": 185,
                "Seafood": 117,
                "Medical Devices": 116,
            }
            if not workers:
                return sorted(names, key=lambda name: (name != "Perfumes", -category_seconds.get(name,150)))
            groups = [[] for _ in range(workers)]
            workload = [0] * workers
            part_size, extra = divmod(len(names), len(groups))
            capacity = [part_size + (part < extra) for part in range(len(groups))]
            for name in sorted(names, key=lambda category: -category_seconds.get(category, 150)):
                part = min((i for i in range(len(groups)) if len(groups[i]) < capacity[i]),
                           key=lambda i: (workload[i], i))
                groups[part].append(name)
                workload[part] += category_seconds.get(name, 150)
            return [[name for name in names if name in group] for group in groups], workload

        class ScanCheckpoint:
            def __init__(self, part, phase=""):
                from urllib.request import Request, urlopen
                from urllib.error import HTTPError
                from base64 import b64decode, b64encode

                repo = os.environ["GITHUB_REPOSITORY"]
                run = os.environ["GITHUB_RUN_ID"]
                if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not run.isdecimal() or not 0 <= part < (16 if direct_scan else 10 if skin_pilot else int(os.environ.get("KEETA_RIBBON_PART_COUNT", "2"))):
                    raise RuntimeError("Invalid checkpoint identifier")
                self.request, self.urlopen, self.http_error = Request, urlopen, HTTPError
                self.b64decode, self.b64encode = b64decode, b64encode
                checkpoint_base = f"https://api.github.com/repos/{repo}/contents/scans"
                if phase not in ("", "-baseline", "-fast"):
                    raise RuntimeError("Invalid checkpoint phase")
                self.url = f"{checkpoint_base}/{run}/part-{part}{phase}.json"
                self.branch = "keemart-alert-history"
                self.headers = {
                    "Authorization": "Bearer " + os.environ["KEEMART_CHECKPOINT_TOKEN"],
                    "Accept": "application/vnd.github+json",
                    "Content-Type": "application/json",
                }
                self.completed, self.sha = self.read()
                self.dirty = False

                resume_run = os.environ.get("KEEMART_RESUME_RUN", "")
                if resume_run and resume_run != run and not self.sha:
                    if not resume_run.isdecimal():
                        raise RuntimeError("Invalid source run for checkpoint")
                    self.completed, source_sha = self.read(f"{checkpoint_base}/{resume_run}/part-{part}.json")
                    if not source_sha and resume_run == "49122130606" and part == 3:
                        print("- The original worker had no completed categories to restore.", flush=True)
                    elif not source_sha:
                        raise RuntimeError(f"Checkpoint for source run {resume_run}, part {part} was not found")
                    self.dirty = True
                    self.flush()

            def read(self, url=None):
                try:
                    req = self.request((url or self.url) + "?ref=" + self.branch, headers=self.headers)
                    with self.urlopen(req, timeout=10) as response:
                        envelope = json.load(response)
                        state = json.loads(self.b64decode(envelope["content"]))
                        return state["completed"], envelope["sha"]
                except self.http_error as error:
                    if error.code == 404:
                        return {}, None
                    raise

            def position_url(self, category):
                from hashlib import sha256
                key = sha256(category.encode()).hexdigest()[:16]
                if skin_pilot:
                    return self.url.rsplit("/",1)[0] + f"/positions/{key}.json"
                return self.url.removesuffix(".json") + f"-positions/{key}.json"

            def load_position(self, category):
                try:
                    req = self.request(self.position_url(category) + "?ref=" + self.branch, headers=self.headers)
                    with self.urlopen(req, timeout=8) as response:
                        item = json.load(response)
                    if not item.get("content") and item.get("sha"):
                        blob = self.url.split("/contents/")[0] + "/git/blobs/" + item["sha"]
                        with self.urlopen(self.request(blob,headers=self.headers),timeout=15) as response:
                            item = json.load(response)
                    state = json.loads(self.b64decode(item["content"]))
                    if state.get("version") == 2 and state.get("category") == category:
                        return state["steps"], item["sha"]
                    return [], item["sha"]
                except (OSError, ValueError, KeyError):
                    return [], None

            def write_position(self, category, trace, sha):
                state = {"version": 2, "category": category, "steps": trace}
                data = self.b64encode(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()).decode()
                payload = {"message": "Save Keemart category position", "branch": self.branch, "content": data}
                if sha:
                    payload["sha"] = sha
                try:
                    req = self.request(self.position_url(category), method="PUT", headers=self.headers,
                                       data=json.dumps(payload).encode())
                    with self.urlopen(req, timeout=8) as response:
                        return json.load(response)["content"]["sha"]
                except (OSError, ValueError, KeyError):
                    print("- The category position could not be saved on this attempt.", flush=True)
                    return None

            def mark_complete(self, category, row):
                self.completed[category] = {
                    "status": row.get("status", "no_screen_movement"),
                    "products_visible": bool(row.get("products_visible")),
                    "card_reads": len(row.get("cards", [])),
                    "more_presses": row.get("more_presses", 0),
                    "verified_alert_count": row.get("verified_alert_count", 0),
                    "reading_seconds": row.get("reading_seconds", 0),
                    "navigation_seconds": row.get("navigation_seconds", 0),
                    "detail_checks": row.get("detail_checks", 0),
                    "detail_links": row.get("detail_links", 0),
                    "detail_seconds": row.get("detail_seconds", 0),
                    "detail_link_seconds": row.get("detail_link_seconds", 0),
                    "queue_wait_seconds": (row.get("reader_queue") or {}).get("wait_seconds", 0),
                    "viewports": row.get("viewports", 0),
                    "scroll_settle_seconds": row.get("scroll_settle", {}).get("seconds", 0),
                }
                self.dirty = True
                self.flush()

            def flush(self):
                if not self.dirty:
                    return True
                for attempt in range(3):
                    blob = self.b64encode(json.dumps({"completed": self.completed}, ensure_ascii=False,
                                                     separators=(",", ":")).encode()).decode()
                    payload = {"message": "Save Keemart scan checkpoint", "branch": self.branch, "content": blob}
                    if self.sha:
                        payload["sha"] = self.sha
                    try:
                        req = self.request(self.url, method="PUT", headers=self.headers,
                                           data=json.dumps(payload).encode())
                        with self.urlopen(req, timeout=10) as response:
                            self.sha = json.load(response)["content"]["sha"]
                        self.dirty = False
                        return True
                    except self.http_error as error:
                        if error.code in (409, 422):
                            try:
                                remote, self.sha = self.read()
                                self.completed = {**remote, **self.completed}
                            except (OSError, ValueError, KeyError):
                                pass
                        elif error.code in (401, 403):
                            break
                    except (OSError, ValueError, KeyError):
                        pass
                    if attempt < 2:
                        time.sleep(attempt + 1)
                print("- GitHub checkpoint write will retry after the next completed category.", flush=True)
                return False

        def sequential_ribbon_trial(storefront_nodes):
            trial_started = time.monotonic()
            global consecutive_failures
            phase = ("-fast" if fast_grid else "-baseline") if paired_validation else ""
            checkpoint = ScanCheckpoint(ribbon_part, phase) if full_queue_scan else None
            trial_stop = deadline if ten_category_pilot or full_queue_scan else min(deadline, trial_started + 24 * 60)
            pilot_targets = ("Fruits & Flowers", "Vegetables", "Poultry", "Beef&Lamb", "Milk",
                             "Dairy & Eggs", "Cheese & Butter", "Bread & Bakery",
                             "Deli delights", "Ready to Eat")
            if full_queue_scan:
                coverage["planned_categories"] = [
                    "Fruits & Flowers", "Vegetables", "Poultry", "Beef&Lamb",
                    "Milk", "Dairy & Eggs", "Cheese & Butter", "Bread & Bakery",
                    "Deli delights", "Ready to Eat", "Seafood", "Imports",
                    "Frozen Food", "Frozen Poultry & Meat", "Pasta, Rice & Grains", "Cooking Needs",
                    "Sauces & Dressings", "Spices & Seasoning", "Spread, Honey & Jam", "Flour & Baking Needs",
                    "Canned Food", "Instant Foods", "Breakfast", "Organic & Healthy Food",
                    "Water & lce", "Juices", "Soft Drinks", "Energy Drinks & Malt",
                    "Specialty Coffee", "Coffee", "Tea", "Healthy Drinks",
                    "Chocolate", "Biscuits & Cookies", "Cake&Bread", "Candies & Gums",
                    "Sweets", "Ice Cream", "Salty Snacks", "Nuts & Dried Fruits",
                    "Korean Beauty", "Makeup", "Lenses", "Makeup Tools & Accessories",
                    "Skin & Face Care", "Perfumes", "Hair Care", "Body & Shower",
                    "Deodorants", "Oral Care", "Shaving Care", "Feminine Care",
                    "Supplements", "المستلزمات الطبية", "First Aid", "Medical Devices",
                    "Family Care & Planning", "Sports & Nutrition", "Elderly Care", "Pain Relief",
                    "Formula", "Baby Food", "Diapers & Wipes", "Toiletries & Accessories",
                    "Laundry", "Cleaning", "Tissues & Rolls", "Disposables",
                    "Household Care", "Kitchen Tools", "Outdoor", "Stationery",
                    "Pet Food", "Pet Treat", "Pet Supplies", "Mobile & Computer Accessories",
                    "Headphones & Speakers", "Kitchen Appliances", "Home Appliances",
                ]
                if skin_pilot:
                    all_names = coverage["planned_categories"]
                    if len(set(all_names)) != 79:
                        raise SystemExit(64)
                    plan = ["Vegetables","Cheese & Butter","Perfumes","Biscuits & Cookies"] if names_probe else ["Skin & Face Care#head","Skin & Face Care#tail"] if demo else balanced_ribbon_parts(all_names,0)
                    def initialize(groups):
                        if groups:
                            return None
                        groups.update({name: {"state":"ready","attempts":0} for name in plan})
                        return True
                    queue_api.update("categories", initialize)
                    job = queue_api.claim("categories",seconds=420)
                    if not job:
                        groups,_ = queue_api.read("categories")
                        if all(task["state"]=="done" for task in groups.values()):
                            raise SystemExit(0)
                        while time.monotonic() < deadline:
                            time.sleep(30 if direct_scan else 90)
                            groups,_ = queue_api.read("categories")
                            if all(task["state"]=="done" for task in groups.values()):
                                raise SystemExit(0)
                            if any(task["state"]!="done" and task.get("until",0) <= time.time() for task in groups.values()):
                                break
                        return
                    selected, lease = job
                    if selected not in plan:
                        raise SystemExit(64)
                    checkpoint.current_job = (selected,lease["attempts"])
                    selected = selected.split("#")[0]
                    coverage["planned_categories"] = [selected]
                    checkpoint.renew_at = time.monotonic()+(165 if direct_scan else 95)
                    print("- Assigned category",selected,"attempt",lease["attempts"],flush=True)
                elif recovery_groups:
                    if ribbon_part >= len(recovery_groups):
                        raise SystemExit(64)
                    assigned = set(recovery_groups[ribbon_part])
                    coverage["planned_categories"] = [name for name in coverage["planned_categories"] if name in assigned]
                    if set(coverage["planned_categories"]) != assigned:
                        raise ValueError("Unrecognized category in the continuation assignment")
                    parent = checkpoint.url.split("/scans/", 1)[0]
                    for source_run, source_part in (("49122130606", 0), ("49142155964", 0)):
                        completed, _ = checkpoint.read(f"{parent}/scans/{source_run}/part-{source_part}.json")
                        for category, row in completed.items():
                            if category in assigned and category not in checkpoint.completed and not skin_pilot:
                                checkpoint.completed[category] = row
                                checkpoint.dirty = True
                elif detail_pilot:
                    coverage["planned_categories"] = [["Skin & Face Care"], ["Canned Food"]][ribbon_part]
                elif speed_validation:
                    makeup = ribbon_part == 0 if paired_validation else ribbon_part < 2
                    coverage["planned_categories"] = [("Fruits & Flowers" if makeup else "Poultry") if paired_validation
                                                      else ("Makeup" if makeup else "Biscuits & Cookies")]
                elif ribbon_part_count in (4, 8) and not alert_probe:
                    parts, estimates = balanced_ribbon_parts(coverage["planned_categories"], ribbon_part_count)
                    coverage["planned_categories"] = parts[ribbon_part]
                    coverage["planned_read_seconds"] = estimates[ribbon_part]
                    print(f"- Estimated category reading for parallel parts: {estimates}s.", flush=True)
                else:
                    part_size = (len(coverage["planned_categories"]) + ribbon_part_count - 1) // ribbon_part_count
                    start = ribbon_part * part_size
                    coverage["planned_categories"] = coverage["planned_categories"][start + resume_offset:start + part_size]
                if alert_probe and not skin_pilot:
                    probe_categories = (
                        ("Dairy & Eggs",),
                        ("Cleaning",),
                        ("Skin & Face Care",),
                        ("Makeup Tools & Accessories",),
                    ) if ribbon_part_count == 4 else (
                        ("Milk", "Cheese & Butter", "Canned Food"),
                        ("Makeup Tools & Accessories", "Skin & Face Care", "Cleaning"),
                    )
                    coverage["planned_categories"] = list(probe_categories[ribbon_part])
                coverage["ribbon_part"] = ribbon_part
                coverage["resume_offset"] = resume_offset
                print(f"- Full scan part {ribbon_part + 1}: {len(coverage['planned_categories'])} planned tabs.", flush=True)
            elif ten_category_pilot:
                coverage["planned_categories"] = list(pilot_targets)
            passed = []
            if checkpoint:
                for name in coverage["planned_categories"]:
                    row = None if skin_pilot else checkpoint.completed.get(name)
                    if isinstance(row, dict) and row.get("status") in ("no_screen_movement", "skin_middle_boundary"):
                        passed.append(name)
                        coverage["categories"][name] = dict(row, restored_from_checkpoint=True)
                coverage["restored_completed_categories"] = list(passed)
                print(f"- Restored {len(passed)} completed Keemart categories from this run.", flush=True)
            attempted = list(passed)
            appeared = set(passed)
            coverage["mode"] = "sequential_ribbon"
            coverage["opened_in_order"] = passed
            coverage["tabs_attempted"] = attempted
            coverage["ribbon_end_verified"] = False
            coverage["unmapped_ribbon_names"] = []

            def add_visible_new_labels(tabs, sw, sh):
                for node in keeta_ui(compressed_only=True, dump_timeout=5):
                    label = caption(node)
                    if not 3 <= len(label) <= 55 or category_for_tab(label) or not re.search(r"[A-Za-z\u0600-\u06ff]{3}", label):
                        continue
                    if re.search(r"[٪%\d]|بحث|تصفية|search|sort|filter", label, re.I):
                        continue
                    bounds = [int(p) for p in re.findall(r"\d+", node.get("bounds", ""))]
                    if len(bounds) != 4 or not 0 < bounds[0] < bounds[2] < sw:
                        continue
                    x = (bounds[0] + bounds[2]) // 2
                    y = (bounds[1] + bounds[3]) // 2
                    if sh * 91 // 640 <= y <= sh * 116 // 640 and all(
                        abs(x - p[0]) > sw * 5 // 100 for p in tabs.values()
                    ):
                        tabs[label] = (x, y)
                        if label not in coverage["unmapped_ribbon_names"]:
                            coverage["unmapped_ribbon_names"].append(label)

            def fruit_loading_screen(png):
                try:
                    with Image.open(io.BytesIO(png)) as original:
                        w, h = original.size
                        crop = original.convert("RGB").crop((w//20, h*132//640, w-w//20, h*575//640))
                        reduced = crop.resize((72, 90))
                        pixels = list(reduced.getdata())
                    pale = sum(min(pixel) >= 224 and max(pixel)-min(pixel) <= 20 for pixel in pixels)
                    shaded = sum(225 <= min(pixel) <= 247 and max(pixel)-min(pixel) <= 20 for pixel in pixels)
                    return pale >= len(pixels)*0.96 and shaded >= len(pixels)*0.20
                except OSError:
                    return False

            def verify_first_tile_after_loading(category):
                return verify_pressed_ribbon_tab(category, entry_timeout=50)

            def open_first_tile(nodes):
                address_taps = set()
                repeated = 0
                previous = None
                for _ in range(20):
                    if foreground_is_keeta() is False:
                        return False
                    if address_selector_is_visible(nodes):
                        confirmed, tapped = confirm_address_prompt(nodes, address_taps, visually_check=True)
                        if not (tapped or complete_keeta_address(nodes, address_taps)):
                            time.sleep(2)
                            address_taps.clear()
                        nodes = keeta_ui(compressed_only=True, dump_timeout=6)
                        continue
                    if not storefront_still_visible(nodes):
                        return False
                    collect_storefront_labels(nodes)
                    root = "Fruits & Flowers"
                    tile = next((node for node in nodes if safe_storefront_category_link(node, root)), None)
                    if tile is not None and tap([tile], re.escape(caption(tile)), set(), "open Fruits & Flowers tile", pause=2):
                        if verify_first_tile_after_loading(root):
                            return True
                        nodes = keeta_ui(compressed_only=True, dump_timeout=6)
                        if address_selector_is_visible(nodes):
                            continue
                        if storefront_still_visible(nodes) and repeated == 0:
                            repeated += 1
                            continue
                        return False
                    labels = visible_labels(nodes)
                    repeated = repeated + 1 if labels == previous else 0
                    if repeated >= 2:
                        return False
                    previous = labels
                    if not try_android_input("swipe", str(width // 2), str(height * 480 // 640),
                                             str(width // 2), str(height * 215 // 640), "390"):
                        return False
                    time.sleep(0.8)
                    nodes = keeta_ui(dump_timeout=6)
                return False

            def product_add_button_present(screen):
                rgb = screen.convert("RGB")
                width, height = rgb.size
                radius = max(2, width * 4 // 320)

                def green_at(x, y):
                    red, green, blue = rgb.getpixel((x, y))
                    return green >= 135 and green-red >= 53 and green-blue >= 34

                def white_at(x, y):
                    red, green, blue = rgb.getpixel((x, y))
                    return min(red, green, blue) >= 201 and max(red, green, blue)-min(red, green, blue) <= 40

                for y in range(height * 243 // 640, height * 530 // 640):
                    for x in range(radius*2, width-radius*2):
                        if not green_at(x, y) or not all(green_at(px, py) for px, py in
                            ((x-radius,y), (x+radius,y), (x,y-radius), (x,y+radius))
                        ):
                            continue
                        gap = radius+2
                        if sum(white_at(x+dx, y+dy) for dx, dy in
                               ((-gap,-gap), (gap,-gap), (-gap,gap), (gap,gap))) >= 3:
                            return True
                return False

            def product_tiles_are_visible(capture):
                if address_button_tile(capture) is not None:
                    return False
                with Image.open(io.BytesIO(capture)) as original:
                    screen = original.convert("RGB")
                    w, h = screen.size
                    if w < 30 or h < 80:
                        return False
                    if product_add_button_present(screen):
                        return True
                    lane_width = w / 3
                    for top, bottom in ((196, 315), (250, 367), (290, 409), (344, 464), (395, 515)):
                        y0, y1 = h * top // 640, h * bottom // 640
                        present = 0
                        for lane in range(3):
                            left = int(lane * lane_width + lane_width * 0.07)
                            right = int((lane+1) * lane_width - lane_width * 0.07)
                            tile = screen.crop((left, y0, right, y1)).resize((24, 24))
                            pixels = list(tile.getdata())
                            ink = sum(max(p)-min(p) >= 28 and min(p) < 209 for p in pixels)
                            shadows = sum(max(p) < 180 for p in pixels)
                            bright = sum(min(p) > 217 for p in pixels)
                            present += ink >= 38 and shadows >= 13 and bright >= 20
                        pale_dividers = 0
                        for divider in (int(lane_width), int(lane_width*2)):
                            vertical = screen.crop((max(0, divider-2), y0, min(w, divider+2), y1)).resize((2, 25))
                            pale = sum(min(p) >= 213 and max(p)-min(p) <= 34 for p in vertical.getdata())
                            pale_dividers += pale >= 29
                        if present >= 2 and pale_dividers >= 1:
                            return True
                return False

            def check_product_cards_visible(category):
                address_taps = set()
                row = coverage["categories"].setdefault(category, {})
                row.update(status="tab_opened", products_visible=False)
                captured = None
                for attempt in range(6):
                    if time.monotonic() >= trial_stop:
                        break
                    try:
                        captured = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
                    except subprocess.SubprocessError:
                        break
                    if address_button_tile(captured) is not None:
                        blocked, tapped = confirm_address_prompt(
                            keeta_ui(compressed_only=True, dump_timeout=5), address_taps, capture=captured,
                        )
                        if blocked:
                            if tapped:
                                continue
                            row["status"] = "address_popup_blocked"
                            break
                    if not fruit_loading_screen(captured) and product_tiles_are_visible(captured):
                        row["products_visible"] = True
                        if len(passed) <= 4:
                            record_issue("ribbon-products-visible", category, captured)
                        break
                    if attempt in (2, 4):
                        nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                        if any(re.fullmatch(r"add to cart|add item|add product|أضف إلى السلة|إضافة إلى السلة", caption(n), re.I)
                               for n in nodes):
                            row["products_visible"] = True
                            if len(passed) <= 4:
                                record_issue("ribbon-products-visible", category, captured)
                            break
                    time.sleep(1.2)
                if not row["products_visible"]:
                    record_issue("ribbon-products-not-confirmed", category, captured)
                save_progress()
                print(f"- Ribbon category {category}: tab opened; products visible={row['products_visible']}.", flush=True)

            def arabic_ribbon_segments(rail):
                from PIL import ImageOps
                gray = rail.convert("L")
                w, h = gray.size
                top, bottom = h * 11 // 43, h * 33 // 43
                band = gray.crop((0, top, w, bottom))
                active = [x for x in range(w) if any(band.getpixel((x, y)) < 170
                                                     for y in range(1, band.height-1))]
                groups = []
                for x in active:
                    if groups and x-groups[-1][1] <= max(7, w * 10 // 320):
                        groups[-1][1] = x
                    else:
                        groups.append([x, x])
                pieces = []
                for left, right in groups:
                    if right-left < w * 10 // 320:
                        continue
                    image = band.crop((max(0,left-2), 0, min(w,right+3), band.height))
                    padded = ImageOps.expand(image, border=max(3, w*5//320), fill=255)
                    enlarged = padded.resize((padded.width*5, padded.height*5), Image.Resampling.LANCZOS)
                    pieces.append(((left+right)//2, enlarged, left == 0 or right >= w-2))
                return pieces

            def match_ribbon_label(raw):
                label = " ".join(re.sub(r"[\u200e\u200f\u2066-\u2069]", "", raw).split())
                exact = category_for_tab(label)
                if exact:
                    return exact
                from difflib import SequenceMatcher
                key = arabic_tab_key(label)
                if len(key) < 8:
                    return None
                scores = sorted(
                    (max(SequenceMatcher(None, key, arabic_tab_key(sample)).ratio()
                         for sample in aliases.split("|")), name)
                    for name, aliases in arabic_category_aliases.items()
                )
                score, name = scores[-1]
                return name if score >= 0.76 and score - scores[-2][0] >= 0.11 else None

            def read_arabic_ribbon_labels(rail, screen_height, *, psm="7"):
                from concurrent.futures import ThreadPoolExecutor

                def recognize(tile_bytes, mode):
                    try:
                        result = subprocess.run(
                            ["tesseract", "stdin", "stdout", "--psm", mode, "-l", "ara"],
                            input=tile_bytes, capture_output=True, timeout=5, check=True,
                            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                        )
                    except subprocess.SubprocessError:
                        return ""
                    return " ".join(result.stdout.decode(errors="replace").split()).strip(" .|")

                def read(piece):
                    x, tile, clipped = piece
                    buf = io.BytesIO()
                    tile.save(buf, format="PNG")
                    tile_bytes = buf.getvalue()
                    label = recognize(tile_bytes, psm)
                    if clipped:
                        return x, category_for_tab(label), label, False
                    name = match_ribbon_label(label)
                    if name or psm != "7":
                        return x, name, label, False
                    alternate = recognize(tile_bytes, "13")
                    name = match_ribbon_label(alternate)
                    if name:
                        return x, name, alternate, False
                    if (4 <= len(label) <= 55 and " " in label and re.fullmatch(r"[\u0621-\u064a\s]+", label)
                            and arabic_tab_key(label) == arabic_tab_key(alternate)):
                        return x, label, label, True
                    return x, None, "", False

                tabs = {}
                analysis_rail = card_analysis_image(rail)
                visible_segments = arabic_ribbon_segments(analysis_rail)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for x, name, label, unmapped in pool.map(read, visible_segments):
                        if name:
                            remember_category_name(name, label, "arabic_ribbon_crop")
                            tabs[name] = (x * rail.width // analysis_rail.width, screen_height * 104 // 640)
                            if unmapped and name not in coverage["unmapped_ribbon_names"]:
                                coverage["unmapped_ribbon_names"].append(name)
                return tabs

            def current_ribbon(png, desired=None):
                with Image.open(io.BytesIO(png)) as raw:
                    screen = raw.convert("RGB")
                    sw, sh = screen.size
                    rail = screen.crop((0, sh * 83 // 640, sw, sh * 126 // 640))
                tabs = read_arabic_ribbon_labels(rail, sh) if arabic_catalog else {}
                if arabic_catalog and (not tabs or desired and desired not in tabs):
                    alternate = read_arabic_ribbon_labels(rail, sh, psm="13")
                    tabs.update({name: point for name, point in alternate.items() if name not in tabs})
                if not tabs or desired and desired not in tabs:
                    alternate = visible_tabs(rail, sh, read_accessibility=True)
                    tabs.update({name: point for name, point in alternate.items() if name not in tabs})
                if (full_queue_scan and "Laundry" in coverage.get("planned_categories", [])
                        and "Laundry" not in tabs
                        and any(name in tabs for name in ("Toiletries & Accessories", "Cleaning", "Tissues & Rolls"))):
                    point = read_arabic_ribbon_labels(rail, sh, psm="13").get("Laundry") if arabic_catalog else None
                    if not point:
                        point = visible_tabs(rail, sh, read_accessibility=True).get("Laundry")
                    if point:
                        tabs["Laundry"] = point
                if (full_queue_scan and arabic_catalog and "Milk" in tabs
                        and any(name in tabs for name in ("Pain Relief", "Baby Food", "Diapers & Wipes"))):
                    tabs["Formula"] = tabs.pop("Milk")
                    remember_category_name("Formula", "الحليب", "baby_category_ribbon")
                return sw, sh, rail, tabs

            def category_content_thumbnail(capture):
                with Image.open(io.BytesIO(capture)) as image:
                    w, h = image.size
                    return image.crop((0, h * 135 // 640, w, h * 526 // 640)).convert("L").resize((48, 56)).tobytes()

            def category_content_changed(before, after):
                a, b = category_content_thumbnail(before), category_content_thumbnail(after)
                clear_difference = sum(abs(x-y) >= 23 for x, y in zip(a,b))
                return clear_difference >= len(a) * .095

            def verify_pressed_ribbon_tab(category, baseline=None, *, entry_timeout=15):
                recovering_entry = entry_timeout > 15
                stop = min(trial_stop, time.monotonic() + entry_timeout)
                used = set()
                while time.monotonic() < stop:
                    try:
                        png = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
                    except subprocess.SubprocessError:
                        return False
                    if address_button_tile(png) is not None:
                        nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                        blocked, tapped = confirm_address_prompt(nodes, used, capture=png)
                        if blocked:
                            if tapped or recovering_entry:
                                time.sleep(2)
                                if recovering_entry and not tapped:
                                    used.clear()
                                continue
                            return False
                    if full_queue_scan and has_keemart_header(png):
                        return False
                    if fruit_loading_screen(png):
                        time.sleep(1)
                        continue
                    try:
                        _, sh, _, tabs = current_ribbon(png, desired=category)
                    except OSError:
                        time.sleep(1)
                        continue
                    if category in tabs:
                        if (baseline is None and len(tabs) >= 2) or (
                            baseline is not None and category_content_changed(baseline, png)
                        ):
                            print(f"- Verified named tab {category} from the ribbon and its changed page.", flush=True)
                            return True
                        for node in keeta_ui(compressed_only=True, dump_timeout=4):
                            if node.get("selected") != "true" or category_for_tab(caption(node)) != category:
                                continue
                            coordinates = [int(x) for x in re.findall(r"\d+", node.get("bounds", ""))]
                            if len(coordinates) == 4 and sh * 83 // 640 <= (
                                coordinates[1]+coordinates[3]
                            ) // 2 <= sh * 126 // 640:
                                print(f"- Verified selected accessibility tab {category}.", flush=True)
                                return True
                    time.sleep(0.75)
                return False

            def next_tab(previous_category, *, target=None):
                seen = set()
                repeated_strip_frames = 0
                tried = set()
                unreadable_swipes = 0
                required_next = target
                if required_next is None and not full_queue_scan:
                    required_next = {
                        "Fruits & Flowers": "Vegetables",
                        "Vegetables": "Poultry",
                        "Poultry": "Beef&Lamb",
                    }.get(previous_category)
                if required_next in passed or (full_queue_scan and required_next not in coverage["planned_categories"]):
                    required_next = None
                # Arabic tabs appear to the left of the active tab; drag right to reveal the next ones.
                for _ in range(100 if target or full_queue_scan else 14):
                    if time.monotonic() >= trial_stop or foreground_is_keeta() is False:
                        return None, "ribbon_unavailable"
                    try:
                        png = capture_scan_screen(timeout=6)
                    except (OSError, subprocess.SubprocessError):
                        return None, "ribbon_device_unavailable"
                    if address_button_tile(png) is not None:
                        nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                        blocked, tapped = confirm_address_prompt(nodes, set(), capture=png)
                        if blocked and not tapped:
                            return None, "ribbon_address_blocked"
                        if blocked:
                            continue
                    if full_queue_scan and has_keemart_header(png):
                        return None, "ribbon_returned_to_storefront"
                    try:
                        sw, sh, rail, tabs = current_ribbon(png, desired=None if target else required_next)
                    except OSError:
                        record_issue("ribbon-incomplete-screenshot", previous_category)
                        return None, "ribbon_device_unavailable"
                    if not target and not full_queue_scan:
                        add_visible_new_labels(tabs, sw, sh)
                    appeared.update(tabs)
                    if not tabs:
                        if unreadable_swipes >= 3:
                            record_issue("ribbon-labels-unreadable", previous_category, png)
                            return None, "ribbon_labels_unreadable"
                        unreadable_swipes += 1
                        y = sh * 104 // 640
                        start_percent, end_percent = (34, 52) if arabic_catalog else (66, 48)
                        if not try_android_input("swipe", str(sw * start_percent // 100), str(y),
                                                 str(sw * end_percent // 100), str(y), "400"):
                            return None, "ribbon_swipe_failed"
                        time.sleep(0.65)
                        continue
                    unreadable_swipes = 0
                    selected_center = tabs.get(previous_category, (None, None))[0]
                    if selected_center is None:
                        selected_center = sw if arabic_catalog else 0
                    eligible = [(name, point) for name, point in tabs.items()
                                if name not in attempted and name not in tried
                                and (not full_queue_scan or name in coverage["planned_categories"])
                                and (full_queue_scan or (
                                    point[0] < selected_center if arabic_catalog else point[0] > selected_center
                                ))]
                    if required_next:
                        eligible = [(name, point) for name, point in eligible if name == required_next]
                        if required_next in tabs and required_next not in tried and required_next not in attempted:
                            eligible = [(required_next, tabs[required_next])]
                    if eligible:
                        name, (x, y) = min(eligible, key=lambda entry: abs(entry[1][0] - selected_center))
                        tried.add(name)
                        attempted.append(name)
                        if try_android_input("tap", str(x), str(y)):
                            time.sleep(1.5)
                            if verify_pressed_ribbon_tab(name, baseline=png):
                                return name, "tab_opened"
                        if full_queue_scan:
                            try:
                                retry_frame = capture_scan_screen(timeout=5)
                            except (OSError, subprocess.SubprocessError):
                                return None, "ribbon_device_unavailable"
                            if not has_keemart_header(retry_frame) and address_button_tile(retry_frame) is None:
                                _, _, _, retry_tabs = current_ribbon(retry_frame, desired=name)
                                point = retry_tabs.get(name)
                                if point and try_android_input("tap", str(point[0]), str(point[1])):
                                    time.sleep(1.5)
                                    if verify_pressed_ribbon_tab(name, baseline=png):
                                        return name, "tab_opened"
                        coverage["categories"][name] = {"status": "tab_not_verified", "products_visible": False}
                        failure_frame = None
                        if full_queue_scan:
                            try:
                                failure_frame = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
                            except subprocess.SubprocessError:
                                pass
                        record_issue("ribbon-tab-not-verified", name, failure_frame)
                        if full_queue_scan:
                            print(f"- Deferring tab {name} after two verification attempts.", flush=True)
                        save_progress()
                        if failure_frame and has_keemart_header(failure_frame):
                            return None, "ribbon_returned_to_storefront"
                        if required_next == name:
                            return None, "required_next_tab_not_verified"
                        continue
                    signature = rail.convert("L").resize((96, 14)).tobytes()
                    repeated_strip_frames = repeated_strip_frames + 1 if signature in seen else 0
                    if signature in seen and (not full_queue_scan or repeated_strip_frames >= 3):
                        record_issue("ribbon-stationary", previous_category, png)
                        if required_next and required_next not in passed:
                            print(f"- Required next tab could not be opened in order: {required_next}.", flush=True)
                            return None, "required_next_tab_not_verified"
                        if len(appeared) > 1 and tabs:
                            return None, "ribbon_scroll_stopped"
                        return None, "ribbon_stopped_without_other_tabs"
                    seen.add(signature)
                    from_percent, to_percent = (26, 69) if arabic_catalog else (74, 31)
                    if full_queue_scan and repeated_strip_frames:
                        from_percent, to_percent = (16, 82) if arabic_catalog else (84, 18)
                    elif full_queue_scan and pass_number > 1:
                        from_percent, to_percent = (28, 57) if arabic_catalog else (72, 43)
                    y = sh * 104 // 640
                    if not try_android_input("swipe", str(sw*from_percent//100), str(y),
                                             str(sw*to_percent//100), str(y), "430"):
                        return None, "ribbon_swipe_failed"
                    time.sleep(0.65)
                if full_queue_scan:
                    record_issue("ribbon-next-tab-not-found", previous_category)
                return None, "ribbon_next_tab_not_found"

            category = "Fruits & Flowers"
            if category not in attempted:
                attempted.append(category)
            opened_initial_tile = bool(checkpoint and len(passed) == len(coverage["planned_categories"]))
            if not opened_initial_tile:
                opened_initial_tile = open_first_tile(storefront_nodes)
            for entry_retry in range(2 if full_queue_scan else 1):
                if opened_initial_tile or time.monotonic() >= trial_stop:
                    break
                record_issue("ribbon-first-fruits-tile-retrying", category)
                print(f"- Reopening Keemart for category entry, retry {entry_retry + 1}.", flush=True)
                try:
                    opened_initial_tile = open_first_tile(open_storefront([], sizes))
                except (OSError, subprocess.SubprocessError):
                    time.sleep(2)
            if not opened_initial_tile:
                coverage["status"] = "first_fruits_tile_not_verified"
                coverage["categories"][category] = {"status": coverage["status"], "products_visible": False}
                record_issue("ribbon-first-fruits-tile-failed", category)
            elif queue_benchmark:
                coverage["mode"] = "queued_reader_benchmark"
                coverage["status"] = "queue_benchmark_measured"
                passed.append(category)
                appeared.add(category)
                run_queue_reader_benchmark(category)
            elif reader_benchmark:
                coverage["mode"] = "product_reader_benchmark"
                passed.append(category)
                appeared.add(category)
                scan_product_grid(category, time.monotonic(), entered_from_strip=False, grid_deadline=trial_stop)
                coverage["status"] = coverage["categories"][category]["status"]
            elif ribbon_inventory_check:
                coverage["mode"] = "ribbon_inventory"
                coverage["status"] = "ribbon_inventory_incomplete"
                previous_strip = None
                still_frames = 0
                for frame in range(200):
                    if time.monotonic() >= trial_stop:
                        break
                    capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=6)
                    if address_button_tile(capture) is not None:
                        nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                        blocked, tapped = confirm_address_prompt(nodes, set(), capture=capture)
                        if blocked:
                            if tapped:
                                continue
                            break
                    with Image.open(io.BytesIO(capture)) as screen:
                        w, h = screen.size
                        strip = screen.convert("RGB").crop((0, h * 83 // 640, w, h * 126 // 640))
                    if not arabic_ribbon_segments(strip):
                        record_issue("ribbon-inventory-interrupted", capture=capture)
                        break
                    signature = strip.tobytes()
                    if signature == previous_strip:
                        still_frames += 1
                        if still_frames == 2:
                            coverage["status"] = "ribbon_inventory_end"
                            coverage["ribbon_end_verified"] = True
                            break
                    else:
                        previous_strip = signature
                        still_frames = 0
                        output = io.BytesIO()
                        strip.save(output, format="PNG")
                        record_issue("ribbon-inventory-strip", f"frame-{frame:03d}", output.getvalue())
                    y = h * 104 // 640
                    if not try_android_input("swipe", str(w * 33 // 100), str(y),
                                             str(w * 55 // 100), str(y), "460"):
                        break
                    time.sleep(0.45)
            elif ribbon_mobile_check:
                target = "Mobile & Computer Accessories"
                opened, state = next_tab(category, target=target)
                coverage["status"] = state
                if opened:
                    passed.append(opened)
                    check_product_cards_visible(opened)
                    coverage["status"] = "target_tab_verified"
            else:
                coverage["status"] = "reading"
                screen_recoveries = 0
                retried_missing_tabs = False
                pass_number = 1
                while category is not None and time.monotonic() < trial_stop:
                    lost_grid = False
                    if coverage_only and time.monotonic() >= checkpoint.renew_at:
                        if not queue_api.settle("categories",*checkpoint.current_job,renew=True,seconds=420):
                            return
                        checkpoint.renew_at = time.monotonic()+(165 if direct_scan else 95)
                    if (category not in passed
                            and (not full_queue_scan or category in coverage["planned_categories"])
                            and (category != "Fruits & Flowers" or not full_queue_scan
                                 or coverage["categories"].get(category, {}).get("ribbon_pass") != pass_number)):
                        if full_queue_scan and category not in attempted:
                            attempted.append(category)
                        passed.append(category)
                        appeared.add(category)
                        if ten_category_pilot or full_queue_scan:
                            scan_product_grid(category, time.monotonic(), entered_from_strip=category != "Fruits & Flowers",
                                              grid_deadline=trial_stop, position_checkpoint=checkpoint)
                            row = coverage["categories"][category]
                            if full_queue_scan:
                                row["ribbon_pass"] = pass_number
                            lost_grid = row["status"] in {"returned_to_storefront", "swipe_failed", "unreadable_screen",
                                                            "address_popup_blocked", "active_category_changed"}
                            if checkpoint:
                                finished = (row["status"] == "no_screen_movement" or (skin_pilot and row["status"] == "skin_middle_boundary")) and not row["reader_queue"]["errors"]
                                if finished:
                                    checkpoint.mark_complete(category, row)
                                elif not (detail_pilot and row["status"] == "detail_pilot_complete"):
                                    passed.pop()
                                    if coverage_only:
                                        break
                                    print(f"- Deferring incomplete category {category}; continuing the ribbon.", flush=True)
                            elif lost_grid:
                                passed.pop()
                        else:
                            check_product_cards_visible(category)
                    if ten_category_pilot and len(passed) == len(pilot_targets):
                        coverage["status"] = "ten_categories_visited"
                        break
                    if full_queue_scan and len(passed) == len(coverage["planned_categories"]):
                        coverage["status"] = "part_categories_visited"
                        break
                    next_target = pilot_targets[len(passed)] if ten_category_pilot else None
                    previous_category = category
                    if lost_grid:
                        category, state = None, "ribbon_returned_to_storefront"
                    else:
                        category, state = next_tab(previous_category, target=next_target)
                        if full_queue_scan and state in {"ribbon_swipe_failed", "ribbon_device_unavailable"}:
                            try:
                                capture_scan_screen(timeout=6)
                            except (OSError, subprocess.SubprocessError):
                                pass
                            else:
                                print("- Retrying category navigation after Android responded.", flush=True)
                                category, state = next_tab(previous_category, target=next_target)
                    retry_missing = bool(full_queue_scan and state == "ribbon_scroll_stopped"
                                         and len(passed) < len(coverage["planned_categories"])
                                         and not retried_missing_tabs)
                    recoverable = {"ribbon_unavailable", "ribbon_labels_unreadable", "ribbon_address_blocked"}
                    if full_queue_scan:
                        recoverable.update(("ribbon_returned_to_storefront", "required_next_tab_not_verified",
                                            "ribbon_next_tab_not_found", "ribbon_swipe_failed",
                                            "ribbon_device_unavailable", "ribbon_stopped_without_other_tabs"))
                    recover_screen = screen_recoveries < (12 if full_queue_scan else 1) and state in recoverable
                    if not category and time.monotonic() < trial_stop and (recover_screen or retry_missing):
                        screen_recoveries += int(recover_screen)
                        retried_missing_tabs |= retry_missing
                        if retry_missing:
                            coverage["ribbon_end_verified"] = True
                            pass_number += 1
                            print("- Starting a second ribbon pass for any incomplete categories.", flush=True)
                        record_issue("ribbon-reopening-via-link")
                        reopened = False
                        entry_category = "Fruits & Flowers"
                        if full_queue_scan and state == "ribbon_returned_to_storefront":
                            current = keeta_ui(compressed_only=True, dump_timeout=7)
                            if storefront_has_arabic_ui(current) == arabic_catalog and storefront_is_visible(current):
                                print("- Returning to the category bar from the Keemart storefront.", flush=True)
                                reopened = open_first_tile(current)
                        if not reopened:
                            print("- Reopening Keemart through the share link and keeping verified categories.", flush=True)
                            for reentry in range(3 if full_queue_scan else 1):
                                try:
                                    if full_queue_scan and reentry:
                                        capture_scan_screen(timeout=6)
                                        subprocess.run(["adb", "shell", "am", "force-stop", app],
                                                       timeout=8, check=True, capture_output=True)
                                        time.sleep(2)
                                    recovered_storefront = open_storefront([], sizes)
                                    recovered_language_matches = (
                                        storefront_has_arabic_ui(recovered_storefront) == arabic_catalog
                                        if ten_category_pilot or full_queue_scan else storefront_has_arabic_ui(recovered_storefront)
                                    )
                                    if recovered_language_matches and retry_missing:
                                        remaining = [name for name in coverage["planned_categories"] if name not in passed]
                                        for node in recovered_storefront:
                                            label = category_for_tab(caption(node))
                                            if remaining and label == remaining[0] and safe_storefront_category_link(node, label):
                                                if tap([node], re.escape(caption(node)), set(),
                                                       f"open remaining storefront category {label}", pause=2):
                                                    if verify_first_tile_after_loading(label):
                                                        entry_category, reopened = label, True
                                                    else:
                                                        recovered_storefront = keeta_ui(compressed_only=True, dump_timeout=6)
                                                    break
                                    if recovered_language_matches and not reopened:
                                        reopened = open_first_tile(recovered_storefront)
                                except (OSError, subprocess.SubprocessError):
                                    reopened = False
                                if reopened or not full_queue_scan:
                                    break
                                time.sleep(2)
                        if reopened:
                            if retry_missing or not full_queue_scan:
                                attempted[:] = passed
                            category, state = entry_category, "ribbon_recovered"
                        else:
                            state = "ribbon_link_reentry_failed"
                    if not category:
                        coverage["status"] = state
                        coverage["ribbon_end_verified"] |= state == "ribbon_scroll_stopped"
            if coverage["status"] == "reading":
                coverage["status"] = "time_budget_reached"
            coverage["ribbon_names_seen"] = sorted(appeared)
            coverage["categories_with_visible_products"] = [
                name for name in passed if coverage["categories"].get(name, {}).get("products_visible")
            ]
            coverage["navigation_seconds"] = round(time.monotonic() - trial_started, 1)
            if full_queue_scan:
                coverage["checkpoint_saved"] = checkpoint.flush()
                if skin_pilot:
                    summary = checkpoint.completed.get(selected) if selected in passed else None
                    if summary and not summary.get("products_visible"):
                        summary = None
                    state = queue_api.settle("categories", *checkpoint.current_job, result=summary)
                    print("- Category lease",selected,state,flush=True)
                    if state != "done":
                        record_issue("category-retry",selected)
                        if direct_scan:
                            consecutive_failures += 1
                            if consecutive_failures >= 2 or not storefront_nodes:
                                print("- Restarting unhealthy reader after releasing category.",flush=True)
                                raise SystemExit(75)
                        time.sleep(5)
                        return
                    if direct_scan:
                        consecutive_failures = 0
                coverage["categories_with_incomplete_reads"] = [
                    name for name in coverage["planned_categories"]
                    if (coverage["categories"].get(name, {}).get("status") != "no_screen_movement"
                        and not (skin_pilot and coverage["categories"].get(name, {}).get("status") == "skin_middle_boundary")
                        and not (detail_pilot and coverage["categories"].get(name, {}).get("status") == "detail_pilot_complete"))
                       or coverage["categories"].get(name, {}).get("reader_queue", {}).get("errors")
                ]
                print(f"- Incomplete categories: {coverage['categories_with_incomplete_reads']}", flush=True)
                totals = {}
                for name in passed:
                    for key, value in (coverage["categories"].get(name, {}).get("reader_queue") or {}).items():
                        if key == "max_pending":
                            totals[key] = max(totals.get(key, 0), value)
                        else:
                            totals[key] = totals.get(key, 0) + value
                coverage["reader_queue_totals"] = totals
                print("- Full reader queue: " + json.dumps(totals), flush=True)
                finished = len(coverage["planned_categories"]) - len(coverage["categories_with_incomplete_reads"])
                print(f"- Full queued scan: {len(passed)} opened, {finished} reached the end, "
                      f"{len(verified_alerts)} verified offers.", flush=True)
            coverage["issue_images"] = [{"issue": kind, "category": name,
                                         "file": filename.removesuffix(".png") + ".encrypted.json"}
                                        for (kind, name), filename in issue_paths.items()]
            save_progress()
            print(f"- Ribbon sequence verified: {passed}", flush=True)
            if ten_category_pilot:
                read = sum(bool(coverage["categories"].get(name, {}).get("cards")) for name in passed)
                finished = sum(coverage["categories"].get(name, {}).get("status") == "no_screen_movement"
                               for name in passed)
                print(f"- Ten-category pilot: {len(passed)} opened, {read} with price cards, "
                      f"{finished} reached the end, {len(verified_alerts)} verified offers.", flush=True)
            print(f"- Ribbon result: {len(passed)} opened, {len(coverage['categories_with_visible_products'])} "
                  f"with product cards; {coverage['status']}; {coverage['navigation_seconds']:.1f}s.", flush=True)

        def walk_category_inventory(initial_storefront):
            opened = set()
            attempted = set()
            attempted_route = set()
            scope_metrics = {}
            coverage["opened_tabs"] = []
            nav_started = time.monotonic()
            nav_deadline = min(deadline, nav_started + 18 * 60)

            def carousel_titles(capture):
                import csv
                with Image.open(io.BytesIO(capture)) as screen:
                    w, h = screen.size
                    y0 = h * 384 // 640
                    tile = screen.crop((0, y0, w, h * 512 // 640)).convert("L")
                    tile = tile.resize((tile.width * 3, tile.height * 3), Image.Resampling.LANCZOS)
                    image = io.BytesIO()
                    tile.save(image, format="PNG")
                result = subprocess.run(
                    ["tesseract", "stdin", "stdout", "--psm", "11", "-l", "ara+eng", "tsv"],
                    input=image.getvalue(), capture_output=True, timeout=6, check=True,
                    env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                )
                lines = {}
                for word in csv.DictReader(io.StringIO(result.stdout.decode(errors="replace")), delimiter="\t"):
                    if word["level"] != "5" or not word["text"] or float(word["conf"]) < 42:
                        continue
                    key = tuple(word[part] for part in ("block_num", "par_num", "line_num"))
                    lines.setdefault(key, []).append(word)
                found = {}
                for line in lines.values():
                    words = [word["text"].strip("\u200e\u200f\u2066\u2067\u2068\u2069") for word in line]
                    variants = (" ".join(words), " ".join(reversed(words)))
                    raw = variants[0]
                    if not re.search(r"[A-Za-z\u0600-\u06ff]{3}", raw):
                        continue
                    if 3 <= len(raw) <= 44 and len(inventory_candidates) < 250:
                        inventory_candidates.add(raw)
                    for text in variants:
                        name = category_for_tab(text, tolerate_ocr=True)
                        if name not in targets:
                            continue
                        left = min(int(word["left"]) for word in line)
                        right = max(int(word["left"])+int(word["width"]) for word in line)
                        if right-left <= w * 1.15:
                            remember_category_name(name, text, "department_carousel_ocr")
                            found[name] = ((left+right)//6, h * 430 // 640)
                            break
                return found

            def update_status(category, state, route):
                coverage["categories"][category] = {"status": state, "entered_via": route}
                if state == "tab_opened":
                    opened.add(category)
                    coverage["opened_tabs"] = [name for name in targets if name in opened]
                    print(f"- Opened and verified category tab: {category}", flush=True)
                save_progress()

            def read_strip():
                try:
                    strip, screen_height = strip_image()
                    tabs = visible_tabs(strip, screen_height, read_accessibility=False)
                    return strip, screen_height, tabs
                except (OSError, ValueError, subprocess.SubprocessError):
                    return None, 0, {}

            def walk_strip(scope, metrics, scope_deadline):
                seen_frames = set()
                strip_names = set()
                for moving_right in (arabic_catalog, not arabic_catalog):
                    for _ in range(21):
                        if time.monotonic() >= scope_deadline or foreground_is_keeta() is False:
                            return
                        strip, screen_height, tabs = read_strip()
                        if strip is None:
                            return
                        if not tabs:
                            tabs = visible_tabs(strip, screen_height, read_accessibility=True)
                        strip_names.update(tabs)
                        metrics["rail_names_seen"] = len(strip_names)
                        candidates = [name for name in tabs if name in targets and
                                      name not in opened and (name, scope, "strip") not in attempted_route]
                        if candidates:
                            name = candidates[0]
                            attempted.add(name)
                            attempted_route.add((name, scope, "strip"))
                            x, y = tabs[name]
                            if try_android_input("tap", str(x), str(y)):
                                time.sleep(1.2)
                                if category_grid_is_visible(name, wait_for_load=True):
                                    update_status(name, "tab_opened", "category_strip")
                                    continue
                            update_status(name, "category_header_not_verified", "category_strip")
                            if not selected_category_tab():
                                record_issue("strip-tab-not-verified", name)
                                return
                        thumb = strip.convert("L").resize((80, 12)).tobytes()
                        key = moving_right, thumb
                        if key in seen_frames:
                            break
                        seen_frames.add(key)
                        from_x, to_x = (17, 83) if moving_right else (83, 17)
                        y = screen_height * 104 // 640
                        if not try_android_input("swipe", str(strip.width * from_x // 100), str(y),
                                                 str(strip.width * to_x // 100), str(y), "320"):
                            break
                        time.sleep(0.5)
                        metrics["rail_swipes"] += 1

            def return_to_scope(scope):
                nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                if storefront_still_visible(nodes):
                    return nodes
                if foreground_is_keeta() is True and not address_selector_is_visible(nodes):
                    if try_android_input("keyevent", "KEYCODE_BACK"):
                        time.sleep(1.1)
                        nodes = keeta_ui(compressed_only=True, dump_timeout=5)
                        if storefront_still_visible(nodes):
                            return nodes
                return recover_storefront(sizes)

            def walk_department_carousel(nodes, scope, metrics, scope_deadline):
                seen = set()
                for moving_right in (arabic_catalog, not arabic_catalog):
                    for _ in range(6):
                        if time.monotonic() >= scope_deadline or not storefront_still_visible(nodes):
                            return nodes
                        try:
                            capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
                            candidates = carousel_titles(capture)
                        except (OSError, ValueError, subprocess.SubprocessError):
                            break
                        choice = next((name for name in candidates if name not in opened and
                                       (name, scope, "carousel") not in attempted_route), None)
                        if choice:
                            attempted.add(choice)
                            attempted_route.add((choice, scope, "carousel"))
                            x, y = candidates[choice]
                            if try_android_input("tap", str(x), str(y)):
                                time.sleep(1.3)
                                if category_grid_is_visible(choice, wait_for_load=True):
                                    update_status(choice, "tab_opened", scope + "_carousel")
                                else:
                                    update_status(choice, "category_header_not_verified", scope + "_carousel")
                                    record_issue("carousel-tab-not-verified", choice)
                            nodes = return_to_scope(scope)
                            nodes, switched = select_catalog_department(nodes, scope)
                            if not switched:
                                return nodes
                            continue
                        with Image.open(io.BytesIO(capture)) as image:
                            signature = image.crop((0, height*383//640, width, height*510//640)).convert("L").resize((64, 24)).tobytes()
                        key = moving_right, signature
                        if key in seen:
                            break
                        seen.add(key)
                        x0, x1 = (18, 82) if moving_right else (82, 18)
                        y = height * 433 // 640
                        if not try_android_input(
                            "swipe", str(width*x0//100), str(y), str(width*x1//100), str(y), "350"
                        ):
                            break
                        time.sleep(0.75)
                        metrics["carousel_swipes"] = metrics.get("carousel_swipes", 0) + 1
                        nodes = keeta_ui(compressed_only=True, dump_timeout=6)
                return nodes

            for scope in ("storefront", "beauty", "health", "electronics"):
                if time.monotonic() >= nav_deadline:
                    break
                scope_started = time.monotonic()
                scope_deadline = min(nav_deadline, scope_started + (6 * 60 if scope == "storefront" else 4 * 60))
                metrics = scope_metrics.setdefault(scope, {"rail_swipes": 0, "storefront_swipes": 0})
                nodes = initial_storefront if scope == "storefront" else open_storefront([], sizes)
                if scope != "storefront":
                    nodes, switched = select_catalog_department(nodes, scope)
                    if not switched:
                        metrics["status"] = "department_unavailable"
                        record_issue("department-unavailable", scope)
                        continue
                if not storefront_still_visible(nodes):
                    metrics["status"] = "storefront_unavailable"
                    record_issue("inventory-storefront-unavailable", scope)
                    continue
                if scope in {"health", "electronics"}:
                    nodes = walk_department_carousel(nodes, scope, metrics, scope_deadline)
                walked_rail = False
                seen_views = set()
                recoveries = 0
                while time.monotonic() < scope_deadline and metrics["storefront_swipes"] < 30:
                    if not storefront_still_visible(nodes):
                        if recoveries >= 2:
                            metrics["status"] = "storefront_recovery_failed"
                            record_issue("inventory-recovery-failed", scope)
                            break
                        recoveries += 1
                        nodes = return_to_scope(scope)
                        if scope != "storefront":
                            nodes, switched = select_catalog_department(nodes, scope)
                            if not switched:
                                metrics["status"] = "department_unavailable_after_recovery"
                                break
                        continue
                    collect_storefront_labels(nodes, scope)
                    choices = {}
                    for node in nodes:
                        name = category_for_tab(caption(node))
                        if name in targets and name not in opened and (name, scope, "tile") not in attempted_route:
                            if safe_storefront_category_link(node, name):
                                choices.setdefault(name, node)
                    if choices:
                        name, node = next(iter(choices.items()))
                        attempted.add(name)
                        attempted_route.add((name, scope, "tile"))
                        if tap([node], re.escape(caption(node)), set(), f"open category tile {name}", pause=1.6):
                            if category_grid_is_visible(name, wait_for_load=True):
                                update_status(name, "tab_opened", scope)
                                if not walked_rail:
                                    walked_rail = True
                                    walk_strip(scope, metrics, scope_deadline)
                            else:
                                update_status(name, "category_header_not_verified", scope)
                                record_issue("inventory-tab-not-verified", name)
                        nodes = return_to_scope(scope)
                        continue
                    view = tuple(visible_labels(nodes))
                    if view in seen_views:
                        break
                    seen_views.add(view)
                    if not try_android_input("swipe", str(width // 2), str(height * 493 // 640),
                                             str(width // 2), str(height * 196 // 640), "350"):
                        break
                    metrics["storefront_swipes"] += 1
                    time.sleep(0.75)
                    nodes = keeta_ui(compressed_only=True, dump_timeout=6)
                metrics["seconds"] = round(time.monotonic()-scope_started, 1)
                metrics.setdefault("status", "visited")
                print(f"- Navigation pass {scope}: {metrics}", flush=True)
                save_progress()
            unopened = [name for name in targets if name not in opened]
            for name in unopened:
                coverage["categories"].setdefault(
                    name, {"status": "observed_not_opened" if name in coverage["observed_category_names"]
                           else "not_seen_in_navigation"}
                )
            coverage["tabs_not_opened"] = unopened
            coverage["storefront_name_candidates"] = sorted(inventory_candidates)
            coverage["categories_name_inventory"] = [
                {"category": name, "observed_names": coverage["observed_category_names"].get(name, {}),
                 "state": coverage["categories"][name]["status"]} for name in targets
            ]
            coverage["navigation_scopes"] = scope_metrics
            coverage["issue_images"] = [{"issue": kind, "category": name,
                                         "file": filename.removesuffix(".png") + ".encrypted.json"}
                                        for (kind, name), filename in issue_paths.items()]
            coverage["status"] = "all_tabs_opened" if not unopened else "partial_navigation"
            coverage["navigation_seconds"] = round(time.monotonic()-nav_started, 1)
            save_progress()
            print(f"- Navigation verification: {len(opened)}/{len(targets)} category tabs opened.", flush=True)
            print(f"- Category name inventory: {len(coverage['observed_category_names'])} names recognized.", flush=True)
            print(f"- Navigation traversal took {coverage['navigation_seconds']:.1f}s", flush=True)

        retryable_categories = {
            "category_link_not_found", "category_input_failed", "category_header_not_verified",
            "storefront_recovery_failed", "unreadable_screen", "keeta_ui_unavailable", "address_popup_blocked",
        }
        def search_card(nodes, expected):
            from difflib import SequenceMatcher
            target = arabic_tab_key(expected[0])
            matches = {}
            for node in nodes:
                label = caption(node)
                if len(label) < 8:
                    continue
                title = arabic_tab_key(label)
                if len(title) < 8 or (not target.startswith(title) and not title.startswith(target)
                                     and SequenceMatcher(None, title, target).ratio() < .8):
                    continue
                parent = node
                for _ in range(6):
                    parent = node_parents.get(parent)
                    if parent is None:
                        break
                    coords = tuple(map(int, re.findall(r"\d+", parent.get("bounds", ""))))
                    if len(coords) != 4:
                        continue
                    left, top, right, bottom = coords
                    if right-left > width * .45 or bottom-top > height * .55:
                        break
                    labels = visible_labels(list(parent.iter("node")))
                    if any(first_order_pattern.search(value) for value in labels):
                        break
                    if {Decimal(expected[1]), Decimal(expected[2])} <= set(prices_in(labels)):
                        if right-left > width * .17 and top > height * .10 and bottom < height * .97:
                            matches[coords] = label
                            break
            return next(iter(matches)) if len(matches) == 1 else None

        if skin_pilot:
            from scripts.keemart_work import CatalogWork, identity, locate_price_pair, storefront_search_row

        def stable_search_home():
            controls = set()
            back = 0
            for step in range(13):
                png = capture_scan_screen(timeout=6)
                if storefront_search_row(png):
                    time.sleep(1.5)
                    if storefront_search_row(capture_scan_screen(timeout=6)):
                        return True
                    continue
                if address_button_tile(png):
                    visible, tapped = confirm_address_prompt([],controls,capture=png)
                    if visible:
                        time.sleep(2)
                        continue
                if foreground_is_keeta() and back < 3 and step < 4:
                    try_android_input("keyevent","KEYCODE_BACK")
                    back += 1
                elif step in (0,4,9):
                    subprocess.run(["adb","shell","am","start","-a","android.intent.action.VIEW",
                                    "-c","android.intent.category.BROWSABLE","-d",link],timeout=8,capture_output=True)
                    time.sleep(3)
                elif step in (2,5,7,10,12):
                    nodes = keeta_ui(compressed_only=True,dump_timeout=5)
                    if address_selector_is_visible(nodes):
                        complete_keeta_address(nodes, controls)
                    elif product_is_visible(nodes):
                        try_android_input("keyevent","KEYCODE_BACK")
                time.sleep(1.3)
            return False

        def search_trial(term):
            start = time.monotonic()
            if not term.isascii():
                if catalog_clip("query", term) != "ready":
                    return False
                time.sleep(1)
            record_issue("before-search", term)
            row = None
            for _ in range(4):
                row = storefront_search_row(capture_scan_screen(timeout=6))
                if row:
                    break
                time.sleep(.75)
            if not row or not try_android_input("tap", str(width//2), str(height*row//640)):
                return False
            time.sleep(1.5)
            nodes = keeta_ui(compressed_only=False, dump_timeout=7)
            field = next((n for n in nodes if n.get("class", "").endswith("EditText")), None)
            record_issue("search-open", "brand")
            if field:
                tap_node_center(field)
            elif not any(re.search("بحث|ابحث|search", caption(n), re.I) for n in nodes) and has_keemart_header(capture_scan_screen(timeout=6)):
                print("- Search field not verified.", flush=True)
                return False
            time.sleep(.6)
            try_android_input("tap", str(width // 2), str(height * 50 // 640))
            time.sleep(.7)
            if term.isascii():
                try_android_input("text", term)
            else:
                try_android_input("keyevent", "KEYCODE_PASTE")
            time.sleep(1.2)
            record_issue("search-suggestions", "brand")
            try_android_input("keyevent", "KEYCODE_ENTER")
            time.sleep(3)
            for _ in range(6):
                result = capture_scan_screen(timeout=6)
                if address_button_tile(result) or foreground_is_keeta() is False:
                    raise InterruptedError("Storefront interrupted")
                with Image.open(io.BytesIO(result)) as shot:
                    small = shot.convert("L").resize((36,64)).crop((1,13,35,53))
                    if sum(20 < p < 215 for p in small.tobytes()) > 40:
                        break
                time.sleep(1.2)
            else:
                raise InterruptedError("Search results unavailable")
            record_issue("search-result", term, result)
            print("- Search results displayed after", round(time.monotonic()-start, 1), flush=True)
            time.sleep(2)
            return capture_scan_screen(timeout=6)

        def verify_search_item(term, expected):
            result = search_trial(term)
            if not result or address_button_tile(result) or foreground_is_keeta() is False:
                raise InterruptedError("Search not ready")
            nodes = keeta_ui(compressed_only=False, dump_timeout=7)
            def detail_visible(items):
                return any(re.search(r"أضف إلى السلة|إضافة إلى السلة|add to cart|add to basket", caption(n), re.I)
                           for n in items)
            verified = None
            for attempt in range(2):
                box = search_card(nodes, expected)
                frame = capture_scan_screen(timeout=6)
                points = locate_price_pair(frame, expected)
                if len(points) == 1:
                    x,y = points[0]
                    if box and not box[0] <= x <= box[2]:
                        record_issue("column-conflict","brand",frame)
                        return None
                elif box:
                    left, top, right, bottom = box
                    x, y = (left + right) // 2, top + min((bottom-top)//2, (right-left)//2)
                else:
                    record_issue("ambiguous-result", "brand", frame)
                    return None
                print("- Search candidate", x, y, bool(box), flush=True)
                try_android_input("tap", str(x), str(y))
                time.sleep(2.5)
                record_issue("candidate-details-" + str(attempt), term)
                for _ in range(3):
                    current = keeta_ui(compressed_only=True, dump_timeout=7)
                    verified = native_product_details(current, expected) if detail_visible(current) else None
                    if verified:
                        break
                    time.sleep(1)
                if verified or detail_visible(current):
                    break
                nodes = keeta_ui(compressed_only=False, dump_timeout=7)
                if not search_card(nodes,expected):
                    break
            if not verified or any(first_order_pattern.search(value) for value in visible_labels(current)
                                   if len(value)<120 and re.search("خصم|عرض|discount|offer",value,re.I)):
                print("- Detail did not verify title and price pair or showed a first order condition.", flush=True)
                return None
            print("- Matched detail", verified["name"], verified["size"], expected[1:3], flush=True)
            photo = save_detail_photo(capture_scan_screen(timeout=6))
            ids = []
            for trial in range(2):
                began = time.monotonic()
                url, sku, opened, copied = inspect_product_share(current, "brand")
                print("- Fresh share proof " + json.dumps([trial, sku, bool(url), opened, copied,
                      round(time.monotonic() - began, 1)]), flush=True)
                record_issue("after-copy-" + str(trial), term)
                if not (url and sku and copied and re.fullmatch(r"sku:[0-9]{5,20}",sku)):
                    break
                ids.append(sku)
                time.sleep(1)
                current = keeta_ui(compressed_only=True, dump_timeout=7)
                if not native_product_details(current, expected):
                    screen = capture_scan_screen(timeout=6)
                    with Image.open(io.BytesIO(screen)) as surface:
                        shade = surface.convert("L").resize((32,64)).getpixel((16,4))
                    if shade < 155:
                        try_android_input("tap",str(width*93//100),str(height*73//100))
                        time.sleep(1)
                        current = keeta_ui(compressed_only=True, dump_timeout=7)
                    if not native_product_details(current, expected):
                        break
            if len(ids) != 2 or ids[0] != ids[1]:
                return None
            print("- Both fresh copies matched", ids[0], flush=True)
            return {"product_id":ids[0], "name":verified["name"], "size":verified["size"], "share_link":url, "photo":photo}

        def submit_cards(frame, offers, bounds):
            import base64
            save_alert_photos(frame, offers, bounds)
            batch = {}
            for item in sorted(offers):
                name, current, old, percent, first = item
                photo = verified_alert_photos.get(item)
                if first or not old or percent < 50 or not photo or item in queued_cards:
                    continue
                if Decimal(old) <= Decimal(current) or abs(100 - Decimal(current)*100/Decimal(old) - percent) > 1:
                    continue
                visual = verified_alert_fingerprints.get(item)
                key = identity(name,current,old,visual or "")
                entry = {"item":list(item),"visual":visual,"colors":verified_alert_colors.get(item)}
                if not demo and sent_before(entry):
                    print("- Matched previously delivered card before enqueue",key[:10],flush=True)
                    queued_cards.add(item)
                    continue
                image_data = (alert_report.parent / "keeta-alert-images" / photo).read_bytes()
                if len(image_data) > 600000:
                    continue
                def upload(data):
                    if data:
                        return None
                    data.update(card=base64.b64encode(image_data).decode(), visual=visual,
                                colors=verified_alert_colors.get(item))
                    return True
                queue_api.update("cards/" + key, upload)
                batch[key] = entry
            if batch:
                queue_api.enqueue(batch)
                queued_cards.update(tuple(card["item"]) for card in batch.values())
                print("- Submitted eligible cards:",len(batch),"total",len(queued_cards),flush=True)

        def restore_card(key, item):
            import base64, hashlib
            data, _ = queue_api.read("cards/" + key)
            if key != identity(*item[:3],data["visual"] or ""):
                raise ValueError("Invalid card key")
            raw = base64.b64decode(data["card"],validate=True)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "PNG" or image.width > 960 or image.height > 1920:
                    raise ValueError("Invalid card dimensions")
                if card_fingerprint(image) != data["visual"] or card_color_profile(image) != data["colors"]:
                    raise ValueError("Card fingerprint mismatch")
            name = hashlib.sha256(raw).hexdigest()+".png"
            for folder in ("keeta-alert-images","keeta-alert-previews"):
                dest = alert_report.parent / folder
                dest.mkdir(exist_ok=True)
                (dest / name).write_bytes(raw)
            verified_alert_photos[item] = name
            verified_alert_fingerprints[item] = data["visual"]
            verified_alert_colors[item] = data["colors"]

        def new_direct_offer(offer):
            name, current, old, percent, first = offer
            if first or not old or percent < minimum_discount or offer not in verified_alert_photos:
                return False
            if Decimal(old) <= Decimal(current) or abs(100 - Decimal(current)*100/Decimal(old) - percent)>1:
                return False
            work = {"item":list(offer), "visual":verified_alert_fingerprints.get(offer),
                    "colors":verified_alert_colors.get(offer)}
            from scripts.keemart_work import same_card
            if offer in queued_cards or any(same_card(prev, work) for prev in direct_seen):
                return False
            if not names_probe and sent_before(work):
                queued_cards.add(offer)
                print("- Previous alert skipped before opening product",flush=True)
                return False
            direct_seen.append(work)
            queued_cards.add(offer)
            return True

        def sent_before(work):
            import hashlib
            from scripts.keemart_work import same_card
            io = queue_api.io
            base = io.url.split("/contents/scans/")[0]+"/contents/"
            def read_ledger(path):
                req = io.request(base+path+".json?ref="+io.branch,headers=io.headers)
                try:
                    with io.urlopen(req,timeout=8) as response:
                        return json.loads(io.b64decode(json.load(response)["content"]))
                except io.http_error as error:
                    if error.code == 404:
                        return []
                    raise
            price = ":".join(str(int(Decimal(value)*100)) for value in work["item"][1:3])
            try:
                if not hasattr(queue_api, "old_photos"):
                    old_history = read_ledger("previous-photo-deliveries")
                    queue_api.old_photos = old_history.get("profiles",{})
                    queue_api.old_keys = set(old_history.get("keys",[]))
                if direct_scan:
                    import unicodedata
                    label = unicodedata.normalize("NFKC",work["item"][0]).lower().translate(arabic_letters)
                    label = re.sub(r"[\u064b-\u065f\u0670]", "",label)
                    label = "".join(ch for ch in label if ch.isalnum())
                    parts = [int(v) for v in price.split(":")]+[work["item"][3]]
                    data = ["card-image-v1",work["visual"],*parts] if work.get("visual") else [label,*parts]
                    def key_for(data):
                        return hashlib.sha256(json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
                    if key_for(data) in queue_api.old_keys:
                        return True
                    if not work.get("visual") or not work.get("colors"):
                        for key in {key_for(data),key_for([label,*parts])}:
                            if read_ledger("delivered/"+key[:2]+"/"+key):
                                return True
                        return False
                bucket = hashlib.sha256(price.encode()).hexdigest()
                if not hasattr(queue_api,"prior_buckets"):
                    queue_api.prior_buckets = {}
                if direct_scan or bucket not in queue_api.prior_buckets:
                    queue_api.prior_buckets[bucket] = read_ledger("visual-offers/"+bucket)
                rows = queue_api.old_photos.get(price,[])+queue_api.prior_buckets[bucket]
                if direct_scan and not rows:
                    key = key_for(data)
                    if read_ledger("delivered/"+key[:2]+"/"+key):
                        return True
                return any(same_card(work, {
                    "item":work["item"],"visual":row["hash"],"colors":row["colors"]}) for row in rows)
            except (OSError,ValueError,KeyError,TypeError,AttributeError):
                # Final Telegram reservation still performs the authoritative checks.
                return False

        def process_offers():
            processed = 0
            while time.monotonic() < deadline:
                claimed = queue_api.claim("offers",seconds=540)
                if not claimed:
                    groups, _ = queue_api.read("categories")
                    if groups and all(group["state"] == "done" for group in groups.values()):
                        tasks, _ = queue_api.read("offers")
                        if all(task["state"] in ("done","fallback") for task in tasks.values()):
                            print("- Final offer tally",len(tasks),"verified",sum(bool(task.get("result",{}).get("product_id")) for task in tasks.values()),flush=True)
                            if demo and not any(task["state"]=="done" for task in tasks.values()):
                                raise SystemExit(64)
                            return
                    time.sleep(35)
                    continue
                key, work = claimed
                expected = tuple(work["item"])
                restore_card(key,expected)
                words = re.findall(r"[A-Za-z\u0621-\u064a0-9]+",expected[0])
                brand_terms = {"سيتافيل":"Cetaphil", "بيوديرما":"Bioderma", "سيلينز":"Celenes",
                               "افالون":"Avalon", "لاروش":"La Roche", "سيرافي":"Cerave"}
                brand = brand_terms.get(arabic_tab_key(words[0])) if words else None
                term = (brand if brand and work["attempts"] == 1 else
                        " ".join(words[:3 if work["attempts"] == 1 else 2]))
                if term.isascii():
                    term = term.replace(" ","%s")
                result = None
                started = time.monotonic()
                try:
                    for recovery in range(3):
                        if recovery:
                            print("- Recovering interrupted search", recovery, flush=True)
                        if not stable_search_home():
                            continue
                        try:
                            if term:
                                result = verify_search_item(term,expected)
                            break
                        except InterruptedError:
                            record_issue("search-interrupted-"+str(recovery),key[:8])
                except (OSError,subprocess.SubprocessError) as error:
                    print("- Lookup interrupted", type(error).__name__, flush=True)
                    record_issue("lookup-failed",key[:10])
                processed += 1
                report = {k:result[k] for k in ("name","size","product_id")} if result else None
                state = queue_api.settle("offers",key,work["attempts"],report)
                print("- Queue lookup",key[:10],state,round(time.monotonic()-started,1),flush=True)
                if state in ("done","fallback"):
                    if result:
                        verified_alert_details[expected] = result
                    verified_alerts.add(expected)
                    publish_verified_alerts()
            raise SystemExit(75)

        if skin_pilot:
            demo = os.environ["KEEMART_QUEUE_MODE"] == "pilot"
            queue_api = CatalogWork(ScanCheckpoint(ribbon_part),ribbon_part)
            queued_cards = set()
            direct_seen = []
            consecutive_failures = 0
            if not coverage_only:
                process_offers()
                raise SystemExit(0)

        if coverage_only:
            while time.monotonic() < deadline:
                sequential_ribbon_trial(storefront)
                groups,_ = queue_api.read("categories")
                if groups and all(task["state"]=="done" for task in groups.values()):
                    raise SystemExit(0)
                storefront = recover_storefront(sizes)
            raise SystemExit(75)

        if sequential_ribbon_check:
            phases = (False, True) if ribbon_part == 0 else (True, False)
            if not paired_validation:
                phases = (fast_grid,)
            scroll_comparison = {}
            for index, fast_grid in enumerate(phases):
                if index:
                    coverage["categories"].clear()
                    preserved_category_reads.clear()
                    verified_alerts.clear()
                    verified_alert_photos.clear()
                    verified_alert_fingerprints.clear()
                    verified_alert_colors.clear()
                    storefront = open_storefront([], sizes)
                    if not storefront_has_arabic_ui(storefront):
                        raise SystemExit("The Arabic storefront did not reopen for the second scan.")
                sequential_ribbon_trial(storefront)
                incomplete = full_queue_scan and (coverage.get("categories_with_incomplete_reads")
                                                  or not coverage.get("checkpoint_saved", False))
                if paired_validation:
                    category = coverage["planned_categories"][0]
                    result = coverage["categories"].get(category, {})
                    scroll_comparison[fast_grid] = (result, {(row["name"], tuple(row["prices_as_read"])) for row in result.get("cards", [])})
                if incomplete or coverage.get("status") == "ribbon_device_unavailable":
                    raise SystemExit(1)
            if paired_validation:
                baseline, old_cards = scroll_comparison[False]
                fast, new_cards = scroll_comparison[True]
                comparison = {
                    "category": category,
                    "baseline_seconds": baseline.get("reading_seconds"),
                    "fast_seconds": fast.get("reading_seconds"),
                    "baseline_cards": len(old_cards), "fast_cards": len(new_cards),
                    "missing_cards": len(old_cards - new_cards), "extra_cards": len(new_cards - old_cards),
                    "baseline_more": baseline.get("more_presses"), "fast_more": fast.get("more_presses"),
                    "guarded_swipes": fast.get("guarded_swipes"), "guarded_backfills": fast.get("guarded_backfills"),
                    "comparable": bool(old_cards and new_cards and not baseline.get("restored_from_checkpoint")
                                       and not fast.get("restored_from_checkpoint")),
                }
                coverage["scroll_comparison"] = comparison
                save_progress()
                print("- Keemart guarded swipe comparison: " + json.dumps(comparison, ensure_ascii=False), flush=True)
            raise SystemExit(0)
        if navigation_check and not tab_theme_check:
            walk_category_inventory(storefront)
            if not coverage.get("tabs_not_opened"):
                raise SystemExit(0)
            deadline = min(deadline, time.monotonic() + 12 * 60)
            storefront = open_storefront([], sizes)
            print("- Starting a time-bounded fallback for the remaining category tabs.", flush=True)
        scan_order = ("Storefront offers", *targets, *(targets if full_scan else ()))
        last_grid = None
        current_department = None
        storefront_lost = False
        failed_recoveries = 0
        for index, category in enumerate(scan_order):
            if navigation_check and (category == "Storefront offers" or
                                     coverage["categories"].get(category, {}).get("status") == "tab_opened"):
                continue
            retry = index > len(targets)
            if retry:
                prior = coverage["categories"].get(category, {})
                if prior.get("status") == "tab_opened" or (
                    prior.get("status") not in retryable_categories and prior.get("cards")
                ):
                    continue
                actions.discard(f"benchmark open {category}")
                print(f"- Retrying {category} after {prior['status']}.", flush=True)
            if time.monotonic() >= deadline:
                break
            category_started = time.monotonic()
            category_pattern = category_patterns.get(category)
            if (full_scan or flower_check) and category_pattern:
                coverage["categories"][category] = {"status": "seeking", "attempt": 2 if retry else 1}
                save_progress()
            entered_from_strip = False
            if full_scan and foreground_is_keeta() is False:
                storefront_lost = True
                last_grid = None
            if full_scan and storefront_lost:
                if failed_recoveries == 2:
                    try:
                        subprocess.run(["adb", "shell", "am", "force-stop", app],
                                       timeout=8, check=True, capture_output=True)
                    except subprocess.SubprocessError:
                        print("- Keeta could not be restarted during storefront recovery.", flush=True)
                current_storefront = recover_storefront(sizes)
                if not storefront_is_visible(current_storefront):
                    record_issue("storefront-recovery-failed", category)
                    coverage["categories"][category].update(status="storefront_recovery_failed")
                    save_progress()
                    failed_recoveries += 1
                    if failed_recoveries >= 4:
                        print("- Storefront unavailable after four recovery cycles. Remaining categories are listed in coverage.", flush=True)
                        break
                    continue
                failed_recoveries = 0
                storefront_lost = False
                last_grid = None
                current_department = None
            if full_scan and last_grid is not None:
                # Returning to an earlier missing category should first reverse the usual traversal.
                entered_from_strip = open_category_from_strip(category, reverse_first=retry)
                if not entered_from_strip:
                    current_storefront = []
                    for _ in range(2):
                        if foreground_is_keeta() is not True or not try_android_input("keyevent", "KEYCODE_BACK"):
                            break
                        time.sleep(1.2)
                        current_storefront = keeta_ui(compressed_only=True, dump_timeout=6)
                        if storefront_is_visible(current_storefront):
                            break
                    if not storefront_still_visible(current_storefront):
                        current_storefront = recover_storefront(sizes)
                        current_department = None
                    if not storefront_still_visible(current_storefront):
                        print(f"- Deferring {category} after losing the storefront; recovery continues.", flush=True)
                        record_issue("storefront-recovery-failed", category)
                        coverage["categories"][category].update(status="storefront_recovery_failed")
                        save_progress()
                        storefront_lost = True
                        failed_recoveries = 1
                        continue
                    last_grid = None
            if category != "Storefront offers" and not entered_from_strip:
                nodes = keeta_ui(compressed_only=full_scan, dump_timeout=7 if full_scan else 16)
                if full_scan and address_selector_is_visible(nodes):
                    overlay_actions = set()
                    while complete_keeta_address(nodes, overlay_actions):
                        nodes = keeta_ui(compressed_only=True, dump_timeout=7)
                    if address_selector_is_visible(nodes):
                        record_issue("address-popup-blocked", category)
                        coverage["categories"][category].update(status="storefront_recovery_failed")
                        save_progress()
                        storefront_lost = True
                        continue
                if full_scan and not storefront_still_visible(nodes):
                    nodes = recover_storefront(sizes)
                    current_department = None
                    if not storefront_still_visible(nodes):
                        storefront_lost = True
                        coverage["categories"][category].update(status="storefront_recovery_failed")
                        record_issue("storefront-recovery-failed", category)
                        save_progress()
                        continue
                wanted_department = departments_by_category.get(category)
                if full_scan and wanted_department and wanted_department != current_department:
                    nodes, switched = select_catalog_department(nodes, wanted_department)
                    if switched:
                        current_department = wanted_department
                        if not storefront_still_visible(nodes):
                            nodes = recover_storefront(sizes)
                            current_department = None
                        if not storefront_still_visible(nodes):
                            storefront_lost = True
                            coverage["categories"][category].update(status="storefront_recovery_failed")
                            save_progress()
                            continue
                choice = []
                labels = visible_labels(nodes)
                visible_categories = {category_for_tab(label) for label in labels}
                near_bottom = bool(visible_categories.intersection(list(arabic_category_aliases)[-8:])) or any(
                    re.search(r"تحسين خدمات كيمارت|أكمل الاستبيان|عروض عشانك|improve keemart|offers for you", label, re.I)
                    for label in labels
                )
                directions = ((True, False) if near_bottom or retry else (False, True)) if full_scan else (False,)
                for searching_up in directions:
                    duplicate_views = 0
                    previous_view = []
                    hunt_stop = min(deadline, time.monotonic() + 26) if full_scan else deadline
                    for seek in range(14 if full_scan else 7):
                        if time.monotonic() >= hunt_stop:
                            break
                        collect_storefront_labels(nodes, current_department or "storefront")
                        choice = [node for node in nodes if safe_storefront_category_link(node, category)]
                        if choice:
                            break
                        labels = visible_labels(nodes)
                        duplicate_views = duplicate_views + 1 if labels == previous_view else 0
                        previous_view = labels
                        if duplicate_views >= 2:
                            break
                        top = height * 235 // 640
                        bottom = height * 474 // 640
                        from_y, to_y = (top, bottom) if searching_up else (bottom, top)
                        if not try_android_input("swipe", str(width * 155 // 320), str(from_y),
                                                 str(width * 155 // 320), str(to_y), "430"):
                            break
                        time.sleep(1.5)
                        nodes = keeta_ui(compressed_only=full_scan, dump_timeout=6 if full_scan else 16)
                        if full_scan and not storefront_still_visible(nodes):
                            storefront_lost = True
                            break
                    if choice or storefront_lost:
                        break
                if not choice:
                    record_issue("category-not-found", category)
                    status = "storefront_recovery_failed" if storefront_lost else "category_link_not_found"
                    if storefront_lost:
                        print(f"- Storefront left the catalog while seeking {category}; recover before the next search.", flush=True)
                        current_department = None
                    else:
                        print(f"- Benchmark category {category}: no visible category link.", flush=True)
                    if full_scan or flower_check:
                        coverage["categories"][category].update(status=status, seconds=round(time.monotonic()-category_started, 1))
                        save_progress()
                    continue
                if not tap(choice, re.escape(caption(choice[0])), actions, f"benchmark open {category}", pause=2):
                    record_issue("category-tap-failed", category)
                    print(f"- Benchmark category {category}: could not tap its category link.", flush=True)
                    if full_scan or flower_check:
                        coverage["categories"][category].update(status="category_input_failed", seconds=round(time.monotonic()-category_started, 1))
                        save_progress()
                    continue

            if category != "Storefront offers":
                if not entered_from_strip and not category_grid_is_visible(category, wait_for_load=True):
                    record_issue("category-header-unverified", category)
                    print(f"- Grid {category}: active category could not be verified; skipping its prices.", flush=True)
                    if full_scan or flower_check:
                        coverage["categories"][category].update(status="category_header_not_verified", seconds=round(time.monotonic()-category_started, 1))
                        save_progress()
                    if full_scan:
                        last_grid = category_for_tab(selected_category_tab(), tolerate_ocr=True)
                        if last_grid is None:
                            visible = keeta_ui(compressed_only=True, dump_timeout=6)
                            if address_selector_is_visible(visible):
                                complete_keeta_address(visible, set())
                            storefront_lost = not storefront_is_visible(keeta_ui(compressed_only=True, dump_timeout=6))
                    else:
                        try_android_input("keyevent", "KEYCODE_BACK")
                        time.sleep(2)
                    continue
                if category_swipe_probe:
                    probe_category_strip(category)
                if full_scan:
                    last_grid = category
                if navigation_check:
                    coverage["categories"][category].update(
                        status="tab_opened", entered_via="category_strip" if entered_from_strip else "storefront",
                        seconds=round(time.monotonic() - category_started, 1),
                    )
                    if tab_theme_check or category in {"Fruits & Flowers", "Poultry", "Deodorants", "Home Appliances"}:
                        record_issue("verified-tab", category)
                    print(f"- Opened and verified category tab: {category}", flush=True)
                    save_progress()
                    continue
                scan_product_grid(category, category_started, entered_from_strip=entered_from_strip,
                                  retry=retry, grid_deadline=deadline)
                if not full_scan:
                    try_android_input("keyevent", "KEYCODE_BACK")
                    time.sleep(2)
                continue

            previous = []
            category_seen = set()
            for page in range(3):
                listing_nodes = (storefront if category == "Storefront offers" and page == 0
                                 else keeta_ui(compressed_only=(category != "Storefront offers")))
                labels = summarize(f"Benchmark {category} viewport {page + 1}", listing_nodes, limit=55)
                if page > 0 and labels == previous:
                    break
                previous = labels
                listing_boxes = {} if mode == "catalog-alerts" else None
                observed, page_candidates, skipped = verify_cards(listing_nodes, card_bounds=listing_boxes)
                category_seen.update(observed)
                listing_names.update(observed)
                qualifying.update(page_candidates)
                skipped_badges += skipped
                if mode == "catalog-alerts" and page_candidates:
                    try:
                        capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=5)
                        collect_visible_alerts(capture, set(), {})
                    except (OSError, subprocess.SubprocessError):
                        print("- Could not capture product cards for screenshot verification.", flush=True)
                if page < 2:
                    if not try_android_input("swipe", str(width * 155 // 320),
                                             str(height * 474 // 640), str(width * 155 // 320),
                                             str(height * 235 // 640), "430"):
                        break
                    time.sleep(2)
            for name, current, original, percent, first_order in sorted(category_seen)[:8]:
                print(f"- Verified {category} listing: {name} | SAR {current} / SAR {original} | {percent}%", flush=True)
            print(f"- Timing: {category} took {time.monotonic() - category_started:.1f}s; "
                  f"verified price pairs: {len(category_seen)}", flush=True)
            if category != "Storefront offers":
                try_android_input("keyevent", "KEYCODE_BACK")
                time.sleep(3)

        if full_scan or flower_check:
            coverage["categories_with_card_reads"] = sum(bool(row.get("cards")) for row in coverage["categories"].values())
            coverage["categories_without_card_reads"] = [target for target in targets
                                                        if not coverage["categories"].get(target, {}).get("cards")]
            coverage["storefront_name_candidates"] = sorted(inventory_candidates)
            coverage["categories_name_inventory"] = [
                {"category": target,
                 "observed_names": coverage["observed_category_names"].get(target, {}),
                 "state": coverage["categories"].get(target, {}).get("status", "not_attempted")}
                for target in targets
            ]
            print(f"- Category name inventory: {len(coverage['observed_category_names'])} names recognized.", flush=True)
            coverage["issue_images"] = [{"issue": kind, "category": category, "file": filename.removesuffix(".png") + ".encrypted.json"}
                                        for (kind, category), filename in issue_paths.items()]
            coverage["categories_with_incomplete_reads"] = [
                target for target in targets
                if coverage["categories"].get(target, {}).get("status") != "no_screen_movement"
            ]
            coverage["status"] = (
                "time_budget_reached" if time.monotonic() >= deadline
                else "partial_coverage" if coverage["categories_with_incomplete_reads"]
                else "all_categories_read"
            )
            if navigation_check:
                opened_tabs = [target for target in targets
                               if coverage["categories"].get(target, {}).get("status") == "tab_opened"]
                coverage["opened_tabs"] = opened_tabs
                coverage["tabs_not_opened"] = [target for target in targets if target not in opened_tabs]
                coverage["status"] = "all_tabs_opened" if len(opened_tabs) == len(targets) else "partial_navigation"
                print(f"- Navigation verification: {len(opened_tabs)}/{len(targets)} category tabs opened.", flush=True)
            if not navigation_check:
                print(f"- Coverage: {coverage['categories_with_card_reads']}/{len(targets)} categories with card reads.", flush=True)
            save_progress()
        print(f"- Benchmark price pairs verified: {len(listing_names)}", flush=True)
        print(f"- Benchmark category cards with OCR price text: {ocr_card_count}", flush=True)
        print(f"- Benchmark candidates with at least {minimum_discount}% discount: {len(qualifying)}", flush=True)
        print(f"- Benchmark unverified high-discount badge sightings: {skipped_badges}", flush=True)
        for name, current, original, percent, first_order in sorted(qualifying):
            print(f"- Dry run alert: {name} | SAR {current} / SAR {original} | {percent}% | topic 45295", flush=True)
        print(f"- Timing: category benchmark took {time.monotonic() - scan_started:.1f}s", flush=True)
        if mode == "catalog-alerts":
            publish_verified_alerts()
            print(f"- Offers verified on product cards with discounts of {minimum_discount}% or more: {len(verified_alerts)}", flush=True)
    else:
        if sequential_ribbon_check and not arabic_catalog:
            record_issue("ribbon-storefront-not-arabic")
            print("- Stopped the ribbon test before opening categories because Keemart Arabic could not be verified.", flush=True)
        else:
            record_issue("storefront-not-reached")
        summarize("Benchmark blocked before opening the storefront", storefront or link_nodes)
        if full_scan or flower_check or sequential_ribbon_check:
            report = pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-full-scan.json"
            report.write_text(json.dumps({"status": "arabic_storefront_not_verified" if not arabic_catalog else "storefront_not_reached",
                                          "arabic_verified": arabic_catalog,
                                          "categories": {}}, ensure_ascii=False, indent=2),
                              encoding="utf-8")
            if sku_alert_scan:
                raise SystemExit(75)
else:
    print("\n### Keemart catalog and delivery area survey", flush=True)
    display = subprocess.check_output(["adb", "shell", "wm", "size"], text=True, timeout=8)
    sizes = re.findall(r"(\d+)x(\d+)", display)
    if product_is_visible(link_nodes) and sizes:
        width, height = map(int, sizes[-1])
        # Close the verified product detail screen to reach the Keemart storefront.
        subprocess.run(["adb", "shell", "input", "tap", str(width * 24 // 320),
                        str(height * 48 // 640)], timeout=8, check=True)
        time.sleep(6)
        storefront = keeta_ui()
        for attempt in range(3):
            if visible_labels(storefront):
                break
            time.sleep(4)
            storefront = keeta_ui()
        summarize("Keemart storefront and delivery address", storefront)
        has_storefront = any(re.search(r"min delivery|discover more|free delivery|keemart|"
                                       r"توصيل|كيتا مارت", text, re.I)
                             for text in visible_labels(storefront))
        if has_storefront:
            category_control = (r"all categories|browse categories|shop by category|categories|"
                                r"كل الفئات|جميع الفئات|التصنيفات|تسوق حسب الفئة")
            if tap(storefront, category_control, actions, "Keemart categories control", pause=4):
                storefront = keeta_ui()
            def catalog_labels(current):
                labels = visible_labels(current)
                for index in range(len(labels) - 1):
                    if labels[index].isdigit() and labels[index + 1].casefold() in {"min", "min delivery"}:
                        return labels[:index]
                return labels

            unchanged = 0
            for page in range(30):
                summarize(f"Keemart catalog viewport {page + 1}", storefront)
                subprocess.run(["adb", "shell", "input", "swipe", str(width * 155 // 320),
                                str(height * 489 // 640), str(width * 155 // 320),
                                str(height * 230 // 640), "520"], timeout=8, check=True)
                time.sleep(2)
                next_viewport = keeta_ui()
                unchanged = unchanged + 1 if catalog_labels(next_viewport) == catalog_labels(storefront) else 0
                storefront = next_viewport
                if unchanged == 2:
                    print("- Keemart catalog reached a stable final viewport.")
                    break
            else:
                print("- Keemart catalog hit the 30-viewport survey limit.")

            for attempt in range(12):
                if any(re.search(r"al olaya|riyadh|العليا|الرياض", text, re.I)
                       for text in visible_labels(storefront)):
                    break
                subprocess.run(["adb", "shell", "input", "swipe", str(width * 155 // 320),
                                str(height * 205 // 640), str(width * 155 // 320),
                                str(height * 559 // 640), "115"], timeout=8, check=True)
                time.sleep(1)
                storefront = keeta_ui()
            if any(re.search(r"al olaya|riyadh|العليا|الرياض", text, re.I)
                   for text in visible_labels(storefront)):
                # The storefront's delivery address stays in the toolbar above the catalog.
                subprocess.run(["adb", "shell", "input", "tap", str(width * 156 // 320),
                                str(height * 68 // 640)], timeout=8, check=True)
                time.sleep(4)
                summarize("Keemart delivery address selector", keeta_ui(), limit=45)
        else:
            print("- The storefront was not confirmed after closing the product.")
    else:
        print("- The share link did not reach the verified product screen.")
if mode == "catalog-alerts" and not arabic_selected and not strict_arabic:
    print("- Reopening Keeta home to reach its language preference after the completed scan.", flush=True)
    try:
        subprocess.run(["adb", "shell", "am", "force-stop", app], timeout=8, check=True)
        subprocess.run(["adb", "shell", "monkey", "-p", app, "-c", "android.intent.category.LAUNCHER", "1"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=18, check=True)
    except subprocess.SubprocessError:
        print("- Keeta home could not reopen for the language check.", flush=True)
    for locale_retry in range(3):
        time.sleep(5)
        if set_keeta_arabic():
            arabic_nodes = [node for node in snapshot() if node.get("package") == app]
            arabic_text = " | ".join(visible_labels(arabic_nodes)[:24])
            print("- Keeta screen after changing language: " + arabic_text, flush=True)
            if re.search(r"الحساب|الرئيسية|الطلبات|كيتا|اللغة|بحث|مطاعم", arabic_text):
                arabic_capture = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=8)
                (pathlib.Path(os.environ["RUNNER_TEMP"]) / "keeta-benchmark-category.png").write_bytes(arabic_capture)
            break