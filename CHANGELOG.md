# 更新日志 / Changelog

## 0.2.4

### 简体中文

- 新增左侧栏「异常管理」一级入口与待处理角标，将原设置页来源清单升级为独立四栏工作台（待补齐缺项、绝版残卷、已保全绝版、异常画师）；支持局部多选批量重试、标记保留残卷以停止重复提醒（仅必要原件缺失归入残卷），以及为异常画师保存独立本地备注（恢复追踪或恢复访问后仍保留）；设置页精简为摘要跳转入口。
- 优化画师管理页排版与交互：合并本地画师搜索与查找/添加新画师为单一搜索栏（输入即时优先筛选并高亮本地存档，按回车或点击按钮再查远端）；点击头像、画师名或「最近保存」旁的缩小版「查看全部作品」直达本地作品，低频管理按钮收进右上角 `⋯` 菜单。
- 新增画师管理页排序（默认「最近添加」，支持最早添加、名称与自定义顺序）及独立轻量「调整顺序」模式，支持跨页拖拽（兼顾桌面鼠标与触屏）及置顶/上移/下移，顺序在电脑与手机间自动同步。
- 支持从侧栏隐藏「最近存入」与「收藏」内置范围（始终保留「全部作品」），并可在侧栏「＋ 添加范围」及「设置 → 界面」两处一键恢复，不影响已有收藏与筛选。
- 新增移动端 Web App 适配（安装清单、应用图标与独立窗口顶部安全区留白），支持在手机和平板浏览器通过「添加到主屏幕」以独立窗口打开（仍连接运行中的本地服务，不缓存离线图库）。
- 调整启动行为：程序启动及开机自启时改为静默驻留系统托盘，不再自动弹出浏览器主页；点击托盘图标、托盘菜单或在后台运行时再次双击程序仍可正常唤起主页。
- 修复流式阅览中浏览动图时无法通过上下滑或鼠标滚轮切换到相邻作品的问题。

### English

- Added a top-level **Issues** workbench in the sidebar with an attention counter badge, upgrading the former Settings source list into four tabs (Missing Items, Incomplete Unavailable Works, Preserved Unavailable Works, and Affected Artists), with local multi-select batch retry, incomplete-work retention to silence repeated alerts (counting only missing required originals), and independent local artist notes that persist across tracking recovery; Settings now keeps a compact summary link.
- Refined the Artists page layout and search: merged local artist filtering and remote Pixiv lookup into a single search bar (highlighting local matches first and querying Pixiv on submit/click); clicking an artist's avatar, name, or the compact "All Works" button beside the recent strip opens local works directly, while lower-frequency management actions move into a `⋯` menu.
- Added Artists page sorting (`Recently Added` by default, `Oldest Added`, `Name`, and `Custom Order`) and a lightweight reorder mode with cross-page pointer drag-and-drop (desktop and touch) and move buttons, synced across devices.
- Added hide/restore controls for the built-in **Recent** and **Favorites** sidebar scopes (keeping **All Works** pinned), restorable from both `+ Add Scope` and `Settings → Interface` without affecting bookmarks or filters.
- Added mobile Web App support (manifest, app icons, and standalone top safe-area inset) so phones and tablets can add the reader to the home screen and open it in a standalone window (requires the running local server with no offline media cache).
- Changed startup behavior so launching the app or starting via Windows autostart stays quietly in the system tray instead of automatically opening a browser tab; clicking the tray icon, using the tray menu, or relaunching the executable while running still opens the gallery.
- Fixed an issue in Stream Reader where viewing animated ugoira prevented vertical swipe and mouse-wheel navigation to adjacent works.

## 0.2.3

### 简体中文

- 新增多页作品与动图共用的底部进度条控件：多页作品支持拖拽/点击实时跳转目标页并预览页码；动图作品改用原帧压缩包与时序在 `<canvas>` 逐帧播放，支持播放/暂停与帧级拖动（缺少原包时自动回退原有动图预览）。
- 优化阅览底栏评分控件为单星触发的竖向展开面板，桌面端悬停、移动端按住上滑选星，已评分时下滑底部可清除评分，提升窄屏底栏空间利用率。
- 新增图库无限滚动模式下的右侧边缘页码胶囊与竖向滑轨（总数超过 60 件时自动显示并弱化），支持输入页码、首末页直达与拖拽跳页且保留双向续滑。
- 新增「设置 → 日常运行」应用内检查更新功能：支持手动检查、可选定时检查（默认关闭）与「稳定版 / 测试版（Pre-release）」更新通道切换；下载后严格依据 GitHub Release 原生 `asset.digest` 校验 SHA-256，确认重启后以新版本文件名原地替换并校验健康启动，成功后自动将旧版本移入 Windows 回收站（异常自动回退）。
- 筛选抽屉的「标签」筛选新增「匹配任意（或）」与「同时满足（且）」模式切换，支持保存至侧栏自定义范围。
- 修复平板与手机端在流式阅览遇到超长单行作品简介时底栏容器撑宽导致画面右偏及顶栏计数裁边的问题。

### English

