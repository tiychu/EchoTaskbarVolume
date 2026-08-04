# EchoTaskbarVolume（任务栏滚轮调音量）

在 Windows 任务栏任意位置滚动鼠标滚轮，即可调节系统音量。单文件、免 Python、对游戏反作弊安全。

## 功能特性

- **任务栏滚轮调音量**：把鼠标移到任务栏（含系统托盘区域）滚动滚轮，即可增减系统主音量。
- **系统级媒体键方案**：通过 `keybd_event` 模拟系统音量媒体键 + `WM_APPCOMMAND` 兜底，由系统音频服务处理，必定移动主音量滑块；与物理音量键等价，不向任何程序注入可见输入，对竞技游戏反作弊安全。
- **图形化设置页**：右键托盘图标 → “设置…”，在浏览器中打开本地设置页，可配置启用开关、排除目录 / 进程、每格步数、热键、开机自启，**保存即生效**。
- **排除机制**：可排除指定游戏 / 程序目录或进程名，避免误触；仅在前台为非排除程序时触发。
- **零第三方依赖**：仅用 Python 标准库（`ctypes` / `http.server` / `winreg` / `webbrowser`），可干净地打包为单文件 exe。

## 使用方法

1. 下载 `EchoTaskbarVolume.exe`（见右侧 **Releases**，或自行按下方步骤编译）。
2. 双击运行，托盘出现图标即生效；在任务栏上滚动滚轮即可调音量。
3. 右键托盘图标可开关、打开设置页、退出。
4. 设置页中可勾选“开机自动启动”。

## 编译（可选）

需要 Python 3.13+（仅标准库，无需安装任何第三方包）：

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name EchoTaskbarVolume EchoTaskbarVolume.pyw
```

生成的 `dist/EchoTaskbarVolume.exe` 即为发行版（单文件、无控制台）。

## 配置

程序首次运行会在同目录生成 `EchoTaskbarVolume.json`，主要字段如下（也可在设置页中修改）：

| 字段 | 说明 |
| --- | --- |
| `enabled_by_default` | 是否启用滚轮调音量 |
| `exclude_dirs` | 排除的目录列表（其下程序前台时不触发） |
| `exclude_processes` | 排除的进程名列表 |
| `max_steps_per_notch` | 每格滚轮调节的步数（默认 3） |
| `hotkey_mod` / `hotkey_key` | 开关热键（默认 `WIN+CTRL` + `V`，被占用时自动回退） |
| `autostart` | 是否开机自启 |

## 说明 / 注意

- 杀毒软件可能误报（全局鼠标钩子 + 模拟系统音量键属正常行为），加入白名单即可。
- 仅支持 Windows 10 / 11。
- 源码与发行版均遵循 MIT 协议开源。

## 开源协议

[MIT License](LICENSE)。
