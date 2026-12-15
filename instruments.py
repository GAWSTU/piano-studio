"""
Instruments for Piano Studio: piano, drum kit and trumpet.

Jujutsu Shenanigans (JJS) has three playable instruments:
  * Piano   - VirtualPiano 61-key layout (C2-C7), Shift for black keys.
  * Trumpet - the same 61-key layout as the piano, but it plays ONE note at a
              time, so a part is reduced to a single melody line.
  * Drums   - eight pads on plain lowercase letters (no Shift):

                 H (crash)      W (high tom)    S (mid tom)     K (ride)
                 J (hi-hat)  A (snare)                  D (floor tom)
                                     C (kick)

The drum mapping below is a best guess from a screenshot; every voice's key can
be changed in Settings (cfg["drum_keys"]).

Also here: classify_track() guesses what a MIDI track is (drums, melody, bass,
...) and build_events_for() turns notes into keystroke events for any of the
instruments. Pure logic, standard library only (no Tk), so it can be tested
headless.
"""

import math
import re

INSTRUMENTS = {
    "piano": {"name": "Piano", "mono": False},
    "drums": {"name": "Drums", "mono": False},
    "trumpet": {"name": "Trumpet", "mono": True},
}
INSTRUMENT_KEYS = list(INSTRUMENTS)
INSTRUMENT_NAMES = [v["name"] for v in INSTRUMENTS.values()]


def instrument_name(key):
    return INSTRUMENTS.get(key, INSTRUMENTS["piano"])["name"]


def instrument_key(name_or_key):
    s = (name_or_key or "").strip().lower()
    for k, v in INSTRUMENTS.items():
        if s in (k, v["name"].lower()):
            return k
    return "piano"


# =============================================================================
# Drum kit
# =============================================================================

DRUM_VOICES = ["kick", "snare", "hihat", "crash", "ride", "tom_high", "tom_mid", "tom_floor"]
DRUM_VOICE_NAMES = {
    "kick": "Kick", "snare": "Snare", "hihat": "Hi-hat", "crash": "Crash",
    "ride": "Ride", "tom_high": "High tom", "tom_mid": "Mid tom", "tom_floor": "Floor tom",
}
DEFAULT_DRUM_KEYS = {
    "kick": "c", "snare": "a", "hihat": "j", "crash": "h",
    "ride": "k", "tom_high": "w", "tom_mid": "s", "tom_floor": "d",
}
# The GM note a voice is "written" as (used when a non-GM drum track is
# normalised, e.g. a track called "Kick" that plays C4 over and over).
DRUM_VOICE_NOTE = {
    "kick": 36, "snare": 38, "hihat": 42, "crash": 49,
    "ride": 51, "tom_high": 50, "tom_mid": 47, "tom_floor": 41,
}

