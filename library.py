"""Song library: recursive scan of the MIDI folder, per-song metadata (length, density,
which instruments a song can feed) cached in library_cache.json, sorting and grouping.

Pure logic, no Tk: the App calls scan()/sort_entries()/group(), and a SongCache worker thread
fills in metadata in the background and reports each result through a callback (the App
routes that through its ui_q so Tk is only touched on the main thread).
"""
import bisect
import json
import os
import threading
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(APP_DIR, "library_cache.json")
CACHE_VERSION = 1
MIDI_EXT = (".mid", ".midi")
DRUM_CHANNEL = 9
CHORD_WINDOW = 0.03          # onsets closer than this count as one chord

SORTS = ["name", "recent", "length", "difficulty"]
SORT_LABELS = ["A–Z", "Recent", "Length", "Difficulty"]


# ------------------------------------------------------------------- scanning
def scan(root):
    """All .mid/.midi files under root (subfolders too; hidden dirs and .git skipped).
    -> [{"path", "rel", "folder", "name", "mtime", "size", "added"}], rel uses '/'."""
    out = []
    if not root or not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d != "__pycache__")
        for f in filenames:
            if f.startswith(".") or not f.lower().endswith(MIDI_EXT):
                continue
            path = os.path.join(dirpath, f)
            try:
                st = os.stat(path)
            except OSError:
                continue
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
            # "recently added": creation time where the OS has one (Windows ctime,
            # macOS birthtime); copying a file keeps its old mtime but gets a new ctime.
            born = getattr(st, "st_birthtime", None)
            if born is None and os.name == "nt":
                born = st.st_ctime
            out.append({"path": path, "rel": rel, "folder": folder,
                        "name": os.path.splitext(f)[0], "mtime": st.st_mtime,
                        "size": st.st_size, "added": max(st.st_mtime, born or 0)})
    return out


