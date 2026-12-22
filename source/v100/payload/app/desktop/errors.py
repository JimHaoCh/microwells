"""Translate known diagnostics for display only. Preserve the original logs."""
import re
import service_guard


_ZH = {
    "A response from another device was received. Check the addresses and wiring.":
        "回覆開頭與預期站號不符。請核對站號、接線及通訊紀錄。",
    "The response data length does not match.": "設備回覆長度與查詢不符。",
    "The response CRC is invalid.": "設備回覆的 CRC 校驗失敗。",
    "Unexpected pending data after a timed-out read.": "查詢逾時後仍有資料到達，未採用該筆回覆。",
    "Read window too short for a complete reply. Query not sent.": "剩餘時間不足以收完回覆，本次未送出查詢。",
    "Delayed or unexpected serial data. Request not sent.": "收到延遲或非預期的序列資料，本次未送出請求。",
    "Communication reviewed at original port. Actual volume unverified.":
        "通訊異常後已在原孔位完成唯讀核對。實際排液量待核實。",
    "Automatic communication review could not verify this discharge.":
        "通訊異常後自動核對未通過，無法確認本次排液已完成。",
    "Original port zero not verified in time. Manual recovery required.":
        "原孔位限時核對未確認回零，請在「檢查與復原」核對，勿重送排液。",
    "Original port read-only verification failed. Check devices.":
        "原孔位唯讀核對失敗。請檢查設備，未發出自動復位指令。",
    "P8 still reports 26844. Checking the original waste route before deciding.":
        "原 P8 五秒後仍回報 26844，正在核對原廢液流路。",
    "P1 zero not verified in time. Manual recovery required.":
        "P1 限時核對未確認回零。請在「檢查與復原」核對，勿重送注入。",
    "P1 read-only verification failed. Check devices.":
        "P1 唯讀核對失敗，請檢查設備。未發出自動復位指令。",
    "P1 zero verification failed.":
        "P1 回零讀值不符。請確認設備與實際輸送狀態。",
    "Zero verification incomplete.": "回零核對未完成。",
    "Repeated 26844 on the original P8 waste stroke. Preparing one optical return.":
        "原 P8 排廢行程反覆回報 26844，準備進行一次光電復位。",
    "Repeated zero and 26844. Checking the original waste route before deciding.":
        "讀值在零點與 26844 之間反覆跳動，正在核對原 P8 廢液流路。",
    "Persistent 26844 on the original P8 waste stroke. Preparing one optical return.":
        "原 P8 排廢行程持續回報 26844，準備進行一次光電復位。",
    "P8 optical return verified at rest. Volume unknown. No discharge repeated.":
        "P8 光電復位後已核實回零並停穩，實際液量未知，未重送排液。",
    "P8 zero verified before optical return. No return command sent.":
        "P8 已自行回零並通過核對，未送出復位指令。",
    "P8 optical return unconfirmed. Do not resend.": "P8 光電復位未核實，請勿重送。",
    "P8 optical return not verified. Check devices. Do not repeat.":
        "P8 光電復位未核實，請在現場檢查設備，勿重送復位。",
    "Draw endpoint verified within tolerance.": "已核實柱塞停穩且原目標解除，採用容許範圍內的柱塞位置。",
    "Automatic draw verification disagreed. Position unconfirmed.": "抽液末端回讀不一致，無法核實到位。請查看中斷紀錄。",
    "Stopped state unconfirmed after an ambiguous single-register response.": "單一暫存器回覆的來源無法核實，請在現場確認停機。",
    "Invalid automatic volume tolerance.": "抽液容許誤差須為 0、±2 或 ±3 µL。",
    "Pump position or target is out of range. No volume inferred from the raw reading.": "柱塞位置或目標回傳超出量程。異常原始值無法換算為液量。",
    "Unexpected chip rinse fields.": "晶片清洗步驟有缺漏或額外欄位。",
    "Chip rinsing requires wash P7 and chip P1.": "晶片清洗須使用 P7 清洗液與 P1 晶片入口。",
    "Hardware run started. Displayed volumes are position-derived estimates, not flow sensor measurements.": "實機流程已啟動。體積依柱塞位置估算，實際流量需另行核對。",
    "Waiting for manual confirmation.": "等待人工確認。",
    "Manual checkpoint confirmed.": "已完成人工確認。",
    "Priming stroke completed (position readback).": "本段排氣行程已核對。",
    "Step completed (position readback)": "步驟完成，位置回讀相符。",
    "Hardware run completed. Actual flow-rate accuracy has not been verified.": "實機流程完成。實際流率精確度仍需另行驗證。",
    service_guard.REVIEW: service_guard.REVIEW_ZH,
    "Choose a location outside the application data folder.": "請選擇 MicrowellFlow 資料夾以外的匯出位置。",
    "Specify a serial port for both devices.": "請分別指定幫浦與切換閥的 COM 埠。",
    "Select the current RS485 wiring arrangement first.": "請先選擇目前的 RS485 接線方式。",
    "Select two different serial ports for the USB adapters.": "請為兩個 USB 轉接器選擇不同的 COM 埠。",
    "A shared bus requires the same serial port and baud rate, with different device addresses.":
        "共用匯流排時，請選用相同的 COM 埠及鮑率，並設定不同的設備站號。",
    "Pump and valve on a shared bus must use different addresses and the same baud rate.":
        "共用匯流排時，幫浦與切換閥須使用不同站號及相同鮑率。",
    "Select a valid serial port.": "請選擇有效的 COM 埠。",
    "This baud rate is not supported.": "不支援此鮑率。",
    "Check the pump and valve addresses and baud rates.": "請核對幫浦與切換閥的站號和鮑率。",
    "The manufacturer documents broadcast semantics for 0x7F (127). This address is not permitted in this interface.":
        "原廠將 0x7F (127) 定為廣播站號，此介面禁止使用。",
    "Address 127 is reserved.": "站號 127 為保留站號。",
    "A selected serial port is missing or duplicated. Refresh the port list.": "選取的 COM 埠不存在或重複，請重新整理清單。",
    "USB pairing does not match the two device configurations.": "USB 配對紀錄與兩台設備的設定不符。",
    "USB pairing failed. Check the two adapters, device addresses and baud rates.": "USB 配對失敗，請核對兩個轉接器、設備站號和鮑率。",
    "USB pairing changed. Pair the adapters again before starting.": "USB 配對已變更，請重新配對後再啟動。",
    "Unexpected device identity or device error. Check each device separately.": "設備識別不符或設備回報錯誤，請分別檢查。",
    "The device response timed out or its frame is incomplete.": "設備回應逾時或回傳資料不完整。",
    "The serial port is not open.": "尚未開啟 COM 埠。",
    "The serial write was incomplete. The command was not completed or retried.": "序列埠寫入不完整，指令未完成，系統未重試。",
    "The serial adapter is being used by another run.": "另一個流程正在使用此轉接器。",
    "A hardware run is already active.": "已有實機流程執行中。",
    "The run archive is unavailable.": "無法存取執行紀錄。",
    "The recovery record could not be updated. Check local storage.": "無法更新復原紀錄，請檢查本機儲存空間。",
    "Confirm physical stop, routing and zero position before recovery.": "復原前請確認設備已實際停止、流路正確且幫浦已歸零。",
    "No interrupted run requires recovery.": "沒有需要復原的中斷流程。",
    "The interrupted run has changed. Refresh hardware status before recovery.": "中斷流程已變更，請先更新設備狀態再復原。",
    "Pair both USB adapters again before recovery.": "復原前請重新配對兩個 USB 轉接器。",
    "Connections changed. Verify both devices before unlocking.": "連線設定已變更，解鎖前請重新核對兩台設備。",
    "Recovery is required before starting another run.": "請先完成復原，再啟動新流程。",
    "Both current and target pump positions must be 0 µL before starting. Complete fluid-path preparation and zeroing first.":
        "啟動前，幫浦目前位置和目標位置均須為 0 µL。請先完成流路準備及幫浦歸零。",
    "The initial valve position has not been confirmed.": "尚未確認切換閥的起始位置。",
    "The checkpoint is no longer waiting. Refresh hardware status.": "此確認點已失效，請更新設備狀態。",
    "The valve position changed or could not be verified. Further actions were cancelled.": "閥位已變更或無法核對，已取消後續動作。",
    "The pump position changed while waiting. Further actions were cancelled.": "等待期間幫浦位置發生變化，已取消後續動作。",
    "Unexpected pump target or direction. Volume updates were suspended.": "幫浦目標位置或方向異常，已暫停更新體積。",
    "Pump position does not match the expected position. The next move was not started.": "幫浦位置與預期不符，未啟動下一個動作。",
    "The priming step has missing or unexpected fields.": "分段排氣步驟有缺漏或額外欄位。",
    "Use a reagent or wash source at P2–P7 and waste at P8 for priming.": "分段排氣須從 P2–P7 的試劑孔或清洗液孔吸入，由 P8 排出廢液。",
    "Priming stroke must be a positive whole number of µL within usable capacity.": "每段排氣量須為正整數 µL，且不得超過可用容量。",
    "Priming total must be a positive whole number of µL within 100 strokes.": "排氣總量須為正整數 µL，且可在 100 段內完成。",
    "Priming rate must be 60 or 120 µL/min.": "排氣流量須為 60 或 120 µL/min。",
    "Run priming separately from the protocol.": "請在流程外單獨執行分段排氣。",
    "Select 60 or 120 µL/min for continuous delivery. Low-rate pulses are disabled.": "請選擇連續輸送的 60 或 120 µL/min。已停用低流率脈衝。",
    "Continuous delivery only. Confirm flow rates and line displacement before starting.": "僅支援連續輸送。啟動前請核對流率與管路置換量。",
    "Run priming separately.": "請單獨執行分段排氣。",
    "Invalid step. Run priming separately.": "步驟無效，請單獨執行分段排氣。",
    "Confirm the priming route, pump zero position and waste outlet before starting.": "啟動前請核對排氣流路、幫浦零位和廢液出口。",
    "Confirm all three conditions: port routing and outlets, zero position and line priming, and direction, rate and line displacement.":
        "請確認三項條件，包括孔位與出口、幫浦零位與管路預充，以及抽排方向、流率與管路置換量。",
    "Tubing settings must include a port length map for P1–P8.": "管路設定須包含 P1–P8 的管長對照表。",
    "Tubing diameter overrides must use physical ports P1–P8.": "個別管路內徑僅可設定於 P1–P8。",
    "Tubing volume is outside the supported numeric range.": "管路體積超出可計算範圍。",
    "Tubing inner diameter must be a positive number in mm.": "管路內徑須大於 0 mm。",
    "Tubing lengths must be nonnegative numbers in cm or blank.": "管長須為非負數，單位為 cm，也可留白。",
    "Invalid inventory settings.": "餘量設定無效。",
    "Invalid experiment details.": "實驗資料格式無效。",
    "Invalid calibration record.": "校正紀錄格式無效。",
    "Enter a protocol name (1–120 characters).": "請輸入流程名稱（1–120 字元）。",
    "Enter an instruction (1–120 characters).": "請輸入操作說明（1–120 字元）。",
    "This protocol format is not supported.": "不支援此流程格式。",
    "Unsupported Microwell protocol format.": "不支援此 Microwell 流程格式。",
    "Protocol exceeds 2 MiB.": "流程檔超過 2 MiB。",
    "Expected JSON up to 2 MiB.": "請提供不超過 2 MiB 的 JSON 檔。",
    "Duplicate JSON field.": "JSON 欄位重複。",
    "Invalid protocol JSON.": "流程檔的 JSON 格式無效。",
    "Invalid JSON value or non-finite number.": "JSON 內容無效或含非有限數值。",
    "A protocol must contain 1–500 steps.": "流程須包含 1–500 個步驟。",
    "Include between 1 and 500 steps.": "請加入 1 至 500 個步驟。",
    "The protocol expands to more than 10,000 actions.": "流程展開後超過 10,000 個動作。",
    "The expanded protocol contains too many actions.": "流程展開後的動作數過多。",
    "Specify all 8 ports.": "請完整設定 8 個孔位。",
    "All eight physical ports are required.": "請完整設定 8 個實體孔位。",
    "Invalid port role.": "孔位用途無效。",
    "Every active port must have a unique name.": "使用中的孔位須有名稱，且不能重複。",
    "Enter usable capacity in µL.": "請輸入幫浦可用容量（µL）。",
    "Enter a positive volume (µL).": "體積須大於 0 µL。",
    "Rate must be positive (µL/min).": "流量須大於 0 µL/min。",
    "Target volume plus line displacement exceeds usable capacity. Refilling within a step is not supported.":
        "目標體積加上管路置換量超出可用容量，同一步驟內無法重新吸液。",
    "Conditioning volume and count must both be zero or both positive.": "預潤洗體積及次數須同時為零，或同時大於零。",
    "Reagent conditioning volume and cycles must both be zero, or both be greater than zero.": "試劑預潤洗體積及次數須同時為零，或同時大於零。",
}

