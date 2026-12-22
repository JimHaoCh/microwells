"""Native device settings. No enumeration, serial I/O or recovery on page load."""
from copy import deepcopy
import json
import re
from tkinter import messagebox, filedialog
from desktop import storage, position063, verify064, rate_policy

import executor
import hardware
import service_guard
from endpoint066 import tolerance
from desktop.model import BAUDRATES, validate
from desktop.widgets import (tk, ttk, card, row, label, button, entry, combo, fmt,
                             MUTED, TEAL, RED, AMBER)


DEVICES = ("pump", "valve")


def _english(zh, en):
    return en


def connection_guard(config, wiring, device, T=_english):
    """A single device may be queried on an isolated adapter with the other port blank."""
    if wiring not in ("isolated", "shared") or device not in DEVICES:
        raise ValueError(T("請先確認 RS485 接線方式。", "Choose the physical RS485 wiring."))
    endpoint = config[device]
    port = endpoint["port"].strip()
    if not port:
        raise ValueError(T("請先選擇此設備的串列埠。", "Select this device's serial port first."))
    if wiring == "shared" or all(config[k]["port"].strip() for k in DEVICES):
        executor.validate_connection(config, wiring)
    address, rate = endpoint["address"], endpoint["baudrate"]
    # Construction checks bounds without opening a serial port.
    hardware.RTUClient(port, address, rate)
    return dict(port=port, address=address, baudrate=rate)


def x1_candidate(config, wiring):
    return (wiring == "isolated" and config.get("valveModel") == hardware.VALVE_MODEL
            and config.get("pumpModel") == hardware.PUMP_MODEL and config.get("capacityUl") == 250
            and all(config[k].get("address") == 128 and config[k].get("baudrate") == 9600
                    and re.fullmatch(r"COM[1-9][0-9]{0,3}", config[k]["port"].strip(), re.I)
                    for k in DEVICES))


def recovery_hardware(app):
    # A one-run USB binding was deliberately never saved in the draft. Restore
    # only the expected comparison keys, never the ports from the prior job.
    hw = deepcopy(app.project["hardware"])
    original = app.status.get("interruptedConnection") or {}
    if (app.wiring == "isolated" and "usbPairing" not in hw and original.get("usbPairing")
            and all(hw[k] == original.get(k) for k in DEVICES)):
        hw["usbPairing"] = deepcopy(original["usbPairing"])
    return hw


def stop_binding(app, config):
    """A standalone STOP must not silently follow a reassigned COM port."""
    folder = app.path.parent.parent
    expected = []
    if config.get("usbPairing") is not None:
        expected.append(config["usbPairing"])
    for name in ("manual-pump.pending", "manual-valve.pending", service_guard.PENDING):
        pending = folder / name
        present = service_guard.pending(folder) if name == service_guard.PENDING else pending.exists()
        if present:
            try:
                if pending.is_symlink() or not pending.is_file() or pending.stat().st_size > 65536:
                    raise ValueError("Invalid pending record.")
                expected.append(json.loads(pending.read_bytes())["binding"])
            except (ValueError, TypeError, OSError, KeyError, RecursionError) as err:
                raise ValueError("Cannot verify the original pump adapter. Check the pump immediately.") from err
    if app.status.get("recoveryRequired"):
        original = app.status.get("interruptedConnection")
        if not original or original.get("pump") != config["pump"]:
            raise ValueError("Cannot verify the original pump adapter. Check the pump immediately.")
        if original.get("usbPairing") is not None:
            expected.append(original["usbPairing"])
    if not expected:
        return None
    settings = config["pump"]
    for pair in expected:
        pump = pair.get("pump") if isinstance(pair, dict) else None
        if (not isinstance(pump, dict) or pump != expected[0].get("pump")
                or str(pump.get("port")).casefold() != settings["port"].strip().casefold()
                or any(pump.get(k) != settings[k] for k in ("address", "baudrate"))):
            raise ValueError("Cannot verify the original pump adapter. Check the pump immediately.")
    return deepcopy(expected[0])


