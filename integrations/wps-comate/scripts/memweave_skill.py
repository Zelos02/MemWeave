"""Portable, offline context ledger. Use a private, trusted directory for the SQLite file."""
import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

MODE = "embedded_fallback"
DEFAULTS = dict(tenant="upc-campus", user="demo-user", project="jinshan-cup-2026", task="campus-demo-1")
CORE_SCENARIOS = ("campus_reimbursement_conflict", "project_collab_implicit_conflict", "campus_missing_prerequisite")
EXTENDED_SCENARIOS = ("academic_paper_evolution", "coding_decision_evolution")
MAX_MISSING_PREREQUISITES = 2
# Portable snapshot of the five official profiles, checked field by field in the contract tests.
PROFILES = {
    "general": {
        "slot_aliases": {},
        "numeric_slots": [],
        "required_slots": {},
        "slot_conflicts": [],
        "recommended_slots": {}
    },
    "academic": {
        "slot_aliases": {},
        "numeric_slots": [],
        "required_slots": {},
        "slot_conflicts": [],
        "recommended_slots": {
            "paper_topic": "当前论文题目",
            "baseline": "已选实验基线",
            "dataset": "已确认的数据集",
            "deadline": "约定截止日期",
            "open_risk": "尚待解决的风险",
            "writing_constraint": "适用于当前论文的写作约束"
        }
    },
    "coding": {
        "slot_aliases": {
            "tech_stack": ["backend_stack", "后端技术栈", "技术栈"]
        },
        "numeric_slots": [],
        "required_slots": {},
        "slot_conflicts": [],
        "recommended_slots": {
            "project_goal": "当前工程目标",
            "tech_stack": "已确认的技术栈",
            "api_spec": "已确认的 API 约定",
            "deadline": "约定截止日期",
            "constraint": "已确定的任务约束",
            "code_style_preference": "跨项目适用的编码协作习惯"
        }
    },
    "campus_service": {
        "slot_aliases": {
            "service_type": ["办理事项", "业务类型", "办事类型", "matter_type"],
            "applicant_identity": ["申请人身份", "身份类型", "人员类别", "identity"],
            "campus": ["所在校区", "校区"],
            "funding_source": ["经费来源", "资金来源", "经费类型"],
            "budget_limit": ["经费预算", "预算上限", "报销上限", "budget"],
            "expense_amount": ["报销金额", "申请金额", "拟报销金额", "支出金额"],
            "submission_channel": ["办理方式", "提交方式", "审批方式"],
            "deadline": ["截止时间", "截止日期", "提交期限"],
            "special_constraint": ["办理约束", "特殊限制", "材料要求"]
        },
        "numeric_slots": ["budget_limit", "expense_amount"],
        "required_slots": {
            "service_type": "您具体要办理哪一项校园业务（如差旅/实验耗材报销、学籍证明、医保备案等）？",
            "applicant_identity": "您的申请人身份口径是本科生、研究生还是在职教职工？不同身份适用流程与审批口径不同。",
            "campus": "您目前在唐岛湾校区还是古镇口校区办理？以便为您匹配对应线下窗口或审批节点。"
        },
        "recommended_slots": {
            "service_type": "当前咨询或办理的校园业务事项（如差旅报销、学籍异动、助学金申请、医保报销）",
            "applicant_identity": "申请人身份口径（如本科生、研究生、在职教职工、博士后）",
            "campus": "所在校区（如唐岛湾校区、古镇口校区）",
            "funding_source": "经费来源或项目类别（如大创经费、导师科研经费、学院专项）",
            "budget_limit": "已批准的经费或报销预算上限（元）",
            "expense_amount": "拟报销或计划支出的金额（元）",
            "submission_channel": "办理渠道（如纯线上审批、线下窗口提交）",
            "deadline": "材料提交或审批截止时间",
            "special_constraint": "特殊办理限制或硬性要求（如必须提交纸质发票原件签字、涉密材料限内网）"
        },
        "slot_conflicts": [
            {
                "kind": "numeric_exceeds",
                "slot_a": "expense_amount",
                "slot_b": "budget_limit",
                "title": "拟报销金额超出预算上限",
                "detail": "当前拟报销/申请金额高于已确认的经费预算上限。",
                "question": "拟报销金额已超过当前经费预算上限，请问是要先调整预算上限、拆分报销项目，还是改为按上限金额申请？"
            },
            {
                "kind": "incompatible_values",
                "slot_a": "submission_channel",
                "values_a": ["纯线上", "全线上", "线上办理", "不跑线下"],
                "slot_b": "special_constraint",
                "values_b": ["纸质原件", "原件签字", "线下盖章", "现场核验", "窗口递交"],
                "title": "办理方式与材料原件约束冲突",
                "detail": "期望采用纯线上办理，但已确认的材料要求包含线下原件签字/盖章约束。",
                "question": "您此前同时要求纯线上办理与纸质原件签字/线下盖章，请问改为线下窗口提交，还是确认该项材料是否允许电子签章替代？"
            }
        ]
    },
    "project_collab": {
        "slot_aliases": {
            "project_name": ["项目名称", "项目代号", "project_code"],
            "project_goal": ["项目目标", "核心目标"],
            "tech_stack": ["技术栈", "技术方案", "部署方案"],
            "budget_limit": ["项目预算", "经费预算", "预算上限", "budget"],
            "planned_cost": ["预计开销", "预计成本", "采购金额"],
            "deadline": ["截止时间", "截止日期", "提交时间"],
            "milestone": ["当前里程碑", "阶段目标"],
            "meeting_mode": ["会议方式", "答辩方式", "评审方式"],
            "member_availability": ["成员行程", "出差安排", "参会状态"],
            "constraint": ["核心约束", "硬约束", "合规约束"],
            "deliverable": ["核心交付物", "交付物"]
        },
        "numeric_slots": ["budget_limit", "planned_cost"],
        "required_slots": {
            "project_goal": "请先确认本阶段的核心项目目标是什么，以便对齐分工与里程碑。",
            "deadline": "请问本阶段交付或评审的明确截止时间是哪一天？"
        },
        "recommended_slots": {
            "project_name": "项目名称或代号",
            "project_goal": "当前核心项目目标",
            "tech_stack": "已确认的技术栈或部署形态",
            "budget_limit": "项目经费预算上限（元）",
            "planned_cost": "当前方案预计开销（元）",
            "deadline": "阶段交付或提交截止时间",
            "milestone": "当前关键里程碑或待办",
            "meeting_mode": "会议或答辩组织方式（线上/线下及地点）",
            "member_availability": "核心成员的行程或参会可用性",
            "constraint": "项目硬性约束（如纯离线、禁止上传涉密数据）",
            "deliverable": "明确要求提交的核心交付物"
        },
        "slot_conflicts": [
            {
                "kind": "numeric_exceeds",
                "slot_a": "planned_cost",
                "slot_b": "budget_limit",
                "title": "预计开销超出项目预算上限",
                "detail": "当前方案预计开销高于已生效的项目经费预算上限。",
                "question": "当前方案预计开销已超出项目预算上限，请问是要申请追加预算，还是调整采购/算力方案压到预算内？"
            },
            {
                "kind": "incompatible_values",
                "slot_a": "meeting_mode",
                "values_a": ["线下", "面对面", "现场", "教室", "会议室"],
                "slot_b": "member_availability",
                "values_b": ["出差", "外地", "北京", "上海", "不在校", "远程", "仅线上"],
                "title": "线下会议安排与成员行程冲突",
                "detail": "已约定线下会议/答辩，但有核心成员同期处于出差或不在校状态。",
                "question": "线下会议安排与核心成员出差/不在校行程冲突，请问改为线上腾讯会议/WPS会议，还是调整会议时间？"
            },
            {
                "kind": "incompatible_values",
                "slot_a": "tech_stack",
                "values_a": ["公网API", "公网 API", "云端模型", "OpenAI", "云端调用"],
                "slot_b": "constraint",
                "values_b": ["纯离线", "断网", "本地部署", "不出内网", "涉密"],
                "title": "技术方案与离线/安全约束冲突",
                "detail": "技术方案包含公网/云端调用，与已确认的纯离线/内网合规约束冲突。",
                "question": "当前技术方案涉及公网/云端调用，与项目纯离线/内网约束冲突，请问改为纯本地模型部署，还是确认已脱敏且允许外网调用？"
            }
        ]
    }
}

