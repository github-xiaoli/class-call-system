# 班级叫号器 v3（重写版）

老师用的教室叫号工具：名册叫号 + 语音播报 + 屏幕监控 + 手机远控 + 文件传输。
**前端外观完全沿用原来的 UI**（`static/style.css`、`templates/_icons.html` 原样搬过来），
**后端是从零重写的**：没有账号体系、没有 mDNS、没有任何隧道，只有「局域网 IP 直连 + P2P 直连」。

---

## 1. 一分钟跑起来

```bat
:: 1) 装依赖（一次就够）
python -m pip install -r requirements.txt

:: 2) 启动（或直接双击 run.bat）
python run.py
```

启动后控制台会打印三样东西，屏幕上也能在「设置 → 内网服务」里看到：

```
本机打开：   http://127.0.0.1:8848/
手机/平板：  http://192.168.x.x:8848/    PIN：915068
连接码（P2P 外网）：932231
```

- **教室电脑本机**（127.0.0.1）打开直接可用，不用输 PIN；
- **手机/平板**连同一个 Wi-Fi，打开局域网地址，输 6 位 PIN 就能用；
- PIN 只存在这台电脑的 `data/auth.json` 里，不上传任何服务器。

---

## 2. 目录结构

```
v3/
├── run.py              启动入口（父进程看门狗 + 子进程服务，支持页面「重启软件」）
├── run.bat             Windows 双击启动
├── requirements.txt    Python 依赖
├── core/               业务核心（与界面无关）
│   ├── config.py       配置读写（data/config.json，只认已知键，原子写）
│   ├── store.py        SQLite：名条 / 叫号记录 / 消息 / 事件日志
│   ├── pin.py          PIN 认证（PBKDF2 + HMAC 无状态令牌 + 失败锁定）
│   ├── api.py          命令表：所有业务动作都在这里，HTTP 与 P2P 共用
│   ├── tts.py          语音：edge-tts 在线 / SAPI 离线，单线程排队播放
│   ├── fs.py           文件服务（分块读写、.part 临时文件、系统目录保护）
│   ├── desk.py         抓屏（mss+Pillow）与输入注入（pynput）
│   ├── netif.py        本机 IP / 回环判断 / 端口检测
│   ├── startup.py      开机自启（启动文件夹快捷方式，不写注册表）
│   └── rtc.py          P2P 直连主机：信令 + WebRTC 轨道 + 数据通道命令
│
├── tools/
│   ├── build_remote.py 把同一套前端构建成 Cloudflare Pages 静态站
│   └── patch_templates.py 一次性工具（给模板补脚本引用）
├── web/app.py          Flask 外壳：页面 + PIN 门禁 +/api/rpc + 二进制传输
├── templates/          页面（沿用原 UI 结构）
└── static/             样式与脚本（style.css 为原 UI 原文件，末尾追加少量公共样式）
```

## 3. 为什么只有 `/api/rpc` 一个接口

```json
POST /api/rpc
{ "cmd": "call", "payload": { "number": "12", "teacher": "王老师" } }
→ { "ok": true, "data": { "phrase": "请12号张三到王老师办公室" } }
```

所有业务动作都在 `core/api.py` 的 `COMMANDS` 表里，HTTP 只是最外层的一层壳。
这样做的好处：手机端将来走 WebRTC 数据通道时，**发的是同一条命令**，
不存在「网页能叫号、手机叫号逻辑不一样」的问题。命令清单见 `core/api.py` 末尾的 `COMMANDS`。

二进制的东西才单独开路由：

| 路由 | 用途 |
| --- | --- |
| `GET /api/screen/shot` | 一帧屏幕 JPEG（本机监控/远控用） |
| `GET /api/fs/download?path=` | 下载文件 |
| `POST /api/fs/upload` | 上传文件（multipart） |
| `POST /api/sound/upload` | 上传自定义提示音（仅本机） |

## 4. 认证：PIN，没有账号

- 首次启动自动生成 6 位 PIN（`core/pin.py`），明文存在本机 `data/auth.json` 便于老师查看；
  校验用 PBKDF2 哈希，令牌用 HMAC 签名，进程重启后仍然有效；
