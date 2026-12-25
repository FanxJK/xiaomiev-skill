<div align="center">

<img src="assets/xiaomi-ev.svg" width="120" height="120" alt="xiaomiev-logo">

# xiaomiev-skill

**通过小米汽车 App 的车辆助手查询车辆资料、对话，并在需要确认时操作车辆和管理任务。**

</div>

---

## 支持的能力

- 车辆资料：查询车辆昵称、型号、车牌、VIN、OTA 版本、车机完整版本、车主昵称和累计里程。
- 车辆操作：打开充电口、后备箱等；收到确认卡后按编号确认或取消。
- 超级任务：查看列表、详情和草稿；新增、原地修改和删除按小米实际返回的草稿或文字结果处理。
- 计划任务：查询、新增、删除；修改时先建草稿，确认后删除旧任务并新建。
- 路线与地点：驾车路线、预计用时和高德链接；地点信息和地图标记链接。
- 停车照片：读取和解密已有照片，返回本地路径、视角标签和 MIME 类型。
- 多车支持：本人车辆和已授权车辆均可绑定，查询和对话可用 `--car` 临时选车。
- 年度报告：按 SOP 采集并生成年度用车报告（数据校验 + HTML 可视化，可导出 PDF），见 [references/annual-report.md](skills/xiaomiev-skill/references/annual-report.md)。

---

## 为什么使用车辆助手

车辆休眠时，主动刷新车端状态可能唤醒车辆。频繁唤醒会增加停车耗电，影响续航。因此，日常问题由小米的云端车辆助手处理。Skill 会从账号的车辆列表核对当前可用车辆。

---

## 安装

```sh
npx skills add FanxJK/xiaomiev-skill --skill xiaomiev-skill
```

也可以手动安装：将仓库里的 `skills/xiaomiev-skill` 复制到客户端的技能目录。

---

## 车辆绑定和使用

### 绑定车辆

1. **获取凭据**。从本人已登录的小米汽车 App 抓包，找到 `https://account.xiaomi.com/pass/serviceLogin` 中带 `sid=iccc_app_api` 的请求。从同一条请求的 `Cookie` 取 `passToken`、`userId` 和 `deviceId`。
2. **填写 `.env`**。将仓库的 [`.env.example`](.env.example) 复制到 `SKILL.md` 所在目录，命名为 `.env`，填入三项凭据。
3. **绑定车辆**。在 `SKILL.md` 所在目录运行 `python3 scripts/xiaomiev.py bind`。本人车辆和小米汽车 App 已授权给当前账号的车辆均可绑定。单车自动绑定，多车可在交互终端按序号选择，或用 `bind --car "车辆名"`、`bind --car "车牌号"` 或 `bind --car "VIN"` 指定。绑定成功后，默认车辆写回 `.env`。

### 命令示例

在 `SKILL.md` 所在目录运行。

```sh
# 查看账号下的本人车辆和授权车辆
python3 scripts/xiaomiev.py vehicles --json

# 查看默认车辆的详细资料
python3 scripts/xiaomiev.py profile --details --json

# 与车辆助手对话，并临时指定车辆
python3 scripts/xiaomiev.py chat "查看我的超级任务" --car "车辆名" --json
```

查询和对话默认使用绑定车辆。账号有多辆车时，可加 `--car` 临时选车。部分超级任务修改或计划任务删除在你明确授权后可能由小米直接返回文字结果，按实际返回展示。收到车辆操作确认卡或任务草稿时，先核对目标车辆和相应内容；涉及时间的任务再核对时间，然后用返回的编号确认：

```sh
python3 scripts/xiaomiev.py vehicle-control confirm "<ref>" --json
python3 scripts/xiaomiev.py task confirm "<ref>" --json
```

解密停车照片需要 `pycryptodome`：

```sh
python3 -m pip install pycryptodome
```

### 年度用车报告

按 [references/annual-report.md](skills/xiaomiev-skill/references/annual-report.md) 的 SOP 可以做一份年度用车报告：固定提示词在 [references/annual-report-prompts.json](skills/xiaomiev-skill/references/annual-report-prompts.json)，可视化模板是 [assets/annual-report-template.html](skills/xiaomiev-skill/assets/annual-report-template.html)（示例数据内嵌，换年份只替换 `DATA`），校验用 `python3 scripts/validate_annual_report.py data.json`，导出 PDF 用 `node scripts/export_annual_report_pdf.mjs report.html`。

> 需先在车机或小米汽车 App 打开「行程回顾」，否则查不到总里程；公开分享前按 SOP 的脱敏清单检查。

---

## 确认与限制

- 车辆操作确认卡和任务草稿只在用户明确确认后提交；确认前只展示目标车辆和相应内容，涉及时间的任务再核对时间。
- 部分超级任务修改和计划任务删除在明确授权后可能由小米直接返回文字结果，按实际返回展示，不保证一定生成可确认草稿。
- 停车照片解密依赖 `pycryptodome`；照片、VIN、里程等示例值仅作格式示意。
- 需要 Python 3.11 或更高版本，并能访问小米汽车服务。

---

## 更新日志

### 2026-12-14

- 精简地图和任务卡片的解析逻辑，去掉重复校验。

### 2026-12-13

- 移除独立的 `renew` 命令，由脚本自动静默更新过期令牌。

### 2026-12-08

- 支持小米车辆助手返回的车辆操作确认卡。

### 2026-12-07

- 支持绑定和使用本人车辆及授权车辆。查询和对话可临时选车，任务草稿在生成时的车辆会话中确认。
- 车辆列表和基础资料新增 VIN。

### 2026-12-04

- 更换绑定方式，修复 token 过期问题。
- `chat` 支持将用户原话作为单个位置参数传入，也支持从标准输入读取。

### 2026-12-03

- 首次提交

---

## 仓库结构

```text
xiaomiev-skill/
├── assets/
│   ├── annual-report-template.html
│   └── xiaomi-ev.svg
├── skills/
│   └── xiaomiev-skill/
│       ├── SKILL.md
│       ├── references/
│       │   ├── annual-report.md
│       │   └── annual-report-prompts.json
│       └── scripts/
│           ├── assistant_cards.py
│           ├── export_annual_report_pdf.mjs
│           ├── parking_photos.py
│           ├── service_renewal.py
│           ├── task_drafts.py
│           ├── validate_annual_report.py
│           └── xiaomiev.py
├── .env.example
├── .gitignore
├── LICENSE
└── README.md
```

---

<div align="center">

[MIT License](LICENSE)

</div>
