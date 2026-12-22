"""Instrument symbols drawn with native Tk primitives. No image files or timers."""
from math import cos, pi, sin

from desktop.widgets import INK, LINE, WHITE, MUTED


class _Glyph:
    """A 48-unit square centred at (x, y). Group all elements for hit testing."""
    def __init__(self, c, x, y, size, color, tags):
        self.c = c
        self.x, self.y, self.scale = x, y, size / 48
        self.color, self.tags = color, tags
        self.pen = max(1, round(size / 28))
        # The palette uses #rrggbb. Keep other Tk colour names usable as well.
        self.pale = "#e6eff6"
        if color.startswith("#") and len(color) == 7:
            self.pale = "#" + "".join(f"{(int(color[i:i+2], 16) + 3*255)//4:02x}" for i in (1, 3, 5))

    def points(self, coords):
        return [(self.y if i % 2 else self.x) + n * self.scale for i, n in enumerate(coords)]

    def line(self, *coords, color=None, width=None, smooth=False):
        self.c.create_line(*self.points(coords), fill=color or self.color, width=width or self.pen,
                           smooth=smooth, capstyle="round", joinstyle="round", tags=self.tags)

    def face(self, *coords, fill=WHITE, outline=INK):
        self.c.create_polygon(*self.points(coords), fill=fill, outline=outline,
                              width=self.pen, joinstyle="round", tags=self.tags)

    def circle(self, x, y, r, fill, outline="", width=1):
        self.c.create_oval(*self.points((x-r, y-r, x+r, y+r)), fill=fill, outline=outline,
                           width=width, tags=self.tags)


def endpoint(c, x, y, role, size, color, tags=()):
    """Distinguish ports by shape even when a single accent colour is used."""
    g = _Glyph(c, x, y, size, color, tags)
    if role == "chip":
        g.face(-20, -12, -16, -16, 14, -16, 17, -13, 17, 13, 14, 16, -16, 16, -20, 12,
               fill=g.pale)
        for y0 in (-9, 0, 9):
            g.line(-11, y0, 5, y0)
            g.circle(-11, y0, 3, color)
        g.line(5, -9, 5, 9)
        g.line(5, 0, 22, 0)
        g.circle(12, 0, 2.5, WHITE, color, g.pen)
    elif role in ("reagent", "wash", "waste"):
        # The outlet tube and markings are schematic, with no level acquisition.
        g.face(-7, -14, 7, -14, 7, -9, 14, -3, 14, 17, 11, 20,
               -11, 20, -14, 17, -14, -3, -7, -9)
        g.face(-12, 5, -6, 3, 5, 6, 12, 4, 12, 16, 10, 18, -10, 18, -12, 16,
               fill=g.pale, outline="")
        g.line(-12, 5, -6, 2, 5, 7, 12, 4, smooth=True)
        g.line(4, -14, 4, -21, 17, -21, 20, -18, 20, 0, 22, 0)
        g.face(-9, -17, 9, -17, 9, -12, -9, -12, fill=color, outline=color)
        if role == "waste":
            g.line(-5, 7, 5, 16)
            g.line(-5, 16, 5, 7)
        else:
            g.line(4, -11, 4, 14)
            if role == "wash":
                g.line(-11, 10, -6, 7, 6, 12, 11, 9, smooth=True)
            else:
                g.line(-10, 10, -5, 10, width=1)
                g.line(-10, 14, -7, 14, width=1)
    else:
        g.circle(0, 0, 12, WHITE, MUTED, g.pen)
        g.line(-5, 0, 5, 0, color=MUTED)


def valve(c, x, y, port, size, color, tags=()):
    """Eight ports, P1 up and P2 clockwise as on the desktop monitor."""
    g = _Glyph(c, x, y, size, color, tags)
    g.circle(0, 0, 21, WHITE, INK, g.pen)
    g.circle(0, 0, 15, WHITE, LINE)
    positions = [(15*sin(i*pi/4), -15*cos(i*pi/4)) for i in range(8)]
    selected = type(port) is int and 1 <= port <= 8
    if selected:
        g.line(0, 0, *positions[port-1], width=g.pen + 1)
    for i, (hx, hy) in enumerate(positions, 1):
        if selected and i == port:
            g.circle(hx, hy, 3.6, color)
        else:
            g.circle(hx, hy, 2.2, WHITE, MUTED)
    g.circle(0, 0, 4, color if selected else MUTED)
    g.circle(0, 0, 1.5, WHITE)


def pump(c, x, y, size, color, tags=()):
    """Horizontal pump symbol for the planning pages, not a position gauge."""
    g = _Glyph(c, x, y, size, color, tags)
    g.line(-22, 0, -15, 0, width=g.pen + 1)
    g.face(-16, -8, 10, -8, 10, 8, -16, 8, -18, 6, -18, -6)
    g.face(-16, -6, 1, -6, 1, 6, -16, 6, fill=g.pale, outline="")
    for i in range(4):
        g.line(-13 + 4*i, -7, -13 + 4*i, -5 if i % 2 else -3, color=INK, width=1)
    g.line(10, -12, 10, 12, color=INK)
    g.line(2, 0, 20, 0, color=INK, width=g.pen + 1)
    g.line(2, -6, 2, 6, width=g.pen + 2)
    g.line(20, -8, 20, 8, color=INK, width=g.pen + 1)