# General MIDI percussion (channel 10) -> kit voice. None / missing = dropped.
# Online Sequencer kits ("2023 Drum Kit", "EDM Kit") also use notes 27-34 for
# their own extra sounds; those have no GM meaning we can rely on, so they drop.
#   note  GM sound                -> voice
GM_DRUMS = {
    25: "snare",       # Snare roll (GS)
    26: "snare",       # Finger snap (GS)
    27: None,          # High Q
    28: "snare",       # Slap
    29: None, 30: None,  # Scratch push / pull
    31: "snare",       # Sticks
    32: None, 33: None, 34: None,  # Square click, metronome click / bell
    35: "kick",        # Acoustic bass drum
    36: "kick",        # Bass drum 1
    37: "snare",       # Side stick
    38: "snare",       # Acoustic snare
    39: "snare",       # Hand clap
    40: "snare",       # Electric snare
    41: "tom_floor",   # Low floor tom
    42: "hihat",       # Closed hi-hat
    43: "tom_floor",   # High floor tom
    44: "hihat",       # Pedal hi-hat
    45: "tom_mid",     # Low tom
    46: "hihat",       # Open hi-hat
    47: "tom_mid",     # Low-mid tom
    48: "tom_high",    # Hi-mid tom
    49: "crash",       # Crash cymbal 1
    50: "tom_high",    # High tom
    51: "ride",        # Ride cymbal 1
    52: "crash",       # Chinese cymbal
    53: "ride",        # Ride bell
    54: "hihat",       # Tambourine
    55: "crash",       # Splash cymbal
    56: "hihat",       # Cowbell
    57: "crash",       # Crash cymbal 2
    58: None,          # Vibraslap
    59: "ride",        # Ride cymbal 2
    60: "tom_high",    # Hi bongo
    61: "tom_mid",     # Low bongo
    62: "tom_high",    # Mute hi conga
    63: "tom_mid",     # Open hi conga
    64: "tom_floor",   # Low conga
    65: "tom_high",    # High timbale
    66: "tom_mid",     # Low timbale
    67: "ride",        # High agogo
    68: "ride",        # Low agogo
    69: "hihat",       # Cabasa
    70: "hihat",       # Maracas
    71: None, 72: None,  # Short / long whistle
    73: "hihat",       # Short guiro
    74: None,          # Long guiro
    75: "hihat",       # Claves
    76: "hihat",       # Hi wood block
    77: "hihat",       # Low wood block
    78: None, 79: None,  # Mute / open cuica
    80: "ride",        # Mute triangle
    81: "ride",        # Open triangle
    82: "hihat",       # Shaker (GS)
    86: "tom_floor",   # Mute surdo (GS)
    87: "tom_floor",   # Open surdo (GS)
}

# Track-name words that mean "this whole track is one drum voice" (for drum
# sounds that were sequenced on a normal channel, e.g. a "Kick" sample on C4).
_VOICE_WORDS = [
    ("kick", r"kick|bass ?drum|\bbd\b|808 ?kick"),
    ("snare", r"snare|clap|rim"),
    ("hihat", r"hi-?hat|\bhh\b|\bhat|shaker|tamb"),
    ("crash", r"crash|cymbal|splash|china"),
    ("ride", r"\bride"),
    ("tom_floor", r"floor ?tom"),
    ("tom_high", r"high ?tom|hi ?tom"),
    ("tom_mid", r"\btoms?\b"),
]
_DRUMMY = re.compile(r"drum|perc|kick|snare|hi-?hat|\bhats?\b|cymbal|crash|\bride\b|\btoms?\b|"
                     r"clap|\bkit\b|808 ?kick|\bbd\b|\bsd\b|\bhh\b|shaker|tambourine", re.I)
_PITCHED_DRUM = re.compile(r"steel ?drum|guitar|bass(?! ?drum)|piano|synth", re.I)


def drum_voice(note):
    """GM percussion note -> voice name or None."""
    return GM_DRUMS.get(int(note))


def voice_from_name(name):
    low = (name or "").lower()
    for voice, pat in _VOICE_WORDS:
        if re.search(pat, low):
            return voice
    return None


def drum_keys(cfg):
    """cfg["drum_keys"] merged over the defaults; keys are single lowercase chars."""
    out = dict(DEFAULT_DRUM_KEYS)
    got = (cfg or {}).get("drum_keys") or {}
    for v in DRUM_VOICES:
        k = str(got.get(v, "") or "").strip().lower()[:1]
        if k:
            out[v] = k
    return out


def drum_key(note, cfg):
    """GM note -> key char for the drum kit, or None if that sound is dropped."""
    v = drum_voice(note)
    return drum_keys(cfg)[v] if v else None


def drum_table():
    """[(gm_note, voice)] for display / docs."""
    return sorted((n, v) for n, v in GM_DRUMS.items())


# =============================================================================
# Track analysis
# =============================================================================

ROLES = ["drums", "melody/lead", "brass", "bass", "chords/accomp", "piano"]