_FIELDS = {
    "Chip rinse volume": "晶片清洗體積", "Chip rinse cycles": "晶片清洗次數",
    "Chip rinse aspiration rate": "晶片清洗抽液流率", "Chip rinse discharge rate": "晶片清洗排液流率",
    "Usable capacity": "可用容量", "Port": "孔位", "Port ID": "孔位編號",
    "sourcePort": "試劑孔", "chipPort": "晶片孔", "washPort": "清洗液孔", "wastePort": "廢液孔",
    "pump address": "幫浦站號", "valve address": "切換閥站號",
    "Target volume": "目標體積", "Volume (µL)": "體積（µL）", "Line displacement": "管路置換量",
    "Displacement (µL)": "置換量（µL）", "Pulse volume": "單次脈衝體積", "Pulse (µL)": "單次脈衝體積（µL）",
    "Average flow rate": "平均流量", "Average rate (µL/min)": "平均流量（µL/min）", "Rate": "流量",
    "Continuous delivery rate": "連續輸送流量", "Aspiration rate": "吸入流量",
    "Reagent conditioning volume": "預潤洗體積", "Conditioning volume (µL)": "預潤洗體積（µL）",
    "Reagent conditioning cycles": "預潤洗次數", "Conditioning cycles": "預潤洗次數",
    "Wash volume": "清洗體積", "Wash cycles": "清洗次數", "Wash discharge rate": "清洗排出流量",
    "Wash aspiration rate": "清洗吸入流量", "Wait duration in seconds": "等待時間（秒）", "Wait duration (s)": "等待時間（s）",
}

