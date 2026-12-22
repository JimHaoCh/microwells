"""Read-only schematic for the protocol picker and parameter editor."""
from tkinter.font import Font

from desktop import glyphs
from desktop.responsive061 import scale_of, scaled_font
from desktop.widgets import AMBER, BLUE, FONT, INK, MUTED, TEAL, tk

_PATHS = {"infuse": ("sourcePort", "chipPort"),
          "wash": ("washPort", "wastePort"),
          "chip_rinse": ("washPort", "chipPort")}
_ROLES = {"sourcePort": "reagent", "chipPort": "chip", "washPort": "wash", "wastePort": "waste"}


def _route(project, step, fields, choices):
    """Never substitute a default port when a required selection is missing."""
    kind = step["type"]
    ports = {p["id"]: p for p in project["ports"]}

    def selected(key):
        pid = (choices[key].get(fields[key].get()) if key in fields else step.get(key))
        p = ports.get(pid)
        if p and p["role"] == _ROLES[key]:
            if kind != "chip_rinse" or pid == (7 if key == "washPort" else 1):
                return p

    count = 0
    if kind == "infuse":
        value = (fields["conditioningCycles"].get() if "conditioningCycles" in fields
                 else step.get("conditioningCycles", 0))
        try:
            n = float(value)
            count = int(n) if 1 <= n <= 100 and n.is_integer() else 0
        except (TypeError, ValueError, OverflowError):
            pass
    src, dst = _PATHS[kind]
    return selected(src), selected(dst), count, selected("wastePort") if count else None


def _fit(font, value, room):
    """Keep the port number at the start even with very long custom names."""
    value = " ".join(value.split())
    if font.measure(value) <= room:
        return value
    while value and font.measure(value.rstrip()+"…") > room:
        value = value[:-1]
    return value.rstrip()+"…" if value else ""


def _paint(c, route, T, compact, width, s, fonts):
    src, dst, count, waste = route
    bold, small = fonts
    line = max(round(18*s), *(font.metrics("linespace") for font in fonts))
    header = line+round(5*s) if count else 0
    height = header+round((43 if compact else 55)*s) + line*(1 if compact else 2)
    c.delete("all")
    c.configure(height=height)
    if width < 2:
        return
    def text(x, y, value, color, font, room, tag):
        c.create_text(x, y, fill=color, text=_fit(font, value, room), font=font, tags=(tag,))

    if count:
        c.create_rectangle(0, 0, width, header, fill="#FDF1DE", outline="")
        if src and waste:
            a, b = src["id"], waste["id"]
            title = T(f"先預洗 × {count}   從 P{a} 抽液，排至 P{b}",
                      f"Condition × {count}   Draw from P{a}, dispense to P{b}")
            if small.measure(title) > width - 12*s:
                title = T(f"預洗 × {count}   抽 P{a}   排 P{b}",
                          f"Prep × {count}   P{a} in   P{b} out")
            if small.measure(title+" · "+waste["name"][:3]+"…") <= width - 10*s:
                title += " · " + waste["name"]
        else:
            title = T("預洗需選擇來源孔和廢液孔", "Select source and waste for conditioning")
        text(width/2, header/2, title, AMBER, small, width-10*s, "conditioning")
    middle = width/2
    start = width*.165
    end = width-start
    y = header + round((20 if compact else 26)*s)
    actions = ((start, middle, TEAL, T("1 抽液","1 Draw"), T("1 抽","1 In"), "draw"),
               (middle, end, BLUE, T("2 排液","2 Dispense"), T("2 排","2 Out"), "dispense"))
    shortest = max(bold.measure(a[4]) for a in actions)
    radius = max(5*s, min(round((16 if compact else 22)*s), (middle-start-shortest-12*s)/2))
    cap = y+round((19 if compact else 25)*s)+line/2
    left = T("試劑","Reagent") if src and src["role"]=="reagent" else T("清洗液","Wash")
    right = T("晶片","Chip") if dst and dst["role"]=="chip" else T("廢液","Waste")
    room = width*.32 - 5*s
    for p, x, role, color, tint, tag in (
        (src, start, left, TEAL, "#DDF3EF", "source"),
        (dst, end, right, BLUE, "#E1EDFA", "outlet")):
        c.create_oval(x-radius,y-radius,x+radius,y+radius,fill=tint,outline="")
        glyphs.endpoint(c, x, y, p["role"] if p else None, radius*1.7, color, (tag,))
        if tag == "outlet":
            c.scale(tag, x, y, -1, 1)  # The inlet fitting faces the pump.
        if p:
            value = f"P{p['id']} · {role}"
            if compact:
                named = f"P{p['id']} · {p['name']}"
                if bold.measure(named) <= room or p["name"] not in ("Microwell 晶片","Microwell chip","Wash buffer"):
                    value = named
            text(x, cap, value, color, bold, room, tag)
            if not compact and p["name"] != role:
                text(x, cap+line, p["name"], MUTED, small, room, tag)
        else:
            text(x, cap, T("請選孔","Select"), AMBER, bold, room, tag)
    glyphs.pump(c, middle, y, radius*2.1, TEAL, ("pump",))
    text(middle, cap, T("幫浦","Pump"), INK, bold, room, "pump")
    if not (src and dst):
        return
    for a, b, color, title, short, tag in actions:
        margin = radius+5*s
        available = b-a-2*margin
        if bold.measure(title) > available:
            title = short
        text((a+b)/2, y-7*s, title, color, bold, available, tag)
        if available > 12*s:
            c.create_line(a+margin,y+7*s,b-margin,y+7*s,fill=color,width=max(2,round(2*s)),
                          arrow="last",arrowshape=(9*s,10*s,4*s),tags=(tag,))


def diagram(parent, project, step, T, fields=None, choices=None, *, compact=False):
    """Return an unpacked canvas for a liquid transfer. No commands or writes."""
    if step["type"] not in _PATHS:
        return None
    c = tk.Canvas(parent, width=1, height=1, highlightthickness=0, borderwidth=0,
                  bg="#F5F8FB", takefocus=False)
    fonts = []
    for weight in ("bold", "normal"):
        f = scaled_font(c, (FONT, 9, weight))
        fonts.append(Font(root=c, family=f[0], size=f[1], weight=f[2]) if isinstance(f,tuple) else f)
    fields = fields or {}

    def refresh(event=None):
        if c.winfo_exists():
            _paint(c, _route(project, step, fields, choices or {}), T, compact,
                   c.winfo_width(), scale_of(c), fonts)

    c.refresh = refresh
    c.bind("<Configure>", refresh)
    root = c._root()
    binding = root.bind("<<ScaleChanged>>", refresh, add="+")
    c.bind("<Destroy>", lambda event: root.unbind("<<ScaleChanged>>", binding))
    for key in choices or ():
        if key in _ROLES:
            fields[key].bind("<<ComboboxSelected>>", refresh, add="+")
    if "conditioningCycles" in fields:
        for event in ("<KeyRelease>", "<FocusOut>"):
            fields["conditioningCycles"].bind(event, refresh, add="+")
    refresh()
    return c
