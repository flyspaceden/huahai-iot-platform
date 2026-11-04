"""公司模板的有界参考计算。只解释白名单AST，不执行Python代码或改动业务数量账。"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext
from functools import lru_cache

ENGINE_VERSION = "reference-decimal-v1"
MAX_VALUE = Decimal("1e18")
MAX_FORMULAS = 20
MAX_SOURCES = 200
FUNCTIONS = {"min", "max", "abs", "round"}
NUMBER = re.compile(r"^-?(?:0|[1-9]\d{0,17})(?:\.\d{1,12})?$")
NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
SOURCE_KEYS = {
    "SOURCE_AGE_DAYS": "age_days",
    "SOURCE_INITIAL_COUNT": "initial_count",
    "SOURCE_INITIAL_WEIGHT_KG": "initial_weight_kg",
}


class FormulaError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def numeric(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise FormulaError("FORMULA_INPUT_INVALID", "输入须为有界十进制数")
    if not isinstance(value, Decimal) and not NUMBER.fullmatch(str(value)):
        raise FormulaError("FORMULA_INPUT_INVALID", "输入最多18位整数、12位小数，不接受无穷值或科学记号")
    try:
        number = Decimal(value)
    except DecimalException as exc:
        raise FormulaError("FORMULA_INPUT_INVALID", "输入不是有效十进制数") from exc
    if not number.is_finite() or abs(number) > MAX_VALUE:
        raise FormulaError("FORMULA_RANGE_EXCEEDED", "参考值超出允许数值范围")
    return number


def bounded(value):
    if not value.is_finite() or abs(value) > MAX_VALUE:
        raise FormulaError("FORMULA_RANGE_EXCEEDED", "计算超出允许数值范围")
    return value


def decimal_text(value, precision):
    result = bounded(value).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
    return format(abs(result) if result == 0 else result, "f")


@dataclass(frozen=True)
class Program:
    expression: str
    tree: ast.Expression
    names: frozenset[str]


@lru_cache(maxsize=512)
def compile_expression(expression, names):
    if not isinstance(expression, str) or not 1 <= len(expression) <= 1024:
        raise FormulaError("FORMULA_EXPRESSION_INVALID", "公式须为1到1024字符")
    if len(names) > 32 or any(not NAME.fullmatch(name) or name in FUNCTIONS for name in names):
        raise FormulaError("FORMULA_INPUT_INVALID", "变量名称不合法或与内置函数冲突")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise FormulaError("FORMULA_SYNTAX_INVALID", "公式语法不合法；条件写作 a if 条件 else b") from exc
    if sum(1 for _ in ast.walk(tree)) > 200:
        raise FormulaError("FORMULA_COMPLEXITY_EXCEEDED", "公式节点超过上限")

    def inspect(node, depth=0):
        if depth > 24:
            raise FormulaError("FORMULA_COMPLEXITY_EXCEEDED", "公式嵌套超过上限")

        def child(item):
            return inspect(item, depth + 1)

        if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
            token = ast.get_source_segment(expression, node)
            if (
                not token
                or len(token) > 40
                or not re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?", token)
            ):
                raise FormulaError("FORMULA_LITERAL_INVALID", "仅允许有界十进制常量")
            bounded(Decimal(token))
            return "NUMBER"
        if isinstance(node, ast.Name):
            if node.id not in names:
                raise FormulaError("FORMULA_UNKNOWN_INPUT", "公式使用了未声明变量: " + node.id)
            return "NUMBER"
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            if child(node.left) != "NUMBER" or child(node.right) != "NUMBER":
                raise FormulaError("FORMULA_TYPE_MISMATCH", "四则运算仅接受数值")
            return "NUMBER"
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
            expected = "BOOLEAN" if isinstance(node.op, ast.Not) else "NUMBER"
            if child(node.operand) != expected:
                raise FormulaError("FORMULA_TYPE_MISMATCH", "一元运算类型不匹配")
            return expected
        if isinstance(node, ast.Compare) and all(
            isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq)) for op in node.ops
        ):
            if any(child(item) != "NUMBER" for item in [node.left, *node.comparators]):
                raise FormulaError("FORMULA_TYPE_MISMATCH", "比较仅接受数值")
            return "BOOLEAN"
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            if any(child(item) != "BOOLEAN" for item in node.values):
                raise FormulaError("FORMULA_TYPE_MISMATCH", "逻辑条件须由比较组成")
            return "BOOLEAN"
        if isinstance(node, ast.IfExp):
            if (
                child(node.test) != "BOOLEAN"
                or child(node.body) != "NUMBER"
                or child(node.orelse) != "NUMBER"
            ):
                raise FormulaError("FORMULA_TYPE_MISMATCH", "条件须为比较，两侧结果须为数值")
            return "NUMBER"
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FUNCTIONS
            and not node.keywords
        ):
            name, count = node.func.id, len(node.args)
            if (
                (name in {"min", "max"} and not 2 <= count <= 16)
                or (name == "abs" and count != 1)
                or (name == "round" and count not in {1, 2})
            ):
                raise FormulaError("FORMULA_ARGUMENT_INVALID", "内置函数参数数量不合法")
            if any(child(arg) != "NUMBER" for arg in node.args):
                raise FormulaError("FORMULA_TYPE_MISMATCH", "函数参数须为数值")
            if (
                name == "round"
                and count == 2
                and not (
                    isinstance(node.args[1], ast.Constant)
                    and type(node.args[1].value) is int
                    and 0 <= node.args[1].value <= 6
                )
            ):
                raise FormulaError("FORMULA_ARGUMENT_INVALID", "round精度须为0到6的整数常量")
            return "NUMBER"
        raise FormulaError("FORMULA_OPERATION_FORBIDDEN", "公式包含未允许的操作")

    if inspect(tree.body) != "NUMBER":
        raise FormulaError("FORMULA_TYPE_MISMATCH", "公式最终结果须为数值，比较可用于条件选择")
    return Program(expression, tree, frozenset(names))


def evaluate(program, inputs, precision=3):
    values = {
        name: numeric(inputs[name]) for name in program.names if name in inputs and inputs[name] is not None
    }
    if set(values) != program.names:
        raise FormulaError("FORMULA_INPUT_MISSING", "公式输入尚未齐全")
    steps = 0

    def visit(node):
        nonlocal steps
        steps += 1
        if steps > 1000:
            raise FormulaError("FORMULA_COMPLEXITY_EXCEEDED", "计算步骤超出上限")
        if isinstance(node, ast.Constant):
            return Decimal(ast.get_source_segment(program.expression, node))
        if isinstance(node, ast.Name):
            return values[node.id]
        if isinstance(node, ast.BinOp):
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Div) and right == 0:
                raise FormulaError("FORMULA_DIVISION_BY_ZERO", "分母不能为零")
            result = (
                left + right
                if isinstance(node.op, ast.Add)
                else left - right
                if isinstance(node.op, ast.Sub)
                else left * right
                if isinstance(node.op, ast.Mult)
                else left / right
            )
            return bounded(result)
        if isinstance(node, ast.UnaryOp):
            value = visit(node.operand)
            return (
                not value
                if isinstance(node.op, ast.Not)
                else -value
                if isinstance(node.op, ast.USub)
                else value
            )
        if isinstance(node, ast.Compare):
            left = visit(node.left)
            for op, item in zip(node.ops, node.comparators, strict=True):
                right = visit(item)
                matched = (
                    left < right
                    if isinstance(op, ast.Lt)
                    else left <= right
                    if isinstance(op, ast.LtE)
                    else left > right
                    if isinstance(op, ast.Gt)
                    else left >= right
                    if isinstance(op, ast.GtE)
                    else left == right
                    if isinstance(op, ast.Eq)
                    else left != right
                )
                if not matched:
                    return False
                left = right
            return True
        if isinstance(node, ast.BoolOp):
            return (
                all(visit(item) for item in node.values)
                if isinstance(node.op, ast.And)
                else any(visit(item) for item in node.values)
            )
        if isinstance(node, ast.IfExp):
            return visit(node.body if visit(node.test) else node.orelse)
        if isinstance(node, ast.Call):
            args = [visit(item) for item in node.args]
            name = node.func.id
            if name == "min":
                return min(args)
            if name == "max":
                return max(args)
            if name == "abs":
                return abs(args[0])
            return args[0].quantize(
                Decimal(1).scaleb(-int(args[1] if len(args) == 2 else 0)), rounding=ROUND_HALF_UP
            )
        raise FormulaError("FORMULA_OPERATION_FORBIDDEN", "未允许的计算操作")

    try:
        with localcontext() as context:
            context.prec = 48
            return decimal_text(visit(program.tree.body), precision)
    except DecimalException as exc:
        raise FormulaError("FORMULA_RANGE_EXCEEDED", "参考计算超出数值范围") from exc


def nominal_unit_errors(field, fields, program):
    aliases = {"公斤": "kg", "千克": "kg", "克": "g", "天": "day", "日": "day", "d": "day"}
    units = {
        item["name"]: aliases.get(
            fields[item["field_key"]].get("unit"), fields[item["field_key"]].get("unit")
        )
        if item["source"] == "EXTRA_VALUE"
        else "day"
        if item["source"] == "SOURCE_AGE_DAYS"
        else "kg"
        if item["source"] == "SOURCE_INITIAL_WEIGHT_KG"
        else None
        for item in field["compute"]["inputs"]
    }

    def same(values):
        known = {value for value in values if value}
        if len(known) > 1:
            raise FormulaError(
                "FORMULA_UNIT_MISMATCH", "加减、比较、条件分支及min/max的已声明单位须一致；不会自动换算"
            )
        return next(iter(known), None)

    def unit(node):
        if isinstance(node, ast.Name):
            return units.get(node.id)
        if isinstance(node, ast.Constant):
            return None
        if isinstance(node, ast.UnaryOp):
            return unit(node.operand)
        if isinstance(node, ast.BinOp):
            values = [unit(node.left), unit(node.right)]
            return same(values) if isinstance(node.op, (ast.Add, ast.Sub)) else None
        if isinstance(node, ast.Compare):
            same([unit(node.left), *(unit(item) for item in node.comparators)])
            return None
        if isinstance(node, ast.BoolOp):
            for item in node.values:
                unit(item)
            return None
        if isinstance(node, ast.IfExp):
            unit(node.test)
            return same([unit(node.body), unit(node.orelse)])
        if isinstance(node, ast.Call):
            return (
                same([unit(item) for item in node.args])
                if node.func.id in {"min", "max"}
                else unit(node.args[0])
            )
        return None

    inferred, declared = unit(program.tree.body), field.get("unit")
    declared = aliases.get(declared, declared)
    if inferred and declared and inferred != declared:
        raise FormulaError("FORMULA_UNIT_MISMATCH", "结果单位与公式中的已知单位不一致")


def definition_errors(fields):
    errors, indexed, dependencies = [], {}, {}
    for field in fields:
        key = field["key"]
        if key in indexed:
            errors.append(
                {"field_key": key, "reason_code": "FORMULA_FIELD_DUPLICATED", "message": "字段编号重复"}
            )
        indexed[key] = field
    computed = [field for field in fields if field.get("compute")]
    if len(computed) > MAX_FORMULAS:
        errors.append(
            {"field_key": "", "reason_code": "FORMULA_LIMIT_EXCEEDED", "message": "每模板最多20个参考公式"}
        )
    for field in computed:
        key, compute = field["key"], field["compute"]
        try:
            names = [item["name"] for item in compute["inputs"]]
            if len(set(names)) != len(names):
                raise FormulaError("FORMULA_INPUT_DUPLICATED", "公式变量不可重复")
            if field["value_type"] != "NUMBER":
                raise FormulaError("FORMULA_TYPE_MISMATCH", "计算字段必须是NUMBER")
            dependencies[key] = []
            for item in compute["inputs"]:
                if item["source"] == "EXTRA_VALUE":
                    source = indexed.get(item.get("field_key"))
                    if not source or source["value_type"] != "NUMBER":
                        raise FormulaError("FORMULA_INPUT_INVALID", "输入须引用同模板的数值字段")
                    if source.get("compute"):
                        if source["compute"]["scope"] == "SOURCE_INTAKE" and compute["scope"] == "RECORD":
                            raise FormulaError("FORMULA_SCOPE_MISMATCH", "整条记录不能自动合计各来源计算值")
                        dependencies[key].append(source["key"])
                        raise FormulaError(
                            "FORMULA_COMPUTED_INPUT_FORBIDDEN",
                            "首版只引用普通人工数值字段，不支持计算字段级联",
                        )
                    if (
                        field.get("event_types")
                        and source.get("event_types")
                        and not set(field["event_types"]) <= set(source["event_types"])
                    ):
                        raise FormulaError("FORMULA_EVENT_MISMATCH", "输入字段不适用于全部公式作业类型")
                elif compute["scope"] != "SOURCE_INTAKE":
                    raise FormulaError("FORMULA_SCOPE_MISMATCH", "来源日龄及初始数量只能用于逐来源公式")
            program = compile_expression(compute["expression"], tuple(names))
            nominal_unit_errors(field, indexed, program)
        except FormulaError as exc:
            errors.append({"field_key": key, "reason_code": exc.code, "message": str(exc)})
    visiting, visited = set(), set()

    def walk(key):
        if key in visiting:
            raise FormulaError("FORMULA_CYCLE", "计算字段存在循环依赖")
        if key in visited:
            return
        visiting.add(key)
        for dependency in dependencies.get(key, []):
            walk(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in dependencies:
        try:
            walk(key)
        except FormulaError as exc:
            errors.append({"field_key": key, "reason_code": exc.code, "message": str(exc)})
            break
    return errors


def validate(fields, sample_inputs):
    errors, samples = definition_errors(fields), []
    for field in fields:
        if not field.get("compute") or field["key"] not in sample_inputs:
            continue
        compute = field["compute"]
        try:
            names = tuple(item["name"] for item in compute["inputs"])
            if set(sample_inputs[field["key"]]) - set(names):
                raise FormulaError("FORMULA_UNKNOWN_INPUT", "样例包含未声明变量")
            result = evaluate(
                compile_expression(compute["expression"], names),
                sample_inputs[field["key"]],
                compute["precision"],
            )
            samples.append({"field_key": field["key"], "calculated_value": result, "state": "CALCULATED"})
        except FormulaError as exc:
            errors.append({"field_key": field["key"], "reason_code": exc.code, "message": str(exc)})
            samples.append(
                {
                    "field_key": field["key"],
                    "calculated_value": None,
                    "state": "NOT_COMPUTABLE",
                    "error_code": exc.code,
                }
            )
    return {
        "valid": not errors,
        "errors": errors,
        "samples": samples,
        "engine_version": ENGINE_VERSION,
        "reference_only": True,
    }


def formula_hash(compute):
    return hashlib.sha256(
        json.dumps(compute, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def replay_intakes(facts, cycle_id, when, timezone, business_day=None):
    """只传播各次放养事实的集合；不把同批后来的补苗扩散到先前转出塘。"""
    contexts, unknown = {}, {}
    target_day = business_day or when.astimezone(timezone).date()
    for fact in facts:
        if fact["occurred_at"] > when:
            continue
        proof = {key: fact.get(key) for key in ["record_id", "revision_id", "event_type", "occurred_at"]}
        if fact["event_type"] in {"STOCK", "SUPPLEMENT"}:
            for item in fact.get("intakes", []):
                key = str(item["cycle_id"])
                source = {
                    **item,
                    "source_record_id": fact.get("record_id"),
                    "source_revision_id": fact.get("revision_id"),
                    "arrival_business_date": fact.get("business_date"),
                    "lineage_evidence": [proof],
                }
                arrival_day = fact.get("business_date")
                age = (target_day - arrival_day).days + 1 if arrival_day else None
                source["age_days"] = age if age and age > 0 else None
                source["age_state"] = (
                    "KNOWN"
                    if age and age > 0
                    else "BUSINESS_DATE_UNKNOWN"
                    if not arrival_day
                    else "DATE_ORDER_CONFLICT"
                )
                contexts.setdefault(key, {})[str(item["intake_id"])] = source
        else:
            edges = {(str(edge["from_cycle_id"]), str(edge["to_cycle_id"])) for edge in fact.get("edges", [])}
            # 同次转塘从操作发生前的来源集合复制，避免多目标的遍历顺序影响结果。
            before = {key: dict(value) for key, value in contexts.items()}
            prior_unknown = {key: list(value) for key, value in unknown.items()}
            for origin, target in edges:
                origins = before.get(origin, {})
                if not origins or prior_unknown.get(origin):
                    unknown.setdefault(target, []).extend([*prior_unknown.get(origin, []), proof])
                for identity, item in origins.items():
                    evidence = [*item["lineage_evidence"], proof]
                    if len(evidence) > 64:
                        unknown.setdefault(target, []).append(proof)
                        continue
                    contexts.setdefault(target, {})[identity] = {**item, "lineage_evidence": evidence}
    sources = sorted(
        contexts.get(str(cycle_id), {}).values(),
        key=lambda item: (item["arrival_at"], str(item["intake_id"])),
    )
    missing = unknown.get(str(cycle_id), [])
    state = (
        "PARTIAL_UNKNOWN"
        if missing and sources
        else "UNKNOWN"
        if missing
        else "KNOWN"
        if sources
        else "EMPTY"
    )
    if len(sources) > MAX_SOURCES:
        return {
            "source_intakes": [],
            "source_context": {
                "state": "UNKNOWN",
                "reason_code": "SOURCE_LIMIT_EXCEEDED",
                "source_count": len(sources),
            },
        }
    return {"source_intakes": sources, "source_context": {"state": state, "unknown_evidence": missing}}


def load_sources(tx, cycle_id, station_id, when, pending=None, business_day=None):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    setting = tx.one(
        "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, station_id),
    )
    if not setting:
        from .repository import fail

        fail("DEPENDENCY_NOT_READY", "基地尚未配置业务时区", 409)
    facts = tx.all(
        """SELECT r.record_id,r.revision_id,r.occurred_at,r.business_date,r.received_at,e.event_type
