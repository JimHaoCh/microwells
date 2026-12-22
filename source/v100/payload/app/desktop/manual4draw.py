"""Clickable port map and plunger gauge for Manual Control. All values are readbacks."""
from math import sin, cos, pi
import tkinter.font as tf
from desktop.widgets import tk, FONT, WHITE, INK, MUTED, LINE, BLUE, TEAL, fmt

COLD = "#F2F7FA"
PALE = "#E5F5F4"
PORT_COLORS = ("#007C85", "#2459A6", "#634EAF", "#B2467C", "#8A592A", "#237A59", "#146A9A", "#A55120")


def cut(font, text, limit):
    if font.measure(text) <= limit:
        return text
    while text and font.measure(text + "…") > limit:
        text = text[:-1]
    return text + "…"


class Selector(tk.Canvas):
    """Schematic port order. Clicking a port ONLY changes the proposed target."""
    def __init__(self, parent, T, names, choose):
        self.s = min(2.5, max(1., parent.winfo_fpixels("1i") / 96.))
        super().__init__(parent, width=int(300*self.s), height=int(254*self.s), bg=WHITE,
                         bd=0, highlightthickness=0)
        self.T, self.names, self.choose = T, names, choose
        self.on_hover = None
        self.small = tf.Font(self, family=FONT, size=9)
        self.textfont = tf.Font(self, family=FONT, size=10, weight="bold")
        self.current, self.target, self.allowed = None, None, False
        self.bind("<Configure>", self.paint)

    def update_status(self, current, target, allowed):
        self.current, self.target, self.allowed = current, target, allowed
        self.paint()

    def paint(self, _=None):
        self.delete("all")
        self.configure(cursor="")
        w, h, s = self.winfo_width(), self.winfo_height(), self.s
        if w < 50 or h < 100:
            return
        cx, cy = w / 2, h / 2
        ring, r = min(100*s, h/2-24*s, w/3.38), 19*s
        def disc(x, y, radius, bg, fg="", width=1, tags=()):
            self.create_oval(x-radius, y-radius, x+radius, y+radius, fill=bg, outline=fg, width=width, tags=tags)
        disc(cx, cy, ring*.94, COLD, "#D7E4EA")
        disc(cx, cy, ring*.67, "#EAF1F5", "#CFDFE7")
        for p in range(1, 9):
            angle = (p-1)*pi/4
            dx, dy = sin(angle), -cos(angle)
            x, y = cx+dx*ring, cy+dy*ring
            active, proposed = p == self.current, p == self.target
            tag = "port-"+str(p)
            color = TEAL if active else BLUE if proposed else "#C9D9E3"
            self.create_line(cx, cy, x, y, width=(6 if active else 3 if proposed else 1.5)*s,
                             fill=color, dash=(5,4) if proposed else ())
            if active or proposed:
                disc(x, y, r+4*s, PALE if active else "#ECF2FF", color)
            fg, bg = (WHITE, TEAL) if active else (BLUE, "#E9F1FF") if proposed else (PORT_COLORS[p-1], WHITE)
            disc(x, y, r, bg, color if active or proposed else "#BFCCD9", 1 if active else 2, tag)
            self.create_text(x, y, text="P"+str(p), fill=fg, font=self.textfont, tags=tag)
            sign = 1 if dx >= -.01 else -1
            tx = x+sign*(r+11*s)
            limit = min(w-tx if sign>0 else tx, 124*s)-2*s
            ty = y - 6*s if p==1 else y + 6*s if p==5 else y
            if p in (3,7) and limit < self.small.measure(self.names[p]):
                tx, ty = x-17*s*sign, y+33*s
                limit = min(w-tx if sign>0 else tx, 90*s)-1
            if limit > 20*s:
                short = cut(self.small, self.names[p], limit)
                self.create_text(tx, ty, text=short, anchor="w" if sign>0 else "e", fill=TEAL if active else INK,
                                 font=self.small, tags=tag)
            if self.allowed and not active:
                self.tag_bind(tag, "<Button-1>", lambda event, pid=p: self.choose(pid))
            self.tag_bind(tag, "<Enter>", lambda event, pid=p: self.hover(pid))
            self.tag_bind(tag, "<Leave>", lambda event: self.hover(None))
        disc(cx, cy, 37*s, WHITE, LINE)
        self.create_text(cx, cy-9*s, text=self.T("目前", "Current"), font=self.small, fill=MUTED)
        self.create_text(cx, cy+9*s, text=f"P{self.current}" if self.current is not None else "—",
                         font=(FONT, 13, "bold"), fill=TEAL if self.current else MUTED)

    def hover(self, pid):
        self.configure(cursor="hand2" if pid and self.allowed and pid != self.current else "")
        if self.on_hover is not None:
            self.on_hover(pid)


class Gauge(tk.Canvas):
    """Plunger position, not delivered volume. Never paint an unknown value as zero."""
    def __init__(self, parent, capacity):
        self.s = min(2.5, max(1., parent.winfo_fpixels("1i") / 96.))
        super().__init__(parent, width=int(118*self.s), height=int(236*self.s), bg=COLD, highlightthickness=0, bd=0)
        self.capacity = capacity
        self.value = self.target = None
        self.bind("<Configure>", self.paint)

    def show(self, value, target=None):
        self.value, self.target = value, target
        self.paint()

    def paint(self, _=None):
        self.delete("all")
        w, h, s = self.winfo_width(), self.winfo_height(), self.s
        if w < 40 or h < 80:
            return
        l, r, top, end = 19*s, 48*s, 24*s, h-24*s
        middle = (l+r)/2
        def y(n):
            return end-(end-top)*(min(max(n, 0), self.capacity)/self.capacity)
        self.create_rectangle(middle-5*s, top-10*s, middle+5*s, top, fill=INK, outline="")
        self.create_rectangle(l-5*s, top-3*s, r+5*s, top+2*s, fill=INK, outline="")
        self.create_rectangle(l, top, r, end, fill=WHITE, outline="#98B0C3", width=2)
        self.create_rectangle(l-5*s, end, r+5*s, end+3*s, fill=INK, outline="")
        self.create_rectangle(middle-4*s, end+3*s, middle+4*s, end+10*s, fill=INK, outline="")
        if self.value is None:
            self.create_text(middle, (top+end)/2, text="?", font=(FONT, 14,"bold"), fill=MUTED)
        else:
            pos = y(self.value)
            if self.value:
                self.create_rectangle(l+2, pos, r-2, end-1, fill="#8ED7D1", outline="")
                self.create_rectangle(l+2, pos, l+6*s, end-1, fill="#C4ECE9", outline="")
            self.create_rectangle(middle-3*s, top, middle+3*s, pos, fill="#B5CAD4", outline="")
            self.create_rectangle(l+1, pos-3*s, r-1, pos+2*s, fill=TEAL, outline="")
        for i in range(21):
            n = self.capacity*i/20
            pos = y(n)
            self.create_line(r+4*s, pos, r+(13 if i%4==0 else 8)*s, pos, fill="#657F94")
            if i%4 == 0:
                self.create_text(r+17*s, pos, text=fmt(round(n,1)), fill=MUTED, anchor="w", font=(FONT,9))
        if self.target is not None and self.target != self.value:
            pos = y(self.target)
            self.create_line(l-4*s, pos, r+4*s, pos, fill=BLUE, width=2, dash=(3,2))
