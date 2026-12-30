# -*- coding: utf-8 -*-
import json
from datetime import datetime, timezone, timedelta


def get_datetime(timezone_name="local"):
    zones = {
        "local": None, "beijing": 8, "shanghai": 8, "utc": 0,
        "tokyo": 9, "seoul": 9, "singapore": 8, "london": 1,
        "paris": 2, "newyork": -4, "losangeles": -7,
    }
    name = timezone_name.lower() if isinstance(timezone_name, str) else "local"

    if name in zones and zones[name] is not None:
        tz = timezone(timedelta(hours=zones[name]))
        now = datetime.now(tz)
    else:
        now = datetime.now().astimezone()
        name = "local"

    weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    return json.dumps({
        "ok": True,
        "timezone": name,
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "weekday": weekdays[now.weekday()],
        "full": now.strftime("%Y年%m月%d日 %H:%M:%S") + " " + weekdays[now.weekday()],
        "unix_hint": "可用于计算时间差的标准格式已提供",
    }, ensure_ascii=False)


SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_datetime",
        "description": (
            "查询当前的日期、时间、星期几。可选 timezone: "
            "local/beijing/shanghai/utc/tokyo/seoul/singapore/london/paris/newyork/losangeles。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "timezone_name": {"type": "string", "description": "时区，默认 local"}
            },
        },
    },
}
