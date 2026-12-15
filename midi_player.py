#!/usr/bin/env python3
"""
midi_player.py - Play a .mid file into the Gakuran (Roblox) piano as keystrokes.

    python midi_player.py --list                      # your MIDI folder
    python midi_player.py "Creep" --tracks            # what's inside the file
    python midi_player.py "Creep" --analyze           # stats, sends nothing
    python midi_player.py "Creep" --track 1,2         # pick tracks
    python midi_player.py "Creep" --dry-run           # print keys in time
    python midi_player.py "Creep"                     # the real thing
    python midi_player.py "Creep" --sheet creep.txt   # export a text sheet

Fitting the music to the game's 61 keys:
    --transpose N     shift by N semitones (--analyze suggests a good value)
    --max-chord N     thin chords to N notes, keeping bass + melody
    --speed 0.8       play slower so keystrokes can keep up

Press Esc at any time to stop.

Requires:  pip install mido pygame
"""

import argparse
import bisect
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gakuran_midi as g

DEFAULT_MIDI_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "Projects", "MIDI")

CHORD_WINDOW = 0.03      # notes within 30ms of each other count as one chord
DRUM_CHANNEL = 9         # MIDI channel 10, 0-indexed. Percussion, not pitches.

GM_FAMILIES = [
    "Piano", "Chromatic Perc.", "Organ", "Guitar", "Bass", "Strings",
    "Ensemble", "Brass", "Reed", "Pipe", "Synth Lead", "Synth Pad",
    "Synth FX", "Ethnic", "Percussive", "Sound FX",
]


# ----------------------------------------------------------------------------
# Reading the file
# ----------------------------------------------------------------------------

def _tempo_map(mid):
    """[(tick, microseconds_per_beat)] covering the whole file, sorted."""
    changes = []
    for track in mid.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                changes.append((tick, msg.tempo))
    changes.sort(key=lambda x: x[0])

    tempo_map = [(0, 500000)]                 # MIDI default: 120bpm
    for tick, tempo in changes:
        if tick == 0:
            tempo_map[0] = (0, tempo)
        elif tick > tempo_map[-1][0]:
            tempo_map.append((tick, tempo))
    return tempo_map


def _tick_converter(tempo_map, ticks_per_beat):
    """Build tick -> seconds, honouring every tempo change in the file."""
    cumulative = [0.0]
    for i in range(1, len(tempo_map)):
        prev_tick, prev_tempo = tempo_map[i - 1]
        tick = tempo_map[i][0]
        cumulative.append(
            cumulative[-1] + (tick - prev_tick) * prev_tempo / 1e6 / ticks_per_beat
        )
    boundaries = [t for t, _ in tempo_map]

    def convert(tick):
        i = max(0, bisect.bisect_right(boundaries, tick) - 1)
        base_tick, tempo = tempo_map[i]
        return cumulative[i] + (tick - base_tick) * tempo / 1e6 / ticks_per_beat

    return convert