FROM farm.production_events e JOIN farm.record_revisions r USING(revision_id)
JOIN farm.business_records b ON b.current_revision_id=r.revision_id
WHERE e.organization_id=%s AND e.station_id=%s AND r.operation<>'VOID'
AND e.event_type IN ('STOCK','SUPPLEMENT','TRANSFER') AND r.occurred_at<=%s
ORDER BY r.occurred_at,CASE WHEN e.event_type='TRANSFER' THEN 1 ELSE 0 END,r.received_at,r.revision_id
LIMIT 10001""",
        (tx.org, station_id, when),
    )
    if len(facts) > 10000:
        return {
            "source_intakes": [],
            "source_context": {"state": "UNKNOWN", "reason_code": "SOURCE_FACT_LIMIT_EXCEEDED"},
        }
    revisions = [fact["revision_id"] for fact in facts]
    intakes = (
        tx.all(
            """SELECT i.intake_id,i.batch_id,i.arrival_at,i.intake_kind,i.supplier_name,
i.source_reference,i.species_id,l.cycle_id,l.revision_id,l.count_value AS initial_count,
l.weight_kg AS initial_weight_kg,l.measurement_basis,s.quantity_unit
FROM farm.batch_intakes i JOIN farm.production_event_lines l ON l.line_id=i.source_line_id
JOIN farm.species s ON s.species_id=i.species_id
WHERE i.organization_id=%s AND l.revision_id=ANY(%s::uuid[])""",
            (tx.org, revisions),
        )
        if revisions
        else []
    )
    edges = (
        tx.all(
            "SELECT revision_id,from_cycle_id,to_cycle_id FROM farm.lineage_edges "
            "WHERE organization_id=%s AND revision_id=ANY(%s::uuid[])",
            (tx.org, revisions),
        )
        if revisions
        else []
    )
    for fact in facts:
        fact["intakes"] = [item for item in intakes if item["revision_id"] == fact["revision_id"]]
        fact["edges"] = [edge for edge in edges if edge["revision_id"] == fact["revision_id"]]
    if pending and pending.event_type in {"STOCK", "SUPPLEMENT"}:
        record_id = getattr(pending, "record_id", None)
        if record_id:
            facts = [fact for fact in facts if str(fact["record_id"]) != str(record_id)]
        facts.append(
            {
                "record_id": record_id,
                "revision_id": None,
                "event_type": pending.event_type,
                "occurred_at": pending.occurred_at,
                "business_date": pending.occurred_at.astimezone(
                    ZoneInfo(setting["business_timezone"])
                ).date(),
                "received_at": datetime.now(UTC),
                "edges": [],
                "intakes": [
                    {
                        "intake_id": None,
                        "batch_id": pending.batch_id,
                        "arrival_at": pending.occurred_at,
                        "cycle_id": cycle_id,
                        "intake_kind": pending.event_type,
                        "initial_count": pending.count,
                        "initial_weight_kg": pending.weight_kg,
                        "is_current_event": True,
                    }
                ],
            }
        )
        facts.sort(
            key=lambda fact: (
                fact["occurred_at"],
                fact["event_type"] == "TRANSFER",
                fact["received_at"],
                str(fact["revision_id"]),
            )
        )
    result = replay_intakes(facts, cycle_id, when, ZoneInfo(setting["business_timezone"]), business_day)
    result["source_context"].update(
        business_timezone=setting["business_timezone"],
        business_date=business_day or when.astimezone(ZoneInfo(setting["business_timezone"])).date(),
        age_day_one=True,
    )
    result["source_intakes"] = [protect_source(tx, source) for source in result["source_intakes"]]
    return result


def calculate(
    fields,
    extra_values,
    bundle,
    template_id,
    version,
    corrections=(),
    current_record_id=None,
    event_revision_id=None,
):
    from .repository import fail, serializable

    errors = definition_errors(fields)
    if errors:
        fail("FORMULA_CONFIG_INVALID", errors[0]["message"], 422)
    snapshots, used = [], set()
    indexed = {field["key"]: field for field in fields}
    targets = {}
    for correction in corrections:
        item = correction.model_dump() if hasattr(correction, "model_dump") else correction
        identity = (item["field_key"], str(item.get("intake_id")))
        if identity in targets:
            fail("VALIDATION_FAILED", "同一参考字段与来源不可重复校正", 422)
        targets[identity] = item
    for field in fields:
        compute = field.get("compute")
        if not compute:
            continue
        sources = [None] if compute["scope"] == "RECORD" else bundle["source_intakes"]
        for source in sources:
            intake_id = source["intake_id"] if source else None
            identity = (field["key"], str(intake_id))
            current = bool(
                source
                and (
                    source.get("is_current_event")
                    or (current_record_id and str(source.get("source_record_id")) == str(current_record_id))
                )
            )
            correction_key = (
                identity if identity in targets else (field["key"], "None") if current else identity
            )
            correction = targets.get(correction_key)
            if correction:
                used.add(correction_key)
            inputs, values = [], {}
            for item in compute["inputs"]:
                value = (
                    extra_values.get(item.get("field_key"))
                    if item["source"] == "EXTRA_VALUE"
                    else source.get(SOURCE_KEYS[item["source"]])
                    if source
                    else None
                )
                inputs.append(
                    {
                        **item,
                        "value": value,
                        "intake_id": intake_id if item["source"] != "EXTRA_VALUE" else None,
                        "source_revision_id": source.get("source_revision_id")
                        if source and item["source"] != "EXTRA_VALUE"
                        else event_revision_id,
                        "source_record_id": source.get("source_record_id")
                        if source and item["source"] != "EXTRA_VALUE"
                        else current_record_id,
                        "unit": indexed[item["field_key"]].get("unit")
                        if item["source"] == "EXTRA_VALUE"
                        else "day"
                        if item["source"] == "SOURCE_AGE_DAYS"
                        else "kg"
                        if item["source"] == "SOURCE_INITIAL_WEIGHT_KG"
                        else source.get("quantity_unit")
                        if source
                        else None,
                    }
                )
                values[item["name"]] = value
            result, error_code = None, None
            try:
                result = evaluate(
                    compile_expression(compute["expression"], tuple(values)), values, compute["precision"]
                )
            except FormulaError as exc:
                error_code = exc.code
            adjusted = (
                decimal_text(numeric(correction["corrected_value"]), compute["precision"])
                if correction
                else None
            )
            snapshots.append(
                {
                    "field_key": field["key"],
                    "label": field["label"],
                    "unit": field.get("unit"),
                    "scope": compute["scope"],
                    "intake_id": intake_id,
                    "source": source,
                    "calculated_value": result,
                    "corrected_value": adjusted,
                    "correction_reason": correction["reason"] if correction else None,
                    "effective_value": adjusted if adjusted is not None else result,
                    "state": "CORRECTED"
                    if correction
                    else "CALCULATED"
                    if result is not None
                    else "NOT_COMPUTABLE",
                    "error_code": error_code,
                    "inputs": inputs,
                    "formula_version": {
                        "template_id": template_id,
                        "template_version": version,
                        "field_key": field["key"],
                        "formula_hash": formula_hash(configuration(fields)[field["key"]]),
                        "engine_version": ENGINE_VERSION,
                    },
                }
            )
        if not sources:
            snapshots.append(
                {
                    "field_key": field["key"],
                    "label": field["label"],
                    "unit": field.get("unit"),
                    "scope": compute["scope"],
                    "intake_id": None,
                    "calculated_value": None,
                    "corrected_value": None,
                    "effective_value": None,
                    "correction_reason": None,
                    "state": "NOT_COMPUTABLE",
                    "error_code": "SOURCE_CONTEXT_UNAVAILABLE",
                    "inputs": [],
                    "formula_version": {
                        "template_id": template_id,
                        "template_version": version,
                        "field_key": field["key"],
                        "formula_hash": formula_hash(configuration(fields)[field["key"]]),
                        "engine_version": ENGINE_VERSION,
                    },
                }
            )
    if set(targets) != used:
        fail("FORMULA_CORRECTION_TARGET_INVALID", "校正字段或来源不在本次计算上下文，请重新核对", 422)
    return serializable(
        {
            **bundle,
            "calculation_snapshots": snapshots,
            "reference_only": True,
            "engine_version": ENGINE_VERSION,
        }
    )


def read_snapshot(tx, revision_id, filter_access=True):
    row = tx.one(
        "SELECT source_intakes,source_context,calculation_snapshots,engine_version "
        "FROM farm.reference_calculations WHERE organization_id=%s AND revision_id=%s",
        (tx.org, revision_id),
    )
    result = (
        {**row, "reference_only": True}
        if row
        else {
            "source_intakes": [],
            "source_context": {"state": "NOT_RECORDED"},
            "calculation_snapshots": [],
            "reference_only": True,
        }
    )
    return protect_snapshot(tx, result) if filter_access else result


def save_snapshot(tx, revision_id, result):
    from psycopg.types.json import Jsonb

    tx.insert(
        "reference_calculations",
        {
            "revision_id": revision_id,
            "organization_id": tx.org,
            "source_intakes": Jsonb(result["source_intakes"]),
            "source_context": Jsonb(result["source_context"]),
            "calculation_snapshots": Jsonb(result["calculation_snapshots"]),
            "engine_version": result.get("engine_version", ENGINE_VERSION),
        },
    )


def template_for(tx, template_id, version):
    from .repository import fail

    template = tx.one(
        """SELECT v.*,t.organization_id AS owner_organization_id FROM farm.form_template_versions v
