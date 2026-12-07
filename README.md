# xiaomiev-skill

通过此 Skill 与小米汽车 App 的车辆助手对话，原样转发消息并展示回复。运行需要 Python 3.11 或更高版本。

## 为什么使用车辆助手

车辆休眠时，主动刷新车端状态可能唤醒车辆。频繁唤醒会增加停车耗电，影响续航。因此，日常问题由小米的云端车辆助手处理。Skill 会从账号的车辆列表核对当前可用车辆。

## 安装

```sh
npx skills add FanxJK/xiaomiev-skill --skill xiaomiev-skill
```

也可以手动安装：将仓库里的 `skills/xiaomiev-skill` 复制到客户端的技能目录。

## 绑定车辆

1. **取凭据**。从本人已登录的小米汽车 App 抓包，找到 `https://account.xiaomi.com/pass/serviceLogin` 中带 `sid=iccc_app_api` 的请求。从同一条请求的 `Cookie` 取 `passToken`、`userId` 和 `deviceId`。
2. **填写 `.env`**。将仓库的 [`.env.example`](.env.example) 复制到 `SKILL.md` 所在目录，命名为 `.env`，填入三项凭据。
3. **绑定车辆**。在 `SKILL.md` 所在目录运行 `python3 scripts/xiaomiev.py bind`。本人车辆和小米汽车 App 已授权给当前账号的车辆均可绑定。单车自动绑定，多车可在交互终端按序号选择，或用 `bind --car "车辆名"`、`bind --car "车牌号"` 或 `bind --car "VIN"` 指定。绑定成功后，默认车辆写回 `.env`。

绑定后，车辆服务令牌失效时会尝试自动续期，并保留原车辆和助手会话。

## 已适配场景

| 场景 | 示例问法 | 返回内容或操作 |
| --- | --- | --- |
| 车辆资料 | 「查一下我的车辆资料」 | 逐项展示车辆昵称、型号、车牌、车辆识别代号（VIN）、OTA 版本、车机完整版本、车主昵称和累计里程。 |
| 超级任务 | 「查看我的超级任务」「现在有什么热门的超级任务？」 | 展示列表、详情和草稿。新增、原地修改和删除可确认指定草稿。 |
| 计划任务 | 「查看我的计划任务」「把计划任务『早上开空调』改到 8 点」 | 支持查询、新增、删除。修改时预览新建草稿，经确认后删除旧任务并新建。 |
| 路线规划 | 「规划从北京南站到国家体育场的驾车路线」 | 展示可用的里程、预计用时和高德路线链接。 |
| 地点查询 | 「查一下北京朝阳区奥林匹克公园附近的充电站」 | 展示小米返回的地点信息，收到地图卡片时附高德地点标记链接。 |
| 停车照片 | 「发我最近一次的停车照片」 | 读取和解密已有停车照片，在 JSON 的 `photos` 中返回本地路径、视角标签和 MIME 类型。 |

## 对话和查询

在 `SKILL.md` 所在目录运行。

```sh
python3 scripts/xiaomiev.py vehicles --json
python3 scripts/xiaomiev.py profile --details
python3 scripts/xiaomiev.py chat "查看我的超级任务" --car "车辆名" --json
```

- `vehicles` 列出本人车辆和授权车辆。查询或对话默认用绑定车辆，也可用 `--car` 临时选车。绑定、查询和对话的 `--car` 均忽略大小写，优先完整匹配车名、车型、车牌或 VIN。无完整匹配时，片段必须唯一匹配一辆车。匹配到多辆时，用完整车辆名或 VIN。
- `profile` 查基础资料和累计里程，`--details` 查完整资料，`--json` 输出 JSON。
- 用 `task confirm <ref>` 确认草稿，或用 `task cancel <ref>` 放弃。重绑或续期后，重新获取并确认草稿。
- 解密停车照片需要 `pycryptodome`，照片路径见 JSON 的 `photos[].path`。

## 许可证

[MIT](LICENSE)
