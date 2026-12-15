"""
updater - check GitHub for a newer Piano Studio and install it in place.

  * On startup (background thread, at most once per CHECK_EVERY, setting
    "auto_update") ask GitHub for the latest release of UPDATE_REPO.
  * If its tag (vX.Y.Z) is newer than APP_VERSION, a small toast offers
    "Install / Later".
  * Install downloads the release's "piano-studio.zip" asset (or GitHub's source
    zipball), checks it is a zip that contains piano_studio.py and that every
    .py in it compiles, backs the current files up into backup/<old version>/,
    then copies the new .py/.md/.bat files over. Settings and caches are never
    touched. Then it offers a restart.

Network problems (offline, 404 = no release yet, rate limit) only write a log line.
The pure functions at the top have no Tk dependency so they can be tested headless.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

from version import APP_VERSION

UPDATE_REPO = "GAWSTU/piano-studio"
API_LATEST = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
ASSET_NAME = "piano-studio.zip"
CHECK_EVERY = 6 * 3600                       # seconds between automatic checks
UA = f"PianoStudio-updater/{APP_VERSION}"
MAX_DOWNLOAD = 40_000_000
COPY_EXT = (".py", ".md", ".bat")
PROTECTED = {"piano_studio_settings.json", "library_cache.json"}   # never overwritten
SKIP_DIRS = {"backup", "dist", "__pycache__", ".git"}
APP_DIR = os.path.dirname(os.path.abspath(__file__))


class UpdateError(Exception):
    pass


# ---------------------------------------------------------------- pure logic
def parse_version(text):
    """'v1.2.0' / '1.2' / 'v1.2.0-beta' -> (1, 2, 0); None if it isn't a version."""
    if not isinstance(text, str):
        return None
    t = text.strip().lstrip("vV")
    for sep in "-+ ":
        t = t.split(sep)[0]
    parts = t.split(".")
    if not parts or len(parts) > 4 or not all(p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def is_newer(tag, current=APP_VERSION):
    a, b = parse_version(tag), parse_version(current)
    return a is not None and b is not None and a > b


def due(last_check, now=None, every=CHECK_EVERY):
    now = time.time() if now is None else now
    try:
        last = float(last_check or 0)
    except (TypeError, ValueError):
        last = 0.0
    return now - last >= every or last > now + 60          # clock went backwards: check


def release_info(data):
    """Pick what we need out of GitHub's /releases/latest JSON."""
    tag = data.get("tag_name") or ""
    url = None
    for a in data.get("assets") or []:
        if (a.get("name") or "").lower() == ASSET_NAME:
            url = a.get("browser_download_url")
            break
    return {"tag": tag, "version": tag.lstrip("vV"), "url": url or data.get("zipball_url"),
            "page": data.get("html_url") or f"https://github.com/{UPDATE_REPO}/releases",
            "notes": (data.get("body") or "").strip()[:600],
            "prerelease": bool(data.get("prerelease")) or bool(data.get("draft"))}


def _urlopen(req, timeout):
    # same certificate fallback (certifi) as party mode
    try:
        import party
        return party.urlopen(req, timeout)
    except ImportError:
        return urllib.request.urlopen(req, timeout=timeout)


def _request(url, accept="application/vnd.github+json"):
    return urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})


