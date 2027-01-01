# SIM Deck

SIM Deck 是 Windows 上的开源 SIM 卡管理器。启动后它会自动查找 SIM 卡，并把同一张卡经不同接口出现的记录合并。普通 SIM 显示供应商、号码和图标，有可访问的 eUICC 时可打开套餐列表。

## 安装与使用

1. 从 [Releases](https://github.com/ThreexOrange/sim-deck/releases) 下载 Windows x64 压缩包并完整解压。
2. 启动 `SIM Deck.exe`。连接支持的调制解调器或 PC/SC 读卡器，卡片会出现在首页。
3. 打开 eUICC 卡片，可用摄像头、框选屏幕或手动输入来录入套餐。程序会读出运营商返回的 ICCID，与卡内套餐查重。新写入的套餐默认停用。
4. 使用 RM500U-CNV / RM500U-CN 模块时，在套餐右侧点击 **蜂窝数据** 开关。关闭当前套餐可停止拨号，所有套餐都可以关闭。打开另一个套餐时，如果已有套餐使用蜂窝数据，确认切换后模块才会断开、换卡并重新拨号。开关显示模块的拨号设置。
5. 点选套餐行后可 **修改名称**。通过普通读卡器或其他支持的模块管理套餐时，选择未启用的套餐后使用 **设为当前使用**。

### 首页与托盘

首页直接显示套餐及蜂窝数据滑块。右键点击通知区域图标，可以查看信号格数、信号强度和连接延迟，选择要使用的 eSIM，或关闭蜂窝数据。切换正在使用的套餐需要确认。更改前会重新核对卡片和当前套餐。同名套餐可用卡号尾号区分。进入 **管理套餐** 可添加、修改名称和查看详细资料。

信号约每 8 秒刷新，优先显示可测的 5G 信号，其次显示 4G。在 **设置** 查看两个制式的实际读数和最近的检测时间。格数按 RSRP 估算，−110、−100、−90 dBm 分别是进入 2、3、4 格的阈值，没有有效读数时显示空格。延迟是到配置站点的 TCP 建连耗时，扣除了域名解析时间，未配置或连接失败时显示横线。延迟检测成功后约每 32 秒复测，失败后约每 8 秒复查。站点超时不会自动切卡。

### 设置与维护

点击 **设置 → AT 串口** 可指定要额外检测的端口，留空恢复自动识别。开机后找不到模块时，可使用 **设置 → 模块维护 → 搜索 5G 模块**。程序会分别检查移远模块（2C7C:0900）的串口和 USB 网卡。若网卡被停用，程序会核对设备归属，请求管理员权限重新启用网卡并检查启动结果。启动失败时可能重启故障设备，蜂窝连接可能短暂中断。

如果 Windows 在 20 秒内多次报告同一个移远 USB 复合设备意外移除，首页会在读不到模块时显示掉线次数。自动刷新仅读取卡片与本机设备事件。接口没有变化且卡片已完整读出时，约每 40 秒才重新读一次卡，减少占用模块串口。点击搜索时，即使设备管理器短暂显示正常，程序也会观察是否继续掉线。确认持续掉线后会请求授权，最多重启一次对应设备，再核对新的掉线记录和读卡稳定性。重启设备无法保证 USB 供电中断。如果仍反复掉线，请将模块完全断电，检查数据线和供电。

在支持的 RM500U 上，搜索会检查实际拨号状态，并以模块是否已取得 IP 地址为准。自动拨号已开启却未连上时，程序最多等待约一分钟，让模块注册网络。只有模块已注册却仍未拨通，且检测站点也不可达时，才会核对 eUICC、当前套餐和模块读出的卡号，然后用原套餐重拨一次。手动关闭的蜂窝数据保持关闭。启动和点击 **刷新** 时也会显示当前连接状态，但只读取，不会重拨。结果带有检测时间，模块支持时还会显示 4G / 5G 信号强度（RSRP，越接近 0 越强）。

**开机自启动并在后台运行**。在 **设置** 中用滑块开启后，SIM Deck 随当前用户登录静默启动，关闭窗口会留在托盘。需要完全退出时右键选择 **退出 SIM Deck**。完全退出后不再处理关机事件。

- Windows 确认关机或重启时，先记录当前卡和数据开关，再关闭蜂窝数据，确认后关闭模块射频和 SIM（`AT+CFUN=0`）。注销、取消关机、设备维护或写卡中不会强行断开。强制关机、断电或系统提前结束进程可能使步骤中断。
- 下次随登录启动时，在唯一受支持的 RM500U 模块就绪后发送一次软件重启指令，等待重新枚举和注册，核对关机前的卡与套餐后恢复原来的数据开关。未收到重启回复也不会重复发送。Windows 提供 BootId 时同一次开机重复登录会跳过重启。普通打开窗口不会触发开机重启。

模块关闭后仍保留 USB 串口，否则下次开机时无法用软件重新开启。以上操作都不会切断 USB 供电。

**重启模块**。模块反复掉线或搜索后仍无法联网时，可点击 **设置 → 模块维护 → 重启模块**。程序会自动找到模块，确认后让它自身重新启动（`AT+CFUN=1,1`），并等待重新联网，通常需要 30–60 秒。如果模块没有响应，请拔下模块断电后重新插入。

状态提示会保存在 `%LOCALAPPDATA%\SIM Deck\activity.log`，方便排查断线时间。日志只在本机保存，不含卡号。

**可选的外网检测**。默认仅检查拨号状态。如有专用的蜂窝接口或中继，可在 `%LOCALAPPDATA%\SIM Deck\cellular-check.json` 配置本地源 IPv4 地址和检测域名。示例为 `{"source":"192.0.2.10","host":"example.org"}`，请换成本机实际地址和允许访问的站点。启动、刷新和搜索时，程序使用系统 curl，绑定指定源地址，跳过代理，向站点发送 HTTPS HEAD 请求。搜索最多尝试三次，重拨后最多六次。检测失败时会显示原因（例如连接超时、域名解析失败、本机缺少源地址），并约每 8 秒自动复查一次，恢复后更新提示。收到 HTTP 响应仅表示站点可达，登录状态和服务权限需要在对应应用中确认。程序不会修改 DNS 或路由。

显示名称可以在本机更改。优先使用套餐内的品牌图标，缺少图标时以运营商名称的缩写显示。号码只有在卡片、驱动或运营商提供时才能显示。eUICC 卡片以 EID 尾号区分，套餐详情以 ICCID 尾号区分。

## 设备支持

| Windows 提供的接口 | 可以使用的功能 |
| --- | --- |
| 调制解调器的 AT 串口 | 读取 SIM。提供标准 CCHO/CGLA 或 CSIM 逻辑通道时可管理 SGP.22 eUICC。发现不了通用名称的 AT 端口时可在串口设置中指定 COM 号。 |
| PC/SC 兼容的接触式读卡器 | 尝试读取 ISO 7816 SIM 的卡号和可选号码字段。读卡器和卡都允许逻辑通道时可管理 SGP.22 eUICC。 |
| Windows 蜂窝网络 | 列出系统可读的订户及号码。仅由 Windows 管理的原生 eSIM 使用 Windows 蜂窝网络设置。 |

软件按接口与能力检测，支持情况取决于硬件、驱动、卡片和运营商。已验证的实机组合为 RM500U-CNV 与 9eSIM B1，PC/SC 和其他机型仍需要实机验证。未暴露给应用的独立卡槽不会出现在列表中。单次激活码如果在返回套餐资料前就被运营商拒绝，应用只能说明该码可能已使用或已失效。

扫码图片在本机解码。录入时通过 HTTPS 向激活码里的 SM-DP+ 服务器请求套餐，不上传卡片清单给 SIM Deck。显示名称、端口设置及激活码指纹保存在当前用户的 `LocalAppData\SIM Deck`，实际套餐存储在卡内。

## 从源码运行

需要 64 位 Windows、Python 3.14 及 Tk。把发布包所带的 `lpac.exe` 放在 `engine`，也可在 WSL 中用 CMake 和 x86-64 MinGW 运行 `bash ./build-engine.sh` 重建。[lpac](https://github.com/estkme-group/lpac/tree/v2.3.0) 基于 SGP.22 进行套餐管理，仓库里的构建脚本将上游 stdio 修复回移到了 2.3.0。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe sim_deck.py
```

运行 `build-release.ps1` 可打包 Windows 发行版。源码使用 AGPL-3.0，发布包中的第三方许可证位于 `licenses`。

## English overview

SIM Deck is a Windows desktop manager for physical SIMs and SGP.22 eUICCs. It discovers modem AT ports, PC/SC readers and Windows Mobile Broadband accounts. It lists ordinary SIMs and opens a dedicated profile manager for accessible eUICCs. Import from a camera, an on-screen QR region, or a pasted activation code. Imports check for duplicates and remain disabled until explicitly enabled. Windows-managed eSIMs without a direct card interface are handled by Windows Settings. The current interface is in Chinese.
