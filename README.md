# Microwell Flow · V1.0.0

在 Windows 上編排柱塞幫浦與八通閥的抽液、注入、沖洗和等待步驟。Flow 提供繁體中文與英文介面。隨附的 Microwell Check 可離線查閱通訊紀錄，全程不開啟串列埠。

Build and run aspiration, dispensing, washing and timed holds on Windows with a plunger pump and an eight-port valve. Flow offers Traditional Chinese and English interfaces. The companion app, Microwell Check, reviews logs offline without opening a serial port.

**[下載 Windows 完整套件 · Download for Windows (88.2 MiB)](https://github.com/JimHaoCh/microwells/releases/download/v1.0.0/Microwell_Flow_v1.0.0_Windows.zip)**　·　[版本與個別檔案 · Release](https://github.com/JimHaoCh/microwells/releases/tag/v1.0.0)　·　[SHA-256](SHA256SUMS.txt)

**[硬體與接線 · Hardware & connections](hardware/)**　·　[支架尺寸與零件 · Stand & parts](hardware/stand-v12/)　·　[下載支架 · STEP ZIP](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/Shared_Stand_v12_STEP.zip)

## 快速開始 · Quick start

| 繁體中文 | English |
| --- | --- |
| **1　下載**　上方 Windows 套件已含 Flow、Check 和執行環境。兩支 EXE 均未數位簽署。解壓縮後先讀「開始使用.txt」。GitHub 的 **Code → Download ZIP** 提供專案原始檔。 | **1　Download**　Use the Windows package above for Flow, Check and the bundled runtime. Both executables are unsigned. Extract the ZIP and read `開始使用.txt` (Chinese). GitHub’s **Code → Download ZIP** provides the project source. |
| **2　升級前備份**　等設備停穩，關閉控制程式，備份整個 `%LOCALAPPDATA%\MicrowellFlow`。保留舊版和待復原紀錄。一次只開一套控制程式。 | **2　Back up before upgrading**　Wait for both devices to stop, close the controller and copy the entire `%LOCALAPPDATA%\MicrowellFlow` folder. Keep the previous version and pending recovery records. Run only one controller at a time. |
| **3　核對現場**　開啟 `Microwell_Flow_v1.0.0.exe`，對照設備、實際管路與孔位。首次驗收時先隔離晶片和試劑，以清水測試。 | **3　Check the setup**　Open `Microwell_Flow_v1.0.0.exe`. Match both devices and each port to the physical tubing. For the first test, isolate the chip and reagents and use water. |
| **4　核對後啟動**　在「實機執行前核對」確認現場條件和本次復原權限。按 **一鍵核對**，看到「已核對，尚未啟動」後，再按 **啟動實機**。 | **4　Review and start**　In **Hardware run review**, check the setup and recovery permissions. Select **Confirm review**. When the status reads **Reviewed · Idle**, select **Start hardware** to begin. |

## 設備與支架 · Hardware and stand

| 設備 · Component | 本專案配置 · Reference setup |
| --- | --- |
| 柱塞幫浦 · Plunger pump | `HC-ZS-2-250-A-P2-1-4-R` · 250 µL |
| 八通閥 · Eight-port valve | `HC-JYF-X1-1.6-8-4-R` |
| 通訊 · Communication | 各用一個獨立轉接器 · One USB–RS485 adapter per device<br>Modbus RTU · 9600 Bd · 8N1 · 站號 / ID 128 |
| 預設孔位 · Default ports | P1 晶片 / chip · P2–P6 試劑 / reagents 1–5 · P7 清洗液 / wash · P8 廢液 / waste |
| 實機流速 · Hardware flow rates | **60 或 120 µL/min**。每 5 µL/min 一級僅供換算預覽。<br>**60 or 120 µL/min**. The 5 µL/min increments are for preview only. |

[![v12 共用支架與設備外形示意 · Shared stand with illustrative device envelopes](hardware/stand-v12/stand-v12.png)](hardware/stand-v12/)

圖中以色塊表示設備外形。支架 STEP 包含組立檔與六個零件，未含幫浦、閥體或五金。詳見 [電源與孔位表](hardware/) 和 [v12 圖檔、尺寸與螺絲清單](hardware/stand-v12/)。

The colored blocks illustrate the devices. The STEP package contains the stand assembly and six parts. The pump, valve and fasteners are excluded. See [power and port assignments](hardware/) and [v12 CAD, dimensions and fasteners](hardware/stand-v12/).

## 一鍵核對與復原 · Review and recovery

**一鍵核對** 會確認畫面所列的現場條件，並授權本次排程可用的復原功能。若只想開啟部分功能，先按 **自訂復原**。選項會全部清空，可逐項勾選或全部留空。變更設定須重新核對。取消、重新開啟或匯入草稿都不沿用授權。

**Confirm review** acknowledges the conditions shown and authorizes the eligible recovery options for this run only. Choose **Customize recovery** first to clear all options, then select any you want or leave them all off. Review again after changes. Permissions expire on cancellation or reopening and do not transfer with imported drafts.

| 繁體中文 | English |
| --- | --- |
| **通訊恢復後續跑**　排液末端出現符合條件的通訊異常時，在原孔位唯讀重查。連續六輪確認回零、停穩、閥位正確且無警報後才續跑。 | **Auto-resume after link recovery**　For eligible communication faults near the end of a dispense stroke, Flow rechecks the original port without issuing a motion command. Six consecutive checks must confirm zero, standstill, the expected valve port and no alarms. |
| **P8 排廢光電復位**　已在 P8 排廢，持續回報 `26844/0`，且停穩、無警報並通過其餘檢查時，每個行程最多執行一次光電復位。 | **P8 waste return**　If `26844/0` persists while dispensing to P8, Flow may home the pump to its optical sensor once per stroke after confirming standstill, no alarms and all other required conditions. |
| **P1 轉 P8 復原**　P1 排液末端持續異常，收到 STOP 回覆且符合切閥條件時，才轉往 P8。若已回零，略過光電復位。若仍符合復位條件，最多復位一次。 | **P1 to P8 recovery**　A persistent end-of-stroke fault at P1 requires a STOP acknowledgment and all diversion checks before switching to P8. If the pump has returned to zero, Flow skips homing. Otherwise, it may home once if eligible. |

> **使用 P8 自動復原時請全程在場。** P8 須與晶片、試劑隔離，無壓且暢通，接到容量足夠的開放廢液桶。光電復位可能排液。指令送出後，F12 只能取消後續排程。轉至 P8 後，閥門會留在 P8 直到下一次排程切閥。若 P1 必須持續連通，請關閉「P1 轉 P8 復原」。
>
> **Stay present during automatic P8 recovery.** Isolate P8 from the chip and reagents. It must drain freely without pressure to a vented waste container with enough capacity. Homing can expel liquid. Once commanded, F12 can cancel only subsequent steps. The valve stays at P8 until the next scheduled switch. Disable P1 to P8 recovery if P1 must remain connected.

`26844` 是越界的位置讀值。程式無法核實接管、溫度、壓力或實際液量。回零不代表晶片已收到指定液量。復原後可能保留待核實紀錄，程式不會自動補打。

`26844` is an out-of-range position reading. Flow cannot verify physical tubing, temperature, pressure or delivered volume. Reaching zero does not establish how much reached the chip. Flow may flag the volume for review and does not dispense a top-up.

## 驗證與原始碼 · Validation and source

V1.0.0 以 V0.8.5 為基準。Linux 雲端測試涵蓋模擬通訊、Tcl 介面邏輯、封裝內容和版本相容性。尚未在 Windows、Parallels 或實體設備上驗收。

V1.0.0 builds on V0.8.5. Linux tests covered simulated communication, Tcl interface logic, package contents and version compatibility. Acceptance testing on Windows, Parallels and physical devices is pending.

| 測試對象 · Test target | 通過 · Passed | 略過 · Skipped |
| --- | ---: | --- |
| Flow 原始碼 · Flow source | 1,576 | 83 原生介面測試 · native GUI tests |
| Flow 從 EXE 解出的程式 · Flow code extracted from the EXE | 1,576 | 83 原生介面測試 · native GUI tests |
| Check 診斷工具 · Check diagnostics | 129 | — |

- [Flow 操作與復原條件 · Flow usage and recovery (中文)](source/v100/README.md) · [原始碼與測試 · Source and tests](source/v100/)
- [Check 診斷說明 · Check guide (中文)](source/check100/README.md) · [原始碼與測試 · Source and tests](source/check100/)
- [第三方授權聲明 · Third-party notices](THIRD_PARTY_NOTICES.txt)

公開回報問題時，請移除姓名、實驗識別碼、USB 序號與檔案路徑。請勿附上完整工作區或原始實驗紀錄。

Before posting an issue, remove names, experiment IDs, USB serial numbers and file paths. Keep full workspaces and raw experiment logs private.