def fetch_latest(timeout=10, log=print):
    """Latest release info dict, or None (offline / no release / rate limit -> one log line)."""
    try:
        with _urlopen(_request(API_LATEST), timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            log("update check: no release published yet")
        elif exc.code in (403, 429):
            log("update check: GitHub rate limit, will try later")
        else:
            log(f"update check: GitHub said HTTP {exc.code}")
        return None
    except Exception as exc:                 # offline, DNS, TLS, bad JSON...
        log(f"update check skipped ({_short(exc)})")
        return None
    info = release_info(data if isinstance(data, dict) else {})
    if parse_version(info["tag"]) is None or not info["url"]:
        log(f"update check: latest release tag '{info['tag']}' isn't vX.Y.Z, ignored")
        return None
    return info


def download(url, dest, timeout=30):
    req = _request(url, accept="application/octet-stream")
    total = 0
    with _urlopen(req, timeout) as resp, open(dest, "wb") as fh:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD:
                raise UpdateError("download is too big to be a Piano Studio release")
            fh.write(chunk)
    return dest


def validate_zip(path):
    """Check the download. Returns the folder prefix inside the zip that holds
    piano_studio.py ('' or 'GAWSTU-piano-studio-abc123/'). Raises UpdateError."""
    if not zipfile.is_zipfile(path):
        raise UpdateError("the download isn't a zip file")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        for n in names:
            if n.startswith(("/", "\\")) or ".." in n.replace("\\", "/").split("/") or ":" in n:
                raise UpdateError(f"unsafe path in zip: {n}")
        hits = [n for n in names if n.replace("\\", "/").split("/")[-1] == "piano_studio.py"]
        if not hits:
            raise UpdateError("the zip doesn't contain piano_studio.py")
        main = min(hits, key=lambda n: n.count("/"))
        bad = z.testzip()
        if bad:
            raise UpdateError(f"the zip is damaged ({bad})")
        prefix = main[:-len("piano_studio.py")]
        for n in names:
            if n.startswith(prefix) and n.endswith(".py"):
                try:
                    compile(z.read(n), n, "exec")
                except SyntaxError as exc:
                    raise UpdateError(f"{n} in the update doesn't compile ({exc.msg})")
    return prefix


def _files_to_copy(src_root):
    """Relative paths of the release files we copy (.py/.md/.bat, not settings/caches)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(src_root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            if f in PROTECTED or not f.lower().endswith(COPY_EXT):
                continue
            out.append(os.path.relpath(os.path.join(dirpath, f), src_root))
    return sorted(out)


def install(zip_path, app_dir=APP_DIR, old_version=APP_VERSION, log=print):
    """Back up the current app files and copy the release over them.
    Returns the list of relative paths written."""
    prefix = validate_zip(zip_path)
    tmp = tempfile.mkdtemp(prefix="piano-studio-update-")
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(tmp)
        src = os.path.join(tmp, *[p for p in prefix.split("/") if p])
        files = _files_to_copy(src)
        if "piano_studio.py" not in files:
            raise UpdateError("the zip doesn't contain piano_studio.py")

        # 1. back up what's there now (top level .py/.md/.bat + anything we'll replace)
        backup = os.path.join(app_dir, "backup", old_version)
        os.makedirs(backup, exist_ok=True)
        current = {f for f in os.listdir(app_dir)
                   if f.lower().endswith(COPY_EXT) and os.path.isfile(os.path.join(app_dir, f))}
        current |= {f for f in files if os.path.isfile(os.path.join(app_dir, f))}
        for rel in sorted(current):
            if os.path.basename(rel) in PROTECTED:
                continue
            dst = os.path.join(backup, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(app_dir, rel), dst)

        # 2. copy the new files in (write next to the target, then swap in)
        for rel in files:
            dst = os.path.join(app_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            part = dst + ".new"
            shutil.copyfile(os.path.join(src, rel), part)
            os.replace(part, dst)
        log(f"update: installed {len(files)} files, old version backed up to "
            f"backup/{old_version}/")
        return files
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def restart():
    """Start the app again with the same interpreter and arguments, then exit this one."""
    args = [sys.executable] + sys.argv
    if sys.platform == "win32":
        # os.execv mangles paths with spaces on Windows; a fresh process is the same thing
        subprocess.Popen(args, cwd=os.getcwd(), close_fds=True)
        os._exit(0)
    os.execv(sys.executable, args)


def _short(exc):
    reason = getattr(exc, "reason", None) or exc
    return (str(reason).split("] ")[-1].strip() or type(exc).__name__)[:90]


# ---------------------------------------------------------------- the app side
class Controller:
    """Glue between the pure functions above and the Piano Studio window.

    app needs: .after(), .cfg (dict), .v (tk vars by setting key), ._save_settings(),
    .ui_q (log queue), .bgc (canvas the panes float on), ._close()."""

    def __init__(self, app):
        self.app = app
        self.info = None              # latest newer release found
        self.busy = False
        self.toast = None
        self.status_lbl = None
        self.later = False            # "Later" pressed: no toast again this session
        self._results = []            # (fn, args) handed from worker threads to Tk

    # -- threading helpers
    def log(self, msg):
        self.app.ui_q.put(("log", msg))

    def _post(self, fn, *args):
        self._results.append((fn, args))

    def _poll(self):
        while self._results:
            fn, args = self._results.pop(0)
            try:
                fn(*args)
            except Exception as exc:               # never let the updater break the app
                self.log(f"update: {exc}")
        if self.busy or self._results:
            self.app.after(150, self._poll)

    def _run(self, work, *args):
        self.busy = True

        def go():
            try:
                work(*args)
            finally:
                self.busy = False
        threading.Thread(target=go, daemon=True).start()
        self.app.after(150, self._poll)

    # -- checking
    def start(self):
        """Called once after the window is up."""
        if not self.app.cfg.get("auto_update", True):
            return
        if not due(self.app.cfg.get("update_last_check", 0)):
            return
        self.app.after(4000, lambda: self.check(manual=False))

    def check(self, manual=True):
        if self.busy:
            return
        self._set_status("Checking…")
        self._run(self._check_worker, manual)

    def _check_worker(self, manual):
        notes = []
        info = fetch_latest(log=notes.append)
        self._post(self._checked, info, notes, manual)

    def _checked(self, info, notes, manual):
        for n in notes:
            self.log(n)
        if info is None:
            self._set_status(notes[0].split(": ", 1)[-1] if (manual and notes) else "")
            return
        self.app.cfg["update_last_check"] = time.time()
        self.app._save_settings()
        if is_newer(info["tag"]) and not info["prerelease"]:
            self.info = info
            self._set_status(f"Version {info['version']} is available")
            self.log(f"update available: {info['version']} (you have {APP_VERSION})")
            if manual or not self.later:
                self.show_toast()
        else:
            self._set_status("You're up to date" if manual else "")

    # -- installing
    def install(self):
        if self.busy or not self.info:
            return
        self._toast_state("installing")
        self._set_status("Installing…")
        self._run(self._install_worker, self.info)

    def _install_worker(self, info):
        tmpdir = tempfile.mkdtemp(prefix="piano-studio-dl-")
        try:
            path = download(info["url"], os.path.join(tmpdir, "update.zip"))
            install(path, APP_DIR, APP_VERSION, log=self.log)
            self._post(self._installed, info, None)
        except Exception as exc:
            self._post(self._installed, info, exc)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def _installed(self, info, exc):
        if exc is not None:
            msg = str(exc) if isinstance(exc, UpdateError) else _short(exc)
            self.log(f"update failed: {msg}")
            self._set_status("Update failed, see the log")
            self._toast_state("failed", msg)
            return
        self.info = None
        self._set_status(f"Updated to {info['version']}, restart to finish")
        self._toast_state("done", info["version"])

    def restart_now(self):
        try:
            self.app._close()
        except Exception:
            pass
        restart()

    # -- UI: settings group
    def build_settings_group(self, parent):
        import ui_kit as ui
        from ui_kit import S
        g = ui.Group(parent, "Updates").pack(fill="x", pady=(S(18), 0))
        r = g.row(f"Piano Studio {APP_VERSION}", self.REPO_HINT)
        ui.Button(r, "Check now", self.check, "secondary", small=True,
                  icon="refresh").pack(side="right")
        # the row's hint line doubles as the status line
        left = r.master.grid_slaves(row=int(r.grid_info()["row"]), column=0)[0]
        self.status_lbl = left.winfo_children()[-1]
        r = g.row("Check on startup", "At most every 6 hours")
        ui.Switch(r, self.app.v["auto_update"]).pack(side="right")
        return g

    REPO_HINT = f"github.com/{UPDATE_REPO}"

    def _set_status(self, text):
        if self.status_lbl is not None:
            try:
                self.status_lbl.config(text=text or self.REPO_HINT)
            except Exception:
                pass

    # -- UI: toast
    def show_toast(self):
        if self.info is None:
            return
        self._toast_state("offer")

    def _close_toast(self, later=True):
        if later:
            self.later = True
        if self.toast is not None:
            self.toast.destroy()
            self.toast = None

    def _toast_state(self, state, detail=""):
        import ui_kit as ui
        from ui_kit import S, T
        if self.toast is not None:
            self.toast.destroy()
        card = ui.Card(self.app.bgc, fill="surf3", rim="hair2", radius=16)
        self.toast = card
        f = ui.frame(card.inner)
        f.pack(fill="both", padx=S(12), pady=S(10))
        row = ui.frame(f)
        row.pack(fill="x")
        ic = tk_canvas(row, S(20))
        ic.pack(side="left", anchor="n", padx=(0, S(10)), pady=(S(1), 0))
        text = ui.frame(row)
        text.pack(side="left", fill="x")
        btns = ui.frame(f)
        btns.pack(fill="x", pady=(S(10), 0))
        import icons
        if state == "offer":
            icons.draw_icon(ic, "update", S(10), S(10), S(18), T["focus_hi"])
            title = f"Update {self.info['version']} available"
            sub = f"You have {APP_VERSION}. Your settings are kept."
            ui.Button(btns, "Install", self.install, "primary", small=True,
                      icon="download").pack(side="right")
            ui.Button(btns, "Later", self._close_toast, "ghost", small=True).pack(
                side="right", padx=(0, S(6)))
        elif state == "installing":
            icons.draw_icon(ic, "download", S(10), S(10), S(18), T["focus_hi"])
            title, sub = "Installing update…", "Downloading from GitHub"
        elif state == "done":
            icons.draw_icon(ic, "check", S(10), S(10), S(18), T["ok"])
            title = f"Updated to {detail}"
            sub = f"Old files saved in backup/{APP_VERSION}"
            ui.Button(btns, "Restart now", self.restart_now, "primary", small=True,
                      icon="refresh").pack(side="right")
            ui.Button(btns, "Later", lambda: self._close_toast(False), "ghost",
                      small=True).pack(side="right", padx=(0, S(6)))
        else:
            icons.draw_icon(ic, "close", S(10), S(10), S(18), T["bad"])
            title, sub = "Update failed", detail[:80]
            ui.Button(btns, "Close", lambda: self._close_toast(False), "ghost",
                      small=True).pack(side="right")
        ui.label(text, title, "strong", "fg").pack(anchor="w")
        ui.label(text, sub, "small", "muted", wraplength=S(230)).pack(anchor="w",
                                                                      pady=(S(2), 0))
        # top-right, just under the top bar, over the piano pane
        card.place(in_=self.app.bgc, relx=1.0, x=-S(28), y=S(16) + S(56) + S(14) + S(8),
                   anchor="ne")
        card.tk.call("raise", card._w)          # Canvas.lift() means tag_raise


def tk_canvas(parent, size):
    import tkinter as tk
    import ui_kit as ui
    return tk.Canvas(parent, width=size, height=size, bg=ui.bg_of(parent),
                     highlightthickness=0, bd=0)