for field, label in _FIELDS.items():
    _ZH[field + " must be a finite number."] = label + "須為有限數值。"
    _ZH[field + " is outside the allowed range."] = label + "超出允許範圍。"
    _ZH[field + " must be a whole number. Hardware volume registers use whole µL; values are not rounded automatically."] = (
        label + "須為整數。實機體積暫存器以整數 µL 計量，程式不會自動四捨五入。")
    _ZH[field + " must be 60 or 120 µL/min in this hardware release."] = label + "在此版實機須為 60 或 120 µL/min。"

_ZH.update({
    "Stopped by the user. Incomplete steps will not resume automatically.": "已依要求中止。未完成的步驟不會自動續跑。",
    "A previous hardware run was interrupted. Verify both devices before restarting.": "上次實機流程中斷，請先核對兩台設備。",
    "One STOP command was acknowledged. Physical stop remains unconfirmed.": "已收到單次停止指令回覆，仍須確認實體停機。",
    "STOP acknowledgement is unconfirmed. The command was not retried; check the devices.": "未確認停止指令回覆，未重送。請立即檢查實機。",
    "Planned motion. Completion requires readback.": "已記錄預定動作，待回讀確認。",
    "Sleep or a timing interruption was detected. Verify both devices before restarting.": "偵測到休眠或時間中斷，請先核對兩台設備。",
    "Cannot verify the original pump adapter. Check the pump immediately.": "無法核對原幫浦轉接器，未送出停止指令。請立即確認實機。",
    "Zero position readback did not match. Further actions were cancelled.": "零點回讀不符，已取消後續操作。",
    "Speed changed during release check. Lock retained.": "解鎖複核時速度讀值改變，已保留鎖定。",
    "Pump speed changed during motion. Further actions were cancelled.": "柱塞運動中速度回讀改變，已取消後續操作。",
    "Review the pending pump stroke in Manual tests.": "上次抽排結果未確認。請到「手動測試」核對幫浦位置。",
    "Verify the X1 profile, original USB adapters and working port before starting.": "請核對 X1 型號、原 USB 轉接器與工作孔位，再啟動流程。",
    "The device identity changed. Check both devices.": "設備識別資料已改變，請重新核對兩台設備。",
    "The pump is not stationary. Check its position and motion state.": "未確認柱塞停穩，請核對位置與運動狀態。",
    "Unexpected valve position or target. Further actions were cancelled.": "閥位或目標與預期不符，已取消後續操作。",
    "Valve confirmation exceeded 8 seconds. No write was retried.": "8 秒內未完成閥位核對。未重送切換指令。",
    "No valve reply. Rechecking status only.": "閥未回應，僅重新查詢狀態。",
    "Device verification is required before writing.": "寫入前須先完成設備核對。",
    "Pump speed readback differs from the requested setting. No target was sent.": "幫浦速度回讀不符，未送出目標位置。",
    "Review the original USB adapters before recovery.": "請先核對原本的兩個 USB 轉接器，再進行復原。",
    "P0 is the reset position. Select a working port in Manual tests before starting.":
        "P0 為復位位置。請先到「手動測試」確認並選擇工作孔位，再啟動流程。",
    "Review the pending valve selection in Manual tests.":
        "上次切閥結果尚未確認。請到「手動測試」核對實體位置與設備回讀。",
    "Type 1 cannot be paired as an 8-port valve. Use Manual tests with assigned ports.":
        "X1 類型 1 請手動指定兩個 COM 埠並套用設定，略過自動配對。啟動時會核對兩台設備。",
    "Select a COM port.": "請在設備設定指定有效的 COM 埠。",
})

