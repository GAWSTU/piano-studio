#!/usr/bin/env python3
"""
Piano Studio - MIDI keyboard + MIDI file player for Roblox pianos.

One window, everything selectable:
  * Game profile (Jujutsu Shenanigans, Gakuran, or your own layout)
  * Live keyboard - play the in-game piano from a real MIDI keyboard
  * Song          - pick a .mid, choose tracks, analyze, preview, play, export sheet
  * Party         - split a song between friends, everyone starts on the same beat
  * Mapping test  - scale / chord / chromatic / black-key checks + full key table
  * Settings      - timing, hotkeys, safety options (saved automatically)

Run:   python piano_studio.py          (or double-click "Piano Studio.bat")
Needs: pip install pygame mido         (pygame = live keyboard, mido = .mid files)
Files: piano_studio.py, ui_kit.py (look), icons.py, party.py (multiplayer),
       updater.py + version.py (auto-update) - keep them together.

Windows only for the keystroke side. Settings live in piano_studio_settings.json
next to this file.
"""

import bisect
import ctypes
import json
import math
import os
import queue
import sys
import threading
import time
import warnings

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
warnings.filterwarnings("ignore", message=".*pkg_resources.*")

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox

import debuglog as dl
import library
import instruments as ins
import party
import ui_kit as ui
import updater
from ui_kit import S, T
from version import APP_VERSION

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(APP_DIR, "piano_studio_settings.json")
DEFAULT_MIDI_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "Projects", "MIDI")

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
BLACK_PCS = {1, 3, 6, 8, 10}
DRUM_CHANNEL = 9
GM_FAMILIES = [
    "Piano", "Chromatic Perc.", "Organ", "Guitar", "Bass", "Strings",
    "Ensemble", "Brass", "Reed", "Pipe", "Synth Lead", "Synth Pad",
    "Synth FX", "Ethnic", "Percussive", "Sound FX",
]

# Both games use the standard VirtualPiano 61-key layout (C2-C7):
#   white keys  1234567890 qwertyuiop asdfghjkl zxcvbnm
#   black keys  Shift + the white key one semitone below  (C#2 = '!' = Shift+1)
VP61 = "1234567890qwertyuiopasdfghjklzxcvbnm"
BUILTIN_PROFILES = {
    "Jujutsu Shenanigans (JJS)": {"whites": VP61, "low": 36},
    "Gakuran": {"whites": VP61, "low": 36},
}

PARTY_RESYNC_S = 150        # during a party song, quietly re-check the clock this often

DEFAULTS = {
    "profile": "Jujutsu Shenanigans (JJS)",
    "custom_profiles": {},            # name -> {"whites": "...", "low": 36}
    "device": "",
    "live_transpose": 0,
    "velocity_floor": 1,
    "fold": True,
    "midi_dir": DEFAULT_MIDI_DIR,
    "file_transpose": 0,
    "speed": 1.0,
    "countdown": 5,
    "max_chord": 0,
    "include_drums": False,
    "instrument": "piano",            # piano | drums | trumpet (Song + Live keyboard)
    "drum_keys": dict(ins.DEFAULT_DRUM_KEYS),   # drum voice -> key (JJS drum kit)
    "drum_overrides": {},
    "track_as": {},                   # song name -> {"track index": "piano"|"trumpet"|"drums"}             # song name -> {"GM note": voice | "skip"} (Drum map)
    "skip_intro": True,               # solo play starts at the first note, not at 0:00
    "tap_ms": 8,
    "gap_ms": 3,
    "shift_ms": 2,
    "chord_window_ms": 30,
    "require_focus": True,
    "focus_title": "Roblox",
    "chat_guard": True,
    "toggle_key": "F8",
    "panic_key": "End",               # not Esc: Esc opens Roblox's menu
    "panic_v": 2,
    "party_name": os.environ.get("USERNAME") or os.environ.get("USER") or "Player",
    "party_split": "Auto (smart)",
    "party_split_v": 2,               # bumped when the default split mode changed
    "party_nudge_ms": 0,
    "party_accept_files": True,
    "library_sort": "name",           # library.SORTS
    "library_collapsed": "",          # folder names collapsed in the library, "\n"-joined
    "detailed_log": True,             # logs/piano_studio.log gets every keystroke + focus change
    "auto_update": True,              # check GitHub for a new release on startup
    "update_last_check": 0.0,         # unix time of the last successful check
}

HOTKEYS = {"F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79,
           "F11": 0x7A, "F12": 0x7B, "Esc": 0x1B, "Pause": 0x13,
           "Scroll Lock": 0x91, "Insert": 0x2D, "Home": 0x24, "End": 0x23,
           # mouse side buttons (XBUTTON1 = back/"Mouse 4", XBUTTON2 = forward/"Mouse 5")
           # and wheel click - GetAsyncKeyState reads these like keys
           "Mouse 4 (back)": 0x05, "Mouse 5 (forward)": 0x06, "Middle click": 0x04}
VK_SLASH, VK_RETURN = 0xBF, 0x0D

SHIFTED_SYMBOL = {"1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
                  "6": "^", "7": "&", "8": "*", "9": "(", "0": ")"}


def key_short(name):
    """Hotkey name for small labels: "Mouse 4 (back)" -> "Mouse 4"."""
    return str(name).split(" (")[0]


def note_label(n):
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 1}"


def key_label(char, shift):
    return SHIFTED_SYMBOL.get(char, char.upper()) if shift else char


# =============================================================================
# Layout: note -> (char, needs_shift)
# =============================================================================

class Layout:
    def __init__(self, whites, low):
        if low % 12 in BLACK_PCS:
            raise ValueError("lowest note must be a white key")
        self.whites = whites
        self.map = {}
        note, wi = low, 0
        while True:
            if note % 12 in BLACK_PCS:
                if wi >= len(whites):
                    break
                self.map[note] = (whites[wi - 1], True)
            else:
                if wi >= len(whites):
                    break
                self.map[note] = (whites[wi], False)
                wi += 1
            note += 1
        self.low = min(self.map)
        self.high = max(self.map)

    def fit(self, note, fold=True):
        if self.low <= note <= self.high:
            return note
        if not fold:
            return None
        while note < self.low:
            note += 12
        while note > self.high:
            note -= 12
        return note if self.low <= note <= self.high else None


# =============================================================================
# Windows keystroke injection (SendInput, hardware scancodes)
# =============================================================================

SCANCODES = {
    "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06,
    "6": 0x07, "7": 0x08, "8": 0x09, "9": 0x0A, "0": 0x0B,
    "q": 0x10, "w": 0x11, "e": 0x12, "r": 0x13, "t": 0x14,
    "y": 0x15, "u": 0x16, "i": 0x17, "o": 0x18, "p": 0x19,
    "a": 0x1E, "s": 0x1F, "d": 0x20, "f": 0x21, "g": 0x22,
    "h": 0x23, "j": 0x24, "k": 0x25, "l": 0x26,
    "z": 0x2C, "x": 0x2D, "c": 0x2E, "v": 0x2F, "b": 0x30,
    "n": 0x31, "m": 0x32,
}
SHIFT_SC = 0x2A
MODIFIER_SCS = [0x2A, 0x36, 0x1D, 0x38]
KEYEVENTF_SCANCODE, KEYEVENTF_KEYUP, INPUT_KEYBOARD = 0x0008, 0x0002, 1
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    # Must exist so the union (and sizeof(INPUT)) is the right size on x64.
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


try:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
except AttributeError:
    user32 = None

try:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                                ctypes.POINTER(ctypes.c_ulong)]
except (AttributeError, OSError):
    kernel32 = None


def send_batch(actions):
    """[(scancode, keyup)] in ONE SendInput call so chord notes land together."""
    if not actions or user32 is None:
        return
    arr = (INPUT * len(actions))()
    for i, (sc, up) in enumerate(actions):
        flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0)
        arr[i] = INPUT(type=INPUT_KEYBOARD, u=_U(ki=KEYBDINPUT(0, sc, flags, 0, 0)))
    sent = user32.SendInput(len(actions), arr, ctypes.sizeof(INPUT))
    if dl.VERBOSE:
        dl.detail("SendInput %s -> %d/%d", " ".join(f"{sc:02x}{'^' if up else 'v'}"
                                                  for sc, up in actions), sent, len(actions))
    if sent != len(actions):
        raise OSError(f"SendInput sent {sent}/{len(actions)} "
                      f"(WinError {ctypes.get_last_error()})")


def release_modifiers():
    for sc in MODIFIER_SCS:
        try:
            send_batch([(sc, True)])
        except Exception:
            pass


def foreground_title():
    if user32 is None:
        return ""
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


_exe_cache = {}


def foreground_window():
    """(title, exe file name) of the focused window, e.g. ("Roblox", "RobloxPlayerBeta.exe").
    The exe is checked too, because some Roblox launchers/versions don't put "Roblox" in
    the window title."""
    if user32 is None:
        return "", ""
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    title = buf.value
    exe = _exe_cache.get(hwnd)
    if exe is None and kernel32 is not None and hwnd:
        exe = ""
        try:
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = kernel32.OpenProcess(0x1000, 0, pid.value)   # QUERY_LIMITED_INFORMATION
            if not h:
                dl.detail("OpenProcess(pid %s) failed, WinError %s", pid.value,
                          ctypes.get_last_error())
            if h:
                try:
                    pbuf = ctypes.create_unicode_buffer(520)
                    size = ctypes.c_ulong(520)
                    if kernel32.QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(size)):
                        exe = os.path.basename(pbuf.value)
                finally:
                    kernel32.CloseHandle(h)
        except Exception:
            dl.exception("couldn't read the focused window's program")
            exe = ""
        if len(_exe_cache) > 64:
            _exe_cache.clear()
        _exe_cache[hwnd] = exe
    return title, exe or ""


def key_down(vk):
    return bool(user32 and user32.GetAsyncKeyState(vk) & 0x8000)


