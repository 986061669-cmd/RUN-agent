# -*- coding: utf-8 -*-
import json
from .web_search import web_search, SCHEMA as SEARCH_SCHEMA, TREND_SCHEMA
from .trending import trending
from .web_fetch import web_fetch, SCHEMA as FETCH_SCHEMA
from .calculator import calculator, SCHEMA as CALC_SCHEMA
from .datetime_tool import get_datetime, SCHEMA as TIME_SCHEMA
from .wikipedia import wikipedia, SCHEMA as WIKI_SCHEMA
from .translate import translate, SCHEMA as TRANS_SCHEMA
from .paper_search import paper_search, SCHEMA as PAPER_SCHEMA

TOOLS = [
    SEARCH_SCHEMA, TREND_SCHEMA, FETCH_SCHEMA, CALC_SCHEMA,
    TIME_SCHEMA, WIKI_SCHEMA, TRANS_SCHEMA, PAPER_SCHEMA,
]

HANDLERS = {
    "web_search": web_search,
    "trending": trending,
    "web_fetch": web_fetch,
    "calculator": calculator,
    "get_datetime": get_datetime,
    "wikipedia": wikipedia,
    "translate": translate,
    "paper_search": paper_search,
}


def execute_tool(name, args):
    handler = HANDLERS.get(name)
    if not handler:
        return json.dumps({"ok": False, "error": f"未知工具: {name}"}, ensure_ascii=False)
    try:
        return handler(**args)
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"工具执行异常: {type(e).__name__}: {e}"},
            ensure_ascii=False,
        )
