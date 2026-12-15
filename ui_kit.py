"""
ui_kit - the look of Piano Studio.

Liquid glass, dark: a vivid blurred colour field sits behind everything and
the UI floats on it as frosted, rounded glass panes with a bright rim on the
top edge. Controls are pills; one liquid-blue accent marks the main action and
keyboard focus. Everything is sized through S() so it stays crisp on 125% /
150% Windows scaling.
"""

import ctypes
import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import icons

# ---------------------------------------------------------------- tokens
T = {
    "bg": "#07080d",                       # behind the glass (also the no-pygame fallback)
    "surf": "#141722",                     # outer glass panes
    "card": "#1a1e2b",                     # cards inside a pane
    "field": "#232839", "surf2": "#232839",  # inputs
    "surf3": "#272c3e",                    # secondary pills
    "surf4": "#31374d",                    # hover / selection
    "rim": "#353b54", "spec": "#646d8f",   # pane edge, specular top highlight
    "fg": "#f4f6fb", "fg2": "#c9cedb", "muted": "#8f96a8", "faint": "#626a7e",
    "hair": "#262b3b", "hair2": "#3a4058",
    "focus": "#5b8cff", "focus_hi": "#77a0ff", "focus_lo": "#4a77e6",
    "ok": "#4cd08f", "warn": "#f5b13d", "bad": "#ff6470",
    "key_white": "#e8eaf0", "key_white_edge": "#b9bbc1",
    "key_black": "#1b1e29", "key_black_top": "#2c3142", "key_label": "#7b8193",
}
# one colour per party seat (piano + roster), all at similar lightness
SEAT_COLORS = ["#5b8cff", "#4cd08f", "#f5b13d", "#ff6fae", "#3fc4e8", "#b88cff"]

# the colour field behind the glass: (x, y, radius, rgb), positions as window fractions
BACKDROP_BASE = (7, 8, 14)
BACKDROP_BLOBS = [
    (0.10, 0.22, 0.62, (98, 64, 255)),     # violet, upper left
    (0.95, 0.30, 0.55, (24, 104, 255)),    # blue, right
    (0.62, 1.10, 0.70, (0, 184, 170)),     # teal, bottom
    (0.02, 1.02, 0.45, (214, 60, 160)),    # magenta, lower left
]

SCALE = 1.0
F = {}


def S(px):
    return int(round(px * SCALE))


def enable_dpi_awareness():
    """Call before creating Tk so Windows doesn't blur the window when scaled."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _hex_to_colorref(h):
    r, g, b = int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)
    return ctypes.c_int(r | (g << 8) | (b << 16))


def style_titlebar(root, caption=None):
    """Dark, seamless title bar on Windows 10/11 (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        for attr in (20, 19):                         # immersive dark mode
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), 4) == 0:
                break
        for attr, color in ((35, caption or T["bg"]), (34, T["rim"]),
                            (36, T["fg2"])):                       # Win11 only
            c = _hex_to_colorref(color)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(c), 4)
    except Exception:
        pass


def init(root):
    global SCALE
    SCALE = max(1.0, root.winfo_fpixels("1i") / 96)
    fams = set(tkfont.families(root))

    def pick(*names):
        return next((n for n in names if n in fams), None)

    text = pick("Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue",
                "DejaVu Sans") or "TkDefaultFont"
    semi = pick("Segoe UI Variable Display Semib", "Segoe UI Variable Text Semibold",
                "Segoe UI Semibold", "Inter SemiBold", "Inter Medium")
    mono = pick("Cascadia Mono", "Cascadia Code", "Consolas", "JetBrains Mono",
                "DejaVu Sans Mono") or "TkFixedFont"
    strong = (lambda size: (semi, size)) if semi else (lambda size: (text, size, "bold"))
    F.update({
        "body": (text, 10), "small": (text, 9), "tiny": (text, 8),
        "strong": strong(10), "h2": strong(11), "title": strong(15),
        "brand": strong(11), "btn": strong(9) if semi else (text, 9),
        "mono": (mono, 9), "mono_s": (mono, 8), "mono_l": (mono, 22),
    })
    _ttk_styles(root)


