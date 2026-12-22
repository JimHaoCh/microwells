"""Independent manual tests. A port preview never moves either device."""
from copy import deepcopy
from datetime import datetime
from threading import Event
from tkinter import filedialog, messagebox

import hardware
import service_guard
import manual034
import probe034
from desktop.manual4draw import Selector
from desktop import devices, storage, pumpview, model, responsive061
from desktop.errors import message
from desktop.widgets import (tk, ttk, card, row, label, button, combo, WHITE,
                             INK, TEAL, RED, AMBER, MUTED, LINE, BLUE)


def build(app, parent):
    T, lang = app.T, app.lang
    folder = app.path.parent.parent
    if service_guard.pending(folder):
        block = card(parent, T("復原操作待核對", "Recovery action pending"),
                     T(service_guard.REVIEW_ZH, service_guard.REVIEW))
        block.pack(fill="x")
        button(block, T("檢查與復原", "Check & recovery"), lambda: app.go("recovery"), "primary").pack(anchor="w")
        return
    config = deepcopy(app.project["hardware"])
    only = bool(getattr(app, "pump_only060", False))
    stage = getattr(app, "stage060", "main")
    review_only = stage == "check"
    wiring = app.wiring
    pending = folder / manual034.PENDING
    checked = shown = None
    # Translate only the shipped names. Never rename a user's saved port.
    defaults = model.default_project(lang)["ports"]
    other = model.default_project(T("en","zh"))["ports"]
    names = {p["id"]: defaults[p["id"]-1]["name"] if p == other[p["id"]-1] else p["name"]
             for p in app.project["ports"]}
    isolated = wiring == "isolated"
    recovery = app.status.get("recoveryRequired", False)
    ports = {pid: f"P{pid}   {name}" for pid, name in names.items()}

    def endpoint(role):
        d = config[role]
        return f"{d['port'] or '—'}   ·   ID {d['address']}   ·   {d['baudrate']} Bd"

    def ask(body):
        return messagebox.askyesno(T("單獨測試", "Manual tests"), body, default="no", parent=app.root)

    def report_status(text, color=MUTED):
        tone = {AMBER:"#FFF5E5", RED:"#FCEEF0", TEAL:"#E3F4F2", BLUE:"#EAF2FC"}.get(color, "#EAF0F6")
        status.configure(text=text, fg=color, bg=tone)
        strip.configure(bg=tone)
        dot.configure(bg=tone, fg=color)

    def arm(check):
        nonlocal checked, shown
        if only:
            return
        checked, shown = check, check.position
        choices = [name for pid, name in sorted(ports.items()) if pid != shown]
        selection.configure(values=choices)

    def show_route(port, check):
        # Pump verification already includes a double read of both identities,
        # route and position. The actual valve write always revalidates these.
        nonlocal shown
        shown = port
        if check is not None and not (check.standalone or check.recovery or check.position or
                                      pending.exists() or pump.pump_pending.exists()):
            arm(manual034.Check(check.pump, check.valve, check.port, check.binding))

    def preview(pid=None):
        if only or pump.standalone:
            return
        if pid is not None:
            if selection.instate(("disabled",)) or pid not in ports or pid == shown:
                return
            selection.set(ports[pid])
        update_controls()

    def clear_preview():
        selection.set("")
        preview()

    def update_controls():
        idle = not app.busy()
        controls = [settings, pump_read, export, recover_btn, recheck]
        for control in controls:
            control.configure(state="normal" if idle else "disabled")
        if app.test_log:
            if not export.winfo_manager():
                export.pack(side="right")
        else:
            export.configure(state="disabled")
            export.pack_forget()
        # Keep recovery in view if a lock appears during use, even with tools closed.
        if stage != "single":
            urgent = recovery or pump.pump_pending.exists() or pending.exists() or review_only
            recover_btn.configure(style="Review.TButton" if urgent else "Flat.TButton")
            if urgent or tools.winfo_manager():
                if not recover_btn.winfo_manager():
                    recover_btn.pack(side="right", padx=6)
            else:
                recover_btn.pack_forget()
        cancel_btn.configure(text=T("停止幫浦", "Stop pump") if app.pump_active else T("取消通訊", "Cancel I/O"),
                             state="normal" if app.test_cancel else "disabled")
        export.configure(text=T("匯出全部", "Export all") + f" ({len(app.test_log)})")
        if pump.pump_pending.exists():
            if not recheck.winfo_manager():
                recheck.pack(side="right",padx=(4,8))
        else:
            recheck.pack_forget()
        if only:
            pump.sync()
            return
        if getattr(cards,"pump_only",None) != pump.standalone:
            layout_cards()
        valve_enabled = idle and not pump.standalone
        mode.configure(state="readonly" if valve_enabled and isolated else "disabled")
        for control in (valve_read, prime_btn):
            control.configure(state="normal" if valve_enabled else "disabled")
        if review_only:
            prime_btn.configure(state="disabled")
        available = valve_enabled and isolated and not recovery and not pump.pump_pending.exists()
        verify.configure(state="normal" if available else "disabled",
                         style="Primary.TButton" if available and checked is None and not pump.check else "TButton")
        target = next((p for p, item in ports.items() if item == selection.get()), None)
        pump.proposed = target
        pump.sync()
        active = available and not review_only and checked is not None and not pending.exists()
        selection.configure(state="readonly" if active else "disabled")
        allowed = active and selection.current() >= 0 and target is not None and target != shown
        choose.configure(state="normal" if allowed else "disabled",
                         style="Start.TButton" if allowed else "TButton")
        dial.update_status(shown, target, active)
        if target:
            clear.pack(side="right")
        else:
            clear.pack_forget()
        if shown is None:
            value = T("幫浦單接","Pump only") if pump.standalone else T("未核對", "Unverified")
        else:
            value = f"P{shown}  →  P{target}" if target else (f"P{shown}" if shown else T("P0 · 復位","P0 · Reset"))
        route_label.configure(text=value, fg=BLUE if target else TEAL if shown else MUTED)
        if target:
            lock = T(f"預選  {ports[target]}","Preview   " + ports[target])
        elif review_only:
            lock = T("僅核對先前行程，完成後請回機台狀態確認。", "Review only. Return to Machine check when finished.")
        elif pump.standalone:
            lock = T("單接模式不控制閥。", "Pump only. No valve control.")
        elif pump.check and pump.check.position > 0:
            lock = T("柱塞非零，手動切閥已鎖定。", "Manual switching requires a zero position.")
        elif recovery or pump.pump_pending.exists() or pending.exists():
            lock = T("先完成中斷核對。", "Resolve the pending action first.")
        elif not checked:
            lock = T("請先核對兩台設備。","Verify both devices first.")
        else:
            lock = T("點選孔位或使用下拉選單預選。","Preview a port on the dial or list.")
        selection_hint.configure(text=lock, fg=BLUE if target else MUTED if checked else AMBER)
        if not (target or review_only or checked or recovery or pump.pump_pending.exists()
                or pending.exists() or pump.check or not isolated):
            guide.pack_forget()
        elif not guide.winfo_manager():
            guide.pack(fill="x", before=footnote, pady=(4,2))

    def reset():
        nonlocal checked, shown
        checked = shown = None
        if not only:
            selection.set("")
            selection.configure(values=())

    def display(text):
        log.configure(state="normal")
        log.delete("1.0", "end")
        log.insert("1.0", text)
        log.yview_moveto(0)
        log.configure(state="disabled")

    def finished(result, switching=False):
        nonlocal checked, shown
        app.test_cancel = None
        if switching and (isinstance(result, Exception) or result.sent):
            app.resume_source060 = None
            app.data.pop("continued060", None)
        app.indicate()
        if isinstance(result, Exception):
            text = message(lang, result)
            report_status(text, RED)
            display(text)
            update_controls()
            return
        details = result.text(lang)
        app.test_log.append(details)
        display(details)
        if isinstance(result, manual034.Report):
            if result.sent:
                log.yview_moveto(1.0)
            color = TEAL if result.passed else RED
            summary = result.summary
            if result.check:
                arm(result.check)
                summary = (T("P0 是閥的復位位置。請先選擇工作孔位。", "P0 is the valve reset position. Choose a working port.")
                           if result.check.position == 0 else
                           T(f"已核對兩台設備，閥位 P{result.check.position}，柱塞 0 µL。",
                             f"Both devices verified. Valve P{result.check.position}, pump 0 µL."))
            elif result.sent and result.passed and selected_port[0]:
                shown = selected_port[0]
                summary = T(f"已切換至 P{shown}。請核對實際流路。", f"Switched to P{shown}. Check the physical route.")
        else:
            summary = result.summary(lang)
            color = INK if result.complete else RED
            if pending.exists():
                color = AMBER if result.complete else RED
                summary += T("\n上次切換仍待確認。請核對實體位置後按「核對兩台設備」。",
                             "\nA selection is still pending. Check the physical port, then use Verify devices.")
        report_status(summary, color)
        export.configure(text=T("匯出全部", "Export all") + f" ({len(app.test_log)})")
        update_controls()

    def begin(work, *, switching=False):
        if app.busy():
            return
        app.checked_zero060=False
        reset()
        pump.reset()
        stop = app.test_cancel = Event()
        report_status(T("正在核對設備…", "Checking devices…"), BLUE)
        display("")

        def job():
            try:
                return work(stop)
            except Exception as exc:
                return exc
        app.io(job, lambda result: finished(result, switching))
        update_controls()

    def read(role):
        if app.busy() or (role == "valve" and (only or pump.standalone)):
            return
        try:
            params = devices.connection_guard(config, wiring, role, T)
        except (ValueError, hardware.HardwareError) as exc:
            app.error(exc)
            return
        method = ("addressed", "compare", "vendor")[mode.current()] if role == "valve" else "addressed"
        if method != "addressed":
            if not isolated:
                return
            port = params["port"]
            if not ask(T(f"0x7F 是廣播。請確認 {port} 這條線只接一台切換閥。開始唯讀查詢？",
                         f"0x7F is a broadcast. Is the valve the only device on {port}? Start read-only diagnostics?")):
                return
        begin(lambda stop: probe034.run(role, mode=method, cancel=stop, **params))

    def verify_pair():
        if app.busy() or only or pump.standalone or recovery or not isolated or pump.pump_pending.exists():
            return
        review = pending.exists()
        if review and not ask(T("上次切換結果未確認。已核對實體孔位、幫浦停止且管路無壓？回讀通過後會解除手動測試鎖定。",
                                "Previous selection unconfirmed. Have you checked the physical port, pump stop and unpressurized lines? Passing readbacks will clear the pending test.")):
            return
        begin(lambda stop: manual034.run(config, wiring, folder, stop, lang, review=review))

    selected_port = [None]

    def select_once():
        previous = checked
        if (app.busy() or only or review_only or pump.standalone or previous is None or recovery or not isolated
                or pending.exists() or pump.pump_pending.exists() or selection.current() < 0):
            return
        target = next((pid for pid, name in ports.items() if name == selection.get()), None)
        if target is None or target == previous.position:
            return
        info = (f"{hardware.VALVE_MODEL}\n{endpoint('valve')}") + f"\nP{previous.position} → {ports[target]}\n\n"
        if previous.compatibility:
            info += T("X1 相容模式，請核對八通閥銘牌。\n", "X1 compatibility mode. Verify the eight-port valve label.\n")
        if not ask(info + T("確認幫浦停穩、流路無壓，執行一次切換？\n指令送出後無法中止閥的轉動。",
                            "Pump stopped and route unpressurized. Switch once?\nA sent valve command cannot be stopped.")):
            return
        if not app.consume060():
            return
        selected_port[0] = target
        begin(lambda stop: manual034.run(config, wiring, folder, stop, lang, target=target,
                                         previous=previous, confirmed=True, allow_one=previous.compatibility),
              switching=True)

    def save():
        if app.busy() or not app.test_log:
            return
        path = filedialog.asksaveasfilename(parent=app.root, defaultextension=".txt",
            initialfile=datetime.now().strftime("Microwell_076_%Y%m%d_%H%M%S.txt"),
            filetypes=[("TXT", "*.txt")])
        if not path:
            return
        try:
            dest = storage.require_export_path(path, folder)
            storage.save_file(dest, "\ufeff" + ("\n" + "-" * 72 + "\n").join(app.test_log) + "\n")
            app.notify(T("已匯出測試紀錄。", "Test log exported."))
        except (ValueError, OSError) as exc:
            app.error(exc)

    def prime():
        app.tube_view = "prime"
        app.go("tubing")

    top = row(parent, pady=(0,7))
    label(top, T("單獨測試", "Manual tests"), 16, INK, True).pack(side="left")
    recover_btn = button(top, T("檢查與復原","Recovery"), lambda: app.go("recovery"))
    tools = tk.Frame(parent, bg=parent.cget("bg"))
    def toggle_tools():
        if tools.winfo_manager():
            tools.pack_forget()
            more.configure(text=T("更多工具","More tools"))
        else:
            tools.pack(fill="x", before=strip, pady=(0,6))
            more.configure(text=T("收合工具","Hide tools"))
        update_controls()
    missing = not all(config[k]["port"] for k in ("valve", "pump"))
    if stage != "single" and not (review_only and missing):
        more = button(top, T("更多工具","More tools"), toggle_tools, "flat")
        more.pack(side="right")
    if not only:
        prime_btn = button(tools, T("管路排氣","Prime lines"), prime)
        if not review_only:
            prime_btn.pack(side="right")
    settings = button(top if missing else tools, T("設備設定", "Devices"), lambda: app.go("setup"), "flat")
    if stage != "single":
        settings.pack(side="right",padx=6)
    strip = row(parent, pady=(0,12))
    dot = label(strip, "●", 10, MUTED)
    dot.pack(side="left",padx=(12,3),pady=10)
    recheck = button(strip, T("重新核對","Recheck"), lambda: pump.inspect_pending())
    status = label(strip, "", 10, MUTED, True, wraplength=580)
    status.pack(side="left",fill="x",expand=True,padx=(4,8),pady=9)
    status.bind("<Configure>",lambda e: status.configure(wraplength=max(250,e.width-2)))
    cards = row(parent, pady=(0,10))
    if not only:
        block = card(cards)
        block.grid(row=0, column=0, padx=(0,6), sticky="nsew")
        header = row(block, pady=(0,5))
        label(header, T("八通切換閥","8-port valve"), 12, INK, True).pack(side="left")
        verify = button(header, T("核對兩台設備", "Verify devices"), verify_pair, "primary")
        verify.pack(side="right")
        dial = Selector(block, T, names, preview)
        dial.pack(fill="both", expand=True)
        guide = row(block, pady=(2,4))
        clear = button(guide, T("取消預選","Clear preview"), clear_preview, "flat",width=-6)
        selection_hint = label(guide, "", 9, MUTED, wraplength=230)
        selection_hint.pack(side="left", fill="x", expand=True)
        selection_hint.bind("<Configure>", lambda e: selection_hint.configure(wraplength=max(100,e.width-4)))
        actions = row(block, pady=(0,4))
        route_label = label(actions, "", 10, TEAL, True)
        route_label.pack(side="left", padx=(0,8))
        selection = combo(actions, [], width=10)
        if not review_only:
            selection.pack(side="left",fill="x",expand=True,padx=(0,8))
        selection.bind("<<ComboboxSelected>>", lambda e: preview())
        choose = button(actions, T("切換一次", "Select once"), select_once, "primary")
        if not review_only:
            choose.pack(side="right")
        diagram_hint = T("孔位圖為示意，請以閥身標示為準。","Schematic only. Follow the valve labels.")
        footnote = label(block,diagram_hint,9,MUTED,wraplength=270)
        footnote.pack(fill="x",pady=(3,0))
        footnote.bind("<Configure>", lambda e: footnote.configure(wraplength=max(200,e.width-5)))
        dial.on_hover = lambda pid: footnote.configure(text=ports[pid] if pid else diagram_hint)
        reset()

    hint = T("切閥前核對兩台設備，抽排前核對幫浦位置。",
             "Verify both devices to switch ports. Verify pump position to run a stroke.")
    if review_only:
        hint = T("僅核對設備。完成後請回機台狀態確認。", "Review only. Return to Machine check when finished.")
    if not isolated:
        hint = T("共用匯流排只提供定址讀取。", "Only addressed reads are available on a shared bus.")
    elif recovery:
        hint = T("流程中斷，請先檢查與復原。", "Run interrupted. Review recovery before continuing.")
    elif (folder / manual034.PUMP_PENDING).exists():
        hint = T("上次抽排未完成。請先核對停機狀態。", "Stroke interrupted. Check that the pump has stopped.")
    elif pending.exists():
        hint = T("上次切換未確認。檢查實際孔位後，請核對兩台設備。", "Last switch unconfirmed. Inspect the valve, then verify devices.")
    elif only:
        hint = T("幫浦單接。先核對柱塞位置，再輸入體積及流率。",
                 "Pump only. Verify the plunger position before setting the volume and rate.")
    elif missing:
        hint = T("請到設備設定選擇連接埠並套用。", "Choose and apply device ports in Settings.")
    report_status(hint, AMBER if recovery or pending.exists() or (folder / manual034.PUMP_PENDING).exists() else MUTED)

    extras = row(parent, pady=0)
    def toggle():
        if board.winfo_manager():
            board.pack_forget()
            diagnostics.configure(text=T("進階診斷","Diagnostics"))
            app.canvas.yview_moveto(0)
        else:
            board.pack(fill="x",pady=(8,0))
            diagnostics.configure(text=T("收合診斷","Hide diagnostics"))
            app.root.update_idletasks()
            app.canvas.yview_moveto(1)
    diagnostics = button(extras, T("進階診斷","Diagnostics"), toggle)
    diagnostics.pack(side="left")
    export = button(extras, T("匯出全部", "Export all") + f" ({len(app.test_log)})", save)
    board = card(parent, T("通訊診斷與紀錄", "Diagnostics and log"),
                 T("幫浦採定址讀取。", "Pump reads are addressed.") if only else
                 T("查詢方式只適用於閥。幫浦採定址讀取。匯出包含本次開啟後的所有測試。",
                   "Query mode applies to the valve only. Export includes all tests since launch."))

    bar = row(board)
    if not only:
        mode = combo(bar, [T("定址", "Addressed"), T("定址＋原廠 0x7F", "Compare + 0x7F"),
                           T("僅原廠 0x7F", "Vendor 0x7F only")], width=16)
        mode.pack(side="left")
        valve_read = button(bar, T("讀取閥", "Read valve"), lambda: read("valve"))
        valve_read.pack(side="left", padx=5)
    pump_read = button(bar, T("讀取幫浦", "Read pump"), lambda: read("pump"))
    pump_read.pack(side="left")
    cancel_btn = button(bar, T("取消通訊", "Cancel I/O"), app.stop, "flat")
    cancel_btn.pack(side="left", padx=5)

    frame = row(board)
    log = tk.Text(frame, width=32, height=8, font=responsive061.scaled_font(frame, ("Consolas", 10)), wrap="char", bg=WHITE, fg=INK,
                  relief="flat", highlightthickness=1, highlightbackground=LINE, padx=8, pady=6)
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=log.yview)
    log.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    log.pack(fill="both", expand=True)
    display(app.test_log[-1] if app.test_log else T("完成核對或讀取後，這裡會顯示最近一輪紀錄。",
                                                    "The most recent check or read will appear here."))
    def invalidate():
        reset()
        report_status(T("幫浦單接，請核對柱塞位置。", "Pump only. Verify the plunger position.") if pump.standalone else
                      T("切閥前先核對兩台設備與幫浦零位。", "Verify devices and pump zero before switching."))

    def pump_log(text):
        display(text)
        log.yview_moveto(1.0)

    pump = pumpview.PumpPanel(app, cards, invalidate, update_controls, pump_log, report_status, show_route)
    pump.names = names
    pump.card.grid(row=0, column=0 if only else 1, padx=(0 if only else 6,0), sticky="nsew")
    cards.columnconfigure(0,weight=1)
    if not only:
        cards.columnconfigure(1,weight=1)
        # Reflow the actual widgets so edits, previews and interlocks survive a resize.
        def layout_cards(event=None):
            width = event.width if event else cards.winfo_width()
            single = width / responsive061.scale_of(cards) < (915 if lang == "en" else 835)
            if (single == getattr(cards,"stacked",None)
                    and pump.standalone == getattr(cards,"pump_only",None)):
                return
            cards.stacked, cards.pump_only = single, pump.standalone
            cards.columnconfigure(1,weight=0 if single or pump.standalone else 1)
            if pump.standalone:
                block.grid_remove()
                pump.card.grid_configure(row=0, column=0, padx=0, pady=0)
            else:
                block.grid_configure(row=0, column=0, sticky="nsew", padx=(0,0) if single else (0,6))
                pump.card.grid_configure(row=1 if single else 0,column=0 if single else 1,
                                         padx=(0,0) if single else (6,0),pady=(10,0) if single else (0,0))
        cards.bind("<Configure>",layout_cards,add="+")
        pump.dial, pump.selection, pump.switch = dial, selection, choose
        pump.clear_preview = clear
    pump.summary, pump.recheck, pump.recover_btn = status, recheck, recover_btn
    app.notify(T("F12 可要求停止幫浦。", "F12 requests a pump stop.") if only else
               T("F12 可要求停止幫浦。已發出的切閥指令無法撤回。",
                 "F12 requests a pump stop. A sent valve selection cannot be cancelled."))
    update_controls()
    return pump
