# v2.0 使用与恢复

从技能目录执行，使用 Python 3.9 或更新版本，运行时只依赖标准库。macOS 用 `python3 -B`，Windows 可换成 `py -3 -B`。选择本机私有的新目录，示例中的 `/path/to/private` 需替换成真实绝对路径。避免同步目录、浏览器公共下载区、Git 仓库、技能安装目录和将被处理的目录。

## 本机交互面板

```sh
python3 -B scripts/claude_cleanup.py panel
```

macOS 可双击「打开清理面板.command」。Windows 使用 `py -3 -B scripts/claude_cleanup.py panel`。默认在本机随机端口启动服务并打开浏览器，`--no-open` 仅在终端显示临时地址。保持终端开启。地址仅供本机使用，关闭终端或空闲 30 分钟后重新运行即可。加 `--browser` 才检查 Chrome。

1. 打开后自动扫描。核对项目保护范围、跳过项和数据用途。普通外部项目不在目标中。包含已登记项目根、Git 工作树、含文件的桌面临时工作区或会话输出的目录会被拦截。插件市场托管的克隆按插件资产处理。范围检测有局限，未登记的普通文件仍需核查。
2. 顶部按目的选择日常清理、旧账号清理或深度清理，展开方案查看文件和字段。确认弹窗只展示此次选择涉及的风险。主客户端登录页还可直接移除字段。自选区域按项目勾选。需要备份时，在系统文件夹对话框选一个私有目录，面板会在所选目录中创建独立批次。取消选择会停止该操作。
3. 核对原件、字段、操作和保存位置，正常退出 Claude 和相关扩展，确认后在网页上执行。操作确认有效期为 5 分钟，清单过期或文件变化请重扫。完成后在同页查看结果及报告路径。若页面断开，先检查批次记录再决定是否重试。
4. 直接清理与隔离的报告默认位于 macOS 的 `~/Library/Application Support/Claude Local Cleanup/Batches` 或 Windows 的 `%LOCALAPPDATA%/Claude Local Cleanup/Batches`。可用 `panel --out <父目录>` 指定。完整备份和相应报告保存在所选目录内的独立批次。账号文件可能包含令牌，优先选择本机私有目录。

## 静态预览和脚本

使用 `audit --out <新私有目录>` 生成只读 review.html 和私有 audit.json。已保留 `select` 以兼容本地已有选择文件。网页操作在内存中关联目标，无需导出清单。

无参数或 `audit` 仅在终端展示。加 `--browser` 才盘点 Chrome，也可执行 `browser`。浏览器处理见 [单独流程](browser.md)。为发现嵌套内容变化，扫描会读取目标树的字节计算摘要，包括会话、配置、程序文件和大缓存。输出只展示元数据、路径及命中的字段名。大量文件可能需要几十秒或更久。

## 本地环境重置，保留工作资产

HTML 中选择本地环境重置后，可以单独指定 Code 或桌面版。命令行示例为两者一起处理。

```sh
python3 -B scripts/claude_cleanup.py plan --mode env-reset --product both --out /path/to/private/login-plan.json
python3 -B scripts/claude_cleanup.py apply --plan /path/to/private/login-plan.json --out /path/to/private/login-batch
```

以上只生成清单和预览。核对产品、目标文件、字段名与原生登录状态。单端使用 `--product code` 或 `--product desktop`。默认完整备份及校验。明确选择无备份时使用 `--strategy direct`，直接逐文件移除登录字段，无法解析、含链接、文件缺失、出现新登录文件或清单不完整时停止。保留原始备份所在目录的私密权限。

