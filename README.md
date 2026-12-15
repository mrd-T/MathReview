# MathReview · 数学阅卷助手

基于 [Qnh233/zhupiAI](https://github.com/Qnh233/zhupiAI/tree/1aa0f710a2ed8c2301e0b0b7446e7aec9ffc5bb0) 二次开发，保留原作者 HaoNaruto 的 [MIT 许可](LICENSE)。原项目说明见 [UPSTREAM.md](UPSTREAM.md)。本版以本文档为准。

[WSL 启动与恢复](WSL.md) · [项目设计与开发规划](DESIGN.md) · [教师工作台 V2 设计](docs/teacher-v2/MathReview-功能设计V2.md)

## 教师工作台 2.0 Demo（推荐演示入口）

集成了 SQLite 持久化、原卷红笔圈画、采分点改分锁分、现场上传手写卷（百度 OCR + DeepSeek 实时批改 / 离线快演切换）、班级矩阵诊断、CSV 导出与学生个人诊断报告：

```bash
./run-workbench.sh
```

在浏览器打开 http://127.0.0.1:7865 。演示前可点击右上角「重置演示数据」一键恢复干净的 6 人演示班；在「作业收卷」页可直接上传脱敏手写卷图片（PNG/JPG）或文本（TXT）现场演示 AI 分步批改。

## 一键测试

离线模式在第二页选择内置测试集，点击试批。四套专用 TXT 按实际答案计分，见[测试说明](测试集/使用说明.md)。

## 本地体验

Windows 用户可解压后双击「启动演示.cmd」。需要已安装 Python，首次会联网安装依赖。也可以手动运行

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

在浏览器打开 http://127.0.0.1:7860 。只监听本机，适合单人试用。

1. 在第一栏导入 example.json，点击「导入 JSON」并确认题目集。
2. 在第二栏上传 example.txt，开始批改。选择答卷，调整分数并保存，可以统一生成评语、导出 ZIP。
3. 在第三栏刷新班级统计。得分率为每份有效得分占该题满分比例的平均值。缺失、越界分数不参与统计。只在同一套题内比较。

除专用测试集外，离线模式使用上游固定的示例识别和作答。换文件不会得到真实识别结果。示例包含数学和语文题。客观题数学比较由本地 SymPy 执行。关页前请导出，刷新页面可能丢失当前会话。

## 真实模式

复制 .env.example 为 .env，填写百度手写 OCR 密钥，以及 DeepSeek 密钥（默认 deepseek-flash，配置后优先使用）或火山方舟豆包的密钥及模型接入点。用 python app.py 或 ./run-wsl.sh live（监听 7863 端口）启动，检查页面顶部的模式提示。演示启动脚本始终强制离线评分。单独验证 OCR 可运行 python ocr_check.py <样图路径> --send。PDF 输入还需安装 Poppler 并加入 PATH，建议先用单张图片。每位学生单独一个文件。

真实模式会向所配置的服务发送图片或文本，可能产生费用。请先用脱敏样卷，逐题核对公式、图形、分数和评语。不要把 .env、学生答卷或批改记录提交到 Git。请勿直接对公网开放。

## 本版改动与边界

增加班级逐题汇总、离线体验材料、OCR 调用失败中止和数学输入限制。未实现整班合订 PDF 拆卷、原卷圈画、微信小程序或账户隔离。根式推荐写作 sqrt(8)，复杂表达式需人工复核。

运行测试用 python -m unittest，命令行试批用 python main.py --answers-json example.json --input example.txt 。

