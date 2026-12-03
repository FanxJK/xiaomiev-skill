---
name: xiaomiev-skill
description: 与小米汽车 App 的车辆助手对话，查询已绑定车辆的资料和累计里程。
compatibility: Python 3.11+，CLI 需要能访问小米汽车服务。
license: MIT
---

# 小米汽车车辆助手

使用 `python3` 运行本 Skill 内的 `scripts/xiaomiev.py`，将脚本路径解析为绝对路径。

- 查询车辆基础信息或未指定范围的车辆资料时，运行 `python3 <脚本路径> profile --json`。回复只按顺序逐项展示车辆昵称 `name`、型号 `model`、车牌 `carPlate`、OTA 版本 `otaVersion`、车机完整版本 `version`、车主昵称 `ownerNickname`、累计里程 `mileageKm`。两个版本分别原样展示。缺失项显示「暂无」，累计里程按公里显示，`0` 显示为 `0 公里`。
- 用户明确查询详细资料时，运行 `python3 <脚本路径> profile --details --json`，从 `vehicleDetails` 中按用户所问原样展示，保留上游的字段值、单位及空值。只查累计里程时运行 `python3 <脚本路径> mileage --json`，将 `mileageKm` 按公里显示。
- 除下述计划任务修改流程外，其他小米汽车请求使用 `python3 <脚本路径> chat --json`，把用户本轮原话作为 UTF-8 数据送入标准输入。保留原话的字词和换行。展示 `text`，保留路线、地点的地图链接和任务卡片详情。若回复有缺项，说明具体缺少的内容或未确认的操作结果。
- `taskDrafts` 包含本次可在聊天中确认的草稿。展示草稿名称、触发条件、时间和动作等实际返回的内容，先等用户明确选定并确认。再用 `python3 <脚本路径> task confirm <ref> --json` 提交指定草稿，或用 `task cancel <ref> --json` 放弃指定草稿。放弃只清除本地草稿。收到 `task_unverified` 时，按任务类别和完整名称回查已保存的列表或详情，根据实际结果回复。
- 停车照片查询按用户意图识别，沿用车辆助手的 `chat --json` 流程。根据本轮响应展示 `text` 和可用照片。有 `orcaVisual` 时，在同一条回复用 `::orca-visual{file="<orcaVisual 的绝对路径>"}` 展示相册。其他支持 Hermes 媒体投递的聊天渠道，逐行输出 `MEDIA:<photos[].path>`，每行只放一张图的路径。若没有图片，按实际结果说明。下载和解密使用 Python 的 `pycryptodome`，其他查询无需该库。
- 超级任务修改、计划任务删除也可能由小米返回文字结果。展示实际返回内容，回执不明确时按任务名称查询。
- 小米车辆助手不支持直接修改计划任务。收到改期、改动作等修改请求时，由本 Skill 用 `chat --json` 分步完成。先按完整名称查询原任务，保留用户未要求修改的名称、时间、重复规则和动作。目标不唯一或重建所需的信息不全时，先补齐。用新配置请求小米生成待确认的新建草稿，核对草稿内容并向用户说明会删除旧任务后按该草稿新建，等用户一次确认整个修改。
- 确认后，单独按原任务完整名称请求删除，并回查旧任务已退出生效列表，再用 `task confirm <ref> --json` 提交新建草稿。若要重取失效草稿，仅提交与已确认配置一致的草稿。最后回查新任务，核对名称、时间、重复规则和动作，确认只有一条匹配的生效记录。任一步结果不明确时先回查，按实际状态告诉用户已完成哪一步。
- 收到 `not_bound` 或 `upstream_auth` 时，请用户在 `SKILL.md` 所在目录检查 `.env`。需要补填或更新凭据时，从本人小米汽车 App 发往 `mobile.iccc.xiaomiev.com` 的 `getUserCarListV3` 请求取得字段，每行填一个 `字段=值`。`serviceToken` 和 `cUserId` 来自 `Cookie`，`mobileid` 来自独立请求头，用于累计里程和车主昵称。运行 `python3 <脚本路径> bind` 会把车辆和助手会话写回该文件。收到 `session_missing` 时请用户用已有的 `.env` 重新运行 `bind`。
- 收到错误时如实传达。

当前可用的车辆能力以 `python3 <脚本路径> --help` 为准。