def read_tracks(path):
    """Return a list of track dicts, each with absolute-time notes."""
    import mido

    mid = mido.MidiFile(path, clip=True)   # tolerate out-of-spec bytes (>127)
    convert = _tick_converter(_tempo_map(mid), mid.ticks_per_beat)

    tracks = []
    for index, track in enumerate(mid.tracks):
        tick = 0
        name = ""
        notes = []
        channels = set()
        programs = {}

        for msg in track:
            tick += msg.time
            if msg.type == "track_name" and not name:
                name = msg.name.strip()
            elif msg.type == "program_change":
                programs.setdefault(msg.channel, msg.program)
            elif msg.type == "note_on" and msg.velocity > 0:
                channels.add(msg.channel)
                notes.append((convert(tick), msg.note, msg.channel))

        if not notes:
            continue

        pitches = [n for _, n, _ in notes]
        drums = channels == {DRUM_CHANNEL}
        program = next((programs[c] for c in sorted(channels) if c in programs), None)

        tracks.append({
            "index": index,
            "name": name or f"track {index}",
            "notes": notes,
            "channels": sorted(channels),
            "low": min(pitches),
            "high": max(pitches),
            "drums": drums,
            "instrument": "Drum kit" if drums else
                          (GM_FAMILIES[program // 8] if program is not None else "?"),
        })

    return tracks


def collect_notes(tracks, selected=None, include_drums=False, transpose=0):
    """Flatten chosen tracks into a single time-ordered [(seconds, note)] list."""
    notes = []
    for track in tracks:
        if selected is not None and track["index"] not in selected:
            continue
        if track["drums"] and not include_drums:
            continue
        for when, note, _channel in track["notes"]:
            notes.append((when, note + transpose))
    notes.sort(key=lambda x: x[0])
    return notes


# ----------------------------------------------------------------------------
# Turning notes into keystrokes
# ----------------------------------------------------------------------------

def thin_chord(pitches, limit):
    """Reduce a chord to `limit` notes, keeping the bass and the top voices.

    Inner voices are what a pianist drops first when simplifying, and they're
    also what the ear misses least.
    """
    if limit <= 0 or len(pitches) <= limit:
        return pitches
    ordered = sorted(pitches)
    if limit == 1:
        return [ordered[-1]]
    return [ordered[0]] + ordered[-(limit - 1):]


def to_events(notes, max_chord=0):
    """[(time, [(char, shift), ...])] plus counts of folded/dropped/thinned notes."""
    groups = []
    for when, note in notes:
        if groups and when - groups[-1][0] <= CHORD_WINDOW:
            groups[-1][1].append(note)
        else:
            groups.append((when, [note]))

    events = []
    folded = dropped = thinned = 0

    for when, pitches in groups:
        if max_chord:
            before = len(pitches)
            pitches = thin_chord(pitches, max_chord)
            thinned += before - len(pitches)

        keys = []
        for note in pitches:
            fit = g.fold_into_range(note)
            if fit is None:
                dropped += 1
                continue
            if fit != note:
                folded += 1
            key = g.NOTE_MAP[fit]
            if key not in keys:
                keys.append(key)
        if keys:
            events.append((when, keys))

    return events, folded, dropped, thinned


def best_transpose(pitches):
    """Shift that leaves fewest notes outside C2-C7, preferring whole octaves."""
    options = []
    for shift in range(-36, 37):
        outside = sum(1 for p in pitches
                      if not (g.LOW_NOTE <= p + shift <= g.HIGH_NOTE))
        options.append((outside, 0 if shift % 12 == 0 else 1, abs(shift), shift))
    options.sort()
    return options[0][3], options[0][0]


# ----------------------------------------------------------------------------
# Reporting
# ----------------------------------------------------------------------------

def note_label(n):
    return f"{g.NOTE_NAMES[n % 12]}{n // 12 - 1}"


def show_tracks(tracks, path):
    print(f"\n{os.path.basename(path)} - {len(tracks)} track(s) with notes\n")
    print(f"  {'#':>2}  {'name':<24} {'notes':>6}  {'range':<11} {'ch':<7} instrument")
    print(f"  {'-'*2}  {'-'*24} {'-'*6}  {'-'*11} {'-'*7} {'-'*16}")
    for t in tracks:
        rng = f"{note_label(t['low'])}-{note_label(t['high'])}"
        chans = ",".join(str(c + 1) for c in t["channels"])
        tag = "  (drums, excluded by default)" if t["drums"] else ""
        print(f"  {t['index']:>2}  {t['name'][:24]:<24} {len(t['notes']):>6}  "
              f"{rng:<11} {chans:<7} {t['instrument']}{tag}")
    print("\n  --track 1,2   to pick specific tracks")
    print("  --drums       to include percussion tracks")


def analyze(path, tracks, args):
    selected = parse_selection(args.track)
    notes = collect_notes(tracks, selected, args.drums, args.transpose)
    if not notes:
        print("No notes selected. Check --tracks / --track.")
        return None

    events, folded, dropped, thinned = to_events(notes, args.max_chord)
    raw = [n for _, n in notes]
    duration = notes[-1][0] / args.speed
    per_event = args.tap + args.gap + 2 * g.SHIFT_SETTLE_MS
    widest = max(len(k) for _, k in events)

    used = [t for t in tracks
            if (selected is None or t["index"] in selected)
            and (args.drums or not t["drums"])]

    print(f"\n{os.path.basename(path)}")
    print(f"  tracks used      {', '.join(str(t['index']) for t in used)}"
          f"  ({len(tracks)} available - see --tracks)")
    print(f"  notes            {len(notes)}")
    print(f"  events (chords)  {len(events)}")
    print(f"  duration         {duration:.1f}s at {args.speed}x")
    print(f"  range            {note_label(min(raw))} to {note_label(max(raw))}"
          f"  (game covers C2 to C7)")
    if thinned:
        print(f"  thinned          {thinned} note(s) cut by --max-chord {args.max_chord}")
    if folded:
        print(f"  folded octaves   {folded} note(s) shifted to fit")
    if dropped:
        print(f"  dropped          {dropped} note(s) couldn't fit at all")
    print(f"  widest chord     {widest} notes  (~{widest * per_event}ms to type)")

    # Suggest a transpose only if it would actually help.
    original = [n - args.transpose for n in raw]
    shift, outside = best_transpose(original)
    if folded and shift != args.transpose:
        kind = "keeps the original key" if shift % 12 == 0 else "changes key"
        print(f"\n  better fit: --transpose {shift}"
              f"  ->  {outside} note(s) outside range instead of {folded}"
              f"  ({kind})")

    behind = 0
    worst = 0.0
    for i in range(len(events) - 1):
        cost = len(events[i][1]) * per_event / 1000.0
        gap = (events[i + 1][0] - events[i][0]) / args.speed
        if cost > gap:
            behind += 1
            worst = max(worst, cost - gap)

    if behind:
        pct = 100 * behind / max(1, len(events) - 1)
        print(f"\n  ! {behind} of {len(events)} events ({pct:.0f}%) arrive faster than")
        print(f"    keystrokes can be typed. Worst single overrun: {worst * 1000:.0f}ms.")
        hints = []
        if widest > 5:
            hints.append("--max-chord 4")
        hints.append("--speed 0.8")
        hints.append("--tap 4 --gap 1")
        print(f"    Try: {'  or  '.join(hints)}")
    else:
        print("\n  timing looks comfortable")

    return events


# ----------------------------------------------------------------------------
# Sheet export
# ----------------------------------------------------------------------------

# Shift+digit gives a symbol, not an uppercase digit, and that symbol is what
# the in-game key labels show (C#2 is '!', not '1').
SHIFTED = {"1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
           "6": "^", "7": "&", "8": "*", "9": "(", "0": ")"}


def shifted(char):
    return SHIFTED.get(char, char.upper())


def write_sheet(events, out_path):
    tokens = []
    prev = None
    for when, keys in events:
        if prev is not None:
            gap = when - prev
            if gap > 1.0:
                tokens.append("\n\n")
            elif gap > 0.45:
                tokens.append("  ")
        chars = [shifted(c) if sh else c for c, sh in keys]
        tokens.append(f"[{''.join(chars)}]" if len(chars) > 1 else chars[0])
        prev = when

    text = " ".join(tokens).replace(" \n\n ", "\n\n").replace("  ", " ")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(text.strip() + "\n")
    print(f"\nSheet written to {out_path}  ({len(events)} events)")


# ----------------------------------------------------------------------------
# Playback
# ----------------------------------------------------------------------------

class EscWatcher(threading.Thread):
    daemon = True

    def __init__(self, flag):
        super().__init__()
        self.flag = flag

    def run(self):
        while not self.flag["stop"]:
            if g._user32 and g._user32.GetAsyncKeyState(0x1B) & 0x8000:
                self.flag["stop"] = True
                return
            time.sleep(0.03)


def play(events, args):
    flag = {"stop": False}
    worker = None
    total = sum(len(k) for _, k in events)

    if not args.dry_run:
        g.TAP_MS = args.tap
        g.GAP_MS = args.gap
        g.release_modifiers()        # clear anything a previous run left held
        worker = g.KeyWorker()
        worker.start()

    EscWatcher(flag).start()

    if args.countdown and not args.dry_run:
        print("\nFocus the window you want this typed into.")
        for i in range(args.countdown, 0, -1):
            if flag["stop"]:
                print("\nCancelled.")
                return
            print(f"  starting in {i}... ", end="\r", flush=True)
            time.sleep(1)
        print("  playing...        ")

    start = time.perf_counter()
    played = 0

    try:
        for when, keys in events:
            if flag["stop"]:
                break
            target = start + when / args.speed
            while not flag["stop"]:
                remaining = target - time.perf_counter()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.005))
            if flag["stop"]:
                break

            if args.dry_run:
                for char, shift in keys:
                    print(f"{'Shift+' if shift else ''}{char}", end=" ", flush=True)
            else:
                worker.tap_chord(keys)
            played += len(keys)
    except KeyboardInterrupt:
        flag["stop"] = True
    finally:
        flag["stop"] = True
        if worker:
            worker.panic()       # stops the thread, joins it, then frees modifiers
        g.release_modifiers()

    elapsed = time.perf_counter() - start
    tail = "  (stopped early)" if played < total else ""
    print(f"\n\n{played} of {total} keys over {elapsed:.1f}s.{tail}")


