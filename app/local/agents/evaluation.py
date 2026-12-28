"""Whether a role's model may choose a tool (VOX-AGT-005 item 5, VOX-OBS-007).

Yes only while the newest recorded evaluation of exactly this configuration passed: the role, its
model, the version of its instructions, and the name and record version of every tool the role may
choose from. A changed tool, model or instruction is another configuration, with no pass. A table
that cannot be read is a no.

The evaluation command writes the rows of eval_results: under `suite_for(role)`, with what
`configuration(app, role)` says.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping

from app.local import tenancy
from app.local.agents import prompts, toolbox
from app.local.agents.roles import Role

log = logging.getLogger("app.local.agents.evaluation")


def suite_for(role: str) -> str:
    return f"tool_choice:{role}"


def configuration(app, role: Role) -> tuple[str, str, dict[str, str]]:
    """(model, instructions version, tool versions) of a role as this engine is configured now: what
    an evaluation is run for and recorded under."""
    return (str(getattr(app.state.settings, role.model)), prompts.version(role),
            {spec.name: spec.version for spec in toolbox.role_tools(app, role)})


async def role_may_choose(app, role: Role) -> bool:
    return await may_choose_tools(app.state.store.pool, role.name, *configuration(app, role))


async def may_choose_tools(pool, role: str, model: str, instructions_version: str,
                           tool_versions: Mapping[str, str]) -> bool:
    if not tool_versions:
        return False
    try:
        async with pool.connection() as conn:
            row = await (await conn.execute(
                "SELECT passed FROM eval_results WHERE suite = %s AND model = %s AND instructions_version = %s"
                " AND tool_versions = %s::jsonb ORDER BY at DESC, id DESC LIMIT 1",
                (suite_for(role), model, instructions_version, json.dumps(dict(tool_versions))))).fetchone()
    except tenancy.TenantRequiredError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed
        log.warning("evaluation: pass not readable role=%s error=%s", role, type(exc).__name__)
        return False
    return bool(row and row[0])
