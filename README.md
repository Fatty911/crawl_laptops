# crawl_laptops

一个面向实际选购的笔记本电脑多源数据管线：按热度抓取 ZOL 和 PConline、按销量抓取京东，进行跨来源身份去重和证据合并，只把满足严格准入条件的数据发布到 GitHub Pages。

站点域名：`https://nbs.jiucai.eu.org`

## 发布准入

Pages 中的每条数据都必须同时满足：

- 明确有数字小键盘；
- 明确有键盘背光；
- CPU 型号明确以 `H`、`HX`、`HS` 或 `HK` 结尾；或为带有来源类别和
  产品形态双重正证据的桌面级 CPU 笔记本/准系统。

`U`、`Y`、`UL`、`UP`、`G1`、`G4`、`G7` 等低压后缀和无法识别的 CPU
都会 fail closed。桌面级 CPU 不能单独作为放行理由：来源必须明确属于
notebook/barebone 类，且标题或参数还要证明是笔记本、游戏本、移动工作站、
准系统或具名 ODM 机模。蓝天/Clevo、仁宝/Compal 只是 ODM 辅证，不是品牌
白名单；台式整机、迷你主机、NUC 和一体机始终排除。数字小键盘与键盘背光
对所有发布记录仍是硬门槛。清空页面筛选后，三个发布准入条件仍然生效。

## 页面筛选

默认显示不带独显、内存至少 24 GB、硬盘至少 1024 GB 的配置。亮度下限为 350 nit，保留未标明亮度的配置。选择显卡类型“全部”即可同时查看带独显的机型。“清空筛选”显示所有已发布配置，“恢复默认”重新应用上述条件。

核心筛选与表头联动。CPU 可按品牌、系列和具体型号逐级筛选，显卡可按是否带独显和型号筛选。没有明确型号的显卡归入“型号未标明”。型号归并只影响选择器，表格保留原始参数。

点击“添加筛选字段”可按任意已发布属性追加条件，包括单个来源的排名和商品页报价。多条条件须同时满足。自选属性按原始值比较，缺失值可用“缺失”筛出。需要排除亮度未知的配置时，给“亮度”添加“有值”条件即可。

## 半月增量流程

北京时间每月 1 日、16 日上午 10:30，由 AWS 的 `crawl-laptops.timer` 启动采集。每天 11:00 至 16:30 每半小时检查一次，只补最近漏掉或尚未完成的批次，已验收周期不再采集。夜间开机不会触发抓取，程序也会拒绝在北京时间 10:30 之前或 17:00 起启动半月增量。旧版 CNB 定时抓取和 AWS 全流程 cron 停用。

1. 每次采集前，独立的 Mihomo 服务刷新机场订阅，从不同服务器端口选取最多 48 个节点做健康检查。`scripts.aws_collect` 在只允许回环出口的临时单元内运行，每次请求关闭连接，下一条连接按 round-robin 轮换。规则不符、少于两个实测健康节点或无法证明直连被阻断时停止。采集结束后关闭该服务并清理临时节点文件。
2. ZOL、PConline 按热门榜扫描，京东请求近 15 天销量降序并排除明显配件。每源常规上限 120 条，超过时保留榜单前 90 个有效候选，余下 30 个名额优先补查其他来源已有的配置，同等优先级按原排名决定。调度只选目标，不产生来源证明。仅复用上期已验收、来源、商品编号、标题和链接均一致且未满 31 天的成功详情。首次还从已记录的 ZOL 目录中选最多 600 个未覆盖链接查参数，历史价格不沿用。单源不足 50 条失败，其他合格来源可以继续，所有来源失败则隔离。
3. AWS 将榜单、最近完整 Release 的站点包和摘要固定为一份输入。GitHub Actions、CNB、GitLab CI 都运行 `scripts.hosted_processor`，独立完成合并或补链、保留基线、资格审计和站点打包。三方按 Git 文件树和输入摘要验证，处理端不访问商品站。运行数据和凭据不随代码提交。
4. 默认顺序为 GitHub Actions、CNB、GitLab CI。每个平台每批只发一次请求，任务失败、连续三次无法查询或等待 12 分钟后可以切换。触发响应丢失时按任务编号查原工作流。超时的工作流只能提交私有候选包，没有自动发布步骤。选定结果和摘要保存后，不再接受其他候选。
5. AWS 只转交选定的静态成品。GitHub Actions 部署 GitHub Pages，Wrangler 直接上传同一批文件到 Cloudflare Pages。三站分开验收，一站不可用时记录 degraded 和待恢复站点，至少两站通过才推进进度。白天自动复核最新版本并补发。GitHub 整站不可用时，GitLab 可使用缓存的已校验基线和私有包计算，Cloudflare 可以先更新，GitHub Release 恢复前保留待发布状态。
6. Vercel 项目 crawl-laptops-jiucai 从已发布的 verified-site.zip 提供第三站，下载失败时回读 Cloudflare 并校验摘要，入口在 vercel/api/site.py。
7. 页面按北京时间显示最后一条原始观察的时间、合并生成时间和前端文件最后提交时间。缺价时只沿用链接和标题一致的 2026 年 8 月 ZOL 历史报价，并单独标注。无报价的记录不参加价格区间筛选。