- 主配置、旧版全局配置备份、命名匹配的滚动备份、桌面 config.json 与可解析的 config.json.journal 仅编辑下表 account 所列的五个顶层键。Code 的 .credentials.json 还识别 claudeAiOauth。无匹配键时保留原状。处理所有命中项，不按账号标识区分。请先核实是否已登录新的账号。
- 保留未知字段、嵌套项目、MCP 设置与独立授权、设备登记、缓存、聊天和记忆。工作资产检查对已发现的 Skills、Hooks、命令、代理、插件、CLAUDE.md、设置及 MCP 文件和桌面配置 claude_desktop_config.json 比较前后目录树摘要。链接只比对链接自身。共用 JSON 的其他字段按原始成员保留，执行后复核写入结果。独立工作资产仅作比对，无需把全部资产复制到此次备份。
- 需要彻底退出时，另核实官方客户端的登出结果。经授权先使用 `backup --plan` 保存原件，再走官方客户端登出，之后重新生成清单核实剩余项。macOS 钥匙串、外部认证环境变量、API 密钥助手及网页会话均独立核实。脚本不修改它们。参见 [官方凭据管理说明](https://code.claude.com/docs/en/authentication)。
- 执行时沿用下文的两个开关。结果中 asset_check 表示工作资产校验情况，login_review.remaining_files 表示剩余含已知登录字段的文件数，manual 是待核实项。当前登录状态与服务端账号处理以官方客户端及平台为准。处理过的配置文件仍存在，恢复旧值时用 restore --export 到新目录后核对。

## 直接指定范围

```sh
python3 -B scripts/claude_cleanup.py plan --mode desktop-cache --strategy quarantine --out /path/to/private/desktop.json
python3 -B scripts/claude_cleanup.py plan --mode account --product code --strategy full --out /path/to/private/account.json
```

| 模式 | 产品与文件范围 |
| --- | --- |
| cache | code 的 cache、telemetry、statsig、stats-cache.json 以及 macOS 的 claude-cli-nodejs |
| desktop-cache | desktop 的网页、代码、GPU、Dawn、网络及更新器缓存。只识别 Cache 指向同级 Cache.noindex 的特例。直接删除保留链接和空目录，隔离或备份后整目录移除可能让链接暂时悬空 |
| desktop-state | desktop 的 window-state.json 和 vm-support-probe.json |
| logs | code 的 debug 或 desktop 的 logs、Crashpad、sentry、macOS 的 Library/Logs/Claude |
| history | code 的历史文件、sessions、paste-cache、file-history 及已识别会话 JSONL。直接 plan 保留旧版含缓存和 debug 的范围，HTML 中分别选择。保留 memory |
| env-reset | 默认 both。只编辑登录字段，默认完整备份，可选 direct，强制工作资产复核，单独执行 |
| account | 主配置、确定命名的滚动备份、桌面 config.json 的 oauthAccount、accountUuid、oauth:tokenCache、oauth:tokenCacheV2、lastKnownAccountUuid 顶层键。凭据 .credentials.json 和桌面 config.json.journal 为整文件。旧备份也可能保留登录信息 |
| device-records | desktop 的 ant-did 和 ant-device-registry.json。文件可能被应用重新生成。只在用户明确选择时处理 |
| reset | code 的配置根与对应全局配置，程序保留 |
| uninstall | code、desktop 或 both 的已核实本机路径，另按系统指南办理原生卸载。第三方客户端需独立核实 |

单产品模式自动匹配产品。logs、env-reset、account、uninstall 默认 both；只处理一端时必须加 `--product code` 或 `--product desktop`。自定义配置支持 home 直属的 .claude-*，禁止为绕过校验临时清除环境变量。遇到文件类型、权限、链接、共享引用等问题时，检查 warnings 和报告。共享依赖检查覆盖常用工具的直接链接、配置及部分钩子，动态拼接、嵌套脚本等仍需人工核对。

## 备份、执行与复查

| 策略 | 处理与恢复 |
| --- | --- |
| quarantine | 同卷移动，记录原路径及内容摘要，支持选择性恢复，保留原占用 |
| full | 先复制选中原件，预检目标卷空间并逐项验证，再移除原件或修改账号配置。强制适用于 account |
| direct | 仅用于 env-reset，直接编辑字段，无原始副本，保留操作报告 |
| lean | 供已核实缓存（含 Claude-3p）、日志、诊断报告、历史、偏好、窗口状态、设备记录和独立的系统站点残留直接删除 |
| purge | 仅限单个产品的完整重置或卸载。核对完整清单后永久删除，不留原件或精简副本。页面需单独确认，CLI 执行还需显式加 `--confirm-loss` |

单模式 CLI 默认给 cache、desktop-cache 和 logs 使用 lean，账号和需完整备份的范围使用 full，其他使用 quarantine。旧参数 `--disposition quarantine` 仍适用。敏感范围显式 delete 时先做 full。完整副本、隔离区和可复用脚本可能含密钥和会话，需私有保存。POSIX 目录 0700，报告 0600。Windows 继承 ACL。完整备份保证所选文件内容、树结构与权限模式的校验，链接按链接保存，系统 ACL、扩展属性和硬链接关系未保证。

```sh
python3 -B scripts/claude_cleanup.py backup --out /path/to/private/assets
python3 -B scripts/claude_cleanup.py backup --plan /path/to/private/plan.json --out /path/to/private/pre-native
```

第一行备份可复用资产和少量安全设置，跳过链接、敏感文件和任意内嵌配置。第二行可在登出或原生卸载前另存完整计划原件，可能包含凭据。二者按需求选择。除明确选择 purge 外，涉及 Code 根目录的重置和卸载还会自动提取可复用资产。执行前检查进程并退出相关应用，完成所需的原生操作后重新核对快照。

```sh
python3 -B scripts/claude_cleanup.py apply --plan /path/to/private/plan.json --out /path/to/private/batch --execute --apps-stopped
```

仅当用户已授权处理且核实应用退出才加两个开关。程序在备份前后核查进程，校验清单与内容，并在处理各项前再次检查。清单外新增目标不自动加入。执行期间保持应用关闭。每次使用新的输出目录。结果包含 reviewed-plan.json、cleanup-report.json 和 result.html。before_bytes 与 after_bytes 是原路径占用估算，隔离区及备份单独占用空间。原生卸载、凭据和编辑器注册状态另行复查。

中断时检查 status、current、remaining、errors 和磁盘原件。隔离前生成 quarantine-map.json，已完成的移动会尝试登记为可恢复批次。若进程被强制终止或登记失败，保存映射和隔离目录，按 reviewed-plan.json 对照原始摘要逐项核实。未知状态先核对，禁止整批覆盖。相同清单重复执行可能报告已不存在，部分修改后必须重新扫描。

## 按编号恢复

```sh
python3 -B scripts/claude_cleanup.py backups --parent /path/to/private
python3 -B scripts/claude_cleanup.py verify --batch /path/to/private/batch/full-backup
python3 -B scripts/claude_cleanup.py restore --batch /path/to/private/batch/full-backup --index 1
python3 -B scripts/claude_cleanup.py restore --batch /path/to/private/batch/full-backup --index 1 --execute --apps-stopped
```

`--batch` 指向含 vault.json 的目录。完整备份用 batch/full-backup，隔离用 batch，独立完整备份用 pre-native。编号从 1 开始，可以重复指定多个 `--index`，省略表示全部。恢复默认预览，需核对编号和冲突。恢复复制而保留备份。目标已存在时改用 `--export /path/to/private/recovered` 导出到新目录，核对后手动合并新旧配置。多项恢复遇错停止并报告已完成项。精简资产按 backup-manifest.json 手动核实与拷贝。仅恢复自己可信的本机批次。

## 编辑器

仅在用户选择卸载 VS Code 集成并关闭 VS Code 时使用 `editor-state --out /path/to/private/editor.json`。默认只预览，写入须另用新路径并加两个执行开关。只核实稳定版 Code/User 下的 state.vscdb 及其 backup 的精确扩展键和专属 secret 命名空间。先保存独立的编辑器备份，保留共享存储，复查扩展注册和数据库完整性。

## Agent 建议文件

先从技能目录执行 `python3 -B scripts/claude_cleanup.py brief`。输出包含稳定摘要 `basis`、可推荐的缓存 `cache`、分项清单状态 `checks`、`top`、项目保护和覆盖提示。不要把完整扫描或任何凭据上传。遇到受限范围，先复核报错类别、文件类型、目录归属与当前版本。检查未覆盖的目录时只读列出已知目录的一级元数据，不遍历其他工作区。单独的 `audit` 可输出完整私有检查结果。

在本机应用支持目录或系统临时目录下新建独占子目录，macOS 使用 0700，建议文件使用 0600。Agent 根据实际结果写入 UTF-8 JSON。示例中的摘要须替换，建议内容也要按本次扫描重写。

```json
{
  "basis": "复制本次 brief 的 basis",
  "preset": "daily",
  "keep_logs": false,
  "overview": "网页资源缓存占了主要空间，清理后首次打开页面可能稍慢。",
  "priorities": ["保留正在排查问题所需的诊断报告。", "有受保护工作区，避免整包卸载。"]
}
```

使用 `python3 -B scripts/claude_cleanup.py panel --advice "/private/path/advice.json"`。用户无需编辑文件。概述和每条建议均不超过 180 字，建议不超过三条。可选 `ids` 仅允许 brief.cache 数组中现有的 id，省略时选择全部有磁盘占用的已核实低风险缓存，空列表表示不选缓存。可选 `preset` 只控制默认展示的方案，支持 daily、account、deep。排障时设 `keep_logs` 为 true，所有方案默认保留日志。独立凭据和站点数据始终不预选。建议不能传路径、命令或新权限。若两次扫描之间内容变化，页面提示并回到本机规则，仍需用户重新确认。重新执行 brief 并写入新建议可恢复 Agent 分析。

`panel` 是本机交互入口。浏览器仅提交清单编号及选项，文件管理器定位也只能选服务端清单内的项目，不能传入任意路径。网页处理后会重扫。在同一面板重新扫描可以比较最近一批的原路径。页面断开时从批次的 `result.html` 和 `cleanup-report.json` 检查处理及复查状态。单独执行 CLI apply 有原路径复核，网页才会附带全新清单。

## 认证来源与组合方案

`brief` 的 authentication 只含状态说明，logs 汇总日志和诊断占用。macOS 使用精确服务名查询 Claude Code-credentials 和 Claude Safe Storage，只判断退出码，不读取密码或列出账户。存在服务名不代表仍在登录。请核对当前账号、确认原客户端已退出，重新扫描后再处理本机文件。详见 [Claude Code 认证来源](https://code.claude.com/docs/en/authentication) 和 [Anthropic CLI 认证](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/authentication)。

独立凭据可能被其他工具使用。普通盘点只核对配置与同名凭据文件的元数据。选取后才计算内容摘要，完整备份至用户选择的私有目录，不展示密钥。优先使用创建凭据的原客户端退出，恢复旧备份可能带回本地凭据。检测到自定义配置目录、链接、不匹配或未知名称时提示保留。第三方登录只处理当前字段名白名单。buddy-tokens.json 等用途不明的文件保留。

三种方案按本次清单编号分组。日常选择可以取消日志。旧账号方案可按客户端取消登录字段，主动勾选独立凭据、历史或各自的站点数据。深度方案预选历史和偏好，保留设备、项目和插件。同一配置上的登录和功能字段只备份、编辑一次。备份与原路径都有隐私风险，请勿将批次加入仓库。CLI 执行 profile、third-login 或 legacy 另需 `--confirm-account`，local-site 或 third-site 另需 `--confirm-sync`。网页确认会在同一个对话框内核对这些选择。

## 扩展范围

| 模式 | 纳入条件和限制 |
| --- | --- |
| diagnostics | 仅 macOS。DiagnosticReports 需要符合 Claude 或 Claude Helper 命名且报告头能核实应用标识。CrashReporter 只认对应进程名和标准 UUID 的 plist。未知匹配保留。 |
| preferences | 仅 macOS。精确的应用偏好、窗口恢复目录及 ByHost 应用或更新器 plist。 |
| usage | Code 的 usage.jsonl、usage.with-fix.jsonl、usage-data。可能包含分析成果，需隔离或完整备份。 |
| third-party | macOS Claude-3p 已知的独立缓存，可直接删除、隔离或完整备份。直接清理时保留已识别的 Cache 链接和 Cache.noindex 空目录。先退出客户端。 |
| profile | 默认根目录下 credentials 中与 configs 同名的普通 JSON 文件。macOS 默认 ~/.config/anthropic，Windows 默认 %APPDATA%/Anthropic。仅移除已确认的本机凭据原件，保留配置。 |
| third-logs | macOS 的 Library/Logs/Claude-3p 及 Claude-3p 数据目录下的 logs、Crashpad、sentry。支持直接清理。 |
| third-login | macOS Claude-3p 的 config.json 和可解析的 config.json.journal。仅移除所列顶层登录字段。 |
| third-site | macOS Claude-3p 的独立站点存储及数据库、配套日志。按组校验并完整备份，保留浏览器和主桌面版。 |
| desktop-web | macOS 的专属 HTTPStorages 和 WebKit。网页每次只选其中一个目录，可直接删除。先同步离线数据并退出，可能影响登录。这些目录也属于 local-site 整组备份范围，两种操作不可同时选。 |
| local-site | 桌面应用内站点目录、Cookie 等数据库与配套日志，macOS 另含专属 HTTPStorages 与 WebKit。按一组核实，必须完整备份。先同步草稿、退出登录。和外部浏览器资料分开处理。 |
| legacy | backups 中非标准后缀的 .claude.json.backup.*。只允许确认格式和配置结构的独立 JSON 文件，先完整备份，再编辑已识别的账号字段。 |
| features | Code 全局配置和标准备份中明确列出的功能配置缓存。完整备份后按顶层键处理，跳过身份标识、登录、嵌套对象和 MCP。与同文件的账号操作分批处理。 |

「重置与卸载」中的「桌面版残留（保留项目）」关联已通过保护检查的桌面缓存、桌面日志、系统诊断、窗口状态和偏好。按原分类逐条处理，不删除应用数据根目录。整包被拦截时仍可单独清理这些分项。查看 brief 中 desktop_remnants 的分项数和占用，它与推荐缓存有重叠，不能相加。

日常方案仅包含有占用的可再生缓存和已识别的日志、诊断记录。当前扫描不保证发现全部版本、浏览器或第三方配置。空目录不再列为待清理项。未知顶层条目计数只表示脚本未分类，不能证明它们含账号信息。macOS 系统钥匙串、原生登录、系统时区、设备标识、运行模式、应用自身卸载和云端账号状态都不会由这份推荐清单更改。