# ------------------------------------------------------------------- analysis
def analyze(path):
    """Read one MIDI file -> metadata dict (JSON-safe)."""
    import mido
    mid = mido.MidiFile(path, clip=True)

    changes, progs, raw = [], {}, []       # progs: ch -> [(tick, program)]
    for ti, track in enumerate(mid.tracks):
        tick, open_ = 0, {}
        for msg in track:
            tick += msg.time
            t = msg.type
            if t == "set_tempo":
                changes.append((tick, msg.tempo))
            elif t == "program_change":
                progs.setdefault(msg.channel, []).append((tick, msg.program))
            elif t == "note_on" and msg.velocity > 0:
                key = (msg.channel, msg.note)
                if key in open_:               # retrigger: close the previous one
                    raw[open_[key]][4] = tick
                open_[key] = len(raw)
                raw.append([ti, msg.channel, msg.note, tick, None])
            elif t == "note_off" or (t == "note_on" and msg.velocity == 0):
                i = open_.pop((msg.channel, msg.note), None)
                if i is not None:
                    raw[i][4] = tick
        for i in open_.values():
            raw[i][4] = tick

    # tempo map (same approach as piano_studio.read_tracks)
    changes.sort(key=lambda x: x[0])
    tmap = [(0, 500000)]
    for tick, tempo in changes:
        if tick == 0:
            tmap[0] = (0, tempo)
        elif tick > tmap[-1][0]:
            tmap.append((tick, tempo))
    tpb = mid.ticks_per_beat or 480
    cum = [0.0]
    for i in range(1, len(tmap)):
        cum.append(cum[-1] + (tmap[i][0] - tmap[i - 1][0]) * tmap[i - 1][1] / 1e6 / tpb)
    bounds = [t for t, _ in tmap]

    def secs(tick):
        i = max(0, bisect.bisect_right(bounds, tick) - 1)
        return cum[i] + (tick - tmap[i][0]) * tmap[i][1] / 1e6 / tpb

    for lst in progs.values():
        lst.sort()
    pticks = {ch: [t for t, _ in lst] for ch, lst in progs.items()}

    def program(ch, tick):
        lst = progs.get(ch)
        if not lst:
            return 0                            # GM default: Acoustic Grand
        i = bisect.bisect_right(pticks[ch], tick) - 1
        return lst[max(i, 0)][1]                # before the first change: use the first one

    parts = {}                                  # (track, ch, program) -> [(t, note)]
    drums, end = 0, 0.0
    onsets = []
    for ti, ch, note, on, off in raw:
        t = secs(on)
        end = max(end, secs(off if off is not None else on))
        if ch == DRUM_CHANNEL:
            drums += 1
            continue
        onsets.append(t)
        parts.setdefault((ti, ch, program(ch, on)), []).append((t, note))

    notes = len(onsets)
    onsets.sort()
    span = (onsets[-1] - onsets[0]) if notes > 1 else 0.0
    nps = notes / max(span, 1.0) if notes else 0.0

    all_pitch = sorted(n for p in parts.values() for _, n in p)
    mid_pitch = all_pitch[len(all_pitch) // 2] if all_pitch else 60

    has_piano = has_brass = has_lead = has_melody = False
    other = False
    for (_ti, _ch, prog), pn in parts.items():
        fam = prog // 8
        if fam == 0:
            has_piano = True
        else:
            other = True
        if 56 <= prog <= 63:
            has_brass = True
        elif 64 <= prog <= 87 and len(pn) >= 8:
            has_lead = True
        if len(pn) >= 24 and not 32 <= prog <= 39 and _mono_line(pn, mid_pitch):
            has_melody = True

    return {
        "duration": round(end, 2),
        "notes": notes,
        "drum_notes": drums,
        "nps": round(nps, 2),
        "parts": len(parts),
        "piano": has_piano,
        "drums": drums > 0,
        "brass": has_brass,
        "lead": has_lead,
        "melody": has_melody,
        "piano_only": has_piano and not other and drums == 0,
        # trumpet definition mirrors the instruments module: a brass track or a
        # monophonic lead/melody line
        "trumpet": has_brass or has_lead or has_melody,
    }


def _mono_line(pn, mid_pitch):
    """A part that is (almost) one note at a time and sits at or above the song's middle."""
    pn = sorted(pn)
    groups, last = 0, None
    singles = 0
    size = 0
    for t, _ in pn:
        if last is not None and t - last <= CHORD_WINDOW:
            size += 1
        else:
            if size == 1:
                singles += 1
            if last is not None:
                groups += 1
            size = 1
            last = t
    groups += 1
    if size == 1:
        singles += 1
    pitches = sorted(n for _, n in pn)
    median = pitches[len(pitches) // 2]
    return singles / groups >= 0.9 and median >= max(57, mid_pitch)


# ------------------------------------------------------------------- display
def badges(meta, short=False):
    """['Piano', 'Drums', 'Trumpet'] style list. short=True drops 'Piano' unless the song
    is piano-only (every song can be played on piano), for a narrow column."""
    if not meta or meta.get("error"):
        return ["?"] if meta and meta.get("error") else []
    out = []
    if meta.get("piano") and not short:
        out.append("Piano")
    if meta.get("drums"):
        out.append("Drums" if not short or not meta.get("trumpet") else "Drum")
    if meta.get("trumpet"):
        out.append("Trumpet" if not short or not meta.get("drums") else "Tpt")
    return out


def badge_text(meta, short=False):
    return " · ".join(badges(meta, short))


def fmt_len(sec):
    sec = max(0, int(round(sec or 0)))
    return f"{sec // 60}:{sec % 60:02d}"


def matches(entry, meta, q):
    if not q:
        return True
    q = q.lower()
    hay = f"{entry['name']} {entry['folder']} {badge_text(meta)}".lower()
    return all(w in hay for w in q.split())


def sort_entries(entries, how, meta_of):
    """how in SORTS. Unknown metadata sorts last for length/difficulty."""
    name = lambda e: e["name"].lower()
    if how == "recent":
        return sorted(entries, key=lambda e: (-e.get("added", e["mtime"]), name(e)))
    if how in ("length", "difficulty"):
        field = "duration" if how == "length" else "nps"

        def k(e):
            m = meta_of(e)
            v = m.get(field) if m and not m.get("error") else None
            return (v is None, v or 0, name(e))
        return sorted(entries, key=k)
    return sorted(entries, key=name)


def group(entries):
    """-> [(folder, [entries])]: subfolders A-Z first, then loose files in the root ('')."""
    by = {}
    for e in entries:
        by.setdefault(e["folder"], []).append(e)
    keys = sorted((k for k in by if k), key=str.lower)
    if "" in by:
        keys.append("")
    return [(k, by[k]) for k in keys]


# ------------------------------------------------------------------- cache
class SongCache:
    """Metadata cache keyed by path + mtime + size, persisted as JSON. A single daemon
    worker computes missing entries; on_meta(path, meta) is called from that thread."""

    def __init__(self, path=CACHE_PATH, on_meta=None, on_idle=None):
        self.path = path
        self.on_meta = on_meta
        self.on_idle = on_idle
        self.lock = threading.Lock()
        self.items = {}            # norm path -> {"mtime", "size", "meta"}
        self.pending = []
        self.queued = set()
        self.wake = threading.Event()
        self.dirty = False
        self.thread = None
        self._load()

    @staticmethod
    def _key(path):
        return os.path.normcase(os.path.abspath(path))

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("version") == CACHE_VERSION:
                self.items = data.get("songs") or {}
        except (OSError, ValueError, AttributeError):
            self.items = {}

    def save(self):
        with self.lock:
            if not self.dirty:
                return
            data = {"version": CACHE_VERSION, "songs": dict(self.items)}
            self.dirty = False
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.path)
        except OSError:
            pass

    def get(self, entry):
        """Cached metadata for a scan entry, or None if missing/stale. A file that was only
        moved (same name, size, mtime) reuses its old entry."""
        k = self._key(entry["path"])
        with self.lock:
            it = self.items.get(k)
            if it and it["mtime"] == entry["mtime"] and it["size"] == entry["size"]:
                return it["meta"]
            base = os.path.basename(k)
            for ok, it in self.items.items():
                if (it["size"] == entry["size"] and it["mtime"] == entry["mtime"]
                        and os.path.basename(ok) == base):
                    self.items[k] = it
                    self.dirty = True
                    return it["meta"]
        return None

    def put(self, entry, meta):
        with self.lock:
            self.items[self._key(entry["path"])] = {"mtime": entry["mtime"],
                                                    "size": entry["size"], "meta": meta}
            self.dirty = True

    def prune(self, entries):
        """Forget files that are gone from the scanned library root."""
        keep = {self._key(e["path"]) for e in entries}
        with self.lock:
            for k in [k for k in self.items if k not in keep]:
                del self.items[k]
                self.dirty = True

    def request(self, entries):
        """Queue entries without fresh metadata; returns how many were queued."""
        n = 0
        with self.lock:
            for e in entries:
                k = self._key(e["path"])
                if k in self.queued:
                    continue
                it = self.items.get(k)
                if it and it["mtime"] == e["mtime"] and it["size"] == e["size"]:
                    continue
                self.queued.add(k)
                self.pending.append(e)
                n += 1
        if n:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._work, daemon=True)
                self.thread.start()
            self.wake.set()
        return n

    def compute(self, entry):
        try:
            meta = analyze(entry["path"])
        except Exception as exc:          # broken file: remember that too
            meta = {"error": str(exc)[:200]}
        self.put(entry, meta)
        return meta

    def _work(self):
        last_save = time.monotonic()
        while True:
            with self.lock:
                e = self.pending.pop(0) if self.pending else None
            if e is None:
                self.save()
                if self.on_idle:
                    self.on_idle()
                self.wake.clear()
                with self.lock:
                    if self.pending:
                        continue
                self.wake.wait()
                continue
            meta = self.compute(e)
            with self.lock:
                self.queued.discard(self._key(e["path"]))
            if self.on_meta:
                self.on_meta(e["path"], meta)
            if time.monotonic() - last_save > 5:
                self.save()
                last_save = time.monotonic()

    def wait_idle(self, timeout=60):
        """For tests: block until the queue is drained."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            with self.lock:
                if not self.pending and not self.queued:
                    return True
            time.sleep(0.02)
        return False