JOIN farm.form_templates t USING(template_id) WHERE v.template_id=%s AND v.version=%s
AND (t.organization_id=%s OR t.organization_id IS NULL) AND t.status='ACTIVE'""",
        (template_id, version, tx.org),
    )
    if not template:
        fail("RESOURCE_NOT_FOUND", "模板版本不存在或当前不可访问", 404)
    if template["owner_organization_id"] is None and any(
        field.get("compute") for field in template["fields"]
    ):
        fail("FORMULA_COMPANY_CONFIGURATION_REQUIRED", "请由本公司配置独立公式版本，不自动启用平台公式", 422)
    return template


def preview(tx, template_id, body):
    from .repository import fail

    tx.require("production.read")
    template = template_for(tx, template_id, body.version)
    pinned_cycleless = False
    unit_id, cycle_id = body.unit_id, body.cycle_id
    if body.record_id:
        prior = tx.one(
            "SELECT * FROM farm.business_records WHERE organization_id=%s AND record_id=%s",
            (tx.org, body.record_id),
        )
        if prior:
            tx.record(body.record_id)
            existing = tx.one(
                "SELECT e.event_type,e.primary_cycle_id,e.observation_unit_id,r.occurred_at "
                "FROM farm.production_events e "
                "JOIN farm.record_revisions r USING(revision_id) WHERE e.revision_id=%s",
                (prior["current_revision_id"],),
            )
            if not existing or existing["event_type"] != body.event_type:
                fail("VALIDATION_FAILED", "参考预览不能改变原作业类型", 422)
            if existing["event_type"] == "OBSERVATION":
                from .production import observation_reference

                previous_unit = existing.get("observation_unit_id")
                if not previous_unit:
                    previous_unit = tx.one("SELECT unit_id FROM farm.unit_cycles WHERE organization_id=%s "
                                           "AND cycle_id=%s", (tx.org, existing["primary_cycle_id"]))["unit_id"]
                if cycle_id and not unit_id and str(cycle_id) != str(existing["primary_cycle_id"]):
                    unit_id = tx.cycle(cycle_id)["unit_id"]
                unit_id, cycle_id, pinned_cycleless = observation_reference(
                    previous_unit, existing["primary_cycle_id"], existing["occurred_at"],
                    unit_id, cycle_id, body.occurred_at,
                )
    cycle = (
        tx.one(
            "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND cycle_id=%s", (tx.org, cycle_id)
        )
        if cycle_id
        else None
    )
    if cycle:
        unit = tx.resource("unit", cycle["unit_id"])
        if unit_id and str(unit_id) != str(unit["unit_id"]):
            fail("VALIDATION_FAILED", "塘期不属于所选单元", 422)
    else:
        if not unit_id:
            fail("DEPENDENCY_NOT_READY", "塘期尚未建立", 409)
        unit = tx.resource("unit", unit_id)
        candidates = [] if pinned_cycleless else tx.all(
            """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