_KW = [
    ("brass", r"trumpet|brass|horn|trombone|tuba|cornet|flugel|sax"),
    ("bass", r"\bbass|\blh\b|left ?hand|\bbas\b"),
    ("melody/lead", r"melody|melodie|\blead|\bld\b|vocal|voice|\bvox|\bsolo|\brh\b|right ?hand|"
                    r"flute|piccolo|ocarina|whistle|recorder|clarinet|oboe|violin|fiddle"),
    ("piano", r"piano|keys|rhodes|\bep\b|klavier|clav"),
    ("chords/accomp", r"chord|pad|strings|ensemble|choir|organ|guitar|gtr|harp|accomp|"
                      r"arp|pluck|pizz|comp\b"),
]


def _notes3(notes, ends=None):
    """Normalise to sorted [(t, n, end)]."""
    out = []
    for i, x in enumerate(notes):
        if len(x) >= 3:
            out.append((x[0], x[1], x[2]))
        else:
            e = ends[i] if ends is not None and i < len(ends) else None
            out.append((x[0], x[1], e))
    out.sort(key=lambda x: (x[0], -x[1]))
    return out


def track_stats(track, window=0.03):
    """Numbers that describe a track. Cached on the track dict."""
    st = track.get("_stats")
    if st is not None:
        return st
    rows = _notes3(track["notes"], track.get("ends"))
    n = len(rows)
    if not n:
        st = {"n": 0, "mean": 60, "low": 60, "high": 60, "poly": 0.0, "density": 0.0,
              "span": 0.0, "distinct": 0, "first": 0.0, "last": 0.0}
        track["_stats"] = st
        return st
    pitches = [r[1] for r in rows]
    first, last = rows[0][0], rows[-1][0]
    span = max(0.001, last - first)
    # polyphony: share of notes that start inside a chord or under a still-sounding note
    # polyphony: share of notes that are part of a real chord (octave doublings
    # don't count) or that start under a note from an earlier onset still held
    groups = []
    for t, p, e in rows:
        if groups and t - groups[-1][0] <= window:
            groups[-1][1].append((p, e))
        else:
            groups.append((t, [(p, e)]))
    chordy, overlap, sound_until = 0, 0, -1.0
    for t, g in groups:
        if len({p % 12 for p, _ in g}) > 1:
            chordy += len(g)
        if sound_until - t > 0.08:
            overlap += len(g)
        for _p, e in g:
            if e is not None:
                sound_until = max(sound_until, e)
    chord_frac = chordy / n
    poly_frac = max(chord_frac, 0.7 * overlap / n)
    st = {
        "n": n,
        "mean": sum(pitches) / n,
        "low": min(pitches),
        "high": max(pitches),
        "poly": poly_frac,
        "chord": chord_frac,
        "density": n / span,
        "span": span,
        "distinct": len(set(pitches)),
        "first": first,
        "last": last,
    }
    track["_stats"] = st
    return st


def _name_role(name):
    low = (name or "").lower()
    for role, pat in _KW:
        if re.search(pat, low):
            return role
    return None


def is_drum_track(track):
    """Channel 10, or a track whose name says it is a drum sound and that plays
    only a few fixed pitches (e.g. a "Kick" sample on a normal channel)."""
    if track.get("drums"):
        return True
    name = track.get("name") or ""
    if not _DRUMMY.search(name) or _PITCHED_DRUM.search(name):
        return False
    st = track_stats(track)
    return st["distinct"] <= 4 or st["high"] - st["low"] <= 7


def _program_role(prog, st):
    if prog is None:
        return None
    fam = prog // 8
    mono = st["poly"] < 0.25
    if fam == 0:
        return "piano"
    if fam == 4:
        return "bass"
    if fam == 7:
        return "brass"
    if fam in (8, 9, 10):            # reed, pipe, synth lead
        return "melody/lead" if mono or fam == 10 else "chords/accomp"
    if fam in (1, 5, 13, 14):        # chromatic perc, strings, ethnic, percussive
        return "melody/lead" if mono and st["mean"] >= 57 else "chords/accomp"
    if fam == 3:                     # guitar
        return "melody/lead" if mono and st["mean"] >= 62 else "chords/accomp"
    return "chords/accomp"           # organ, ensemble, pads, fx


