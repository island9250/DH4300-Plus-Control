# DH4300 Plus Control

绿联 DH4300 Plus（RK3588 / fnOS）的**原生应用**：用一个网页管住这台 NAS 的灯光、风扇和电源，并把「应用真的在跟硬件打交道」这件事做扎实——单写者独占 sysfs、写后回读、失败退避、停服自动交还内核。

非官方项目，与绿联（UGREEN）无关。

![概览](docs/images/overview.png)

## 功能

**灯光**（12 路 gpio-leds，白/红各 6 路）

- 四种策略：关闭 / 智能 / 自定义 / 常亮；优先级 `off > smart > custom > on`
- 逐灯编辑：颜色、常亮/呼吸/闪烁/读写联动、亮度、周期
- 读写联动按盘位独立计时，空盘位保持熄灭
- 页面上的灯点直接对应真实 sysfs，点击即可点灯测试

**风扇**（pwm-fan，带转速回读）

- 三种策略：内核温控（原厂曲线，零干预）/ 固定 PWM / 自定义温度曲线
- 固定 PWM 四挡预设：超静音 15% / 静音 28% / 均衡 50% / 强劲 90%
- 启动阈值可配：低于 `min_pwm_start`（默认 38 ≈ 15%）直接输出 0，不会出现「写了占空比但风扇不转」的假象
- 温度保护：≥ 75 °C 强制全速，< 70 °C 恢复

**监控与电源**

- SoC 7 路温区 + 硬盘温度（drivetemp，休眠盘不唤醒）、负载、内存、网络、磁盘吞吐
- 硬盘 SMART 只在 `smartctl -n standby` 下探测，不打断休眠
- RTC 定时开机（rtc-hym8563）、关机/重启需一次性令牌确认

![风扇管理](docs/images/fan.png)

## 兼容性

| 项 | 要求 |
|---|---|
| 机型 | UGREEN DH4300 Plus（`ugreen,dh4300-plus`） |
| 系统 | fnOS 1.2.x（ARM64，内核 6.1 / 6.18 实测均通过） |
| 运行时 | fnOS 应用中心统一网关 + 系统自带 Python 3.11，无需额外依赖 |

应用启动时会做机型 `compatible` 精确校验，非本机型只显示「不受支持」，不会写任何硬件节点。

## 安装

1. 从 [Releases](https://github.com/island9250/DH4300-Plus-Control/releases) 下载 `App.Native.DH4300Plus.fpk`；
2. fnOS 应用中心 → 手动安装 → 选择该文件；
3. 安装后从桌面图标进入。默认灯光为「智能」，风扇交还内核温控。

> 首次安装会同步 `/boot/board.json` 的 `model` 与 `led` 字段（供系统脚本使用），原文件会备份为 `board.json.bak`，卸载不删除。

## 目录结构

```
App.Native.DH4300Plus/     应用本体（被打进 FPK）
  app/server/              守护进程、HTTP 服务、硬件访问层
    board/                 板级事实：盘位映射、LED、风扇、温区
    daemon.py              单写者主循环：独占 sysfs，2 s 风扇 / 40 ms 软件 PWM
    dh4300.py              硬件读写原语（含 fan_floor 启动阈值归一）
    service.py             业务路由（CGI 与调试端口共用）
  app/www/                 前端（原生 HTML/CSS/JS，无构建步骤）
  app/ui/                  飞牛网关入口 api.cgi / index.cgi
  cmd/ config/             应用中心安装与生命周期脚本
scripts/                   打包、素材、部署联调、实机验证
tests/                     离线单元测试（假 sysfs 树，不碰硬件）
preview/                   方案阶段的静态界面预览（不接真实设备）
```

## 构建与测试

```bash
# 打包（输出 dist/App.Native.DH4300Plus.fpk）
python scripts/build_fpk.py

# 离线测试：假 sysfs 树，不需要 NAS
python tests/test_offline.py

# 实机联调：需要一台开着 SSH 的同型号设备
export DH4300_NAS_HOST=192.0.2.10
export DH4300_NAS_USER=nas-user
export DH4300_NAS_PASSWORD='...'      # 用密钥登录时可留空
python scripts/deploy_test.py
```

`deploy_test.py` 会部署 FPK、跑完整断言（灯光 / 风扇 / 电源 / 同源校验 / 静态页），收尾把配置恢复出厂。

## 设计要点

- **单写者模型**：守护进程独占 sysfs，HTTP 侧只改配置并 `SIGHUP` 触发重载，避免两边抢写。
- **写后回读**：每次 PWM / 亮度写入都立刻回读比对，不一致就记 WARN 并按退避重试。
- **停服即交还**：切回内核温控或停止服务时恢复 `thermal_zone0` governor，不留禁用状态。
- **不唤醒休眠盘**：温度走 drivetemp、活动率只读 `/proc/diskstats`、SMART 带 `-n standby`，全程不 `open()` 数据盘。
- **网关同源校验**：飞牛 nginx 会把 `Host` 改写成 `localhost` 且不透传 `Sec-Fetch-*`，所以判定以 `Origin` 形态为准，端口不参与比较。

更多实现细节（盘位反序、风扇启动阈值实测、同源判定顺序等）见 `App.Native.DH4300Plus/app/server/board/dh4300-plus.json` 注释与源码。

## 安全与隐私

- 不读取、不记录硬盘序列号与 MAC；诊断包只含温度、转速、配置与最近日志；
- 调试端口默认不监听，仅在显式设置 `DH4300_LOCAL_API=1` 时绑定回环并要求 token；
- 仓库内的示例数据（IP、硬盘型号）均已脱敏。

## License

[MIT](LICENSE)
