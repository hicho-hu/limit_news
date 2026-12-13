# Limit News 财经新闻采集

定时从国内外媒体的公开 RSS 和新浪财经滚动数据中采集与股市有关的财经、国际、科技、人物及社会事件，保存原文、中文译文、原始链接和图片，供人工整理微信公众号文章。

## 当前功能

- 多源原创解读：同一事件选取 3–4 家海外媒体，保留证据快照、核对共同事实，生成新闻汇总及文末市场观察，穿插原报道配图，支持上传公众号草稿箱。
- 11 个频道，来自新浪财经、中国新闻网、BBC、CNBC、卫报；具体地址、开关和正文策略在 `config/sources.json`。
- 默认每 10 分钟运行一轮，保留来源过去 48 小时内的新闻，每源每轮最多检查最近 30 条。缺失来源发布时间时保存 NULL，以采集时间辅助筛选，不把它伪装为发布时间。
- 财经专栏全部纳入；国际、社会、文娱和科技专栏按市场关键词及关注实体过滤。名人名单、上市企业别名、行业和情绪词在 `config/watchlist.json`，可自行扩展。
- 规范化原始 URL，删除跟踪参数，通过数据库唯一约束去重；相同事件的不同媒体报道保留各自来源，导出时再按同标题/同内容去重。
- 支持 MyMemory 免费英译中、Google 免密翻译、OpenAI 兼容接口。保留原文，翻译失败进入重试队列；长文分块，缓存成功片段，限流/额度耗尽时暂停，不对每条新闻反复请求接口。
- 提取 RSS 配图；国内公开正文在站点 robots 允许时补充提取。图片验证真实格式和大小后存到本地，来源 URL、署名和下载状态入库。
- 支持中文 HTML 图文草稿和 JSON 导出，复制已下载图片到同级 `assets/`，可本地打开预览；通过独立的微信公众号命令上传草稿、核对内容和查询发布状态。
- 提供采集日志、运行统计、人工审核和已发布登记，以及 macOS 用户级后台任务脚本。
- 提供仅供本机访问的新闻浏览页，支持搜索、来源/分类/时间/翻译状态筛选、分页、图文详情和原文展开。
- 可复用人物时事文章 Skill 位于 [skills/tech-leaders-market-news/SKILL.md](skills/tech-leaders-market-news/SKILL.md)，优先关注马斯克、特朗普、黄仁勋与扎克伯格，包含选题范围、稿件结构、项目命令及只读检查器。

## 安装与首次运行