def classify_track(track):
    """Guess a track's role. Returns one of ROLES. Cached on the track dict."""
    role = track.get("_role")
    if role:
        return role
    st = track_stats(track)
    if is_drum_track(track):
        role = "drums"
    else:
        name = track.get("name") or ""
        role = _name_role(name)
        if role == "bass" and st["mean"] > 57 and not re.search(r"\blh\b|left", name.lower()):
            role = None                       # "Synth Bass" playing up high: not a bass line
        if role == "bass" and re.search(r"\blh\b|left", name.lower()) and st["mean"] >= 52:
            role = "chords/accomp"
        if role == "melody/lead" and st["poly"] >= 0.45:
            role = "chords/accomp" if st["high"] - st["low"] < 24 else "piano"
        if role == "brass" and st["poly"] >= 0.6:
            role = "chords/accomp"
        if role in ("chords/accomp", "piano") and st["poly"] < 0.1 and st["mean"] >= 62 \
                and st["n"] >= 16:
            role = "melody/lead"          # a one-note-at-a-time line up high is a melody
        if role is None:
            prog = track.get("program")
            # every-track-is-program-0 exports (FL Studio etc.) say nothing; ignore 0
            # unless the stats agree it is piano-like
            if prog == 0 and st["poly"] < 0.3:
                prog = None
            role = _program_role(prog, st)
            if role == "bass" and st["mean"] > 57:
                role = None
        if role is None:
            if st["poly"] >= 0.3:
                role = "piano" if st["high"] - st["low"] >= 24 else "chords/accomp"
            elif st["mean"] < 50:
                role = "bass"
            elif st["mean"] >= 58:
                role = "melody/lead"
            else:
                role = "chords/accomp"
    track["_role"] = role
    return role


def drum_notes(track):
    """A drum track's notes as GM percussion. Tracks that are one drum sound on
    a normal channel (named "Kick", "Snare" ...) are rewritten to that voice."""
    if track.get("drums"):
        return list(track["notes"])
    v = voice_from_name(track.get("name"))
    if v:
        g = DRUM_VOICE_NOTE[v]
        return [(t, g) for t, _ in track["notes"]]
    return [(t, n) for t, n in track["notes"] if drum_voice(n)]


def trumpet_score(track, song_len=None, ref_n=None):
    """How good a track is as the trumpet line (higher = better).
    song_len: length of the song (rewards lines that last the whole song);
    ref_n: note count of the busiest candidate (rewards substantial lines)."""
    st = track_stats(track)
    if st["n"] < 4:
        return -99
    role = classify_track(track)
    s = {"brass": 3.0, "melody/lead": 2.6, "piano": 0.3, "chords/accomp": 0.0,
         "bass": -3.0, "drums": -99}[role]
    if re.search(r"trumpet|cornet|flugel", (track.get("name") or "").lower()):
        s += 1.5
    s += (1 - min(1.0, st["poly"])) * 2.0
    s -= abs(st["mean"] - 70) / 12
    if song_len:
        s += 1.5 * min(1.0, (st["last"] - st["first"]) / song_len)
    if ref_n:
        s += 2.0 * min(1.0, st["n"] / (0.5 * ref_n))
    else:
        s += min(1.5, math.log10(st["n"]))
    return s


def rank_trumpet_tracks(tracks):
    """Tracks that could be the trumpet line, best first (no drums, no bass)."""
    pool = [t for t in tracks if t.get("notes") and not is_drum_track(t)]
    if not pool:
        return []
    song_len = max(t["notes"][-1][0] for t in pool) or None
    ref_n = max((track_stats(t)["n"] for t in pool
                 if classify_track(t) in ("melody/lead", "brass")), default=0) or None
    score = {id(t): trumpet_score(t, song_len, ref_n) for t in pool}
    return [t for t in sorted(pool, key=lambda t: -score[id(t)])
            if score[id(t)] > -50 and classify_track(t) != "bass"]