AND state<>'VOIDED' AND opened_at<=%s AND (closed_at IS NULL OR closed_at>=%s)""",
            (tx.org, unit_id, body.occurred_at, body.occurred_at),
        )
        if len(candidates) > 1:
            fail("VERSION_CONFLICT", "该时间存在多个轮次，请明确选择", 409)
        cycle = candidates[0] if candidates else None
        if cycle and cycle_id and str(cycle["cycle_id"]) != str(cycle_id):
            fail("VERSION_CONFLICT", "所选单元已存在其他轮次", 409)
        if not cycle and body.event_type not in {"STOCK", "OBSERVATION"}:
            fail("DEPENDENCY_NOT_READY", "请先建立本轮放养", 409)
    if cycle and (
        cycle["state"] == "VOIDED"
        or body.occurred_at < cycle["opened_at"]
        or (cycle["closed_at"] and body.occurred_at > cycle["closed_at"])
    ):
        fail("VALIDATION_FAILED", "作业时间不属于所选有效塘期", 422)
    if body.event_type == "SUPPLEMENT":
        from .production import authorized_batch

        profile = authorized_batch(tx, body.batch_id)
        if profile["station_id"] != unit["station_id"]:
            fail("CROSS_STATION_TRANSFER_NOT_SUPPORTED", "补苗来源须在同一基地", 422)
    bundle = load_sources(
        tx,
        cycle["cycle_id"] if cycle else cycle_id or "PENDING",
        unit["station_id"],
        body.occurred_at,
        pending=body,
    )
    fields = [
        field
        for field in template["fields"]
        if not field.get("event_types") or body.event_type in field["event_types"]
    ]
    return calculate(
        fields,
        body.extra_values,
        bundle,
        template_id,
        body.version,
        body.calculation_corrections,
        body.record_id,
    )


def persist(tx, body, template, cycle, revision):
    if not template or not any(field.get("compute") for field in template["fields"]):
        return {"calculation_snapshots": [], "reference_only": True}
    fields = [
        field
        for field in template["fields"]
        if not field.get("event_types") or body.event_type in field["event_types"]
    ]
    if "production.read" not in tx.permissions():
        result = restricted_calculation(
            fields,
            body.extra_values,
            template["template_id"],
            template["version"],
            body.calculation_corrections,
            revision["record_id"],
            revision["revision_id"],
        )
        save_snapshot(tx, revision["revision_id"], result)
        return protect_snapshot(tx, result)
    bundle = load_sources(
        tx, cycle["cycle_id"], cycle["station_id"], body.occurred_at, business_day=revision["business_date"]
    )
    result = calculate(
        fields,
        body.extra_values,
        bundle,
        template["template_id"],
        template["version"],
        body.calculation_corrections,
        revision["record_id"],
        revision["revision_id"],
    )
    save_snapshot(tx, revision["revision_id"], result)
    return result


def source_access(tx, source):
    from .repository import FarmError

    identifier = source.get("source_record_id")
    if identifier is None:
        return bool(source.get("is_current_event"))
    cache = getattr(tx, "_formula_source_access", {})
    key = str(identifier)
    if key not in cache:
        try:
            tx.record(identifier)
            cache[key] = True
        except FarmError as exc:
            if exc.status not in {403, 404}:
                raise
            cache[key] = False
        tx._formula_source_access = cache
    return cache[key]


def protect_source(tx, source):
    result = dict(source)
    result["initial_quantity_basis"] = "ORIGINAL_INTAKE_NOT_CURRENT"
    allowed = source_access(tx, source)
    result["initial_quantity_access"] = "ALLOWED" if allowed else "RESTRICTED"
    if not allowed:
        for key in ["initial_count", "initial_weight_kg", "supplier_name", "source_reference"]:
            result[key] = None
    return result


def protect_snapshot(tx, result):
    from copy import deepcopy

    result = deepcopy(result)
    if "production.read" not in tx.permissions():
        result["source_intakes"] = []
        result["source_context"] = {"state": "RESTRICTED", "reason_code": "PRODUCTION_READ_FORBIDDEN"}
        rows, hidden = [], set()
        for row in result.get("calculation_snapshots") or []:
            if row.get("scope") == "RECORD":
                rows.append(row)
            elif row.get("field_key") not in hidden:
                rows.append(restricted_row(row))
                hidden.add(row.get("field_key"))
        result["calculation_snapshots"] = rows
        return result
    result["source_context"] = result.get("source_context") or {"state": "NOT_RECORDED"}
    result["calculation_snapshots"] = result.get("calculation_snapshots") or []
    result["source_intakes"] = [protect_source(tx, source) for source in (result.get("source_intakes") or [])]
    for row in result.get("calculation_snapshots") or []:
        source = row.get("source")
        if source:
            allowed = source_access(tx, source)
            row["source"] = protect_source(tx, source)
            if not allowed and any(
                item["source"] in {"SOURCE_INITIAL_COUNT", "SOURCE_INITIAL_WEIGHT_KG"}
                for item in row.get("inputs", [])
            ):
                for item in row["inputs"]:
                    if item["source"] in {"SOURCE_INITIAL_COUNT", "SOURCE_INITIAL_WEIGHT_KG"}:
                        item["value"] = None
                        item["access_state"] = "RESTRICTED"
                for key in ["calculated_value", "corrected_value", "effective_value", "correction_reason"]:
                    row[key] = None
                row["state"] = "NOT_COMPUTABLE"
                row["error_code"] = "SOURCE_INPUT_FORBIDDEN"
    return result


def filter_response(tx, value):
    if isinstance(value, dict):
        structured = isinstance(value.get("source_intakes"), list) or isinstance(
            value.get("calculation_snapshots"), list
        )
        context = value.get("source_context")
        if structured and (
            value.get("reference_only") is True or (isinstance(context, dict) and "state" in context)
        ):
            value = protect_snapshot(tx, value)
        return {key: filter_response(tx, item) for key, item in value.items()}
    if isinstance(value, list):
        return [filter_response(tx, item) for item in value]
    return value


def source_preview(tx, unit_id, when, cycle_id=None):
    from .repository import fail, serializable

    tx.require("production.read")
    if when.tzinfo is None:
        fail("VALIDATION_FAILED", "发生时间须含时区", 422)
    unit = tx.resource("unit", unit_id)
    if cycle_id:
        cycle = tx.cycle(cycle_id)
        if str(cycle["unit_id"]) != str(unit_id):
            fail("VALIDATION_FAILED", "塘期不属于所选单元", 422)
        cycles = [cycle]
    else:
        cycles = tx.all(
            """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
