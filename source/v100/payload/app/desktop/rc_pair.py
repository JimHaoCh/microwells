"""One temporary wash cycle. Normal review and the existing runner own all I/O."""
from copy import deepcopy
from uuid import uuid4

import executor
from desktop import model, shell040
from desktop.widgets import AMBER, FONT, INK, MUTED, TEAL, WHITE, button, label, row, tk


def candidate(project, wiring, T):
    """Keep the assigned P7/P8 roles, stock, capacity and adapter constraints."""
    if wiring != "isolated":
        raise ValueError(T("連動測試需分別指定兩個 USB 轉接器。", "Use separate USB adapters for this test."))
    p = deepcopy(project)
    roles = {port["id"]: port["role"] for port in p["ports"]}
    if roles.get(7) != "wash" or roles.get(8) != "waste":
        raise ValueError(T("請先核對「設備與孔位」。連動測試限定 P7 清洗液、P8 廢液。",
                           "Check Devices and ports. This test requires P7 wash and P8 waste."))
    p["name"] = T("連動測試 P7 → P8", "Pair test P7 → P8")
    p["experiment"] = dict(id="PAIR-" + uuid4().hex[:12], chipId="",
                           operator=p.get("experiment", {}).get("operator", ""), notes="")
    p["steps"] = [dict(type="wash", id=uuid4().hex, washPort=7, wastePort=8, volumeUl=10,
                       cycles=1, flowUlMin=60, aspirateFlowUlMin=60)]
    model.plan(p)
    executor.validate_connection(p["hardware"], wiring)
    return p


def _preview(app, p):
    T = app.T
    window = tk.Toplevel(app.root, bg=WHITE, padx=18, pady=15)
    window.withdraw()
    window.title(p["name"])
    window.transient(app.root)
    line_width = min(max(480, int(window.winfo_fpixels("4.9i"))), window.winfo_screenwidth()-105)
    label(window, T("幫浦與切換閥連動測試", "Pump and valve test"), 14, INK, True).pack(anchor="w")
    label(window, T("只跑一輪，保留目前的流程草稿。", "One cycle. Your draft stays unchanged."),
          10, MUTED, wraplength=line_width).pack(anchor="w", pady=(2, 9))
    label(window, T("P7 抽取 10 µL   →   P8 排出 10 µL",
                    "P7 draw 10 µL   →   P8 dispense 10 µL"),
          12, TEAL, True, wraplength=line_width).pack(anchor="w")
    label(window, T("抽排各 60 µL/min，柱塞行程約 20 秒，另計切閥與通訊時間。",
                    "Both strokes at 60 µL/min. Allow about 20 s plus switching and communication."),
          10, MUTED, wraplength=line_width).pack(anchor="w", pady=(4, 10))
    label(window, T("空管請勿啟動。下一步會核對設備，仍須另行確認才會動作。",
                    "Do not run dry. Review the devices next. Motion needs a separate start confirmation."),
          10, AMBER, True, wraplength=line_width).pack(anchor="w", pady=(0, 5))
    checks = [
        T("兩台設備已停穩，柱塞在實際零點，閥在工作孔位 P1–P8。",
          "Both devices are still. The plunger is at physical zero and the valve is at P1–P8."),
        T("P7 已接足量且相容的測試液，幫浦及吸液管路已充液。",
          "P7 has enough compatible test liquid. The inlet line and pump are primed."),
        T("P8 通往可通氣的廢液容器，流路無壓且暢通，已隔離晶片與試劑。",
          "P8 leads to vented waste. Lines are clear and unpressurized. Chip and reagents are isolated.")
    ]
    flags = [tk.BooleanVar(window, False) for _ in checks]
    accepted = False

    def ready():
        return all(v.get() for v in flags)

    def proceed():
        nonlocal accepted
        if ready():
            accepted = True
            window.destroy()

    actions = row(window, pady=(12, 0))
    actions.pack_configure(side="bottom")
    review = button(actions, T("前往實機核對", "Review hardware"), proceed, "primary", state="disabled")
    review.pack(side="right")
    cancel = button(actions, T("取消", "Cancel"), window.destroy)
    cancel.pack(side="right", padx=8)
    for text, flag in zip(checks, flags):
        tk.Checkbutton(window, text=text, variable=flag, anchor="w", justify="left",
                       font=(FONT, 10), fg=INK, bg=WHITE, activebackground=WHITE,
                       wraplength=line_width-26, command=lambda: review.configure(
                           state="normal" if ready() else "disabled")).pack(fill="x", pady=2)

    def dismiss(event):
        window.destroy()
        return "break"

    window.bind("<Escape>", dismiss)
    window.bind("<F12>", dismiss)
    window.update_idletasks()
    width, height = window.winfo_reqwidth(), window.winfo_reqheight()
    x = app.root.winfo_rootx() + (app.root.winfo_width()-width)//2
    y = app.root.winfo_rooty() + (app.root.winfo_height()-height)//2
    window.geometry(f"+{max(0, min(x, window.winfo_screenwidth()-width-20))}"
                    f"+{max(0, min(y, window.winfo_screenheight()-height-75))}")
    window.deiconify()
    window.grab_set()
    cancel.focus_set()
    window.wait_window()
    return accepted


def launch(app):
    """Never grant a hardware confirmation from this preview or the draft."""
    if app.preview is not False or not app.allowed():
        return
    if shell040.unresolved(app) or app.runner.snapshot().get("recoveryRequired"):
        app.go("recovery")
        return
    draft, wiring = deepcopy(app.project), app.wiring
    try:
        p = candidate(draft, wiring, app.T)
    except (ValueError, TypeError, KeyError) as exc:
        app.error(exc)
        return
    app.reviewing = True
    try:
        accepted = _preview(app, p)
    finally:
        app.reviewing = False
    if accepted is not True:
        return
    if (draft != app.project or app.wiring != wiring or app.preview is not False
            or shell040.unresolved(app) or app.runner.snapshot().get("recoveryRequired")):
        app.error(app.T("設備設定或鎖定狀態已改變，請重新核對。", "Setup or lock changed. Review again."))
        return
    app.start(p)
