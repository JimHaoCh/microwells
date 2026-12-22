# 硬體與接線 · Hardware and connections

[返回首頁 · Project home](../)　·　[支架 v12 與 STEP · Stand v12 and STEP](stand-v12/)

本頁列出 Microwell Flow V1.0.0 的參考配置。兩台設備使用相同站號，各自接一個 USB–RS485 轉接器，分別連到 Windows 的兩個 COM 埠。

This is the reference configuration for Microwell Flow V1.0.0. Both devices use the same Modbus address. Each has its own USB–RS485 adapter and a separate Windows COM port.

## 設備清單 · Equipment

| 數量 · Qty | 設備 · Item | 規格 · Specification |
| ---: | --- | --- |
| 1 | 柱塞幫浦 · Plunger pump | `HC-ZS-2-250-A-P2-1-4-R` · 250 µL |
| 1 | X1 八通閥 · X1 eight-port selector valve | `HC-JYF-X1-1.6-8-4-R` |
| 2 | USB–RS485 轉接器 · USB–RS485 adapters | 幫浦、閥各一個 · One per device |
| 1 | Windows 電腦 · Windows PC | 兩個獨立序列埠 · Two independent serial ports |
| 1 | 選配共用支架 · Optional shared stand | [v12 · 6 件 PLA 零件與 M3 五金 · Six PLA parts and M3 hardware](stand-v12/) |

## 通訊 · Communication

| 裝置 · Device | Windows 範例 · Example | 通訊協定 · Protocol | 站號 · ID | 串列格式 · Serial format |
| --- | --- | --- | --- | --- |
| 幫浦 · Pump | `COM4` | Modbus RTU | 128 (0x80) | 9600 Bd · 8N1 |
| 八通閥 · Valve | `COM5` | Modbus RTU | 128 (0x80) | 9600 Bd · 8N1 |

- **埠號依電腦而定。** 在 Windows 裝置管理員確認兩個轉接器，再於 Flow 分別配對。此配置使用兩條獨立 RS485 線路。8N1 代表 8 個資料位元、無同位檢查、1 個停止位元。
- **COM numbers vary by computer.** Identify each adapter in Windows Device Manager and pair it with the corresponding device in Flow. Keep the two RS485 links separate. 8N1 means eight data bits, no parity and one stop bit.

## 預設流路 · Default port map

| 孔位 · Port | 繁體中文 | English |
| --- | --- | --- |
| P1 | 微孔晶片入口 | Microwell chip inlet |
| P2 / P3 / P4 / P5 / P6 | 依序為試劑 1 / 2 / 3 / 4 / 5 | Reagents 1 / 2 / 3 / 4 / 5, respectively |
| P7 | 清洗液 | Wash buffer |
| P8 | 廢液出口 | Waste outlet |

更改孔位名稱後仍須核對實體管路。使用自動廢液復原時，P8 必須獨立通往無壓、暢通且容量足夠的開放廢液桶，並與晶片及試劑隔離。請全程在場。

Check the tubing after renaming ports. For automatic waste recovery, isolate P8 from the chip and reagents. It must drain freely without pressure to a vented container with sufficient capacity. Stay present throughout the run.

## 供電與接頭 · Power and fittings

下表引用原廠手冊的單機條件。接線前先斷電，逐台核對銘牌、接頭與隨機手冊。若共用電源，須另核算同時運轉時的峰值電流與電源輸出電容。

These are manufacturer specifications for individual devices. Disconnect power before wiring and check each unit’s label, connectors and supplied manual. A shared supply requires a separate assessment of combined peak current and output capacitance.

| 項目 · Item | 繁體中文 | English |
| --- | --- | --- |
| 幫浦 · Pump [1] | 微型柱塞泵工作要求列出外接 DC 24 V、1.68 A。 | The micro plunger pump section lists an external 24 V DC, 1.68 A supply. |
| X1 閥 · Valve [2] | DC 24 V。電源輸出電容至少 100 µF 時，輸出電流須至少 1.5 A。電容至少 1,000 µF 時，手冊另列至少 0.9 A 的配置。 | 24 V DC. With at least 100 µF of supply output capacitance, provide at least 1.5 A. The manual also lists a 0.9 A minimum option with at least 1,000 µF. |
| 液路螺紋 · Fluid ports [1, 2] | X1 閥為 1/4-28 UNF。幫浦系列有 1/4-28 UNF 與 M6 選項，請核實泵頭規格後再選接頭。 | The X1 valve uses 1/4-28 UNF. The pump family offers 1/4-28 UNF and M6 options. Check the fitted pump head before selecting fittings. |

## 軟體設定範圍 · Software limits

| 繁體中文 | English |
| --- | --- |
| 實機連續流速為 **60 或 120 µL/min**，分別對應 1 或 2 µL/s。每 5 µL/min 的中間值僅供換算預覽。 | Hardware runs use **60 or 120 µL/min**, equivalent to 1 or 2 µL/s. Intermediate 5 µL/min steps are for calculation and preview only. |
| 自動抽液的預設終點容差為 **±2 µL**，仍須符合停穩及目標解除等條件。此設定無法保證實際送液精度。 | Automatic aspiration uses a default endpoint tolerance of **±2 µL**. The pump must still be stationary with the previous target cleared. The tolerance does not establish delivery accuracy. |

## 查核依據 · References

兩份原廠手冊的封面日期均為 2025 年 8 月。下列為 PDF 檔案頁序，從封面起算。原廠手冊請向設備供應商索取。

Both manufacturer manuals are dated August 2025 on the cover. PDF page numbers below count the cover as page 1. Obtain the manuals for your unit from the supplier.

1. 南京恒创精密技术有限公司，《柱塞泵使用说明书 · Modbus RTU》 · *Plunger pump manual*. PDF pp. 5, 9–10, 16, 24 (§ D.4.2).
2. 南京恒创精密技术有限公司，《X1 版多通道换向进样阀使用说明书 · Modbus RTU（联网版本）》 · *X1 multi-port selector valve manual*. PDF pp. 5, 7–8 (§ 2.1), 12.
3. V1.0.0　[設備型號 · Device models](../source/v100/payload/app/hardware.py) · [通訊 · Modbus RTU](../source/v100/payload/app/modbus.py) · [孔位 · Port map](../source/v100/payload/app/desktop/model.py) · [容差 · Tolerance](../source/v100/payload/app/endpoint066.py) · [操作與復原 · Operation and recovery](../source/v100/README.md)