Python 3.9+，建议使用仍受支持的 Python 3.11+。MySQL 应已启动。

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python main.py init-db
.venv/bin/python main.py check-sources
.venv/bin/python main.py collect
```

默认数据库连接是你指定的：

```text
mysql+pymysql://root@127.0.0.1:3306/limit_news?charset=utf8mb4
```

项目 `.env` 可改连接、代理、采集间隔和翻译服务。配置中有密码且包含 `@`、`/` 等 URL 特殊字符时需要先做 URL 编码。`.env`、数据库导出、图片、日志和草稿均不提交 Git。

初始化只创建不存在的库/表并同步新闻源配置，不清空既有数据。将来的数据库结构变更需要显式迁移，`init-db` 不会修改已有列。

## 多源原创解读（推荐发稿流程）

现在推荐使用“多源报道 → 独立解读 → 原报道配图 → 待审核草稿”的流程。单篇原文采集用于研究和核对，不直接把原文拼接当作原创文章。

程序从近 48 小时的海外外文报道中发现同题候选，至少选取三家独立媒体、每家一篇，总计 3–4 篇；同一家媒体的不同频道不能重复计数。完全重复或正文高度相似的材料会被拒绝，避免把转载副本算作独立观点。候选分组使用标题词权重和相似度，写作模型还须核对是否属于同一事件。

优先获取站点允许访问的公开正文；抓不到时保留摘要并明确标记覆盖范围，不绕过登录、付费墙或 robots。每次选题保存固定的本地证据包，后续写作、引用校验和审核都基于该份快照。

正文以几篇报道的事实汇总为主，按事件进展、政策信号、经济背景等主题组织，至少占全文三分之二。文章末尾固定为“精简总结、潜在利好、潜在利空、趋势看法”，总计不超过600字，分析明确写出条件与适用市场，不输出买卖指令。没有明确利好/利空时说明缺乏依据，不强行凑结论。最后固定显示加粗红色的“本文仅作新闻汇总与趋势观察，不涉及投资建议。”，本地页面与公众号稿件一致。

正文及结尾每段在本地结构化数据中保留 `S1` 等来源编号；共同事实须提供至少两家媒体的真实证据短句。程序检查失效来源编号、来源材料中不存在的数字、正文/结尾比例、长度、较长连续文字与原文/已有译文的重复。公众号正文不附来源编号、报道链接或“报道来源与核对说明”；来源与证据保存在数据库、证据包和本地页面的折叠核对区。检查不能代替人工事实核对或保证法律意义上的不侵权。

程序从所选原报道的正文图片中取图，优先使用较大版本并排除小图和重复图，尽量从不同报道各选一张，目标三张、至少两张。原始文件保存到本地 `data/images/`，公众号上传副本保存为 JPEG，按段落分散穿插于正文；不足两张会报错，不用自制图替代。保留摄影者/图片机构署名、水印和原始图片记录，不裁切水印。来源页面、图片 URL、原始说明和文件哈希仅存本地。原报道图片标记为授权待核实，改写正文不自动获得图片转载权。

自动写作需要本地 `.env` 中的模型配置，支持 OpenAI 兼容 Chat Completions 接口（可按服务商文档配置 DeepSeek、通义等）：

```dotenv
EDITOR_API_BASE=服务商提供的兼容API地址
EDITOR_API_KEY=你的写作模型密钥
EDITOR_MODEL=服务商提供的模型名称
EDITORIAL_MIN_CHARS=1200
EDITORIAL_MAX_CHARS=2600
```

密钥不需要发到聊天里。已有兼容翻译服务时可以复用对应 API 配置。已有本地 Ollama 时也可配置它的 OpenAI 兼容地址和本地模型；本机目前未安装本地模型，因此默认不下载模型，也不会假装已自动完成写作。

```bash
# 看自动发现的同题报道组
.venv/bin/python main.py editorial-topics --hours 48

# 一条命令更新海外新闻、自动选题、生成原创稿与配图并上传草稿箱
.venv/bin/python main.py editorial-generate --refresh --upload-draft

# 也可以明确选择三到四篇新闻 ID
.venv/bin/python main.py editorial-generate --id 92 --id 136 --id 140

# 将选择的材料固定成证据包，便于核对和复现
.venv/bin/python main.py editorial-bundle --id 92 --id 136 --id 140

# --bundle 使用实际返回的证据包路径；--report-file 可载入已整理核对的 JSON 样稿
.venv/bin/python main.py editorial-generate --bundle 证据包路径 --report-file 样稿JSON路径

# 为已保存的原创样稿换成原报道照片、重新排版，并更新公众号中同一篇草稿
.venv/bin/python main.py editorial-restyle --id 1 --upload-draft

