"""Separate read-only reviews from operator-confirmed device actions."""
from desktop import rc_route, rc_recover, rc_match

ACTIONS = ("route_waste", "review_waste", "close_waste", "match_current", "close_external")


def mapped(project):
    ports = project.get("ports", [])
    return (isinstance(ports, list) and len(ports) == 8
            and all(isinstance(p, dict) and type(p.get("id")) is int for p in ports)
            and sorted(p["id"] for p in ports) == list(range(1,9))
            and [p["role"] for p in ports if p["id"] == 8 and "role" in p] == ["waste"])


def stage(app, folder, r):
    if (app.preview or getattr(app,"wiring",None) != "isolated" or r is None or
            r.kind != "manual" or r.motion or r.alarm or not r._evidence):
        return ""
    if r.port == 0 and rc_route.eligible(r):
        if rc_route.attempted(folder, r):
            return "used"
        return "route_waste" if mapped(app.project) else "mapping"
    if r.port == 8:
        if not mapped(app.project) and rc_route.attempted(folder, r):
            return "mapping"
        if rc_route.can_confirm(folder, r):
            return "review_waste"
        if rc_route.receipt_bound(folder, r):
            if r.position != r.target:
                if rc_match.attempted(folder, r):
                    return "attempted"
                return "match_current" if rc_match.eligible(folder, r) else "stale"
            if r.position == 0 or rc_route.stationary_bound(folder, r):
                return "close_waste"
            return "close_external" if rc_recover.can_external(folder, r) else "changed"
    return ""


def describe(stage, r, T):
    prompts = {
        "mapping": (T("先核對廢液孔", "Check waste assignment"),
                    T("請至「設備與孔位」核對 P8。", "Review P8 in Devices and ports."),
                    T("P8 必須設定為廢液，並現場確認接管。", "P8 must be assigned to waste. Verify the physical line.")),
        "route_waste": (T("先核對流路，僅切換閥", "Verify the line • valve only"),
                    T("P0 是復位位置。此步只切到 P8，幫浦保持停止，保留原行程。",
                      "P0 is the reset position. Only the valve moves to P8. The pump stays stopped and locked."),
                    T("無法確認無壓時請停在此處。切閥指令送出後無法撤回。",
                      "If pressure is unknown, stop here. A valve command cannot be recalled.")),
        "used": (T("已記錄切閥嘗試", "Selection already attempted"),
                 T("禁止重送。請核對實體閥位。", "No retry. Inspect the physical port."),
                 T("兩機停穩後按「重新檢查」。僅在確認到達 P8 時才能核對切閥結果。",
                   "Recheck after both devices stop. Review only after verified arrival at P8.")),
        "review_waste": (T("核對 P8 到位", "Review P8 arrival"),
                    T("前次切換未完整確認。現在只讀取兩台設備。", "Earlier arrival unconfirmed. Read both devices again."),
                    T("不會重送切閥指令或移動柱塞。", "No selection retry or pump motion.")),
        "match_current": (T("P8 已到位，幫浦保留舊目標", "P8 verified • old target retained"),
                T(f"目前 {r.position} µL，舊目標 {r.target} µL。若已使用原廠程式，請先關閉並重新檢查。",
                  f"Position {r.position} µL, old target {r.target} µL. Close the vendor utility and recheck first."),
                T(f"僅限人工監看。將目標設成目前的 {r.position} µL 一次，柱塞仍可能移動。若無法接受意外抽排，請保留目前位置。",
                  f"Supervised only. Set the target once to {r.position} µL. Motion is possible. Keep position if either direction is unsafe.")),
        "attempted": (T("已嘗試設定，尚未確認到位", "Set attempted • position unconfirmed"),
                T("原行程仍鎖定，不會重送設定。", "Original stroke locked. No repeat write."),
                T("核實兩機停穩、零點和流路後按「重新檢查」。勿續跑或重送。",
                  "Verify physical stop, reference and route, then recheck. Do not resume or retry.")),
        "close_external": (T("核對原廠程式操作後的位置", "Review position after external control"),
                T(f"P8，位置和目標均為 {r.position} µL。原行程將記為中斷。",
                  f"P8, both readings {r.position} µL. Original stroke remains interrupted."),
                T("只在你確實用原廠程式移到這個位置時封存。只讀取設備，保留柱塞位置。",
                  "Archive only if you deliberately moved here with the vendor utility. Read only. Position retained.")),
        "stale": (T("P8 已到位，幫浦仍有舊目標", "P8 confirmed • old pump target"),
                  T(f"柱塞 {r.position} µL、目標 {r.target} µL。保留鎖定，不續跑也不退液。",
                    f"Position {r.position} µL, target {r.target} µL. Locked. No resume or dispense."),
                  T("請核對停機、原接線與零點。若使用過原廠程式，請先關閉再按「重新檢查」。",
                    "Verify stop, original wiring and reference. Close any vendor utility before rechecking.")),
        "changed": (T("柱塞位置已變動", "Pump position changed"),
                    T("無法核對原行程，保持鎖定。", "Original stroke could not be verified. Locked."),
                    T("核對停機、零點和原行程後重新檢查。", "Verify stop, reference and original stroke before rechecking.")),
        "close_waste": (T("P8 到位，核對中斷行程", "P8 confirmed • review interruption"),
                    T("位置與目標相符。唯讀核對後封存，不會續跑。", "Position and target match. Review and archive only. No resume."),
                    T("保留目前位置。結案後另行確認退液。", "Keep position. Confirm dispensing separately after review.")
                    if r.position else T("核對結案後可準備連動測試。", "Prepare a pair test after review."))
    }
    return prompts[stage]


