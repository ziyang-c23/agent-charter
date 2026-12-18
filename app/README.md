# Work Switch

读取 `CHARTER_*`。缓存位于 `~/.cache/agent-charter/`。

Mac 分别通过 `charter status --only ledger,runtime --json`（默认每 30 秒）和 `charter status --only quota --json`（每 120 秒） 获取协作账本、运行态和额度（`ledger,runtime,quota`）三个域的 `charter.status.v1`，与 iOS 共用强类型 `WorkReport`。工作线状态、最低额度、预计天数、需处理清单和诊断由 CLI 提供。网关分别刷新账本与运行态（每 30 秒，超时 20 秒）和额度（每 120 秒，超时 25 秒），只拼接各组负责的字段。Mac 和网关都可用 `CHARTER_BIN` 指定可信的 charter 可执行文件，用 `CHARTER_SCAN_DIR` 指定工作区父目录，默认 CLI 为 `~/.local/bin/charter`。

- MacBook 提供总览、额度、待办三个标签页。菜单栏左键预览，右键展开。页脚可切换状态刷新间隔。额度页通过 `charter model` 管理账户、密钥、服务、验真与价格。令牌、新服务密钥、批量导入内容只经标准输入传递。复制密钥由 CLI 的 `key copy` 或 `service copy-key` 直接调用系统剪贴板。
- 在 Work Switch → 额度 → 平台 API → 连接账户 填写管理访问令牌。令牌和本地服务 API Key 旁的“粘贴”按钮仅在点击时读取单行文本。编辑菜单使用当前输入框的原生快捷键，安全输入框沿用系统复制与剪切限制。
- 额度页区分地址未配、账户未连接、已连接待同步、连接状态未知、快照过期与同步失败。没有余额快照时，请先同步余额或检查连接。仅有 Coding 服务时，也可以直接在额度页重试同步。失败原因仅显示固定的安全提示。成功同步后恢复余额与更新时间。
- Mac 启动时及之后每五分钟先检查账户或可同步的本地服务，具备条件才执行 `charter model platform sync --quiet --json`。额度页手动刷新也会同步。若仅需离线预览，请使用下方隔离渲染脚本。测活和验真会产生真实请求，可能计费。
- iPhone 的 PWA 和 iOS 客户端只有总览、额度、待办三个只读标签页。手机刷新只触发网关重新采集状态，网关不提供模型管理接口。未同步余额显示为破折号，24 小时曲线仅展示 CLI 返回的真实采样。浅灰表示缺测，绿色表示零花费，蓝色表示正花费。

`charter status` 和网关不读模型密钥。平台余额来自脱敏快照，更新由 Mac 上的 `charter model platform sync` 完成。账户连接、平台密钥、本地服务和测活范围见[模型管理指南](../skill/agent-charter/modes/ops.md)。

## 运行与验证

