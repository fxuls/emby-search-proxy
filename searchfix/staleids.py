"""Stale home-row ids: map a section id that no longer exists to the user's current copy.

HSC's "Home Screen Sync" deletes and recreates every user's home sections, so each sync
gives every row a new id. Apps that keep their row list (Emby for iOS, Android TV, Emby Web
after sleep) keep asking for the old ids, and Emby answers 500 (NullReferenceException in
ContentService.Get(GetSectionItems)), so those rows come up blank until the app reloads.

searchfix fetches each user's HomeSections whenever it serves their rows. SectionMemory
remembers what every id it saw showed (a signature: section type, name, tag/genre/studio
query, library) and keeps that on disk. When a request names an id that's no longer in the
user's HomeSections, resolve() finds the user's current section with the same signature.

Matching, first tier with exactly one candidate wins:
  1. everything in the signature
  2. same type and same query (TagIds/GenreIds/StudioIds), e.g. a row that was renamed
  3. same type and same name, e.g. "Continue Watching", "Latest Movies"
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request

import rowshuffle


def signature(section):
    """What a section shows, without its id."""
    return {
        "type": section.get("SectionType") or "",
        "name": section.get("CustomName") or section.get("Name") or "",
        "query": rowshuffle.row_key(section),
        "parent": (section.get("ParentItem") or {}).get("Id") or section.get("ParentId") or "",
        "collection": section.get("CollectionType") or "",
        "items": ",".join(sorted(section.get("ItemTypes") or [])),
    }


def _tiers(sig):
    """Match keys, most to least specific; None where a tier doesn't apply."""
    return (tuple(sorted(sig.items())),
            ("q", sig["type"], sig["query"]) if sig["query"] else None,
            ("n", sig["type"], sig["name"]) if sig["name"] else None)


def match(old_sig, sections):
    """The id of the one current section that shows what old_sig showed, else None."""
    current = [(s.get("Id"), _tiers(signature(s))) for s in sections if s.get("Id")]
    for tier, key in enumerate(_tiers(old_sig)):
        if key is None:
            continue
        hits = [sid for sid, keys in current if keys[tier] == key]
        if len(hits) == 1:
            return hits[0]
    return None


class SectionMemory:
    """{section id: (user id, signature, last seen)}, kept in a JSON file."""

    def __init__(self, path, keep_days=45, save_every=60):
        self.path, self.keep, self.save_every = path, keep_days * 86400, save_every
        self._d = {}
        self._lock = threading.Lock()
        self._dirty, self._saved = False, 0.0
        try:
            with open(path) as f:
                self._d = json.load(f)
        except (OSError, ValueError):
            pass

    def __len__(self):
        return len(self._d)

    def remember(self, uid, sections):
        now = int(time.time())
        with self._lock:
            for s in sections:
                sid = s.get("Id")
                if not sid:
                    continue
                sig = signature(s)
                old = self._d.get(sid)
                if old is None or old[0] != uid or old[1] != sig or now - old[2] > 3600:
                    self._d[sid] = [uid, sig, now]
                    self._dirty = True
        self.maybe_save()

    def lookup(self, uid, sid):
        """The signature this user's section sid had, or None."""
        with self._lock:
            hit = self._d.get(sid)
        return hit[1] if hit and hit[0] == uid else None

    def resolve(self, uid, sid, sections):
        """The current id for this user's old section sid, or None."""
        sig = self.lookup(uid, sid)
        return match(sig, sections) if sig else None

    def maybe_save(self, force=False):
        now = time.time()
        with self._lock:
            if not self._dirty or (not force and now - self._saved < self.save_every):
                return
            cutoff = now - self.keep
            self._d = {k: v for k, v in self._d.items() if v[2] >= cutoff}
            data = json.dumps(self._d, separators=(",", ":"))
            self._dirty, self._saved = False, now
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                f.write(data)
            os.replace(tmp, self.path)
        except OSError:
            pass


def poll_all_users(memory, upstream, api_key, minutes, log):
    """Every `minutes`, remember every user's sections, so ids get learned even for users
    who don't open the app between two syncs. Runs in a daemon thread."""
    def get(path):
        url = f"{upstream}/emby{path}?{urllib.parse.urlencode({'api_key': api_key})}"
        with urllib.request.urlopen(url, timeout=60) as r:
            return json.loads(r.read())

    def once():
        users = get("/Users")
        n = 0
        for u in users:
            if (u.get("Policy") or {}).get("IsDisabled"):
                continue
            d = get(f"/Users/{u['Id']}/HomeSections")
            memory.remember(u["Id"], d if isinstance(d, list) else d.get("Items", []))
            n += 1
        memory.maybe_save(force=True)
        return n

    def loop():
        while True:
            try:
                n = once()
                log(f"stale: polled {n} users, {len(memory)} section ids remembered")
            except Exception as e:
                log(f"stale: poll failed ({e!r})")
            time.sleep(minutes * 60)

    threading.Thread(target=loop, name="stale-poll", daemon=True).start()