- 连续输错 5 次锁 60 秒，之后每次加长（最多 5 分钟）；
- 本机（127.0.0.1）免 PIN——老师在自己的电脑上不用每次输；
- `pin.set / pin.regen / app.restart / app.autostart / sound.upload` 是**只允许本机**的命令。

## 5. 已实现的页面与功能

| 页面 | 功能 |
| --- | --- |
| `/` 叫号主界面 | 数字键盘/点名、备注、叫号 + 语音、文本消息朗读、叫号记录、全屏模式 |
| `/roster` 名条管理 | 增删、CSV 导入（可选列、追加/覆盖）、清空 |
| `/files` 文件传输 | 盘符/桌面/文档/下载快捷入口、浏览、上传（拖拽）、下载、新建、重命名、删除 |
| `/monitor` 屏幕监控 | 画质三档、随时开始/停止，离开页面自动停 |
| `/remote` 手机远控 | 点击/拖动/滚轮/右键/常用按键/文本输入，全屏 |
| `/logs` 运行日志 | 关键动作留痕（叫号、导入、PIN 登录、注入），只存本机 |
| `/settings/personal` | 叫号语模板与预览、播放次数、提示音、音量、语音引擎与发音人、语速、重复提醒 |
| `/settings/network` | 局域网地址、PIN 查看/修改/重置、端口、开机自启、P2P 开关与连接码 |
| `/settings/control` | 监控画质、双指手势、手机触控方式 |

## 6. 网络设计（红线）

- **不用 mDNS**：不广播、不解析 `.local`，只给 IP 地址 + P2P 连接码；
- **不用微软隧道 / 任何第三方内网穿透**：代码里没有任何 `devtunnel`、`ngrok`、`cloudflared` 依赖；
- **不用 TURN 中继**：跨网只走 P2P 直连，连不上就明确告诉用户，不偷偷把画面转到服务器；
- 数据全部留在教室电脑：名册、叫号记录、日志、文件都在 `data/` 和本机磁盘里。

### 6.1 两种接入方式

| 场景 | 怎么连 | 数据走哪 |
| --- | --- | --- |
| 同一间教室 / 同一 Wi-Fi | 手机浏览器打开 `http://192.168.x.x:8848/`，输 PIN | 局域网内 HTTP，不出教室 |
| 校外、另一个网络 | 手机打开 `https://classcaller.pages.dev`，输「连接码 + PIN」 | WebRTC P2P 直连，媒体与数据只在这台电脑和手机之间 |

### 6.2 P2P 是怎么连上的

```
手机（Pages 静态页）  ──① 用连接码向信令服务器登记──►  signal.xhzx.qzz.io（Cloudflare Worker + Durable Object）
教室电脑（本机程序）  ──② 同样登记，收到「有手机进来」──┘
                     ③ 双方交换 SDP / ICE（信令只转发这两样）
手机 ◄═══ ④ 直连：屏幕画面走媒体轨道，命令/文件走数据通道 ═══► 教室电脑
```

- 信令服务器**只转发 SDP/ICE**，看不到画面、命令和文件；房间按 6 位连接码隔离；
- 数据通道里的消息就是 `{cmd, payload}`，和本机 `/api/rpc` 一模一样（`core/rtc.py` → `dispatch()`）；
- 数据通道建立后**必须先输 PIN**（`auth.login`），否则只允许 `status`/`screen.size` 这类无害命令；
- 画质沿用「监控和远控」页的档位，屏幕共享默认 10fps（`ScreenTrack.min_interval`）。

### 6.3 远端静态页怎么来

远端页和本机页是**同一套模板**，只有 `static/config.js` 里 `CC_REMOTE=true` 的差别：

```bat
python tools/build_remote.py                 :: 生成 dist/
wrangler pages deploy dist --project-name classcaller
```

- 已部署：<https://classcaller.pages.dev>（自定义域 `cc.xhzx.qzz.io` 正在签发证书）
- 换域名/换项目后，在本机「设置 → 内网服务 → 校外访问页地址」里改一下即可；
- 页面里的 `_redirects` 让 `/roster`、`/settings/personal` 这些路径都能直接打开。

