# 柱塞幫浦與八通閥共用支架 · Shared stand v12

[返回首頁 · Project home](../../)　·　[設備型號與接線 · Hardware](../)　·　**[下載全部 STEP · Download all STEP files](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/Shared_Stand_v12_STEP.zip)**　·　[SHA-256](SHA256SUMS.txt)

![v12 組裝示意與名義尺寸 · Assembly concept and nominal dimensions](stand-v12.png)

若要看整體配置，請開啟組立檔。若要修改單一零件，請下載下表對應的 STEP。圖中的幫浦與閥為外形示意，CAD 僅含六個支架零件。單位為 mm。

Open the assembly for the full layout or download a part below to edit it separately. The pump and valve in the illustration are simplified envelopes. The CAD files contain only the six stand parts. All dimensions are in millimetres.

## STEP 下載 · STEP downloads

| 圖號 · ID | 零件 · Part | 下載 · Download |
| --- | --- | --- |
| v12 | 組立檔，含六個實體 · Assembly, six solids | [Assembly.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/Shared_Stand_v12_Assembly.step) |
| S01 | 左側框與底腳 · Left side frame with foot | [S01.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/S01_Left_Sideframe_v12.step) |
| S02 | 右側框與底腳 · Right side frame with foot | [S02.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/S02_Right_Sideframe_v12.step) |
| S03 | 後框 · Rear frame | [S03.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/S03_Rear_Frame_v12.step) |
| S04 | 幫浦座 · Pump carrier | [S04.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/S04_Pump_Carrier_v12.step) |
| S05 | 八通閥座 · Valve carrier | [S05.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/S05_Valve_Carrier_v12.step) |
| P01 | 幫浦馬達接觸墊 · Pump motor contact pad | [P01.step](https://github.com/JimHaoCh/microwells/raw/refs/heads/main/hardware/stand-v12/step/P01_Pump_Contact_Pad_v12.step) |

[瀏覽原檔 · Browse original STEP files](step/)

## 尺寸與安裝空間 · Dimensions and clearance

| 項目 · Feature | 尺寸 · Dimension |
| --- | ---: |
| 底腳寬 × 深 · Footprint, width × depth | 160 × 150 mm |
| 含側邊螺絲頭的名義寬度 · Nominal width including side screw heads | 166 mm |
| 支架組立檔外形，寬 × 深 × 高 · Stand CAD bounding box, W × D × H | 160 × 150 × 188.5 mm |
| 閥底離桌面 · Valve bottom above bench | 30 mm |
| 幫浦底離桌面 · Pump bottom above bench | 77.2 mm |
| 兩機外殼淨距 · Clear gap between housings | 20 mm |
| 裝機後兩台設備頂面離桌面 · Nominal top of both devices above bench | 218.2 mm |

裝機尺寸按設備外形估算。插頭、接頭、線材、管路彎曲空間及感測器突出部位尚未完整建模。列印前請量測實機，特別是閥底的 30 mm 空間。S01、S02 和 S03 請使用同一版次。

Installed dimensions use nominal device envelopes. Plugs, fittings, cable and tubing bends, and sensor projections are only partially represented or omitted. Measure the actual equipment before printing, especially the 30 mm space beneath the valve. Use the same revision for S01, S02 and S03.

## 五金清單 · Fasteners

| 規格 · Size | 數量 · Qty | 用途與試配 · Use and fit |
| --- | ---: | --- |
| M3 × 25 mm | 6 | 左右側框接後框 · Side frames to rear frame |
| M3 × 35 mm | 8 | 兩個設備座接後框，每座四支 · Four per carrier to the rear frame |
| M3 × 20 mm | 4 | 閥座接閥體，名義鎖入 6 mm，先確認盲孔深度 · Valve to carrier, 6 mm nominal engagement. Check blind-hole depth first. |
| M3 × 14 **或 / or** 16 mm | 2 | 幫浦固定耳，依實際耳厚擇一，避免碰到感測器或機殼 · Choose one length for the pump mounting ears. Check ear thickness and clear the sensor and housing. |
| M3 六角螺帽 · Hex nuts | 16 | 一般型，對邊 5.5 mm、厚 2.4 mm · Standard nuts, 5.5 mm across flats and 2.4 mm thick |

螺絲採非沉頭、平底承面，設計預留頭徑上限 6 mm、頭高上限 3 mm。以上長度以未加墊片計算。請先試配螺帽槽與實際五金。

The design assumes non-countersunk screws with flat bearing surfaces, heads up to 6 mm in diameter and 3 mm high, and no washers. Test the nut pockets against your hardware.

## 列印與驗證 · Printing and validation

| 繁體中文 | English |
| --- | --- |
| 設計參考為 ELEGOO Centauri Carbon 2、PLA、0.4 mm 噴嘴。原設定為 6 道外牆、頂底各 1.2 mm。 | The reference setup uses an ELEGOO Centauri Carbon 2, PLA, a 0.4 mm nozzle, six walls and 1.2 mm top and bottom shells. |
| S01–S03 一般區為 35% Gyroid，指定受力區為 100%。S04、S05、P01 全件為 100%。STEP 只含幾何，未附切片參數、局部填充修改器或機台指令。 | S01–S03 use 35% gyroid infill with 100% infill in selected load-bearing regions. S04, S05 and P01 use 100% throughout. STEP carries geometry only. Slicer profiles, local infill modifiers and printer commands are excluded. |
| 已重新匯入全部 STEP。六個零件各含一個有效實體，與組立檔中的六個實體逐件比對體積相符。 | All STEP files were reimported. Each part contains one valid solid. The six individual volumes match the six solids in the assembly. |
| 設計假設每台設備約 300 g。尚未完成試印、實機裝配、承重、溫升或長期蠕變驗證，無額定承重。 | The design assumes about 300 g per device. Physical printing, fit, loading, heat and long-term creep tests are pending. No load rating has been established. |