_PATTERNS = (
    (r"chip_rinse cycle (\d+) completed", r"第 \1 次晶片清洗完成。"),
    (r"wash cycle (\d+) completed", r"第 \1 次旁路清洗完成。"),
    (r"conditioning cycle (\d+) completed", r"第 \1 次試劑預洗完成。"),
    (r"Valve position readback matched: (.+)", r"閥位回讀相符，\1"),
    (r"([a-z]+) did not report the target position before the timeout. Further actions were cancelled.", r"設備未在期限內回報目標位置，已取消後續動作。"),
    (r"Valve type (\d+), expected 8\. Open Manual tests\. Automatic operation is blocked\.",
     r"切換閥回報類型 \1，預期為 8。已阻擋自動執行，請到「手動測試」核對。"),
    (r"Pump type (\d+), expected high byte 0x02\.", r"幫浦回報類型 \1，預期高位元組為 0x02。"),
    (r"valve reported ID (\d+), expected (\d+)\.", r"切換閥回報站號 \1，設定為 \2。"),
    (r"pump reported ID (\d+), expected (\d+)\.", r"幫浦回報站號 \1，設定為 \2。"),
    (r"Insufficient waste capacity at (P[1-8])\.", r"\1 廢液容器的剩餘容量不足。"),
    (r"Insufficient usable volume at (P[1-8])\.", r"\1 的可用液量不足。"),
    (r"The role of (P[1-8]) does not match this step\.", r"\1 的用途與此步驟不符。"),
    (r"Duplicate active port name at (P[1-8])\.", r"\1 與其他使用中的孔位名稱重複。"),
    (r"Invalid name or duplicate port (P[1-8])\.", r"\1 名稱無效或孔位重複。"),
    (r"Required volume exceeds usable capacity \(([0-9.eE+-]+) µL\)\.", r"所需體積超出可用容量（\1 µL）。"),
    (r"Step (\d+) has an invalid or duplicate ID\.", r"步驟 \1 的 ID 無效或重複。"),
)


def message(lang, error):
    """Keep unknown diagnostics verbatim, including device-specific details."""
    raw = str(error)
    if lang != "zh":
        return raw
    step = re.fullmatch(r"Step (\d+) · (.+)", raw)
    text = step[2] if step else raw
    zh = _ZH.get(text)
    if zh is None:
        for pattern, replacement in _PATTERNS:
            match = re.fullmatch(pattern, text)
            if match:
                zh = match.expand(replacement)
                break
    device = re.fullmatch(r"(pump|valve) error register: (0x[0-9A-Fa-f]{4})\.", text)
    if device:
        zh = ("幫浦" if device[1] == "pump" else "切換閥") + "錯誤暫存器代碼 " + device[2] + "。"
    role = re.fullmatch(r"(P[1-8]) must have the (reagent|wash|waste|chip) role\.", text)
    if role:
        name = {"reagent": "試劑", "wash": "清洗液", "waste": "廢液", "chip": "晶片"}[role[2]]
        zh = f"{role[1]} 須設為{name}孔。"
    if zh is None:
        return raw
    return f"步驟 {step[1]} · {zh}" if step else zh