class KeyEngine(threading.Thread):
    """Serialises every keystroke through one queue.

    A chord is split into a plain group and a Shift group; each group is struck
    in one batch, so Shift can never leak onto a white key.
    """
    daemon = True

    def __init__(self, cfg, on_error):
        super().__init__()
        self.cfg = cfg
        self.on_error = on_error
        self.q = queue.Queue()
        self._halt = threading.Event()
        self.struck = 0

    def strike(self, keys):
        self.q.put(list(keys))
        self.struck += 1
        if dl.VERBOSE:
            dl.detail("strike %s (queue %d)", "".join(key_label(c, sh) for c, sh in keys),
                      self.q.qsize())

    def flush(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    def run(self):
        try:
            while not self._halt.is_set():
                try:
                    chord = self.q.get(timeout=0.2)
                except queue.Empty:
                    continue
                self._strike(chord)
        finally:
            release_modifiers()

    def _strike(self, chord):
        tap = self.cfg["tap_ms"] / 1000
        gap = self.cfg["gap_ms"] / 1000
        settle = self.cfg["shift_ms"] / 1000
        plain = [SCANCODES[c] for c, s in chord if not s and c in SCANCODES]
        sharp = [SCANCODES[c] for c, s in chord if s and c in SCANCODES]
        try:
            for group, shift in ((plain, False), (sharp, True)):
                if not group:
                    continue
                if shift:
                    send_batch([(SHIFT_SC, False)])
                    time.sleep(settle)
                send_batch([(sc, False) for sc in group])
                time.sleep(tap)
                send_batch([(sc, True) for sc in group])
                if shift:
                    time.sleep(settle)
                    send_batch([(SHIFT_SC, True)])
                if gap:
                    time.sleep(gap)
        except Exception as exc:
            dl.exception("keystroke failed")
            release_modifiers()
            self.on_error(f"keystroke failed: {exc}")

    def stop(self):
        self._halt.set()


# =============================================================================
# MIDI file reading
# =============================================================================

def read_tracks(path):
    import mido
    mid = mido.MidiFile(path, clip=True)   # tolerate out-of-spec bytes (>127)

    changes = []
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                changes.append((tick, msg.tempo))
    changes.sort(key=lambda x: x[0])
    tmap = [(0, 500000)]
    for tick, tempo in changes:
        if tick == 0:
            tmap[0] = (0, tempo)
        elif tick > tmap[-1][0]:
            tmap.append((tick, tempo))
    tpb = mid.ticks_per_beat
    cum = [0.0]
    for i in range(1, len(tmap)):
        cum.append(cum[-1] + (tmap[i][0] - tmap[i - 1][0]) * tmap[i - 1][1] / 1e6 / tpb)
    bounds = [t for t, _ in tmap]

    def secs(tick):
        i = max(0, bisect.bisect_right(bounds, tick) - 1)
        return cum[i] + (tick - tmap[i][0]) * tmap[i][1] / 1e6 / tpb

    tracks = []
    for index, track in enumerate(mid.tracks):
        tick, name, progs = 0, "", {}
        rows, chans_of, open_ = [], [], {}     # rows: [t, note, end]
        for msg in track:
            tick += msg.time
            if msg.type == "track_name" and not name:
                name = msg.name.replace("\x00", "").strip()
                try:                        # UTF-8 names that mido read as Latin-1 ("B\u266d")
                    name = name.encode("latin-1").decode("utf-8")
                except (UnicodeError, ValueError):
                    pass
            elif msg.type == "program_change":
                progs.setdefault(msg.channel, msg.program)
            elif msg.type == "note_on" and msg.velocity > 0:
                t = secs(tick)
                open_.setdefault((msg.channel, msg.note), []).append(len(rows))
                rows.append([t, msg.note, None])
                chans_of.append(msg.channel)
            elif msg.type in ("note_off", "note_on"):
                stack = open_.get((msg.channel, msg.note))
                if stack:
                    rows[stack.pop(0)][2] = secs(tick)
        if not rows:
            continue
        for r in rows:                      # unterminated notes: short default length
            if r[2] is None or r[2] < r[0]:
                r[2] = r[0] + 0.25
        # a track that mixes the drum channel with pitched channels (type-0 files)
        # becomes two tracks so drum hits never land on the piano by accident
        groups = [(index, [i for i, c in enumerate(chans_of) if c != DRUM_CHANNEL]),
                  (index + 10000, [i for i, c in enumerate(chans_of) if c == DRUM_CHANNEL])]
        if not groups[0][1] or not groups[1][1]:
            groups = [(index, list(range(len(rows))))]
        for gi, (tidx, idxs) in enumerate(groups):
            sub = [rows[i] for i in idxs]
            notes = [(r[0], r[1]) for r in sub]
            pitches = [n for _, n in notes]
            chans = {chans_of[i] for i in idxs}
            drums = chans == {DRUM_CHANNEL}
            prog = next((progs[c] for c in sorted(chans) if c in progs), None)
            chan = max(chans, key=lambda c: sum(1 for i in idxs if chans_of[i] == c))
            tname = name or f"track {index}"
            if len(groups) > 1 and drums:
                tname += " (drums)"
            tracks.append({
                "index": tidx, "name": tname, "notes": notes,
                "low": min(pitches), "high": max(pitches), "drums": drums,
                "instrument": "Drum kit" if drums else
                              (GM_FAMILIES[prog // 8] if prog is not None else "?"),
                "ends": [r[2] for r in sub],          # note-off time per note
                "program": None if drums else prog,   # raw GM program 0-127 or None
                "channel": chan, "channels": sorted(chans),
            })
    return tracks


def thin_chord(pitches, limit):
    if limit <= 0 or len(pitches) <= limit:
        return pitches
    o = sorted(pitches)
    return [o[-1]] if limit == 1 else [o[0]] + o[-(limit - 1):]


def build_events(notes, layout, fold=True, max_chord=0, window=0.03):
    """[(t, note)] -> [(t, [(note, char, shift)])] plus stats."""
    groups = []
    for when, n in sorted(notes):
        if groups and when - groups[-1][0] <= window:
            groups[-1][1].append(n)
        else:
            groups.append((when, [n]))
    events, folded, dropped, thinned = [], 0, 0, 0
    for when, pitches in groups:
        if max_chord:
            before = len(pitches)
            pitches = thin_chord(pitches, max_chord)
            thinned += before - len(pitches)
        keys, seen = [], set()
        for n in pitches:
            f = layout.fit(n, fold)
            if f is None:
                dropped += 1
                continue
            if f != n:
                folded += 1
            if f in seen:
                continue
            seen.add(f)
            c, s = layout.map[f]
            keys.append((f, c, s))
        if keys:
            events.append((when, keys))
    return events, {"folded": folded, "dropped": dropped, "thinned": thinned}


def best_transpose(pitches, layout):
    best = None
    for shift in range(-36, 37):
        out = sum(1 for p in pitches if not layout.low <= p + shift <= layout.high)
        cand = (out, 0 if shift % 12 == 0 else 1, abs(shift), shift)
        best = cand if best is None or cand < best else best
    return best[3], best[0]


def sheet_text(events):
    tokens, prev = [], None
    for when, keys in events:
        if prev is not None:
            gap = when - prev
            if gap > 1.0:
                tokens.append("\n\n")
            elif gap > 0.45:
                tokens.append("|")
        chars = "".join(key_label(c, s) for _, c, s in keys)
        tokens.append(f"[{chars}]" if len(keys) > 1 else chars)
        prev = when
    out = " ".join(tokens).replace(" \n\n ", "\n\n").replace(" | ", "  ")
    return out.strip() + "\n"


# =============================================================================
# On-screen piano
# =============================================================================

class PianoView(tk.Canvas):
    def __init__(self, master, **kw):
        super().__init__(master, height=S(100), bg=ui.bg_of(master), highlightthickness=0, bd=0, **kw)
        self.layout = None
        self.lit = {}                     # note -> (token, color)
        self.mono = tkfont.Font(font=ui.F["mono_s"])
        self.tiny = tkfont.Font(font=ui.F["tiny"])
        self.bind("<Configure>", lambda e: self.redraw())

    def set_layout(self, layout):
        self.layout = layout
        self.redraw()

    def redraw(self):
        self.delete("all")
        if not self.layout:
            return
        notes = sorted(self.layout.map)
        whites = [n for n in notes if n % 12 not in BLACK_PCS]
        w = max(self.winfo_width(), 400)
        h = max(self.winfo_height(), 80)
        gap = max(1, S(2))
        kw = (w + gap) / len(whites)
        r = S(4)
        pos = {}
        show_letters = kw >= self.mono.measure("W") + S(4)
        for i, n in enumerate(whites):
            x = i * kw
            pos[n] = x
            x2 = x + kw - gap
            ui.round_rect(self, x, -r * 2, x2, h, r, fill=T["key_white"], outline="",
                          tags=(f"k{n}", "white"))
            c, s = self.layout.map[n]
            if show_letters:
                self.create_text((x + x2) / 2, h - S(11), text=c.upper(), fill=T["key_label"],
                                 font=self.mono)
            if n % 12 == 0:
                self.create_text((x + x2) / 2, h - S(26), text=note_label(n),
                                 fill="#a2a5ad", font=self.tiny)
        bw, bh = kw * 0.58, h * 0.6
        for n in notes:
            if n % 12 in BLACK_PCS:
                x = pos[n - 1] + kw - gap / 2 - bw / 2
                ui.round_rect(self, x, -r * 2, x + bw, bh, S(3), fill=T["key_black"],
                              outline="", tags=(f"k{n}", "black"))
                ui.round_rect(self, x + S(2), bh - S(9), x + bw - S(2), bh - S(2), S(2),
                              fill=T["key_black_top"], outline="", tags=(f"b{n}",))
        # hairline "felt" along the top edge
        self.create_rectangle(0, 0, w, S(2), fill=T["hair2"], outline="")
        for n, (_tok, color) in list(self.lit.items()):
            self._paint(n, True, color)

    def _paint(self, note, on, color=None):
        black = note % 12 in BLACK_PCS
        if on:
            base = color or T["focus"]
            fill = base if black else _tint(base, 0.45)
            top = _tint(base, 0.25) if black else None
        else:
            fill = T["key_black"] if black else T["key_white"]
            top = T["key_black_top"] if black else None
        self.itemconfigure(f"k{note}", fill=fill)
        if top:
            self.itemconfigure(f"b{note}", fill=top)

    def flash(self, note, ms=140, color=None):
        token = time.perf_counter()
        self.lit[note] = (token, color)
        self._paint(note, True, color)
        self.after(ms, lambda: self._unflash(note, token))

    def hold(self, note, on):
        if on:
            self.lit[note] = (None, None)
        else:
            self.lit.pop(note, None)
        self._paint(note, on)

    def _unflash(self, note, token):
        if self.lit.get(note, (None,))[0] == token:
            self.lit.pop(note, None)
            self._paint(note, False)


def _dot_image(master, color, size):
    """A small anti-aliased-ish filled circle as a PhotoImage (seat markers)."""
    img = tk.PhotoImage(master=master, width=size + S(22), height=size)
    r = size / 2
    for y in range(size):
        xs = [x for x in range(size) if (x + 0.5 - r) ** 2 + (y + 0.5 - r) ** 2 <= r * r]
        if xs:
            img.put(color, to=(S(14) + xs[0], y, S(14) + xs[-1] + 1, y + 1))
    return img


def _tint(hex_color, amount):
    """Mix a colour toward white by `amount` (0..1)."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    mix = lambda c: int(c + (255 - c) * amount)
    return f"#{mix(r):02x}{mix(g):02x}{mix(b):02x}"


# =============================================================================
# The app
# =============================================================================

PAGES = [
    ("live", "Live keyboard", "Play"),
    ("song", "Song", "Play"),
    ("party", "Party", "Play"),
    ("test", "Mapping test", "Setup"),
    ("settings", "Settings", "Setup"),
]


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        ui.init(self)
        self.title("Piano Studio")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(S(1120), int(sw * 0.92)), min(S(800), int(sh * 0.86))
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 3)}")
        self.minsize(min(S(940), w), min(S(620), h))
        self.configure(bg=T["bg"])

        self.settings = dict(DEFAULTS)
        self._load_settings()
        dl.setup(APP_DIR, self.settings.get("detailed_log", True))
        dl.info("Piano Studio %s starting", APP_VERSION)
        self._migrate_instrument_settings()
        self.cfg = dict(self.settings)       # thread-safe snapshot of current values
        self.ui_q = queue.Queue()

        self.paused = False
        self.chat_paused = False
        self.live_thread = None
        self.live_stop = threading.Event()
        self.play_thread = None
        self.play_stop = threading.Event()
        self.play_mode = None                # "song" | "test" | "party"
        self.count_txt = None
        self.tracks = []
        self.track_use = {}
        self.current_file = None
        self.midi = None
        self.devices = []
        self.party = None
        self.party_part = None
        self.party_net = "offline"
        self.party_notice = None
        self.party_tl = None                 # shared song timeline (party.Session.timeline)
        self.party_run = None                # part seq the running party loop is playing
        self.party_resyncing = False
        self.party_clock_txt = ""

        self._vars()
        self.updater = updater.Controller(self)
        self._build()
        self._apply_profile()
        ui.style_titlebar(self)

        self.engine = KeyEngine(self.cfg, lambda m: self.ui_q.put(("log", m)))
        self.engine.start()
        release_modifiers()
        threading.Thread(target=self._hotkey_loop, daemon=True).start()

        self._init_midi()
        self.lib_cache = library.SongCache(
            on_meta=lambda path, meta: self.ui_q.put(("lib_meta", path, meta)),
            on_idle=lambda: self.ui_q.put(("lib_idle",)))
        self._refresh_files()
        self.lib_watch = library.Watcher(lambda: self.cfg["midi_dir"],
                                         lambda: self.ui_q.put(("lib_changed",))).start()
        self.after(15, self._pump)
        self.after(250, self._status_tick)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.updater.start()

        if user32 is None:
            self.log("Not on Windows: keystrokes are disabled, preview still works.")
        dl.environment({
            "keystrokes": "SendInput" if user32 else "disabled (not Windows)",
            "settings": {k: v for k, v in self.cfg.items()
                         if k not in ("custom_profiles", "library_collapsed")},
        })
        self.report_callback_exception = self._tk_error

    def _tk_error(self, exc, val, tb):
        import traceback
        dl.info("UI error:\n%s", "".join(traceback.format_exception(exc, val, tb)))
        self.log(f"something went wrong: {val} (details in the log file)")

    # ---------------------------------------------------------------- settings
    def _load_settings(self):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.settings.update({k: v for k, v in saved.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass

    def _save_settings(self):
        try:
            with open(SETTINGS_PATH, "w", encoding="utf-8") as fh:
                json.dump(self.cfg, fh, indent=2)
        except OSError as exc:
            self.log(f"couldn't save settings: {exc}")

    def profiles(self):
        p = dict(BUILTIN_PROFILES)
        p.update(self.cfg.get("custom_profiles") or {})
        return p

    def _vars(self):
        self.v = {}
        for key, default in DEFAULTS.items():
            if key in ("custom_profiles", "drum_keys", "drum_overrides", "track_as"):
                continue
            val = self.settings[key]
            if isinstance(default, bool):
                var = tk.BooleanVar(value=val)
            elif isinstance(default, int):
                var = tk.IntVar(value=val)
            elif isinstance(default, float):
                var = tk.DoubleVar(value=val)
            else:
                var = tk.StringVar(value=val)
            var.trace_add("write", lambda *_a, k=key: self._sync(k))
            self.v[key] = var

    def _sync(self, key):
        try:
            self.cfg[key] = self.v[key].get()
        except (tk.TclError, ValueError):
            return                           # half-typed number; keep old value
        if key == "profile":
            self._apply_profile()
        elif key == "midi_dir":
            self._refresh_files()
        elif key in ("toggle_key", "panic_key") and hasattr(self, "cap_pause"):
            self.cap_pause.set(key_short(self.cfg["toggle_key"]))
            self.cap_panic.set(key_short(self.cfg["panic_key"]))
        elif key == "party_split" and hasattr(self, "split_hint"):
            self.split_hint.config(text=party.SPLIT_HINTS.get(self.cfg["party_split"], ""))
        elif key == "instrument":
            self._instrument_changed()
        elif key == "detailed_log":
            dl.set_verbose(self.cfg["detailed_log"])
        self._save_settings()

    def _apply_profile(self):
        prof = self.profiles().get(self.cfg["profile"])
        if prof is None:
            self.cfg["profile"] = DEFAULTS["profile"]
            prof = BUILTIN_PROFILES[DEFAULTS["profile"]]
        try:
            self.layout = Layout(prof["whites"], int(prof.get("low", 36)))
        except Exception as exc:
            messagebox.showerror("Bad profile", str(exc))
            self.layout = Layout(VP61, 36)
        if hasattr(self, "piano"):
            self.piano.set_layout(self.layout)
            self._fill_table()
            self.range_lbl.config(
                text=f"{len(self.layout.map)} keys  "
                     f"{note_label(self.layout.low)}-{note_label(self.layout.high)}")

    # ------------------------------------------------------------------ shell
    def _build(self):
        # everything floats on one canvas that paints the blurred colour field
        self.bgc = tk.Canvas(self, bg=T["bg"], highlightthickness=0, bd=0)
        self.bgc.pack(fill="both", expand=True)
        self.panes, self.pane_win = {}, {}
        for key in ("top", "side", "piano", "page", "act"):
            f = tk.Frame(self.bgc, bg=T["surf"], bd=0, highlightthickness=0)
            self.panes[key] = f
            self.pane_win[key] = self.bgc.create_window(0, 0, window=f, anchor="nw")
        self._bd_size, self._bd_img, self._bd_job = None, None, None
        self.bgc.bind("<Configure>", lambda e: self._layout())

        # top bar
        bar = ui.frame(self.panes["top"])
        bar.pack(fill="x", expand=True, padx=(S(12), S(8)))
        logo = tk.Canvas(bar, width=S(26), height=S(26), bg=T["surf"], highlightthickness=0)
        ui.round_rect(logo, 0, 0, S(26), S(26), S(9), fill=T["focus"], outline="")
        logo.create_line(S(9), S(1), S(17), S(1), fill="#a9c3ff")
        for i in range(3):
            x = S(7) + i * S(4.5)
            logo.create_rectangle(x, S(8), x + S(3), S(19), fill="#ffffff", outline="")
        logo.pack(side="left")
        ui.label(bar, "Piano Studio", "brand").pack(side="left", padx=(S(10), S(22)))
        ui.label(bar, "Game", "small", "muted").pack(side="left", padx=(0, S(8)))
        self.profile_cb = ttk.Combobox(bar, textvariable=self.v["profile"], width=26,
                                       state="readonly", values=list(self.profiles()))
        self.profile_cb.pack(side="left")
        self.range_lbl = ui.label(bar, "", "mono_s", "faint")
        self.range_lbl.pack(side="left", padx=(S(12), 0))

        self.panic_btn = ui.Button(bar, "Panic", self.panic, "danger", small=True)
        self.panic_btn.pack(side="right")
        self.pause_btn = ui.Button(bar, "Pause", self.toggle_pause, "secondary", small=True,
                                   fit=("Resume",))
        self.pause_btn.pack(side="right", padx=(0, S(8)))
        st = ui.frame(bar)
        st.pack(side="right", padx=(0, S(16)))
        self.status_dot = ui.Dot(st, "faint")
        self.status_dot.pack(side="left", padx=(0, S(7)))
        self.status_lbl = ui.label(st, "Idle", "small", "muted")
        self.status_lbl.pack(side="left")

        # sidebar
        side = self.panes["side"]
        self.nav = {}
        nav = ui.frame(side)
        nav.pack(fill="x", padx=S(8), pady=(S(10), 0))
        section = None
        for i, (key, text, sec) in enumerate(PAGES):
            if sec != section:
                section = sec
                ui.label(nav, sec, "small", "faint").pack(
                    fill="x", padx=S(16), pady=(S(4) if i == 0 else S(16), S(6)))
            pill = ui.NavPill(nav, text, lambda k=key: self.show(k), icon=key)
            pill.pack(fill="x", pady=S(1))
            self.nav[key] = pill

        hints = ui.frame(side)
        hints.pack(side="bottom", fill="x", padx=S(18), pady=S(14))
        for cap_attr, key, what in (("cap_pause", "toggle_key", "Pause"),
                                    ("cap_panic", "panic_key", "Panic")):
            row = ui.frame(hints)
            row.pack(fill="x", pady=S(3))
            cap = ui.Keycap(row, key_short(self.cfg[key]))
            cap.pack(side="left")
            setattr(self, cap_attr, cap)
            ui.label(row, what, "small", "muted").pack(side="left", padx=(S(8), 0))
        ui.label(hints, "Hotkeys work while Roblox is focused", "tiny", "faint",
                 wraplength=S(150)).pack(fill="x", pady=(S(6), 0))

        # piano
        self.piano = PianoView(self.panes["piano"])
        self.piano.pack(fill="both", expand=True, padx=S(10), pady=S(8))

        self._build_activity(self.panes["act"])

        self.page_host = self.panes["page"]
        self.pages = {}
        for key, builder in (("live", self._build_live), ("song", self._build_song),
                             ("party", self._build_party), ("test", self._build_test),
                             ("settings", self._build_settings)):
            page = ui.frame(self.page_host)
            builder(page)
            self.pages[key] = page
        for i, (key, *_r) in enumerate(PAGES):
            self.bind_all(f"<Control-Key-{i + 1}>", lambda e, k=key: self.show(k))
        self.show("song" if self.cfg.get("midi_dir") else "live")

    def _layout(self):
        cv = self.bgc
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 100 or h < 100:
            return
        M, G, R, I = S(16), S(14), S(20), S(7)
        top_h, side_w, piano_h = S(56), S(206), S(116)
        act_h = S(46) + (S(132) if self.log_open else 0)
        x0, y0 = M + side_w + G, M + top_h + G
        rects = {
            "top": (M, M, w - M, M + top_h),
            "side": (M, y0, M + side_w, h - M),
            "piano": (x0, y0, w - M, y0 + piano_h),
            "page": (x0, y0 + piano_h + G, w - M, h - M - act_h - G),
            "act": (x0, h - M - act_h, w - M, h - M),
        }
        cv.delete("pane")
        for key, (x1, y1, x2, y2) in rects.items():
            ui.glass_pane(cv, x1, y1, x2, y2, R, "pane")
            cv.coords(self.pane_win[key], x1 + I, y1 + I)
            cv.itemconfigure(self.pane_win[key], width=max(1, x2 - x1 - 2 * I),
                             height=max(1, y2 - y1 - 2 * I))
        cv.tag_lower("pane")
        cv.tag_lower("backdrop")
        if (w, h) != self._bd_size:
            if self._bd_job:
                self.after_cancel(self._bd_job)
            self._bd_job = self.after(120, self._backdrop)

    def _backdrop(self):
        self._bd_job = None
        w, h = self.bgc.winfo_width(), self.bgc.winfo_height()
        img, top = ui.make_backdrop(w, h)
        self._bd_size = (w, h)
        if img is None:
            return
        self._bd_img = img
        self.bgc.delete("backdrop")
        self.bgc.create_image(0, 0, image=img, anchor="nw", tags="backdrop")
        self.bgc.tag_lower("backdrop")
        ui.style_titlebar(self, top)

    def show(self, key):
        self.page = key
        for k, p in self.pages.items():
            if k != key:
                p.pack_forget()
        self.pages[key].pack(fill="both", expand=True, padx=S(16), pady=S(12))
        for k, pill in self.nav.items():
            pill.active = k == key
            pill.draw()

    def _build_activity(self, pane):
        strip = ui.frame(pane)
        strip.pack(fill="x", padx=(S(14), S(4)), pady=S(1))
        ui.label(strip, "Activity", "small", "faint").pack(side="left")
        self.last_log = ui.label(strip, "", "mono_s", "muted")
        self.last_log.pack(side="left", padx=(S(12), 0), fill="x", expand=True)
        self.log_toggle = ui.Button(strip, "Show log", self._toggle_log, "ghost", small=True,
                                    fit=("Hide log",))
        self.log_toggle.pack(side="right")
        ui.Button(strip, "Log file", self._open_logs, "ghost", small=True).pack(side="right")
        self.log_wrap = ui.Card(pane, grow=True)
        self.log_box = ui.text_box(self.log_wrap.inner, height=5, font="mono_s", fg="muted")
        self.log_box.pack(fill="both", expand=True)
        self.log_box.configure(state="disabled")
        self.log_open = False

    def _kq(self):
        q = getattr(self.engine, "q", None)
        return q.qsize() if q is not None else -1

    def _open_logs(self):
        folder = os.path.dirname(dl.PATH) if dl.PATH else os.path.join(APP_DIR, "logs")
        dl.info("opening log folder")
        try:
            if os.name == "nt":
                os.startfile(folder)
            else:
                import subprocess
                subprocess.Popen(["xdg-open", folder])
        except OSError as exc:
            self.log(f"couldn't open {folder}: {exc}")

    def _toggle_log(self):
        self.log_open = not self.log_open
        if self.log_open:
            self.log_wrap.pack(fill="both", expand=True, padx=S(4), pady=(S(4), S(4)))
        else:
            self.log_wrap.pack_forget()
        self.log_toggle.set_text("Hide log" if self.log_open else "Show log")
        self._layout()

    # ------------------------------------------------------------- small builders
    def _spin(self, parent, var, lo, hi, inc=1, width=6):
        return ttk.Spinbox(parent, textvariable=self.v[var], from_=lo, to=hi,
                           increment=inc, width=width, font=ui.F["mono"])

    def _hot_combo(self, parent, var):
        return ttk.Combobox(parent, textvariable=self.v[var], values=list(HOTKEYS),
                            width=16, state="readonly")

    # ---------------------------------------------------------------- live page
    def _build_live(self, page):
        right = ui.page_header(page, "Live keyboard",
                               "Play the in-game piano from a real MIDI keyboard. Start "
                               "listening, click into Roblox and sit at the piano.")
        self.live_btn = ui.Button(right, "Start listening", self.toggle_live, "primary",
                                  fit=("Stop listening",))
        self.live_btn.pack()

        g = ui.Group(page).pack(fill="x")
        self._instrument_row(g, "Drums: pads send GM drum notes (kick C1/C2, snare D2...)")
        r = g.row("MIDI device", "Your keyboard, or a virtual MIDI port")
        ui.Button(r, "Refresh", self._refresh_devices, "ghost", small=True,
                  icon="refresh").pack(side="right")
        self.dev_cb = ttk.Combobox(r, textvariable=self.v["device"], width=34, state="readonly")
        self.dev_cb.pack(side="right", padx=(0, S(8)))

        r = g.row("Transpose", "Semitones. 12 is one octave")
        ui.Button(r, "Reset", lambda: self.v["live_transpose"].set(0), "ghost",
                  small=True).pack(side="right")
        ui.Button(r, "+1 oct", lambda: self._bump("live_transpose", 12), "secondary",
                  small=True).pack(side="right", padx=(S(6), S(4)))
        ui.Button(r, "-1 oct", lambda: self._bump("live_transpose", -12), "secondary",
                  small=True).pack(side="right", padx=(S(6), 0))
        self._spin(r, "live_transpose", -48, 48).pack(side="right")

        r = g.row("Velocity floor", "Ignore notes softer than this, kills ghost notes")
        self._spin(r, "velocity_floor", 1, 127).pack(side="right")
        r = g.row("Fold out-of-range notes",
                  "Shift them by octaves into the piano instead of dropping them")
        ui.Switch(r, self.v["fold"]).pack(side="right")

        ui.label(page, "The game only receives key presses: no sustain pedal and no "
                       "velocity.", "small", "faint").pack(anchor="w", pady=(S(12), 0))

    # ---------------------------------------------------------------- song page
    def _build_song(self, page):
        page.columnconfigure(1, weight=1)
        page.rowconfigure(0, weight=1)

        # library
        lib = ui.frame(page, width=S(272))
        lib.grid(row=0, column=0, sticky="nsw", padx=(0, S(20)))
        lib.grid_propagate(False)
        lib.pack_propagate(False)
        head = ui.frame(lib)
        head.pack(fill="x")
        ui.label(head, "Library", "h2").pack(side="left")
        ui.Button(head, "Change folder", self._pick_dir, "ghost", small=True,
                  icon="folder").pack(side="right")
        self.dir_lbl = ui.label(lib, "", "small", "faint")
        self.dir_lbl.pack(fill="x", pady=(S(2), S(10)))
        self.search = tk.StringVar()
        se = ttk.Entry(lib, textvariable=self.search)
        se.pack(fill="x")
        self.search_get = ui.placeholder(se, self.search, "Search songs")
        self.search.trace_add("write", lambda *_: self._fill_library())
        self.lib_sort = ui.Segmented(lib, library.SORT_LABELS, self._set_lib_sort)
        if self.cfg.get("library_sort") in library.SORTS:
            self.lib_sort.index = library.SORTS.index(self.cfg["library_sort"])
            self.lib_sort._draw()
        self.lib_sort.pack(anchor="w", pady=(S(8), 0))
        lw = ui.Card(lib, grow=True)
        lw.pack(fill="both", expand=True, pady=(S(10), S(10)))
        inner = lw.inner
        ttk.Style(self).configure("Lib.Treeview", indent=S(14))
        self.file_tv = ttk.Treeview(inner, columns=("tags", "len"), show="tree",
                                    selectmode="browse", style="Lib.Treeview")
        self.file_tv.column("#0", anchor="w", stretch=True, minwidth=S(80))
        self.file_tv.column("tags", anchor="e", stretch=False, width=S(70))
        self.file_tv.column("len", anchor="e", stretch=False, width=S(44))
        self.file_tv.tag_configure("folder", foreground=T["fg"], font=ui.F["btn"])
        sb = ttk.Scrollbar(inner, orient="vertical", command=self.file_tv.yview)
        self.file_tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.file_tv.pack(side="left", fill="both", expand=True)
        self.file_tv.bind("<Configure>", lambda e: self.file_tv.column(
            "#0", width=max(S(80), e.width - S(70) - S(44) - S(4))))
        self.file_tv.bind("<<TreeviewSelect>>", lambda e: self._load_selected())
        self.file_tv.bind("<<TreeviewOpen>>", lambda e: self._lib_folder_open(True))
        self.file_tv.bind("<<TreeviewClose>>", lambda e: self._lib_folder_open(False))
        self._files, self._lib_entries, self._lib_quiet = {}, [], False
        self.lib_empty = ui.label(inner, "No .mid files here.\nChange folder or open a file.",
                                  "small", "faint", bg=T["card"])
        ui.Button(lib, "Open other file…", self._open_file, "secondary",
                  icon="file").pack(fill="x")

        # detail
        det = ui.frame(page)
        det.grid(row=0, column=1, sticky="nsew")
        hdr = ui.frame(det)
        hdr.pack(fill="x")
        acts = ui.frame(det)
        acts.pack(fill="x", pady=(S(12), 0))
        self.play_btn = ui.Button(acts, "Play into game", lambda: self._play_file(True),
                                  "primary", icon="play")
        self.play_btn.pack(side="left")
        ui.Button(acts, "Preview", lambda: self._play_file(False), "secondary",
                  icon="preview").pack(side="left", padx=S(8))
        ui.Button(acts, "Stop", self.stop_playback, "secondary", icon="stop").pack(side="left")
        tl = ui.frame(hdr)
        tl.pack(side="left", fill="x", expand=True)
        self.song_title = ui.label(tl, "No song loaded", "title")
        self.song_title.pack(anchor="w", fill="x")
        self.song_meta = ui.label(tl, "Pick a song from the library", "body", "muted")
        self.song_meta.pack(anchor="w", pady=(S(3), 0))

        pr = ui.frame(det)
        pr.pack(fill="x", pady=(S(12), S(12)))
        self.time_lbl = ui.label(pr, "0:00 / 0:00", "mono_s", "muted")
        self.time_lbl.pack(side="right", padx=(S(12), 0))
        self.progress = ui.Progress(pr, on_seek=self._song_seek)
        self.progress.pack(side="left", fill="x", expand=True)

        th = ui.frame(det)
        th.pack(fill="x", pady=(0, S(6)))
        ui.label(th, "Tracks", "h2").pack(side="left")
        ui.label(th, "Double-click to turn on/off. Click Plays as to change what a track is", "small", "faint").pack(
            side="left", padx=(S(10), 0))
        tw = ui.Card(det, grow=True)
        tw.pack(fill="both", expand=True)
        cols = ("use", "name", "notes", "range", "instrument", "as")
        self.track_tv = ttk.Treeview(tw.inner, columns=cols, show="headings", height=2,
                                     selectmode="extended")
        for c, w, anchor, title in zip(cols, (40, 180, 54, 76, 84, 104),
                                       ("w", "w", "e", "w", "w", "w"),
                                       ("Use", "Name", "Notes", "Range", "Sound", "Plays as ▾")):
            self.track_tv.heading(c, text=title, anchor=anchor)
            self.track_tv.column(c, width=S(w), anchor=anchor, stretch=c == "name")
        self.track_tv.tag_configure("off", foreground=T["faint"])
        self.track_tv.tag_configure("on", foreground=T["fg2"])
        tsb = ttk.Scrollbar(tw.inner, orient="vertical", command=self.track_tv.yview)
        self.track_tv.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        self.track_tv.pack(fill="both", expand=True)
        self.track_tv.bind("<Configure>", lambda e: self.track_tv.column(
            "name", width=max(S(90), e.width - S(40 + 54 + 76 + 84 + 104) - S(4))))
        self.track_tv.bind("<Double-1>", self._toggle_track)
        self.track_tv.bind("<Button-1>", self._track_click, add="+")
        self.track_tv.bind("<Button-3>", self._track_menu)
        self.track_tv.bind("<space>", self._toggle_track)

        segr = ui.frame(det)
        segr.pack(fill="x", pady=(S(14), S(8)))
        self.song_seg = ui.Segmented(segr, ["Arrangement", "Analysis"], self._song_tab)
        self.song_seg.pack(side="left")
        ui.Button(segr, "Export sheet…", self._export_sheet, "ghost", small=True,
                  icon="export").pack(side="right")
        ui.Button(segr, "Drum map…", self._drum_map_dialog, "ghost", small=True).pack(
            side="right", padx=(0, S(4)))

        self.tab_arr = low = ui.frame(det)
        low.columnconfigure((0, 1), weight=1, uniform="o")
        g = ui.Group(low).grid(row=0, column=0, sticky="new", padx=(0, S(6)))
        r = g.row("Transpose")
        ui.Button(r, "Auto-fit", self._autofit, "ghost", small=True).pack(side="right")
        self._spin(r, "file_transpose", -48, 48, width=3).pack(side="right", padx=(0, S(4)))
        self._spin(g.row("Speed"), "speed", 0.25, 2.0, 0.05, width=4).pack(side="right")
        self._spin(g.row("Max chord"), "max_chord", 0, 10, width=4).pack(side="right")
        g = ui.Group(low).grid(row=0, column=1, sticky="new", padx=(S(6), 0))
        self._instrument_row(g, False)
        self._spin(g.row("Countdown"), "countdown", 0, 30, width=4).pack(side="right")
        ui.Switch(g.row("Drum tracks"), self.v["include_drums"],
                  self._fill_tracks_default).pack(side="right")

        self.tab_an = ui.Card(det, grow=True)
        self.analysis = ui.text_box(self.tab_an.inner, height=3)
        self.analysis.pack(fill="both", expand=True)
        self._set_analysis("Load a song to check its range and whether the timing is "
                           "typeable.")
        self._song_tab(0)

    def _song_tab(self, i):
        self.tab_arr.pack_forget()
        self.tab_an.pack_forget()
        if i == 0:
            self.tab_arr.pack(fill="x")
        else:
            self.tab_an.pack(fill="both", expand=True)
            if self.tracks:
                self._analyze()

    def _set_analysis(self, text):
        self.analysis.configure(state="normal")
        self.analysis.delete("1.0", "end")
        self.analysis.insert("end", text)
        self.analysis.configure(state="disabled")

    # --------------------------------------------------------------- party page
    def _build_party(self, page):
        right = ui.page_header(page, "Play together",
                               "Everyone runs Piano Studio at their own piano in the same "
                               "server. The host splits the song into parts, then everyone "
                               "starts on the same beat.")
        self.party_head_slot = right

        # ---- lobby (not in a party)
        lob = ui.frame(page)
        self.party_lobby = lob
        g = ui.Group(lob).pack(fill="x")
        r = g.row("Your name", "What your friends see in the player list")
        ttk.Entry(r, textvariable=self.v["party_name"], width=22).pack(side="right")
        r = g.row("Save songs friends share", "New .mid files go into your library folder")
        ui.Switch(r, self.v["party_accept_files"]).pack(side="right")

        cards = ui.frame(lob)
        cards.pack(fill="x", pady=(S(16), 0))
        cards.columnconfigure((0, 1), weight=1, uniform="c")
        for col, (title, sub) in enumerate((
                ("Host a party", "You pick the song and how it's split. You'll get a "
                                 "code to send your friends."),
                ("Join a friend", "Type the code your host sent you."))):
            card = ui.Card(cards, grow=True, radius=18)
            card.grid(row=0, column=col, sticky="nsew", padx=(0, S(8)) if col == 0 else (S(8), 0))
            inner = ui.frame(card.inner)
            inner.pack(fill="both", expand=True, padx=S(18), pady=S(16))
            ui.label(inner, title, "h2").pack(anchor="w")
            ui.label(inner, sub, "body", "muted", wraplength=S(300)).pack(
                anchor="w", fill="x", pady=(S(4), S(14)))
            act = ui.frame(inner)
            act.pack(fill="x", side="bottom")
            if col == 0:
                ui.Button(act, "Create party", self.party_create, "primary").pack(side="left")
            else:
                self.join_code = tk.StringVar()
                ce = ttk.Entry(act, textvariable=self.join_code, width=10, font=ui.F["mono"])
                ce.pack(side="left")
                self.join_get = ui.placeholder(ce, self.join_code, "ABC-123")
                ce.bind("<Return>", lambda e: self.party_join())
                ui.Button(act, "Join", self.party_join, "secondary").pack(side="left",
                                                                         padx=(S(8), 0))
                self.join_err = ui.label(inner, "", "small", "bad")
                self.join_err.pack(anchor="w", side="bottom", pady=(0, S(6)))
        ui.label(lob, "Each friend needs their own copy of Piano Studio. Messages go "
                      "through the free ntfy.sh relay, so nobody has to open ports.",
                 "small", "faint", wraplength=S(640)).pack(anchor="w", pady=(S(14), 0))

        # ---- room (in a party)
        room = ui.frame(page)
        self.party_room = room
        ban = ui.Card(room, radius=18)
        ban.pack(fill="x")
        bi = ui.frame(ban.inner)
        bi.pack(fill="x", padx=S(18), pady=S(12))
        cl = ui.frame(bi)
        cl.pack(side="left")
        ui.label(cl, "Party code", "small", "muted").pack(anchor="w")
        self.code_lbl = ui.label(cl, "", "mono_l", "fg")
        self.code_lbl.pack(anchor="w")
        ui.Button(bi, "Copy code", self._copy_code, "secondary", small=True,
                  fit=("Copied",)).pack(side="left", padx=(S(18), 0), anchor="center")
        self.copy_btn = bi.winfo_children()[-1]
        self.leave_btn = ui.Button(bi, "Leave party", self.party_leave, "danger", small=True,
                                   fit=("End party",))
        self.leave_btn.pack(side="right")
        net = ui.frame(bi)
        net.pack(side="right", padx=(0, S(18)))
        nr = ui.frame(net)
        nr.pack(anchor="e")
        self.net_dot = ui.Dot(nr, "warn")
        self.net_dot.pack(side="left", padx=(0, S(7)))
        self.net_lbl = ui.label(nr, "Connecting", "small", "fg2")
        self.net_lbl.pack(side="left")
        self.clock_lbl = ui.label(net, "Syncing clock…", "small", "faint")
        self.clock_lbl.pack(anchor="e", pady=(S(2), 0))

        cols = ui.frame(room)
        cols.pack(fill="both", expand=True, pady=(S(16), 0))
        side = ui.frame(cols, width=S(330))
        side.pack(side="right", fill="y", padx=(S(18), 0))
        side.pack_propagate(False)
        left = ui.frame(cols)
        left.pack(side="left", fill="both", expand=True)

        ph = ui.frame(left)
        ph.pack(fill="x", pady=(0, S(6)))
        ui.label(ph, "Players", "h2").pack(side="left")
        self.players_meta = ui.label(ph, "", "small", "faint")
        self.players_meta.pack(side="left", padx=(S(10), 0))
        ui.Button(ph, "Share my library", self.party_share_library, "ghost",
                  small=True).pack(side="right")
        pw = ui.Card(left, grow=True)
        pw.pack(fill="both", expand=True)
        pcols = ("name", "status", "inst", "part", "notes")
        self.players_tv = ttk.Treeview(pw.inner, columns=pcols, show=("tree", "headings"), height=5,
                                       selectmode="none")
        self.players_tv.column("#0", width=S(38), minwidth=S(38), stretch=False, anchor="center")
        for c, w, anchor, title in zip(pcols, (130, 96, 74, 130, 56), ("w", "w", "w", "w", "e"),
                                       ("Player", "Status", "Plays ▾", "Part", "Notes")):
            self.players_tv.heading(c, text=title, anchor=anchor)
            self.players_tv.column(c, width=S(w), anchor=anchor, stretch=c in ("name", "part"))
        self.players_tv.pack(fill="both", expand=True)
        self.players_tv.bind("<Button-1>", self._player_click)
        self.players_tv.bind("<Button-3>", lambda e: self._player_click(e, anywhere=True))
        self.seat_imgs = [_dot_image(self, c, S(10)) for c in ui.SEAT_COLORS]

        self.party_notice_lbl = ui.label(left, "", "small", "muted", wraplength=S(520))
        self.party_notice_lbl.pack(fill="x", pady=(S(8), 0))
        pp = ui.frame(left)
        pp.pack(fill="x", pady=(S(12), 0))
        self.party_time = ui.label(pp, "", "mono_s", "muted")
        self.party_time.pack(side="right", padx=(S(12), 0))
        self.party_progress = ui.Progress(pp, on_seek=self._party_seek)
        self.party_progress.pack(side="left", fill="x", expand=True)

        # host controls
        side = self._scroll_area(side)
        self.host_box = ui.frame(side)
        g = ui.Group(self.host_box, "Host").pack(fill="x")
        r = g.row("Song")
        self.party_song_lbl = ui.label(r, "", "body", "fg2", wraplength=S(170))
        self.party_song_lbl.pack(side="right")
        r = g.row("Split")
        sc = ttk.Combobox(r, textvariable=self.v["party_split"], values=party.SPLIT_MODES,
                          state="readonly", width=21)
        sc.pack(side="right")
        b = g.body()
        self.split_hint = ui.label(b, party.SPLIT_HINTS.get(self.cfg["party_split"], ""),
                                   "small", "muted", wraplength=S(280))
        self.split_hint.pack(anchor="w", fill="x")
        r = g.row("Pause everyone", f"or {key_short(self.cfg['toggle_key'])}")
        self.pause_all_btn = ui.Button(r, "Pause all", self.toggle_pause, "secondary",
                                       small=True, fit=("Resume all",))
        self.pause_all_btn.pack(side="right")
        hb = self.host_actions = ui.frame(self.party_head_slot)
        self.send_btn = ui.Button(hb, "Send parts", self.party_send, "secondary")
        self.send_btn.pack(side="left")
        self.start_btn = ui.Button(hb, "Start together", self.party_start_all, "primary")
        self.start_btn.pack(side="left", padx=S(8))
        ui.Button(hb, "Stop", self.party_stop_all, "secondary").pack(side="left")

        # everyone
        self.me_box = ui.frame(side)
        self.me_box.pack(fill="x")
        g = ui.Group(self.me_box, "You").pack(fill="x", pady=(S(18), 0))
        r = g.row("Your part")
        self.my_part_lbl = ui.label(r, "Waiting for the host", "body", "fg2",
                                    wraplength=S(170))
        self.my_part_lbl.pack(side="right")
        self._instrument_row(g, "What you play in game")
        r = g.row("Timing nudge", "ms. Use + if you sound early")
        self._spin(r, "party_nudge_ms", -500, 500, 10).pack(side="right")
        r = g.row("Out of time?", "Re-check the clock and jump in")
        self.resync_btn = ui.Button(r, "Re-sync", self.party_resync, "secondary", small=True)
        self.resync_btn.pack(side="right")
        self._party_view()

    # ---------------------------------------------------------------- test page
    def _build_test(self, page):
        ui.page_header(page, "Mapping test",
                       "Sit at the piano, run a test, click into Roblox during the "
                       "countdown and listen for wrong notes.")
        cols = ui.frame(page)
        cols.pack(fill="both", expand=True)
        left = ui.frame(cols, width=S(360))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        g = ui.Group(left).pack(fill="x")
        for name, hint, kind in (
                ("C major scale", "C4 to C5, eight notes", "scale"),
                ("C major chord", "Three times, checks chords land together", "chord"),
                ("Chromatic", "Every semitone C4 to C5", "chromatic"),
                ("Black keys", "Every Shift key on the piano", "blacks"),
                ("Whole piano", "Every key, low to high", "all")):
            r = g.row(name, hint)
            ui.Button(r, "Run", lambda k=kind: self._run_test(k), "secondary",
                      small=True).pack(side="right")
        ui.Button(left, "Stop test", self.stop_playback, "secondary").pack(
            anchor="w", pady=(S(12), 0))

        right = ui.frame(cols)
        right.pack(side="left", fill="both", expand=True, padx=(S(18), 0))
        ui.label(right, "Key map", "small", "muted").pack(anchor="w", pady=(0, S(6)))
        tw = ui.Card(right, grow=True)
        tw.pack(fill="both", expand=True)
        inner = tw.inner
        cols_ = ("midi", "note", "key", "label")
        self.table = ttk.Treeview(inner, columns=cols_, show="headings")
        for c, w, anchor, title in zip(cols_, (70, 80, 110, 80), ("e", "w", "w", "w"),
                                       ("MIDI", "Note", "Keystroke", "Shows as")):
            self.table.heading(c, text=title, anchor=anchor)
            self.table.column(c, width=S(w), anchor=anchor)
        sb = ttk.Scrollbar(inner, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

    # ------------------------------------------------------------ settings page
    def _build_settings(self, page):
        right = ui.page_header(page, "Settings", f"Saved automatically to {SETTINGS_PATH}")
        ui.Button(right, "Reset all settings", self._reset_settings, "danger",
                  small=True).pack()
        cols = self._scroll_area(page)
        cols.columnconfigure((0, 1), weight=1, uniform="s")
        a, b = ui.frame(cols), ui.frame(cols)
        a.grid(row=0, column=0, sticky="nsew", padx=(0, S(10)))
        b.grid(row=0, column=1, sticky="nsew", padx=(S(10), 0))

        g = ui.Group(a, "Timing").pack(fill="x")
        for key, lo, hi, name, hint in (
                ("tap_ms", 1, 50, "Key hold", "ms, default 8"),
                ("gap_ms", 0, 50, "Gap between notes", "ms, raise if chords drop notes"),
                ("shift_ms", 0, 20, "Shift settle", "ms, raise if black keys misfire"),
                ("chord_window_ms", 0, 120, "Chord window", "ms, file notes this close are one chord")):
            self._spin(g.row(name, hint), key, lo, hi).pack(side="right")

        g = ui.Group(a, "Hotkeys").pack(fill="x", pady=(S(18), 0))
        self._hot_combo(g.row("Pause and resume", "Mouse buttons too"), "toggle_key").pack(side="right")
        self._hot_combo(g.row("Panic", "Stop + release all keys"),
                        "panic_key").pack(side="right")
        self.updater.build_settings_group(a)

        g = ui.Group(b, "Safety").pack(fill="x")
        r = g.row("Only type into one window", "Nothing gets typed if you alt-tab away")
        ui.Switch(r, self.v["require_focus"]).pack(side="right")
        r = g.row("Window title contains")
        ttk.Entry(r, textvariable=self.v["focus_title"], width=16).pack(side="right")
        r = g.row("Chat guard", "'/' pauses, Enter resumes")
        ui.Switch(r, self.v["chat_guard"]).pack(side="right")

        g = ui.Group(b, "Custom game layout").pack(fill="x", pady=(S(18), 0))
        self.cp_name = tk.StringVar(value="My piano")
        self.cp_whites = tk.StringVar(value=VP61)
        self.cp_low = tk.StringVar(value="C2")
        ttk.Entry(g.row("Name"), textvariable=self.cp_name, width=18).pack(side="right")
        ttk.Entry(g.row("White keys", "Left to right"), textvariable=self.cp_whites,
                  width=22, font=ui.F["mono_s"]).pack(side="right")
        ttk.Entry(g.row("Lowest key", "For example C2"), textvariable=self.cp_low,
                  width=6).pack(side="right")
        bb = g.body()
        ui.Button(bb, "Save layout", self._save_custom, "secondary", small=True).pack(side="left")
        ui.Button(bb, "Delete selected layout", self._delete_custom, "ghost",
                  small=True).pack(side="left", padx=(S(8), 0))
        self._build_drum_keys(b)

        g = ui.Group(b, "Logging").pack(fill="x", pady=(S(18), 0))
        r = g.row("Detailed log", "Every keystroke, focus change and timing")
        ui.Switch(r, self.v["detailed_log"]).pack(side="right")
        r = g.row("Log file", "logs\\piano_studio.log - send it when reporting a bug")
        ui.Button(r, "Open folder", self._open_logs, "secondary", small=True,
                  icon="folder").pack(side="right")

    def _scroll_area(self, page):
        """Vertically scrollable frame filling the rest of `page` (wheel scrolls it)."""
        bg = ui.bg_of(page)
        holder = ui.frame(page)
        holder.pack(fill="both", expand=True)
        cv = tk.Canvas(holder, bg=bg, highlightthickness=0, bd=0)
        bar = ttk.Scrollbar(holder, orient="vertical", command=cv.yview)
        inner = ui.frame(cv)
        win = cv.create_window(0, 0, window=inner, anchor="nw")
        cv.configure(yscrollcommand=bar.set)
        cv.pack(side="left", fill="both", expand=True)

        def sync(_e=None):
            need = inner.winfo_reqheight() > holder.winfo_height() > 1
            if need and not bar.winfo_ismapped():
                bar.pack(side="right", fill="y", padx=(S(6), 0), before=cv)
            elif not need and bar.winfo_ismapped():
                bar.pack_forget()
                cv.yview_moveto(0)
            cv.itemconfigure(win, width=cv.winfo_width())
            cv.configure(scrollregion=(0, 0, 0, inner.winfo_reqheight() + S(8)))

        inner.bind("<Configure>", sync)
        cv.bind("<Configure>", sync)
        holder.bind("<Configure>", sync)

        def wheel(e):
            w = e.widget
            try:
                if not isinstance(w, tk.Misc) or not str(w).startswith(str(holder)):
                    return
                if isinstance(w, ttk.Treeview) or inner.winfo_reqheight() <= cv.winfo_height():
                    return
                cv.yview_scroll(-1 if e.delta > 0 else 1, "units")
            except tk.TclError:
                pass                              # this area's window was closed

        self.bind_all("<MouseWheel>", wheel, add="+")
        return inner


    # ------------------------------------------------------------ small helpers
    def log(self, msg):
        dl.info("log  %s", msg)
        line = time.strftime("%H:%M:%S  ") + msg
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")
        self.last_log.config(text=msg)

    def _bump(self, key, d):
        try:
            self.v[key].set(self.v[key].get() + d)
        except tk.TclError:
            self.v[key].set(d)

    def _pump(self):
        try:
            while True:
                kind, *data = self.ui_q.get_nowait()
                if kind == "log":
                    self.log(data[0])
                elif kind == "flash":
                    for n in data[0]:
                        self.piano.flash(n, color=data[1] if len(data) > 1 else None)
                elif kind == "hold":
                    self.piano.hold(data[0], data[1])
                elif kind == "progress":
                    done, total = data
                    frac = done / total if total else 0
                    txt = f"{fmt_t(done)} / {fmt_t(total)}"
                    if self.play_mode == "party":
                        self.party_progress.set(frac)
                        self.party_time.config(text=txt)
                    else:
                        self.progress.set(frac)
                        self.time_lbl.config(text=txt)
                elif kind == "countdown":
                    self.count_txt = data[0]
                elif kind == "live_ended":
                    self.live_btn.set_text("Start listening")
                elif kind == "play_ended":
                    if data and data[0] is not self.play_thread:
                        continue             # an older party run winding down
                    self.play_btn.set_enabled(True)
                    self.count_txt = None
                    self.play_mode = None
                elif kind.startswith("party_"):
                    self._on_party(kind, data)
                elif kind.startswith("lib_"):
                    self._on_library(kind, data)
        except queue.Empty:
            pass
        self.after(15, self._pump)

    def blocked_reason(self):
        reason = self._blocked_reason()
        if reason != getattr(self, "_last_block", "unset"):
            self._last_block = reason
            title, exe = foreground_window() if user32 is not None else ("", "")
            dl.info("focus  %s  | window \"%s\" (%s)", reason or "OK - typing allowed",
                    title, exe or "?")
        return reason

    def _blocked_reason(self):
        if self.paused:
            return f"Paused ({key_short(self.cfg['toggle_key'])})"
        if self.chat_paused:
            return "Paused (chat)"
        if self.cfg["require_focus"] and user32 is not None:
            want = (self.cfg["focus_title"] or "").lower().strip()
            if want:
                title, exe = foreground_window()
                if want not in title.lower() and want not in exe.lower():
                    seen = (title, exe)
                    if seen != getattr(self, "_fg_seen", None):
                        self._fg_seen = seen          # say once per window what we see
                        self.ui_q.put(("log", f"waiting for {self.cfg['focus_title']}: the "
                                              f"focused window is \"{title or '(no title)'}\""
                                              f" ({exe or 'unknown app'})"))
                    return f"Waiting for {self.cfg['focus_title']}"
                self._fg_seen = None
        return None

    def _status_tick(self):
        busy = []
        if self.live_thread and self.live_thread.is_alive():
            busy.append("Live")
        if self.play_thread and self.play_thread.is_alive():
            busy.append({"party": "Party", "test": "Test"}.get(self.play_mode, "Playing"))
        reason = self.blocked_reason()
        if self.count_txt:
            text, color = self.count_txt, "focus"
        elif not busy:
            text, color = ("Paused" if self.paused else "Idle"), ("warn" if self.paused else "faint")
        elif reason:
            text, color = f"{' + '.join(busy)}, {reason.lower()}", "warn"
        else:
            text, color = f"{' + '.join(busy)}, sending keys", "ok"
        self.status_lbl.config(text=text, fg=T["fg2"] if color != "faint" else T["muted"])
        self.status_dot.set(color)
        self.pause_btn.set_text("Resume" if self.paused else "Pause")
        self.after(250, self._status_tick)

    def toggle_pause(self):
        dl.info("pause hotkey/button (paused was %s)", self.paused)
        s = self.party
        if s and s.host and s.timeline and self._party_playing():
            # the host's pause is everyone's pause (and resume)
            held = bool(s.timeline.get("paused"))
            tl = s.resume_all() if held else s.pause_all()
            if tl:
                self.paused = not held
                self.party_tl = tl
                self.ui_q.put(("log", "resuming everyone" if held else
                               f"paused everyone at {fmt_t(tl['pos'])}"))
                self.ui_q.put(("party_view",))
            return
        self.paused = not self.paused
        self.ui_q.put(("log", "paused" if self.paused else "resumed"))
        if (not self.paused and s and self.party_tl and self.party_part
                and not self._party_playing()):
            self.ui_q.put(("party_rejoin",))      # stopped (panic) mid-song: back on the beat

    def panic(self):
        dl.info("PANIC")
        self.play_stop.set()
        self.paused = True
        self.engine.flush()
        release_modifiers()
        time.sleep(0.05)          # let an in-flight chord finish, then release again
        release_modifiers()
        self.ui_q.put(("log", "panic: playback stopped, keys released, paused"))

    def _hotkey_loop(self):
        prev = {}
        while True:
            time.sleep(0.03)
            if user32 is None:
                continue
            checks = {
                "toggle": HOTKEYS.get(self.cfg["toggle_key"], 0x77),
                "panic": HOTKEYS.get(self.cfg["panic_key"], 0x1B),
                "slash": VK_SLASH, "enter": VK_RETURN, "esc": 0x1B,
            }
            if checks["panic"] == checks["toggle"]:
                checks.pop("panic")             # one button can't be both
            for name, vk in checks.items():
                down = key_down(vk)
                if down and not prev.get(name):
                    if name == "toggle":
                        self.toggle_pause()
                    elif name == "panic":
                        self.panic()
                    elif name == "slash" and self.cfg["chat_guard"] and not self.chat_paused:
                        want = (self.cfg["focus_title"] or "roblox").lower()
                        if want in foreground_title().lower():
                            self.chat_paused = True
                            self.ui_q.put(("log", "chat opened: paused until Enter"))
                    elif name in ("enter", "esc") and self.chat_paused:
                        self.chat_paused = False          # Esc closes Roblox chat too
                        self.ui_q.put(("log", "chat closed: resumed"))
                prev[name] = down

    # ------------------------------------------------------------- live MIDI
    def _init_midi(self):
        try:
            import pygame.midi as pm
            pm.init()
            self.midi = pm
        except Exception as exc:
            self.midi = None
            self.log(f"live keyboard unavailable ({exc}). Run:  pip install pygame")
        self._refresh_devices()

    def _refresh_devices(self):
        if self.midi is None:
            self.dev_cb["values"] = ["(pygame not installed)"]
            return
        if self.live_thread and self.live_thread.is_alive():
            self.log("stop listening before refreshing devices")
            return
        try:
            self.midi.quit()
            self.midi.init()
        except Exception:
            pass
        self.devices = []
        for i in range(self.midi.get_count()):
            info = self.midi.get_device_info(i)
            if info and info[2]:
                name = info[1].decode("utf-8", "replace") if isinstance(info[1], bytes) else info[1]
                self.devices.append((i, name))
        names = [n for _, n in self.devices]
        self.dev_cb["values"] = names or ["(no MIDI inputs found)"]
        if self.cfg["device"] not in names:
            self.v["device"].set(names[0] if names else "")
        self.log(f"{len(names)} MIDI input(s) found" + (": " + ", ".join(names) if names else
                 ". Plug in and power on your keyboard, then Refresh"))

    def toggle_live(self):
        if self.live_thread and self.live_thread.is_alive():
            self.live_stop.set()
            return
        dev = next((i for i, n in self.devices if n == self.cfg["device"]), None)
        if dev is None:
            messagebox.showinfo("No device", "Pick a MIDI device first (plug it in, then Refresh).")
            return
        self.live_stop.clear()
        self.paused = False
        self.live_thread = threading.Thread(target=self._live_loop, args=(dev,), daemon=True)
        self.live_thread.start()
        self.live_btn.set_text("Stop listening")

    def _live_loop(self, dev):
        try:
            port = self.midi.Input(dev)
        except Exception as exc:
            self.ui_q.put(("log", f"couldn't open device: {exc} (is another app using it?)"))
            self.ui_q.put(("live_ended",))
            return
        self.ui_q.put(("log", f"listening to {self.cfg['device']}"))
        sounding = {}
        try:
            while not self.live_stop.is_set():
                if not port.poll():
                    time.sleep(0.001)
                    continue
                for ev, _ts in port.read(64):
                    status, note, vel = ev[0] & 0xF0, ev[1], ev[2]
                    if dl.VERBOSE and status in (0x80, 0x90):
                        dl.detail("midi in %s note=%d vel=%d", "on" if status == 0x90 and vel
                                  else "off", note, vel)
                    is_on = status == 0x90 and vel > 0
                    is_off = status == 0x80 or (status == 0x90 and vel == 0)
                    if is_off and note in sounding:
                        self.ui_q.put(("hold", sounding.pop(note), False))
                        continue
                    if not is_on or vel < max(1, self.cfg["velocity_floor"]):
                        continue
                    if self._instrument() == "drums":       # drum pad -> drum kit key
                        c = ins.drum_key(note, self.cfg)
                        if c and self.blocked_reason() is None:
                            self.engine.strike([(c, False)])
                        continue
                    lay = (ins.TRUMPET_LAYOUT if self._instrument() == "trumpet"
                           else self.layout)                  # trumpet: its own 17 keys
                    fit = lay.fit(note + self.cfg["live_transpose"], self.cfg["fold"])
                    if fit is None:
                        continue
                    self.ui_q.put(("hold", fit, True))
                    sounding[note] = fit
                    if self.blocked_reason() is None:
                        self.engine.strike([lay.map[fit]])
        finally:
            try:
                port.close()
            except Exception:
                pass
            for fit in sounding.values():
                self.ui_q.put(("hold", fit, False))
            self.ui_q.put(("log", "stopped listening"))
            self.ui_q.put(("live_ended",))

    # -------------------------------------------------------------- song page
    def _pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.cfg["midi_dir"] or APP_DIR)
        if d:
            self.v["midi_dir"].set(d)

    def _refresh_files(self):
        """Rescan the library folder (recursively) and redraw the list."""
        if not hasattr(self, "file_tv"):
            return
        self._lib_entries = library.scan(self.cfg["midi_dir"])
        self.lib_cache.prune(self._lib_entries)
        self.lib_cache.request(self._lib_entries)     # metadata arrives via ui_q
        self._fill_library()

    def _lib_meta(self, e):
        return self.lib_cache.get(e)

    def _lib_values(self, meta):
        if meta is None:
            return ("", "…")
        if meta.get("error"):
            return ("unreadable", "")
        return (library.badge_text(meta, short=True), library.fmt_len(meta["duration"]))

    def _fill_library(self):
        """Redraw the list from the last scan: search filter, sort, folder groups."""
        if not hasattr(self, "file_tv"):
            return
        tv = self.file_tv
        top = tv.yview()[0] if tv.get_children() else 0.0
        tv.delete(*tv.get_children())
        d = self.cfg["midi_dir"]
        q = self.search_get().strip() if hasattr(self, "search_get") else ""
        entries = self._lib_entries
        shown = [e for e in entries if library.matches(e, self._lib_meta(e), q)]
        shown = library.sort_entries(shown, self.cfg.get("library_sort", "name"),
                                     self._lib_meta)
        collapsed = set(filter(None, self.cfg.get("library_collapsed", "").split("\n")))
        self._files = {}
        for folder, items in library.group(shown):
            parent = ""
            if folder:
                parent = "d:" + folder
                tv.insert("", "end", iid=parent, text=f"{folder}   {len(items)}",
                          values=("", ""), tags=("folder",),
                          open=bool(q) or folder not in collapsed)
            for e in items:
                iid = "f:" + e["rel"]
                self._files[iid] = e["path"]
                tv.insert(parent, "end", iid=iid, text=e["name"],
                          values=self._lib_values(self._lib_meta(e)))
        cur = next((i for i, p in self._files.items() if p == self.current_file), None)
        if cur in self._files:
            self._lib_quiet = True
            tv.selection_set(cur)
            self.after_idle(lambda: setattr(self, "_lib_quiet", False))
        if top:
            tv.yview_moveto(top)
        short = d if len(d) < 38 else "…" + d[-36:]
        n = len(entries)
        self.dir_lbl.config(text=f"{short}   {n} song{'s' if n != 1 else ''}" if n else short)
        if self._files:
            self.lib_empty.place_forget()
        else:
            self.lib_empty.config(text="No matches." if q else
                                  "No .mid files here.\nChange folder or open a file.")
            self.lib_empty.place(relx=0.5, rely=0.4, anchor="center")

    def _set_lib_sort(self, i):
        self.v["library_sort"].set(library.SORTS[i])
        self._fill_library()

    def _lib_folder_open(self, is_open):
        iid = self.file_tv.focus()
        if not iid.startswith("d:") or (self.search_get().strip() if hasattr(
                self, "search_get") else ""):
            return                        # while searching every folder is opened for you
        collapsed = set(filter(None, self.cfg.get("library_collapsed", "").split("\n")))
        (collapsed.discard if is_open else collapsed.add)(iid[2:])
        self.v["library_collapsed"].set("\n".join(sorted(collapsed)))

    def _on_library(self, kind, data):
        if kind == "lib_changed":
            dl.info("library folder changed on disk, rescanning")
            self._refresh_files()
            return
        if kind == "lib_meta":
            path, meta = data
            iid = next((i for i, p in self._files.items() if p == path), None)
            if iid and self.file_tv.exists(iid):
                self.file_tv.item(iid, values=self._lib_values(meta))
            self._lib_dirty = True
        elif kind == "lib_idle":
            # length/difficulty order and badge search need the metadata: redraw once
            if getattr(self, "_lib_dirty", False):
                self._lib_dirty = False
                q = self.search_get().strip() if hasattr(self, "search_get") else ""
                if q or self.cfg.get("library_sort") in ("length", "difficulty"):
                    self._fill_library()

    def _open_file(self):
        p = filedialog.askopenfilename(filetypes=[("MIDI files", "*.mid *.midi")],
                                       initialdir=self.cfg["midi_dir"])
        if p:
            self._load_file(p)

    def _load_selected(self):
        sel = self.file_tv.selection()
        if sel and not self._lib_quiet and sel[0] in self._files:
            if self._files[sel[0]] != self.current_file:
                self._load_file(self._files[sel[0]])

    def _song_gone(self, path):
        self.log(f"\"{os.path.basename(path)}\" was moved or deleted - refreshed the list")
        self._refresh_files()

    def _load_file(self, path):
        if not os.path.isfile(path):
            self._song_gone(path)
            return
        try:
            self.tracks = read_tracks(path)
        except ImportError:
            messagebox.showerror("Missing library", "Run:  pip install mido")
            return
        except Exception as exc:
            if not os.path.isfile(path):          # deleted while we were reading it
                self._song_gone(path)
                return
            dl.exception(f"couldn't read {path}")
            self.log(f"couldn't read \"{os.path.basename(path)}\": {exc}")
            return
        self.current_file = path
        saved = (self.cfg.get("track_as") or {}).get(self._song_key()) or {}
        for t in self.tracks:
            t["as"] = saved.get(str(t["index"]), "auto")
        self._fill_tracks_default()
        self.v["file_transpose"].set(0)
        name = os.path.splitext(os.path.basename(path))[0]
        self.song_title.config(text=name)
        self._song_meta()
        self._set_analysis("Open the Analysis tab for range and timing stats.")
        if self.song_seg.index == 1:
            self._analyze()
        self.start_at = 0.0
        self.progress.set(0)
        self.progress.set_mark(None)
        self.time_lbl.config(text=f"0:00 / {fmt_t(self._song_len())}")
        self._party_view()

    def _song_len(self):
        ends = [t["notes"][-1][0] for t in self.tracks if t["notes"]]
        return max(ends) / max(0.05, self.cfg["speed"]) if ends else 0

    def _song_meta(self):
        if not self.tracks:
            return
        on = [t for t in self.tracks if self.track_use.get(t["index"])]
        notes = sum(len(t["notes"]) for t in on)
        if on:
            lo = min(t["low"] for t in on)
            hi = max(t["high"] for t in on)
            rng = f"{note_label(lo)}-{note_label(hi)}"
        else:
            rng = "no tracks on"
        self.song_meta.config(text=f"{fmt_t(self._song_len())}     {len(self.tracks)} tracks"
                                   f"     {notes} notes     {rng}")

    def _fill_tracks_default(self):
        instr = self._instrument()
        if instr == "drums":
            self.track_use = {t["index"]: ins.is_drum_track(t) for t in self.tracks}
            if not any(self.track_use.values()):
                self.log("this song has no drum tracks")
        elif instr == "trumpet":
            picked = {id(t) for t in ins.pick_trumpet_tracks(self.tracks)}
            self.track_use = {t["index"]: id(t) in picked for t in self.tracks}
        else:
            self.track_use = {t["index"]: (not ins.is_drum_track(t) or self.cfg["include_drums"])
                              for t in self.tracks}
        self._render_tracks()

    def _render_tracks(self):
        sel = self.track_tv.selection()
        self.track_tv.delete(*self.track_tv.get_children())
        for t in self.tracks:
            on = self.track_use.get(t["index"])
            self.track_tv.insert("", "end", iid=str(t["index"]), tags=("on" if on else "off",),
                                 values=("On" if on else "Off", t["name"][:34], len(t["notes"]),
                                         f"{note_label(t['low'])}-{note_label(t['high'])}",
                                         t["instrument"], self._plays_as_text(t)))
        self.track_tv.configure(height=max(3, min(6, len(self.tracks))))
        keep = [i for i in sel if self.track_tv.exists(i)]
        if keep:
            self.track_tv.selection_set(keep)
        self._song_meta()

    _ROLE_SHORT = {"drums": "drums", "melody/lead": "melody", "brass": "melody",
                   "bass": "bass", "chords/accomp": "chords", "piano": "piano"}

    def _player_click(self, e, anywhere=False):
        """Host: click a player's "Plays" cell (or right-click the row) to reassign them."""
        s = self.party
        row = self.players_tv.identify_row(e.y)
        if not s or not row.startswith("p:"):
            return None
        if not anywhere and self.players_tv.identify_column(e.x) != "#3":
            return None
        pid = row[2:]
        if not s.host and pid != s.id:
            self.log("only the host can change other players' instruments")
            return "break"
        m = tk.Menu(self, tearoff=0, bg=T["card"], fg=T["fg"], activebackground=T["focus"],
                    activeforeground="#ffffff", bd=0)
        for key in ins.INSTRUMENT_KEYS:
            m.add_command(label=ins.instrument_name(key),
                          command=lambda k=key: self._assign_player(pid, k))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
        return "break"

    def _assign_player(self, pid, key):
        s = self.party
        if not s:
            return
        if pid == s.id:
            if hasattr(self, "instr_name"):
                self.instr_name.set(ins.instrument_name(key))
            return
        s.assign_instrument(pid, key)
        self._party_view()

    def _plays_as_text(self, t):
        a = ins.track_as(t)
        if a != "auto":
            return ins.TRACK_AS_NAMES[a]
        return f"Auto · {self._ROLE_SHORT.get(ins.classify_track(t), '?')}"

    def _track_click(self, e):
        if self.track_tv.identify_region(e.x, e.y) != "cell":
            return None
        col = self.track_tv.identify_column(e.x)
        row = self.track_tv.identify_row(e.y)
        if row and col == f"#{len(self.track_tv['columns'])}":
            if row not in self.track_tv.selection():
                self.track_tv.selection_set(row)
            self._track_menu(e)
            return "break"
        return None

    def _track_menu(self, e):
        row = self.track_tv.identify_row(e.y)
        if row and row not in self.track_tv.selection():
            self.track_tv.selection_set(row)
        sel = [int(i) for i in self.track_tv.selection()]
        if not sel:
            return "break"
        m = tk.Menu(self, tearoff=0, bg=T["card"], fg=T["fg"], activebackground=T["focus"],
                    activeforeground="#ffffff", bd=0)
        for a in ins.TRACK_AS:
            label = ins.TRACK_AS_NAMES[a] + ("  (detect it)" if a == "auto" else "")
            m.add_command(label=label, command=lambda a=a: self._set_track_as(sel, a))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
        return "break"

    def _set_track_as(self, indexes, a):
        key = self._song_key()
        allmap = dict(self.settings.get("track_as") or {})
        song = dict(allmap.get(key) or {})
        for t in self.tracks:
            if t["index"] in indexes:
                t["as"] = a
                t.pop("_role", None)
                if a == "auto":
                    song.pop(str(t["index"]), None)
                else:
                    song[str(t["index"])] = a
                self.log(f"track \"{t['name']}\" plays as {ins.TRACK_AS_NAMES[a]}")
        if song:
            allmap[key] = song
        else:
            allmap.pop(key, None)
        self.settings["track_as"] = allmap
        self.cfg["track_as"] = allmap
        self._save_settings()
        self._fill_tracks_default()

    def _toggle_track(self, event=None):
        for iid in self.track_tv.selection():
            i = int(iid)
            self.track_use[i] = not self.track_use.get(i)
        self._render_tracks()
        return "break"

    def _selected_notes(self, transpose=None, with_ends=False):
        tr = self.cfg["file_transpose"] if transpose is None else transpose
        drums = self._instrument() == "drums"
        out = []
        for t in self.tracks:
            if not self.track_use.get(t["index"]):
                continue
            if drums and ins.is_drum_track(t):
                out.extend(ins.drum_notes(t))       # GM drum notes, never transposed
            elif with_ends and t.get("ends"):
                out.extend((w, n + tr, e) for (w, n), e in zip(t["notes"], t["ends"]))
            else:
                out.extend((w, n + tr) for w, n in t["notes"])
        return out

    def _events(self):
        if not self.tracks:
            messagebox.showinfo("No song", "Pick a MIDI file first.")
            return None, None
        instr = self._instrument()
        notes = self._selected_notes(with_ends=instr == "trumpet")
        if not notes:
            messagebox.showinfo("No tracks", "Turn on at least one track.")
            return None, None
        return self._build_for(instr, notes)

    def _autofit(self):
        if self._instrument() == "drums":
            self.log("auto-fit is for piano and trumpet; drums aren't transposed")
            return
        if self._instrument() == "trumpet":
            self.log("trumpet moves the melody by whole octaves to fit its 17 keys "
                     "automatically; Transpose still shifts it on top")
            return
        raw = self._selected_notes(transpose=0)
        if not raw:
            return
        shift, outside = best_transpose([n for _, n in raw], self.layout)
        self.v["file_transpose"].set(shift)
        self.log(f"auto-fit: transpose {shift:+d} leaves {outside} note(s) outside the piano")

    def _analyze(self):
        events, stats = self._events()
        if not events:
            return
        speed = max(0.05, self.cfg["speed"])
        notes = self._selected_notes()
        raw = [x[1] for x in notes]
        if self._instrument() == "drums":
            hits = {}
            for _, keys in events:
                for n, c, _s in keys:
                    v = ins.DRUM_VOICES[n - ins.DRUM_EVENT_NOTE]
                    hits[v] = hits.get(v, 0) + 1
            lines = [f"drum hits {sum(hits.values())}    events {len(events)}    "
                     f"length {events[-1][0] / speed:.1f}s at {speed}x", ""]
            dk = ins.drum_keys(self.cfg)
            for v in ins.DRUM_VOICES:
                if hits.get(v):
                    lines.append(f"{ins.DRUM_VOICE_NAMES[v]:<10} {dk[v].upper()}   {hits[v]}")
            if stats["dropped"]:
                lines.append(f"\ndropped {stats['dropped']} hit(s) the kit has no pad for")
            self._set_analysis("\n".join(lines))
            return
        per = self.cfg["tap_ms"] + self.cfg["gap_ms"] + 2 * self.cfg["shift_ms"]
        widest = max(len(k) for _, k in events)
        behind, worst = 0, 0.0
        for i in range(len(events) - 1):
            cost = len(events[i][1]) * per / 1000
            gap = (events[i + 1][0] - events[i][0]) / speed
            if cost > gap:
                behind += 1
                worst = max(worst, cost - gap)
        shift, outside = best_transpose([n - self.cfg["file_transpose"] for n in raw], self.layout)
        lines = [
            f"notes {len(notes)}    events {len(events)}    "
            f"length {events[-1][0] / speed:.1f}s at {speed}x",
            f"range {note_label(min(raw))}-{note_label(max(raw))}    "
            f"piano {note_label(self.layout.low)}-{note_label(self.layout.high)}",
            f"widest chord {widest} notes, about {widest * per}ms to type",
        ]
        if stats["thinned"]:
            lines.append(f"thinned {stats['thinned']} note(s) by max chord size")
        if stats["folded"]:
            lines.append(f"folded {stats['folded']} note(s) by octave to fit")
        if stats["dropped"]:
            lines.append(f"dropped {stats['dropped']} note(s)")
        if (stats["folded"] or stats["dropped"]) and shift != self.cfg["file_transpose"]:
            lines.append(f"Auto-fit would use transpose {shift:+d} "
                         f"({outside} outside instead of {stats['folded'] + stats['dropped']})")
        lines.append("")
        if behind:
            pct = 100 * behind / max(1, len(events) - 1)
            lines.append(f"! {pct:.0f}% of events come faster than keys can be typed "
                         f"(worst overrun {worst * 1000:.0f}ms).")
            lines.append("  Try speed 0.8, max chord 4, key hold 4 / gap 1,")
            lines.append("  or split it with a friend on the Party page.")
        else:
            lines.append("Timing looks comfortable.")
        self._set_analysis("\n".join(lines))

    def _drum_map_dialog(self):
        """Per-song drum map: which in-game pad each drum sound of this song hits."""
        if not self.tracks:
            self.log("load a song first")
            return
        drums = self._instrument() == "drums"
        notes = []
        for t in self.tracks:
            if ins.is_drum_track(t) and (not drums or self.track_use.get(t["index"])):
                notes.extend(ins.drum_notes(t))
            elif drums and self.track_use.get(t["index"]):
                notes.extend(t["notes"])          # a normal track the user turned on as drums
        if not notes:
            self.log("this song has no drum tracks; on Drums, turn on the tracks to use as drums")
            return
        hits = {}
        for _w, n in notes:
            hits[n] = hits.get(n, 0) + 1
        key = self._song_key()
        current = self._drum_map()
        voices = ins.DRUM_VOICES + [ins.SKIP]
        names = [ins.DRUM_VOICE_NAMES[v] for v in ins.DRUM_VOICES] + ["Skip (don't play)"]
        keys = ins.drum_keys(self.cfg)

        win = tk.Toplevel(self)
        win.title("Drum map")
        win.configure(bg=T["bg"])
        win.transient(self)
        win.geometry(f"{S(520)}x{min(S(640), S(170) + S(40) * len(hits))}")
        top = ui.frame(win)
        top.pack(fill="x", padx=S(18), pady=(S(16), S(8)))
        ui.label(top, "Drum map", "h2").pack(anchor="w")
        ui.label(top, f"Which pad each drum sound in \"{os.path.basename(self.current_file)}\" "
                      f"hits. Saved for this song only.", "small", "muted",
                 wraplength=S(470)).pack(anchor="w", pady=(S(2), 0))
        body = ui.frame(win)
        body.pack(fill="both", expand=True, padx=S(18))
        area = self._scroll_area(body)
        area.columnconfigure(1, weight=1)
        chosen = {}

        def save(*_a):
            out = {}
            for n, var in chosen.items():
                v = voices[names.index(var.get())]
                default = ins.GM_DRUMS.get(n) or ins.SKIP
                if v != default:
                    out[str(n)] = v
            ov = dict(self.settings.get("drum_overrides") or {})
            if out:
                ov[key] = out
            else:
                ov.pop(key, None)
            self.settings["drum_overrides"] = ov
            self.cfg["drum_overrides"] = ov
            self._save_settings()
            dl.info("drum map for %r: %s", key, out or "defaults")

        for row, n in enumerate(sorted(hits, key=lambda n: -hits[n])):
            v = ins.drum_voice(n, current) or ins.SKIP
            ui.label(area, f"{n:>3}", "mono_s", "faint").grid(row=row, column=0, sticky="w",
                                                             pady=S(4))
            ui.label(area, f"{ins.drum_sound_name(n)}   {hits[n]} hits", "body",
                     "fg").grid(row=row, column=1, sticky="w", padx=(S(10), S(10)))
            var = tk.StringVar(value=names[voices.index(v)])
            chosen[n] = var
            cb = ttk.Combobox(area, textvariable=var, values=names, state="readonly", width=16)
            cb.grid(row=row, column=2, sticky="e", padx=(0, S(6)))
            kl = ui.label(area, "", "mono_s", "muted", width=3)
            kl.grid(row=row, column=3, sticky="e")

            def show_key(_e=None, var=var, kl=kl):
                vv = voices[names.index(var.get())]
                kl.config(text=keys[vv].upper() if vv != ins.SKIP else "-")
            show_key()
            var.trace_add("write", lambda *_a, f=show_key: (f(), save()))

        bot = ui.frame(win)
        bot.pack(fill="x", padx=S(18), pady=S(14))

        def reset():
            for n, var in chosen.items():
                var.set(names[voices.index(ins.GM_DRUMS.get(n) or ins.SKIP)])
        ui.Button(bot, "Reset to defaults", reset, "ghost", small=True).pack(side="left")
        ui.Button(bot, "Done", win.destroy, "primary", small=True).pack(side="right")

    def _export_sheet(self):
        events, _ = self._events()
        if not events:
            return
        base = os.path.splitext(os.path.basename(self.current_file))[0]
        p = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=base + ".txt",
                                         filetypes=[("Text", "*.txt")])
        if p:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(sheet_text(events))
            self.log(f"sheet written to {p}")

    # ------------------------------------------------------------- instruments
    def _migrate_instrument_settings(self):
        # older settings files saved the old default split; move them to Auto once
        if self.settings.get("party_split_v", 1) < 2:
            if self.settings.get("party_split") == "Low to high (by pitch)":
                self.settings["party_split"] = party.SPLIT_MODES[0]
            self.settings["party_split_v"] = 2
        if self.settings.get("panic_v", 1) < 2:
            # Esc as panic stopped the song every time someone opened Roblox's menu
            if self.settings.get("panic_key") == "Esc":
                self.settings["panic_key"] = "End"
            self.settings["panic_v"] = 2
        if self.settings.get("party_split") not in party.SPLIT_MODES:
            self.settings["party_split"] = party.SPLIT_MODES[0]
        keys = ins.drum_keys(self.settings)
        self.settings["drum_keys"] = {v: (k if k in SCANCODES else ins.DEFAULT_DRUM_KEYS[v])
                                      for v, k in keys.items()}
        self.settings["instrument"] = ins.instrument_key(self.settings.get("instrument"))

    def _instrument(self):
        return ins.instrument_key(self.cfg.get("instrument"))

    def _instrument_row(self, group, hint=None):
        if not hasattr(self, "instr_name"):
            self.instr_name = tk.StringVar(value=ins.instrument_name(self._instrument()))
            self.instr_name.trace_add("write", lambda *_: self.v["instrument"].set(
                ins.instrument_key(self.instr_name.get())))
        if hint is None:
            hint = "JJS piano, drum kit or trumpet"
        r = group.row("Instrument", hint or None)
        ttk.Combobox(r, textvariable=self.instr_name, values=ins.INSTRUMENT_NAMES,
                     state="readonly", width=8).pack(side="right")

    def _instrument_changed(self):
        key = self._instrument()
        if hasattr(self, "instr_name") and self.instr_name.get() != ins.instrument_name(key):
            self.instr_name.set(ins.instrument_name(key))
        if self.tracks:
            self._fill_tracks_default()
        if self.party is not None and hasattr(self.party, "set_instrument"):
            try:
                self.party.set_instrument(key)
            except Exception as exc:
                self.log(f"couldn't tell the party your instrument: {exc}")
        self.log(f"instrument: {ins.instrument_name(key)}")

    def _build_drum_keys(self, parent):
        g = ui.Group(parent, "Drum kit keys").pack(fill="x", pady=(S(18), 0))
        self.drum_vars = {}
        keys = ins.drum_keys(self.cfg)
        for title, voices in (("Kick, snare", ("kick", "snare")),
                              ("Hi-hat, crash, ride", ("hihat", "crash", "ride")),
                              ("Toms: high, mid, floor", ("tom_high", "tom_mid", "tom_floor"))):
            r = g.row(title, "Plain letters, no Shift" if voices[0] == "kick" else None)
            for voice in reversed(voices):
                var = tk.StringVar(value=keys[voice])
                var.trace_add("write", lambda *_a, vo=voice: self._drum_key_changed(vo))
                self.drum_vars[voice] = var
                ttk.Entry(r, textvariable=var, width=3, font=ui.F["mono"],
                          justify="center").pack(side="right", padx=(S(6), 0))

    def _drum_key_changed(self, voice):
        txt = self.drum_vars[voice].get().strip().lower()
        if not txt:
            return                          # half-typed; keep the old key
        k = txt[-1]
        if k not in SCANCODES:
            self.log(f"drum key '{k}' isn't supported (use a-z or 0-9)")
            return
        if txt != k:
            self.drum_vars[voice].set(k)
            return
        dk = dict(ins.drum_keys(self.cfg))
        dk[voice] = k
        self.cfg["drum_keys"] = dk
        self._save_settings()

    def _song_key(self, title=None):
        if title is None:
            title = os.path.splitext(os.path.basename(self.current_file or ""))[0]
        return str(title or "").strip().lower()

    def _drum_map(self, title=None):
        return dict((self.cfg.get("drum_overrides") or {}).get(self._song_key(title)) or {})

    def _build_for(self, instrument, notes, title=None):
        cfg = self.cfg
        if ins.instrument_key(instrument) == "drums":
            cfg = dict(cfg, _drum_map=self._drum_map(title))
        return ins.build_events_for(instrument, notes, cfg, self.layout, build_events)

    def _party_len(self):
        """Length of the party song (playback seconds): the whole song when the host has it
        loaded, else the end of this player's own part."""
        part = self.party_part or {}
        sp = max(0.05, part.get("speed") or 1.0)
        cur = os.path.splitext(os.path.basename(self.current_file or ""))[0]
        if self.tracks and cur == part.get("title"):
            return self._song_raw_len() / sp
        notes = part.get("notes") or []
        return max((w for w, _ in notes), default=0.0) / sp

    def _party_seek(self, frac, done):
        """Party scrubber (host only): pick where Start together begins, or move everyone
        there mid-song."""
        s = self.party
        if not s or not self.party_part:
            return
        if not s.host:
            if done:
                self.log("only the host can move the song; press Re-sync if you're off")
            return
        total = self._party_len()
        pos = frac * total
        running = bool(s.timeline) and self._party_playing()
        self.party_time.config(text=f"{'to' if running else 'from'} {fmt_t(pos)} / "
                                    f"{fmt_t(total)}")
        self.party_progress.set_mark(frac if pos > 0.05 else None)
        if not done:
            return
        if running:
            tl = s.seek_all(pos)
            if tl:
                self.party_tl = tl
                self.log(f"moved everyone to {fmt_t(pos)}")
                self._party_begin()
            self.party_progress.set_mark(None)
            self.party_start_from = 0.0
        else:
            self.party_start_from = pos
            self.log(f"Start together will begin at {fmt_t(pos)}" if pos > 0.05 else
                     "Start together will begin at the start")

    def _song_raw_len(self):
        ends = [t["notes"][-1][0] for t in self.tracks if t["notes"]]
        return max(ends) if ends else 0.0

    def _song_seek(self, frac, done):
        """Song page scrubber: pick where playback starts (or jump, while playing)."""
        if not self.tracks:
            return
        sp = max(0.05, self.cfg["speed"])
        pos = frac * self._song_raw_len()
        self.start_at = pos
        self.progress.set_mark(frac if pos > 0.05 else None)
        playing = (self.play_mode == "song" and self.play_thread
                   and self.play_thread.is_alive())
        self.time_lbl.config(text=f"from {fmt_t(pos / sp)} / {fmt_t(self._song_len())}")
        if not playing:
            self.progress.set(0)
        if done:
            dl.info("seek  start at %.2fs (song time)%s", pos, " - jumping" if playing else "")
            if playing:
                send = self._last_send
                self.stop_playback()
                self.play_thread.join(1.0)
                self.after(60, lambda: self._play_file(send))

    def _play_file(self, send):
        events, _ = self._events()
        if events:
            sp = max(0.05, self.cfg["speed"])
            first = events[0][0]
            seek = getattr(self, "start_at", 0.0) or 0.0
            if seek > 0.05:
                self.log(f"starting at {fmt_t(seek / sp)}")
            elif self.cfg.get("skip_intro", True) and first > 1.5:
                seek = first - 0.5              # keep a short breath before the first note
                self.log(f"first note is at {fmt_t(first / sp)}, "
                         f"skipping the silence before it")
            events = [e for e in events if e[0] >= seek - 1e-6]
            if not events:
                self.log("no notes after that point: drag the bar further left")
                return
            dl.info("play  from %.2fs (song time), first note %.2fs, %d events", seek, first,
                    len(events))
            self._play_from, self._last_send = seek, send
            self.start_playback(events, send, sp,
                                os.path.basename(self.current_file), mode="song")

    # ------------------------------------------------------------- playback
    def start_playback(self, events, send, speed, label, mode="song", start_at=None,
                       color=None):
        if self.play_thread and self.play_thread.is_alive():
            if mode != "party":
                self.log("already playing. Stop first")
                return False
            self.play_stop.set()
            self.engine.flush()
            self.play_thread.join(1.2)
        if send and user32 is None:
            self.log("keystrokes need Windows; use Preview")
            return False
        self.play_stop.clear()
        self.play_mode = mode
        if send:
            self.paused = False
            self.play_btn.set_enabled(False)
        if mode == "party":
            # each party run owns its stop flag, so a run that is still winding
            # down can never be woken up again by the next one
            self.play_stop = threading.Event()
            self.play_thread = threading.Thread(
                target=self._party_loop,
                args=(events, send, speed, label, color, self.play_stop), daemon=True)
        else:
            self.play_thread = threading.Thread(
                target=self._play_loop, args=(events, send, speed, label, start_at, color),
                daemon=True)
        self.play_thread.start()
        return True

    def stop_playback(self):
        self.play_stop.set()
        self.engine.flush()

    def _play_loop(self, events, send, speed, label, start_at, color):
        q = self.ui_q
        party_mode = start_at is not None
        total = events[-1][0] / speed if events else 0
        try:
            if party_mode:
                shown = None
                while True:
                    if self.play_stop.is_set():
                        q.put(("log", "cancelled"))
                        return
                    rem = start_at - time.perf_counter()
                    if rem <= 0:
                        break
                    sec = math.ceil(rem)
                    if sec != shown:
                        shown = sec
                        q.put(("countdown", f"Starting in {sec}"))
                    time.sleep(min(rem, 0.02))
                q.put(("countdown", None))
                start = start_at
            else:
                if send and self.cfg["countdown"]:
                    for i in range(int(self.cfg["countdown"]), 0, -1):
                        if self.play_stop.is_set():
                            q.put(("log", "cancelled"))
                            return
                        q.put(("countdown", f"Click into {self.cfg['focus_title'] or 'the game'}"
                                            f", starting in {i}"))
                        time.sleep(1)
                    q.put(("countdown", None))
                seek = getattr(self, "_play_from", 0.0) or 0.0
                self._play_from = 0.0
                # song time `seek` is played half a second from now (a breath to get ready)
                start = time.perf_counter() - seek / speed + (0.5 if seek > 0 else 0.0)
            q.put(("log", f"{'playing' if send else 'previewing'} {label}"))
            dl.info("play  %s  events=%d speed=%.2f send=%s party=%s length=%.1fs "
                    "instrument=%s focus=%s/%r", label, len(events), speed, send, party_mode,
                    total, self.cfg.get("instrument"), self.cfg["require_focus"],
                    self.cfg["focus_title"])
            last_prog = 0
            skipped = 0
            struck0 = getattr(self.engine, 'struck', 0)
            worst_lag, last_report = 0.0, time.perf_counter()
            for when, keys in events:
                blocked = False
                while True:
                    if self.play_stop.is_set():
                        break
                    now = time.perf_counter()
                    if send and not party_mode and self.blocked_reason():
                        time.sleep(0.02)
                        start += time.perf_counter() - now   # freeze the song clock
                        continue
                    rem = start + when / speed - now
                    if rem <= 0:
                        break
                    time.sleep(min(rem, 0.004))
                if self.play_stop.is_set():
                    break
                if party_mode and time.perf_counter() - (start + when / speed) > 0.15:
                    continue                # we joined late: skip what already went by
                if send and party_mode and self.blocked_reason():
                    blocked = True          # in a party the beat keeps going: skip, don't wait
                    skipped += 1
                if send and not blocked:
                    self.engine.strike([(c, s) for _, c, s in keys])
                q.put(("flash", [n for n, _, _ in keys], color))
                now = time.perf_counter()
                lag = now - (start + when / speed)
                worst_lag = max(worst_lag, lag)
                if now - last_report > 2.0:
                    last_report = now
                    dl.info("play  t=%.1fs/%.1fs struck=%d skipped=%d key-queue=%d "
                            "worst-lag=%.0fms blocked=%s", when / speed, total,
                            getattr(self.engine, 'struck', 0) - struck0, skipped, self._kq(),
                            worst_lag * 1000, self.blocked_reason() if send else "-")
                if now - last_prog > 0.1:
                    q.put(("progress", when / speed, total))
                    last_prog = now
            q.put(("progress", total if not self.play_stop.is_set() else 0, total))
            done = "stopped" if self.play_stop.is_set() else "finished"
            dl.info("play  %s: %d chords sent to the key engine, %d skipped, worst lag %.0f ms",
                    done, getattr(self.engine, 'struck', 0) - struck0, skipped, worst_lag * 1000)
            if skipped:
                done += f" ({skipped} note(s) skipped while paused or unfocused)"
            q.put(("log", done))
        except Exception as exc:
            dl.exception("playback crashed")
            q.put(("log", f"playback crashed: {exc} (details in the log file)"))
        finally:
            q.put(("play_ended",))

    def _party_loop(self, events, send, speed, label, color, stop):
        """Party playback. Nothing here keeps its own song clock: every pass asks
        "where is the shared timeline right now?" (party_tl + the synced clock), so a
        host pause/resume, a clock re-sync, a nudge change or coming back from a local
        pause all land on the right note by themselves. Notes that are already past
        are skipped, never played in a burst."""
        q, s = self.ui_q, self.party
        me = threading.current_thread()
        times = [when / speed for when, _ in events]
        total = times[-1] if times else 0
        i, seen, shown = 0, None, None
        skipped = jumped = 0
        last_prog = last_look = 0.0
        blocked_since = None
        sync_try = time.perf_counter()
        tl = None
        try:
            while not stop.is_set():
                tl = self.party_tl
                if tl is None or s is not self.party:
                    break
                now = time.perf_counter()
                if tl is not seen:                      # start / pause / resume from the host
                    seen = tl
                    i = bisect.bisect_left(times, tl["pos"] - 0.001)
                if tl.get("paused"):
                    if shown != "held":
                        shown = "held"
                        q.put(("countdown", "Paused for everyone" if s.host
                               else "Paused by the host"))
                        q.put(("progress", min(total, tl["pos"]), total))
                    time.sleep(0.03)
                    continue
                if s.clock.pending and not s.clock.synced:
                    if shown != "clock":                # first clock check still running:
                        shown = "clock"                 # don't guess the beat, wait for it
                        q.put(("countdown", "Syncing clock…"))
                    time.sleep(0.03)
                    continue
                pos = (tl["pos"] + (now - s.clock.perf_at(tl["at"]))
                       - self.cfg["party_nudge_ms"] / 1000)
                if pos < tl["pos"]:                     # lead-in before a start or resume
                    text = (f"{'Resuming' if tl['pos'] > 0 else 'Starting'} in "
                            f"{math.ceil(tl['pos'] - pos)}")
                    if shown != text:
                        shown = text
                        q.put(("countdown", text))
                elif shown is not None or last_prog == 0.0:
                    if shown is not None:
                        q.put(("countdown", None))
                    if last_prog == 0.0:
                        q.put(("log", f"playing {label}"))
                        dl.info("party play  %s events=%d speed=%.2f send=%s instrument=%s "
                                "clock synced=%s offset-age=%s", label, len(events), speed,
                                send, (self.party_part or {}).get("instrument"),
                                s.clock.synced, s.clock.age())
                        last_prog = now - 1
                    shown = None
                if now - last_look > 0.25:              # housekeeping, a few times a second
                    if int(now) % 3 == 0 and int(last_look) % 3 != 0:
                        dl.info("party play  pos=%.1fs/%.1fs note %d/%d skipped=%d jumped=%d "
                                "key-queue=%d paused=%s", pos, total, i, len(events), skipped,
                                jumped, self._kq(), (tl or {}).get("paused"))
                    last_look = now
                    if send and self.blocked_reason():
                        blocked_since = blocked_since or now
                    elif blocked_since:
                        away, blocked_since = now - blocked_since, None
                        if away > 5 and (s.clock.age() or 1e9) > 30:
                            s.resync_clock(light=True)  # back from a pause: re-check the clock
                            sync_try = now
                    if now - sync_try > (PARTY_RESYNC_S if s.clock.synced else 30):
                        sync_try = now
                        s.resync_clock(light=True)      # long song: keep drift in check
                if i >= len(events):
                    break
                rem = times[i] - pos
                if rem > 0:
                    time.sleep(min(rem, 0.004 if rem < 0.05 else 0.02))
                    continue
                if rem < -0.15:                         # late (joined late / re-synced): jump
                    j = max(i + 1, bisect.bisect_left(times, pos, i))
                    jumped += j - i
                    i = j
                    continue
                when, keys = events[i]
                i += 1
                blocked = False
                if send and self.blocked_reason():
                    blocked = True          # in a party the beat keeps going: skip, don't wait
                    skipped += 1
                    blocked_since = blocked_since or now
                if send and not blocked:
                    self.engine.strike([(c, sh) for _, c, sh in keys])
                q.put(("flash", [n for n, _, _ in keys], color))
                if now - last_prog > 0.1:
                    q.put(("progress", when / speed, total))
                    last_prog = now
            ended = i >= len(events) and tl is not None and not stop.is_set()
            q.put(("countdown", None))
            q.put(("progress", total if ended else 0, total))
            done = "finished" if ended else "stopped"
            notes = []
            if skipped:
                notes.append(f"{skipped} note(s) skipped while paused or unfocused")
            if jumped:
                notes.append(f"{jumped} skipped catching up")
            q.put(("log", done + (f" ({', '.join(notes)})" if notes else "")))
            dl.info("party play  %s: notes %d/%d skipped=%d jumped=%d", done, i, len(events),
                    skipped, jumped)
        except Exception as exc:
            dl.exception("party playback crashed")
            q.put(("log", f"party playback crashed: {exc} (details in the log file)"))
        finally:
            q.put(("play_ended", me))

    # ---------------------------------------------------------- mapping test
    def _fill_table(self):
        self.table.delete(*self.table.get_children())
        for n in sorted(self.layout.map):
            c, s = self.layout.map[n]
            self.table.insert("", "end", values=(n, note_label(n),
                                                 f"Shift + {c.upper()}" if s else c.upper(),
                                                 key_label(c, s)))

    def _run_test(self, kind):
        L = self.layout
        c4 = 60 if L.low <= 60 <= L.high - 12 else L.low
        if kind == "scale":
            seq, step = [c4 + i for i in (0, 2, 4, 5, 7, 9, 11, 12)], 0.45
        elif kind == "chromatic":
            seq, step = list(range(c4, c4 + 13)), 0.32
        elif kind == "blacks":
            seq, step = [n for n in sorted(L.map) if L.map[n][1]], 0.27
        elif kind == "all":
            seq, step = sorted(L.map), 0.18
        else:
            seq, step = None, 1.0
        if kind == "chord":
            events = [(i * 1.0, [(n, *L.map[n]) for n in (c4, c4 + 4, c4 + 7)]) for i in range(3)]
        else:
            events = [(i * step, [(n, *L.map[n])]) for i, n in enumerate(seq)]
        self.start_playback(events, True, 1.0, f"test: {kind}", mode="test")

    # -------------------------------------------------------- custom layouts
    def _save_custom(self):
        name = self.cp_name.get().strip()
        whites = self.cp_whites.get().strip()
        low_txt = self.cp_low.get().strip().upper()
        try:
            pc = NOTE_NAMES.index(low_txt[:-1])
            low = (int(low_txt[-1]) + 1) * 12 + pc
            Layout(whites, low)
            bad = [ch for ch in whites if ch not in SCANCODES]
            if bad:
                raise ValueError(f"unsupported key(s): {''.join(bad)} (use a-z, 0-9)")
        except Exception as exc:
            messagebox.showerror("Invalid layout", f"{exc}")
            return
        if not name or name in BUILTIN_PROFILES:
            messagebox.showerror("Invalid layout", "Pick a new name.")
            return
        cp = dict(self.cfg.get("custom_profiles") or {})
        cp[name] = {"whites": whites, "low": low}
        self.cfg["custom_profiles"] = cp
        self.profile_cb["values"] = list(self.profiles())
        self.v["profile"].set(name)
        self._save_settings()
        self.log(f"saved layout '{name}'")

    def _delete_custom(self):
        name = self.cfg["profile"]
        cp = dict(self.cfg.get("custom_profiles") or {})
        if name not in cp:
            messagebox.showinfo("Built-in", "Select a custom layout in the Game box first.")
            return
        del cp[name]
        self.cfg["custom_profiles"] = cp
        self.profile_cb["values"] = list(self.profiles())
        self.v["profile"].set(DEFAULTS["profile"])
        self._save_settings()

    def _reset_settings(self):
        if not messagebox.askyesno("Reset", "Reset every setting? Custom game layouts are kept."):
            return
        for k, var in self.v.items():
            var.set(DEFAULTS[k])
        for voice, var in getattr(self, "drum_vars", {}).items():
            var.set(ins.DEFAULT_DRUM_KEYS[voice])

    # ---------------------------------------------------------------- party
    def _party_name(self):
        return (self.cfg.get("party_name") or "").strip() or "Player"

    def party_create(self):
        self._party_open(party.new_code(), host=True)

    def party_join(self):
        code = party.clean_code(self.join_get())
        if len(code) != 6:
            self.join_err.config(text="Codes are 6 letters or digits, like K7Q-2MX.")
            return
        self.join_err.config(text="")
        self._party_open(code, host=False)

    def _party_open(self, code, host):
        self.party = party.Session(code, self._party_name(), host,
                                   lambda *a: self.ui_q.put(a),
                                   version=globals().get("APP_VERSION"),
                                   instrument=self._instrument())
        self.party_part = None
        self.party_notice = None
        self.party_tl = None
        self.party_run = None
        self.party_resyncing = False
        self.party_net = "connecting"
        self.party_clock_txt = ""
        self.party.start()
        self.log(f"{'created' if host else 'joining'} party {party.pretty_code(code)}")
        self._party_view()

    def party_leave(self):
        s = self.party
        if s is None:
            return
        if self.play_mode == "party":
            self.stop_playback()
        self.party = None
        self.party_part = None
        threading.Thread(target=s.leave, daemon=True).start()
        self.log("ended the party" if s.host else "left the party")
        self._party_view()

    def _copy_code(self):
        if not self.party:
            return
        self.clipboard_clear()
        self.clipboard_append(party.pretty_code(self.party.code))
        self.copy_btn.set_text("Copied")
        self.after(1400, lambda: self.copy_btn.set_text("Copy code"))

    def party_send(self):
        s = self.party
        if not s or not s.host:
            return
        if not self.tracks:
            self.log("load a song on the Song page first")
            self.show("song")
            return
        tr = self.cfg["file_transpose"]
        chosen = []                          # every track, with its Song-page on/off as "use"
        for t in self.tracks:
            d = {k: v for k, v in t.items() if not k.startswith("_")}
            if not ins.is_drum_track(t):
                d["notes"] = [(w, n + tr) for w, n in t["notes"]]
            d["use"] = bool(self.track_use.get(t["index"]))
            chosen.append(d)
        if not any(d["use"] for d in chosen):
            self.log("turn on at least one track on the Song page")
            return
        players = [dict(p) for p in s.players]
        for p in players:
            if not p.get("instrument"):
                p["instrument"] = self._instrument() if p["id"] == s.id else "piano"
        parts, labels = party.split_song(chosen, players, self.cfg["party_split"],
                                         self.cfg["chord_window_ms"] / 1000,
                                         include_drums=self.cfg["include_drums"])
        by_id = {p["id"]: parts[i] for i, p in enumerate(players)}
        lab_id = {p["id"]: labels[i] for i, p in enumerate(players)}
        inst_id = {p["id"]: ins.instrument_key(p["instrument"]) for p in players}
        title = os.path.splitext(os.path.basename(self.current_file))[0]
        speed = max(0.05, self.cfg["speed"])
        s.send_song(title, speed, by_id, lab_id, instruments=inst_id)
        try:
            with open(self.current_file, "rb") as fh:
                s.share_files([(os.path.basename(self.current_file), fh.read())])
        except OSError as exc:
            self.log(f"couldn't attach the .mid file: {exc}")
        self.party_part = {"title": title, "speed": speed, "notes": by_id[s.id],
                           "label": lab_id[s.id], "seq": s.song_seq,
                           "instrument": inst_id[s.id]}
        self.party_tl = None                 # a new song ends whatever was playing
        self.party_start_from = 0.0
        self.party_progress.set_mark(None)
        if self.play_mode == "party":
            self.stop_playback()
        self.log(f"sent {len(players)} part(s) of {title}")
        self._party_view()

    def party_share_library(self):
        s = self.party
        if not s:
            return
        entries = sorted(library.scan(self.cfg["midi_dir"]), key=lambda e: e["rel"].lower())
        if not entries:
            self.log("your library folder has no .mid files to share")
            return
        files = []
        for e in entries:                    # relative names keep the folders ("Pop/x.mid")
            try:
                with open(e["path"], "rb") as fh:
                    files.append((e["rel"], fh.read()))
            except OSError:
                pass
        ok, msg = s.share_files(files)
        self.log(f"sharing your library: {msg}" if ok else f"couldn't share library: {msg}")

    def _save_shared(self, who, files):
        if not files:
            return
        if not self.cfg["party_accept_files"]:
            self.log(f"{who} shared {len(files)} song(s); saving is off on the Party page")
            return
        root = self.cfg["midi_dir"] or DEFAULT_MIDI_DIR
        bad = '<>:"/\\|?*'

        def clean(part):
            return "".join("_" if ch in bad or ord(ch) < 32 else ch for ch in part).strip(" .")

        folder = clean(f"Shared from {who}") or "Shared"
        d = os.path.join(root, folder)        # created on the first new file
        have = {}                            # size -> paths already in the library
        for e in library.scan(root):
            have.setdefault(e["size"], []).append(e["path"])

        def already(data):
            for p in have.get(len(data), ()):
                try:
                    with open(p, "rb") as fh:
                        if fh.read() == data:
                            return True
                except OSError:
                    pass
            return False

        saved, same = 0, 0
        for name, data in files:
            parts = [clean(x) for x in name.replace("\\", "/").split("/")]
            parts = [x for x in parts if x and x != ".."]
            if not parts or not parts[-1].lower().endswith((".mid", ".midi")):
                continue
            if already(data):
                same += 1
                continue
            sub = os.path.join(d, *parts[:-1])
            stem, ext = os.path.splitext(parts[-1])
            try:
                os.makedirs(sub, exist_ok=True)
            except OSError as exc:
                self.log(f"couldn't save {name}: {exc}")
                continue
            for i in range(1, 100):
                path = os.path.join(sub, parts[-1] if i == 1 else f"{stem} ({i}){ext}")
                if os.path.exists(path):
                    continue
                try:
                    with open(path, "wb") as fh:
                        fh.write(data)
                    saved += 1
                    have.setdefault(len(data), []).append(path)
                except OSError as exc:
                    self.log(f"couldn't save {name}: {exc}")
                break
        self._refresh_files()
        msg = f"{who} shared {len(files)} song(s): {saved} new in your library"
        if saved:
            msg += f" (folder \"{folder}\")"
        if same:
            msg += f", {same} you already had"
        self.log(msg)

    def party_start_all(self):
        s = self.party
        if not s or not s.host:
            return
        if not self.party_part:
            self.log("send the parts first")
            return
        if s.clock.pending:
            self.log("still checking the clock, press Start together again in a moment")
            return
        if not s.clock.synced:
            self.log("no time server reachable: starting on this PC's clock, timing may be off")
        waiting = [p["name"] for p in s.players if not p.get("ready")]
        if waiting:
            self.log("no part yet (they join in when it arrives): " + ", ".join(waiting))
        self.paused = False
        pos = getattr(self, "party_start_from", 0.0) or 0.0
        self.party_tl = s.start_all(max(3, int(self.cfg["countdown"] or 0)), pos)
        if pos:
            self.log(f"starting everyone at {fmt_t(pos)}")
        self._party_begin()
        self._party_view()

    def party_stop_all(self):
        if self.party and self.party.host:
            self.party.stop_all()
            self.party_tl = None
        if self.play_mode == "party":
            self.stop_playback()
        self._party_view()

    def party_resync(self):
        """Measure the clock again and land on the right spot of the shared song."""
        s = self.party
        if not s:
            return
        self.party_resyncing = True
        self.party_notice = ("Re-syncing…", "muted")
        if not s.resync_clock():
            self.log("already checking the clock")
        s.request_state()                    # also heals a start/pause we never received
        self._party_view()

    def _party_playing(self):
        return bool(self.play_mode == "party" and self.play_thread
                    and self.play_thread.is_alive())

    def _my_seat(self):
        if not self.party:
            return 0
        for i, p in enumerate(self.party.players):
            if p["id"] == self.party.id:
                return i
        return 0

    def _party_begin(self, at=None):
        """Make sure our part is playing along the shared timeline (self.party_tl).
        The loop follows the timeline itself; this only (re)starts it when needed."""
        part, s, tl = self.party_part, self.party, self.party_tl
        if not s or not tl:
            return
        if not part or part.get("seq") != tl.get("seq"):
            self.log("the host started, but you don't have your part yet")
            return
        if self._party_playing() and self.party_run == part.get("seq"):
            return                           # already following the timeline
        events, _stats = self._build_for(part.get("instrument", "piano"), part["notes"],
                                         part.get("title"))
        if not events:
            self.log("your part is empty, sitting this one out")
            return
        late = s.position(tl) - self.cfg["party_nudge_ms"] / 1000
        if late > events[-1][0] / part["speed"]:
            self.log("that song already finished")
            return
        if late > 0.5 and not tl.get("paused"):
            self.log(f"joining the song {late:.1f}s in")
        color = ui.SEAT_COLORS[self._my_seat() % len(ui.SEAT_COLORS)]
        self.show("party")
        if self.start_playback(events, True, part["speed"], part["title"], mode="party",
                               color=color):
            self.party_run = part.get("seq")

    def _on_party(self, kind, data):
        if kind == "party_status":
            self.party_net = data[0]
            if data[0] != "connected":
                self.log(f"party relay: {data[0]}")
        elif kind == "party_clock":
            ok, err = data
            self.party_clock_txt = (f"Clock synced, within {max(1, round(err * 1000))} ms" if ok
                                    else "Couldn't reach a time server. Using this PC's clock")
            if not ok:
                self.log("time servers unreachable: sync Windows time (Settings > Time > "
                         "Sync now) so you start with everyone")
            if self.party_resyncing:
                self.party_resyncing = False
                self.party_notice = None
                if ok:
                    self.log(f"re-synced: clock within {max(1, round(err * 1000))} ms")
                tl = self.party_tl
                if tl and not self._party_playing():
                    self._party_begin()          # not playing (panic, missed start): jump in
        elif kind == "party_view":
            pass                                 # just redraw
        elif kind == "party_rejoin":
            if self.party_tl and self.party_part and not self._party_playing():
                self.log("joining back in on the beat")
                self._party_begin()
        elif kind == "party_assign":
            inst = data[0]
            self.log(f"the host put you on {ins.instrument_name(inst)}")
            if hasattr(self, "instr_name"):
                self.instr_name.set(ins.instrument_name(inst))   # -> _instrument_changed
            elif getattr(self, "v", None):
                self.v["instrument"].set(inst)
        elif kind == "party_song":
            if self.play_mode == "party" and self.party_run != data[0].get("seq"):
                self.stop_playback()             # a new song replaces the one playing
            self.party_part = data[0]
            self.party_notice = None
            self.log(f"got your part of {data[0]['title']}: {data[0]['label']}")
            if self.party_tl and self.party and not self.party.host:
                self._party_begin()              # the start beat us here: jump in late
        elif kind == "party_error":
            self.party_notice = (data[0], "bad")
            self.log(data[0])
        elif kind == "party_progress":
            self.party_notice = (data[0], "muted")
        elif kind == "party_files":
            self._save_shared(*data)
        elif kind == "party_timeline":
            tl, was = data[0], self.party_tl
            if self.party and self.party.host:
                tl = self.party.timeline         # the host's own copy is the truth
            self.party_tl = tl
            if tl is None:
                if self.play_mode == "party":
                    self.stop_playback()
                    self.log("the host stopped the song")
            elif tl.get("paused"):
                self.log(f"the host paused at {fmt_t(tl['pos'])}")
                self._party_begin()
            elif self.paused and tl["pos"] > 0 and not self._party_playing():
                self.paused = False              # a panic/pause stopped this PC: rejoin
                self.log("the host resumed: joining back in on the beat")
                self._party_begin()
            else:
                if was and was.get("paused"):
                    self.log("the host resumed")
                self._party_begin()
        elif kind == "party_closed":
            self.log(data[0])
            if self.play_mode == "party":
                self.stop_playback()
            if self.party:
                self.party.relay.close()
            self.party = None
            self.party_part = None
            self.party_tl = None
        self._party_view()

    def _party_view(self):
        if not hasattr(self, "party_room"):
            return
        s = self.party
        badge = self.nav.get("party") if hasattr(self, "nav") else None
        if s is None:
            self.host_actions.pack_forget()
            self.party_room.pack_forget()
            self.party_lobby.pack(fill="both", expand=True)
            if badge:
                badge.badge = ""
                badge.draw()
            return
        self.party_lobby.pack_forget()
        self.party_room.pack(fill="both", expand=True)
        if badge:
            badge.badge = str(max(1, len(s.players)))
            badge.draw()
        self.code_lbl.config(text=party.pretty_code(s.code))
        self.leave_btn.set_text("End party" if s.host else "Leave party")
        net = self.party_net
        self.net_dot.set("ok" if net == "connected" else "warn")
        self.net_lbl.config(text={"connected": "Connected", "connecting": "Connecting"}.get(
            net, net[:1].upper() + net[1:]))
        self.clock_lbl.config(text=self.party_clock_txt or "Syncing clock…")

        self.players_tv.delete(*self.players_tv.get_children())
        odd = []                             # players on a different app version
        for i, p in enumerate(s.players):
            you = p["id"] == s.id
            host = p["id"] == (s.host_id or "")
            if p.get("ready") or (you and self.party_part):
                status = "Ready"
            elif p.get("part"):
                status = "Getting part"
            else:
                status = "Joined"
            tags = [t for t, on in (("you", you), ("host", host)) if on]
            name = p["name"] + (f"  ({', '.join(tags)})" if tags else "")
            ver = p.get("ver") or ""
            if ver and s.version and ver != s.version and not you:
                name += f"  v{ver}"
                odd.append(p["name"])
                if getattr(self, "updater", None) and self.cfg.get("auto_update", True):
                    self.updater.check_soon_for(ver)
            self.players_tv.insert("", "end", iid="p:" + p["id"],
                                   image=self.seat_imgs[i % len(self.seat_imgs)],
                                   values=(name, status,
                                           str(p.get("instrument") or "piano").capitalize(),
                                           p.get("part") or "", p.get("notes") or ""))
        if not s.players:
            self.players_tv.insert("", "end", values=("Connecting…", "", "", "", ""))
        n = len(s.players)
        self.players_meta.config(text=f"{n} in the party" if n else "")

        if s.host:
            self.host_box.pack(fill="x", side="top", before=self.me_box)
            self.host_actions.pack(side="right")
            title = (os.path.splitext(os.path.basename(self.current_file))[0]
                     if self.current_file else "Load one on the Song page")
            self.party_song_lbl.config(text=title, fg=T["fg2"] if self.current_file else T["faint"])
            self.send_btn.set_enabled(bool(self.tracks) and n >= 1)
            self.start_btn.set_enabled(bool(self.party_part))
            held = bool(s.timeline and s.timeline.get("paused"))
            self.pause_all_btn.set_text("Resume all" if held else "Pause all")
            self.pause_all_btn.set_enabled(bool(s.timeline) and self._party_playing())
        else:
            self.host_box.pack_forget()
            self.host_actions.pack_forget()
        note = self.party_notice
        if not note and odd:
            note = (f"{', '.join(odd)} {'is' if len(odd) == 1 else 'are'} on a different "
                    f"Piano Studio version than you (v{s.version}). Update so everyone "
                    "matches.", "warn")
        self.party_notice_lbl.config(text=note[0] if note else "",
                                     fg=T[note[1]] if note else T["muted"])
        part = self.party_part
        self.my_part_lbl.config(text=f"{part['label']}" if part else
                                ("Waiting for the host" if not s.host else "Send parts first"),
                                fg=T["fg2"] if part else T["faint"])

    def _close(self):
        self.play_stop.set()
        self.live_stop.set()
        self.engine.flush()
        self.engine.stop()
        release_modifiers()
        self._save_settings()
        if self.party:
            s = self.party
            self.party = None
            try:
                s.leave()
            except Exception:
                pass
        self.destroy()


def fmt_t(sec):
    sec = max(0, int(sec))
    return f"{sec // 60}:{sec % 60:02d}"


if __name__ == "__main__":
    ui.enable_dpi_awareness()
    App().mainloop()
