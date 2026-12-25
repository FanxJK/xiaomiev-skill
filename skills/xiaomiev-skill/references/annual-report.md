# 小米汽车年度用车报告 SOP · v1.0

> 适用于已接入本 skill 的环境。产出物：`data.json`（结构化数据）+ `index.html`（固化可视化）+ 可选 PDF。
> 换年份只换数据、不改版式；所有示例数值均为占位，请勿把真实车辆信息写进公开 issue/PR。

相关文件（均相对本 skill 目录）

| 文件 | 用途 |
| --- | --- |
| `references/annual-report-prompts.json` | 6 条固定提示词 + 降级规则（机读） |
| `assets/annual-report-template.html` | 报告模板（示例数据内嵌，数据驱动） |
| `scripts/validate_annual_report.py` | `data.json` 一致性校验 |
| `scripts/export_annual_report_pdf.mjs` | 无头 Chrome 导出 A4 PDF |

---

## 0. 前置条件

- 车辆已绑定（`python3 scripts/xiaomiev.py bind` 成功，`.env` 可用）。
- **车机或小米汽车 App 里的「行程回顾」开关已打开**；否则总里程 / 行程明细都查不到。
- 车辆助手统计口径截至「昨天」；年度 = `01-01` 至 `12-31`。12 月为部分月时要标注（`partial: true`）。
- 建议次年 1 月或 12 月下旬做上一年总结。

---

## 1. 数据采集（对车辆助手提问）

在本 skill 目录运行：

```sh
python3 scripts/xiaomiev.py chat "<问题>" --json
```

固定 6 条提示词见 `references/annual-report-prompts.json`（P1–P6），对应的字段：

| 编号 | 问题（`{year}` 替换为年份） | 落库字段 |
| --- | --- | --- |
| P1 | 请给我 {year} 年度用车统计总览：总里程、智驾里程、智驾时长、出行天数、自动泊车次数、代客泊车次数等所有能查到的年度数据 | `annual.*` / `tripMix` / `highlights` |
| P2 | 请给我 {year} 年 1 月到 12 月每个月的行驶里程和辅助驾驶里程明细 | `monthly[]`（12 条） |
| P3 | {year} 年我充电多少次？充了多少度电？ | `charging.*` |
| P4 | {year} 年里 NOA 和 ACC/LCC 分别用了多少公里？另外这一年我最常去的地方或最长的一次行程目的地是哪里？ | `places[]` / `highlights.longestTrip` |
| P5 | {year} 年我的充电统计和能耗数据能查到吗？比如充电次数、充入电量、平均电耗、充电花费 | `charging.*` 兜底 / `consumptionKwhPer100km` |
| P6 | 请给我 {year} 年度用车统计总览：总里程、智驾里程、智驾时长、出行天数… | P1 失败重试 |

**降级与口径规则**

- `upstream_incomplete`：等 2 秒重试；同一问题最多 3 次，再失败就精简问题重问。
- 车辆助手返回自然语言：只取数字与日期，不做二次推算；拿不到的字段留 `null` 并写入 `caveats`，**不要编**。
- 某月「智驾里程 > 总里程」是口径差异（智驾按日汇总、总里程按行程明细汇总）：该月 `adasSharePct` 置 `null`，页面显示 `—` 并加脚注。
- 充电记录可能只覆盖部分月份：在 `charging.coverage` 写明，页面 lede 与 caveats 都标。
- NOA / ACC-LCC / 自动泊车 / 代客泊车 是「绑定以来累计」，只能进 `lifetime`，**绝不能**和年度数据混算。
- 地点、车牌、VIN 等属于个人信息：公开场合一律用占位/打码。

---

## 2. 入库：`data.json` 结构

```jsonc
{
  "meta": { "coverageDays", "generatedAt", "vehicle": { "nickname","model","plate","otaVersion","odometerKm" } },
  "annual": { "totalKm","trips","totalHours","activeDays","avgKmPerActiveDay","avgTripsPerActiveDay",
              "avgKmPerTrip","weightedAvgSpeedKmh","maxSpeedKmh","energyKwh","consumptionKwhPer100km",
              "adasKm","adasSharePct","adasHours","parkingTotal" },
  "monthly": [ { "label","totalKm","adasKm","adasSharePct"|null,"partial"? } ],
  "tripMix": [ { "key":"mid|commute|micro|long","label","trips","tripSharePct","km","kmSharePct","avgSpeedKmh"? } ],
  "highlights": { "longestTrip": {…}, "busiestDayKm": {…}, "busiestDayTrips": {…}, "fastestDay": {…} },
  "places": [ { "name","visits" } ],
  "charging": { "kwh","costCny","acKwh","dcKwh","coverage" },
  "lifetime": { "totalKm","adasKm","adasHours","noaKm","accLccKm","autoParkCount","valetParkCount","percentile" },
  "caveats": [ "…" ]
}
```

单位：公里 `km`、小时 `h`、电量 `kWh`、费用 `元`、占比 `%`（0–100，一位小数）。`caveats` 非空时页面必须渲染。

