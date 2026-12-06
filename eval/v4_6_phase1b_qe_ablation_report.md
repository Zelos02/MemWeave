# MemWeave v4.6 Phase 1b 查询扩写消融

Episode 关闭，QE OFF 复用上一轮冻结结果。pytest **670 通过、0 失败、0 跳过**。

## 阶段 A · 100 题检索消融

| 75 道可比标注题 | QE OFF | QE ON | 变化（百分点） |
| --- | ---: | ---: | ---: |
| 精排前召回 | 74.67% | 75.67% | +1.00 |
| 主证据 R@5 | 64.22% | 64.22% | +0.00 |
| 首轮注入命中 | 71.00% | 67.67% | -3.33 |
| 未截断注入命中 | 71.00% | 67.67% | -3.33 |

首轮本地输入均值 1,383.07 → 1,381.78 Token。扩写触发 43/100，实报 5,833 Token，按 100 题均摊 58.33，按触发题均摊 135.65 Token。扩写延迟 P50/P95 为 943.4/1,646.9 ms（43 题）。

| 目标题 | 扩写子查询 | 目标原话 | 精排前目标 OFF → ON | 未截断目标 OFF → ON | 本次新增未截断金证据 |
| --- | --- | --- | --- | --- | --- |
| `conv-26:24` | Melanie destress · Melanie relaxation techniques · Melanie stress relief activities | `D5:4` | — → `D5:4` | — → — | — |
| `conv-26:61` | — | `D11:3` | — → — | — → — | — |
| `conv-26:66` | — | `D16:4` | — → — | — → — | — |
| `conv-26:142` | Melanie Caroline journey through life together · Melanie Caroline relationship life journey description · Melanie and Caroline shared life experiences | `D17:25` | — → — | — → — | — |
| `conv-26:69` | Melanie describes Caroline personality traits · Caroline character description Melanie · Caroline personality characteristics | `D13:16`、`D16:18`、`D7:4` | — → — | — → — | — |
| `conv-41:37` | John veteran events participation · veterans activities John attended · military veteran community events John | `D15:1`、`D15:11` | — → — | — → — | — |
| `conv-41:47` | John exercise routine · John workout activities · John physical training | `D10:1` | — → — | — → — | — |

<details>
<summary>七道目标题中命中的黄金原话</summary>

**`conv-26:24`**

`D5:4`

> [Recorded session date: 1:36 pm on 3 July, 2023; original speaker: Melanie]
> Wow, Caroline! That's great! I just signed up for a pottery class yesterday. It's like therapy for me, letting me express myself and get creative. Have you found any activities that make you feel the same way?
> [Shared image caption: a photo of a person holding a frisbee in their hand]

`D7:22`

> [Recorded session date: 4:33 pm on 12 July, 2023; original speaker: Melanie]
> I've been running farther to de-stress, which has been great for my headspace.

**`conv-26:61`**

`D15:16`

> [Recorded session date: 3:19 pm on 28 August, 2023; original speaker: Melanie]
> "Summer Sounds"- The playing an awesome pop song that got everyone dancing and singing. It was so fun and lively!

**`conv-26:66`**

`D10:12`

> [Recorded session date: 8:56 pm on 20 July, 2023; original speaker: Melanie]
> We always look forward to our family camping trip. We roast marshmallows, tell stories around the campfire and just enjoy each other's company. It's the highlight of our summer!
> [Shared image caption: a photo of a fire pit with a lot of fire and sparks]

**`conv-41:37`**

`D21:22`

> [Recorded session date: 8:43 pm on 3 July, 2023; original speaker: John]
> Yeah, Maria, keep it up! Even small things can mean a lot. I just participated in a marching event for veterans' rights and it was awesome, made me remember how much they sacrifice for us. We need to show our support however we can.
> [Shared image caption: a photo of a badge and a flag on a table]

`D24:1`

> [Recorded session date: 3:34 pm on 17 July, 2023; original speaker: John]
> Hey Maria, last week was really eye-opening. I visited a veteran's hospital and met some amazing people. It made me appreciate what we have and the need to give back.

`D29:4`

> [Recorded session date: 8:06 pm on 9 August, 2023; original speaker: John]
> I set up a 5K charity run in our neighborhood. It was all for a good cause - to help out veterans and their families. We were able to raise some funds! Here's a pic from the day.
> [Shared image caption: a photo of a group of people posing for a picture]

**`conv-41:47`**

`D1:4`

> [Recorded session date: 11:01 am on 17 December, 2022; original speaker: John]
> Woah, Maria, that sounds cool! I'm doing kickboxing and it's giving me so much energy.

`D25:13`

> [Recorded session date: 6:21 pm on 22 July, 2023; original speaker: John]
> Yeah, they offer a a bunch, like yoga, kickboxing, and circuit training. It keeps things interesting!

`D25:17`

> [Recorded session date: 6:21 pm on 22 July, 2023; original speaker: John]
> I've done weight training so far too. It was challenging but peaceful, kinda like yoga.

</details>


### 首轮注入增益

有标注题中无增益。

### 首轮注入退步

- `conv-26:70` 首轮 50.00% → 0.00%，未截断 50.00% → 0.00%，`D17:19`（配对 75 题）。
- `conv-26:85` 首轮 100.00% → 0.00%，未截断 100.00% → 0.00%，`D2:8`（配对 75 题）。
- `conv-41:3` 首轮 50.00% → 0.00%，未截断 50.00% → 0.00%，`D2:1`（配对 75 题）。
- `conv-41:35` 首轮 100.00% → 50.00%，未截断 100.00% → 50.00%，`D18:3`（配对 75 题）。

| 自动续跑门禁 | 结论 |
| --- | --- |
| `injection_at_least_73_percent` | 未通过 |
| `at_least_two_target_gains` | 未通过 |
| `expansion_at_most_150_per_question` | 通过 |

## 阶段 B · 10 题在线验证

阶段 B 未启动。

## 实报账单与保护核验

| 路由 | 新请求 | 实报回执 | 实报 Token |
| --- | ---: | ---: | ---: |
| expansion | 43 | 43 | 5,833 |
| chat | 0 | 0 | 0 |
| judge | 0 | 0 | 0 |
| embedding | 43 | 43 | 732 |
| rerank | 43 | 43 | 147,541 |
| consolidation | 0 | 0 | 0 |

DeepSeek 累计实报 5,833/35,000 Token，计入未确认预留后的累计占用 5,833 Token。整理与原话向量重建均为 0。

| 核验时点 | 初始资产 | v4.5.1 继承清单 | Phase 1 继承清单 | 本轮完整盘点 |
| --- | ---: | ---: | ---: | ---: |
| 运行前 | 187/187 | 342/342 | 366/366 | 377/377 |
| 运行后 | 187/187 | 342/342 | 366/366 | 377/377 |

保护清单 SHA-256 `ce98754981a4e887d9f56a1317751fae9c5d39285125ed7965d9c54f99550755`。

[逐题结果与账单](v4_6_phase1b_qe_ablation.json) · [冻结 QE OFF](v4_6_phase1_ablation.json) · [冻结 v4.5.1 Judge](v4_5_1_locomo100_results.json)
