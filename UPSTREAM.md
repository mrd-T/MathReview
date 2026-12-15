# 朱批 ZhuPi · 智能作业批改系统（MVP）
 <img src="assets/logo.png" width = "50" height = "50" alt="logo" align=center />

> 基于 [PocketFlow](https://github.com/The-Pocket/PocketFlow) 100 行轻量编排框架的智能作业批改 MVP。
> 全 Python · 零算法研发 · 成熟 API + Prompt 工程 · 异步并发批量。

## 一、特性概览

- **完整流水线**：架构图 9 个节点全部实现，PocketFlow `AsyncFlow` / `AsyncParallelBatchFlow` 串联
- **两阶段交互**：Step 1 准备答案模板（一次性）→ Step 2 批改 N 份学生卷（可重复 / 并发）
- **客观题三级分流**：精确匹配 / SymPy 表达式等价 / rapidfuzz Levenshtein
- **无标准答案 LLM 兜底**：老师不填答案时自动交给 LLM 判分，置信度低自动入 HITL
- **多份并发批改**：`AsyncParallelBatchFlow` + `asyncio.gather`，真实 API 下 5-10x 提速
- **主观题结构化评分**：数学解答步骤拆分 + 作文多维评分，统一输出 JSON
- **学情分析**：Pandas 聚合 + Matplotlib **三图**（错题知识点饼图、题型正确率柱状图、**各学科正确率/得分率**双柱图；按学生卷独立输出文件）
- **错题知识点中文一致性**：主观批改 JSON 要求 `knowledge_tags` 使用简体中文；聚合时英文常见用语映射为中文（`utils/knowledge_tag_cn.py`），减少饼图出现英文标签
- **总体评语加餐**：`prompts/comment.txt` 注入全卷统计 + **主观题按题分块**（题干摘要、亮点、不足、可选知识点）+ **客观题按题分块**（题干摘要、对错、得分），与批改路由一致（主观 / 非主观）
- **Gradio 人工复核**：逐卷「保存当前卷」（仅写会话与学情图，不调评语 LLM）→ 全部完成后「统一生成评语」；避免逐卷长时间阻塞
- **批量批改耗时**：`StudentBatchFlow` 及家庭作业聚合并发会打 **INFO 墙钟日志**；Web 批改完成后在 Tab2 摘要区展示**本次批改总耗时**（秒）
- **批量导出 ZIP**：每生一卷含 `record.json`、`record.md`、学情 PNG（含学科柱图）
- **HITL 复核机制**：低置信度结果自动入队，Gradio 表格「复核」列提示
- **零依赖也能跑**：未配置 API Key 时自动降级到 mock 模式，完整流水线照常端到端跑通

## 二、快速开始

### 1. 安装

```bash
pip install -r requirements.txt
```

> Windows 上若用到 PDF 输入，需要额外安装 [poppler](https://github.com/oschwartz10612/poppler-windows/releases)；
> 演示用 `.txt` / `.png` + 同名 `.txt` mock 文本，无需 poppler 也能跑。

### 2. 配置（可选）

```bash
copy .env.example .env       # Windows
# cp .env.example .env       # Linux/macOS
```

编辑 `.env`，填入百度 OCR 和豆包 API Key。**不填也行** —— 系统会自动走 mock 模式。

### 3. CLI 使用模式

#### 模式 A：单卷一步到位（依赖 sidecar JSON）

```bash
python main.py --input data/samples/sample01.txt --save-json
```

#### 模式 B：两段式（一套答案 + 1 份学生卷）

```bash
python main.py --answers-json data/samples/sample01_answer.json \
               --input data/samples/sample01_student.txt
```

#### 模式 C：批量并发（一套答案 + N 份学生卷）

```bash
python main.py --answers-json data/samples/sample01_answer.json \
               --input data/samples/sample01_student.txt \
               --input data/samples/sample02_student.txt \
               --save-json
```

预期输出：

```
[OCR] 识别完成 (sample01_student.txt)，长度 ...
[Match] 已抽取 5 道题的学生作答
[Router] Q1 客观题 (choice)
...
============================================================
 学生卷 #0 : sample01_student.txt
============================================================
共 5 道题
  [√] Q1 [choice] 5/5  conf=1.0  method=exact
  [√] Q2 [fill_number] 5/5  conf=1.0  method=sympy
  [X] Q3 [fill_text] 0/5  conf=0.5  method=levenshtein
  [√] Q4 [math_solve] 8/10  conf=0.7  method=llm
  [√] Q5 [essay] 38/50  conf=0.7  method=llm

人工复核队列：[3]
总分 56.0 / 75.0    正确率 80%
...

============================================================
 学生卷 #1 : sample02_student.txt
============================================================
（独立批改结果）
```

### 4. Gradio Web Demo

```bash
python app.py
```

浏览器打开 <http://localhost:7860>。两个 Tab：

| Tab | 操作 |
|---|---|
| **1. 准备答案** | 上传题面/答卷 → 点「解析题目」→ 在表格里核对/补全 `standard_answer` 列（**留空将由 LLM 兜底判题**）→ 点「确认题目集」 |
| **2. 批改学生卷** | 上传 1 或 N 份学生卷 →「开始批改（并发）」→ **摘要表 + 批改耗时**、详情表、**三张学情图**；可编辑得分/对错后 **「保存当前卷」** → 全部保存后可 **「全部卷 · 统一生成评语」**；支持 **批量导出 ZIP** |

页头显示当前运行模式（mock / 真实 API），方便确认配置是否生效。

### 5. 跑测试

```bash
pytest -v
```

运行 `pytest` 会自动收集当前仓库内全部用例（含三级分流、Flow、导出、知识点映射等）。

## 三、项目结构

```
zhupiAI/
├── README.md
├── requirements.txt
├── .env.example                # API Key 模板
├── .gitignore
│
├── app.py                      # Gradio 入口（两 Tab + State + 异步）
├── main.py                     # CLI 入口（async + 多 input + answers-json）
├── nodes.py                    # PocketFlow 节点（AsyncNode / Node 混合）
├── flow.py                     # Flow 工厂（setup / grade / batch / homework / legacy）
│
├── utils/
│   ├── config.py               # 环境变量加载 + mock 开关
│   ├── call_llm.py             # 同步 + 异步 LLM 调用 + mock fallback
│   ├── call_ocr.py             # 同步 + 异步 OCR 调用 + mock fallback
│   ├── pdf_loader.py           # PDF/图片统一加载
│   ├── grading.py              # 三级分流 + agrade_with_llm 兜底
│   ├── batch_grade_export.py   # 会话批量导出 ZIP（JSON + Markdown + 学情图）
│   ├── display_labels.py       # 题型/学科等中文展示名
│   └── knowledge_tag_cn.py     # 学情饼图用知识点标签英文→中文映射
│
├── prompts/                    # Prompt 与代码分离
│   ├── parse_question.txt #主用
│   ├── match_student_answer.txt #主用
│   ├── prompt_subjective_dims.txt / prompt_subjective_steps.txt #主用
│   ├── grade_math.txt
│   ├── grade_essay.txt
│   ├── grade_no_standard.txt   # 主用于客观题无标准答案兜底
│   └── comment.txt             # 总体评语（统计 + 主观/客观按题块）
│
├── data/
│   ├── samples/                # sample01_answer + 2 份 student
│   └── output/                 # 学情图、批改 JSON 输出
│
└── tests/
    ├── test_grading.py / test_flow.py / test_batch_export.py / test_knowledge_tag_cn.py / …
```

## 四、流水线设计

### Step 1：准备答案（一次性）

```
上传题面/答卷 → AsyncOCRNode → AsyncParseQuestionNode (mode=setup)
                              ↓
                  Gradio Dataframe 编辑（standard_answer 可留空）
                              ↓
                  确认 → answers_template (gr.State / JSON)
```

### Step 2：批改 N 份学生卷（异步并发）

```
StudentBatchFlow (AsyncParallelBatchFlow)
   ↓ asyncio.gather 并发 N 份学生卷
[per-student AsyncFlow]
   OCRNode → MatchStudentAnswerNode → ParallelGradeQuestionsNode
           （卷内题目 asyncio.gather 并发；按题型路由主观/客观，统一写 grade_results）
                → HITLNode → CommentGenerationNode → KnowledgeTagNode
                         → LearningAnalysisNode → OutputNode
```

| 节点 | 类型 | 职责 |
|---|---|---|
| **OCRNode** | AsyncNode | 图片/PDF → 文本 |
| **ParseQuestionNode** | AsyncNode | OCR 文本 → 题目结构数组（仅 setup 用） |
| **MatchStudentAnswerNode** | AsyncNode | 已知题目集 + 学生 OCR → 按 qid 抽取 student_answer |
| **ParallelGradeQuestionsNode** | AsyncNode | 对题目列表 **并发批改**；按题型调用主观/客观节点，组装 `grade_results` |
| **ObjectiveGradeNode** | AsyncNode | 三级分流（有答案）/ LLM 兜底（无答案） |
| **SubjectiveGradeNode** | AsyncNode | LLM 结构化评分 |
| **HITLNode** | Node | 低置信度入复核队列 |
| **CommentGenerationNode** | AsyncNode | 聚合 `grade_results` 写 `prompts/comment.txt`，**LLM 生成总体评语** |
| **KnowledgeTagNode** | Node | 聚合知识点标签（含中文规范化），错题计数 → 饼图 |
| **LearningAnalysisNode** | Node | Pandas 统计 + **三张学情图**（题型 / 错题知识点 / 学科） |
| **OutputNode** | Node | 聚合 `final_output`；可选单科全流程墙钟日志 |

> 所有 IO 节点（OCR/LLM 调用）改为 `AsyncNode`；CPU 节点保持同步。
> PocketFlow 的 `AsyncFlow._orch_async` 内部 `isinstance` 自动判断，混搭无痛。

## 五、shared 隔离机制（并发安全）

`AsyncParallelBatchFlow` 的所有 sub-flow 共享同一个 `shared` dict，必须按 `student_idx` 隔离写入。`nodes.py` 中的 `_ctx(shared, params)` helper 自动路由：

- **单卷模式**（`params` 无 `student_idx`）：写入 `shared` 顶层（兼容旧测试）
- **批量模式**（`params` 有 `student_idx`）：写入 `shared["batch_results"][idx]`

每份学生卷的学情图按 `student_idx` 命名（如 `knowledge_pie_s0.png`、`type_bar_s0.png`、`subject_bar_s0.png`），避免并发写入覆盖。

## 六、Mock 与真实 API 切换矩阵

| 配置 | OCR | LLM |
|---|---|---|
| 都不填 | sample 同名 txt 文本 | 按 prompt 关键字返回预设 JSON |
| 仅填 `BAIDU_OCR_*` | 真实百度手写识别 | mock |
| 仅填 `DOUBAO_API_KEY` | mock | 真实豆包 |
| 都填 | 真实百度（同步 requests / 异步 httpx） | 真实豆包（同步 requests / 异步 httpx） |
| 设置 `ZHUPI_FORCE_MOCK=1` | 强制 mock | 强制 mock |

## 七、无标准答案 LLM 兜底

老师在 Step 1 的表格里把 `standard_answer` 列留空时：
- `ObjectiveGradeNode` 自动检测到空答案，调用 `agrade_with_llm()` 让 LLM 自行判分
- 输出对齐 `GradeResult`：`method="llm"`，`confidence` 由 LLM 自报（默认 0.5-0.8）
- 自动落入 HITL 阈值（默认 0.7）以下，进入复核队列让老师确认

适用场景：
- 老师赶时间，不想录入答案
- 开放性题目本身没有唯一标准答案
- 临时录入的小测验

## 八、后续优化路径

按方案文档 P1-P5 推进，本 MVP 已为这些扩展点预留好抽象层：

- **P1 · 提升批改质量**：在 `SubjectiveGradeNode` 后挂 `MajorityVoteNode`（同 prompt 调 3 次取多数） + `SupervisorNode`（独立校验扣分逻辑）
- **P2 · RAG 知识库**：`KnowledgeTagNode.prep` 加一步向量检索（豆包 Embedding + sqlite-vec），把 Top-K 大纲喂给 Prompt
- **P3 · 学生记忆**：新增 `StudentMemoryNode`，长期错题记录写入 SQLite，评语节点 prep 时拉取学生历史薄弱点
- **P4 · 模型 A/B 测试**：`utils/call_llm.py` 已暴露同步/异步两套接口，对同一份作业并行生成两套评语，前端给老师投票
- **P5 · 多 Agent 拆分**：按学科拆 Agent（语文/数学/理综），通过 PocketFlow 的 A2A 协议互通

## 九、避坑提示

1. **OCR 与 LLM 都已抽象出同步 + 异步双版本**：开发期完全可以无 Key 推进；演示前再切真实即可
2. **客观题判错 vs HITL**：Levenshtein ratio < `ZHUPI_LEV_LOW`（默认 0.6）才高置信度判错；`[0.6, 0.85)` 区间一律入复核队列，避免误伤
3. **SymPy 单位归一**：当前覆盖长度（mm/cm/dm/m/km）和质量（mg/g/kg/t）；其他维度按 `_LENGTH_UNITS` / `_MASS_UNITS` 模式扩展即可
4. **Matplotlib 中文字体**：默认尝试 `Microsoft YaHei` / `SimHei`；若部署到 Linux Docker 需另装中文字体（饼图标签若出现方框多为缺字库；英文标签可检查 `knowledge_tags` 是否已走中文映射）
5. **Prompt 模板与 `.format()`**：`comment.txt` 等经 Python `str.format` 注入时，LLM 返回的 `{`/`}` 在代码中会做弱化处理；其它模板里 JSON 花括号仍需双写 `{{...}}`；占位符用 `{xxx}`
6. **shared 写入约定**：所有节点必须用 `_ctx(shared, self.params)` 取/写状态，**不要**直接操作 `shared[xxx]`，否则批量并发会互相污染
7. **演示稳定性**：尽量给 `data/samples/*.png` 配同名 `.json`，确保 Parse 阶段稳定，避免 LLM 偶发输出格式漂移

## demo演示
![img.png](assets/img.png)
![img_1.png](assets/img1.png)
![img_2.png](assets/img2.png)