# 对既有文章载入修订后的正文JSON，沿用原证据包与照片，同步更新原草稿
.venv/bin/python main.py editorial-revise --id 1 --report-file 修订稿JSON路径 --upload-draft
```

来源 ID 示例需替换成实际数据库中的新闻；过期证据包会被拒绝用于新文章。没有配置模型密钥时，自动生成命令会明确报出缺少配置，不会生成拼凑的占位文章。首篇真实演示稿使用了人工整理核对的样稿，记录为 `reviewed_sample`，与后台模型生成明确区分。

若要采集轮次结束后定时生成待审核原创稿，配置：

```dotenv
EDITORIAL_ENABLED=true
EDITORIAL_UPLOAD_DRAFTS=true
```

`EDITORIAL_UPLOAD_DRAFTS` 可设为 `false` 只保存在本地。上述开关均默认关闭，需先配置写作模型；重启采集服务后生效。同一批来源不会反复生成，相似选题在 24 小时内通过来源重叠检查去重。定时流程只生成/上传待审核草稿，不自动公开发布。

原创稿保存到 `editorial_articles` 表；证据包在 `data/editorial/bundles/`，正文、配图和公众号 manifest 在 `exports/editorial/`。本地浏览入口为 `http://127.0.0.1:8765/editorials`。图文上传复用 `wechat-publish --manifest 实际路径 --draft-only`，保存后会回读核对标题、正文和图片。重新排版保留旧版本和原文时效，不会把旧稿伪装为新资讯；新版指纹包含图片哈希。已上传的草稿通过 `draft/update` 更新同一草稿，遇到后台其他编辑或已有发布请求会停止覆盖。更新响应丢失时通过回读恢复，避免重复创建草稿。若回读旧稿明确返回 `40007`（原草稿 ID 无效），记录失效 ID 后创建替代草稿；网络错误或其他错误不会触发重建。

## 翻译服务

默认先使用 `TRANSLATION_PROVIDER=mymemory`，不需要密钥，当前适配器提供英译中。匿名接口有每日用量上限，只适合试运行或小量采集，无法保障高频新闻全量及时翻译。达到上限时，保留英文原文和队列，约 24 小时后续跑。接口的相似句匹配有可能遗漏部分信息，程序只接收匹配完整输入的候选；所有机器译文都需人工校对。

正式使用建议配置已开通的 OpenAI 兼容服务：

```dotenv
TRANSLATION_PROVIDER=openai
TRANSLATION_API_BASE=你的服务商提供的兼容 API 地址（通常以 /v1 结尾）
TRANSLATION_API_KEY=你的密钥
TRANSLATION_MODEL=你的服务商提供的模型名
```

程序向该地址追加 `/chat/completions`，支持按服务商文档配置 DeepSeek、通义等兼容接口。密钥只放本地 `.env`。提供商将收到需要翻译的新闻文本。

`TRANSLATION_PROVIDER=google` 使用 Google 公共免密接口；本机首次实测为 HTTP 429，因此未作为运行默认值。`TRANSLATION_PROVIDER=none` 仅采集，外文停留在待翻译队列。

```bash
# 配好正式服务后，补译旧的失败项；每次最多 50 条
.venv/bin/python main.py translate --limit 50 --retry-failed
```

普通失败按指数间隔重试，默认最多 5 次，避免长期无效请求。限流/每日额度失败不扣除每篇文章的重试额度。`--retry-failed` 是手动绕过间隔与次数限制，需在故障排除后使用。切换服务后可用该命令立即补译。

## 常用命令

```bash
# 持续运行；启动时立即采集，此后每 10 分钟一轮
.venv/bin/python main.py schedule

# 看计数、翻译/图片状态、失败新闻源和最近运行记录
.venv/bin/python main.py status

# 单源试采；--force 忽略源的 ETag 缓存，但仍按 URL 去重
.venv/bin/python main.py collect --source bbc_business --limit 5 --force

# 不调用外部翻译和图片服务，先把文字及原图 URL 入库
.venv/bin/python main.py collect --no-translate --no-images

# 下载待处理图片；普通模式每张最多尝试三次
.venv/bin/python main.py download-images --limit 50

# 最近 24 小时最多 20 条中文内容，生成 HTML、JSON 和 assets 图片
.venv/bin/python main.py export --hours 24 --limit 20

# 根据实际新闻 ID 审核，之后仅导出通过审核的内容
.venv/bin/python main.py review --id 1 --id 2 --status approved
.venv/bin/python main.py export --approved-only

# 你在公众号完成发布后登记；已发布新闻从后续草稿中排除
.venv/bin/python main.py mark-published --id 1 --id 2
```