以下命令从独立仓库根目录运行。使用 Python 3.11+ 和 Swift 6 命令行工具。先按[安装说明](../README.md#install)运行 `bin/install.sh`。Mac 与网关启动子进程时均保留 `CHARTER_BIN` 和 `CHARTER_PYTHON`。默认的源码入口优先使用 Homebrew 的 Python 3.12，独立于 PATH。显式指定时，把可信的 Python 3.11+ 绝对路径写入调用方环境的 `CHARTER_PYTHON`。配置无效会报错，退出码为 78。跨机同步时接收端和发送端都需满足此版本要求。

```sh
export TMPDIR="$HOME/tmp" PYTHONDONTWRITEBYTECODE=1
mkdir -p "$TMPDIR"
PYTHONPATH=src bin/charter-python -m unittest discover -s tests -v
(cd app/gateway && PYTHONPATH=../../src ../../bin/charter-python -m unittest discover -s tests -v)
bash app/macos/scripts/test.sh
build_dir="$(mktemp -d "$HOME/tmp/work-switch.XXXXXX")" || exit 1
(cd app/macos && unset WORK_SWITCH_INSTALL_APP && INSTALL_DIR="$build_dir" bash scripts/build_app.sh)
codesign --verify --deep --strict "$build_dir/Work Switch.app"
```

部分独立 CLT 的 SwiftPM 生成的测试入口找不到 Swift Testing。用 `scripts/test.sh` 调用 `swift test`，它会为入口补上框架搜索路径。以输出中的实际测试数量为准。打包只生成临时目录下的签名应用。跨 Mac 同步需要显式提供可信 SSH 别名，先运行 `bash app/macos/scripts/sync_app.sh --target ALIAS --build --dry-run`。目标须在对应用户主目录下，跨机用户名不同时指定 `--remote-dir`，使用同一卷支持原子替换。

## 网关和手机

网关随仓使用相对软链 `app/gateway/charter_contracts`，单独复制网关时需同时保留[公开契约目录](../src/agent_charter/foundation/contracts/__init__.py)及其相对位置。设置环境变量 `CHARTER_APP_PORT` 后运行 `bin/charter-python -Es app/gateway/server.py`，仅监听 127.0.0.1。访问口令使用本人所有、无链接、权限 0600 的单行可打印 ASCII 文件 `~/.config/agent-charter/app-auth.secret`。可用 `CHARTER_APP_AUTH_SECRET` 指定口令文件路径。远端访问需要受保护的隧道和 HTTPS 反向代理，设置 `CHARTER_APP_COOKIE_SECURE=1`。服务启动时生成会话签名密钥，修改口令后需重启网关。

- `GET /api/health` 和页面外壳公开。登录用 `POST /api/login` 携带 Bearer 口令，浏览器收到 12 小时 HttpOnly Cookie。退出用 `POST /api/logout`。一分钟内失败五次后暂停口令认证一分钟。
- Cookie 或 Bearer 认证后读取 `GET /api/v1/snapshot`。用 `POST /api/v1/refresh` 请求异步刷新，冷却 30 秒。PWA 仅缓存静态外壳。
- 用 `bin/charter-python -I app/gateway/scripts/render.py` 运行合成数据的 390px 截图检查。需要 Node 和 Playwright，可用 `PW_MODULE`、`CHROMIUM` 指定模块和浏览器路径，`SHOTS` 默认指向 `~/tmp/work-switch-shots`。测试启动独立回环服务器，口令只通过管道传给浏览器测试进程。
- iOS 在 `app/ios` 执行 `xcodegen generate`。工程、清单和权限文件由 `project.yml` 生成。两个目标使用同一签名团队和共享钥匙串组。应用内填写 HTTPS 地址和口令，连接成功后成对存入钥匙串。小组件请求 15 分钟后刷新，实际时间由系统调度。可在有完整 iOS SDK 的机器执行 `xcodebuild -project WorkSwitch.xcodeproj -scheme WorkSwitch -sdk iphonesimulator CODE_SIGNING_ALLOWED=NO build`。

## 离线实拍

在仓库根目录运行以下命令。原生入口独立编译 SwiftUI 视图，排除生产主程序，用关闭计时器和命令执行的预览状态注入数据。无需运行应用或修改外观。浏览器入口使用相同的合成数据、真实回环网关和临时口令。

```sh
export TMPDIR="$HOME/tmp" PYTHONDONTWRITEBYTECODE=1
export SHOTS="$(mktemp -d "$HOME/tmp/work-switch-shots.XXXXXX")"
bash app/macos/scripts/capture.sh
bin/charter-python -I app/gateway/scripts/render.py
```

- `bin/charter-python -I app/gateway/scripts/render.py --fixtures` 向标准输出提供 `rich`、`unsynced`、`empty` 三套数据。每套含 `report`、`catalog` 和 `services`。Swift 的 `DashboardView(initialPage:)` 可直达每页。验真结果使用 `badge` 和 `detail`，价格使用 `official`、`date`、`purpose` 和 `platformRates`。
- 原生输出为 468×620 和 920×700 两种视口的深浅双色 2× PNG，附模型目录和本地服务窗口。浏览器输出为 390×844 三页深浅双色及整页截图，并检查横向溢出、零花费、缺测、未同步、空态和离线缓存范围。
