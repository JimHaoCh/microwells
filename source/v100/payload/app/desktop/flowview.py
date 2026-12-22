"""Read-only Tk schematic. Only decorative chevrons move between snapshots."""
from math import pi, sin, cos
from time import monotonic
from tkinter.font import Font

from desktop import glyphs
from desktop.responsive061 import scale_of
from desktop.flowstate import frame, MAX_VISUAL_AGE
from desktop.manual4draw import PORT_COLORS, cut
from desktop.widgets import (tk, row, label, button, INK, MUTED, TEAL, BLUE, LINE, AMBER, RED,
                             WHITE, FONT, fmt)

LABELS = {
    "idle": ("待機", "Idle"), "preflight": ("啟動檢查", "Preflight checks"),
    "rechecking": ("重查柱泵", "Rechecking"), "confirming": ("核對位置", "Checking position"),
    "aspirate": ("抽液", "Draw"), "dispense": ("排液", "Dispense"),
    "select": ("切換閥位", "Switching valve"), "pulse_off": ("脈衝間隔", "Pulse interval"),
    "paused": ("已暫停", "Paused"), "checkpoint": ("等待確認", "Checkpoint"),
    "wait": ("等待中", "Waiting"), "completed": ("已完成", "Completed"),
    "unconfirmed": ("待確認回讀", "Awaiting readback"), "mismatch": ("閥位不符", "Valve mismatch"),
    "stopping": ("要求停止中", "Stop requested"), "fault": ("異常中斷", "Fault"),
    "stopped": ("流程中止", "Run stopped"), "interrupted": ("中斷", "Interrupted"),
}
ROLES = {"reagent": ("試劑", "Reagent"), "chip": ("晶片", "Chip"), "wash": ("清洗液", "Wash"),
         "waste": ("廢液", "Waste"), "unused": ("未使用", "Unused")}
FILL = "#F1F7FA"


