"""Size live controls without reconstructing the page or running commands.

Tk fonts are named per Tcl interpreter.  Pixel sizes include the system DPI
exactly once.  A manual percentage multiplies the automatic viewport scale.
"""
from tkinter import font as tkfont
import tkinter as tk
from tkinter import ttk
from weakref import WeakSet

PERCENTAGES = (90, 100, 110, 125, 150)
BUTTONS = ("TButton", "Primary.TButton", "Danger.TButton", "Standby.TButton", "Flat.TButton",
           "Start.TButton", "Review.TButton")


def valid_percent(value):
    return value if type(value) is int and value in PERCENTAGES else 100


def viewport_scale(width, height, dpi, percent=100):
    """Respect the Windows zoom without shrinking below a readable base."""
    dpi_factor = min(2.5, max(1., dpi / 96.))
    # Use both axes so maximising a short window does not fill it with chrome.
    ratio = .76 * width / 1366 + .24 * height / 800
    auto = min(1.95, max(.90, (ratio ** .52) * (dpi_factor ** .48)))
    return round(auto * valid_percent(percent) / 100, 2)


def _controller(widget):
    return getattr(widget._root(), "_sizing061", None)


def scale_of(widget):
    c = _controller(widget)
    return c.scale if c else 1.


def scaled_font(widget, spec):
    c = _controller(widget)
    if c and isinstance(spec, tuple) and len(spec) >= 2 and isinstance(spec[1], int):
        return c.font(*spec)
    return spec


def register_card(widget):
    c = _controller(widget)
    widget.is_card061 = True
    if c:
        c.cards.add(widget)
        c.pad_card(widget)


class Sizing:
    def __init__(self, root, family, style, percent=100):
        self.root, self.family, self.style = root, family, style
        self.fonts, self.cards = {}, WeakSet()
        self.percent = valid_percent(percent)
        self.dpi = root.winfo_fpixels("1i")
        self.scale = 1.
        self.width = self.height = 0
        self.changed = None
        self.pending = None
        self.caption = tk.StringVar(root)
        self.zoom_prefix = "A"
        root._sizing061 = self
        # Keeping live references makes the Tcl option database work for
        # newly created widgets as well as widgets already on the screen.
        default = self.font(family, 10)
        root.option_add("*Font", default)
        root.option_add("*TEntry.font", default)
        root.option_add("*TCombobox.font", default)
        root.option_add("*Listbox.font", default)
        style.configure(".", font=default)
        for key in BUTTONS:
            style.configure(key, font=self.font(family, 10, "normal" if key in ("Flat.TButton","TButton") else "bold"))
        style.configure("TMenubutton", font=default)
        style.configure("Treeview", font=default)
        style.configure("Treeview.Heading", font=self.font(family,10,"bold"))
        self.resize(force=True)
        root.bind("<Configure>", self._event, add="+")

    def font(self, family, points, weight="normal", *attrs):
        key = (family, points, weight, *attrs)
        if key not in self.fonts:
            self.fonts[key] = tkfont.Font(root=self.root, family=family,
                size=self._pixels(points), weight="bold" if "bold" in key[2:] else "normal",
                slant="italic" if "italic" in key[2:] else "roman")
        return self.fonts[key]

    def _pixels(self, points):
        return -max(11, round(points * 96/72 * self.scale))

    def _event(self, event):
        if event.widget is self.root and self.pending is None:
            self.pending = self.root.after_idle(self._flush)

    def _flush(self):
        self.pending = None
        self.resize()

    def choose(self, percent):
        self.percent = valid_percent(percent)
        self.caption.set(f"{self.zoom_prefix} {self.percent}%")
        self.resize(force=True)

    def pad_card(self, pane):
        pad = min(1.5, self.scale) if self.width >= 1080 else .7
        pane.configure(padx=round(15*pad), pady=round(12*pad))

    def resize(self, force=False):
        root = self.root
        w, h = root.winfo_width(), root.winfo_height()
        if w < 10:
            w, h = min(1380,root.winfo_screenwidth()-24), min(880,root.winfo_screenheight()-95)
        if (w,h)==(self.width,self.height) and not force:
            return
        self.width, self.height = w, h
        next_scale = viewport_scale(w,h,self.dpi,self.percent)
        if next_scale != self.scale or force:
            self.scale = next_scale
            for key, font in self.fonts.items():
                px = self._pixels(key[1])
                if font.cget("size") != px:
                    font.configure(size=px)
            factor = min(1.55,self.scale)
            tight = w < 1100 or h < 660
            dx,dy = (7,5) if tight else (11,7)
            spacing = round(dx*factor),round(dy*factor)
            for key in BUTTONS:
                self.style.configure(key, padding=spacing)
            self.style.configure("TMenubutton",padding=(max(3,spacing[0]-4),spacing[1]))
            for key in ("TEntry","TCombobox"):
                self.style.configure(key,padding=round((4 if tight else 5)*factor),arrowsize=round(14*factor))
            self.style.configure("TNotebook.Tab",padding=spacing)
            self.style.configure("Treeview.Heading",padding=(spacing[1],spacing[1]))
            height = self.font(self.family, 10).metrics("linespace")
            self.style.configure("Treeview",rowheight=max(height+8,round(34*self.scale)))
            for card in list(self.cards):
                if card.winfo_exists():
                    self.pad_card(card)
            self.root.event_generate("<<ScaleChanged>>", when="tail")
        if self.changed is not None:
            self.changed()