DIMS = ("tenant_id", "user_id", "project_id", "task_id")
SCHEMA = (
    """CREATE TABLE turns (
        tenant_id TEXT, user_id TEXT, project_id TEXT, task_id TEXT,
        turn_id TEXT PRIMARY KEY, content TEXT NOT NULL, source_type TEXT NOT NULL,
        created_at TEXT NOT NULL, seq INTEGER NOT NULL,
        UNIQUE (tenant_id, user_id, project_id, task_id, seq))""",
    """CREATE TABLE slot_versions (
        tenant_id TEXT, user_id TEXT, project_id TEXT, task_id TEXT,
        version_id TEXT PRIMARY KEY, slot_key TEXT NOT NULL, value_text TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','superseded')), version_num INTEGER NOT NULL,
        source_turn_id TEXT NOT NULL REFERENCES turns(turn_id), valid_from TEXT NOT NULL, valid_to TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (tenant_id, user_id, project_id, task_id, slot_key, version_num))""",
    "CREATE UNIQUE INDEX live ON slot_versions (tenant_id, user_id, project_id, task_id, slot_key) WHERE status='active'",
    """CREATE TABLE task_meta (
        tenant_id TEXT, user_id TEXT, project_id TEXT, task_id TEXT,
        task_version INTEGER NOT NULL, PRIMARY KEY (tenant_id, user_id, project_id, task_id))""",
    """CREATE TABLE audit_logs (
        tenant_id TEXT, user_id TEXT, project_id TEXT, task_id TEXT,
        action TEXT NOT NULL, expected_version INTEGER, actual_version INTEGER NOT NULL,
        slot_key TEXT, turn_id TEXT NOT NULL REFERENCES turns(turn_id), created_at TEXT NOT NULL)""",
    "CREATE TRIGGER immutable_turns_UPDATE BEFORE UPDATE ON turns BEGIN SELECT RAISE(ABORT,'immutable record'); END",
    "CREATE TRIGGER immutable_turns_DELETE BEFORE DELETE ON turns BEGIN SELECT RAISE(ABORT,'immutable record'); END",
    "CREATE TRIGGER immutable_audit_logs_UPDATE BEFORE UPDATE ON audit_logs BEGIN SELECT RAISE(ABORT,'immutable record'); END",
    "CREATE TRIGGER immutable_audit_logs_DELETE BEFORE DELETE ON audit_logs BEGIN SELECT RAISE(ABORT,'immutable record'); END",
)
QUERIES = {
    "task_meta": (
        "SELECT * FROM task_meta WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=?"
    ),
    "turns_latest": (
        "SELECT * FROM turns WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "ORDER BY seq DESC LIMIT 1"
    ),
    "turns_all": (
        "SELECT * FROM turns WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? ORDER BY seq"
    ),
    "turns_by_id": (
        "SELECT * FROM turns WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? AND turn_id=?"
    ),
    "active_slot": (
        "SELECT * FROM slot_versions WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "AND slot_key=? AND status='active'"
    ),
    "versions_all": (
        "SELECT * FROM slot_versions WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "ORDER BY valid_from, rowid"
    ),
    "versions_by_slot": (
        "SELECT * FROM slot_versions WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "AND slot_key=? ORDER BY valid_from, rowid"
    ),
    "audits_all": (
        "SELECT * FROM audit_logs WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "ORDER BY created_at, rowid"
    ),
    "audits_by_slot": (
        "SELECT * FROM audit_logs WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "AND slot_key=? ORDER BY created_at, rowid"
    ),
    "audits_rejected": (
        "SELECT * FROM audit_logs WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? "
        "AND action='REJECTED_STALE'"
    ),
}
SQL_SUPERSEDE_SLOT = (
    "UPDATE slot_versions SET status='superseded', valid_to=? "
    "WHERE tenant_id=? AND user_id=? AND project_id=? AND task_id=? AND version_id=?"
)
SQL_UPSERT_META = (
    "INSERT INTO task_meta VALUES (?,?,?,?,?) "
    "ON CONFLICT (tenant_id, user_id, project_id, task_id) "
    "DO UPDATE SET task_version=excluded.task_version"
)
APP_ID = 0x4D57434D
SQL_SET_APP_ID = "PRAGMA application_id=1297564493"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class Invalid(ValueError):
    """Only fixed error codes are public."""


