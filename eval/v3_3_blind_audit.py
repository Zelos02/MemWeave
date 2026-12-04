"""Export frozen dispute and scorer-disagreement answers without strategy labels."""

import argparse
import json
import random
import re
from pathlib import Path

from .benchmark_data import load_questions


DATASETS = {"locomo": "locomo10.json", "longmemeval": "longmemeval_s_cleaned.json"}
# Resolve the annotated turn's reference to "the event" with the earlier dated turn.
LINKED_CONTEXT = {("locomo", "conv-26:83"): ("D2:1",)}
INTERNAL_ID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)


def selected_cases(report_dir, dataset):
    path = report_dir / f"phase4_{dataset}_live_v3_2.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    return {case["question_id"]: case for case in report["cases"]
            if case["disputed_reference"] or (case["results"]["MemWeave"]["judge_correct"] is True
                                            and case["results"]["MemWeave"]["rule_correct"] is False)}


def evidence_snippets(question):
    if question.evidence_unit != "turn":
        raise ValueError(f"Review needs turn-level evidence for {question.ref}")
    requested = set(question.evidence).union(LINKED_CONTEXT.get((question.benchmark, question.ref), ()))
    evidence = []
    for session in question.sessions:
        for turn in session.messages:
            if turn.ref in requested:
                evidence.append({"recorded_at": session.date, "speaker": turn.speaker, "text": turn.text})
                requested.remove(turn.ref)
    if requested:
        raise ValueError(f"Missing public evidence for {question.ref}: {sorted(requested)}")
    return evidence


def blind_packet(data_dir, report_dir):
    inputs = []
    for dataset, filename in DATASETS.items():
        selected = selected_cases(report_dir, dataset)
        for question in load_questions(data_dir / filename, dataset):
            if question.ref not in selected:
                continue
            case = selected.pop(question.ref)
            if (case["question"], str(case["answer"]), tuple(case["evidence_ids"])) != (
                question.text, str(question.answer), question.evidence,
            ):
                raise ValueError(f"Public dataset differs from frozen case {question.ref}")
            answers = []
            known = set()
            for _, result in sorted(case["results"].items()):
                if "skipped" in result:
                    continue
                text = INTERNAL_ID.sub("[引用轮次编号已匿名]", result["hypothesis"].strip())
                key = " ".join(text.split())
                if key and key not in known:
                    answers.append(text)
                    known.add(key)
            inputs.append((question.text, evidence_snippets(question), answers))
            if not selected:
                break
        if selected:
            raise ValueError(f"Public data missing selected {dataset} questions: {sorted(selected)}")
    if len(inputs) != 7:
        raise ValueError(f"Expected the frozen seven audit questions, got {len(inputs)}")

    rng = random.Random(20261203)
    rng.shuffle(inputs)
    cases = []
    for index, (question, evidence, answers) in enumerate(inputs, start=1):
        rng.shuffle(answers)
        cases.append({
            "id": f"Q{index:02}", "question": question, "evidence": evidence,
            "answers": [{"id": f"A{index:02}-{rng.getrandbits(24):06x}", "text": text} for text in answers],
        })
    return {
        "review_instructions": (
            "逐条独立判断匿名答复是否覆盖题意并有原文依据，指出支持或冲突的原文。区分已陈述事实、"
            "合理推断与证据不足，并列出缺答项。时间题结合说话时间核算。给出判断后锁定结果，再与原评分对照，"
            "区分规则过窄、覆盖不全与参考争议。证据片段只覆盖公开标注及必要上下文。"
        ),
        "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/benchmarks"))
    parser.add_argument("--report-dir", type=Path, default=Path("eval"))
    parser.add_argument("--output", type=Path, default=Path("eval/v3_3_blind_audit.json"))
    options = parser.parse_args()
    packet = blind_packet(options.data_dir, options.report_dir)
    options.output.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Blind audit: {len(packet['cases'])} cases, {sum(len(case['answers']) for case in packet['cases'])} answers")


if __name__ == "__main__":
    main()
