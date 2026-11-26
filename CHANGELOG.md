# 更新日志 / Changelog

## 0.2.0

### 简体中文

- 重构本地图库架构，改用独立只读数据视图与游标分页，提升万级作品量下的筛选、计数、设置统计和冷启动打开响应速度。
- 新增独立纵向「流式阅览」模式，支持单作品全页展开、边缘拉动切换上下件、双指/双击局部放大，以及预先准备的随机浏览清单。
- 图库与详情新增轻量化动图预览卡片，并长期保留动图原始帧压缩包与时间序列文件，支持按缺失项精准补齐。
- 改进定时增量检查边界与来源状态判定，自动区分主站暂时限流/断网与作品不可访问，主站删稿后仍完整保留本地文件。
- 改进桌面与手机端阅读界面排版、托盘安全退出收尾、局域网与 Tailscale 访问适配以及系统设置调整（检查周期、端口监听分离）。

### English

- Rebuilt the local library layer with dedicated read models and cursor-based pagination, improving responsiveness for filtering, counts, settings statistics, and startup on large archives.
- Added a vertical Stream Reader mode featuring full-page expansion, edge-pull navigation between works, double-tap/pinch local zoom, and precomputed shuffled reading lists.
- Added lightweight animated previews on gallery cards while preserving original ugoira ZIP frame archives and frame timings, along with per-page missing-file repair.
- Improved incremental scheduled checks and source availability tracking to separate temporary rate limits or network failures from unavailable works while keeping local archives intact.
- Refined desktop and mobile reader layouts, clean tray shutdown, LAN and Tailscale access checks, and settings controls (check interval and port staging).

## 0.1.0

### 简体中文

- 支持自动追踪关注画师新作品并下载保存插画、多页漫画与动图，同时抓取并展示作品说明文字（caption）与标签。
- 提供基于本机 Web 界面的图库网格、画师管理、多维筛选、本地隐藏与删除以及图库目录核验补全与迁移功能。
- 新增 Windows 系统托盘控制、Pixiv 收藏双向同步以及双栈局域网/外网端口访问。

### English

- Added automated tracking and archiving of illustrations, multi-page manga, and ugoira for followed artists, including work captions and tags.
- Provided a local web UI with gallery browsing, artist management, multi-dimensional filtering, local hide/delete, integrity verification/repair, and data directory relocation.
- Added Windows system tray management, two-way Pixiv bookmark sync, and dual-stack LAN/remote port access.