AND state<>'VOIDED' AND opened_at<=%s AND (closed_at IS NULL OR closed_at>=%s)""",
            (tx.org, unit_id, when, when),
        )
    if len(cycles) > 1:
        fail("VERSION_CONFLICT", "该发生时间存在多个轮次，请明确选择", 409)
    if cycles and (
        cycles[0]["state"] == "VOIDED"
        or when < cycles[0]["opened_at"]
        or (cycles[0]["closed_at"] and when > cycles[0]["closed_at"])
    ):
        fail("VALIDATION_FAILED", "发生时间不属于所选有效塘期", 422)
    if not cycles:
        setting = tx.one(
            "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
            (tx.org, unit["station_id"]),
        )
        return serializable(
            {
                "source_intakes": [],
                "source_context": {
                    "state": "EMPTY",
                    "business_timezone": setting["business_timezone"] if setting else None,
                    "business_date": tx.station_day(unit["station_id"], when),
                    "age_day_one": True,
                },
            }
        )
    return serializable(load_sources(tx, cycles[0]["cycle_id"], unit["station_id"], when))


def configuration(fields):
    """包含适用作业及单位/输入声明，普通模板发布权限不能绕过公式配置权限。"""
    indexed = {field["key"]: field for field in fields}
    return {
        field["key"]: {
            "compute": field["compute"],
            "event_types": sorted(field.get("event_types", [])),
            "unit": field.get("unit"),
            "value_type": field["value_type"],
            "input_definitions": [
                {
                    key: indexed[item["field_key"]].get(key)
                    for key in ["key", "value_type", "unit", "event_types"]
                }
                for item in field["compute"]["inputs"]
                if item["source"] == "EXTRA_VALUE"
            ],
        }
        for field in fields
        if field.get("compute")
    }


def restricted_row(row):
    return {
        **{key: row.get(key) for key in ["field_key", "label", "unit", "scope", "formula_version"]},
        "intake_id": None,
        "source": None,
        "inputs": [],
        "calculated_value": None,
        "corrected_value": None,
        "correction_reason": None,
        "effective_value": None,
        "state": "NOT_COMPUTABLE",
        "error_code": "PRODUCTION_READ_FORBIDDEN",
    }


def restricted_calculation(fields, extra_values, template_id, version, corrections, record_id, revision_id):
    """无历史读取权仍可写现场事实；来源校正仅保存用户原输入，不核验或启用。"""
    from .repository import fail, serializable

    indexed = {field["key"]: field for field in fields}
    record_corrections, unverified, seen = [], {}, set()
    for original in corrections:
        item = original.model_dump() if hasattr(original, "model_dump") else original
        field = indexed.get(item["field_key"])
        if not field or not field.get("compute"):
            fail("FORMULA_CORRECTION_TARGET_INVALID", "校正字段不在本次公式中", 422)
        key = (item["field_key"], str(item.get("intake_id")))
        if key in seen:
            fail("VALIDATION_FAILED", "同一参考字段和来源不可重复校正", 422)
        seen.add(key)
        if field["compute"]["scope"] == "RECORD":
            record_corrections.append(item)
        else:
            unverified.setdefault(item["field_key"], []).append(item)
    allowed = [field for field in fields if not field.get("compute") or field["compute"]["scope"] == "RECORD"]
    bundle = {
        "source_intakes": [],
        "source_context": {"state": "RESTRICTED", "reason_code": "PRODUCTION_READ_FORBIDDEN"},
    }
    result = calculate(
        allowed, extra_values, bundle, template_id, version, record_corrections, record_id, revision_id
    )
    for field in fields:
        if not field.get("compute") or field["compute"]["scope"] != "SOURCE_INTAKE":
            continue
        row = restricted_row(
            {
                "field_key": field["key"],
                "label": field["label"],
                "unit": field.get("unit"),
                "scope": "SOURCE_INTAKE",
                "formula_version": {
                    "template_id": template_id,
                    "template_version": version,
                    "field_key": field["key"],
                    "formula_hash": formula_hash(configuration(fields)[field["key"]]),
                    "engine_version": ENGINE_VERSION,
                },
            }
        )
        if unverified.get(field["key"]):
            row["unverified_corrections"] = unverified[field["key"]]
        result["calculation_snapshots"].append(row)
    return serializable(result)
