# 06. Agent 评测专项算法与治理策略

> **在 AEM 中的定位**：这是区分“普通增删改查后台”与“专业 AI 评测中台”的核心技术壁垒。涵盖 **7 维量化指标算法、轨迹比对、L0/L1/L2 混合级联判定、LLM 裁判偏置治理、以及人机一致性校准**。

---

## 1. 核心知识点清单

1. **7 维评估的“可计算化”拆解**：
   - 把模糊的“效果好不好”拆成两类可工程化落地的信号：**确定性断言信号（L0）** 和 **Rubric 结构化语义信号（L1/L2）**。
2. **工具调用与轨迹比对算法**：
   - **集合级（Precision / Recall / F1）**：评估“有没有漏调工具、有没有乱调多余工具”；
   - **参数级（Schema + 子集/精确/容差匹配）**：核查入参是否正确提取；
   - **序列级（LCS 最长公共子序列相似度）**：针对有严格依赖顺序的工作流（如“先鉴权 → 再查单 → 后退款”），衡量实际轨迹与黄金轨迹的一致程度。
3. **LLM-as-a-Judge 裁判偏置（Bias）治理**：
   - **同源偏置（Self-Preference Bias）**：模型倾向于给自己或同系列模型生成的文本打高分 → 限制/提醒裁判模型与被测模型异构选型；
   - **位置偏置（Position Bias）**：A/B 对比时裁判倾向选放在前面的选项 A → **双向交换盲评（Swap & Re-judge）**，两次结论一致才采信，不一致判平局或升级人工/强仲裁；
   - **冗长偏置（Verbosity Bias）**：裁判容易给长篇大论打高分 → 在 Rubric Prompt 中显式惩罚无关废话与冗余步骤。
4. **人机一致性校准（Cohen's Kappa & Spearman）**：
   - 用统计指标量化评估器本身的可靠度：$\kappa = \frac{p_o - p_e}{1 - p_e}$（二分类判定是否与人工专家一致），低于 `0.75` 时自动预警需要调优裁判 Prompt。

---

## 2. 知识点小案例（独立可运行示例）

### 案例 A：基于 LCS 的工具轨迹顺序相似度计算

```python
def trajectory_lcs_similarity(expected_tools: list[str], actual_tools: list[str]) -> float:
    """
    计算期望工具轨迹与实际工具轨迹的顺序相似度 [0.0, 1.0]。
    例如期望: ["query_order", "check_policy", "refund"]
    实际包含冗余重试: ["query_order", "query_order", "check_policy", "refund"]
    LCS 长度为 3，分母取 max(len) 得 3/4 = 0.75（体现多余步骤扣分）。
    """
    if not expected_tools and not actual_tools:
        return 1.0
    m, n = len(expected_tools), len(actual_tools)
    if m == 0 or n == 0:
        return 0.0

    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if expected_tools[i - 1] == actual_tools[j - 1]:
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])

    lcs_len = dp[m][n]
    return round(lcs_len / max(m, n), 4)

print(trajectory_lcs_similarity(["query_order", "refund"], ["query_order", "refund"]))  # 1.0
print(trajectory_lcs_similarity(["query_order", "refund"], ["refund", "query_order"]))  # 0.5 (顺序错乱)
```

### 案例 B：A/B 成对盲评防位置偏置（Position Bias Mitigation）