新闻均默认 `review_status=pending`。待翻译、失败翻译、驳回审核和已发布内容不会进入中文草稿。普通导出可包含待审核内容，供编辑预览；`--approved-only` 用于审核后的选稿。

## 本地新闻页面

```bash
# 首次更新页面功能时安装新增依赖
.venv/bin/pip install -r requirements.txt

# 启动页面，浏览器打开 http://127.0.0.1:8765
.venv/bin/python main.py serve

# 如端口已被其它程序使用，可自定义端口
.venv/bin/python main.py serve --port 8766
```

页面直接读取现有 MySQL 数据和 `data/images/` 中的本地图片，刷新列表即可看到新入库的内容。默认显示全部时间，按新闻发布时间倒序；缺少发布时间时使用采集时间，并在界面明确标注。未完成翻译的新闻显示原文和翻译状态，已有中文的外文报道可展开查看原文。

页面只监听 `127.0.0.1`，仅允许本机访问，使用 Waitress 启动，没有公网部署。浏览页面不会启动采集、调用翻译接口或修改新闻内容。

如需登录后自动启动页面，可安装独立的 macOS 后台服务：

```bash
.venv/bin/python scripts/macos_service.py install --component web
.venv/bin/python scripts/macos_service.py status --component web
.venv/bin/python scripts/macos_service.py stop --component web
.venv/bin/python scripts/macos_service.py start --component web
.venv/bin/python scripts/macos_service.py uninstall --component web
```

页面服务标签为 `com.limit-news.web`，与采集服务 `com.limit-news.collector` 分开管理。日志在 `data/logs/web-stdout.log` 和 `data/logs/web-stderr.log`。`stop` 停止本次登录会话，`uninstall` 移除登录自启动；两者均保留新闻数据。

## 单篇发布到微信公众号

公众号凭据只配置在本地 `.env`：`WECHAT_APP_ID`、`WECHAT_APP_SECRET`。微信还要求实际运行机器的出口 IP 在该账号的 IP 白名单中；接口是否具备草稿/发布权限，以该账号的官方返回为准。

```bash
# 核对凭据、草稿和发布接口权限；不会创建草稿或发布
.venv/bin/python main.py wechat-check

# 冻结最新一篇未发布中文新闻，生成文字封面、简报预览及 manifest.json
# body.txt 是人工整理的 UTF-8 中文正文；不指定正文时只使用已有摘要
.venv/bin/python main.py wechat-prepare --title '简报标题' --body-file body.txt

# 将预览对应的固定稿件提交发布；请使用上一步实际返回的 manifest 路径
.venv/bin/python main.py wechat-publish --manifest exports/wechat/对应稿件目录/manifest.json
```

`wechat-prepare --id 新闻ID` 可以明确指定稿件。正文保留来源及“阅读原文”链接，默认生成原创文字封面，不把新闻网站的图片自动当作已获授权的公众号封面。标题最多 32 个字符，可选 `WECHAT_COVER_FONT` 指定本机中文字体。

发布使用稳定版访问凭据，依次上传封面/正文图、创建并核对草稿、提交发布、查询结果。只有微信返回最终成功状态才登记为已发布，并保存文章链接；接口接受提交或仅创建草稿均不等于发布成功。此处是文章发布，不会调用向粉丝群发的接口，也没有开启定时自动发布。

令牌和发布记录存到忽略提交的 `data/wechat/`，文件权限为 600。相同稿件重跑会复用草稿或查询已有发布任务；网络异常导致写入结果不明时，会停止重复提交并要求核对公众号后台。已有 `publish_id` 的稿件可重跑同一条发布命令查询结果。

## macOS 后台定时任务