### 6.4 连不上怎么办

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 一直显示「正在等待教室电脑上线…」 | 教室电脑没开 P2P，或连接码不对 | 本机设置页点「启动 P2P」，核对连接码 |
| 卡在「正在连接」后报 P2P 通道没建立 | 两边网络太严，STUN 打洞失败 | 换网络（如手机 5G 热点）再试；本项目**故意不提供 TURN 中继**，所以不会自动降级成服务器转发 |
| PIN 输错 | — | 输错 5 次锁 60 秒，锁定时间递增 |

## 7. 数据与备份

| 文件 | 内容 |
| --- | --- |
| `data/config.json` | 所有设置（叫号语、音量、端口、连接码等） |
| `data/app.db` | SQLite：名条、叫号记录、消息、日志 |
| `data/auth.json` | PIN 哈希 / 明文 / 令牌密钥 |
| `data/tts-cache/` | 语音合成缓存（删掉会自动重建） |

备份就整个拷走 `data/` 目录；换电脑把 `data/` 放回去即可。

## 8. 常见问题

**端口 8848 被占用**：改 `data/config.json` 里的 `port`，或在本机「设置 → 内网服务」里改（改完重启）。

**手机上提示需要 PIN**：PIN 在教室电脑的「设置 → 内网服务」页上，是个大号蓝色数字。

**忘了 PIN**：在那台电脑本机打开同一页面点「随机重新生成」。

**没声音**：离线时自动退到系统 SAPI 发音人；如果系统没装中文发音人，语音会念不出来，
但横幅和记录照常，可先装「中文语音包」。

**跨网（不同 Wi-Fi）能不能用**：能。手机打开 <https://classcaller.pages.dev>，输连接码 + PIN；
教室电脑要保持运行、并开着 P2P（设置 → 内网服务）。连不上的排查见 6.4。

## 9. 许可证

界面与交互沿用原项目，遵循 GPL-3.0-or-later。

---

## 10. 分支与发布（GitHub）

- 仓库：`github-xiaoli/class-call-system`
- **v3 的代码和升级清单都在「测试」分支**，`main` 保持原样（2.0.37 时代的内容，未改动）：
  - 源码：`测试` 分支的 `v3/` 目录
  - 升级清单：`测试` 分支根目录的 `channels.json`
  - 原始地址（多镜像自动重试）：
    `https://raw.githubusercontent.com/github-xiaoli/class-call-system/%E6%B5%8B%E8%AF%95/channels.json`
- 打安装包 + 发版：

```bat
python tools\pack_release.py                 :: 生成 dist-release\3.1.0.zip（内含 3.1.0\app.py）
set GITHUB_TOKEN=ghp_xxx
python tools\publish_release.py --channel=stable --notes="说明"
```

- 升级包结构刻意做成「`3.1.0/app.py` + 程序文件」，这样**旧版 2.x 的升级器能直接安装**：
  它解压后找顶层目录、校验里面有 `app.py`、再整个搬到 `ROOT_DIR/<版本号>/`；
  v3 的 `app.py` 是一个兼容入口，会转交给 `run.py`。
- 老版本升上来时，`data/` 会被保留，v3 首次启动自动迁移：
  `roster.json → SQLite 名条`、`calls.json → 叫号记录`、旧提示音/字段名对齐（见 `core/migrate.py`）。

## 11. 班级监控的实现取舍

摄像头画面走「常驻抓帧 + JPEG 快照」而不是 WebRTC 视频轨，原因：
- 实测某些摄像头/驱动组合下，aiortc 的摄像头轨会在第 5~6 帧后停住；
- 快照链路 640×480 一帧约 7KB，10fps 也就 70KB/s，校外 4G 完全够用，而且断线重连更简单；
- 声音（听教室麦克风）和对讲仍然走 WebRTC 音频轨，延迟低。

链路：`P2P 数据通道 → camera.snapshot（服务端 CameraLive 常驻线程）→ base64 JPEG → canvas`。

## 12. 安全策略速查

| 事件 | 结果 |
| --- | --- |
| PIN 错 5 次 | 锁 5 分钟 |
| 解锁后再错 5 次 | 关闭一切外部访问（局域网 + P2P），本机网页仍可用 |
| 本机点「重新开启外部访问」 | 立即恢复，并**自动换一个新 PIN** |
| 认证成功 | 错误次数清零 |
| 主机连信令没带/带错设备识别码 | 信令服务器直接拒绝接入 |
| 浏览器关掉页面 | 会话 Cookie 失效，下次要重新输 PIN |