class FlowView:
    def __init__(self, parent, app):
        self.T = app.T
        self.app = app
        self.options = app.data
        self.scene = None
        self.timer = None
        self.hover = self.pinned = None
        self.ports = {}
        self.enabled = self.options.get("flowAnimation", True) is not False
        self.phase = 0.0
        self.at = monotonic()
        bar = row(parent, pady=(0, 4))
        self.head = label(bar, "", 12, TEAL, True)
        self.head.pack(side="left")
        self.toggle = button(bar, self._caption(), self.switch, "flat")
        self.toggle.pack(side="right")
        self.detail = label(bar, "", 9, MUTED, width=1, wraplength=210)
        self.detail.pack(side="left", fill="x", expand=True, padx=10)
        self.detail.bind("<Configure>", lambda ev: self.detail.configure(wraplength=max(80, ev.width - 5)))
        self.scale = scale_of(parent)
        self.direction = 0
        self.deadline = 0.
        self.port_font = Font(root=parent, family=FONT, size=9)
        self.c = tk.Canvas(parent, height=round(181*self.scale), width=1, bg=FILL, highlightthickness=0)
        self.c.pack(fill="x")
        self.c.bind("<Destroy>", self.cancel)
        self.c.bind("<Motion>", self._hover)
        self.c.bind("<Leave>", lambda _: self._show(None))
        self.c.bind("<Button-1>", self._pin)
        self.c.bind("<Configure>", self._resize)
        self.centers = {}
        self.snapshot = None

    def _caption(self):
        return self.T("關閉動畫", "Hide motion") if self.enabled else self.T("開啟動畫", "Show motion")

    def switch(self):
        self.enabled = not self.enabled
        self.options["flowAnimation"] = self.enabled
        self.toggle.configure(text=self._caption())
        self.cancel()
        self._play()

    def _port_at(self, event):
        return next((n for n, (x, y) in self.centers.items()
                     if (event.x-x)**2 + (event.y-y)**2 <= (15*self.scale)**2), None)

    def _hover(self, event):
        self._show(self._port_at(event))

    def _pin(self, event):
        port = self._port_at(event)
        self.pinned = port if port != self.pinned else None
        self._show(port, force=True)

    def _show(self, port, force=False):
        if not force and self.hover == port:
            return
        self.hover = port
        self.c.configure(cursor="hand2" if port else "")
        pid = port or self.pinned
        if pid in self.ports:
            item = self.ports[pid]
            title = self.T(*ROLES.get(item["role"], ROLES["unused"]))
            name = item.get("name", "")
            suffix = self.T("  ·  已釘選", "  ·  Pinned") if pid == self.pinned else ""
            self.detail.configure(text=f"P{pid}   {title}   {name[:16]}{'…' if len(name)>16 else ''}{suffix}", fg=INK)
        else:
            self.detail.configure(text=self.T("指向孔位看名稱，點一下釘選說明。", "Hover for port details. Click to pin."), fg=MUTED)
        self.c.itemconfigure("focus-ring", state="hidden")
        if pid in self.centers:
            x, y = self.centers[pid]
            r = 15 * self.scale
            self.c.coords("focus-ring", x-r, y-r, x+r, y+r)
            self.c.itemconfigure("focus-ring", state="normal")

    def _resize(self, event):
        if self.snapshot:
            # Redrawing a stale snapshot must never refresh a motion arrow.
            s, project = self.snapshot
            self.update(s, project, _redraw=True)

    def update(self, s, project, *, _redraw=False):
        if _redraw:
            age = monotonic() - self.observed_at
            s = dict(s)
            for key in ("pumpAgeSeconds", "valveAgeSeconds"):
                if type(s.get(key)) in (int, float):
                    s[key] += age
        else:
            self.snapshot = s, project
            self.observed_at = monotonic()
        cap = project["hardware"]["capacityUl"]
        view = frame(s, cap)
        w = self.c.winfo_width()
        if w < 100:
            return
        # Layout and glyphs share the window zoom, with a width constraint
        # so the endpoints and rotor retain separate, legible hit targets.
        scale = min(scale_of(self.c), max(.80, w/450))
        if self.scale != scale:
            self.scale = scale
            self.c.configure(height=round(181 * scale))
        changed_run = getattr(self, "run", None) != s.get("runId")
        if changed_run:
            self.pinned = self.hover = None
        self.run = s.get("runId")
        signature = (w, self.scale, self.run, view.activity, view.target, view.valve, cap,
                     tuple((p["id"], p["name"], p["role"]) for p in project["ports"]))
        self.direction = view.direction
        now = monotonic()
        self.deadline = now + (MAX_VISUAL_AGE - max(s["valveAgeSeconds"], s["pumpAgeSeconds"])
                               if self.direction else MAX_VISUAL_AGE)
        if signature != self.scene:
            self.cancel()
            self.scene = signature
            self.ports = {p["id"]: p for p in project["ports"]}
            self.at = now
            self.phase = 0.0
            self._draw(w, view)
            self._show(self.hover, force=True)
            self._play()
        elif self.direction and self.enabled and self.timer is None:
            self._play()
        self._piston(view.piston, cap)

    def cancel(self, *_):
        if self.timer is not None:
            self.c.after_cancel(self.timer)
            self.timer = None

    def _play(self):
        self.timer = None
        now = monotonic()
        if not self.enabled or not self.direction or now >= self.deadline:
            self.c.itemconfigure("flow-motion", state="hidden")
            return
        if self.c.winfo_viewable():
            self.phase = (self.phase + min(now-self.at, .15) / 1.45) % 1
            self.place(self.phase)
        self.at = now
        self.timer = self.c.after(40, self._play)

    def place(self, phase):
        """Translate a small fixed set of marks. Speed is schematic, never a measured rate."""
        cy = 83
        for i, (item, left, right) in enumerate(self.marks):
            t = (phase + (i % 3) / 3) % 1
            x = left + (t if self.direction == 1 else 1-t) * (right-left)
            self.c.coords(item, *(v*self.scale for v in (x-4*self.direction, cy-3, x, cy, x-4*self.direction, cy+3)))
            self.c.itemconfigure(item, state="normal" if .04 < t < .96 else "hidden")

    def _draw(self, w, view):
        # Canvas scale does not affect its fonts. Use the same pixel factor for both.
        w /= self.scale
        c, T, cy, cx = self.c, self.T, 83, .469*w
        c.delete("all")
        self.centers.clear()
        self.marks = []
        endpoint = view.target or view.valve
        record = self.ports.get(endpoint, {})
        role = record.get("role", "unused")
        color = PORT_COLORS[endpoint-1] if endpoint else TEAL
        tone = color if view.direction else MUTED
        warning = view.activity in ("unconfirmed", "mismatch", "fault", "stopping")
        headline = T(*LABELS[view.activity])
        if view.direction:
            port = f"P{endpoint}"
            pump = T("幫浦", "Pump")
            headline += "     " + (f"{port}  →  {pump}" if view.direction > 0 else f"{pump}  →  {port}")
        self.head.configure(text=headline, fg=RED if warning else tone)

        def pixels(size):
            return -max(10, round(size * 96/72 * self.scale))
        self.port_font.configure(size=pixels(9))
        def text(x, y, msg, fg=INK, bold=False, size=10, **kw):
            return c.create_text(x, y, text=msg, fill=fg, font=(FONT, pixels(size), "bold" if bold else "normal"), **kw)

        left = .111*w
        a, b = .748*w, .91*w
        self.bar = a, b, cy
        glyphs.endpoint(c, left, cy, role, 70, color if endpoint else MUTED, tags=("flow-end", "flow-"+role))
        name = record.get("name", "")
        caption = T("來源", "Source") if view.direction > 0 else T("目的地", "Destination") if view.direction < 0 else (
            T("目標", "Target") if view.target else T("孔位", "Port"))
        text(left, cy-53, caption, MUTED, size=9)
        text(left, cy+48, f"P{endpoint}" if endpoint else "—", tone, True, 11)
        text(left, 155, cut(self.port_font, name, .21*w*self.scale), INK, size=9)
        for start, end in ((left+33, cx-68), (cx+68, a-12)):
            c.create_line(start, cy, end, cy, fill=tone if view.direction else "#cbd9e3",
                          width=9 if view.direction else 3, capstyle="round",
                          dash=() if view.direction else (5, 5), tags="flow-track")
            if view.direction:
                for _ in range(3):
                    mark = c.create_line(0,0,0,0, fill=WHITE, width=2, capstyle="round",
                                         joinstyle="round", state="hidden", tags="flow-motion")
                    self.marks.append((mark, start+5, end-5))
                x = (start+end)/2
                c.create_line(x-14*view.direction, cy-19, x+14*view.direction, cy-19,
                              width=2, fill=tone, arrow="last", arrowshape=(9,10,4), tags="flow-arrow")
        c.create_oval(cx-66, cy-66, cx+66, cy+66, fill=WHITE, outline="#cadbe7", width=2)
        c.create_oval(cx-49, cy-49, cx+49, cy+49, outline=LINE, width=2)
        for i in range(1, 9):
            angle = (i-1)*pi/4
            x, y = cx+49*sin(angle), cy-49*cos(angle)
            self.centers[i] = x*self.scale, y*self.scale
            actual = view.valve == i
            target = view.target == i and (not actual or view.activity == "select")
            fg = tone if actual else AMBER if target else PORT_COLORS[i-1]
            if actual:
                c.create_line(cx, cy, x, y, fill=tone, width=6, capstyle="round", tags="flow-rotor")
            c.create_oval(x-12,y-12,x+12,y+12,fill=fg if actual else WHITE,
                          outline=AMBER if target else fg if actual else LINE, width=2, tags=f"valve-{i}")
            text(x,y,str(i), WHITE if actual else fg, True, 9)
        c.create_oval(cx-8, cy-8, cx+8, cy+8, fill=tone, outline=WHITE, width=2)
        c.create_oval(0,0,1,1, outline=BLUE, width=2, state="hidden", tags="focus-ring")
        caption = T("閥位回讀", "Valve readback")
        text(cx, 163, caption + (f"   P{view.valve}" if view.valve else "   —"), INK, True, 9)

        text((a+b)/2, cy-53, T("柱塞位置", "Piston position"), MUTED, size=9)
        c.create_line(a-12,cy,a,cy,fill=INK,width=5)
        c.create_rectangle(a,cy-19,b,cy+19,fill=WHITE,outline=INK,width=2)
        c.create_rectangle(0,0,0,0,fill="#94dccc" if view.direction >= 0 else "#b7d5f2", outline="", tags="flow-fill")
        for i in range(1,10):
            x = a+(b-a)*i/10
            c.create_line(x,cy-18,x,cy-(9 if i==5 else 13),fill=MUTED,width=1)
        c.create_line(b,cy-25,b,cy+25,fill=INK,width=3)
        for tag in ("plunger", "shaft"):
            c.create_line(0,0,0,0,fill=INK,width=5,capstyle="round",tags=tag)
        c.create_line(b+26,cy-14,b+26,cy+14,fill=INK,width=4,tags="grip")
        text((a+b)/2,cy+48,"",INK,True,12,tags="flow-value")
        text((a+b)/2,155,"",MUTED,size=9,tags="flow-capacity")
        c.scale("all", 0,0,self.scale,self.scale)

    def _piston(self, amount, cap):
        c = self.c
        a,b,cy = self.bar
        for tag in ("flow-fill", "shaft", "plunger", "grip"):
            c.itemconfigure(tag, state="hidden" if amount is None else "normal")
        if amount is not None:
            x = a+3 + (b-a-6)*amount/cap
            for tag, coords in (("flow-fill", (a+1,cy-18,x,cy+18)),
                                ("plunger", (x,cy-16,x,cy+16)),
                                ("shaft", (x,cy,b+26,cy))):
                c.coords(tag, *(v*self.scale for v in coords))
        c.itemconfigure("flow-value", text=fmt(amount)+" µL" if amount is not None else "—")
        c.itemconfigure("flow-capacity", text=self.T("滿行程  ", "Full stroke  ") + fmt(cap)+" µL")