def text_control(parent, app):
    """Menu available before and after handover, even with no devices."""
    control = _controller(parent)
    control.zoom_prefix = app.T("字級","Text")
    control.caption.set(f"{control.zoom_prefix} {control.percent}%")
    box = ttk.Menubutton(parent, textvariable=control.caption, takefocus=True, width=-4)
    menu = tk.Menu(box, tearoff=False)
    def pick(value):
        # Save with the next normal workspace write. Zoom never commits a
        # draft, opens a port, accepts a safety prompt or restarts a page.
        app.data["zoom061"] = value
        control.choose(value)
    for value in PERCENTAGES:
        name = app.T("自動", "Auto") if value == 100 else f"{value}%"
        menu.add_command(label=app.T("文字大小  ", "Text size  ") + name,
                         command=lambda v=value:pick(v))
    box.configure(menu=menu)
    box.size_menu = menu
    return box


def paired_cards(inner):
    """Find ordinary two-column card grids without touching custom grids."""
    result = []
    for group in inner.winfo_children():
        cards = group.grid_slaves()
        if not cards or not all(getattr(c, "is_card061", False) for c in cards):
            continue
        cells = [(c,c.grid_info()) for c in cards]
        if {int(info["column"]) for c,info in cells} != {0,1}:
            continue
        if any(int(info["columnspan"]) != 1 or int(info["rowspan"]) != 1 for c,info in cells):
            continue
        if not any(c.winfo_reqwidth()>220 for c in cards) and not group.grid_columnconfigure(1)["weight"]:
            continue
        result.append(CardGroup(group, cells))
    return result


class CardGroup:
    """Move existing cards intact. Comboboxes retain their text and focus."""
    def __init__(self, parent, cells):
        self.parent, self.cells = parent, cells
        self.right = parent.columnconfigure(1)
        self.narrow = False

    def fit(self, available, scale):
        if not self.parent.winfo_exists():
            return
        narrow = available < max(725, round(775*scale))
        if self.narrow == narrow:
            return
        self.narrow = narrow
        self.parent.columnconfigure(1, **(dict(weight=0,minsize=0,pad=0,uniform="") if narrow else self.right))
        for card, info in self.cells:
            if not card.winfo_exists():
                continue
            if narrow:
                card.grid_configure(row=2*int(info["row"])+int(info["column"]),column=0,
                                    padx=0,pady=(0,8))
            else:
                card.grid_configure(**{k:info[k] for k in ("row","column","padx","pady")})


