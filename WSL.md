# WSL 运行与恢复

当前主工作目录位于 Ubuntu-22.04 的 /home/dev/projects/MathReview，用户为 dev。仓库根目录的 start-wsl.cmd 供 Windows 双击启动，路径按此机器配置。服务监听 127.0.0.1:7862，默认只用离线演示。Windows 版启动演示.cmd 使用另一个 Python 环境。

从 Windows PowerShell 进入项目

~~~powershell
wsl.exe -d Ubuntu-22.04 -u dev --cd /home/dev/projects/MathReview
~~~

当前环境已经安装完成，在 WSL 内启动

~~~bash
./run-wsl.sh demo
~~~

访问 http://127.0.0.1:7862/ 。第 2 页试批，第 3 页刷新统计。先导出需要的报告再关闭会话。前台运行时使用 Ctrl+C 停止。没有设置开机自启。若首次启动时端口被占用，可用 ZHUPI_GRADIO_PORT=7863 ./run-wsl.sh demo 临时更换端口。

## 新环境复现

在 Ubuntu 22.04、Python 3.10 下解压源码，进入项目目录后执行

~~~bash
sudo apt-get update
sudo apt-get install python3-venv poppler-utils fonts-noto-cjk
python3 -m venv .venv
.venv/bin/python -m pip install -U pip
.venv/bin/pip install -r requirements-wsl.lock
chmod +x run-wsl.sh
./run-wsl.sh demo
~~~

在第二个同目录终端运行

~~~bash
.venv/bin/pip check
.venv/bin/python -m unittest -v
.venv/bin/python verify_wsl.py
~~~

最后一项要求本地演示服务在运行，测试会重新生成样例图表。使用非默认端口时为测试命令设置相同的 ZHUPI_GRADIO_PORT。

## 文件与隐私

迁移时原有输出另存于 data/windows-backup。日常图表位于 data/output，测试会覆盖同名图。当前本机启动的服务日志在 data/wsl.log。不要将日志、数据或 .env 提交到 Git。内存中的旧网页会话无法随源码迁移。

默认演示模式不会请求 OCR 或大模型。只有脱敏数据并确认可使用外部服务后，才在项目根目录配置 .env 和模型接入点，再用 ./run-wsl.sh live 启动。OCR 全文与百度请求凭据已从默认日志中脱敏，但仍不要将该单人版对外提供服务。

## 单独验证百度手写识别

在项目目录执行 `.venv/bin/python ocr_check.py /path/to/sample.png --send`。仅使用已脱敏的 PNG/JPEG 样图。每次将向百度发送一张图，可能消耗额度，识别文字显示在终端。无需豆包，未传 --send 时不会上传。网页默认仍为离线演示。

## DeepSeek 联网版

本机在 .env 中设置 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL，默认模型为 deepseek-flash。有 DeepSeek 密钥时优先选用它；只配置豆包时沿用原接口。图片由百度手写识别处理，文本由所选模型处理。先去除姓名等个人信息，联网请求可能产生费用。

在 WSL 项目目录执行 `./run-wsl.sh live`，打开 http://127.0.0.1:7863 。离线版继续使用 `./run-wsl.sh demo` 和 7862 端口。内置测试集用于离线模式。两个版本共用输出目录，请分别使用并及时导出结果。
