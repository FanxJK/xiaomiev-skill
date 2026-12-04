# xiaomiev-skill

通过此 Skill 与小米汽车 App 的车辆助手对话，原样转发消息并展示回复。运行需要 Python 3.11 或更高版本。停车照片取图需要 `pycryptodome`。

## 为什么使用车辆助手

车辆休眠时，主动刷新车端状态可能唤醒车辆。频繁唤醒会增加停车耗电，影响续航。因此，日常问题由小米的云端车辆助手处理。只有绑定车辆和查询基础资料时，Skill 会直接调用小米服务接口。

## 安装

```sh
npx skills add FanxJK/xiaomiev-skill --skill xiaomiev-skill
```

安装后从仓库根目录取得 `.env.example`，在已安装的技能目录创建 `.env`，再按下文绑定车辆。也可以手动安装：将仓库里的 `skills/xiaomiev-skill` 复制到客户端的技能目录。

## 绑定车辆

1. 打开本人已登录的小米汽车 App，用抓包工具找到发往 `mobile.iccc.xiaomiev.com` 的 `getUserCarListV3` 请求。
2. 在 `SKILL.md` 所在目录，用项目根目录的 `.env.example` 创建 `.env`。填写下表的三个必填字段，每行在等号后粘贴对应的值。

   | `.env` 字段 | 从哪里取 |
   | --- | --- |
   | `serviceToken` | 请求头 `Cookie` 中的 `serviceToken` |
   | `cUserId` | 请求头 `Cookie` 中的 `cUserId` |
   | `mobileid` | 独立的 `mobileid` 请求头 |

3. 在仓库根目录运行 `python3 skills/xiaomiev-skill/scripts/xiaomiev.py bind`；已安装技能时，在技能目录运行 `python3 scripts/xiaomiev.py bind`。单车自动绑定，多车按序号选择。更新绑定时可以按 Enter 保留仍在车辆列表中的当前车辆。

`bind` 会把车辆 ID 和助手会话 ID 写回技能目录的 `.env`。查询和对话读取调用的脚本所属技能目录内的这份文件，与命令运行时所在目录无关。登录过期时，更新 `.env` 并重新运行 `bind`。`.env` 包含登录凭据，请保留在本地。

## 已适配场景

| 场景 | 示例问法 | 返回内容或操作 |
| --- | --- | --- |
| 车辆资料 | 「查一下我的车辆资料」 | 逐项展示车辆昵称、型号、车牌、OTA 版本、车机完整版本、车主昵称和累计里程。 |
| 超级任务 | 「查看我的超级任务」「现在有什么热门的超级任务？」 | 展示列表、详情和草稿。新增和删除可确认指定草稿，修改按小米返回的预览或文字结果展示。 |
| 计划任务 | 「查看我的计划任务」「把计划任务『早上开空调』改到 8 点」 | 支持查询、新增、删除。修改时预览新建草稿，经确认后删除旧任务并新建。 |
| 路线规划 | 「规划从北京南站到国家体育场的驾车路线」 | 展示可用的里程、预计用时和高德路线链接。 |
| 地点查询 | 「查一下北京朝阳区奥林匹克公园附近的充电站」 | 展示小米返回的地点信息，收到地图卡片时附高德地点标记链接。 |
| 停车照片 | 「发我最近一次的停车照片」 | 读取和解密已有停车照片，在 JSON 的 `photos` 中返回本地路径、视角标签和 MIME 类型。 |

## 对话和查询

```sh
printf '%s' '查看我的计划任务列表' | python3 skills/xiaomiev-skill/scripts/xiaomiev.py chat --json
python3 skills/xiaomiev-skill/scripts/xiaomiev.py profile
python3 skills/xiaomiev-skill/scripts/xiaomiev.py profile --details --json
```

将 `skills/xiaomiev-skill` 添加到支持 Agent Skills 的客户端，并在安装目录按上面的步骤配置 `.env`。命令行可以直接运行安装目录里的脚本，共用同一份绑定。使用 `--json` 时，结果输出到 stdout，错误输出到 stderr。

聊天和命令行默认用 `profile` 查询基础资料，分别返回 OTA 版本 `otaVersion` 和车机完整版本 `version`。详细资料通过 `profile --details --json` 查询。任务、路线、地点和照片等请求通过 `chat` 发送。`chat --json` 在 `text` 中返回助手正文和可展示的卡片内容。路线和地点卡片可附高德地图链接。`appOnlyContent` 为兼容保留的字段，表示本轮有卡片内容未能展示或操作未能确认。

`profile --details --json` 的 `vehicleDetails` 返回小米提供的完整车辆记录。`coldTirePressure` 为冷胎参考胎压。

返回 `taskDrafts` 时，可用 `task confirm <ref> --json` 确认指定草稿，或用 `task cancel <ref> --json` 放弃本次确认。草稿编号属于当前绑定，15 分钟内可用，每份草稿只提交一次。支持结构化确认的操作包括超级任务创建和删除，以及计划任务创建。若小米通过文字返回超级任务修改或计划任务删除结果，按任务列表回读核对状态。

停车照片查询使用同一条 `chat` 命令。取图需要在运行脚本的 Python 环境中安装 `pycryptodome`，其余命令无需该依赖。可用图片在 `photos` 中按上游顺序返回本地路径 `path`、视角标签 `label` 和 MIME 类型 `mimeType`。缓存存放在 `XDG_CACHE_HOME`（仅绝对路径有效）或 `~/.cache` 下的 `xiaomiev-skill/parking-photos`，仅本机用户可访问，下一次取图时清理超过 24 小时的缓存。普通文本输出只显示回复正文。

## 许可证

[MIT](LICENSE)