### 短期多源补采

2026 年 12 月 13–15 日和 17–20 日，`crawl-laptops-gap.timer` 每天以北京时间 08:25 为起点，重新随机延迟 0–10 分钟，在 08:30 前后约 5 分钟唤起同一服务。每个补采日最多一个批次，原半月任务优先。错过时利用已有白天检查恢复，15:30 后不再启动新采集。日期用尽自动停止，无跨年重复。只启用这两个 timer，服务共用同一把锁、独立 Mihomo 和回环出口限制。

半月增量和短期补采均使用全局请求计时器。三个来源和所有线程共用，榜单、翻页、商品详情、重定向和重试的相邻请求起始时间至少间隔随机抽取的 5–10 秒。网络等待或站点要求的退避可能使间隔更长，缓存命中不占请求名额。采集时间预算为 66 分钟，另留 5 分钟收尾。

补采按天轮换榜单页段，用已核对摘要的线上配置选择缺少来源的机型，优先查单来源配置。每源保留 50 至 120 条真实榜单观察，只对候选请求详情。处理工作流只给基线中唯一匹配的配置增加链接，不新增机型，不修改准入证据。只有榜单、详情失败、硬件冲突或多义匹配都不计入增量。半月缓存和进度不随补采推进。

在 `/var/lib/crawl-laptops/gaps/YYYYMMDD/receipt.json` 查看结果。三站验收后 `coverage` 记录补采前后多源配置数和各来源新增链接数。无候选时记录 `no_candidates`，不发布空批次。

### 切换处理平台

在 AWS 的 `/etc/crawl-laptops/processors.env` 中设置 `LAPTOP_PROCESSORS=github,cnb,gitlab`，下一次服务启动时读取。删除不希望调用的平台名即可停用对应的数据处理工作流，顺序可调整。删除 github 也会停用调度器的 GitHub Pages 构建请求，不会停用 Release 存储或仓库的代码推送触发器。平台报价变化需要人工确认后调整名单，平台拒绝任务或任务不可用可自动切换。

GitHub 和 CNB 用 GitHub 草稿交换输入和结果。GitLab 仅允许受保护的 main 和私有项目，使用项目 Generic Package Registry 与 CI_JOB_TOKEN。GitLab 的调度凭据放在主机受限文件 `/etc/crawl-laptops/gitlab`，Cloudflare 的凭据放在同目录的 `cloudflare` 文件，权限均为 0600。Wrangler 和 Node 安装在 `/opt/crawl-laptops-bin`，仅上传预生成文件。原始数据不上传公开 Release。

在调度服务的私有环境中可用 `python3 -m scripts.rehearse_processors github --snapshot /path/to/rankings.json` 试跑已有批次。将平台名替换为 cnb 或 gitlab 可验收对应工作流。试跑会使用平台资源，结果保留在私有存储，不允许正式发布。

### 运行维护

PConline 优先读取本商品的参数页报价，其次使用同一商品卡片内的报价。人工复核的页面事实保存在 `config/verified_listings.json`，包括原页标题、网址、核对时间和参数页摘要。只允许给已通过准入的配置补充证据。同链接须核对标题，跨来源补链还须唯一匹配机型、CPU、内存、硬盘和显卡。已下市、暂无报价、区间价以及其他商品的推荐价不能充当单品报价。

