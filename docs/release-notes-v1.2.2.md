# WeType Audio Guard 1.2.2

- 对腾讯会议，修复在 Guard 检测到听写前一瞬被静音时漏恢复的问题。恢复要求已知会话最近未静音，以及靠近听写开始的无标记静音事件。
- 保留 Windows 音量混合器等带标记的静音。事件缺失或过期时保留静音。Windows 的事件标记由调用程序提供，其他软件触发的无标记静音可能无法区分。

Windows 10 / 11 x64 用户可以先退出旧版托盘，再覆盖原位置的 `WeTypeAudioGuard.exe` 并运行。ZIP 包含 EXE、使用说明和许可证。当前 EXE 未签名。 [Code signing policy](https://github.com/DearJIAN/WeType-Audio-Guard/blob/main/CODE_SIGNING_POLICY.md)
