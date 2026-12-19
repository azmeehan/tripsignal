"""A stand-in for Elastic's Liquid templates, covering only what our workflows use."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import jinja2

FILTERS = {
    "date": lambda v, f, tz: datetime.fromisoformat(v).astimezone(ZoneInfo(tz)).strftime(f) if v else "",
    "split": lambda v, s: str(v or "").split(s), "default": lambda v, d: v if v else d,
    "divided_by": lambda v, n: int(v or 0) // n}
ALLOWED = {*FILTERS, "first"}


class Env(jinja2.Environment):
    def getattr(self, obj, name):       # Liquid looks for keys, never methods
        if isinstance(obj, dict):
            return obj[name] if name in obj else self.undefined(name=name)
        return super().getattr(obj, name)


def render(template: str, **context) -> str:
    def tag(m):
        body = re.sub(r"\|\s*(\w+):\s*((?:'[^']*'|[\w.]+)(?:\s*,\s*(?:'[^']*'|[\w.]+))*)", r"| \1(\2)", m[0])
        return re.sub(r"([\w.]+)\.size\b", r"(\1 | length)", body).replace("forloop.", "loop.")
    used = set(re.findall(r"\|\s*(\w+)", "".join(re.findall(r"\{[{%].*?[%}]\}", template))))
    assert used <= ALLOWED, f"not tested here: {used - ALLOWED}"
    env = Env(undefined=jinja2.ChainableUndefined)
    env.filters.update(FILTERS)
    return env.from_string(re.sub(r"\{[{%].*?[%}]\}", tag, template)).render(**context)
