"""Session setup. The diagram edits a local copy, never a device or a saved experiment."""
from copy import deepcopy
from math import cos, sin, pi
from tkinter import font
from unicodedata import normalize

from desktop import model, welcome060, responsive061
from desktop.manual4draw import PORT_COLORS, cut
from desktop.widgets import (tk, FONT, WHITE, INK, MUTED, LINE, TEAL, PALE, RED,
                             label, card, row, entry, combo, button)


def check(ports, operator, T, original=None):
    """Use the protocol's UTF-16 limits, normalized uniqueness and port roles."""
    if not model._text(operator, 64) or any(c in operator for c in "\r\n\t"):
        raise ValueError(T("請輸入操作者姓名，最多 64 字。", "Enter an operator name (up to 64 characters)."))
    if original is not None and ports != original:
        raise ValueError(T("續跑時請沿用原孔位。", "Keep the original port map when resuming."))
    if len(ports) != 8 or {p["id"] for p in ports} != set(range(1, 9)):
        raise ValueError(T("需指定 P1 至 P8。", "Assign P1 to P8."))
    seen = {}
    for port in ports:
        i, role, name = port["id"], port["role"], port["name"]
        if i == 8 and role != "waste":
            raise ValueError(T("原設定的 P8 非廢液，無法沿用。", "The saved map does not assign P8 to waste."))
        if role not in model.ROLES or not model._text(name, 64, role == "unused"):
            raise ValueError(T(f"請檢查 P{i} 的功能及名稱，最多 64 字。", f"Check the role and name of P{i} (up to 64 characters)."))
        if role != "unused":
            key = normalize("NFKC", name.strip()).casefold()
            if key in seen:
                raise ValueError(T(f"P{seen[key]} 與 P{i} 名稱重複。", f"P{seen[key]} and P{i} have the same name."))
            seen[key] = i


class Map(tk.Canvas):
    """Clockwise P1–P8 schematic, matching the manual control page."""
    def __init__(self, parent, choose):
        super().__init__(parent, bg=WHITE, bd=0, highlightthickness=0, width=260, height=235)
        self.small = responsive061.scaled_font(self,(FONT,9))
        self.bold = responsive061.scaled_font(self,(FONT,10,"bold"))
        if isinstance(self.small,tuple):
            self.small = font.Font(self, family=FONT, size=9)
            self.bold = font.Font(self, family=FONT, size=10, weight="bold")
        self.configure(width=max(260, int((self.bold.measure("P8") + 18) / 0.16)))
        self.names, self.focused, self.editable = {}, None, False
        self.bind("<Configure>", self.draw)
        for i in range(1, 9):
            self.tag_bind(f"port-{i}", "<Button-1>", lambda e, p=i: choose(p) if self.editable else None)

    def draw(self, event=None):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 150 or h < 150 or not self.names:
            return
        cx, cy = w / 2, h / 2
        dot = max(14, self.bold.measure("P8") / 2 + 6)
        ring = min(0.21 * w, cy - dot - self.small.metrics("linespace") - 8)
        def disk(x, y, r, bg, stroke, width=1, tag=""):
            self.create_oval(x-r, y-r, x+r, y+r, fill=bg, outline=stroke, width=width, tags=tag)

        disk(cx, cy, ring, "#f0f6fa", "#c7d8e4", 2)
        disk(cx, cy, ring * .72, "#e5eef4", LINE)
        for i in range(1, 9):
            a = (i - 1) * pi / 4
            x, y = cx + ring * sin(a), cy - ring * cos(a)
            col = PORT_COLORS[i - 1]
            active = self.editable and self.focused == i
            tag = f"port-{i}"
            self.create_line(cx, cy, x, y, fill="#b2cbd9", width=2)
            if active:
                disk(x, y, dot + 4, PALE, col)
            disk(x, y, dot, col if active else WHITE, col, 2, tag)
            self.create_text(x, y, text=f"P{i}", fill=WHITE if active else col, font=self.bold, tags=tag)
            if i in (1, 5):
                tx, ty, anchor, limit = x, y + (-1 if i == 1 else 1) * (dot + 5), "s" if i == 1 else "n", w-8
            else:
                right = i < 5
                tx, ty, anchor = x + (dot + 7) * (1 if right else -1), y, "w" if right else "e"
                limit = (w - tx if right else tx) - 2
            self.create_text(tx, ty, anchor=anchor, text=cut(self.small, self.names[i][:65], limit),
                             fill=col if active else INK, font=self.small, tags=tag)
        disk(cx, cy, ring * .31, INK, WHITE, 2)
        self.create_text(cx, cy, text="X1", fill=WHITE, font=self.bold)


