"""
Party mode for Piano Studio - play one song together across several PCs.

How it works
  * Every player runs Piano Studio at their own in-game piano.
  * The host creates a party and gets a short code; friends join with it.
  * Messages travel through a public pub/sub relay (ntfy.sh) over plain HTTPS,
    so nobody has to port-forward or install anything extra.
  * The host splits the loaded song into one part per player and uploads it.
  * "Start together" sends one absolute start time. Each PC syncs its clock
    against internet time servers (SNTP), so everyone starts on the same beat
    even though the relay itself has variable delay.

Standard library only.
"""

import bisect
import base64

import debuglog as dl
import json
import zlib
import secrets
import socket
import ssl
import struct
import threading
import time
import io
import os
import zipfile
import urllib.error
import urllib.request

RELAY = "https://ntfy.sh"
TOPIC_PREFIX = "pianostudio-v1-"
APP_TAG = "ps1"
UA = "PianoStudio/1.0"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MAX_SHARE_BYTES = 1_900_000       # per zip; ntfy.sh caps attachments at 2 MB, bigger shares go in several zips
MAX_MIDI_BYTES = 4_000_000        # per .mid
MAX_UNZIPPED = 80_000_000
MAX_SHARE_COUNT = 2000
NTP_SERVERS = ("time.windows.com", "time.google.com", "pool.ntp.org", "time.cloudflare.com")

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _nl(n):
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 1}"


# ---- HTTPS that survives a stale Windows certificate store -------------------
# Python on Windows only trusts root certificates Windows has already cached.
# When a site moves to a newer root (Let's Encrypt did in 2026), Python fails
# with "certificate has expired" even though browsers are fine. Fall back to
# the certifi bundle (pip install certifi) when that happens.
_ctx = None


def _certifi_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def urlopen(req, timeout):
    global _ctx
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_ctx)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as exc:
        if _ctx is None and isinstance(exc.reason, ssl.SSLCertVerificationError):
            alt = _certifi_context()
            if alt is None:
                raise RuntimeError("HTTPS certificate check failed. "
                                   "Run Install.bat again (or: pip install certifi)") from exc
            _ctx = alt
            return urllib.request.urlopen(req, timeout=timeout, context=_ctx)
        raise


def short_error(exc):
    reason = getattr(exc, "reason", None) or exc
    text = str(reason).split("] ")[-1].replace("(_ssl.c:1032)", "").strip()
    return (text or type(exc).__name__)[:90]


def new_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def clean_code(text):
    return "".join(ch for ch in (text or "").upper() if ch in CODE_ALPHABET)


def pretty_code(code):
    return f"{code[:3]}-{code[3:]}" if len(code) == 6 else code


# =============================================================================
# Clock sync (SNTP)
# =============================================================================

NTP_EPOCH = 2208988800