def token(value):
    if not value.strip() or value != value.strip() or CONTROL.search(value) or len(value) > 128:
        raise Invalid("invalid_identifier")
    return value


def check_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise Invalid("unsafe_file")
    return True


def local_path(raw):
    drive, rest = os.path.splitdrive(raw)
    if (not raw.strip() or CONTROL.search(raw) or raw.startswith(("\\", "//")) or ":" in rest
            or drive.casefold() == "f:" or (drive and not os.path.isabs(raw))
            or any(part.casefold().startswith(".env") or part == ".." for part in re.split(r"[\\/]", raw))):
        raise Invalid("unsafe_path")
    path = Path(raw).absolute()
    if path.drive.casefold() == "f:" or path.drive.startswith("\\") or not path.name:
        raise Invalid("unsafe_path")
    for part in path.parts[1:]:
        if (part.casefold().startswith(".env") or part.endswith((" ", "."))
                or re.fullmatch(r"(?i)(?:aux|nul|con|prn|com\d|lpt\d)(?:\..*)?", part)):
            raise Invalid("unsafe_path")
    for parent in reversed(path.parents):
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise Invalid("unsafe_path")
    return path


def open_ledger(raw, write):
    path = local_path(raw)
    exists = check_file(path)
    for suffix in ("-wal", "-shm", "-journal"):
        check_file(Path(str(path) + suffix))
    if not exists and write:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        check_file(path)
    if exists and path.stat().st_size:
        with path.open("rb") as stream:
            if stream.read(16) != b"SQLite format 3\x00":
                raise Invalid("not_a_demo_ledger")
    db = sqlite3.connect(path if exists or write else ":memory:", isolation_level=None, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        marker = db.execute("PRAGMA application_id").fetchone()[0]
        if not marker and not db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            for statement in SCHEMA:
                db.execute(statement)
            db.execute(SQL_SET_APP_ID)
        elif marker != APP_ID:
            raise Invalid("not_a_demo_ledger")
        if not write:
            db.execute("PRAGMA query_only=ON")
        return db
    except BaseException:
        db.close()
        raise


def utc(value):
    when = datetime.fromisoformat(value) if value is not None else datetime.now(UTC)
    if when.tzinfo is None:
        raise Invalid("timezone_required")
    return when.astimezone(UTC).isoformat(timespec="microseconds")


def identifier(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:32]


def scope_dict(scope):
    return dict(zip(DIMS, scope, strict=True))


class Ledger:
    def __init__(self, db, scope):
        self.db, self.scope = db, scope

    def query(self, name, *params):
        return [dict(r) for r in self.db.execute(QUERIES[name], (*self.scope, *params))]

    def version(self):
        meta = self.query("task_meta")
        return meta[0]["task_version"] if meta else 0

    def ingest(self, content, slots, when, source_type, expected=None):
        previous = self.query("turns_latest")
        seq = previous[0]["seq"] + 1 if previous else 1
        turn = identifier(self.scope, seq, when, content)
        self.db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?,?,?,?)",
                        (*self.scope, turn, content, source_type, when, seq))
        actual = self.version()

        def audit(action, key):
            self.db.execute("INSERT INTO audit_logs VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (*self.scope, action, expected, actual, key, turn, when))

        result = dict(turn_id=turn, seq=seq, task_version=actual, slot_version=None, superseded_version_id=None)
        if not slots:
            audit("CREATED", None)
            return result
        if expected is not None and expected != actual:
            audit("REJECTED_STALE", next(iter(slots)))
            return dict(result, ok=False, status="REJECTED_STALE", error="version_mismatch",
                        expected_version=expected, actual_version=actual)
        for key, value in slots.items():
            active = self.query("active_slot", key)
            number = 1
            if active:
                old = active[0]
                if when < old["valid_from"]:
                    raise Invalid("out_of_order_version")
                self.db.execute(SQL_SUPERSEDE_SLOT, (when, *self.scope, old["version_id"]))
                audit("SUPERSEDED", key)
                number = old["version_num"] + 1
                result["superseded_version_id"] = old["version_id"]
            vid = identifier(turn, key, number)
            self.db.execute("INSERT INTO slot_versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (*self.scope, vid, key, value, "active", number, turn, when, None, when))
            audit("CREATED", key)
            result.update(slot_version=number, version_id=vid)
        self.db.execute(SQL_UPSERT_META, (*self.scope, actual + 1))
        return dict(result, task_version=actual + 1)

    def history(self, key=None):
        if key is None:
            versions = self.query("versions_all")
            audits = self.query("audits_all")
        else:
            versions = self.query("versions_by_slot", key)
            audits = self.query("audits_by_slot", key)
        return dict(task_version=self.version(), slot_versions=versions, audit_logs=audits)

    def source(self, turn):
        result = self.query("turns_by_id", turn)
        if not result:
            raise Invalid("not_found")
        return result[0]

    def recall(self, query="", as_of=None):
        at = utc(as_of) if as_of is not None else None
        versions = self.query("versions_all")
        if at:
            live = [v for v in versions if v["valid_from"] <= at and (not v["valid_to"] or at < v["valid_to"])]
        else:
            live = [v for v in versions if v["status"] == "active"]
        active = {v["slot_key"]: v["value_text"] for v in live}
        expired = {v["value_text"] for v in versions if v["valid_to"] and (not at or v["valid_to"] <= at)}
        expired.difference_update(active.values())
        obsolete = {v.casefold() for v in expired}

        def safe(fragment):
            folded = fragment.casefold()
            return not any(v in folded for v in obsolete)

        rejected = {r["turn_id"] for r in self.query("audits_rejected")}
        assigned = {v["source_turn_id"] for v in versions}
        visible = {v["source_turn_id"] for v in live}
        sources, turns = {}, []
        for row in self.query("turns_all"):
            tid = row["turn_id"]
            if tid in rejected or (at and row["created_at"] > at) or (tid in assigned and tid not in visible):
                continue
            raw = row["content"]
            # One utterance may still own a different live slot. Quote only intact, safe clauses.
            quotes = [raw]
            if not safe(raw):
                quotes = [c for c in re.split(r"[，。！？；,\n]", raw)
                          if c.strip() and safe(c)]
                if tid not in visible:
                    continue
                if not quotes:
                    quotes = [v["value_text"] for v in live if v["source_turn_id"] == tid
                              and v["value_text"] in raw and safe(v["value_text"])]
            for quote in quotes:
                evidence = dict(source_turn_id=tid, source_content=quote, excerpt=quote != raw)
                sources.setdefault(tid, []).append(evidence)
                if query.casefold() in quote.casefold():
                    turns.append(dict(evidence, turn_id=tid, created_at=row["created_at"]))
        items = []
        for v in live:
            key, value = v["slot_key"], v["value_text"]
            quotes = sources.get(v["source_turn_id"], [])
            if not quotes:
                continue
            evidence = next((e for e in quotes if value in e["source_content"] or not e["excerpt"]), None)
            if evidence is None:
                continue
            # Never expose a future valid_to, supersession flag, or present-day task version.
            items.append(dict(evidence, slot_key=key, value_text=value, version_num=v["version_num"],
                              valid_from=v["valid_from"]))
        return dict(mode="as_of" if at else "current", active_slots=active, items=items, turns=turns)

    def analyze(self, profile_id, query=""):
        profile = PROFILES[profile_id]
        chains = {}
        state = {}
        sources = {}
        for v in self.history()["slot_versions"]:
            key = v["slot_key"]
            chains.setdefault(key, []).append(v)
            if v["status"] == "active":
                state[key] = v["value_text"]
                sources[key] = v["source_turn_id"]

        proposed = extract(query, profile, set(state))
        values = {**state, **proposed}
        conflicts = []
        for rule in profile["slot_conflicts"]:
            a, b = rule["slot_a"], rule["slot_b"]
            if a not in values or b not in values:
                continue
            detail = rule["detail"]
            if rule["kind"] == "numeric_exceeds":
                left, right = amount(values[a]), amount(values[b])
                if left is None or right is None or Decimal(left) <= Decimal(right):
                    continue
                detail += f" {left} > {right} 元。"
            elif not (keyword(values[a], rule["values_a"]) and keyword(values[b], rule["values_b"])):
                continue
            evidence, ids = [], []
            for key in (a, b):
                tid = None if key in proposed else sources[key]
                if tid and tid not in ids:
                    ids.append(tid)
                evidence.append(dict(slot_key=key, source_turn_id=tid,
                                     source_content=self.source(tid)["content"] if tid else query,
                                     origin="turn" if tid else "query"))
            conflicts.append(dict(kind=rule["kind"], title=rule["title"], detail=detail,
                                  question=rule["question"], slot_keys=[a, b],
                                  source_turn_ids=ids, evidence=evidence))
        missing = []
        if not query or re.search(r"[?？]|请问|如何|怎样|怎么|能否|建议|分析|排期|检查|咨询|需要|能不能|是否", query):
            for key, question in profile["required_slots"].items():
                if key not in values:
                    missing.append(dict(kind="missing_prerequisite", slot_key=key, question=question))
                    if len(missing) == MAX_MISSING_PREREQUISITES:
                        break
        return dict(profile_id=profile_id, task_version=self.version(), active_slots=state, query_slots=proposed,
                    version_chains=chains, conflicts=conflicts, missing_prerequisites=missing,
                    summary=dict(conflict_count=len(conflicts), missing_count=len(missing),
                                 evolving_slots=sum(len(c) > 1 for c in chains.values()), semantic_checked=False))


def amount(text):
    match = re.fullmatch(r"\s*[￥¥]?\s*([0-9]+(?:\.[0-9]+)?)\s*(?:元|块)?\s*", text)
    return match[1] if match else None


def keyword(text, words):
    return next((m[0] for word in words if (m := re.search(re.escape(word), text, re.I))), None)


def canonical(key):
    for profile in PROFILES.values():
        for name, aliases in profile["slot_aliases"].items():
            if key in aliases:
                return name
    return token(key)


UPDATE = r"(?:改为|改成|更正为|调整为|修改为|变更为|换成|改用|更新为|定为|是|为|要求|[:：=])"
SIGNALS = {
    "service_type": r"差旅报销|医保报销|报销|学籍|休学|复学|转专业|助学金|奖学金|医保|社保|请假|盖章|证明|退选|选课",
    "applicant_identity": r"本科生|研究生|硕士|博士后|博士|教职工|老师|教师|辅导员",
    "campus": r"(?:唐岛湾|古镇口|青岛|东营)校区",
    "deadline": r"\d{1,2}月\d{1,2}[日号]|\d{4}-\d\d?-\d\d?|月底|年底",
    "project_goal": r"完成.+?(?:原型|系统|报告|论文|平台|功能)",
}


# Recognition hints only. They do not add aliases, defaults or rules to the profiles.
LABELS = {
    "paper_topic": ("论文题目", "论文主题", "研究主题", "题目", "paper title"),
    "baseline": ("实验基线", "基线模型", "基线", "experimental baseline"),
    "dataset": ("实验数据集", "数据集", "data set"),
    "deadline": ("截止日期", "截止时间", "提交期限", "截止日", "截止", "due date"),
    "open_risk": ("待解决风险", "未解决风险", "开放风险", "待解决的风险", "风险", "risk"),
    "writing_constraint": ("写作约束", "写作要求", "写作限制", "writing constraints"),
    "project_goal": ("工程目标", "项目目标", "开发目标", "engineering goal"),
    "tech_stack": ("后端栈", "技术选型", "backend tech stack", "technology stack"),
    "api_spec": ("API 约定", "API 规范", "接口约定", "接口规范", "API specification"),
    "constraint": ("核心约束", "任务约束", "硬约束", "约束", "core constraint"),
    "code_style_preference": ("编码风格", "代码风格", "编码协作习惯", "code style"),
}
ASSIGN = rf"(?:改成了|{UPDATE}|先用|使用|采用|选用|用|确认(?:为)?|确定为|设为|is\b|(?:changed?|updated?) to\b)"


def labeled_slots(text, profile):
    labels = {}
    for key, description in profile["recommended_slots"].items():
        for label in (key, description, *profile["slot_aliases"].get(key, ()), *LABELS.get(key, ())):
            labels[label] = key
    if not labels:
        return {}
    names = {re.sub(r"[-_ ]", "", label.casefold()): key for label, key in labels.items()}
    pattern = "|".join(re.escape(label).replace("_", "[-_ ]").replace(r"\ ", "[-_ ]?")
                       for label in sorted(labels, key=len, reverse=True))
    # An update may repeat the previous value. Only capture the replacement.
    assignment = rf"(?:{ASSIGN}|(?:从|由).+?(?:改为|换成|改用|调整为|变更为)|from\s+.+?\s+to\b)"
    rule = re.compile(rf"(?<![a-z0-9_-])({pattern})\s*{assignment}\s*(.+)", re.I)
    found = {}
    for clause in re.split(r"[，。；,;\n]|(?<=[?!！？])|(?<=\.)\s+", text):
        if clause.rstrip().endswith(("?", "？")):
            continue
        if match := rule.search(clause):
            key = names[re.sub(r"[-_ ]", "", match[1].casefold())]
            value = match[2].strip().removesuffix(".").strip()
            if value and value not in {"什么", "多少", "哪天", "什么时间", "哪个"}:
                found[key] = value
    return found


def extract(text, profile, existing, *, seeding=False):
    if not profile["slot_conflicts"] and not profile["required_slots"]:
        return labeled_slots(text, profile)
    found = {}
    for key, names in profile["slot_aliases"].items():
        pattern = "|".join(map(re.escape, [key, *names]))
        for match in re.finditer(rf"(?:{pattern})\s*{UPDATE}\s*([^，。！？；,;?!\n]+)", text, re.I):
            value = match[1].strip()
            if key in profile["numeric_slots"]:
                value = amount(value)
            if value:
                found[key] = value
    for key in profile["required_slots"]:
        if key not in existing and key not in found and (m := re.search(SIGNALS[key], text)):
            found[key] = m[0]
    for rule in profile["slot_conflicts"]:
        if rule["kind"] == "numeric_exceeds":
            if rule["slot_b"] not in found and re.search(r"报销|采购|购买|买|花费|支出|开销|费用|申请|总价|预计", text):
                if m := re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(元|块)", text):
                    found.setdefault(rule["slot_a"], m[1])
        else:
            for side in ("a", "b"):
                key = rule["slot_" + side]
                if seeding and key in existing:
                    continue
                if value := keyword(text, rule["values_" + side]):
                    found.setdefault(key, value)
    return found


def demo(db, scope, selected):
    base = Path(__file__).absolute().parents[1]
    sample = base / "references/sample_campus_data.json"
    if not os.path.lexists(sample.parent) or not check_file(local_path(str(sample))):
        sample = base / "sample_campus_data.json"
    if not check_file(local_path(str(sample))):
        raise Invalid("missing_sample")
    data = json.loads(sample.read_bytes())
    cases = data["scenarios"]
    if tuple(case["id"] for case in cases) != CORE_SCENARIOS:
        raise Invalid("invalid_sample")
    if selected == "all-extended" or selected in EXTENDED_SCENARIOS:
        extra = data["generalization_scenarios"]
        if (tuple(c["id"] for c in extra) != EXTENDED_SCENARIOS
                or [c["profile_id"] for c in extra] != ["academic", "coding"]):
            raise Invalid("invalid_sample")
        cases = [*cases, *extra]
    results = []
    for case in cases:
        if selected not in ("all", "all-extended", case["id"]):
            continue
        task = (*scope[:3], "demo-" + case["id"])
        ledger = Ledger(db, task)
        profile_id = case["profile_id"]
        turns = ledger.query("turns_all")
        if turns:
            if ([t["content"] for t in turns] != case["turns"]
                    or any(t["source_type"] != "demo" for t in turns)):
                raise Invalid("demo_task_in_use")
        else:
            known = set()
            for index, content in enumerate(case["turns"]):
                stamp = (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index)).isoformat(timespec="microseconds")
                slots = extract(content, PROFILES[profile_id], known, seeding=True)
                ledger.ingest(content, slots, stamp, "demo")
                known.update(slots)
            turns = ledger.query("turns_all")
        results.append(dict(id=case["id"], scope=scope_dict(task), title=case["title"], turns=turns,
                            **ledger.analyze(profile_id)))
    return dict(scenarios=results)


class Parser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        super().__init__(add_help=False, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise Invalid("invalid_arguments")


def arguments(argv):
    common = Parser()
    defaults = dict(DEFAULTS, db=".memweave_skill.sqlite3")
    for key in defaults:
        common.add_argument("--" + key, default=argparse.SUPPRESS)
    parser = Parser(parents=[common])
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name):
        return commands.add_parser(name, parents=[common])

    command("init-demo").add_argument(
        "--scenario", choices=("all", "all-extended", *CORE_SCENARIOS, *EXTENDED_SCENARIOS), default="all"
    )
    ingest = command("ingest")
    ingest.add_argument("--content", required=True)
    ingest.add_argument("--slot")
    ingest.add_argument("--value")
    ingest.add_argument("--expected-version", type=int)
    ingest.add_argument("--source-type", default="user")
    ingest.add_argument("--timestamp")
    recall = command("recall")
    recall.add_argument("--query", default="")
    recall.add_argument("--as-of")
    analyze = command("analyze")
    analyze.add_argument("--profile", choices=PROFILES, default="campus_service")
    analyze.add_argument("--query", default="")
    command("history").add_argument("--slot")
    command("source").add_argument("--turn-id", required=True)
    return parser.parse_args(argv, namespace=argparse.Namespace(**defaults))


def execute(args):
    scope = tuple(token(getattr(args, key)) for key in DEFAULTS)
    cmd = args.command
    if cmd == "ingest":
        if (not args.content.strip() or (args.value is not None and not args.value.strip())
                or (args.slot is None and (args.value is not None or args.expected_version is not None))
                or (args.expected_version is not None and not 0 <= args.expected_version < 2**63)):
            raise Invalid("invalid_ingest")
        slots = {} if args.slot is None else {canonical(args.slot): args.value or args.content}
        source_type = token(args.source_type)
        if source_type == "demo":
            raise Invalid("reserved_source")
    with closing(open_ledger(args.db, cmd in {"init-demo", "ingest"})) as db, db:
        ledger = Ledger(db, scope)
        if cmd == "init-demo":
            result = demo(db, scope, args.scenario)
        elif cmd == "ingest":
            result = ledger.ingest(args.content, slots, utc(args.timestamp), source_type, args.expected_version)
        elif cmd == "recall":
            result = ledger.recall(args.query, args.as_of)
        elif cmd == "analyze":
            result = ledger.analyze(args.profile, args.query)
        elif cmd == "history":
            result = ledger.history(canonical(args.slot) if args.slot is not None else None)
        else:
            result = ledger.source(args.turn_id)
        return {"ok": True, "scope": scope_dict(scope), **result}


def main(argv=None):
    try:
        response = execute(arguments(argv))
    except Invalid as exc:
        response = dict(ok=False, error=str(exc))
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, OverflowError, RuntimeError):
        response = dict(ok=False, error="invalid_input_or_storage")
    response["engine_mode"] = MODE
    sys.stdout.buffer.write((json.dumps(response, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    return 0 if response["ok"] else 2 if response.get("status") == "REJECTED_STALE" else 1


if __name__ == "__main__":
    sys.exit(main())