class Naming:
    def __init__(self, app, parent):
        self.app = app
        self.T = T = app.T
        self.resume = bool(app.resume060)
        keep = self.resume or app.keep060
        previous_page = getattr(app, "page", None)
        draft = getattr(previous_page, "draft", None) if isinstance(previous_page, Naming) else None
        if draft and (self.resume != previous_page.resume or app.project is not previous_page.source):
            draft = None
        self.source = app.project
        self.default = model.default_project(app.lang)["ports"]
        self.original = deepcopy(app.project["ports"] if keep else self.default)
        self.saved = {p["id"]: p for p in self.original}
        self.roles = dict(reagent=T("試劑","Reagent"), wash=T("清洗","Wash"), chip=T("晶片入口","Chip inlet"),
                          waste=T("廢液","Waste"), unused=T("未使用","Unused"))
        self.keys = {v:k for k,v in self.roles.items()}
        self.defaulted = not keep
        self.changing = True
        self.names, self.fields, self.functions, self.cache = {}, {}, {}, {}
        self.traces = []
        top = welcome060.steps_bar(parent,T,1)
        body = row(parent, pady=0)
        body.columnconfigure(0,weight=6,uniform="port")
        body.columnconfigure(1,weight=5,uniform="port")
        left, right = card(body), card(body)
        left.grid(row=0,column=0,sticky="nsew",padx=(0,12))
        right.grid(row=0,column=1,sticky="nsew")
        label(right,T("八通閥孔位示意","Eight-port valve map"),12,INK,True).pack(fill="x")
        self.dial = Map(right, self.focus_port)
        self.dial.pack(fill="both",expand=True,pady=(4,0))
        label(left,T("本次操作者","Operator"),12,INK,True).pack(fill="x",pady=(0,5))
        previous = app.project.get("experiment",{}).get("operator","") if keep else ""
        if draft:
            previous = draft[0]
        self.operator = combo(left,app.operators060,previous,editable=True,width=18)
        self.operator.pack(fill="x")
        label(left,T("輸入姓名或從清單選擇。","Type a name or select one."),9,MUTED).pack(fill="x",pady=(3,0))
        tk.Frame(left,bg=LINE,height=1).pack(fill="x",pady=10)
        modes = row(left,pady=(0,7))
        if self.resume:
            label(modes,T("續跑 · 已保留原孔位","Resuming with original ports"),11,TEAL,True).pack(side="left")
        else:
            self.defaults = button(modes,T("使用預設","Use defaults"),lambda:self.change(True))
            self.custom = button(modes,T("自行命名","Customize"),lambda:self.change(False))
            self.defaults.pack(side="left",fill="x",expand=True,padx=(0,5))
            self.custom.pack(side="left",fill="x",expand=True)
        # Keep the bound controls alive when hidden. Opening a preview never
        # changes the original map or clears a user's in-progress edits.
        grid = self.assignments = tk.Frame(left,bg=WHITE)
        grid.columnconfigure(1,weight=1)
        for j, caption in enumerate((T("孔位","Port"), T("顯示名稱","Display name"), T("功能","Role"))):
            label(grid,caption,9,MUTED,True).grid(row=0,column=j,sticky="w",pady=(0,4),padx=(0,10) if j==0 else 0)
        for i in range(1,9):
            p = self.saved[i]
            label(grid,f"P{i}",10,PORT_COLORS[i-1],True).grid(row=i,column=0,sticky="w",padx=(0,11))
            self.cache[i] = p["name"], p["role"]
            self.names[i] = name = tk.StringVar(parent)
            self.fields[i] = field = entry(grid,width=12,textvariable=name)
            field.grid(row=i,column=1,sticky="ew",padx=(0,9),pady=2)
            self.traces.append((name,name.trace_add("write",self.redraw)))
            self.functions[i] = role = combo(grid,list(self.roles.values()),width=11)
            role.grid(row=i,column=2,sticky="ew",pady=2)
            for w in (field,role):
                w.bind("<FocusIn>", lambda e, p=i: self.highlight(p))
        self.editing = False
        if draft:
            _, self.defaulted, self.cache, self.editing = draft
        note = T("P8 固定為廢液孔。","P8 is reserved for waste.")
        if self.cache[8][1] != "waste" and not self.resume:
            self.cache[8] = self.default[7]["name"], "waste"
            note = T("原 P8 非廢液，已改為預設廢液孔。","P8 changed to the default waste port.")
        self.fixed_note=welcome060._wrap(left,note,RED if self.saved[8]["role"]!="waste" else MUTED,
                                         size=10,pady=(4,0))
        # A retained custom map is shown in full for handover without eight
        # pairs of disabled inputs. The actual resume values stay immutable.
        self.preview=tk.Frame(left,bg=WHITE)
        self.preview.columnconfigure(1,weight=1)
        if not self.resume:
            label(self.preview,T("沿用上次孔位","Previous port map"),10,TEAL,True).grid(
                row=0,column=0,columnspan=3,sticky="w",pady=(0,4))
        for i in range(1,9):
            title, role = self.cache[i]
            label(self.preview,f"P{i}",10,PORT_COLORS[i-1],True).grid(row=i,column=0,sticky="nw",padx=(0,10),pady=3)
            text=label(self.preview,title or "—",10,INK,wraplength=154)
            text.grid(row=i,column=1,sticky="new",pady=3,padx=(0,8))
            text.bind("<Configure>",lambda e:e.widget.configure(wraplength=max(92,e.width-8)))
            label(self.preview,self.roles[role],10,MUTED).grid(row=i,column=2,sticky="ne",pady=3)
        bar = row(parent,pady=(10,0))
        button(bar,T("‹  上一步","‹  Back"),app.back060).pack(side="left")
        self.submit = button(bar,T("確認並進入主畫面  ›","Open workspace  ›"),self.finish,"primary")
        self.submit.pack(side="right")
        self.feedback = label(bar,"",10,RED,wraplength=360)
        self.feedback.pack(side="left",fill="x",expand=True,padx=12)
        self.feedback.bind("<Configure>",lambda e:e.widget.configure(wraplength=max(100,e.width-8)))
        self.change(self.defaulted, initial=True)
        # Capture local edits before the cards are torn down on a language change.
        top.bind("<Destroy>",self.detach)

    def capture(self):
        return {i:(self.names[i].get(),self.keys[self.functions[i].get()]) for i in self.names}

    def detach(self, event=None):
        for var, trace in self.traces:
            var.trace_remove("write",trace)
        self.traces.clear()
        try:
            self.draft = (self.operator.get(), self.defaulted, self.cache if self.defaulted else self.capture(),
                          self.editing)
        except tk.TclError:
            # The native window may already have destroyed the controls on shutdown.
            self.draft = None

    def change(self, defaulted, initial=False):
        if not initial:
            if self.resume or (self.defaulted == defaulted and (defaulted or self.editing)):
                return
            if not self.defaulted:
                self.cache = self.capture()
            self.editing = not defaulted
        self.changing = True
        self.defaulted = defaulted
        editable = self.editing and not (defaulted or self.resume)
        self.assignments.pack_forget()
        self.preview.pack_forget()
        show_default = defaulted or (not editable and not self.resume and self.original == self.default)
        if editable:
            self.assignments.pack(fill="x",before=self.fixed_note)
        elif not show_default:
            self.preview.pack(fill="x",before=self.fixed_note)
        if not self.resume:
            self.defaults.configure(style="Flat.TButton" if show_default else "TButton", text=self.T("✓ 使用預設","✓ Use defaults") if show_default else self.T("使用預設","Use defaults"))
            self.custom.configure(style="Flat.TButton" if editable else "TButton", text=self.T("✓ 自行命名","✓ Customize") if editable else self.T("自行命名","Customize"))
        for i in self.names:
            p = self.default[i-1]
            name, role = (p["name"],p["role"]) if defaulted else self.cache[i]
            self.names[i].set(name)
            self.fields[i].configure(state="normal" if editable else "readonly")
            self.functions[i].set(self.roles[role])
            self.functions[i].configure(state="readonly" if editable and i != 8 else "disabled")
        self.dial.editable, self.dial.focused = editable, None
        self.feedback.configure(text="")
        self.changing = False
        self.redraw()

    def highlight(self, port):
        if self.dial.editable and self.dial.focused != port:
            self.dial.focused = port
            self.dial.draw()

    def focus_port(self, port):
        self.fields[port].focus_set()
        self.fields[port].selection_range(0, "end")

    def redraw(self, *_):
        if self.changing:
            return
        self.dial.names = {i:v.get().strip() or "—" for i,v in self.names.items()}
        self.dial.draw()

    def finish(self):
        operator = self.operator.get().strip()
        ports = deepcopy(self.default if self.defaulted else self.original)
        for p in ports:
            i = p["id"]
            name = self.names[i].get()
            p.update(name=name if self.resume else name.strip(),role=self.keys.get(self.functions[i].get()))
        try:
            check(ports,operator,self.T,self.app.project["ports"] if self.resume else None)
        except ValueError as exc:
            self.feedback.configure(text=str(exc))
            if not operator:
                self.operator.focus_set()
            return
        self.app.finish_names060(ports,operator)


def build(app, parent):
    return Naming(app,parent)