def _sntp_once(host, timeout=1.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        t0 = time.time()
        s.sendto(b"\x1b" + 47 * b"\0", (host, 123))
        data, _ = s.recvfrom(48)
        t3 = time.time()
    finally:
        s.close()
    w = struct.unpack("!12I", data[:48])
    t1 = w[8] - NTP_EPOCH + w[9] / 2 ** 32
    t2 = w[10] - NTP_EPOCH + w[11] / 2 ** 32
    return ((t1 - t0) + (t2 - t3)) / 2, (t3 - t0) - (t2 - t1)


class Clock:
    """Shared ("true") time. After a sync it runs on perf_counter, so Windows
    stepping its own clock mid-song can't move the beat; only another sync can."""

    def __init__(self):
        self.offset = 0.0        # true time - time.time(), as last measured
        self.error = None        # +- seconds, None until synced
        self.synced = False
        self.pending = False     # a sync is running right now
        self.synced_at = None    # perf_counter() of the last good sync
        self._ref = (time.perf_counter(), time.time())      # (perf, true) pair

    def _samples(self, light):
        samples = []
        for host in NTP_SERVERS:
            for _ in range(2 if light else 3):
                try:
                    samples.append(_sntp_once(host, 1.0 if light else 1.5))
                except OSError:
                    break
            if len(samples) >= (2 if light else 5):
                break
        return samples

    def sync(self, light=False):
        """Full sync always takes the new reading. A light one (used while a song
        is playing) only moves the clock when the change is bigger than the
        measurement noise, so playback doesn't jitter. Returns True if a time
        server answered."""
        self.pending = True
        try:
            samples = self._samples(light)
            if not samples:
                if not light:
                    self.synced = False
                return False
            offset, delay = min(samples, key=lambda s: s[1])
            error = max(0.001, delay / 2)
            perf, wall = time.perf_counter(), time.time()
            shift = (wall + offset) - (self._ref[1] + perf - self._ref[0])
            if light and self.synced and abs(shift) <= error + 0.010:
                self.synced_at = perf
                return True
            self._ref = (perf, wall + offset)
            self.offset, self.error, self.synced, self.synced_at = offset, error, True, perf
            return True
        finally:
            self.pending = False

    def age(self):
        """Seconds since the last good sync (None if never)."""
        return None if self.synced_at is None else time.perf_counter() - self.synced_at

    def now(self):
        perf, true = self._ref
        return true + (time.perf_counter() - perf)

    def perf_at(self, true_time):
        """True (shared) time -> this PC's time.perf_counter() value."""
        perf, true = self._ref
        return perf + (true_time - true)

    def to_local(self, true_time):
        """True (shared) time -> this PC's time.time() value."""
        return true_time - self.offset


# =============================================================================
# Relay (ntfy.sh JSON stream + POST)
# =============================================================================
#
# ntfy.sh limits that matter here (docs.ntfy.sh/publish/#limitations):
#   * a message body over 4096 bytes is turned into an attachment (we would never
#     see it as JSON again), so every message is kept under MAX_BODY;
#   * 60 requests in a burst, then one more every 5 s -> HTTP 429. Bulk messages
#     (song parts) wait behind control messages (start/pause/roster) and 429s are
#     retried for about a minute instead of being dropped;
#   * 250 messages per day per visitor, so the protocol stays chatty-free.

MAX_BODY = 3900
RETRY_429 = (5, 5, 10, 10, 15, 15)


class Relay:
    def __init__(self, topic, on_message, on_status):
        self.url = f"{RELAY}/{topic}"
        self.on_message = on_message
        self.on_status = on_status
        self._stop = threading.Event()
        self._resp = None
        self._out = []           # control messages, sent first
        self._bulk = []          # part chunks and files
        self._busy = False
        self._out_cv = threading.Condition()
        self._seen = []          # recent message ids (a reconnect can replay some)

    def start(self):
        threading.Thread(target=self._read_loop, daemon=True).start()
        threading.Thread(target=self._send_loop, daemon=True).start()

    def close(self):
        self._stop.set()
        with self._out_cv:
            self._out_cv.notify_all()
        resp = self._resp

        def shut():
            # closing a response another thread is reading can block until the next
            # packet arrives, so never do it on the caller's (UI) thread
            try:
                resp.close()
            except Exception:
                pass
        if resp is not None:
            threading.Thread(target=shut, daemon=True).start()

    def drain(self, timeout=1.2):
        """Give queued control messages (a goodbye) a moment to actually go out."""
        end = time.time() + timeout
        while time.time() < end:
            with self._out_cv:
                if not self._out and not self._busy:
                    return True
            time.sleep(0.03)
        return False

    # ---- receive
    def _read_loop(self):
        last_id, since, backoff = None, None, 1
        while not self._stop.is_set():
            mark = last_id or since
            url = f"{self.url}/json" + (f"?since={mark}" if mark else "")
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urlopen(req, 75) as resp:
                    self._resp = resp
                    backoff = 1
                    for raw in resp:
                        if self._stop.is_set():
                            return
                        try:
                            ev = json.loads(raw)
                        except ValueError:
                            continue
                        if ev.get("event") == "open":
                            if since is None and isinstance(ev.get("time"), int):
                                since = ev["time"]      # nothing may be missed after this
                            self.on_status("connected")
                        elif ev.get("event") == "message":
                            last_id = ev.get("id", last_id)
                            self._dispatch(ev)
            except Exception as exc:
                if self._stop.is_set():
                    return
                self.on_status(f"reconnecting: {short_error(exc)}")
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 15)

    def _dispatch(self, ev):
        mid = ev.get("id")
        if mid is not None:
            if mid in self._seen:
                return
            self._seen.append(mid)
            del self._seen[:-300]
        try:
            msg = json.loads(ev.get("message") or "")
        except ValueError:
            return
        if not isinstance(msg, dict) or msg.get("app") != APP_TAG:
            return
        dl.detail("relay in  %s from=%s %s", msg.get("k"), msg.get("from"),
                  {k: v for k, v in msg.items() if k not in ("app", "k", "from", "d", "notes")})
        att = ev.get("attachment") or {}
        self.on_message(msg, att.get("url"))

    # ---- send (ordered within each queue; control messages go before bulk ones)
    def send(self, obj, bulk=False):
        dl.detail("relay out %s %s", obj.get("k"), {k: v for k, v in obj.items()
                                                    if k not in ("app", "k", "d", "notes")})
        self._queue(("msg", obj, None, None), bulk)

    def send_file(self, obj, blob, filename):
        self._queue(("file", obj, blob, filename), True)

    def _queue(self, item, bulk=False):
        with self._out_cv:
            (self._bulk if bulk else self._out).append(item)
            self._out_cv.notify()

    def _send_loop(self):
        while not self._stop.is_set():
            with self._out_cv:
                self._busy = False
                while not self._out and not self._bulk and not self._stop.is_set():
                    self._out_cv.wait(0.5)
                if self._stop.is_set() and not self._out:
                    return
                if not self._out and not self._bulk:
                    continue
                kind, obj, blob, filename = (self._out or self._bulk).pop(0)
                self._busy = True
            body = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
            if len(body) > 4096:
                self.on_status("send failed (message too long for the relay)")
                continue
            attempt = busy = 0
            while attempt < 3 and not self._stop.is_set():
                try:
                    if kind == "msg":
                        req = urllib.request.Request(
                            self.url, data=body.encode(), method="POST",
                            headers={"User-Agent": UA})
                    else:
                        req = urllib.request.Request(
                            self.url, data=blob, method="PUT",
                            headers={"User-Agent": UA, "Filename": filename,
                                     "X-Message": body})
                    urlopen(req, 20).read()
                    if attempt or busy:
                        self.on_status("connected")       # recovered after a retry
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 429 and busy < len(RETRY_429):
                        self.on_status("relay busy, retrying")
                        self._stop.wait(RETRY_429[busy])
                        busy += 1
                        continue
                    if exc.code == 429:
                        self.on_status("send failed (relay limit reached, try again later)")
                    elif exc.code == 413:
                        self.on_status("send failed (too big for the relay)")
                    else:
                        self.on_status(f"send failed (HTTP {exc.code})")
                    break
                except Exception as exc:
                    self.on_status(f"send failed: {short_error(exc)}, retrying")
                    self._stop.wait(1 + attempt)
                    attempt += 1
        with self._out_cv:
            self._busy = False