```bash
# 先在项目内生成可检查的 LaunchAgent 配置
.venv/bin/python scripts/macos_service.py render

# 安装到 ~/Library/LaunchAgents 并立即启动，下次登录自动恢复
.venv/bin/python scripts/macos_service.py install
.venv/bin/python scripts/macos_service.py status

# 停止本次会话；需要时重新启动
.venv/bin/python scripts/macos_service.py stop
.venv/bin/python scripts/macos_service.py start

# 完全移除后台任务，数据库、图片和草稿保留
.venv/bin/python scripts/macos_service.py uninstall
```

任务标签 `com.limit-news.collector`。机器关机、休眠、断网或本地 MySQL 未运行时不能实时采集。默认新闻源仅保留有限条目，长时间离线可能漏掉中间新闻；RSS 也不等于交易所级实时资讯。

后台服务读取启动时的 `.env`，改完间隔或翻译设置后运行 `stop` 再 `start`。`data/collector.lock` 对采集、翻译和图片任务互斥，避免多个进程重复调用。Linux 可用 systemd 启动 `.venv/bin/python /绝对路径/main.py schedule`，并指定项目工作目录。

## 数据表和文件

| 表 | 内容 |
| --- | --- |
| `news_sources` | 新闻源、RSS/API 地址、ETag/Last-Modified、最后成功时间和连续错误 |
| `news_articles` | 原文、译文、发布时间、内容类型、相关性、实体/行业、关键词情绪线索、审核/发布状态 |
| `news_images` | 新闻外键、原图 URL、署名、本地相对路径、文件哈希、下载错误和图片权利状态 |
| `news_crawl_runs` | 各轮采集开始/完成时间、插入/去重/过滤/翻译数量、阶段错误 |
| `editorial_articles` | 原创标题与正文结构、来源快照信息、模型标记、原报道配图与出处记录、审核及发布状态 |

数据库时间统一使用 UTC，导出转换为 `TIMEZONE`（默认 `Asia/Shanghai`）。

图片二进制保存到 `data/images/`，数据库保存索引和元信息，不把大型二进制直接塞进 MySQL。成功翻译的片段缓存到 `data/translation-cache/`，日志在 `data/logs/collector.log`（轮转保留）。草稿在 `exports/时间戳/`，每次单独生成。

`content_kind` 明确区分 RSS 摘要、RSS 提供内容、公开接口摘要和网页正文；原始接口没有完整正文或站点不允许提取时不伪造完整报道。没有来源配图的新闻也不会用无关图片填充。`impact_label` 只代表词语线索，未判断否定、受益对象和市场是否已定价，不是股价预测。

## 来源与使用边界

配置中的 `reference` 保留了媒体入口说明：[中新网 RSS](https://www.chinanews.com.cn/rss/)、[新浪财经滚动](https://finance.sina.com.cn/roll/index.shtml)、[BBC RSS](https://support.bbc.co.uk/platform/feeds/NewsFeeds.htm)、[CNBC RSS](https://www.cnbc.com/rss-feeds/)、[卫报 RSS](https://www.theguardian.com/help/feeds)。免费翻译接口说明见 [MyMemory API](https://mymemory.translated.net/doc/spec.php) 和 [额度说明](https://mymemory.translated.net/doc/usagelimits.php)。

RSS/公开页面可访问不等于获得转载许可。草稿保留来源及原文链接，图片默认 `rights_status=unverified`。公众号公开发布前需核实新闻事实、译文和图文转载授权；程序不会绕过登录、付费墙或 robots 禁止。国内外连接是否可用取决于运行机器的网络，必要时在 `.env` 配置 `HTTP_PROXY_URL`。

## 验证

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/ruff check .
```

离线测试覆盖 URL 去重、时间处理、单源失败隔离、翻译失败及限流恢复、中文直存、免费翻译完整句校验、分块不丢字、图片文件校验、草稿转义及已发布过滤。真实数据库/网络用 `init-db`、`check-sources`、`collect --limit 3` 和 `status` 验证。