# =============================================================================
# Monophonic reduction (trumpet)
# =============================================================================

def skyline(notes, ends=None, window=0.03, hold_tol=0.05):
    """Reduce notes to one line: the top note of every chord, and nothing that
    starts underneath a higher note that is still being held.
    notes: [(t, n)] or [(t, n, end)]  ->  [(t, n)]"""
    rows = _notes3(notes, ends)
    out, held_p, held_e = [], None, -1.0
    i = 0
    while i < len(rows):
        t0 = rows[i][0]
        j = i
        top = rows[i]
        while j < len(rows) and rows[j][0] - t0 <= window:
            if rows[j][1] > top[1]:
                top = rows[j]
            j += 1
        i = j
        _t, p, e = top
        t = t0                            # the chord's time, so the line stays one note at a time
        if held_p is not None and held_e - t > hold_tol and p < held_p:
            continue                      # an accompaniment note under the held melody
        out.append((t, p))
        held_p, held_e = p, (e if e is not None else t)
    return out


# =============================================================================
# Notes -> keystroke events
# =============================================================================

DRUM_EVENT_NOTE = 1000   # drum events carry 1000 + voice index (never a piano key)


def _group(notes, window):
    groups = []
    for x in sorted(notes, key=lambda x: (x[0], x[1])):
        when, n = x[0], x[1]
        if groups and when - groups[-1][0] <= window:
            groups[-1][1].append(n)
        else:
            groups.append((when, [n]))
    return groups


def build_drum_events(notes, cfg, window=0.03):
    keys = drum_keys(cfg)
    events, dropped = [], 0
    for when, pitches in _group(notes, window):
        out, seen = [], set()
        for n in pitches:
            v = drum_voice(n)
            if not v:
                dropped += 1
                continue
            c = keys[v]
            if c in seen:
                continue
            seen.add(c)
            out.append((DRUM_EVENT_NOTE + DRUM_VOICES.index(v), c, False))
        if out:
            events.append((when, out))
    return events, {"folded": 0, "dropped": dropped, "thinned": 0}


def _build_piano_events(notes, layout, fold, max_chord, window):
    """Same as piano_studio.build_events (kept here so this module has no Tk import)."""
    events, folded, dropped, thinned = [], 0, 0, 0
    for when, pitches in _group(notes, window):
        if max_chord and len(pitches) > max_chord:
            o = sorted(pitches)
            keep = [o[-1]] if max_chord == 1 else [o[0]] + o[-(max_chord - 1):]
            thinned += len(pitches) - len(keep)
            pitches = keep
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


def build_events_for(instrument, notes, cfg, layout, piano_builder=None):
    """[(t, note)] (or [(t, note, end)]) -> ([(t, [(note, char, shift)])], stats)

    piano   : the normal piano mapping (fold / max chord / chord window from cfg)
    trumpet : piano layout, one note at a time (melody line kept)
    drums   : GM percussion -> the drum pad keys from cfg["drum_keys"]
    piano_builder: optional build_events(notes, layout, fold, max_chord, window)
                   from piano_studio, so piano output stays identical to the app's.
    """
    cfg = cfg or {}
    build = piano_builder or _build_piano_events
    window = cfg.get("chord_window_ms", 30) / 1000
    fold = cfg.get("fold", True)
    instrument = instrument_key(instrument)
    if instrument == "drums":
        return build_drum_events(notes, cfg, window)
    if instrument == "trumpet":
        before = len(notes)
        line = skyline(notes, window=window)
        ev, st = build(line, layout, fold, 1, window)
        st["thinned"] += before - len(line)
        return ev, st
    return build([(x[0], x[1]) for x in notes], layout, fold, cfg.get("max_chord", 0), window)