- AWS 使用仓库 `deploy/` 中的 systemd 单元。将已审查提交的 `scripts/`、`config/`、`crawl_state/zol/items.jsonl` 部署到 `/opt/crawl-laptops`，将 GitHub 完整提交号写到同目录的 `REVISION`。同时在 TREE 中记录 git rev-parse HEAD^{tree}，FRONTEND 中记录前端文件最后修改的 ISO 时间。处理平台的 main 必须有相同的 Git 树。运行机需 Python、requirements.txt 中的库、gh 和 `/opt/crawl-laptops-bin/mihomo`。将订阅配置放在权限为 0600 的 `/etc/crawl-laptops/subscriptions`，只让代理服务通过 systemd 读取。只启用 timer。
- 仅调度进程使用主机的 gh 配置和 `/etc/crawl-laptops/dispatch.env` 中的 CNB_BUILD_TOKEN。该文件权限 0600。CNB 继续从现有私有环境读取发布凭据。禁止把凭据写进命令行、源码、日志或批次。
- 使用 `systemctl status crawl-laptops.timer`、`journalctl -u crawl-laptops.service` 和 `/var/lib/crawl-laptops/state.json` 核对阶段。按周期保存原始快照和回执。处理失败先核对已登记构建与三站清单，保留原始批次和上期缓存。
- 分源补采允许在首次采集结束、整批尚未封存时切换已审核版本。已完成的源保留原始提交和文件摘要，接收端逐源复核。进入上传阶段后，未完成批次必须沿用原版本。
- 旧版 GitHub 抓取、自动修复工作流维持禁用。代码推送由 CNB 运行测试，GitHub 校验 Markdown 隐私。

## 仓库结构

- `scripts/crawl_zol.py`：ZOL 热度榜和产品参数页。
- `scripts/crawl_jd.py`：京东官方销量排行榜和产品参数页。
- `scripts/merge_data.py`：身份去重、来源归一、证据合并和发布准入。
- `scripts/preserve_publish_baseline.py`：合并上次发布基线。
- `scripts/verify_publish_superset.py`：防止已发布身份被缩小。
- `scripts/audit_pages_payload.py`：结构、资格、重复和来源回归审计。
- `scripts/download_latest_crawler_artifact.py`：从 Actions 获取各来源最新成功 artifact。
- `scripts/analysis/merge_evidence_report.py`：生成合并证据统计。
- `docs/`：无框架的响应式 Pages 单页应用。
- `config/filter_conditions.json`：强制条件和默认条件。表头的 `data-fields` 决定每列对应的筛选项，卡片视图通过“全部筛选”复用这些控件。

## 本地开发

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt pytest
python -m pytest tests/ -v
```

生产采集只使用 AWS 隔离单元。本地开发用离线测试夹具，以下合并示例需准备已验证的原始文件。

京东搜索页已改为 React 客户端渲染，并可能对数据中心 IP 返回风险验证。爬虫因此使用京东官方服务端渲染的销售排行榜（15 日销量降序）；详情页如被验证拦截，只从排行榜中的真实商品标题提取可确认字段，其余字段保持未知，不会把验证 HTML 当作数据。

合并和本地预览：

```bash
python scripts/merge_data.py \
  data/raw/zol/latest.json data/raw/jd/latest.json \
  --output dist/laptops-latest.json \
  --rejected-output dist/rejected.json
python scripts/prepare_pages_payload.py \
  --input dist/laptops-latest.json --docs-dir docs
python -m http.server 8000 --directory docs
```

访问 `http://localhost:8000`。不要直接用 `file://` 打开页面，因为浏览器会阻止 `fetch()` 读取 JSON。

## 数据契约摘要

每个版本的 Release 资产 `laptops-latest.json` 顶层包含 `schema_version`、`generated_at`、`count`、`sources`、`items` 和 `pipeline`。每个 item 至少包含：

- `identity_key`、`title`、`brand`、`model`
- `cpu`、`cpu_voltage_type`
- `numeric_keypad`、`keyboard_backlight`
- `gpu`、`gpu_type`、`dedicated_gpu`
- `atomic_source_names`、`source_count`、`source_urls`、`source_ranks`
- 抓取来源 URL、排名及 `evidence`

价格与库存随时会变化，站点仅提供结构化选购线索，最终信息以来源页面为准。
