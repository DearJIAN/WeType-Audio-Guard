# WeType Audio Guard 1.2

- 修复电脑睡眠或休眠后，音频工作进程因心跳超时而停止保护的问题。休眠时长不计入心跳超时。
- 工作进程超时或崩溃后，托盘自动重建进程，沿用启用或暂停状态。重新启用保护时会检查 CLI 冲突并等待安全基线。
- 支持在托盘菜单开启或关闭 Windows 登录自动启动。EXE 文件属性可查看版本。

Windows 10 / 11 x64 用户可以先从托盘退出旧版，再用新版覆盖原位置的 `WeTypeAudioGuard.exe`，并双击运行。ZIP 附带使用说明、变更记录及许可证。当前 EXE 未签名。 [Code signing policy](https://github.com/DearJIAN/WeType-Audio-Guard/blob/main/CODE_SIGNING_POLICY.md)