def download(url, limit=8 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urlopen(req, 30) as resp:
        return resp.read(limit)


# =============================================================================
# Compact note encoding (parts travel as normal messages, no attachments)
# =============================================================================

CHUNK = 3000        # chars of payload per message (relay messages max out at 4096 bytes)


def encode_notes(notes):
    out, prev = bytearray(), 0
    for t, n in sorted(notes):
        cs = max(0, int(round(t * 100)))
        d = cs - prev
        prev = cs
        while True:                      # varint delta in centiseconds
            b = d & 0x7F
            d >>= 7
            out.append(b | (0x80 if d else 0))
            if not d:
                break
        out.append(max(0, min(127, int(n))))
    return base64.b64encode(zlib.compress(bytes(out), 9)).decode("ascii")


def decode_notes(text):
    raw = zlib.decompress(base64.b64decode(text))
    notes, i, cs = [], 0, 0
    while i < len(raw):
        d, shift = 0, 0
        while True:
            b = raw[i]
            i += 1
            d |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        cs += d
        notes.append((cs / 100, raw[i]))
        i += 1
    return notes


# =============================================================================
# Session (lobby protocol)
# =============================================================================
#
#   hello  {name, inst, ver}         joiner -> all      "I'm here"
#   assign {to, inst}                host -> player     "you're on drums now"
#   roster {players, seq, rev, tl}   host   -> all      authoritative player list
#   inst   {inst}                    player -> host     "I switched instrument"
#   part   {to, seq, i, n, d, ...}   host   -> all      one player's part, in chunks
#   need   {seq, miss?}              player -> host     "resend my part / these chunks"
#   ready  {seq}                     player -> all      "I have my part"
#   start  {at, pos, seq, rev}       host   -> all      shared start time
#   pause  {pos, seq, rev}           host   -> all      everyone holds at this position
#   resume {at, pos, seq, rev}       host   -> all      everyone continues from pos at `at`
#   stop   {rev}                     host   -> all
#   full   {to}                      host   -> joiner   no seat left
#   bye    {}                        player -> all      leaving
#   end    {}                        host   -> all      party closed
#
# The "timeline" is how everyone agrees where the song is:
#   {"at": true time, "pos": song seconds reached at `at`, "paused": bool, "seq", "rev"}
# `rev` only ever grows, so a late or repeated start/pause/resume/stop is ignored,
# and every roster repeats the current timeline so a lost one heals itself.

INSTRUMENTS = ("piano", "drums", "trumpet")
MAX_PLAYERS = 10            # keeps the roster message well under the relay's size limit


def clean_instrument(value):
    value = str(value or "piano").strip().lower()[:16]
    return value or "piano"


def rel_name(name):
    """A shared file name as a safe relative path with '/' (no drive, no '..')."""
    parts = name.replace("\\", "/").split("/")
    return "/".join(p for p in parts if p not in ("", ".", "..") and ":" not in p) or "song.mid"


class Session:
    RESEND_WAITS = (8, 15)      # host: re-send parts to players who never said "ready"
    HELLO_WAITS = (4, 8, 16)    # joiner: say hello again while no host has answered
    CHUNK_WAIT = 4.0            # player: ask for missing chunks after this much silence
    ROSTER_DELAY = 0.3          # host: several roster changes in a row go out as one
    RESUME_LEAD = 2.5

    def __init__(self, code, name, host, emit, version=None, instrument="piano"):
        self.code = code
        self.name = (name or "Player").strip()[:24] or "Player"
        self.host = host
        self.emit = emit                     # emit(kind, *data) -> UI thread queue
        self.id = secrets.token_hex(3)
        self.host_id = self.id if host else None
        self.players = []                    # [{id, name, ready, part, notes, instrument, ver}]
        self.version = str(version)[:16] if version else ""
        self.instrument = clean_instrument(instrument)
        self.clock = Clock()
        self.connected = False
        self.left = False
        self.song_title = None
        self.song_seq = 0
        self.song_meta = None                # host: (title, speed, {pid: notes}, {pid: label})
        self.song_inst = {}                  # host: {pid: instrument} the parts were made for
        self.inbox = {}                      # player: (seq, i) -> chunk
        self.part_seq = None                 # player: seq of the part we hold
        self.timeline = None                 # where the shared song is (see above)
        self.rev = 0                         # newest timeline revision seen / sent
        self._lock = threading.RLock()
        self._roster_timer = None
        self._sent_at = {}                   # host: pid -> when their part was last queued
        self._chunk_at = 0.0                 # player: when the last chunk arrived
        self._watching = None                # player: seq the chunk watchdog is on
        self._said = {}                      # debounce for repeated ready/need/hello
        self.relay = Relay(TOPIC_PREFIX + code.lower(), self._on_message, self._on_status)

    # ---- lifecycle
    def start(self):
        if self.host:
            self.players = [self._player(self.id, self.name, self.instrument, self.version)]
        threading.Thread(target=self._sync_clock, daemon=True).start()
        self.relay.start()
        self.emit("party_roster")

    def leave(self):
        self.left = True
        try:
            self._send("end" if self.host else "bye")
            self.relay.drain()
        finally:
            self.relay.close()

    def _sync_clock(self, light=False):
        ok = self.clock.sync(light)
        if not self.left and (ok or not light):      # a failed quiet check changes nothing
            self.emit("party_clock", ok, self.clock.error)
        return ok

    def resync_clock(self, light=False):
        """Measure the clock again in the background (the Re-sync button, and the
        quiet check during long songs). Emits party_clock when done."""
        if self.clock.pending:
            return False
        self.clock.pending = True
        threading.Thread(target=self._sync_clock, args=(light,), daemon=True).start()
        return True

    def _on_status(self, status):
        dl.info("relay status: %s", status)
        first = status == "connected" and not self.connected
        if status == "connected":
            self.connected = True
        self.emit("party_status", status)
        if first:
            if self.host:
                self._broadcast_roster()
            else:
                self._hello()
                threading.Thread(target=self._hello_again, daemon=True).start()

    def _hello(self):
        self._send("hello", name=self.name, inst=self.instrument, ver=self.version)

    def request_state(self):
        """Player: ask the host to repeat the roster (it carries the song timeline)."""
        if not self.host and self.connected and self._once("hello", 3.0):
            self._hello()

    def _hello_again(self):
        for wait in self.HELLO_WAITS:
            time.sleep(wait)
            if self.left or self.host_id is not None:
                return
            self._hello()
        time.sleep(self.HELLO_WAITS[0])
        if not self.left and self.host_id is None:
            self.emit("party_error", "Nobody is hosting a party with that code right now. "
                                     "Check the code with your host.")

    # ---- helpers
    @staticmethod
    def _player(pid, name, instrument="piano", ver=""):
        return {"id": pid, "name": name, "ready": False, "part": "", "notes": 0,
                "instrument": instrument, "ver": ver}

    def _send(self, kind, bulk=False, **data):
        self.relay.send({"app": APP_TAG, "k": kind, "from": self.id, **data}, bulk)

    def _once(self, key, every):
        """True at most once per `every` seconds for this key."""
        now = time.monotonic()
        if now - self._said.get(key, -1e9) < every:
            return False
        self._said[key] = now
        return True

    def _broadcast_roster(self, now=False):
        self.emit("party_roster")
        with self._lock:
            if self._roster_timer is not None:
                if not now:
                    return                   # one is already on its way out
                self._roster_timer.cancel()
                self._roster_timer = None
            if now or self.ROSTER_DELAY <= 0:
                self._roster_out()
                return
            self._roster_timer = threading.Timer(self.ROSTER_DELAY, self._roster_out)
            self._roster_timer.daemon = True
            self._roster_timer.start()

    def _roster_out(self):
        with self._lock:
            self._roster_timer = None
            if self.left:
                return
            self._send("roster", players=self.players, title=self.song_title,
                       seq=self.song_seq, rev=self.rev, tl=self.timeline)

    def me(self):
        return next((p for p in self.players if p["id"] == self.id), None)

    def set_instrument(self, name):
        """Pick what this player plays. The host folds it into the roster."""
        name = clean_instrument(name)
        self.instrument = name
        mine = self.me()
        if mine is not None:
            mine["instrument"] = name
        if self.host:
            self._broadcast_roster()
        else:
            self._send("inst", inst=name)
            self.emit("party_roster")

    def assign_instrument(self, pid, name):
        """Host: change what another player plays. They switch their own picker too."""
        if not self.host:
            return
        name = clean_instrument(name)
        if pid == self.id:
            self.set_instrument(name)
            return
        who = next((p for p in self.players if p["id"] == pid), None)
        if who is None:
            return
        who["instrument"] = name
        self._send("assign", to=pid, inst=name)
        self._broadcast_roster()
        if self.song_meta and self.song_inst.get(pid, name) != name:
            self.emit("log", f"{who['name']} is now on {name}: press Send parts again "
                             "so their part matches")

    # ---- the shared song position
    def position(self, tl=None):
        """Song seconds (at the song's own speed) everyone should be at right now."""
        tl = tl or self.timeline
        if not tl:
            return None
        if tl.get("paused"):
            return tl["pos"]
        return tl["pos"] + (self.clock.now() - tl["at"])

    def _take_timeline(self, rev, tl):
        """Player: accept a newer timeline from the host. Old or repeated ones are dropped."""
        if rev is None:
            rev = self.rev + 1               # host on an older version
        if rev <= self.rev:
            return False
        self.rev = rev
        self.timeline = tl
        if tl and tl.get("seq") != self.part_seq:
            self._ask_part(tl.get("seq"), "The host started, but your part hasn't arrived. "
                                          "Asking the host to send it again.")
        self.emit("party_timeline", tl)
        return True

    def _ask_part(self, seq, why=None):
        if time.monotonic() - self._chunk_at < self.CHUNK_WAIT and self.inbox:
            return                           # it is arriving right now
        if self._once(("need", seq), 3.0):
            if why:
                self.emit("party_error", why)
            self._send("need", seq=seq)

    # ---- incoming
    def _on_message(self, msg, attachment):
        k, frm = msg.get("k"), msg.get("from")
        if frm == self.id or self.left:
            return
        if k == "files" and attachment:
            who = next((p["name"] for p in self.players if p["id"] == frm), None)
            if who is not None:
                threading.Thread(target=self._fetch_files, args=(attachment, who),
                                 daemon=True).start()
            return
        try:
            if self.host:
                with self._lock:
                    self._host_message(k, frm, msg)
            else:
                self._player_message(k, frm, msg)
        except (KeyError, TypeError, ValueError) as exc:
            self.emit("log", f"ignored a broken party message ({k}: {exc})")

    def _host_message(self, k, frm, msg):
        who = next((p for p in self.players if p["id"] == frm), None)
        if k == "hello":
            name = str(msg.get("name", "Player"))[:24] or "Player"
            inst, ver = clean_instrument(msg.get("inst")), str(msg.get("ver") or "")[:16]
            if who is None:
                if len(self.players) >= MAX_PLAYERS:
                    self._send("full", to=frm)
                    return
                self.players.append(self._player(frm, name, inst, ver))
                self.emit("log", f"{name} joined")
                if self.song_meta:
                    self.emit("log", f"{name} joined after the parts went out: "
                                     "press Send parts again to include them")
            else:
                who.update(name=name, ver=ver, instrument=inst)
            self._broadcast_roster()
        elif k == "bye":
            self.players = [p for p in self.players if p["id"] != frm]
            if who:
                self.emit("log", f"{who['name']} left")
                if who.get("part") and self.song_meta:
                    self.emit("log", f"nobody is playing {who['name']}'s part now: "
                                     "press Send parts again to deal it out")
            self._broadcast_roster()
        elif k == "inst" and who:
            inst = clean_instrument(msg.get("inst"))
            if inst != who.get("instrument"):
                who["instrument"] = inst
                if self.song_meta and self.song_inst.get(frm, inst) != inst:
                    self.emit("log", f"{who['name']} switched to {inst}: "
                                     "press Send parts again so their part matches")
                self._broadcast_roster()
        elif k == "ready" and who:
            if msg.get("seq") == self.song_seq and not who["ready"]:
                who["ready"] = True
                self._broadcast_roster()
        elif k == "need" and who and self.song_meta:
            miss = msg.get("miss") if msg.get("seq") == self.song_seq else None
            if time.monotonic() - self._sent_at.get(frm, -1e9) < 2.5:
                return                       # their part is already on its way
            self.emit("log", f"resending {who['name']}'s part")
            self._send_part(frm, miss if isinstance(miss, list) else None)

    def _player_message(self, k, frm, msg):
        if k == "full":
            if msg.get("to") == self.id and self.host_id is None:
                self.emit("party_closed", "That party is full.")
            return
        if k != "roster" and frm != self.host_id:
            return                          # only our host gives orders
        if k == "roster":
            if self.host_id is None:
                self.host_id = frm
                self.emit("log", "joined the party")
            if frm != self.host_id:
                return
            self.players = [p for p in (msg.get("players") or []) if isinstance(p, dict)]
            self.song_title = msg.get("title")
            mine = self.me()
            if mine is None:
                if self._once("hello", 3.0):
                    self._hello()                      # host missed us; say hi again
            else:
                if mine.get("instrument", "piano") != self.instrument \
                        and self._once("inst", 3.0):
                    self._send("inst", inst=self.instrument)
                seq = msg.get("seq")
                if seq and not mine.get("ready"):
                    if seq == self.part_seq:
                        if self._once(("ready", seq), 1.0):
                            self._send("ready", seq=seq)       # our "ready" got lost
                    elif mine.get("part"):
                        self._ask_part(seq)                    # our part got lost
            self.emit("party_roster")
            if "rev" in msg:
                self._take_timeline(msg.get("rev"), msg.get("tl") or None)
        elif k == "part" and msg.get("to") == self.id:
            self._on_part_chunk(msg)
        elif k in ("start", "resume"):
            self._take_timeline(msg.get("rev"), {
                "at": float(msg["at"]), "pos": float(msg.get("pos") or 0.0),
                "paused": False, "seq": msg.get("seq"), "rev": msg.get("rev")})
        elif k == "pause":
            self._take_timeline(msg.get("rev"), {
                "at": 0.0, "pos": float(msg.get("pos") or 0.0),
                "paused": True, "seq": msg.get("seq"), "rev": msg.get("rev")})
        elif k == "stop":
            self._take_timeline(msg.get("rev"), None)
        elif k == "assign" and msg.get("to") == self.id:
            inst = clean_instrument(msg.get("inst"))
            self.instrument = inst
            mine = self.me()
            if mine is not None:
                mine["instrument"] = inst
            self.emit("party_assign", inst)
        elif k == "end":
            self.emit("party_closed", "The host ended the party.")

    def _on_part_chunk(self, msg):
        seq, i, n = int(msg.get("seq") or 0), int(msg.get("i", 0)), int(msg.get("n", 1))
        if n < 1 or not 0 <= i < n:
            return
        newest = max([self.part_seq or 0] + [key[0] for key in self.inbox])
        if seq < newest:
            return                                   # a straggler from an older song
        if self.part_seq == seq:
            if self._once(("ready", seq), 1.0):
                self._send("ready", seq=seq)         # a resend: the host missed our "ready"
            return
        self.inbox = {key: v for key, v in self.inbox.items()
                      if key[0] == seq and v.get("n", 1) == n}
        self.inbox[(seq, i)] = msg
        self._chunk_at = time.monotonic()
        if not all((seq, j) in self.inbox for j in range(n)):
            self.emit("party_progress", f"Receiving your part ({len(self.inbox)}/{n})")
            if self._watching != seq:
                self._watching = seq
                threading.Thread(target=self._watch_chunks, args=(seq, n), daemon=True).start()
            return
        head = self.inbox[(seq, 0)]
        try:
            notes = decode_notes("".join(self.inbox[(seq, j)]["d"] for j in range(n)))
        except Exception as exc:
            self.emit("party_error", f"Your part arrived damaged ({exc}). Asking for it again.")
            self.inbox.clear()
            self._said.pop(("need", seq), None)
            self._send("need", seq=seq)
            return
        self.inbox.clear()
        self.part_seq = seq
        self.emit("party_song", {"title": head.get("title", "song"),
                                 "speed": float(head.get("speed", 1.0)),
                                 "notes": notes, "label": head.get("label", ""),
                                 "instrument": clean_instrument(head.get("inst")),
                                 "seq": seq})
        self._said[("ready", seq)] = time.monotonic()
        self._send("ready", seq=seq)

    def _watch_chunks(self, seq, n):
        """Player: some chunks of our part never came. Ask for just those (a few more
        times on a lossy link: the asks and the answers can both get lost)."""
        for _ in range(8):
            while True:
                quiet = time.monotonic() - self._chunk_at
                if quiet >= self.CHUNK_WAIT:
                    break
                time.sleep(max(0.05, self.CHUNK_WAIT - quiet))
            if self.left or self.part_seq == seq or not any(k[0] == seq for k in self.inbox):
                break
            miss = [j for j in range(n) if (seq, j) not in self.inbox]
            self._send("need", seq=seq, miss=miss[:200])
            self._chunk_at = time.monotonic()
        if self._watching == seq:
            self._watching = None

    # ---- MIDI file sharing (anyone in the party)
    def share_files(self, files):
        """files: [(filename, bytes)] -> one or more zip attachments (each under the
        relay's attachment cap). Returns (ok, message)."""
        def pack(batch):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for name, data in batch:
                    zf.writestr(rel_name(name), data)      # keeps subfolders: "Pop/x.mid"
            return buf.getvalue()

        zips, batch, skipped = [], [], 0
        for item in files:
            if len(pack([item])) > MAX_SHARE_BYTES:
                skipped += 1
                continue
            if batch and len(pack(batch + [item])) > MAX_SHARE_BYTES:
                zips.append((len(batch), pack(batch)))
                batch = []
            batch.append(item)
        if batch:
            zips.append((len(batch), pack(batch)))
        if not zips:
            return False, "too big for the relay (2 MB per file)"
        for n, blob in zips:
            self.relay.send_file({"app": APP_TAG, "k": "files", "from": self.id, "n": n},
                                 blob, "midi.zip")
        total = sum(len(b) for _, b in zips)
        msg = f"{len(files) - skipped} file(s), {total / 1000:.0f} KB"
        if len(zips) > 1:
            msg += f" in {len(zips)} parts"
        if skipped:
            msg += f", {skipped} too big to send"
        return True, msg

    def _fetch_files(self, url, who):
        try:
            blob = download(url, MAX_SHARE_BYTES + 1)
            files, total = [], 0
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                for info in zf.infolist()[:MAX_SHARE_COUNT]:
                    name = rel_name(info.filename)
                    if not name.lower().endswith((".mid", ".midi")):
                        continue
                    if info.file_size > MAX_MIDI_BYTES or total + info.file_size > MAX_UNZIPPED:
                        continue
                    total += info.file_size
                    files.append((name, zf.read(info)))
        except Exception as exc:
            self.emit("log", f"couldn't download shared songs from {who}: {exc}")
            return
        self.emit("party_files", who, files)

    # ---- host actions
    def send_song(self, title, speed, parts, labels, instruments=None):
        """parts: {player_id: [(t, note), ...]}; instruments: {player_id: instrument}
        (defaults to what each player picked). Sending a new song stops the old one."""
        with self._lock:
            self.song_seq += 1
            self.song_title = title
            self.song_meta = (title, speed, parts, labels)
            self.song_inst = {p["id"]: clean_instrument(
                (instruments or {}).get(p["id"]) or p.get("instrument")) for p in self.players}
            if self.timeline is not None:
                self.rev += 1
                self.timeline = None
            for p in self.players:
                notes = parts.get(p["id"], [])
                p["part"], p["notes"] = labels.get(p["id"], ""), len(notes)
                p["ready"] = p["id"] == self.id
            self._broadcast_roster(now=True)
            for p in self.players:
                if p["id"] != self.id:
                    self._send_part(p["id"])
            seq = self.song_seq
        threading.Thread(target=self._resend_missing, args=(seq,), daemon=True).start()

    def _send_part(self, pid, only=None):
        title, speed, parts, labels = self.song_meta
        label = labels.get(pid)
        if label is None and pid not in parts:
            label = "No part yet (joined after the parts were sent)"
        head = {"title": title[:80], "speed": speed, "label": (label or "")[:80],
                "inst": self.song_inst.get(pid, "piano")}
        data = encode_notes(parts.get(pid, []))
        # the first chunk also carries the header, and non-ASCII titles grow when
        # escaped, so measure it instead of assuming it fits
        base = {"app": APP_TAG, "k": "part", "from": self.id, "to": pid,
                "seq": self.song_seq, "i": 0, "n": 9999, "d": ""}
        room = MAX_BODY - len(json.dumps({**base, **head}, separators=(",", ":")))
        if room < 400:
            head["title"], head["label"] = title[:24], (label or "")[:24]
            room = MAX_BODY - len(json.dumps({**base, **head}, separators=(",", ":")))
        first = max(0, min(CHUNK, room))
        chunks = [data[:first]] + [data[i:i + CHUNK] for i in range(first, len(data), CHUNK)]
        for i, chunk in enumerate(chunks):
            if only is not None and i not in only:
                continue
            extra = head if i == 0 else {}
            self._send("part", bulk=True, to=pid, seq=self.song_seq, i=i, n=len(chunks),
                       d=chunk, **extra)
        self._sent_at[pid] = time.monotonic()

    def _resend_missing(self, seq):
        for wait in self.RESEND_WAITS:
            time.sleep(wait)
            if self.left or seq != self.song_seq:
                return
            with self._lock:
                missing = [p for p in self.players
                           if not p.get("ready") and p["id"] != self.id]
                if not missing:
                    return
                self.emit("log", "resending parts to " + ", ".join(p["name"] for p in missing))
                for p in missing:
                    self._send_part(p["id"])

    def _set_timeline(self, kind, tl):
        with self._lock:
            self.rev += 1
            if tl is not None:
                tl["rev"] = self.rev
            self.timeline = tl
            if tl is None:
                self._send(kind, rev=self.rev)
            else:
                self._send(kind, **{k: v for k, v in tl.items() if k != "paused"})
        return tl

    def start_all(self, lead_in, pos=0.0):
        """Returns the new timeline (its "at" is the shared start time). `pos` starts
        everyone part-way into the song (seconds of playback)."""
        return self._set_timeline("start", {
            "at": self.clock.now() + max(2.0, lead_in), "pos": round(max(0.0, pos), 3),
            "paused": False, "seq": self.song_seq})

    def seek_all(self, pos):
        """Host scrubbed the bar mid-song: everyone jumps to `pos` together (after a short
        lead-in), or, while paused, waits there."""
        tl = self.timeline
        if not tl:
            return None
        pos = round(max(0.0, pos), 3)
        if tl.get("paused"):
            return self._set_timeline("pause", {"at": 0.0, "pos": pos, "paused": True,
                                                "seq": tl["seq"]})
        return self._set_timeline("start", {"at": self.clock.now() + self.RESUME_LEAD,
                                            "pos": pos, "paused": False, "seq": tl["seq"]})

    def pause_all(self):
        """Freeze everyone at the host's current position. None if nothing is running."""
        tl = self.timeline
        if not tl or tl.get("paused"):
            return None
        pos = max(tl["pos"], self.position(tl))
        return self._set_timeline("pause", {"at": 0.0, "pos": round(pos, 3), "paused": True,
                                            "seq": tl["seq"]})

    def resume_all(self, lead_in=None):
        """Everyone continues from the paused position at one shared moment."""
        tl = self.timeline
        if not tl or not tl.get("paused"):
            return None
        lead = self.RESUME_LEAD if lead_in is None else lead_in
        return self._set_timeline("resume", {
            "at": self.clock.now() + max(1.0, lead), "pos": tl["pos"], "paused": False,
            "seq": tl["seq"]})

    def stop_all(self):
        self._set_timeline("stop", None)


# =============================================================================
# Splitting a song between players
# =============================================================================

SPLIT_MODES = [
    "Auto (smart)",
    "Low to high (by pitch)",
    "By track",
    "Share chords",
    "Everyone plays it all",
]
SPLIT_HINTS = {
    SPLIT_MODES[0]: "Drummers get the drums, trumpets the melody, pianists share the rest "
                    "(melody and upper vs bass and accompaniment).",
    SPLIT_MODES[1]: "Pianists each get a register, like left and right hand.",
    SPLIT_MODES[2]: "Whole tracks are dealt out so every pianist gets a similar number of notes.",
    SPLIT_MODES[3]: "Big chords are split between pianists; single notes go by pitch.",
    SPLIT_MODES[4]: "Every pianist doubles the full song. Louder, not easier.",
}


import instruments as ins   # noqa: E402  (pure logic, no Tk)


def _label(notes, fallback):
    if not notes:
        return fallback + " (empty)"
    ps = [n for _, n in notes]
    return f"{fallback}  {_nl(min(ps))}-{_nl(max(ps))}"


def _pitch_cuts(pitches, n):
    """n-1 strictly increasing cut pitches so every band gets notes and the
    bands hold about the same number of notes. None if there are fewer distinct
    pitches than bands (caller then splits by rank)."""
    s = sorted(pitches)
    distinct = sorted(set(s))
    if len(distinct) < n:
        return None
    cuts, lo_i = [], 0
    for k in range(1, n):
        want = s[min(len(s) - 1, len(s) * k // n)]
        # candidate cut values that leave room for the remaining bands
        cands = [d for d in distinct[lo_i + 1:len(distinct) - (n - 1 - k)]]
        if not cands:
            return None
        c = min(cands, key=lambda d: (abs(bisect.bisect_left(s, d) - len(s) * k / n),
                                      abs(d - want)))
        cuts.append(c)
        lo_i = distinct.index(c)
    return cuts


def _split_by_pitch(notes, n):
    """notes -> n lists, lowest register first, none empty if len(notes) >= n."""
    notes = sorted(notes)
    if n <= 1 or not notes:
        return [list(notes)] + [[] for _ in range(n - 1)]
    cuts = _pitch_cuts([p for _, p in notes], n)
    if cuts is None:                                   # too few pitches: split by rank
        order = sorted(notes, key=lambda x: (x[1], x[0]))
        out = [sorted(order[len(order) * k // n:len(order) * (k + 1) // n]) for k in range(n)]
        return out
    out = [[] for _ in range(n)]
    for t, p in notes:
        out[bisect.bisect_right(cuts, p)].append((t, p))
    return out


def _norm_tracks(tracks):
    out = []
    for i, t in enumerate(tracks):
        if isinstance(t, dict):
            out.append(t)
        else:                                          # legacy (name, notes)
            out.append({"index": i, "name": t[0], "notes": list(t[1]), "drums": False})
    return out


def _norm_players(players):
    if isinstance(players, int):
        return ["piano"] * max(1, players)
    out = []
    for p in players:
        if isinstance(p, dict):
            out.append(ins.instrument_key(p.get("instrument") or "piano"))
        else:
            out.append(ins.instrument_key(p))
    return out or ["piano"]


# ---- drums ------------------------------------------------------------------
_DRUM_SPLITS = {
    2: [("Drums: kick, snare, toms", {"kick", "snare", "tom_high", "tom_mid", "tom_floor"}),
        ("Drums: hats and cymbals", {"hihat", "crash", "ride"})],
    3: [("Drums: kick and snare", {"kick", "snare"}),
        ("Drums: hats and cymbals", {"hihat", "crash", "ride"}),
        ("Drums: toms", {"tom_high", "tom_mid", "tom_floor"})],
}


def _drum_parts(notes, k):
    """Full kit for one drummer; voices shared out for 2 or 3; extra drummers double."""
    full = sorted(notes)
    if k == 1 or not full:
        return [full] * k, ["Drums (full kit)" if full else "No drums in this song"] * k
    plan = _DRUM_SPLITS[min(3, k)]
    parts, labels = [], []
    for title, voices in plan:
        parts.append([x for x in full if ins.drum_voice(x[1]) in voices])
        labels.append(title)
    if any(not p for p in parts):                      # a voice group is silent: everyone full kit
        return [full] * k, ["Drums (full kit)"] * k
    while len(parts) < k:
        parts.append(full)
        labels.append("Drums (full kit, doubling)")
    return parts, labels


# ---- trumpet ----------------------------------------------------------------
def _trumpet_lines(pool, window):
    """Candidate monophonic lines, best first: [(line, source_track, label)]."""
    if not pool:
        return []
    lines = []
    for t in ins.rank_trumpet_tracks(pool):
        line = ins.skyline(t["notes"], t.get("ends"), window)
        if len(line) >= 4:
            lines.append((line, t, f"Trumpet: {t['name'][:24]}"))
    if not lines:                                      # nothing usable: top line of everything
        allnotes = [(x[0], x[1], (t.get("ends") or [None] * len(t["notes"]))[i])
                    for t in pool for i, x in enumerate(t["notes"])]
        line = ins.skyline(allnotes, window=window)
        if line:
            lines.append((line, None, "Trumpet: top line"))
    return lines


# ---- pianists (Auto) ----------------------------------------------------------
_HEIGHT_BIAS = {"melody/lead": 30, "brass": 24, "bass": -30}


def _unit(name, notes, role):
    notes = sorted(notes)
    mean = sum(p for _, p in notes) / len(notes) if notes else 60
    return {"name": name, "notes": notes, "role": role,
            "h": mean + _HEIGHT_BIAS.get(role, 0)}


def _partition(units, n):
    """Contiguous partition of units (sorted high->low) into n groups minimising
    the biggest group's note count."""
    k = len(units)
    pre = [0]
    for u in units:
        pre.append(pre[-1] + len(u["notes"]))
    INF = float("inf")
    best = [[INF] * (k + 1) for _ in range(n + 1)]
    cut = [[0] * (k + 1) for _ in range(n + 1)]
    best[0][0] = 0
    for g in range(1, n + 1):
        for j in range(g, k + 1):
            for i in range(g - 1, j):
                v = max(best[g - 1][i], pre[j] - pre[i])
                if v < best[g][j]:
                    best[g][j], cut[g][j] = v, i
    groups, j = [], k
    for g in range(n, 0, -1):
        i = cut[g][j]
        groups.append(units[i:j])
        j = i
    return groups[::-1]


def _auto_pianists(pool, n):
    """Pianists share the pool: top player gets melody + upper, bottom gets bass +
    accompaniment, balanced by note count. Returns (parts, labels)."""
    units = [_unit(t["name"], t["notes"], ins.classify_track(t)) for t in pool if t["notes"]]
    if not units:
        return [[] for _ in range(n)], ["Nothing for piano"] * n
    total = sum(len(u["notes"]) for u in units)
    for _ in range(4 * n + 4):
        units.sort(key=lambda u: -len(u["notes"]))
        big = units[0]
        need_more = len(units) < n
        too_big = len(big["notes"]) > 1.6 * total / n
        if not (need_more or too_big) or len(big["notes"]) < 2:
            break
        lo, hi = _split_by_pitch(big["notes"], 2)
        if not lo or not hi:
            break
        units.pop(0)
        units.append(_unit(big["name"] + " (upper)", hi,
                           "melody/lead" if big["role"] in ("piano", "melody/lead") else big["role"]))
        units.append(_unit(big["name"] + " (lower)", lo,
                           "bass" if sum(p for _, p in lo) / len(lo) < 52 else
                           ("chords/accomp" if big["role"] == "melody/lead" else big["role"])))
    units.sort(key=lambda u: -u["h"])
    groups = _partition(units, min(n, len(units)))
    parts = [sorted(x for u in g for x in u["notes"]) for g in groups]
    names = (["Melody + upper", "Bass + accomp"] if len(parts) == 2 else
             ["Melody + upper", "Middle", "Bass + accomp"] if len(parts) == 3 else
             ["Piano"] if len(parts) == 1 else
             ["Melody + upper"] + [f"Piano {i + 2}" for i in range(len(parts) - 2)] +
             ["Bass + accomp"])
    labels = [_label(p, nm) for p, nm in zip(parts, names)]
    while len(parts) < n:                               # more pianists than notes to share
        big = max(range(len(parts)), key=lambda i: len(parts[i]))
        parts.append(list(parts[big]))
        labels.append(names[big] + " (doubling)")
    return parts, labels


# ---- pianists (classic modes) -------------------------------------------------
def _classic_pianists(pool, n, mode, window):
    every = sorted(x for t in pool for x in t["notes"])
    if not every:
        return [[] for _ in range(n)], ["Nothing for piano"] * n
    if n == 1 or mode == SPLIT_MODES[4]:
        return [list(every) for _ in range(n)], [_label(every, "Full song")] * n

    if mode == SPLIT_MODES[2]:                          # By track
        units = [(t["name"], sorted(t["notes"])) for t in pool if t["notes"]]
        while len(units) < n:                           # fewer tracks than players: split the biggest
            units.sort(key=lambda u: -len(u[1]))
            name, notes = units[0]
            lo, hi = _split_by_pitch(notes, 2)
            if not lo or not hi:
                break
            units[0:1] = [(name + " (upper)", hi), (name + " (lower)", lo)]
        parts, names = [[] for _ in range(n)], [[] for _ in range(n)]
        for name, notes in sorted(units, key=lambda u: -len(u[1])):
            i = min(range(n), key=lambda j: len(parts[j]))
            parts[i].extend(notes)
            names[i].append(name)
        labels = []
        for p, nm in zip(parts, names):
            p.sort()
            title = ", ".join(nm[:2]) + (f" +{len(nm) - 2}" if len(nm) > 2 else "")
            labels.append(title if p else "(no track left)")
        return parts, labels

    band_names = (["Low", "High"] if n == 2 else
                  ["Low", "Mid", "High"] if n == 3 else [f"Band {i + 1}" for i in range(n)])
    if mode == SPLIT_MODES[3]:                          # Share chords
        cuts = _pitch_cuts([p for _, p in every], n) or []

        def band(p):
            return min(n - 1, bisect.bisect_right(cuts, p))

        parts = [[] for _ in range(n)]
        groups = []
        for t, p in every:
            if groups and t - groups[-1][0] <= window:
                groups[-1][1].append((t, p))
            else:
                groups.append((t, [(t, p)]))
        for _, chord in groups:
            chord.sort(key=lambda x: x[1])
            k = len(chord)
            if k >= n:                                  # everyone gets a slice of the chord
                for j, x in enumerate(chord):
                    parts[j * n // k].append(x)
            else:                                       # small chord: the k nearest registers
                mid = band(chord[k // 2][1])
                start = max(0, min(n - k, mid - k // 2))
                for j, x in enumerate(chord):
                    parts[start + j].append(x)
        if any(not p for p in parts):
            parts = _split_by_pitch(every, n)
        return parts, [_label(p, f"Share {i + 1} ({band_names[i]})" if n <= 3 else
                              f"Share {i + 1}") for i, p in enumerate(parts)]

    # Low to high (and the fallback for unknown modes)
    parts = _split_by_pitch(every, n)
    return parts, [_label(p, nm) for p, nm in zip(parts, band_names)]


def split_song(tracks, players, mode, window=0.03, include_drums=False):
    """Split a song between players.

    tracks  : [{"name", "notes": [(t, note)], optional "ends", "drums", "program",
                "use": bool}]  (legacy [(name, notes)] still works)
              Tracks with use=False are skipped, except that drummers fall back to
              every drum track when none is turned on.
    players : list of player dicts with "instrument" ("piano" | "drums" | "trumpet"),
              list of instrument names, or a plain player count (all piano).
    mode    : one of SPLIT_MODES; it decides how PIANISTS share their notes.
              Drummers always get the drum tracks, trumpets a one-note melody line.
    include_drums: let pianists play drum tracks too (only when nobody is on drums).
    -> ([notes per player], [label per player])
    """
    tracks = _norm_tracks(tracks)
    roles = _norm_players(players)
    n = len(roles)
    used = [t for t in tracks if t.get("use", True) and t["notes"]]
    drum_tr = [t for t in tracks if t["notes"] and ins.is_drum_track(t)]
    drum_used = [t for t in drum_tr if t in used]
    melodic = [t for t in used if t not in drum_tr]
    if not melodic:              # e.g. the host is on drums and only ticked drum tracks
        melodic = [t for t in tracks if t["notes"] and t not in drum_tr]

    drummers = [i for i, r in enumerate(roles) if r == "drums"]
    trumpets = [i for i, r in enumerate(roles) if r == "trumpet"]
    pianists = [i for i, r in enumerate(roles) if r == "piano"]
    parts, labels = [[] for _ in range(n)], [""] * n

    if drummers:
        src = drum_used or drum_tr
        dnotes = sorted(x for t in src for x in ins.drum_notes(t))
        dp, dl = _drum_parts(dnotes, len(drummers))
        for i, p, lb in zip(drummers, dp, dl):
            parts[i], labels[i] = list(p), lb

    pool = list(melodic)
    if include_drums and not drummers:
        pool += drum_used
    auto = mode not in SPLIT_MODES[1:]

    if trumpets:
        lines = _trumpet_lines(melodic, window)
        for k, i in enumerate(trumpets):
            if not lines:
                labels[i] = "Nothing for trumpet"
                continue
            line, src, lb = lines[k] if k < len(lines) else lines[0]
            parts[i] = list(line)
            labels[i] = _label(line, lb + (" (doubling)" if k >= len(lines) else ""))
        # Auto: the trumpet's melody comes out of the pianists' share
        if auto and pianists and lines:
            taken = {}
            for k in range(min(len(trumpets), len(lines))):
                line, src, _ = lines[k]
                if src is not None:
                    taken.setdefault(id(src), set()).update(line)
            new_pool = []
            for t in pool:
                gone = taken.get(id(t))
                if not gone:
                    new_pool.append(t)
                    continue
                st = ins.track_stats(t)
                if st["poly"] < 0.15:
                    continue                            # a plain melody track: all of it
                left = [x for x in t["notes"] if (x[0], x[1]) not in gone]
                if left:
                    new_pool.append(dict(t, notes=left, ends=None, _stats=None, _role=None))
            if any(x["notes"] for x in new_pool):
                pool = new_pool

    if pianists:
        if auto:
            pp, pl = _auto_pianists(pool, len(pianists))
        else:
            pp, pl = _classic_pianists(pool, len(pianists), mode, window)
        for i, p, lb in zip(pianists, pp, pl):
            parts[i], labels[i] = p, lb
    return parts, labels