- Added a shared bottom media scrubber for multi-page works and ugoira: multi-page works support live drag/click page jumping with index preview, and ugoira play frame-by-frame on `<canvas>` from archived frame ZIPs and timings with play/pause and frame scrubbing (falling back to existing animated previews when original frame archives are absent).
- Compacted the reader star rating control into a single-star trigger with a vertical popover (hover on desktop, press-and-slide upward on touch, slide to bottom clear slot when rated) to keep narrow reader toolbars uncluttered.
- Added an auto-fading right-edge page pill and vertical jump rail for infinite-scroll gallery mode when total works exceed 60, supporting direct page input, first/last jump, and drag scrubbing with bidirectional scrolling.
- Added in-app updates under Settings → Daily Operation with manual checks, optional scheduled checks (OFF by default), and `Stable / Test (Pre-release)` update channels; downloads verify SHA-256 strictly via GitHub Release `asset.digest`, self-replace cleanly using the new versioned EXE name after graceful shutdown, and move the replaced EXE to the Windows Recycle Bin after health check passes (rolling back automatically on failure).
- Added `Match Any (OR)` / `Match All (AND)` mode switching for tag filtering in the filter drawer and persisted the mode in saved sidebar scopes.
- Fixed a horizontal grid overflow regression in Stream Reader on tablets and phones where long single-line captions pushed centered artwork off-screen and clipped the top counter.

## 0.2.2

### 简体中文

- 在普通详情页顶栏新增与流式阅览同源的「顺序 / 随机」阅览顺序切换，共享当前范围的随机清单、跨轮循环与本地偏好设置，切换时保持当前作品画面。
- 优化 Windows 打包版开机自启动体验：当原先已启用开机自启动且在同一目录替换新版程序后，启动时自动将系统启动项续接到当前版本（未开启或指向其他目录时不改写）。

### English

- Added a `Sequential / Random` reading order selector to the ordinary detail top bar, sharing the active random session, round-wrap continuity, and saved browser preference with stream reading while preserving the current work view on switch.
- Improved Windows packaged autostart continuity across updates: when startup was already enabled for an older `PixivTracker` executable in the same folder, launching the new executable automatically updates the startup entry to the current binary (never enabling or altering entries in other directories).

## 0.2.1

### 简体中文

- 新增本地作品星级评分（`0..5` 星）与按星级排序，支持在详情、流式底栏与简介面板中直接评分。
- 新增侧栏自定义图库范围，可将任意筛选与排序组合保存为常驻入口、重命名及调整顺序。
- 新增阅览器「左右手模式」切换，在设置页与阅览顶栏均可一键切换；普通详情固定保留「左上一件、右下一件」方向，仅将收藏与评分控件移至顺手一侧。
- 新增远程/弱网看图原图慢加载缩略图垫底显示，默认延迟 `300ms` 且可在设置「界面」中按需调节（`0–5000ms`），原图载入后自动撤除垫底。
- 新增 Windows 打包版开机自启动开关（可在托盘菜单与设置页控制），并为设置页卡片标题补齐「？」说明气泡。
- 升级 Pixiv 红心收藏双向同步逻辑：严格区分已确认收藏、已确认未收藏与过渡待核对状态；切回前台自动增量拉取主站近期收藏并缩短重访核对冷却，修复外部重收藏回本地未即时刷新与详情旧缓存覆盖问题。
- 新增持久化标签与官方译名目录快照，消除大型图库启动后首次打开筛选面板的等待延迟。
- 优化详情返回定位规则，顶部固定返回默认首页，详情内入口及鼠标侧键/手势返回保留原有筛选、页码与滚动位置。
- 优化高速滚动及跨网段（如 Tailscale）弱网浏览体验：图库快滚期间分页请求高优先级让路并及时取消离开视口的缩略图传输；流式阅览中后台与邻近槽位暂停未完成的原图连接，并缩短无缩略图页面等待上限与支持续页自动重试。
- 改用 Windows 原生目录选择器并精简打包依赖，大幅缩小单文件程序体积；托盘退出改为静默收口，不再弹出额外系统通知。
- 增加连续多轮检查网络断联时的自动停更止损提示；修复部分系统环境下 `.webp` 等媒体文件缺少显式 MIME 类型及动图补齐检查重复停滞的问题。

### English

- Added local `0–5` star ratings and rating-based sorting, editable directly from the detail toolbar, stream bar, and work info drawer.
- Added custom saved library scopes in the sidebar to pin, rename, and reorder filtered views.
- Added a left/right-hand mode toggle in Settings and reader top bars; the detail reader preserves fixed left-previous / right-next navigation while mirroring bookmark and rating controls.
- Added a configurable thumbnail underlay (`300ms` default, `0–5000ms` adjustable in Settings) when originals load slowly over remote links, clearing automatically once the original finishes loading.
- Added a Windows autostart toggle for the packaged executable (via tray menu and Settings) along with explanatory `?` tooltips across Settings cards.
- Upgraded two-way Pixiv bookmark synchronization with strict three-state confirmation, foreground incremental bookmark sync, and shorter revisit cooldowns so external bookmark changes reflect reliably without stale detail caches overriding server state.
- Added persisted tag and translation snapshots to eliminate cold-start wait times when opening the filter drawer on large libraries.
- Refined dual-track return navigation from detail view: top chrome returns home cleanly while in-reader navigation, browser back, and swipe-back preserve prior filters, page, and scroll position.
- Improved fast scrolling and cross-network (e.g., Tailscale) browsing over HTTP/1.1 by prioritizing pagination/navigation metadata, aborting offscreen thumbnail loads, suspending unfinished originals in inactive stream slots, bounding non-preview stream waits, and auto-retrying transient page extensions.
- Switched folder selection to native Windows dialogs with streamlined runtime dependencies for a smaller standalone executable, and made tray shutdown silent without extra desktop toast notifications.
- Added automatic stop-loss handling after repeated offline/unreachable artist check rounds, and fixed explicit image MIME responses (including `.webp`) and ugoira reconcile retry stalls.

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
