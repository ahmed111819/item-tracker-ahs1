import hashlib
import json
import re
import time
import unicodedata
from urllib.error import HTTPError


def canonical(text):
    letters = str.maketrans("أإآٱى٠١٢٣٤٥٦٧٨٩", "ااااي0123456789")
    text = unicodedata.normalize("NFKC", text).casefold().translate(letters)
    return re.sub(r"[\W_ـ]+", "", text)


def identity(name, current, previous, fingerprint):
    value = json.dumps([canonical(name), current, previous, fingerprint], ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def same_card(left, right):
    if left["item"][1:3] != right["item"][1:3]:
        return False
    if not all(row.get("visual") and row.get("colors") for row in (left, right)):
        return False
    from base64 import b64decode
    a, b = (b64decode(row["colors"], validate=True) for row in (left, right))
    distance = (int(left["visual"], 16) ^ int(right["visual"], 16)).bit_count()
    return (distance <= 4 and len(a) == len(b) == 432
            and sum(abs(x-y) for x, y in zip(a, b)) <= len(a)*6)


class CatalogWork:
    """Share category and offer leases using optimistic GitHub contents updates."""

    def __init__(self, checkpoint, worker):
        self.io = checkpoint
        self.worker = str(worker)
        self.root = checkpoint.url.rsplit("/", 1)[0]

    def read(self, path):
        io = self.io
        request = io.request(self.root + "/" + path + ".json?ref=" + io.branch, headers=io.headers)
        try:
            with io.urlopen(request, timeout=10) as response:
                envelope = json.load(response)
        except HTTPError as error:
            if error.code == 404:
                return {}, None
            raise
        return json.loads(io.b64decode(envelope["content"])), envelope["sha"]

    def update(self, path, change):
        import random
        io = self.io
        for attempt in range(10):
            data, sha = self.read(path)
            result = change(data)
            if result is None:
                return None
            content = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            payload = {"branch": io.branch, "message": "Update Keemart " + path, "content": io.b64encode(content).decode()}
            if sha:
                payload["sha"] = sha
            request = io.request(self.root + "/" + path + ".json", method="PUT", headers=io.headers,
                                 data=json.dumps(payload).encode())
            try:
                with io.urlopen(request, timeout=12) as response:
                    response.read()
                return result
            except HTTPError as error:
                if error.code not in (409, 422):
                    raise
                time.sleep(random.uniform(.3, min(4, .6 * (attempt + 1))))
        raise RuntimeError("Concurrent catalog update did not settle")

    def enqueue(self, entries):
        def add(data):
            added = 0
            for key, card in entries.items():
                if key in data or any(same_card(existing, card) for existing in data.values()):
                    continue
                data[key] = dict(card, state="ready", attempts=0)
                added += 1
            return added or None
        return self.update("offers", add)

    def claim(self, path, seconds=240):
        def select(data):
            now = int(time.time())
            for key, task in data.items():
                if path=="categories" and task.get("last_failed")==self.worker and task.get("avoid_until",0)>now:
                    continue
                if task["state"] in ("done", "fallback") or task.get("until", 0) > now:
                    continue
                task.update(state="active", until=now+seconds, owner=self.worker,
                            attempts=task["attempts"]+1)
                return key, task
        return self.update(path, select)

    def settle(self, path, key, generation, result=None, renew=False, seconds=240):
        def apply(data):
            task = data[key]
            if task.get("owner") != self.worker or task["attempts"] != generation or task["state"] != "active":
                return None
            if renew:
                task["until"] = int(time.time()) + seconds
            elif result is not None:
                task.update(state="done", result=result, until=0)
            else:
                state = "fallback" if path == "offers" and generation >= 2 else "ready"
                task.update(state=state, until=0)
                if path=="categories":
                    task.update(last_failed=self.worker,avoid_until=int(time.time())+75)
            return task["state"]
        return self.update(path, apply)


from PIL import Image
import io
import subprocess

def storefront_search_row(png):
    with Image.open(io.BytesIO(png)) as shot:
        bar = shot.convert("RGB").resize((320,640))
    rows = []
    for y in range(34,146):
        white = sum(min(bar.getpixel((x,y))) > 235 for x in range(76,221,4))
        if white < 27:
            continue
        green = 0
        for x in (*range(16,70,2), *range(250,304,2)):
            r,g,b = bar.getpixel((x,y))
            green += g > 108 and g-r > 54 and g-b > 44
        if green >= 11:
            rows.append(y)
    if len(rows) >= 13 and rows[-1]-rows[0] <= 45:
        return rows[len(rows)//2]
    return None


def locate_price_pair(frame, offer):
    with Image.open(io.BytesIO(frame)) as shot:
        width, height = shot.size
        matches = []
        for col in range(3):
            left = col * width // 3 + width * 17 // 100
            right = (col+1) * width // 3
            panel = shot.crop((left, 0, right, height)).convert("RGB")
            pixels = panel.load()
            rows = []
            for y in range(height*26//100, height*83//100, 2):
                count = 0
                for x in range(0, panel.width, 2):
                    r,g,b = pixels[x,y]
                    if r > 190 and 38 <= g < 153 and r-g > 78 and b < 105:
                        count += 1
                if count >= 4:
                    if not rows or y - rows[-1][-1] > 6:
                        rows.append([])
                    rows[-1].append(y)
            for group in rows:
                if not height*.009 < group[-1]-group[0] < height*.024:
                    continue
                y = (group[0]+group[-1])//2
                tile = panel.crop((0,y-height//65,panel.width,y+height//65))
                tile = tile.getchannel("G").point(lambda p: 0 if p < 170 else 255)
                buf = io.BytesIO()
                tile.resize((tile.width*2,tile.height*2)).save(buf,format="PNG")
                raw = subprocess.run(["tesseract","stdin","stdout","-l","eng","--psm","7","-c",
                                      "tessedit_char_whitelist=0123456789."],input=buf.getvalue(),
                                     timeout=6,capture_output=True).stdout.decode()
                if re.sub("[^0-9]", "", raw) == offer[1].replace(".",""):
                    matches.append(((2*col+1)*width//6, y-width//6))
        print("- Search price locations", matches, flush=True)
        return matches