---

## 3. 校验清单（出图前必做）

```
python3 scripts/validate_annual_report.py data.json
```

| 校验 | 容差 |
| --- | --- |
| Σ monthly.totalKm ≈ annual.totalKm | ±0.5% |
| Σ monthly.adasKm ≈ annual.adasKm | ±1 |
| Σ tripMix.km ≈ annual.totalKm | ±0.5% |
| Σ tripMix.trips = annual.trips | 精确 |
| `adasSharePct` ≈ `adasKm / totalKm * 100` | ±0.2pp |
| `adasKm > totalKm` 的月份 `adasSharePct` 必须为 `null` | 强制 |
| 生涯字段（noaKm 等）不出现于 `annual` | 强制 |
| `caveats` 非空 | 强制 |

---

## 4. 可视化规范（固化）

以 `assets/annual-report-template.html` 为准。**数据驱动**：数字与图表全部来自文件内嵌的 `DATA` 对象（`data-bind` + `fmt` 函数），换年份只替换 `DATA` 与 `caveats`。

**Token（写死在 `:root`）**

- 纸色 `#F4F1EA`、卡片白 `#FFFFFF`、墨色 `#16181D`、次要文字 `#6E6B63`、分割线 `rgba(22,24,29,.10)`
- 主强调橙 `#FF6A00`、浅橙底 `#FFE8D6`
- 行程结构四色：中途 `#16181D` / 短途通勤 `#8A8D94` / 极短途 `#CFCBC1` / 长途 `#FF6A00`
- 字体 `-apple-system, "PingFang SC", "Helvetica Neue"`；数字一律 `font-variant-numeric: tabular-nums`；圆角：section 26px、hero 34px、小卡 18px
- 数字格式：里程/时长/电量 1 位小数 + 千分位；趟次/次数取整；百分比 1 位小数；单位用 `<small>` / 弱色

**版式固定 7 块（顺序不可变）**

1. **Hero**（深色 `#111318` + 橙色径向光晕）：车型·车牌 / 日期 / 超大年度总里程 / 副句 / 4 项 KPI（智驾里程+占比、出行天数+日均、在路上+趟次、总耗电+电耗）
2. **01 月度节奏** — 分组柱状图（总里程=墨色，智驾=橙），X 轴月份，柱下小字为当月智驾占比；口径差异月显示 `—` + 脚注
3. **02 行程结构** — 双 segmented bar（按里程 / 按趟次）+ 6 列表格（类型/趟次/趟次占比/里程/里程占比/趟均）
4. **03 年度之最** — 4 张 stat 卡（最远单趟 / 单日最高里程 / 单日最多趟次 / 最高车速），最远单趟卡用浅橙渐变
5. **04 常去的地方** — Top5 横条（第 1 名橙条），次数右对齐
6. **05 充电与能耗** — 环形图（黑=交流、橙=直流，中心写总度数）+ 5 个 fact（费用 / 交流 / 直流 / 年耗电 / 电耗）
7. **06 生涯累计** — 6 项 grid（累计智驾+时长+percentile、NOA、ACC/LCC、自动泊车、代客泊车、累计总里程）

**硬规则**

- 缺失即留白：拿不到的字段不估算，删掉该 KPI 或写 `—` 并在 caveats 说明。
- 图表用原生 SVG/HTML 生成，无外部 CDN、无网络依赖、可离线打开。
- 打印友好：`@media print` 下 A4 `@page`、卡片不跨页、保留背景色。
- 验证：本地打开后确认各区块渲染正常（文本/结构核对）；截图校验非必需。

---

## 5. 生成步骤（新一年怎么做）

1. 确认「行程回顾」开着 → 跑 6 条提示词（§1）
2. 按 §2 整理 `data.json` → 过 §3 校验
3. 复制 `assets/annual-report-template.html`，替换内嵌 `DATA`（与 `data.json` 一致）
4. 本地打开检查 → 交付

---

## 6. 导出 PDF

```sh
node scripts/export_annual_report_pdf.mjs <报告.html> [输出.pdf]
```

- 依赖 Node 22+（全局 `WebSocket`）与本机 Chrome（`CHROME_BIN` 可覆盖路径）。
- 用 CDP `Page.printToPDF`：`printBackground: true`、`preferCSSPageSize: true`（模板里 `@page` 定为 A4），保留深色 Hero 与图表配色。
- 导出后确认页数与关键文本（如总里程数字、各章节标题）存在即可。

---

## 7. 脱敏清单（公开前逐项检查）

- [ ] 不含 `.env`、`passToken`、`userId`、`deviceId`、`serviceToken`
- [ ] 模板/示例里车牌、VIN、地点名、真实里程用占位（示例车牌、示例地点 A…）
- [ ] 没有把个人年度数据写进 README / issue / PR 正文
- [ ] `data.json` 与 `index.html` 内嵌数据一致

---

## 8. 版本记录

- v1.0 · 首次提交：年度报告 SOP（采集 → 入库 → 校验 → 可视化 → PDF → 脱敏）。
