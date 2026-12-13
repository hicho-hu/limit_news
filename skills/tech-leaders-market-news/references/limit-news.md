# 接入已有项目

## 路径与执行边界

项目在 `/Users/huichao/PycharmProjects/limit_news`。若用户指定别的克隆路径，以指定路径为准。先检查 `main.py`、`limit_news/editorial.py` 与 `.venv/bin/python`，读取本次环境和必要代码，不假设历史配置仍有效。

本项目保存到配置指定的本地 MySQL；不要复制数据库密码、公众号 AppSecret、token 或模型密钥到 Skill、文章或工具输出。仅查看“是否配置”等布尔状态。已有 CLI 负责 URL 去重、下载、证据快照、文章验证、版本文件和微信公众号幂等日志，不另写一套发布请求绕过它。

## 快速流程

以下命令均在项目根目录执行，路径和 ID 用本次真实结果替换，不把示例旧新闻当作新素材。

```bash
# 刷新海外主流报道；按现有配置选取源，可用 sources 查看
.venv/bin/python main.py collect --source bbc_business --source bbc_technology --source cnbc_top --source guardian_business --source guardian_technology --force --no-translate --no-images

# 查找三家以上媒体共同报道的事件
.venv/bin/python main.py editorial-topics --hours 48 --limit 15

# 确认同一核心事件后，使用真实三到四个 ID 固定证据
.venv/bin/python main.py editorial-bundle --id 第一个ID --id 第二个ID --id 第三个ID

# 基于证据包阅读材料，整理符合 report-schema.md 的中文JSON；先只读检查
python3 Skill目录/scripts/check_article.py --project 项目目录 --bundle 本次证据包 --report 本次稿件JSON

# 生成入库、原报道配图和本地预览；--report-file 使用当前助手写稿，不消耗项目模型API
.venv/bin/python main.py editorial-generate --bundle 本次证据包 --report-file 本次稿件JSON

# 再次检查，增加发布包/配图/公众号正文验证
python3 Skill目录/scripts/check_article.py --project 项目目录 --bundle 本次证据包 --report 本次稿件JSON --manifest 本次manifest
```

默认选题算法依赖词频，可能偏向宏观新闻，或把同一人物的不同事件放在候选组。按本 Skill 的范围人工复核；不要为了通过相似度把无关报道凑稿。也可从数据库检索人物名/公司名，明确选择 ID 后固定证据包。发现新链接时优先看项目是否已有导入能力，再在现有模型与配置下接入，真实保留发布者、时间和语言；不把搜索摘要冒充完整正文。

`editorial-generate` 会从原报道下载图片；不足两张即失败。原图保存在 `data/images/`，上传副本、`report.json`、`preview.html`、`manifest.json` 在 `exports/editorial/`。证据包在 `data/editorial/bundles/`，文章在 `editorial_articles`，来源新闻在 `news_articles`。不要把失败当作成功，不以自制图填补原文图片。

人物原帖和官方文件的补充核实可另存本地 `research-notes.json`，写明原链接、原帖时间、获取时间、本人/转发/公司账号类型、支持的事实和覆盖限制。不要把原帖当作独立媒体计数。普通采集服务只轮询已配置的来源；未接通 X/Truth Social/Threads API 时明确区分“本次核查”和“持续自动监控”，不虚构定时能力。

## 修改与公众号

```bash
# 改正文，沿用原证据和照片；不会把旧稿刷新成新资讯
.venv/bin/python main.py editorial-revise --id 原创文章ID --report-file 修订后的JSON

# 重新获取原报道照片并排版
.venv/bin/python main.py editorial-restyle --id 原创文章ID

# 已获上传草稿授权时执行，生成后也可使用 --upload-draft
.venv/bin/python main.py wechat-publish --manifest 实际manifest路径 --draft-only

# 回读，不创建新稿
.venv/bin/python main.py wechat-status --manifest 实际manifest路径
```

本地页面默认 `http://127.0.0.1:8765/editorials`。若页面服务已运行且需要加载代码变更，使用项目的服务脚本；单纯生成文章不必重启。不要为了运行 Skill 改动采集周期、全局配置或网站发布范围。

微信公众号上传成功后核对标题、正文、图片数及 `investment_notice_red_bold`；来源清单/编号不出现在公众号正文。沿用发布器日志处理修订：旧稿存在时更新同一草稿；已确认 ID 失效时由发布器处理替代草稿；结果不明先回读。不得手动删除日志来重试。

若当次已明确授权公开发布，可使用项目现有公开发布模式并核对异步结果。发生真实的40164白名单错误、48001接口权限不足或其他阻断时，准确报告本次错误和已保存的成果；不凭旧错误推断本次权限，不把草稿称作“已发布”。后台扫码若必须由用户完成，应保留已完成的稿件，不再次索要已保存的密钥。

## 写作模型

项目支持 `EDITOR_API_BASE`、`EDITOR_API_KEY`、`EDITOR_MODEL`，以及已有模型配置的复用。当前机器是否配置需要运行时检查，不能把某次缺少密钥写成永久限制。无项目模型时，当前助手仍可读真实证据并整理 `--report-file`。只有用户要求且配置就绪，才启用/调整定时生成开关；生成 Skill 不意味着创建新的自动化任务。

## 检查器用法

`scripts/check_article.py` 默认拒绝过期材料，并检查标题/导语能否落入核心或关联人物/公司的范围。结构检查调用本项目现有验证函数。检查既有历史样稿的修订时可显式加 `--historical`，输出会标记历史材料；这个选项不能让历史稿被宣称为新资讯。

脚本会查找参数指定的项目、当前工作目录、`LIMIT_NEWS_PROJECT` 环境变量或上述本机默认项目，并使用项目虚拟环境。它只读取文件，不联网、写库、上传图片或发稿。