def fit_dialog(window, owner):
    """Allow the warning to rewrap before placing the cancel and yes buttons."""
    # Use wider lines at higher DPI/zoom. Hard Return must show its full
    # warning and both decisions without depending on a scrollbar.
    screen_w, screen_h = window.winfo_screenwidth(), window.winfo_screenheight()
    usable = max(340, screen_w-130)
    scale = max(1.,scale_of(owner))
    labels = []
    stack = [window]
    while stack:
        child = stack.pop()
        stack.extend(child.winfo_children())
        if isinstance(child,tk.Label):
            raw = child.cget("wraplength")
            if raw and (width:=child.winfo_pixels(raw))>0:
                labels.append(child)
                child.configure(wraplength=min(usable,round(width*scale)))
    window.update_idletasks()
    if window.winfo_reqheight() > screen_h-90:
        for child in labels:
            child.configure(wraplength=usable)
        window.update_idletasks()
    w,h=window.winfo_reqwidth(),window.winfo_reqheight()
    px=owner.winfo_rootx()+(owner.winfo_width()-w)//2
    py=owner.winfo_rooty()+(owner.winfo_height()-h)//2
    if 0 <= owner.winfo_rootx() < screen_w and 0 <= owner.winfo_rooty() < screen_h:
        px=max(0,min(px, screen_w-w-14))
        py=max(0,min(py, screen_h-h-72))
        window.geometry(f"+{px}+{py}")


def fit_tables(inner):
    """Stretch Treeview columns inside their slot, never the whole page.

    A theme change can promote previously stretched widths to the new Tk
    requested width. Preserve table height and let the *parent* set width.
    """
    stack = [inner]
    while stack:
        holder = stack.pop()
        children = holder.winfo_children()
        stack.extend(children)
        if not children or not all(isinstance(w,(ttk.Treeview,ttk.Scrollbar)) for w in children):
            continue
        table = next((w for w in children if isinstance(w,ttk.Treeview)),None)
        if table is None or holder.winfo_manager()!="pack" or table.winfo_manager()!="pack":
            continue
        def adjust(event=None, container=holder, tree=table):
            height=tree.winfo_reqheight()
            if height>1 and container.winfo_pixels(container["height"])!=height:
                container.configure(height=height)
        holder.pack_propagate(False)
        holder.configure(width=1)
        adjust()
        table.bind("<<ThemeChanged>>",adjust,add="+")
        table.bind("<Configure>",adjust,add="+")


def text_limits(inner):
    """Collect fixed-width text hints and generously spaced label rows."""
    def padding_of(widget):
        pair=widget.pack_info().get("padx",0)
        if isinstance(pair,(tuple,list)):
            return pair
        return widget.tk.splitlist(str(pair))
    stack, hints, gaps = [inner], [], []
    while stack:
        parent=stack.pop()
        kids=parent.winfo_children()
        stack.extend(kids)
        for w in kids:
            if not isinstance(w,tk.Label) or w.winfo_manager()!="pack":
                continue
            wrap=w.cget("wraplength")
            if wrap and w.winfo_pixels(wrap)>530 and not w.bind("<Configure>"):
                hints.append((w,w.winfo_pixels(wrap)))
            if len(kids)>3 and w.pack_info().get("side")=="left":
                padding=padding_of(w)
                if len(padding)==2 and str(padding[0])=="0" and str(padding[1]).isdigit() and int(padding[1])>=24:
                    gaps.append((w,int(padding[1])))
    def fit(width):
        for label,preferred in hints:
            if label.winfo_exists():
                target=min(preferred,max(180,width-78))
                if label.winfo_pixels(label["wraplength"])!=target:
                    label.configure(wraplength=target)
        for label,pad in gaps:
            if label.winfo_exists() and label.winfo_manager()=="pack":
                gap=8 if width<820 else pad
                old=padding_of(label)
                if len(old)==2 and int(old[1])!=gap:
                    label.pack_configure(padx=(0,gap))
    return fit
