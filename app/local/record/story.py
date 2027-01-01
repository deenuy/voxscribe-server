"""One conversation from its first word to its summary, as a page to read: each turn with its times and who answered, the tools, what left the computer,
what changed in the memory, what the agents did, how the computers did, and the summary.

    python -m app.local.record.story <voice|chat> <id> [--database-url ...] [--zone Europe/London]

It only reads. The page holds the words of the conversation: it is for the person, and for no log, ticket or repository. What was not kept when the
conversation took place says so, and nothing stands in its place.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

NOT_KEPT = "not kept then"
_Q = {
    "about": "SELECT * FROM conversations WHERE mode = %(kind)s AND id = %(ref)s",
    "messages": "SELECT * FROM conversation_messages WHERE mode = %(kind)s AND conversation_id = %(ref)s ORDER BY seq",
    "tools": "SELECT * FROM conversation_tools WHERE mode = %(kind)s AND conversation_id = %(ref)s ORDER BY created_at",
    "out": "SELECT e.at AS created_at, coalesce(e.turn_id, e.cause_ref) AS turn_id, e.destination, e.sent, e.allowed_by_rule, e.outcome, e.error_code, e.duration_ms FROM egress_log e JOIN turn_records t"
           " ON t.turn_id = coalesce(e.turn_id, e.cause_ref) WHERE t.kind = %(kind)s AND t.ref = %(ref)s ORDER BY e.at",
    "memory": "SELECT m.* FROM memory_changes m JOIN turn_records t ON t.turn_id = m.turn_id WHERE t.kind = %(kind)s AND t.ref = %(ref)s ORDER BY m.created_at, m.action",
    "agents": "SELECT * FROM agent_events WHERE conversation_id IN (%(ref)s, 'ask:' || %(ref)s) OR turn_id IN (SELECT turn_id FROM turn_records WHERE kind = %(kind)s AND ref = %(ref)s) ORDER BY created_at",
    "health": "SELECT h.* FROM system_health h, conversation_records c WHERE c.kind = %(kind)s AND c.ref = %(ref)s AND h.sampled_at BETWEEN c.began_at - interval '1 minute'"
              " AND coalesce(c.ended_at, c.last_at) + interval '1 minute' ORDER BY h.sampled_at",
    "summary": "SELECT s.*, m.overview FROM conversation_summary s LEFT JOIN summaries m ON s.kind = 'voice' AND m.meeting_id = s.conversation_id AND m.status = 'ready'"
               " WHERE s.kind = %(kind)s AND s.conversation_id = %(ref)s",
}


def gather(conn, kind: str, ref: str) -> dict[str, list[dict]]:
    found = {}
    for part, sql in _Q.items():
        cur = conn.execute(sql, {"kind": kind, "ref": ref})
        names = [c.name for c in cur.description]
        found[part] = [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
    return found


def _s(ms) -> str:
    return NOT_KEPT if ms is None else f"{ms / 1000:.1f} s"


def _plain(value) -> str:
    return NOT_KEPT if value is None or value == "" else str(value)


def _known(value) -> str:
    """Of a computer: nothing where it could not say."""
    return "" if value is None else str(value)


def _cell(text) -> str:
    return " ".join(str(text).replace("|", "/").split())


class Page:
    def __init__(self, parts: dict[str, list[dict]], zone: ZoneInfo | None) -> None:
        self._p, self._zone, self._lines = parts, zone, []
        self._about = parts["about"][0]

    def _at(self, at: datetime | None, form: str = "%H:%M:%S") -> str:
        return NOT_KEPT if at is None else at.astimezone(self._zone).strftime(form)

    def write(self) -> str:
        for part in (self._head, self._summary, self._turns, self._agents, self._out, self._memory, self._health):
            part()
        return "\n".join(self._lines) + "\n"

    def _add(self, *lines: str) -> None:
        self._lines += lines

    def _table(self, names: tuple[str, ...], rows) -> None:
        self._add("", "| " + " | ".join(names) + " |", "|" + " --- |" * len(names), *("| " + " | ".join(_cell(x) for x in row) + " |" for row in rows), "")

    def _head(self) -> None:
        a = self._about
        spoken = {"voice": "Spoken", "chat": "Typed"}[a["mode"]]
        self._add(f"# {spoken} conversation, {self._at(a['started_at'], '%d %B %Y, %H:%M:%S')}", "")
        if a["replayed"]:
            self._add(f"This conversation took place before there was a record. It was filled in afterwards from what older tables had. \"{NOT_KEPT}\" says what they did not have.", "")
        models = a["models"] or {}
        self._table(("What", "Value"), (
            ("Id", a["id"]), ("Began and ended", f"{self._at(a['started_at'])} to {self._at(a['ended_at'])} ({a['duration_s']} s)"), ("How it ended", a["end_reason"] if a["end_reason"] != "unknown" else NOT_KEPT),
            ("App and commit", f"{_plain(a['app_version'])}, {_plain(a['commit_sha'])}"), ("Engine", _plain(a["engine_version"])), ("Computer of the client", _plain(a["device"])),
            *((f"Model: {job}", " ".join(str(x) for x in (m.get("name"), m.get("digest")) if x)) for job, m in sorted(models.items())),
            ("Persona, instructions, settings", f"{_plain(a['persona_version'])}, {_plain(a['prompt_version'])}, {_plain(a['config_hash'])}"),
            ("Test run, travel mode", f"{_plain(a['test_run_id'])}, {_plain(a['travel_mode'])}")))

    def _summary(self) -> None:
        self._add("## Summary", "")
        if not self._p["summary"]:
            self._add("There is none yet.")
            return
        s = self._p["summary"][0]
        self._add(_plain(s["summary_text"] or s["overview"]))
        drift = "" if s["latency_drift_pct"] is None else f", last 5 minutes against the first {s['latency_drift_pct']:+.0f} %"
        self._table(("What", "Value"), (
            ("Turns", f"{s['turns_user']} by the person, {s['turns_vox']} by Vox"), ("Waited for an answer", f"middle {_s(s['latency_p50_ms'])}, 95 of 100 within {_s(s['latency_p95_ms'])}, longest {_s(s['latency_max_ms'])}{drift}"),
            ("Waits over 8 s", s["silences_over_8s"]), ("Interruptions", f"{s['interruptions_tried']}, and it went on after {s['interruptions_handled']}"), ("Errors", s["errors"]), ("Web searches", s["searches"]),
            ("Tokens", _plain(s["tokens_total"])), ("Agents begun", len(s["agents_spawned"])), ("Tone", _plain(s["mood_tone"]) if s["mood_tone"] else "switched off")))
        if s["words_at"] is None:
            self._add("Topics and open points: not written yet.")
            return
        zero = self._about["started_at"]
        for t in s["topics"]:
            began, ended = (int((datetime.fromisoformat(t[k]) - zero).total_seconds()) for k in ("start", "end"))
            self._add(f"- {began // 60:02d}:{began % 60:02d} to {ended // 60:02d}:{ended % 60:02d} {t['topic']}")
        self._add("", "Still open: " + ("; ".join(s["follow_ups"]) or "nothing"), "")

    def _turns(self) -> None:
        self._add("## Turns", "")
        tools = defaultdict(list)
        for t in self._p["tools"]:
            tools[t["turn_id"]].append(t)
        zero = self._about["started_at"]
        for m in self._p["messages"]:
            s = max(0, int((m["created_at"] - zero).total_seconds()))
            who = "Person" if m["speaker"] == "user" else "Vox"
            self._add(f"**{m['seq']}. {s // 60:02d}:{s % 60:02d} {who}:** {' '.join((m['text'] or '').split())}", "")
            if m["speaker"] == "user":
                if m["mode"] == "voice":
                    self._add(f"- how sure speech to text was: {_plain(m['asr_confidence'])}", "")
                continue
            own = f"first words {_s(m['total_latency_ms'])}" if m["mode"] == "chat" else (
                f"from the last word to the first sound {_s(m['total_latency_ms'])} (pause {_s(m['pause_ms'])}, written down {_s(m['user_end_to_asr_ms'])}, first token {_s(m['asr_to_first_token_ms'])}, "
                f"first sound after it {_s(m['first_token_to_first_audio_ms'])})")
            why = f", because {m['route_reason']}" if m["route_reason"] else ""
            self._add(f"- {own}", f"- answered by {_plain(m['route'])}{why}, model {_plain(m['model'])}, tokens {_plain(m['tokens_in'])} in and {_plain(m['tokens_out'])} out, context used {_plain(m['context_used_pct'])} %")
            marks = [x for x, on in (("interrupted", m["was_interrupted"]), ("the beginning of the talk was left out", m["context_truncated"]), (f"error {m['error_code']}", m["error_code"]),
                                     (f"tried again {m['retries']} times", m["retries"]), (f"their thumb: {m['user_feedback']}", m["user_feedback"]), ("taken back", m["taken_back"]), (str(m["state"]), m["state"] in ("failed", "stopped", "unfinished"))) if on]
            if marks:
                self._add("- " + ", ".join(marks))
            for t in tools[m["turn_id"]]:
                self._add(f"- tool {t['tool_name']} {json.dumps(t['args'], ensure_ascii=False) if t['args'] else ''}: {t['status']}{' ' + t['error_code'] if t['error_code'] else ''}, {_plain(t['result_summary'])}, {_s(t['duration_ms'])}")
            self._add(f"- trace {m['trace_id']}", "")

    def _agents(self) -> None:
        self._add("## Agents", "")
        if not self._p["agents"]:
            self._add("None was begun.", "")
            return
        self._table(("Time", "Agent", "What", "Status"), ((self._at(e["created_at"]), e["agent_name"], e["event"], _plain(e["status_text"])) for e in self._p["agents"]))

    def _out(self) -> None:
        self._add("## What left the computer", "")
        if not self._p["out"]:
            self._add(f"{NOT_KEPT[0].upper()}{NOT_KEPT[1:]}." if self._about["replayed"] else "Nothing.", "")
            return
        self._table(("Time", "To", "Exact text", "Allowed by", "How it ended"),
                    ((self._at(e["created_at"]), e["destination"], e["sent"], _plain(e["allowed_by_rule"]), f"{_plain(e['outcome'])} {_s(e['duration_ms'])}") for e in self._p["out"]))

    def _memory(self) -> None:
        self._add("## Memory", "")
        if self._about["replayed"]:
            self._add(f"Which turn changed a fact: {NOT_KEPT}. Below are the facts that were used in an answer.", "")
        if not self._p["memory"]:
            self._add("Nothing was read or changed.", "")
            return
        self._table(("Time", "What", "Fact", "Why"), ((self._at(e["created_at"]), e["action"], e["fact_text"] or "(gone)", e["reason"]) for e in self._p["memory"]))

    def _health(self) -> None:
        self._add("## The computers and the network", "")
        lines = self._p["health"]
        if not lines:
            self._add(f"{NOT_KEPT[0].upper()}{NOT_KEPT[1:]}.", "")
            return
        self._table(("Time", "Computer", "Changed", "Link", "Signal", "Router, internet", "To the other computer", "Processor, graphics", "Memory, swap"), (
            (self._at(h["sampled_at"]), h["machine"], ", ".join(h["changed"]) or "no", f"{'up' if h['link_up'] else 'DOWN'} {_known(h['link_kind'])}", _known(h["signal_dbm"]), f"{_known(h['router_ok'])}, {_known(h['internet_ok'])}",
             "" if h["peer_rtt_ms"] is None else f"{h['peer_rtt_ms']} ms", f"{_known(h['cpu_pct'])}, {_known(h['gpu_pct'])}", f"{_known(h['ram_mb'])}, {_known(h['swap_mb'])}") for h in lines))


def write(conn, kind: str, ref: str, zone: str = "") -> str | None:
    """The page, or None when there is no such conversation in the record."""
    parts = gather(conn, kind, ref)
    return Page(parts, ZoneInfo(zone) if zone else None).write() if parts["about"] else None


def main() -> None:
    import psycopg

    parser = argparse.ArgumentParser(description="One conversation from its first word to its summary.")
    parser.add_argument("kind", choices=("voice", "chat"))
    parser.add_argument("ref")
    parser.add_argument("--database-url", default=os.environ.get("VOXSCRIBE_DATABASE_URL", ""))
    parser.add_argument("--zone", default="", help="of the times. Without it, that of this computer")
    args = parser.parse_args()
    with psycopg.connect(args.database_url, options="-c default_transaction_read_only=on") as conn:
        page = write(conn, args.kind, args.ref, args.zone)
    if page is None:
        raise SystemExit("there is no record of this conversation")
    print(page, end="")


if __name__ == "__main__":
    main()