def _pair(config, T):
    """Match USB adapters by read-only device identity, never by enumeration order."""
    found = hardware.enumerate_ports()
    usb = [x["port"] for x in found if (x.get("vid") is not None and x.get("pid") is not None)
           or re.match(r"^USB\b", x.get("hardware_id") or "", re.I)]
    selected = [config[k]["port"].strip() for k in DEVICES]
    if len(usb) == 2 and (config.get("usbPairing") or not any(selected)):
        selected = usb
    remaining = {p.casefold() for p in selected}
    if len(remaining) != 2 or not all(selected):
        raise ValueError(T("請選擇兩個不同的串列埠。", "Select two different serial ports."))
    binding = hardware.pair_adapters(config["pump"], config["valve"], selected)
    for key in DEVICES:
        item = binding[key]
        port = item["port"].casefold()
        if port not in remaining or any(item[x] != config[key][x] for x in ("address", "baudrate")):
            raise ValueError(T("設備識別不符，請分別核對。", "Unexpected device identity. Verify each device."))
        remaining.remove(port)
    return binding


def _describe(config, T):
    lines = []
    for key, title in zip(DEVICES, (T("幫浦", "Pump"), T("切換閥", "Valve"))):
        d = config.get(key) or {}
        pairs = config.get("usbPairing")
        a = pairs.get(key) if isinstance(pairs, dict) else None
        if not isinstance(a, dict):
            a = {}
        text = f"{title}   {d.get('port') or '—'}   ID {d.get('address')}   {d.get('baudrate')} Bd"
        if a:
            text += f"   USB {a.get('serial_number') or '—'}  @ {a.get('location') or '—'}"
            text += f"   VID/PID {a.get('vid')}/{a.get('pid')}   {a.get('hardware_id') or ''}"
        lines.append(text)
    return "\n".join(lines)


def _recovery(app, parent, ready):
    T, status = app.T, app.status
    run_id = status.get("runId")
    title = T("實機流程中斷", "Hardware run interrupted")
    block = card(parent, title, T("請到「檢查與復原」讀取目前位置。此頁僅顯示中斷時的歷史紀錄。",
                                  "Open Check & recover for current readings. Values here are historical."))
    block.pack(fill="x", pady=(0, 10))
    pid = status.get("valvePort")
    port = f"P{pid}" if type(pid) is int and 0 <= pid <= 8 else "—"
    stopped = (T("已收到 STOP 回覆", "STOP acknowledged") if status.get("stopAcknowledged")
               else T("未嘗試 STOP", "STOP not attempted") if status.get("stopAttempted") is False
               else T("STOP 寫入已阻擋", "STOP write blocked") if status.get("stopWritePrevented")
               else T("STOP 回覆未知", "STOP unconfirmed"))
    value = position063.short_notice(status, T) or f"{fmt(status.get('pumpPositionUl'))} µL"
    historical = f"{T('中斷時回讀','At interruption')}   {value}    {port}"
    warning = verify064.motion_warning(T,status)
    stop_note = warning or T("仍須核對停機", "Check stop status")
    label(block, f"{historical}    ·    {stopped}    ·    {stop_note}",
          color=RED if warning else AMBER, bold=bool(warning), wraplength=735).pack(fill="x")
    if run_id:
        label(block, f"{T('執行編號','Run ID')}   {run_id}", size=9, color=MUTED, wraplength=735).pack(fill="x")
    original = status.get("interruptedConnection")
    if original is None:
        label(block, T("缺少原始設定，請核對原設備及接線。","Original settings unavailable. Verify the devices and wiring."),
              color=RED, wraplength=735).pack(fill="x")
    elif original != executor.connection_details(recovery_hardware(app)):
        label(block, T("接線設定已變動。中斷前的設定如下。","Connection settings changed. Previous settings follow.")+
              "\n"+_describe(original,T), color=RED, wraplength=735).pack(fill="x")
    label(block,T("若曾在運動中斷電，請先依原廠說明恢復零位。","After power loss during motion, restore zero per the manufacturer's instructions."),
          color=AMBER, wraplength=735).pack(fill="x",pady=3)

    def review():
        if ready():
            app.go("recovery")

    def export():
        if app.busy():
            return
        path = filedialog.asksaveasfilename(parent=app.root, defaultextension=".json",
                                           initialfile=f"Microwell-Hardware-{run_id}.json",
                                           filetypes=[("JSON", "*.json")])
        if path:
            def save():
                record = app.runner.archive(run_id)
                dest = storage.require_export_path(path, app.path.parent.parent)
                storage.save_file(dest, json.dumps(record, indent=2, ensure_ascii=False))
            app.io(save, lambda _: app.notify(T("已匯出中斷紀錄。", "Interruption archive exported.")))

    actions = row(block)
    button(actions, T("檢查與復原", "Check & recover"), review, "primary").pack(side="left")
    if run_id:
        button(actions, T("匯出中斷紀錄", "Export interruption"), export).pack(side="left", padx=8)


