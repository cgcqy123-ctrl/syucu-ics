# 第三方组件声明

## Chromium

本项目的扫码登录窗口内置 Chromium 浏览器内核（Windows x64 构建）：

- 版本：Chromium 153.0.8010.12
- 来源：Playwright Chromium 构建（Chromium 开源项目）
- 许可证：BSD-style（Chromium 项目）
- 项目主页：https://www.chromium.org/
- 源码：https://chromium.googlesource.com/chromium/src/

Chromium 仅用于在本机打开学校 VPN 登录页并读取登录后的 Cookie，不参与课表解析与 ICS 生成。
