# MIDI keyboard → Gakuran piano

Gakuran has no MIDI input of its own. So the trick is to run a small program on
your PC that listens to your MIDI keyboard and, for every note you play, fires
the matching **keystroke** into the focused Roblox window. To the game it looks
like you're just an extremely fast typist.

Gakuran uses the standard VirtualPiano 61-key layout (C2–C7), which `gakuran_midi.py`
is already mapped to:

| | |
|---|---|
| White keys, C2→C7 | `1234567890` `qwertyuiop` `asdfghjkl` `zxcvbnm` |
| Black keys | Shift + the white key one semitone below |

So C4 is `t`, and C#4 is `Shift+t` (which the game labels `T`).

---

## Setup

**Already done on this PC:** Python 3.13.7 is installed and `pygame` is set up.
Skip to step 3.

**1. Install Python** from [python.org](https://www.python.org/downloads/) — tick
**"Add Python to PATH"** on the first screen of the installer.

**2. Install the one library.** Open Command Prompt and run:

```
pip install pygame
```

> Most guides tell you to use `python-rtmidi`. Don't — it has no prebuilt wheel
> for Python 3.13 and tries to compile itself from C++ source, which fails unless
> you have Visual Studio build tools installed. `pygame.midi` does the same job
> and just installs.

**3. Plug in your MIDI keyboard** (USB, or a USB-MIDI interface if it only has
5-pin DIN ports).

**4. Check the script sees it.** In Command Prompt:

```
cd "%USERPROFILE%\Desktop\Projects\gakuran-midi"
python gakuran_midi.py --list
```

You should see your keyboard listed. If it says "No MIDI inputs found", Windows
hasn't recognised the device — try a different USB port, make sure the keyboard
is powered on, or install its driver.

**5. Run it:**

```
python gakuran_midi.py
```

Then click into Roblox, sit at the piano, and play.

---

## While it's running

| Key | Does |
|---|---|
| **F8** | Pause / resume — hit this before you type in chat |
| **Esc** | Panic: pause and force-release everything |
| **Ctrl+C** *(in the console window)* | Quit |

**Roblox has to be the focused window.** Keystrokes go wherever your cursor
focus is, so if you alt-tab mid-song you'll type your melody into whatever's
there. And keep the Roblox chat box closed.

---

## Options

```
python gakuran_midi.py --transpose -12    # shift everything down an octave
python gakuran_midi.py --device 3         # skip the device prompt
python gakuran_midi.py --table            # print all 61 note→key mappings
python gakuran_midi.py --verbose          # print each note as you play it
```

If your controller is 88 keys, notes outside C2–C7 get folded into range by
octave automatically. If you'd rather they were dropped silently, set
`FOLD_OUT_OF_RANGE = False` near the top of the script.

Timing knobs are also at the top of the file:

- `TAP_MS` — how long each key is held (8ms default)
- `GAP_MS` — spacing between consecutive notes (3ms)
- `VELOCITY_FLOOR` — ignore notes softer than this, kills ghost triggers

---

## How it handles the tricky parts

**Black keys need Shift, white keys must not have it.** A chord like C–Eb would
break if Shift were simply held down — the C would come out as C#. So instead of
holding keys, the script *taps* each note: `Shift down → key down → key up →
Shift up`, all in about 10ms. Every note is self-contained, so Shift can never
leak onto the wrong key. All keystrokes go through a single queue so they can't
overlap.

**Games ignore fake keystrokes sometimes.** The script sends raw hardware
scancodes via `SendInput` rather than virtual key codes, which is what games
actually listen for.

**No sustain, no velocity.** A keystroke is binary — the game gets "note played,"
not "note played at this loudness." Nothing can fix that short of the game
adding real MIDI support. Your sustain pedal does nothing.

---

## If it doesn't work

| Symptom | Cause |
|---|---|
| "No MIDI inputs found" | Keyboard isn't plugged in or powered on — Windows only exposes it once it's connected |
| Nothing happens in Roblox | Roblox isn't focused, or it's paused — hit F8 |
| Not sure notes are being read at all | Run with `--verbose` and watch the console while you play |
| Notes fire in Notepad but not Roblox | Try running the script as Administrator |
| Wrong octave | Use `--transpose`, e.g. `--transpose 12` |
| Chords drop notes | Raise `GAP_MS` to 5–8 |
| Random extra notes | Raise `VELOCITY_FLOOR` to 10–20 |
| Stuck Shift | Hit Esc, or just tap Shift manually |

---

## Two things worth knowing

**Anti-cheat.** Roblox's Hyperion generally tolerates synthetic keystrokes and
this is a widely-used category of tool, but it isn't a guarantee. Low risk, not
zero.

**Don't use autoplayers.** There are tools that play `.mid` files into Roblox
pianos automatically. That's the thing that actually gets people kicked from
music servers, and it's a different activity from what this does — this is you
playing, live, on your own keyboard.

---

## No-code alternatives

If you'd rather not run a script:

- **[MIRP](https://greatcorn.github.io/MIRP/)** — free, purpose-built for Roblox
  pianos, editable `.mlf` layout files, has a visual keyboard display
- **[MIDIPlusPlus](https://sourceforge.net/projects/midiplusplus/)** — free, C++,
  very low latency, supports custom key remapping via `config.json`
- **[Bome MIDI Translator Pro](https://www.bome.com/products/miditranslator)** —
  paid, the most configurable option, has a free trial

They all support this layout out of the box, since it's the VirtualPiano standard.

---

## Playing MIDI files automatically (`midi_player.py`)

Reads a `.mid` from `Desktop\Projects\MIDI` and types it in time with the music.

```
python midi_player.py --list                      # show your 33 MIDI files
python midi_player.py "Creep" --analyze           # stats only, sends nothing
python midi_player.py "Creep" --dry-run           # prints keys in time, sends nothing
python midi_player.py "Creep"                     # 5s countdown, then plays
python midi_player.py "Creep" --sheet creep.txt   # export a text sheet instead
```

Partial names work — `"Creep"` finds `Creep - Radiohead.mid`. **Press Esc to stop.**

Useful flags: `--speed 0.8` (slower), `--transpose -12`, `--countdown 10`,
and `--tap 4 --gap 1` to tighten timing on dense passages.

**Always `--analyze` first.** It tells you the note range, how many notes had to
be folded into C2–C7, and — most importantly — what percentage of events arrive
faster than keystrokes can physically be typed. A key tap costs ~13ms, so a
6-note chord takes ~80ms to enter. Dense arrangements will drift behind the beat;
`--speed 0.8` usually fixes it.

**How focus works.** The script counts down 5 seconds so *you* can click into the
target window. It does not try to grab focus itself — Windows blocks background
processes from stealing foreground, and working around that is fragile. Click the
window during the countdown and it just works.

### `--sheet` export

Writes VirtualPiano-style notation (`t y u [tuo]`) that you can paste into the
game's own SHEETS feature, or read and play by hand. Chords go in brackets;
black keys come out as their shifted symbol (`!` `@` `$` `%` `^` `*` `(`),
matching the in-game key labels exactly.

### A reminder on autoplay

Playing `.mid` files into a Roblox piano is the thing that actually gets people
kicked from public music servers — it's read very differently from playing live
on your own keyboard. Fine for Notepad, sheet export, private servers, or an
empty room. Your call in a public one.

---

## Party mode (play one song with friends)

Everyone needs their own copy of this folder (`piano_studio.py`, `ui_kit.py`,
`party.py`) plus `pip install pygame mido`, and sits at their own piano in the
same Roblox server.

1. **Host:** Party > *Create party*, then send friends the 6-character code.
2. **Friends:** Party > type the code > *Join*.
3. **Host:** load a song on the Song page, pick a split on the Party page
   (*Auto (smart)* is the default: drummers get drums, trumpets get the melody,
   pianists share the rest), *Send parts*.
4. Wait until everyone shows **Ready**, then *Start together*. Everyone clicks
   into Roblox during the countdown.

Messages go through the free ntfy.sh relay over HTTPS (no port forwarding).
Each PC syncs to internet time servers, so the start lines up. If someone
sounds early or late, they change **Timing nudge** (ms) on their own Party page.

- **Instruments:** each player picks **Instrument** (piano, drums or trumpet)
  under *You* on the Party page. It shows in the player list and travels with
  their part. If someone switches after the parts went out, the host presses
  *Send parts* again.
- **Host pause:** when the host pauses (the pause hotkey, the Pause button, or
  *Pause all* on the Party page) everyone stops at the same spot. Resuming gives
  a short "Resuming in…" count and everyone continues together from there.
- **Your own pause:** if a friend (not the host) pauses, alt-tabs or opens chat,
  only their notes are skipped; the beat keeps going and they are back on it the
  moment they return. Nothing piles up and plays late.
- **Re-sync:** if you sound off, or you aren't playing when everyone else is,
  press **Re-sync** under *You*. It re-checks the clock and jumps you to the
  right place in the song. Long songs also re-check the clock quietly every few
  minutes.
- Someone who joins after *Send parts* has no part until the host sends again.
  If a part hasn't arrived when the host starts, that player joins in late,
  on the beat, as soon as it does.
- The free relay allows about 250 messages a day per network; a song costs the
  host roughly 10 to 20. If the status says "relay busy", wait a little.


## Updates

Piano Studio checks GitHub (`GAWSTU/piano-studio`) for a newer release when it
starts, at most once every 6 hours. If there is one, a small card in the top
right offers **Install / Later**. Install downloads the release, backs up the
current `.py` files into `backup/<old version>/`, copies the new files over and
offers a restart. `piano_studio_settings.json` and `library_cache.json` are
never touched. Turn the check off, or check by hand, in Settings > Updates.
If anything goes wrong it only writes a line to the activity log.

**Publishing a release (for the maintainer):**

1. Bump `APP_VERSION` in `version.py` (for example `1.2.0`).
2. Run `python tools/make_release.py`. It writes `dist/piano-studio.zip`
   (the app files without settings, caches, backups and `__pycache__`).
3. On github.com/GAWSTU/piano-studio: *Releases* > *Draft a new release*, tag
   `v1.2.0` (it must match `version.py`, with a `v` in front), attach
   `dist/piano-studio.zip`, publish. Don't tick *pre-release*: pre-releases are
   ignored.

Without the attached zip the updater falls back to GitHub's source zip of that
tag, which works too as long as the repo holds the app files.
To roll back, copy the files from `backup/<version>/` back next to `piano_studio.py`.

---

## Drums & trumpet (Jujutsu Shenanigans)

JJS also has a drum kit and trumpets. Pick the **Instrument** (Piano / Drums /
Trumpet) on the Song page or the Live keyboard page; it is one setting for both.
Keep `instruments.py` next to `piano_studio.py`.

- **Trumpet** uses the same 61-key layout as the piano, but plays one note at a
  time. Piano Studio keeps the melody: the top note of each chord, and nothing
  that starts under a higher note that is still held. Choosing Trumpet turns on
  the track that looks most like a melody or brass line.
- **Drums** are plain letters, no Shift. Default pads (a best guess from the
  in-game kit, change them under Settings > *Drum kit keys*):

  | Pad | Key | GM drum notes |
  |---|---|---|
  | Kick | C | 35, 36 |
  | Snare | A | 37-40 (also claps, snaps, sticks) |
  | Hi-hat | J | 42, 44, 46 (also tambourine, cowbell, shakers) |
  | Crash | H | 49, 52, 55, 57 |
  | Ride | K | 51, 53, 59 (also agogo, triangle) |
  | High tom | W | 48, 50 (also high bongo/conga/timbale) |
  | Mid tom | S | 45, 47 |
  | Floor tom | D | 41, 43 |

  Choosing Drums turns on the drum tracks (channel 10, or tracks named "Kick",
  "Snare", "Hi-hat"... that play one sample). Sounds the kit has no pad for are
  skipped. With a MIDI drum pad on the Live page, hits are mapped the same way.
- **Party:** each player picks their own instrument. The default split,
  **Auto (smart)**, gives drummers the drum tracks (two drummers: kick/snare/toms
  vs hats/cymbals), trumpets the lead melody or brass line, and the pianists
  share the rest (two pianists: melody + upper vs bass + accompaniment, balanced
  by note count). Pianists never get drum notes unless *Drum tracks* is on and
  nobody is on drums. The older split modes still work; they only change how the
  pianists share.
- `python tests/test_instruments.py [folder]` checks the detection and splits
  against your own MIDI folder and prints what it thinks each track is.
