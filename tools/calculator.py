# -*- coding: utf-8 -*-
import json
import math

try:
    from asteval import Interpreter
    _ae = Interpreter()
except ImportError:
    _ae = None

ALLOWED = {
    "abs": abs, "round": round, "min": min, "max": max, "sum": sum,
    "pow": pow, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "log": math.log, "log10": math.log10,
    "exp": math.exp, "log2": math.log2, "log1p": math.log1p,
    "floor": math.floor, "ceil": math.ceil, "pi": math.pi, "e": math.e,
}
try:
    if _ae is not None:
        _ae.symtable.update(ALLOWED)
except Exception:
    pass


def calculator(expression):
    if not expression or not str(expression).strip():
        return json.dumps({"ok": False, "error": "表达式为空"}, ensure_ascii=False)
    expr = str(expression).strip()
    expr = expr.replace("^", "**")
    try:
        if _ae is not None:
            value = _ae(expr)
            if _ae.error:
                raise ValueError("; ".join(str(e) for e in _ae.error[:3]))
        else:
            compiled = compile(expr, "<calc>", "eval")
            value = eval(compiled, {"__builtins__": {}}, ALLOWED)
        return json.dumps(
            {"ok": True, "expression": expr, "result": value},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"计算失败: {type(e).__name__}: {e}"},
            ensure_ascii=False,
        )


SCHEMA = {
    "type": "function",
    "function": {
        "name": "calculator",
        "description": "计算数学表达式，例如 (123*456)/7 或 sqrt(2)+pi。避免你自己心算出错。",
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "数学表达式"}
            },
            "required": ["expression"],
        },
    },
}