def checks(action, r, T):
    if action == "match_current":
        texts = [T("原廠程式已關閉。原接線正確，兩機停穩，零點及位置已核實",
                   "Vendor app closed. Wiring, stop, reference and position verified."),
                 T("幫浦與管路已充液、無壓，晶片與試劑已隔離",
                   "Pump and line primed, no pressure. Chip and stock isolated."),
                 T("P8 暢通至開放廢液容器，出口未浸入廢液",
                   "P8 clear to vented waste. Outlet above the waste liquid."),
                 T("人在旁監看，可接受任一方向的意外動作",
                   "I am monitoring. Unexpected motion in either direction is safe.")]
    elif action == "close_external":
        texts = [T(f"我用原廠程式移至 {r.position} µL，已關閉程式並核實兩機停穩",
                   f"I moved to {r.position} µL externally, closed the utility and verified stop."),
                 T("已確認原接線、P8、已充液、無壓且流路正確",
                   "Original wiring and P8 verified. Primed, unpressurized and correctly routed."),
                 T("零點有效，實際位置與回讀相符，原行程以中斷結案",
                   "Reference and physical position verified. Archive as interrupted.")]
    elif action == "route_waste":
        texts = [T("已核對原接線，柱塞與閥都已停穩", "Original wiring verified. Both devices are stationary."),
                 T("已確認幫浦及閥兩側均無壓，可安全切閥", "Pump and both sides of valve unpressurized. Safe to switch."),
                 T("晶片與試劑已隔離，P8 通往開放、暢通的廢液容器",
                   "Chip and stock isolated. P8 leads to an open, unobstructed waste container.")]
    else:
        texts = [T("已核對實際停機、P8 到位及原接線", "Stop, P8 position and original wiring verified."),
                 T("已確認無壓，P8 通往開放的廢液容器", "No pressure. P8 leads to vented waste.")]
        if action == "close_waste":
            texts.append(T("機械零點有效，實際位置與回讀相符，原行程以中斷結案",
                           "Valid reference and physical position verified. Archive as interrupted."))
    if r.x1:
        texts.append(T("已確認 X1 八通閥銘牌", "X1 eight-port label verified."))
    return texts


def confirm(action, r, T):
    if action == "route_waste":
        return (T("只切換閥至 P8", "Select P8 only"),
                T(f"將執行一次 P0 → P8。柱塞 {r.position} µL，目標 {r.target} µL。請再次核實兩端無壓、P8 暢通且可安全切換。切換後無法撤回。繼續嗎？",
                  f"One P0 → P8 command. Pump {r.position} µL, target {r.target} µL. Verify no pressure, an open P8 and safe valve motion. Cannot recall this command. Proceed?"))
    if action == "match_current":
        return (T("確認單次寫入幫浦目標", "Confirm one pump target write"),
                T(f"固定 P8，將目標由 {r.target} 改為目前的 {r.position} µL。柱塞可能移動，F12 可要求停止。這一步不會封存或續跑。確認現場可接受意外抽排並執行一次？",
                  f"Keep P8. Change the target from {r.target} to {r.position} µL. Motion possible. F12 requests stop. No archive or resume. Safe in either direction? Send once?"))
    if action == "close_external":
        return (T("核對原廠操作並封存", "Review external position and archive"),
                T(f"將再讀取兩次。若 P8、{r.position}／{r.position} µL 均相符，保留現況，原行程以中斷封存。確定嗎？",
                  f"Read twice. If P8 and {r.position}/{r.position} µL match, preserve position and archive the original stroke as interrupted. Proceed?"))
    if action == "review_waste":
        return T("核對 P8", "Review P8"), T("唯讀核對並記錄到位結果？", "Read both devices and record P8 arrival?")
    return (T("封存中斷行程", "Archive interruption"),
            T(f"確認 P8、位置與目標均為 {r.position} µL，保留目前位置並封存原紀錄？不會移動設備。",
              f"P8 verified, position and target both {r.position} µL. Archive as interrupted without moving?"))

def support_note(r, T):
    """Technical question without user, job, port or adapter identifiers."""
    pid, vid = r._evidence.check.pump, r._evidence.check.valve
    if r.position == r.target or r.kind != "manual" or r.motion or r.alarm or not vid:
        raise ValueError("No stopped paired stroke to report.")
    facts = (f"HC Modbus RTU · 250 µL / 0x{pid[2]:04X} / FW 0x{pid[3]:04X}"
             f" · X1 / 0x{vid[2]:04X} / FW 0x{vid[3]:04X}\n")
    return facts + T(
        f"STOP 後柱塞位置 {r.position} µL，目標 {r.target} µL，運動值與警報皆 0，閥在 P{r.port}。"
        "此韌體能否在柱塞不動、保留機械零點的情況下取消舊目標？"
        "請提供適用此版的原廠操作順序、流路前提及成功時的位置與目標回讀。若無此功能，請提供正式復原程序。",
        f"After STOP, plunger {r.position} µL, target {r.target} µL, motion and alarms 0, valve P{r.port}. "
        "Can this firmware cancel the retained target without moving the plunger or changing its reference? "
        "Please specify the supported procedure, fluid path requirements and expected position/target readings, "
        "or the official recovery procedure if cancellation is unavailable.")