# ----------------------------------------------------------------------------

def parse_selection(spec):
    if not spec:
        return None
    out = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part[1:]:
            lo, hi = part.split("-", 1)
            out.update(range(int(lo), int(hi) + 1))
        else:
            out.add(int(part))
    return out


def resolve_path(name):
    if os.path.isfile(name):
        return name
    for candidate in (os.path.join(DEFAULT_MIDI_DIR, name),
                      os.path.join(DEFAULT_MIDI_DIR, name + ".mid"),
                      os.path.join(DEFAULT_MIDI_DIR, name + ".midi")):
        if os.path.isfile(candidate):
            return candidate
    if os.path.isdir(DEFAULT_MIDI_DIR):
        hits = [f for f in sorted(os.listdir(DEFAULT_MIDI_DIR))
                if name.lower() in f.lower() and f.lower().endswith((".mid", ".midi"))]
        if len(hits) == 1:
            return os.path.join(DEFAULT_MIDI_DIR, hits[0])
        if len(hits) > 1:
            print("That matches more than one file:")
            for h in hits:
                print(f"  {h}")
            sys.exit(1)
    return None


def list_folder():
    if not os.path.isdir(DEFAULT_MIDI_DIR):
        print(f"No folder at {DEFAULT_MIDI_DIR}")
        return
    files = [f for f in sorted(os.listdir(DEFAULT_MIDI_DIR))
             if f.lower().endswith((".mid", ".midi"))]
    print(f"{len(files)} file(s) in {DEFAULT_MIDI_DIR}:\n")
    for f in files:
        print(f"  {f}")
        