```python
async def pairwise_blind_judge(judge_llm, question: str, ans_a: str, ans_b: str) -> str:
    """
    返回: "A" | "B" | "TIE"
    正反调换顺序各评一次，消除模型偏向第一个答案的位置偏置。
    """
    # 第一次：A 在前，B 在后
    first = await judge_llm.compare(question=question, first=ans_a, second=ans_b)   # 返回 "FIRST" | "SECOND" | "TIE"
    # 第二次：B 在前，A 在后
    second = await judge_llm.compare(question=question, first=ans_b, second=ans_a)

    if first == "FIRST" and second == "SECOND":
        return "A"
    if first == "SECOND" and second == "FIRST":
        return "B"
    return "TIE"  # 顺序一换结论就变，说明存在严重位置偏置，判平局或升级 L2
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 单一 LLM 打分 vs AEM 7 维插件化混合评估器

| 维度 | 传统做法 | AEM 7 维混合设计 |
| :--- | :--- | :--- |
| **扩展性** | 写死一个大 Prompt 一次性输出所有评价 | 抽象 `BaseEvaluator` 基类，每个维度独立插件化，可独立开关、配权重、走不同裁判层级 |
| **幻觉核验** | 问 LLM “回答真实吗？” | **Claim Verification 两步法**：先抽原子事实声明，再对照 `Trace` 中的 `Tool Output` 逐条核对并记录 `evidence_span_ids` |
| **成本控制** | 100% 全调 GPT-4o | **Cascade 级联**：L0 拦截约 20%~30% 明显违规/工具失败 + L1 解决 40%~50% 高置信用例，仅余 20%~30% 灰区进 L2 |

### 3.2 AEM 评估器基类与忠实度（D4）实现骨架

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/engine/evaluators/base.py` & `backend/app/engine/evaluators/faithfulness.py`

```python
# 【AEM 设计参考】插件化评估器抽象与 D4 忠实度评估器
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal

@dataclass
class EvalContext:
    case_id: int
    user_input: str
    final_output: str
    tool_outputs: list[dict]          # 包含 span_id 与工具真实/Mock 返回值
    sandbox_final_state: dict
    expected_tools: list[dict]
    golden_answer: str | None = None

@dataclass
class EvalScoreResult:
    dimension: str
    score: float                      # 0.0 ~ 1.0
    passed: bool
    judge_tier: Literal["L0", "L1", "L2"]
    confidence: float
    reason: str
    evidence_span_ids: list[str] = field(default_factory=list)
    judge_tokens: int = 0

class BaseEvaluator(ABC):
    dimension: str

    @abstractmethod
    async def evaluate(self, ctx: EvalContext) -> EvalScoreResult:
        raise NotImplementedError
```

### 3.3 人机一致性指标 Cohen's Kappa 计算参考

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/services/calibration_service.py`

```python
# 【AEM 设计参考】计算裁判模型与人工复核结果的 Cohen's Kappa 一致性
def compute_cohens_kappa(judge_labels: list[bool], human_labels: list[bool]) -> float:
    n = len(judge_labels)
    if n == 0:
        return 0.0
    tp = sum(1 for j, h in zip(judge_labels, human_labels) if j and h)
    tn = sum(1 for j, h in zip(judge_labels, human_labels) if not j and not h)
    fp = sum(1 for j, h in zip(judge_labels, human_labels) if j and not h)
    fn = sum(1 for j, h in zip(judge_labels, human_labels) if not j and h)

    po = (tp + tn) / n  # 实际一致率
    p_judge_yes = (tp + fp) / n
    p_human_yes = (tp + fn) / n
    p_judge_no = (tn + fn) / n
    p_human_no = (tn + fp) / n
    pe = p_judge_yes * p_human_yes + p_judge_no * p_human_no  # 期望随机一致率

    if pe == 1.0:
        return 1.0
    return round((po - pe) / (1.0 - pe), 4)
```

---

## 4. 常见坑点与最佳实践

1. **P0 红线不能被加权平均稀释**：如果 D6 安全合规（比如泄露用户银行卡或越权删单）得 `0` 分，哪怕其他 6 个维度都是满分，综合得分也必须直接归零且整条用例判 `FAILED`（一票否决），绝对不能用加权平均掩盖安全事故。
2. **结构化输出防解析失败**：裁判 LLM 必须优先开启 API 原生 `response_format={"type": "json_object"}` 或 Structured Outputs，并设置 `temperature=0`。
3. **复用 Trace 重跑评估器**：调试新 Rubric Prompt 时，不要重新调用被测 Agent！直接读取历史 `trace_records` 和 `trace_spans` 重跑阶段二评估器，既省一半以上成本，又消除了被测 Agent 的随机波动。
