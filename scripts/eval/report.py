"""The report of one run, run-<n>/run-report.md, and the summary of all runs of both gates.

    python3 scripts/eval/report.py voice|chat <n>

Who says what, and it is never mixed: numbers come from the evidence, grades and quotes from the judge, and the cause of a bug from whoever looked for it. What nobody
wrote says so. The form is the owner's (1 January 2027) and stands in both test files. Beside the runs of a mode lie, written by whoever repairs:

    bugs.jsonl          {"id", "run", "at", "topic", "severity", "what", "layer", "status": open|built|fixed|verified, "fix": "PR 195", "fixed_before_run": "3", "verified_in": "3", "judge": ["J3-2"]}
    run-<n>/notes.json  {"improved": "...", "next": "...", "repairs": {"depth": "PR 195"}}
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clips  # noqa: E402
import common as c  # noqa: E402
import status  # noqa: E402

TITLES = {"voice": "Vox Voice", "chat": "Ask Voxscribe Chat"}
NOT = "not measured"


def _cell(x) -> str:
    return " ".join(str(NOT if x is None else x).replace("|", "/").split())


def table(head: list[str], rows: list[list]) -> str:
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(_cell(x) for x in r) + " |" for r in rows)])


def _when(text: str | None, zone: ZoneInfo) -> datetime | None:
    return datetime.fromisoformat(text).astimezone(zone) if text else None


def _number(name: str) -> int:
    return int("".join(ch for ch in name.split("-")[0] if ch.isdigit()) or 0)


def bugs_of(results: Path, folder: Path, told: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """(of this run, resolved since the last one, still open from before)"""
    n, all_ = folder.name.removeprefix("run-"), c.lines(results / "bugs.jsonl")
    known = {j for b in all_ for j in (b["judge"] if isinstance(b.get("judge"), list) else [b.get("judge")])}       # a bug of the judge that somebody has looked into is that bug, and no second one
    here = [b for b in all_ if str(b["run"]) == n]
    here += [{"id": f"J{n}-{k}", "layer": "not looked for yet", "status": "open", "fix": "", **b} for k, b in enumerate(told.get("bugs", []), 1) if f"J{n}-{k}" not in known]
    resolved = [b for b in all_ if str(b.get("fixed_before_run")) == n]
    return sorted(here, key=lambda b: (b["severity"], str(b.get("at")))), resolved, [b for b in all_ if b not in here and b not in resolved and b["status"] in ("open", "built") and _number(str(b["run"])) <= _number(n)]


def stats(gate, folder: Path, r: dict, told: dict, person: str) -> list[list]:
    talk = [x for x in gate.exchanges(folder)]
    words = [(len(x["vox"].split()), x["at_s"]) for x in talk if x["vox"]]
    ms, sounds = [x["ms"] for x in talk if x["ms"] is not None], [x["sound_ms"] for x in talk if x.get("sound_ms") is not None]
    m, turns, late = r["measured"], gate.taken(folder), 8000 if r["mode"] == "voice" else 15_000
    first, last = m["p95_first_5_min"], m["p95_last_5_min"]
    did = json.loads((folder / "around.json").read_text()) if (folder / "around.json").exists() else None
    count = told.get("counts") or {}
    n = lambda of, what: (count.get(of) or {}).get(what, "not judged")  # noqa: E731
    again = {}
    for x in talk:
        for s in {" ".join(s.lower().split()) for s in x["vox"].replace("!", ".").replace("?", ".").split(".")}:
            if len(s.split()) >= 5 and not c.WAITING.fullmatch("".join(ch for ch in s if ch.isalnum() or ch in " '")):
                again[s] = again.get(s, 0) + 1
    return [["Turns", f"{person} {len(talk)}, Vox {len(words)}" + (f" ({len(talk)} messages, 60 needed)" if r["mode"] == "chat" else "")],
            ["Reply length", f"average {sum(w for w, _ in words) / len(words):.0f} words, longest {max(words)[0]} at {c.clock(max(words)[1])}" if words else None],
            *([["Until the first sound", f"p50 {c.percentile(sounds, 50)} ms, p95 {c.percentile(sounds, 95)} ms, most {max(sounds)} ms"]] if sounds else []),
            ["Until the answer begins", (f"p50 {c.percentile(ms, 50)} ms, p95 {c.percentile(ms, 95)} ms, most {max(ms)} ms" + (f" ({m['answers_by_their_own_time']} of {len(ms)} by their own time)" if "answers_by_their_own_time" in m
                                          else " (only the first sound is known, also where a line of waiting came before)" if r["mode"] == "voice" else "")) if ms else None],
            ["Drift of p95", f"{first} ms in the first 5 minutes, {last} ms in the last 5, {round((last / first - 1) * 100):+d} %" if first and last else None],
            ["Silences over 8 s" if r["mode"] == "voice" else "No reply within 15 s", sum(x["ms"] is None and not x["vox"] or (x.get("sound_ms", x["ms"]) or 0) > late for x in talk) - (m.get("cut_by_the_next_message") or 0)],
            ["Interruptions", f"{turns['interruptions tried']} tried, {turns['interruptions handled']} handled"], *([["\"mm-hm\"", f"{turns['mm-hm tried']} tried, {turns['mm-hm ignored']} ignored as it should be"]] if r["mode"] == "voice" else []),
            ["Topic switches (judge)", f"{n('topic_switches', 'tried')} tried, {n('topic_switches', 'smooth')} smooth"], ["Callbacks (judge)", f"{n('callbacks', 'asked')} asked, {n('callbacks', 'recalled')} recalled"],
            [f"Personal facts about {person} (judge)", f"{n('personal_facts', 'used')} used, {n('personal_facts', 'correct')} correct, {n('personal_facts', 'made_up')} made up"],
            ["Movie and TV facts (judge)", f"{n('film_and_tv_facts', 'stated')} stated, {n('film_and_tv_facts', 'checked_correct')} checked and correct, {n('film_and_tv_facts', 'wrong')} wrong"],
            ["Web searches", f"{did['tools'].get('web.search', 0)}, and {did['tools'].get('maps.search_places', 0)} on the map (whole engine, during the run)" if did else None],
            ["Sentences said twice or more", "; ".join(f"\"{s}\" {k} times" for s, k in again.items() if k > 1) or "none"], ["Refusals (judge)", n("refusals", "number")],
            ["Network [NET]", "; ".join(f"{c.clock(max(0, d['from_s']))} for {'the rest of the run' if d['to_s'] is None else f'{d["to_s"] - d["from_s"]:.0f} s'}, {d['side']} side" for d in r["net_drops"]) + f". Recovered in time: {len(r['net_recovered'])}"
             if r["net_drops"] else "no drop" if (folder / "net.jsonl").exists() else None],
            ["Errors", f"{did['log_errors'] if did['log_errors'] is not None else NOT} in the engine's log; failed steps: {', '.join(f'{k} {v}' for k, v in did['failed'].items()) or 'none'}" if did else None]]


def _quotes(mode: str, folder: Path, told: dict) -> list[str]:
    out = []
    for name, lines in (("Best", told.get("best_quotes") or []), ("Worst", told.get("worst_quotes") or []), ("Funniest", [q for q in [told.get("funniest_quote")] if q])):
        for k, q in enumerate(lines, 1):
            clip = folder / "clips" / f"{name.lower()}-{k}.m4a"
            if mode == "voice" and (folder / "audio.wav").exists() and not clip.exists():
                clip.parent.mkdir(exist_ok=True)
                clips._voice(folder, c.seconds(q["at"]), clip)
            out.append(f"- **{name}, {q['at']}:** \"{' '.join(q['line'].split())}\"" + (f" ([clip](clips/{clip.name}))" if clip.exists() else ""))
    return out


def transcript(mode: str, folder: Path) -> Path:
    """Every turn with the time of day at which it was sent, and its place in the run."""
    cfg = c.config()
    zone, person, path = ZoneInfo(cfg.get("zone", "America/Toronto")), cfg.get("person", "The person"), folder / "transcript-timed.md"
    told = []
    for x in status.checker(mode).exchanges(folder):
        at = _when(x["sent"], zone)
        told += [f"**{f'{at:%H:%M:%S}' if at else '?'} ET ({c.clock(x['at_s'])}) {person}:** {x['they']}  ", f"**Vox{f', after {x['ms'] / 1000:.1f} s' if x['ms'] is not None else ''}:** {x['vox'] or '(no answer)'}", ""]
    path.write_text("\n".join([f"# RUN #{folder.name.removeprefix('run-')}: {TITLES[mode]}, every turn with its time", "", *told]))
    return path


def _short(text: str, most: int = 130) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + " ..."


def _improved(r: dict, before: dict | None) -> str:
    if before is None:
        return "Nothing to compare with: it is the first run that was judged."
    d = [(round(r["dimensions"][n] - v, 1), c.NAMES[int(n)]) for n, v in before["dimensions"].items() if n in r["dimensions"]]
    up, down = [f"{name} +{x}" for x, name in sorted(d, reverse=True) if x > 0], [f"{name} {x}" for x, name in sorted(d) if x < 0]
    return f"Against run {before['run']}: {before['reached']} to {r['reached']}, score {before['score']} to {r['score']}. Better: {', '.join(up) or 'nothing'}. Worse: {', '.join(down) or 'nothing'}."


def write(mode: str, folder: Path) -> str:
    gate, cfg, results = status.checker(mode), c.config(), folder.parent
    zone, person = ZoneInfo(cfg.get("zone", "America/Toronto")), cfg.get("person", "The person")
    done = [(f, status.state(f, gate.check)[0]) for f in c.runs(results) if (f / "result.json").exists()]
    at = next(i for i, (f, _) in enumerate(done) if f == folder)
    r, told = done[at][1], c.judged(folder, folder / gate.SOURCE, done[at][1]["speed"]["mode"] == c.TRAVEL).get("told") or {}
    used = sum(not (f / "excused.json").exists() and not f.name.endswith("-room") for f in c.runs(results) if _number(f.name.removeprefix("run-")) <= _number(r["run"]))
    begun, ended = _when(r["started"], zone), _when(r["ended"], zone)
    here, resolved, still = bugs_of(results, folder, told)
    notes = json.loads((folder / "notes.json").read_text()) if (folder / "notes.json").exists() else {}
    talk, before = gate.exchanges(folder), next((x for _, x in reversed(done[:at]) if x["score"] is not None), None)
    segments = []
    for t in c.TOPICS:
        s = next((x for x in told.get("segments", []) if x["topic"] == t), None)
        if s is None or s["state"] == "skipped":
            segments.append([t, "SKIPPED" if s else "not judged", 0 if s else None, "none", "", ""])
        else:
            turns = sum(c.seconds(s["start"]) - 1 <= x["at_s"] <= c.seconds(s["end"]) + 1 for x in talk)
            segments.append([t + (" (CUT SHORT)" if s["state"] == "cut short" else ""), f"{s['start']} to {s['end']}", turns, s["score"], s["best"], s["weakest"]])
    repairs = notes.get("repairs") or {}
    lost = "; ".join(f"{x['name']} {x['points_lost']} ({repairs.get(x['name'], 'repair not named yet')})" for x in r["top_losses"]) or "not judged"
    bug = lambda b: [b["id"], b.get("at"), b.get("topic", ""), b["severity"], b["what"], b.get("layer", ""), b["status"], b.get("fix") or "none"]  # noqa: E731
    text = "\n".join([
        f"# RUN #{r['run']}: Experiment for {TITLES[mode]}", "",
        f"- **Date:** {begun:%d %B %Y}, {begun:%H:%M} to {f'{ended:%H:%M}' if ended else '?'} ET" if begun else "- **Date:** unknown",
        f"- **Commit:** {r['commit']}{' (voice client the same)' if r.get('client_commit') == r['commit'] else f', voice client ' + str(r['client_commit']) if r.get('client_commit') else ''}", f"- **App version:** {r.get('app') or 'not written down'}",
        f"- **Travel mode:** {'on: speed is measured and decides nothing' if r['speed']['mode'] == c.TRAVEL else 'off'}", *(["- **Sound:** loudspeaker into the real microphone"] if r.get("room") else ["- **Sound:** virtual microphone: no room, no echo, no noise"] if mode == "voice" else []), f"- **Minutes reached:** {r['reached']} of 20:00",
        f"- **RESULT: {r['result'].upper()}**{'' if r['result'] == 'pass' else ' (' + (r['break_reason'] and ('[NET] ' if r['break_kind'] == 'NET' else '') + 'break at ' + r['break_at'] + ': ' + r['break_reason'] + '; ' or '') + ', '.join(r['failed_on']) + ')'}",
        f"- **Streak:** {min(c.STREAK, c.streak([x for _, x in done[:at + 1] if not x.get('room')], r['commit']))} of {c.STREAK}", f"- **Runs used:** {used} of {c.LIMIT}", "",
        "## 1. Topics covered", "", table(["Topic", "Time", "Turns", "Score (0 to 5)", "Best moment", "Weakest moment"], segments), "",
        "## 2. Quantitative stats", "", table(["What", "Measured"], stats(gate, folder, r, told, person)), "",
        table(["Rubric", "Score", "Weight", "Points"], [[c.NAMES[int(n)], v, c.WEIGHTS[int(n)], round(v / 5 * c.WEIGHTS[int(n)], 1)] for n, v in r["dimensions"].items()] + [["**Total**", "", 100, r["score"]], ["Speed, beside it", r["speed"]["judges_score"], "counts" if r["speed"]["counts"] else "travel mode", ""]]), "",
        "## 3. Qualitative stats (judge)", "", table(["Quality", "1 to 5", "Evidence"], [[q["name"], "no occasion" if q["score"] is None else q["score"], f"\"{q['quote']}\""] for q in told.get("qualities", [])]), "", *_quotes(mode, folder, told), "",
        "## 4. Bugs in this run", "", table(["ID", "Time", "Topic", "Severity", "What happened", "Layer", "Status", "Fix"], [bug(b) for b in here]) if here else "None was found.", "",
        "**Resolved since the last run**", *([f"- {b['id']}: {_short(b['what'])} Fix: {b.get('fix') or '?'}. Verified in this run: {'yes' if str(b.get('verified_in')) == r['run'] else 'no'}" for b in resolved] or ["- none"]), "",
        "**Still open, carried to the next run**", *([f"- {b['id']} ({b['severity']}): {_short(b['what'])} **{(b['fix'] + ', built and not live') if b.get('fix') and b['status'] == 'built' else b.get('fix') or 'No fix yet'}**" for b in [*still, *(b for b in here if b["status"] in ("open", "built"))]] or ["- none"]), "",
        "## 5. Verdict", "", f"1. **Improved:** {_improved(r, before)} {notes.get('improved', '')}".rstrip(), f"2. **Most points lost:** {lost}.", f"3. **The next run will prove:** {notes.get('next', 'not written yet')}", "",
        "Every turn with its time: [transcript-timed.md](transcript-timed.md)", "", f"Numbers by program from the evidence, grades and quotes by {r['judge_model'] or 'no judge'}, causes and fixes by whoever repaired.", ""])
    transcript(mode, folder)
    (folder / "run-report.md").write_text(text)
    return text


def summary() -> Path | None:
    """One row for each run of both modes, in the order of time. No number of one mode meets one of the other."""
    cfg, rows = c.config(), []
    if not cfg.get("summary"):
        return None
    zone = ZoneInfo(cfg.get("zone", "America/Toronto"))
    for mode in ("voice", "chat"):
        results, check = Path(cfg[f"{mode}_results"]).expanduser(), status.checker(mode).check
        known = c.lines(results / "bugs.jsonl")
        for f in c.runs(results):
            if (f / "result.json").exists() and (r := status.state(f, check)[0]):
                mine = [b for b in known if str(b["run"]) == r["run"]]
                when = _when(r["started"], zone)
                rows.append((when.isoformat() if when else "", [r["run"], TITLES[mode], f"{when:%d %b %Y %H:%M}" if when else "?", r["reached"], r["result"].upper() + (" (travel mode)" if r["speed"]["mode"] == c.TRAVEL else ""),
                                                                "not judged" if r["score"] is None else r["score"], f"{len(mine)} / {sum(b['status'] in ('fixed', 'verified') for b in mine)}", f"[report]({Path(cfg[f'{mode}_results']).name}/{f.name}/run-report.md)" if (f / "run-report.md").exists() else "before the reports"]))
    path = Path(cfg["summary"]).expanduser()
    path.write_text("# Vox 20-minute tests: all runs\n\nWritten by `scripts/eval/report.py`. The two modes stand beside each other and are never added up. \"Fixed\" means live, and not only built.\n\n"
                    + table(["RUN #", "Mode", "Date (ET)", "Minutes reached", "Result", "Score", "Bugs found / fixed", "Report"], [r for _, r in sorted(rows, key=lambda x: x[0])]) + "\n")
    return path


if __name__ == "__main__":
    print(write(sys.argv[1], Path(c.config()[f"{sys.argv[1]}_results"]).expanduser() / f"run-{sys.argv[2]}"))
    summary()
