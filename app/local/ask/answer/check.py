"""Every entry that is shown was read in this turn (VOX-ANS-004). By code, before anything is drawn."""
from __future__ import annotations

import logging
from collections.abc import Sequence

log = logging.getLogger("app.local.ask.answer")


def checked(blocks: list, evidence: Sequence[dict]) -> list:
    """Without the entries whose record no tool of this turn returned. A block that loses its last entry goes as well."""
    read = {(p["source"], i.get("id")) for p in evidence for i in p.get("items", ())}
    out, gone = [], 0
    for block in blocks:
        items = getattr(block, "items", None)
        if items and hasattr(items[0], "source"):
            good = [i for i in items if i.source is not None and (i.source.tool, i.source.itemId) in read]
            gone += len(items) - len(good)
            if not good:
                continue
            block = block.model_copy(update={"items": good})
        out.append(block)
    if gone:
        log.warning("ask: entries without a record were left out count=%d", gone)
    return out