def build(app, parent):
    T = app.T
    config = app.project["hardware"]
    modes = {"isolated": T("兩個獨立轉接器", "Separate adapters"), "shared": T("共用匯流排", "Shared bus")}
    limits = {0: T("精準  0 µL", "Exact  0 µL"),
              2: T("一般  ±2 µL", "Standard  ±2 µL"),
              3: T("寬容  ±3 µL", "Relaxed  ±3 µL")}
    roles = {"reagent": T("試劑", "Reagent"), "wash": T("清洗", "Wash"), "chip": T("晶片入口", "Chip inlet"),
             "waste": T("廢液", "Waste"), "unused": T("未使用", "Unused")}
    devices, ports = {}, {}
    initial = None

    def inputs():
        controls = [mode, capacity, limit, future]
        for fields in (*devices.values(), *ports.values()):
            controls.extend(fields)
        return controls

    def signature():
        return tuple(w.get() for w in inputs())

    def changed():
        return signature() != initial

    def ready():
        if app.busy():
            return False
        if changed():
            app.error(T("請先套用設定或還原變更。", "Apply or discard your changes first."))
            return False
        return True

    def guard():
        return not changed() or messagebox.askyesno(
            T("尚未套用", "Unapplied settings"),
            T("要放棄尚未套用的設備設定嗎？", "Discard unapplied device settings?"),
            parent=app.root, default=messagebox.NO)

    def save():
        if app.busy():
            return
        project = deepcopy(app.project)
        hw = project["hardware"]
        wiring = next((k for k, v in modes.items() if v == mode.get()), None)
        try:
            if not wiring:
                raise ValueError(T("請選擇接線方式。", "Select a wiring mode."))
            cap = float(capacity.get())
            if not 0 < cap <= 250:
                raise ValueError(T("可用容量須大於 0，且不超過 250 µL。", "Enter a usable capacity above 0 and at most 250 µL."))
            hw["usableCapacityUl"] = cap
            selected = next((n for n, text in limits.items() if text == limit.get()), None)
            if selected is None:
                raise ValueError(T("請選擇抽液容許誤差。", "Select an aspiration tolerance."))
            if selected != tolerance(hw):
                hw["volumeToleranceUl"] = selected
            proposed = rate_policy.parse_note(future.get(), T)
            for key, (port, address, rate) in devices.items():
                if not re.fullmatch(r"[0-9]{1,3}", address.get().strip()):
                    raise ValueError(T("設備站號須為整數。", "Enter an integer device address."))
                n = int(address.get())
                if not 1 <= n <= 247 or n == 127:
                    raise ValueError(T("站號為 1–247，不可使用 127。", "Addresses must be 1–247, excluding 127."))
                hw[key].update(port=port.get().strip(), address=n, baudrate=int(rate.get()))
            if all(hw[d]["port"] for d in DEVICES):
                executor.validate_connection({k: hw[k] for k in DEVICES}, wiring)
            for p in project["ports"]:
                name, role = ports[p["id"]]
                p.update(name=name.get().strip(), role=next(k for k, v in roles.items() if v == role.get()))
            if wiring == "shared" or any(hw[k] != config[k] for k in DEVICES):
                if "usbPairing" in hw and not messagebox.askyesno(
                        T("移除原配對", "Remove previous pairing"),
                        T("變更連線會移除 USB 配對，請在執行前重新配對。要繼續嗎？",
                          "Changing connections removes USB pairing. Pair again before use. Continue?"),
                        parent=app.root, default=messagebox.NO):
                    return
                hw.pop("usbPairing", None)
            validate(project, allow_empty=True)
        except (ValueError, OverflowError) as exc:
            app.error(str(exc))
            return
        # This note belongs to the desktop workspace, never to the hardware
        # configuration or workflow. Commit it atomically with the settings.
        key = rate_policy.NOTE_KEY
        prior = app.data.get(key)
        present = key in app.data
        if proposed is None:
            app.data.pop(key, None)
        else:
            app.data[key] = proposed
        app.dirty(None)
        committed = False
        try:
            committed = app.commit(project, wiring=wiring)
        finally:
            if not committed:
                if present:
                    app.data[key] = prior
                else:
                    app.data.pop(key, None)
                app.dirty(guard)
        if not committed:
            return
        if proposed != prior:
            app.notify(T("已儲存本機設定。預計上限僅供備註，本版實機仍限 60 或 120 µL/min。",
                         "Local settings saved. Planned limit for reference only. Live rates remain 60 or 120 µL/min."))
            return
        app.notify(T("已套用設定。設備上的站號與鮑率沒有變更。", "Settings applied. Device addresses and baud rates were not changed."))

    def refresh_ports():
        if app.busy():
            return

        def done(available):
            if not parent.winfo_exists():
                return
            for port, _, _ in devices.values():
                port.configure(values=[p["port"] for p in available])
            names = T("、", ", ").join(p["port"] for p in available)
            report.config(text=T("可選串列埠　","Available ports  ")+names if names else
                          T("找不到串列埠。", "No serial ports detected."), fg=MUTED if names else AMBER)
            report.pack(fill="x", pady=(3,0))
            raw_info.configure(text="\n".join(f"{p['port']}   {p.get('description') or ''}" for p in available))
            raw_info.pack(fill="x", pady=(6,0))
        app.io(hardware.enumerate_ports, done)

    def pair():
        if not ready():
            return
        if app.wiring != "isolated":
            app.error(T("請先套用兩個獨立轉接器設定。", "Apply the separate-adapter setting first."))
            return
        snapshot = deepcopy(app.project)

        def done(binding):
            if not parent.winfo_exists() or changed() or snapshot != app.project:
                app.error(T("設定已變更，請重新配對。", "Settings changed. Pair the adapters again."))
                return
            hw = snapshot["hardware"]
            for key in DEVICES:
                hw[key]["port"] = binding[key]["port"]
            hw["usbPairing"] = binding
            if app.commit(snapshot) is False:
                return
            app.notify(T("已唯讀核對並配對兩台設備。", "Identities checked and adapters paired."))
        app.io(lambda: _pair(snapshot["hardware"], T), done)

    def probe(key):
        if not ready():
            return
        try:
            params = connection_guard(config, app.wiring, key, T)
        except ValueError as exc:
            app.error(str(exc))
            return
        report.pack_forget()
        raw_info.pack_forget()

        def done(result):
            if not parent.winfo_exists():
                return
            values = result["values"]
            ok = result["type_matches_expected"] and result["address_matches"] and not values["error_raw"]
            expected = T("高位 0x02", "high byte 0x02") if key == "pump" else "8"
            identity = T("相符", "match") if result["type_matches_expected"] else T(f"預期 {expected}", f"expected {expected}")
            x1 = (key == "valve" and x1_candidate(config, app.wiring) and result["address_matches"]
                  and (values["baud_code_raw"], values["type_raw"], values["version_raw"], values["error_raw"]) == (4,1,256,0))
            if x1:
                identity = T("符合 X1 相容條件，啟動前須核對實機", "X1 profile detected. Verify the label before starting")
            address = str(values["reported_address"])
            if not result["address_matches"]:
                address += f" ≠ {result['address']}"
            message = (T("通訊成功", "Reply OK") + "   ID " + address + "   " +
                       T("類型", "Type") + f" {values['type_raw']} ({identity})")
            pos = (f"{values['current_position_raw']} → {values['target_position_raw']}" if key == "pump"
                   else f"P{values['current_port_raw']} → P{values['target_port_raw']}")
            if key == "pump":
                snapshot = dict(pumpPositionUl=values["current_position_raw"], pumpTargetUl=values["target_position_raw"])
                warning = position063.short_notice(snapshot, T, compact=True)
                if warning:
                    pos += "   ·   " + warning
                    ok = False  # colour of this label only
            if key == "valve" and values["current_port_raw"] == 0:
                pos += T("（目前為復位位置）", " (currently at reset)")
            raw = "   ".join(f"{reg}={v}" for reg, v in result["registers"].items())
            raw_info.configure(text=f"{result['port']}   {message}   ·   {T('錯誤碼','Error')} {values['error_raw']}\n{raw}")
            raw_info.pack(fill="x", pady=(6,0))
            title = T("幫浦", "Pump") if key=="pump" else T("切換閥", "Valve")
            parts = [f"{title} {result['port']}", T("上次讀取 → 目標（原始值）","Last reading → target (raw)") + "  " + pos]
            if not result["address_matches"]:
                parts.append(T("站號不符 ", "Address mismatch ") + address)
            if x1:
                parts.append(identity)
            elif not result["type_matches_expected"]:
                parts.append(T("類型不符", "Type mismatch") + f" {values['type_raw']} ({identity})")
            if values["error_raw"]:
                parts.append(T("設備警報 ", "Device alarm ") + str(values["error_raw"]))
            if key == "pump" and values.get("motion_state_raw") != 0:
                parts.append(T("幫浦回報運動中", "Pump reports motion") if values.get("motion_state_raw")==1
                             else T("無法核實停機", "Stop unverified"))
                ok = False
            report.config(text="   ·   ".join(parts), fg=TEAL if ok else AMBER if x1 else RED)
            report.pack(fill="x", pady=(3,0))
        app.io(lambda: hardware.read_snapshot(device=key, **params), done)

    if app.status.get("recoveryRequired"):
        _recovery(app, parent, ready)
    else:
        from desktop.shell040 import unresolved
        if unresolved(app):
            block = card(parent,T("設備操作待核對","Device operation pending review"))
            block.pack(fill="x", pady=(0, 10))
            button(block,T("檢查與復原","Check & recover"),lambda: ready() and app.go("recovery"),"primary").pack(anchor="w")

    def note(parent, text="", color=MUTED, size=9):
        line = label(parent, text, size, color, wraplength=410)
        line.bind("<Configure>",lambda e: line.configure(wraplength=max(140,e.width-6)))
        return line

    # Keep the same editors and validation signature through every disclosure.
    # A closed section must never commit, discard, probe or pair anything.
    def section(title, sub):
        group = card(parent)
        header = row(group, pady=0)
        title_widget = label(header, title, 11, bold=True)
        title_widget.pack(side="left")
        content = tk.Frame(group, bg=group.cget("bg"))
        def toggle():
            if content.winfo_manager():
                # Keep unapplied edits discoverable after a panel is folded.
                edited = any(str(w).startswith(str(content)+".") and w.get()!=value
                             for w, value in zip(inputs(), initial))
                suffix = T("  ·  未套用", "  ·  Unapplied") if edited else ""
                title_widget.configure(text=title + suffix)
                content.pack_forget()
                change.configure(text=T("展開", "Show"))
            else:
                title_widget.configure(text=title)
                content.pack(fill="x", pady=(7,0))
                change.configure(text=T("收合", "Hide"))
        change = button(header, T("展開", "Show"), toggle, "flat", width=-6)
        change.pack(side="right")
        title_widget.configure(cursor="hand2")
        title_widget.bind("<Button-1>", lambda e: toggle())
        if sub:
            note(content, sub).pack(fill="x", pady=(0,4))
        return group, content, toggle

    bus = card(parent, T("設備與接線", "Devices and wiring"),
               T("選擇 COM 埠並套用，再按「讀取」核對。此頁不會自動搜尋設備。",
                 "Choose and apply COM ports, then read each device. No automatic scans."))
    bus.pack(fill="x", pady=(0, 9))
    top = row(bus, pady=(0,5))
    mode = combo(top, list(modes.values()), modes.get(app.wiring, ""), width=18)
    mode.pack(side="left")
    button(top, T("更新串列埠", "Refresh ports"), refresh_ports).pack(side="left", padx=6)
    note(bus, T("X1 類型 1 請手動指定兩個 COM 埠，略過 USB 自動配對。",
                "For X1 Type 1, set both ports manually and skip USB pairing."), AMBER).pack(fill="x", pady=(0,4))
    grid = row(bus)
    grid.columnconfigure(1, weight=1)
    for i, text in enumerate((T("設備", "Device"), "COM", T("唯讀核對", "Read only"))):
        label(grid, text, 9, MUTED).grid(row=0, column=i, padx=(0,10), sticky="w")
    advanced, details, open_details = section(T("進階連線與讀值", "Connection details"),
          T("站號與鮑率僅改變本機連線設定。", "Address and baud edits change local connection settings only."))
    advanced.pack(fill="x", pady=(0,9))
    comm = row(details)
    comm.columnconfigure(1, weight=1)
    comm.columnconfigure(2, weight=1)
    for i, text in enumerate((T("設備","Device"),T("站號","Address"),T("鮑率","Baud"))):
        label(comm, text, 9, MUTED).grid(row=0,column=i,sticky="w")
    for i, (key, name) in enumerate(zip(DEVICES, (T("幫浦", "Pump"), T("切換閥", "Valve"))), 1):
        d = config[key]
        label(grid, name, bold=True).grid(row=i, column=0, sticky="w", padx=(0,16))
        label(comm, name, bold=True).grid(row=i, column=0, sticky="w", padx=(0,16))
        port = combo(grid, [], d["port"], width=13, editable=True)
        address = entry(comm, d["address"], width=8)
        rate = combo(comm, [str(r) for r in BAUDRATES], str(d["baudrate"]), width=8)
        devices[key] = (port, address, rate)
        port.grid(row=i, column=1, sticky="ew", padx=(0,10), pady=3)
        address.grid(row=i, column=1, sticky="ew", padx=(0,10), pady=3)
        rate.grid(row=i, column=2, sticky="ew", pady=3)
        button(grid, T("讀取", "Read"), lambda k=key: probe(k)).grid(row=i, column=2, sticky="ew", pady=3)
    if config.get("usbPairing"):
        pairing = T("上次 USB 配對", "Last USB pairing") + "\n" + _describe(config, T)
    else:
        pairing = T("尚未儲存 USB 配對。X1 類型 1 請直接核對指定的兩個 COM 埠。",
                    "No saved pairing. For X1 Type 1, verify both assigned ports directly.")
    button(details, T("配對兩個 USB", "Pair USB adapters"), pair).pack(anchor="w",pady=5)
    note(details,pairing).pack(fill="x")
    if not getattr(app, "preview", True) and x1_candidate(config, app.wiring):
        from desktop import ab078
        button(details, T("停穩後唯讀比較 A/B", "Compare A/B at rest"),
               lambda: ab078.start(app, ready, parent, report, raw_info), "flat").pack(anchor="w",pady=3)
    future_row = row(details)
    label(future_row, T("預計流速上限（未啟用）", "Planned limit (inactive)")).pack(side="left")
    future = entry(future_row, rate_policy.note_text(app.data), width=8)
    future.pack(side="left", padx=8)
    label(future_row, "µL/min", color=MUTED).pack(side="left")
    note(details, T("本版實機僅可用 60 或 120 µL/min。預計上限可留空，僅存於本機，更新後也不會自動啟用。",
                    "Only 60 and 120 µL/min are enabled. This optional local note stays inactive after updates.")).pack(fill="x")
    raw_info = note(details)
    report = note(bus, size=10)
    if app.wiring != "isolated" or any(config[k]["address"] != 128 or
                                      config[k]["baudrate"] != 9600 for k in DEVICES):
        open_details()

    names, fields, _ = section(T("孔位與可用容量", "Ports and usable capacity"),
                 T("更改孔位名稱不會改變管路尺寸。", "Renaming a port preserves its tubing dimensions."))
    if getattr(app,"stage060","main")=="main" or not any(p["id"]==8 and p["role"]=="waste" for p in app.project["ports"]):
        names.pack(fill="x", pady=(0,9))
    grid = row(fields)
    for p in sorted(app.project["ports"], key=lambda item: item["id"]):
        tag = label(grid, f"P{p['id']}", color=TEAL, bold=True)
        name = entry(grid, p["name"], width=12)
        role = combo(grid, list(roles.values()), roles[p["role"]], width=11)
        if p["id"]==8 and p["role"]=="waste":
            role.configure(state="disabled")
        ports[p["id"]] = (name, role)
        name.port_label = tag

    def arrange(event=None):
        from desktop.responsive061 import scale_of
        single = event is None or event.width / scale_of(grid) < 730
        if single == getattr(grid,"single",None):
            return
        grid.single = single
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(4, weight=0 if single else 1)
        for idx,(name,role) in enumerate(ports.values()):
            line,col = (idx,0) if single else (idx%4,(idx//4)*3)
            name.port_label.grid(row=line, column=col, padx=(0 if not col else 16,7))
            name.grid(row=line, column=col+1, sticky="ew", padx=(0,5), pady=3)
            role.grid(row=line, column=col+2, sticky="ew", pady=3)
    arrange()
    grid.bind("<Configure>", arrange, add="+")
    bottom = row(fields)
    label(bottom, T("可用容量", "Usable capacity")).pack(side="left")
    capacity = entry(bottom, config["usableCapacityUl"], width=8)
    capacity.pack(side="left", padx=8)
    label(bottom, "/ 250 µL", color=MUTED).pack(side="left")
    volume = row(fields)
    label(volume, T("抽液容許誤差", "Aspiration tolerance")).pack(side="left")
    limit = combo(volume, list(limits.values()), limits[tolerance(config)], width=17)
    limit.pack(side="left", padx=8)
    note(fields, T("僅限自動抽液。確認柱塞停穩且原目標已解除後，可按回讀位置繼續。排液回零仍須精確到位。",
                   "Automatic aspiration only. Continue from the verified position once stopped and the old target has cleared. Dispensing still requires exact zero.")).pack(fill="x")
    bar = row(parent)
    button(bar, T("套用設定", "Apply settings"), save, "primary").pack(side="right")
    button(bar, T("還原變更", "Discard edits"), lambda: app.refresh() if not app.busy() else None).pack(side="right", padx=7)
    initial = signature()
    app.dirty(guard)
