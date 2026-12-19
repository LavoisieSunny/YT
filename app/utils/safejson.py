"""JSON files that never silently reset.  A file that cannot be parsed is moved aside (name.corrupt-<time>) instead of
being treated as empty and then overwritten, which used to wipe settings, history and tracked posts."""
import json
import logging
import time
from pathlib import Path
from typing import Any, Optional, Type

log = logging.getLogger("safejson")


def read_json(path, default: Any, expect: Optional[Type] = None) -> Any:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if expect is None or isinstance(data, expect):
            return data
    except FileNotFoundError:
        return default
    except Exception:
        pass
    try:
        aside = p.with_name(f"{p.name}.corrupt-{int(time.time())}")
        p.replace(aside)
        log.warning("%s was unreadable; kept a copy as %s", p.name, aside.name)
    except OSError:
        pass
    return default