def main():
    p = argparse.ArgumentParser(description="Play a MIDI file as Gakuran piano keystrokes")
    p.add_argument("file", nargs="?", help="path or partial name of a .mid file")
    p.add_argument("--list", action="store_true", help="list your MIDI folder and exit")
    p.add_argument("--tracks", action="store_true", help="show the tracks in the file and exit")
    p.add_argument("--track", metavar="SPEC", help="tracks to play, e.g. 1,2 or 0-3")
    p.add_argument("--drums", action="store_true", help="include percussion tracks")
    p.add_argument("--analyze", action="store_true", help="show stats, send nothing")
    p.add_argument("--dry-run", action="store_true", help="print keys in time, send nothing")
    p.add_argument("--sheet", metavar="OUT.TXT", help="export a text sheet instead of playing")
    p.add_argument("--transpose", type=int, default=0, help="shift by N semitones")
    p.add_argument("--max-chord", type=int, default=0, metavar="N",
                   help="thin chords to N notes, keeping bass and top voices")
    p.add_argument("--speed", type=float, default=1.0, help="playback rate, e.g. 0.8")
    p.add_argument("--countdown", type=int, default=5, help="seconds before playback starts")
    p.add_argument("--tap", type=int, default=g.TAP_MS, help="ms each key is held")
    p.add_argument("--gap", type=int, default=g.GAP_MS, help="ms between keystrokes")
    args = p.parse_args()

    if args.list or not args.file:
        list_folder()
        if not args.file:
            print("\nPass a filename to play it. --tracks and --analyze first are a good idea.")
        return

    path = resolve_path(args.file)
    if path is None:
        print(f"Couldn't find '{args.file}'. Try --list.")
        sys.exit(1)
    if args.speed <= 0:
        print("--speed must be positive.")
        sys.exit(1)

    tracks = read_tracks(path)
    if not tracks:
        print("That file has no playable notes.")
        return

    if args.tracks:
        show_tracks(tracks, path)
        return

    events = analyze(path, tracks, args)
    if events is None:
        return

    if args.sheet:
        write_sheet(events, args.sheet)
        return
    if args.analyze:
        return

    play(events, args)


if __name__ == "__main__":
    main()