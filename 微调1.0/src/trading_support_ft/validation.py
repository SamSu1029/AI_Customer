"""检查 JSON 与接待输出结构；不判断业务结论、引用依据或状态变化是否合法。"""
import json
from pathlib import Path

from jsonschema.validators import validator_for


def load_validator(schema_path=None):
    """读取项目已有的输出 Schema，创建可重复使用的校验器。"""
    if schema_path is None:
        schema_path = (
            Path(__file__).resolve().parents[2]
            / "data" / "raw" / "reception_decision_schema.json"
        )

    with Path(schema_path).open(encoding="utf-8") as file:
        schema = json.load(file)

    validator_class = validator_for(schema)
    validator_class.check_schema(schema)
    return validator_class(schema)


def parse_json_reply(raw_reply):
    """严格读取原始回答；不修复代码块、重复键或非标准数字。"""
    def reject_constant(value):
        raise ValueError(f"JSON 不允许特殊数值：{value}")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"JSON 对象包含重复字段：{key}")
            result[key] = value
        return result

    return json.loads(
        raw_reply,
        parse_constant=reject_constant,
        object_pairs_hook=unique_object,
    )


def validate_structure(prediction, validator):
    """返回结构错误列表；空列表表示符合 Schema，而非业务正确。"""
    errors = []
    for error in validator.iter_errors(prediction):
        path = "$"
        for part in error.absolute_path:
            path += f"[{part}]" if isinstance(part, int) else f".{part}"

        errors.append({"path": path, "message": error.message})

    return errors
