"""Describe released rates and keep future planning notes separate from recipes."""
import re
from desktop import model


# A local reminder only. Neither the planner nor the hardware driver reads it.
NOTE_KEY = "plannedRateNote067"


def note_text(data):
    n = data.get(NOTE_KEY)
    return str(n) if type(n) is int and 120 < n <= 65535 * 60 and n % 60 == 0 else ""


def parse_note(text, T):
    value = text.strip()
    if not value:
        return None
    # The single register stores integer µL/s. Its encoding limit is not
    # an operating specification and is never offered as a hardware limit.
    if re.fullmatch(r"[0-9]{1,7}", value):
        n = int(value)
        if note_text({NOTE_KEY: n}):
            return n
    raise ValueError(T("預計流速上限可留空，或填入高於 120 且為 60 倍數的整數（µL/min）。本版實機僅可用 60 或 120 µL/min。",
                       "Leave the planned limit blank or enter a whole multiple of 60 above 120 µL/min. Only 60 and 120 µL/min are enabled."))


def explain(project, lang):
    steps = model.unsupported_rate_steps(project)
    if not steps:
        return ""
    zh = lang == "zh"
    ids = ("、" if zh else ", ").join(map(str, steps[:12]))
    if len(steps) > 12:
        ids += "…"
    if zh:
        return (f"第 {ids} 步的流率無法執行，原值已保留。"
                "請在「流程編輯」核對抽液與排液流率。最低 60、最高 120 µL/min，間隔 60 µL/min。")
    return (f"Review rates at steps {ids}. Original rates retained. "
            "Check aspiration and delivery in the editor. Minimum 60, maximum 120, increment 60 µL/min.")