def _ttk_styles(root):
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=T["bg"], foreground=T["fg"], font=F["body"],
                bordercolor=T["hair2"], lightcolor=T["surf2"], darkcolor=T["surf2"],
                troughcolor=T["surf"], focuscolor=T["focus"], selectbackground=T["surf4"],
                selectforeground=T["fg"], insertcolor=T["fg"])
    field = dict(fieldbackground=T["surf2"], foreground=T["fg"], bordercolor=T["hair2"],
                 lightcolor=T["surf2"], darkcolor=T["surf2"], insertcolor=T["fg"],
                 padding=(S(8), S(5)), selectbackground=T["surf4"],
                 selectforeground=T["fg"])
    focus_map = dict(bordercolor=[("focus", T["focus"]), ("hover", "#4a5170")],
                     lightcolor=[("focus", T["surf2"])], darkcolor=[("focus", T["surf2"])])
    s.configure("TEntry", **field)
    s.map("TEntry", **focus_map)
    s.configure("TSpinbox", **field, background=T["surf3"], arrowcolor=T["muted"],
                arrowsize=S(9))
    s.map("TSpinbox", **focus_map, arrowcolor=[("hover", T["fg"])],
          background=[("active", T["surf4"])])
    s.configure("TCombobox", **field, background=T["surf3"], arrowcolor=T["muted"],
                arrowsize=S(13))
    s.map("TCombobox", **focus_map,
          fieldbackground=[("readonly", T["surf2"])],
          foreground=[("readonly", T["fg"])],
          selectbackground=[("readonly", T["surf2"])],
          selectforeground=[("readonly", T["fg"])],
          background=[("active", T["surf4"]), ("pressed", T["surf4"])],
          arrowcolor=[("hover", T["fg"])])
    root.option_add("*TCombobox*Listbox.background", T["surf3"])
    root.option_add("*TCombobox*Listbox.foreground", T["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", T["surf4"])
    root.option_add("*TCombobox*Listbox.selectForeground", T["fg"])
    root.option_add("*TCombobox*Listbox.font", F["body"])
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    root.option_add("*TCombobox*Listbox.relief", "flat")

    # tables
    s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    s.layout("Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
        ("Treeitem.indicator", {"side": "left", "sticky": ""}),
        ("Treeitem.image", {"side": "left", "sticky": ""}),
        ("Treeitem.text", {"side": "left", "sticky": ""})]})])
    s.configure("Treeview", background=T["card"], fieldbackground=T["card"],
                foreground=T["fg2"], rowheight=S(30), borderwidth=0, font=F["body"],
                indent=0)
    s.map("Treeview", background=[("selected", T["surf4"])],
          foreground=[("selected", T["fg"])])
    s.configure("Treeview.Heading", background=T["card"], foreground=T["muted"],
                font=F["small"], relief="flat", borderwidth=0, padding=(S(10), S(7)),
                lightcolor=T["card"], darkcolor=T["card"], bordercolor=T["hair"])
    s.map("Treeview.Heading", background=[("active", T["card"])],
          foreground=[("active", T["fg2"])])

    # thin overlay-style scrollbar
    for orient in ("Vertical", "Horizontal"):
        s.layout(f"{orient}.TScrollbar", [(f"{orient}.Scrollbar.trough", {
            "sticky": "ns" if orient == "Vertical" else "we",
            "children": [(f"{orient}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        s.configure(f"{orient}.TScrollbar", troughcolor=T["card"], background=T["surf4"],
                    bordercolor=T["card"], lightcolor=T["surf4"], darkcolor=T["surf4"],
                    relief="flat", borderwidth=0, width=S(8), arrowsize=S(8), gripcount=0)
        s.map(f"{orient}.TScrollbar", background=[("active", T["hair2"])])


# ---------------------------------------------------------------- helpers
def bg_of(widget):
    try:
        return widget.cget("bg")
    except tk.TclError:
        return T["bg"]


def label(parent, text="", font="body", fg="fg", **kw):
    kw.setdefault("bg", bg_of(parent))
    return tk.Label(parent, text=text, font=F[font], fg=T.get(fg, fg), bd=0,
                    justify="left", anchor="w", **kw)


def frame(parent, bg=None, **kw):
    return tk.Frame(parent, bg=T.get(bg, bg) if bg else bg_of(parent), bd=0,
                    highlightthickness=0, **kw)


def hairline(parent, vertical=False, color="hair"):
    f = tk.Frame(parent, bg=T[color], bd=0, highlightthickness=0)
    if vertical:
        f.configure(width=1)
    else:
        f.configure(height=1)
    return f


def text_box(parent, height=6, font="mono", fg="fg2"):
    return tk.Text(parent, height=height, bg=bg_of(parent), fg=T[fg], font=F[font], bd=0,
                   relief="flat", highlightthickness=0, padx=S(8), pady=S(6), wrap="word",
                   insertbackground=T["fg"], selectbackground=T["surf4"],
                   selectforeground=T["fg"], spacing1=S(1), spacing3=S(1),
                   cursor="arrow")


def round_rect(cv, x1, y1, x2, y2, r, **kw):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, splinesteps=12, **kw)


def mix(c1, c2, t):
    """Blend two '#rrggbb' colours, t=0 -> c1, t=1 -> c2."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def icon_dy(font):
    """How far below the text's box centre to put an icon so it centres on the capitals
    (create_text centres ascent+descent; caps sit higher than that)."""
    asc, desc = font.metrics("ascent"), font.metrics("descent")
    cap = 0.72 * asc                     # cap height, close enough for Segoe UI / Inter
    return round((asc - cap / 2) - (asc + desc) / 2)


# ---------------------------------------------------------------- Button
class Button(tk.Canvas):
    KINDS = {
        "primary":   dict(fill="focus", hover="focus_hi", press="focus_lo", fg="#ffffff", line=None),
        "secondary": dict(fill="surf3", hover="surf4", press="surf2", fg="fg", line="hair2"),
        "ghost":     dict(fill=None, hover="surf3", press="surf2", fg="muted", fg_hover="fg", line=None),
        "danger":    dict(fill="surf3", hover="#3b2330", press="surf2", fg="bad", line="hair2"),
    }

    def __init__(self, parent, text, command=None, kind="secondary", small=False,
                 width=None, fit=(), icon=None):
        self.pbg = bg_of(parent)
        self.font = tkfont.Font(font=F["btn"])
        h = S(28 if small else 32)
        texts = (text,) + tuple(fit)
        self.icon, self.isz = icon, S(14 if small else 15)
        pad = S(26 if small else 34)
        if icon:                        # icon + gap, with a little less side padding
            pad += self.isz + S(6) - S(6 if small else 8)
        w = width or max(self.font.measure(t) for t in texts) + pad
        super().__init__(parent, width=w, height=h, bg=self.pbg, highlightthickness=0,
                         bd=0, takefocus=1)
        self.text, self.command, self.kind = text, command, kind
        self.state = "normal"          # normal | hover | press
        self.enabled, self.focused = True, False
        for seq, fn in (("<Enter>", self._enter), ("<Leave>", self._leave),
                        ("<ButtonPress-1>", self._press), ("<ButtonRelease-1>", self._release),
                        ("<KeyPress-space>", self._key), ("<KeyPress-Return>", self._key),
                        ("<FocusIn>", lambda e: self._focus(True)),
                        ("<FocusOut>", lambda e: self._focus(False)),
                        ("<Configure>", lambda e: self._draw())):
            self.bind(seq, fn)
        self._draw()

    def _c(self, key):
        return T.get(key, key) if key else None

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        if self.winfo_width() > 1:
            w, h = self.winfo_width(), self.winfo_height()
        k = self.KINDS[self.kind]
        fill = k["fill"]
        if self.enabled and self.state == "hover":
            fill = k["hover"]
        elif self.enabled and self.state == "press":
            fill = k["press"]
        fill = self._c(fill) or self.pbg
        line = self._c(k["line"])
        fg = k.get("fg_hover") if (self.state != "normal" and k.get("fg_hover")) else k["fg"]
        fg = self._c(fg)
        if not self.enabled:
            fg = T["faint"]
            if self.kind == "primary":
                fill, fg = "#28324f", "#7f8db8"
        r = h / 2
        if self.focused and self.enabled:
            round_rect(self, 0, 0, w - 1, h - 1, r, fill=T["focus"], outline="")
            round_rect(self, 2, 2, w - 3, h - 3, r - 2, fill=fill, outline="")
        else:
            round_rect(self, 0, 0, w - 1, h - 1, r, fill=line or fill, outline="")
            if line:
                round_rect(self, 1, 1, w - 2, h - 2, r - 1, fill=fill, outline="")
        if self.enabled and self.kind in ("primary", "secondary", "danger"):
            hl = "#a9c3ff" if self.kind == "primary" else T["spec"]
            self.create_line(r, 1, w - r, 1, fill=hl)        # glass rim on the top edge
        dy = 1 if self.state == "press" else 0
        if self.icon:
            tw = self.font.measure(self.text) if self.text else 0
            gap = S(6) if self.text else 0
            x = (w - (self.isz + gap + tw)) / 2
            icons.draw_icon(self, self.icon, x + self.isz / 2,
                            h / 2 + dy + icon_dy(self.font), self.isz, fg)
            if self.text:
                self.create_text(x + self.isz + gap, h / 2 + dy, text=self.text, fill=fg,
                                 font=self.font, anchor="w")
        else:
            self.create_text(w / 2, h / 2 + dy, text=self.text, fill=fg, font=self.font)

    def _enter(self, _e):
        self.state = "hover"
        self._draw()

    def _leave(self, _e):
        self.state = "normal"
        self._draw()

    def _press(self, _e):
        if self.enabled:
            self.state = "press"
            self._draw()

    def _release(self, e):
        inside = 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height()
        self.state = "hover" if inside else "normal"
        self._draw()
        if inside and self.enabled and self.command:
            self.command()

    def _key(self, _e):
        if self.enabled and self.command:
            self.command()

    def _focus(self, on):
        self.focused = on
        self._draw()

    def set_text(self, text, icon=None):
        self.text = text
        if icon:
            self.icon = icon
        self._draw()

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.configure(takefocus=1 if on else 0)
        self._draw()


# ---------------------------------------------------------------- Switch
class Switch(tk.Canvas):
    def __init__(self, parent, variable, command=None):
        self.pbg = bg_of(parent)
        super().__init__(parent, width=S(34), height=S(20), bg=self.pbg,
                         highlightthickness=0, bd=0, takefocus=1)
        self.var, self.command, self.focused = variable, command, False
        self.bind("<ButtonRelease-1>", self._toggle)
        self.bind("<KeyPress-space>", self._toggle)
        self.bind("<FocusIn>", lambda e: self._set_focus(True))
        self.bind("<FocusOut>", lambda e: self._set_focus(False))
        variable.trace_add("write", lambda *_: self._draw())
        self._draw()

    def _set_focus(self, on):
        self.focused = on
        self._draw()

    def _toggle(self, _e=None):
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _draw(self):
        self.delete("all")
        w, h = S(34), S(20)
        try:
            on = bool(self.var.get())
        except tk.TclError:
            on = False
        if self.focused:
            round_rect(self, 0, 0, w - 1, h - 1, h / 2, fill=T["focus_hi"], outline="")
        round_rect(self, 1, 1, w - 2, h - 2, h / 2 - 1,
                   fill=T["focus"] if on else T["surf4"],
                   outline=T["focus"] if on else T["hair2"])
        d = h - S(6)
        x = w - S(3) - d if on else S(3)
        self.create_oval(x, S(3), x + d, S(3) + d, fill=T["fg"] if on else T["fg2"], outline="")


# ---------------------------------------------------------------- Progress
class Progress(tk.Canvas):
    """Thin progress bar. With on_seek it becomes a scrubber: click or drag anywhere on it;
    on_seek(frac, done) is called while dragging (done=False) and on release (done=True).
    `mark` (0..1 or None) draws a small handle, e.g. the chosen start time."""

    def __init__(self, parent, color=None, on_seek=None):
        h = S(16) if on_seek else S(4)
        super().__init__(parent, height=h, bg=bg_of(parent), highlightthickness=0, bd=0,
                         cursor="hand2" if on_seek else "")
        self.frac, self.color = 0.0, color or T["focus"]
        self.mark, self.on_seek, self._hover = None, on_seek, False
        self.bind("<Configure>", lambda e: self._draw())
        if on_seek:
            self.bind("<Button-1>", lambda e: self._seek(e, False))
            self.bind("<B1-Motion>", lambda e: self._seek(e, False))
            self.bind("<ButtonRelease-1>", lambda e: self._seek(e, True))
            self.bind("<Enter>", lambda e: self._set_hover(True))
            self.bind("<Leave>", lambda e: self._set_hover(False))

    def _set_hover(self, on):
        self._hover = on
        self._draw()

    def _seek(self, e, done):
        w = max(1, self.winfo_width())
        frac = max(0.0, min(1.0, e.x / w))
        self.on_seek(frac, done)

    def set(self, frac):
        self.frac = max(0.0, min(1.0, frac))
        self._draw()

    def set_mark(self, frac):
        self.mark = None if frac is None else max(0.0, min(1.0, frac))
        self._draw()

    def _draw(self):
        self.delete("all")
        w, H = self.winfo_width(), self.winfo_height()
        h = S(6) if (self.on_seek and self._hover) else S(4)
        y0 = (H - h) / 2
        round_rect(self, 0, y0, w, y0 + h, h / 2, fill=T["surf4"], outline="")
        if self.frac > 0:
            round_rect(self, 0, y0, max(h, w * self.frac), y0 + h, h / 2, fill=self.color,
                       outline="")
        if self.on_seek:
            f = self.mark if self.mark is not None else (self.frac if self._hover else None)
            if f is not None:
                x, r = w * f, S(6)
                self.create_oval(x - r, H / 2 - r, x + r, H / 2 + r, fill=T["fg"],
                                 outline=self.color, width=S(2))


# ---------------------------------------------------------------- Dot / Keycap
class Dot(tk.Canvas):
    def __init__(self, parent, color="faint", size=8):
        s = S(size)
        super().__init__(parent, width=s, height=s, bg=bg_of(parent), highlightthickness=0, bd=0)
        self.s = s
        self.set(color)

    def set(self, color):
        self.delete("all")
        self.create_oval(0, 0, self.s - 1, self.s - 1, fill=T.get(color, color), outline="")


class Keycap(tk.Canvas):
    def __init__(self, parent, text):
        self.font = tkfont.Font(font=F["mono_s"])
        super().__init__(parent, height=S(18), bg=bg_of(parent), highlightthickness=0, bd=0)
        self.set(text)

    def set(self, text):
        w = self.font.measure(text) + S(10)
        self.configure(width=w)
        self.delete("all")
        round_rect(self, 0, 0, w - 1, S(18) - 1, S(5), fill=T["surf3"], outline=T["hair2"])
        self.create_text(w / 2, S(9), text=text, fill=T["fg2"], font=self.font)


# ---------------------------------------------------------------- Group (grouped settings list)
class Card(tk.Canvas):
    """A rounded glass card. Put children in .inner (its bg is the card fill).

    grow=False: the card is as tall as its content.  grow=True: the content is
    stretched to whatever size the card is given (tables, text boxes)."""

    def __init__(self, parent, fill="card", radius=14, grow=False, rim="hair2", spec=True):
        super().__init__(parent, bg=bg_of(parent), highlightthickness=0, bd=0,
                         width=S(40), height=S(40))
        self.fill, self.rim = T.get(fill, fill), T.get(rim, rim)
        self.r, self.grow, self.spec = S(radius), grow, spec
        self.inset = max(S(4), int(self.r * 0.32) + 1)
        self.inner = tk.Frame(self, bg=self.fill, bd=0, highlightthickness=0)
        self.win = self.create_window(self.inset, self.inset, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._inner_changed)
        self.bind("<Configure>", self._changed)

    def _inner_changed(self, _e=None):
        want_w = self.inner.winfo_reqwidth() + 2 * self.inset
        if int(self.cget("width")) != want_w:
            self.configure(width=want_w)
        want_h = self.inner.winfo_reqheight() + 2 * self.inset
        if int(self.cget("height")) != want_h:
            self.configure(height=want_h)

    def _changed(self, e):
        w, h, i = e.width, e.height, self.inset
        kw = {"width": max(1, w - 2 * i)}
        if self.grow:
            kw["height"] = max(1, h - 2 * i)
        self.itemconfigure(self.win, **kw)
        self.delete("shape")
        round_rect(self, 0, 0, w - 1, h - 1, self.r, fill=self.rim, outline="", tags="shape")
        round_rect(self, 1, 1, w - 2, h - 2, self.r - 1, fill=self.fill, outline="",
                   tags="shape")
        if self.spec:
            self.create_line(self.r, 1, w - self.r, 1, fill=T["spec"], tags="shape")
        self.tag_lower("shape")


class Group:
    """A card of hairline-separated rows: label (+hint) left, control right."""

    def __init__(self, parent, title=None):
        self.outer = frame(parent)
        if title:
            label(self.outer, title, "small", "muted").pack(anchor="w", pady=(0, S(6)),
                                                           padx=S(6))
        self.card = Card(self.outer)
        self.card.pack(fill="both", expand=True)
        self.f = self.card.inner
        self.f.columnconfigure(0, weight=1)
        self.n = 0

    def pack(self, **kw):
        self.outer.pack(**kw)
        return self

    def grid(self, **kw):
        self.outer.grid(**kw)
        return self

    def row(self, text, hint=None):
        f = self.f
        if self.n:
            hairline(f).grid(row=2 * self.n - 1, column=0, columnspan=2, sticky="we",
                             padx=(S(12), S(12)))
        r = 2 * self.n
        left = frame(f)
        left.grid(row=r, column=0, sticky="w", padx=(S(12), S(12)), pady=S(6))
        label(left, text, "body", "fg").pack(anchor="w")
        if hint:
            label(left, hint, "small", "muted").pack(anchor="w", pady=(S(1), 0))
        right = frame(f)
        right.grid(row=r, column=1, sticky="e", padx=(0, S(12)), pady=S(6))
        self.n += 1
        return right

    def body(self):
        """A full-width slot (for content that isn't label/control)."""
        f = self.f
        if self.n:
            hairline(f).grid(row=2 * self.n - 1, column=0, columnspan=2, sticky="we",
                             padx=S(12))
        b = frame(f)
        b.grid(row=2 * self.n, column=0, columnspan=2, sticky="we", padx=S(12), pady=S(10))
        self.n += 1
        return b


class NavPill(tk.Canvas):
    """Sidebar item: a glass pill when active, a soft tint on hover."""

    def __init__(self, parent, text, command, icon=None):
        super().__init__(parent, height=S(34), bg=bg_of(parent), highlightthickness=0, bd=0)
        self.text, self.command, self.icon = text, command, icon
        self.badge, self.active, self.hover = "", False, False
        self.font = tkfont.Font(font=F["body"])
        self.bfont = tkfont.Font(font=F["mono_s"])
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False))
        self.bind("<ButtonRelease-1>", lambda e: command())
        self.bind("<Configure>", lambda e: self.draw())

    def _set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = max(self.winfo_width(), 40), max(self.winfo_height(), S(34))
        r = h / 2
        if self.active:
            round_rect(self, 0, 0, w - 1, h - 1, r, fill=T["hair2"], outline="")
            round_rect(self, 1, 1, w - 2, h - 2, r - 1, fill=T["surf4"], outline="")
            self.create_line(r, 1, w - r, 1, fill=T["spec"])
        elif self.hover:
            round_rect(self, 0, 0, w - 1, h - 1, r, fill=T["surf3"], outline="")
        fg = T["fg"] if self.active else (T["fg2"] if self.hover else T["muted"])
        tx = S(16)
        if self.icon:
            # accent-tinted when active, a hint of accent on hover
            ic = (T["focus_hi"] if self.active
                  else mix(T["fg2"], T["focus_hi"], 0.35) if self.hover else T["muted"])
            isz = S(18)
            icons.draw_icon(self, self.icon, S(14) + isz / 2, h / 2 + icon_dy(self.font),
                            isz, ic)
            tx = S(14) + isz + S(11)
        self.create_text(tx, h / 2, text=self.text, fill=fg, font=self.font, anchor="w")
        if self.badge:
            bw = self.bfont.measure(self.badge) + S(12)
            x2 = w - S(8)
            round_rect(self, x2 - bw, h / 2 - S(9), x2, h / 2 + S(9), S(9),
                       fill=T["focus"], outline="")
            self.create_text(x2 - bw / 2, h / 2, text=self.badge, fill="#ffffff",
                             font=self.bfont)


class Segmented(tk.Canvas):
    """Pill segmented control: a glass track with the chosen option raised."""

    def __init__(self, parent, options, command=None):
        self.font = tkfont.Font(font=F["btn"])
        self.options, self.command, self.index = options, command, 0
        self.ws = [self.font.measure(o) + S(28) for o in options]
        self.h = S(30)
        super().__init__(parent, width=sum(self.ws) + S(6), height=self.h, bg=bg_of(parent),
                         highlightthickness=0, bd=0)
        self.bind("<ButtonRelease-1>", self._click)
        self._draw()

    def _click(self, e):
        x = S(3)
        for i, w in enumerate(self.ws):
            if x <= e.x < x + w:
                if i != self.index:
                    self.index = i
                    self._draw()
                    if self.command:
                        self.command(i)
                return
            x += w

    def _draw(self):
        self.delete("all")
        w, h = sum(self.ws) + S(6), self.h
        round_rect(self, 0, 0, w - 1, h - 1, h / 2, fill=T["field"], outline="")
        x = S(3)
        for i, (opt, ow) in enumerate(zip(self.options, self.ws)):
            if i == self.index:
                r = (h - S(6)) / 2
                round_rect(self, x, S(3), x + ow, h - S(3), r, fill=T["surf4"], outline="")
                self.create_line(x + r, S(3) + 1, x + ow - r, S(3) + 1, fill=T["spec"])
            self.create_text(x + ow / 2, h / 2, text=opt, font=self.font,
                             fill=T["fg"] if i == self.index else T["muted"])
            x += ow


# ---------------------------------------------------------------- glass shell
def glass_pane(cv, x1, y1, x2, y2, r, tag, fill=None):
    """Draw an outer glass pane on the backdrop canvas."""
    fill = fill or T["surf"]
    round_rect(cv, x1, y1, x2, y2, r, fill=T["rim"], outline="", tags=tag)
    round_rect(cv, x1 + 1, y1 + 1, x2 - 1, y2 - 1, r - 1, fill=fill, outline="", tags=tag)
    cv.create_line(x1 + r, y1 + 1, x2 - r, y1 + 1, fill=T["spec"], tags=tag)


def make_backdrop(w, h):
    """The blurred colour field as a PhotoImage (needs pygame). Returns (image, top_colour)
    or (None, None) when pygame isn't there; the window then stays plain dark."""
    try:
        import os
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        import pygame
    except Exception:
        return None, None
    w, h = max(8, int(w)), max(8, int(h))
    sw = 72
    sh = max(4, int(sw * h / w))
    small = pygame.Surface((sw, sh))
    aspect = w / h
    for y in range(sh):
        fy = (y + 0.5) / sh
        for x in range(sw):
            fx = (x + 0.5) / sw
            r, g, b = BACKDROP_BASE
            for bx, by, rad, (cr, cg, cb) in BACKDROP_BLOBS:
                d = (((fx - bx) * aspect) ** 2 + (fy - by) ** 2) ** 0.5 / (rad * 1.25)
                k = max(0.0, 1.0 - d) ** 2 * 0.62
                r, g, b = r + cr * k, g + cg * k, b + cb * k
            small.set_at((x, y), (min(255, int(r)), min(255, int(g)), min(255, int(b))))
    big = pygame.transform.smoothscale(pygame.transform.smoothscale(small, (sw * 4, sh * 4)),
                                       (w, h))
    data = pygame.image.tobytes(big, "RGB")
    img = tk.PhotoImage(data=b"P6 %d %d 255\n" % (w, h) + data, format="PPM")
    top = small.get_at((sw // 2, 0))
    return img, "#%02x%02x%02x" % (top[0], top[1], top[2])


def page_header(parent, title, sub=None):
    """Title + subtitle on the left; returns the right-hand slot for actions."""
    h = frame(parent)
    h.pack(fill="x", pady=(0, S(16)))
    right = frame(h)
    right.pack(side="right", anchor="n", pady=(S(2), 0))
    left = frame(h)
    left.pack(side="left", fill="x", expand=True)
    label(left, title, "title", "fg").pack(anchor="w")
    if sub:
        label(left, sub, "body", "muted", wraplength=S(460)).pack(anchor="w", pady=(S(3), 0))
    return right


def placeholder(entry, var, text):
    """Grey hint text inside an empty ttk.Entry."""
    state = {"on": False}

    def show(_e=None):
        if not var.get():
            state["on"] = True
            entry.configure(foreground=T["faint"])
            var.set(text)

    def hide(_e=None):
        if state["on"]:
            state["on"] = False
            var.set("")
            entry.configure(foreground=T["fg"])

    entry.bind("<FocusIn>", hide, add="+")
    entry.bind("<FocusOut>", show, add="+")
    show()
    return lambda: "" if state["on"] else var.get()
