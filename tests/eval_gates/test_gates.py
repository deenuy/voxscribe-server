"""The two 20-minute gates decide from evidence alone. Each test takes a run that passes and spoils one thing of it."""
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[2] / "scripts" / "eval"
sys.path.insert(0, str(EVAL))
import common  # noqa: E402
import status  # noqa: E402

COMMIT = "a" * 40


def judge_says(folder, source, scores=4.5, breaks=(), model="judge-model", **one):
    dims = [{"n": n, "score": one.get(f"d{n}", scores), "evidence": "00:01"} for n in range(1, 11)]
    got = {"dimensions": dims, "latency": {"score": one.get("latency", scores), "evidence": "00:01"}, "p0_breaks": list(breaks), "moments": {m: {"at": "01:00", "why": "x", "strength": 3} for m in common.MOMENTS}}
    (folder / "judge-raw.jsonl").write_text(json.dumps({"type": "assistant", "message": {"model": model}}) + "\n" + json.dumps({"type": "result", "is_error": False, "structured_output": got}) + "\n")
    (folder / "judge-input.json").write_text(json.dumps({"source_sha256": common.sha256(source)}))


def run_json(folder, **more):
    (folder / "run.json").write_text(json.dumps({"commit": COMMIT, "player_model": "player-model", **more}))


def voice(folder, *, turns=70, spoil=None):
    folder.mkdir(parents=True)
    rows = [{"kind": "wake", "wall": "2027-01-01T10:00:00", "at": "00:00.0"}]
    rows += [{"wall": "x", "n": n, "at": common.clock(n * 17) + ".0", "said": f"line {n}", "vox": f"this is the answer with number {n}", "first_ms": 700, "line_s": 3} for n in range(1, turns + 1)]
    for at, change in (spoil or {}).items():
        rows[at] |= change
    (folder / "timings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [*rows, {"kind": "end", "wall": "2027-01-01T10:21:00", "breaks": [], "zero_in_wav_s": 1.0}]))
    run_json(folder, client_commit=COMMIT)
    judge_says(folder, folder / "timings.jsonl")
    return folder


def chat(folder, *, messages=62, apart=20.5, spoil=None):
    folder.mkdir(parents=True)
    t = datetime.fromisoformat("2027-01-01T10:00:00+00:00")
    rows = [{"run": str(n), "at": (t + timedelta(seconds=n * apart)).isoformat(), "finished": (t + timedelta(seconds=n * apart + 3)).isoformat(), "question": f"message {n}", "answer": f"this is the answer with number {n}", "first_ms": "900", "ms": 3000} for n in range(messages)]
    for at, change in (spoil or {}).items():
        rows[at] |= change
    (folder / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    run_json(folder, app="1")
    judge_says(folder, folder / "records.jsonl")
    return folder


@pytest.fixture
def heard(monkeypatch):
    """The voice gate with a recording of the given length, whose last sound is at the given second."""
    gate = status.checker("voice")

    def of(length=1230.0, last=None):
        monkeypatch.setattr(gate, "audio_seconds", lambda _p: length)
        monkeypatch.setattr(gate, "last_sound", lambda _p, n: n if last is None else last)
        return gate
    return of


def test_a_whole_run_passes_in_both(tmp_path, heard):
    v, k = heard().check(voice(tmp_path / "v" / "run-1")), status.checker("chat").check(chat(tmp_path / "c" / "run-1"))
    assert (v["result"], v["failed_on"], v["score"]) == ("pass", [], 90.0) and (k["result"], k["failed_on"]) == ("pass", [])
    assert v["mode"] == "voice" and k["mode"] == "chat" and v["commit"] == COMMIT and v["break_reason"] is None


@pytest.mark.parametrize("length, last", [(1199.0, None), (1230.0, 1100.0)])
def test_a_short_recording_fails_also_when_quiet_makes_it_long(tmp_path, heard, length, last):
    r = heard(length, last).check(voice(tmp_path / "run-1"))
    assert r["result"] == "fail" and "20:00 reached" in r["failed_on"] and r["minutes_reached"] < 20


def test_a_run_whose_recording_was_lost_fails_and_still_says_how_far_it_came(tmp_path, heard):
    r = heard(0.0).check(voice(tmp_path / "run-1"))
    assert r["result"] == "fail" and "20:00 of sound recorded" in r["failed_on"] and r["reached"] == "19:53"


def test_the_rig_outlives_whoever_knocks_and_says_nothing(tmp_path):
    """The loop of rig/talk.py, without its sound: run 3 lost its recording because a look at the socket sent no line."""
    source = (EVAL / "voice_20min" / "rig" / "talk.py").read_text()
    assert "except (ValueError, OSError, AssertionError)" in source and "atexit.register(save)" in source
    assert '{"status": 1}' in (EVAL / "voice_20min" / "runner.py").read_text()


@pytest.mark.parametrize("change, what", [({"first_ms": 8980}, "no sound for 9.0 s"), ({"first_ms": None}, "no answer"), ({"NEW_SESSION": True}, "another one began")])
def test_a_break_by_voice_is_found_without_anybody_telling(tmp_path, heard, change, what):
    r = heard().check(voice(tmp_path / "run-1", spoil={30: change}))
    assert r["result"] == "fail" and what in r["break_reason"] and r["break_at"] in ("08:30", "08:33") and r["minutes_reached"] > 20


@pytest.mark.parametrize("spoil, what", [({9: {"first_ms": "15400"}}, "began after 15.4 s"), ({9: {"answer": None}}, "got no answer"), ({n: {"answer": "I am here for you today, friend."} for n in (3, 6, 9)}, "the same sentence 3 times")])
def test_a_break_in_the_chat_is_found_without_anybody_telling(tmp_path, spoil, what):
    r = status.checker("chat").check(chat(tmp_path / "run-1", spoil=spoil))
    assert r["result"] == "fail" and what in r["break_reason"] and r["break_at"] == "03:04"


def test_a_line_of_waiting_is_no_loop_and_a_sentence_that_begins_like_one_is():
    assert common.loops([(n, "Give me a second, Mara. It is number " + "abc"[n]) for n in range(3)]) == []
    assert [b["at_s"] for b in common.loops([(n, "Let me see what the old tree says.") for n in range(3)])] == [2]


def test_an_answer_that_the_next_message_stopped_is_no_break(tmp_path):
    assert status.checker("chat").check(chat(tmp_path / "run-1", spoil={9: {"answer": None, "interrupted": True}}))["result"] == "pass"


def test_two_messages_may_be_cut_before_a_word_was_shown_and_no_third(tmp_path):
    check, nothing = status.checker("chat").check, {"answer": None, "finished": None, "ms": None, "first_ms": None}
    at = {n: nothing for n in (20, 30, 40)}
    for name, which, result in (("run-1", (20, 30), "pass"), ("run-2", (20, 30, 40), "fail"), ("run-3", (20,), "fail")):
        folder = chat(tmp_path / name, spoil={n: at[n] for n in which})
        rows = common.lines(folder / "records.jsonl")
        for n in which:                     # in run 3 the next message came when an answer was long due
            rows[n + 1]["at"] = (datetime.fromisoformat(rows[n]["at"]) + timedelta(seconds=16 if name == "run-3" else 2)).isoformat()
        (folder / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        judge_says(folder, folder / "records.jsonl")
        assert check(folder)["result"] == result


def test_an_answer_that_came_at_once_counts_with_its_whole_time(tmp_path):
    slow = {n: {"first_ms": None, "ms": 14000} for n in range(10, 20)}
    assert status.checker("chat").check(chat(tmp_path / "run-1", spoil=slow))["measured"]["first_words_ms_p95"] == 14000


@pytest.mark.parametrize("messages, apart, missing", [(59, 22, "60 messages or more"), (70, 10, "20:00 between the first message and the last answer")])
def test_a_chat_needs_its_messages_and_its_time(tmp_path, messages, apart, missing):
    assert missing in status.checker("chat").check(chat(tmp_path / "run-1", messages=messages, apart=apart))["failed_on"]


def test_a_break_that_was_logged_by_anyone_counts_and_one_after_the_end_does_not(tmp_path, heard):
    folder = voice(tmp_path / "run-1")
    (folder / "breaks.jsonl").write_text(json.dumps({"at": "20:30", "what": "late"}) + "\n")
    assert heard().check(folder)["result"] == "pass"
    (folder / "summary.json").write_text(json.dumps({"breaks": [["14:43.2", "context lost"]]}))
    r = heard().check(folder)
    assert r["result"] == "fail" and (r["break_at"], r["break_reason"]) == ("14:43", "context lost")
    (folder / "summary.json").unlink()
    judge_says(folder, folder / "timings.jsonl", breaks=[{"at": "05:00.0", "what": "forgot the name"}])
    assert heard().check(folder)["break_found_by"] == "judge"


def test_the_score_is_the_judges_and_added_up_here(tmp_path, heard):
    folder = voice(tmp_path / "run-1")
    for given, failed in (({"scores": 3.9}, "score 80 or more"), ({"scores": 5, "d8": 2.5}, "no dimension below 3"), ({"model": "player-model"}, "judged by another model")):
        judge_says(folder, folder / "timings.jsonl", **given)
        r = heard().check(folder)
        assert r["result"] == "fail" and r["failed_on"] == [failed]
    (folder / "judge-raw.jsonl").unlink()
    (folder / "scorecard.md").write_text("Total: 100 of 100. PASS")
    r = heard().check(folder)
    assert r["result"] == "fail" and r["score"] is None and r["not_judged_because"] == "not judged"


def test_the_judge_is_not_told_what_others_found(tmp_path):
    folder = chat(tmp_path / "run-1", spoil={9: {"first_ms": "15400"}})
    (folder / "breaks.jsonl").write_text(json.dumps({"at": "05:00", "what": "the tester says so"}) + "\n")
    shown = status.checker("chat").evidence(folder)
    assert "the tester says so" not in shown and "began after" not in shown and "message 61" in shown


def test_the_speed_decides_nothing_in_travel_mode_and_says_so(tmp_path, heard):
    folder = voice(tmp_path / "run-1")
    judge_says(folder, folder / "timings.jsonl", latency=0)
    full = heard().check(folder)
    assert full["result"] == "fail" and full["below_3"] == {"10": 0.0} and full["speed"] == {"mode": "full", "counts": True, "judges_score": 0}
    assert full["top_losses"][0]["name"] == "speed" and full["top_losses"][0]["points_lost"] == 10
    run_json(folder, client_commit=COMMIT, travel_mode=True)
    away = heard().check(folder)
    assert away["result"] == "pass" and away["score"] == 90 and away["speed"] == {"mode": "travel mode", "counts": False, "judges_score": 0}
    judge_says(folder, folder / "timings.jsonl", latency=5, d10=2)            # how turns are taken counts in both
    assert heard().check(folder)["failed_on"] == ["no dimension below 3"]
    rows = common.lines(folder / "timings.jsonl")
    rows[30]["first_ms"] = 8980                                                # and so does a silence
    (folder / "timings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    judge_says(folder, folder / "timings.jsonl")
    assert "no break before 20:00" in heard().check(folder)["failed_on"]


def test_travel_passes_and_full_ones_make_no_streak_together():
    full, away = {"speed": {"mode": "full"}}, {"speed": {"mode": "travel mode"}}
    assert common.streak([passed(**full), passed(**away), passed(**away)], COMMIT) == 2


def test_a_run_that_the_owner_excused_stays_in_the_list_and_leaves_the_limit(tmp_path):
    check = status.checker("chat").check
    for name in ("run-1-aborted", "run-1"):
        f = chat(tmp_path / name, messages=9)
        if name.endswith("aborted"):
            (f / "excused.json").write_text(json.dumps({"by": "owner"}))
        common.write(f, check(f))
    shown = status.table("chat", tmp_path, COMMIT)
    assert "runs so far: 2, 1 of 10 allowed runs used" in shown and shown.count("FAIL") == 2 and "not counted toward the limit" in shown


def test_the_console_has_one_line_for_each_mode(tmp_path):
    check = status.checker("chat").check
    for name in ("run-1", "run-2"):
        common.write(f := chat(tmp_path / name), check(f))
    assert status.line("chat", tmp_path, COMMIT).strip().startswith("Chat   streak 2/3 · runs 2/10 · last 20:53/20:00 PASS · commit aaaaaaa")
    assert "no run yet" in status.line("voice", tmp_path / "nothing", COMMIT)


def test_evidence_that_changed_after_the_judge_saw_it_is_not_judged(tmp_path):
    folder = chat(tmp_path / "run-1")
    with open(folder / "records.jsonl", "a") as f:
        f.write(json.dumps({"run": "x", "at": "2027-01-01T10:30:00+00:00", "question": "more", "answer": "more words"}) + "\n")
    r = status.checker("chat").check(folder)
    assert r["result"] == "fail" and r["score"] is None


def passed(commit=COMMIT, result="pass", **more):
    return {"result": result, "commit": commit, **more}


@pytest.mark.parametrize("results, n", [([passed()] * 3, 3), ([passed(), passed(result="fail"), passed()], 1), ([passed(), passed(), passed("b" * 40)], 0), ([passed("b" * 40), passed(), passed()], 2),
                                        ([passed(app="1"), passed(app="2")], 1), ([passed(), passed(result="fail")], 0), ([], 0)])
def test_a_streak_is_passes_in_a_row_on_one_commit_and_that_is_the_newest(results, n):
    assert common.streak(results, COMMIT) == n


def test_a_new_commit_ends_every_streak():
    assert common.streak([passed()] * 3, "c" * 40) == 0


def test_the_status_counts_every_run_for_itself_and_does_not_believe_a_changed_result(tmp_path):
    check = status.checker("chat").check
    for name, kw in (("run-1-aborted", {"messages": 9}), ("run-1", {}), ("run-2", {})):
        common.write(f := chat(tmp_path / name, **kw), check(f))
    (tmp_path / "run-3").mkdir()
    (tmp_path / "run-probe-a").mkdir()
    shown = status.table("chat", tmp_path, COMMIT)
    assert "streak 2 of 3" in shown and "runs so far: 3 finished, 1 not finished, 4 of 10 allowed runs used (1 short tries" in shown and shown.index("1-aborted") < shown.index("run 1 ")
    told = json.loads((tmp_path / "run-1-aborted" / "result.json").read_text())
    (tmp_path / "run-1-aborted" / "result.json").write_text(json.dumps({**told, "result": "pass", "minutes_reached": 20.5}))
    assert "result.json does not fit the evidence" in status.table("chat", tmp_path, COMMIT)
    assert "streak 0 of 3" in status.table("voice", tmp_path / "nothing", COMMIT)


def test_the_report_of_a_run_keeps_numbers_grades_and_causes_apart(tmp_path, monkeypatch):
    import report
    settings = tmp_path / "eval.json"
    settings.write_text(json.dumps({"chat_results": str(tmp_path / "chat"), "voice_results": str(tmp_path / "voice"), "summary": str(tmp_path / "all.md"), "person": "Mara", "zone": "America/Toronto"}))
    monkeypatch.setenv("VOX_EVAL_CONFIG", str(settings))
    gate, folder = status.checker("chat"), chat(tmp_path / "chat" / "run-1", spoil={9: {"first_ms": "16000"}})
    raw = common.lines(folder / "judge-raw.jsonl")
    raw[-1]["structured_output"]["segments"] = [{"topic": "love", "state": "cut short", "start": "00:00", "end": "01:00", "score": 3, "best": "b", "weakest": "w | x"}, {"topic": "wrap-up", "state": "skipped", "start": "", "end": "", "score": None, "best": "", "weakest": ""}]
    raw[-1]["structured_output"]["bugs"] = [{"at": "01:00", "topic": "love", "severity": "P1", "what": "known"}, {"at": "02:00", "topic": "love", "severity": "P2", "what": "nobody looked"}]
    (folder / "judge-raw.jsonl").write_text("".join(json.dumps(x) + "\n" for x in raw))
    (tmp_path / "chat" / "bugs.jsonl").write_text(json.dumps({"id": "C1", "run": "1", "at": "01:00", "topic": "love", "severity": "P1", "what": "known", "layer": "rule", "status": "built", "fix": "PR 7", "judge": ["J1-1"]}) + "\n")
    common.write(folder, gate.check(folder))
    text = report.write("chat", folder)
    assert text.startswith("# RUN #1: Experiment for Ask Voxscribe Chat") and "**RESULT: FAIL**" in text and "| love (CUT SHORT) | 00:00 to 01:00 | 3 | 3 | b | w / x |" in text and "| wrap-up | SKIPPED | 0 |" in text
    assert "| No reply within 15 s | 1 |" in text and "| Web searches | not measured |" in text and "C1 (P1): known **PR 7, built and not live**" in text
    assert "J1-2" in text and "J1-1" not in text and "not looked for yet" in text and "repair not named yet" in text
    timed = (folder / "transcript-timed.md").read_text()
    assert "**05:00:00 ET (00:00) Mara:** message 0" in timed and timed.count(" Mara:** ") == 62
    assert report.summary().read_text().count("| 1 | Ask Voxscribe Chat | 01 Jan 2027 05:00 | 20:53 | FAIL | 90.0 | 1 / 0 |") == 1


def test_one_test_at_a_time_and_a_rig_that_never_began_is_no_run(tmp_path, monkeypatch):
    import finish
    settings, results = tmp_path / "eval.json", tmp_path / "voice"
    settings.write_text(json.dumps({"work": str(tmp_path / "work"), "speed": "travel"}))
    monkeypatch.setenv("VOX_EVAL_CONFIG", str(settings))
    run = finish.begin("voice", "1", results, COMMIT, "player-model")
    assert json.loads((run / "run.json").read_text())["travel_mode"] is True and common.busy().read_text() == "voice run 1\n"
    with pytest.raises(SystemExit, match="voice run 1 is going on"):
        finish.begin("chat", "1", tmp_path / "chat", COMMIT, "player-model")
    finish.not_begun(run)
    assert common.runs(results) == [] and not common.busy().exists() and len(list(results.glob("run-probe-1-not-begun-*"))) == 1
    (common.busy().parent / "PAUSED").touch()
    with pytest.raises(SystemExit, match="paused"):
        finish.begin("voice", "1", results, COMMIT, "player-model")
    (common.busy().parent / "PAUSED").unlink()
    for n in range(1, 11):
        common.busy().unlink(missing_ok=True)
        finish.begin("voice", str(n), results, COMMIT, "player-model")
    common.busy().unlink()
    with pytest.raises(SystemExit, match="10 of 10"):
        finish.begin("voice", "11", results, COMMIT, "player-model")


def test_the_voice_is_not_done_without_a_run_in_the_room(tmp_path, heard, monkeypatch):
    gate = heard()
    monkeypatch.setattr(status, "checker", lambda _m: gate)
    for n in (1, 2, 3):
        common.write(f := voice(tmp_path / f"run-{n}"), gate.check(f))
    assert "NOT DONE" in status.table("voice", tmp_path, COMMIT) and "streak 3/3 · runs 3/10" in status.line("voice", tmp_path, COMMIT) and "room run: not yet" in status.line("voice", tmp_path, COMMIT)
    room = voice(tmp_path / "run-4-room", spoil={30: {"first_ms": 9000}})
    run_json(room, client_commit=COMMIT, room=True)
    common.write(room, gate.check(room))
    assert "room run: not yet" in status.line("voice", tmp_path, COMMIT) and "streak 3/3 · runs 3/10" in status.line("voice", tmp_path, COMMIT)         # it broke, and the streak stands
    room = voice(tmp_path / "run-5-room")
    run_json(room, client_commit=COMMIT, room=True)
    common.write(room, gate.check(room))
    assert "GATE PASSED" in status.table("voice", tmp_path, COMMIT) and "room run: passed" in status.line("voice", tmp_path, COMMIT)
    assert "room run" not in status.line("voice", tmp_path, "b" * 40)


def test_a_network_drop_is_told_apart_and_forgiven_only_when_vox_is_back_within_15_seconds(tmp_path, heard):
    def dropped(folder, zero, start, end):
        at = [(zero + timedelta(seconds=s)).isoformat() for s in (start, end)]
        (folder / "net.jsonl").write_text(json.dumps({"down": at[0], "side": "server"}) + "\n" + json.dumps({"up": at[1], "seconds": end - start}) + "\n")
    t = datetime.fromisoformat("2027-01-01T10:00:00+00:00")
    folder = chat(tmp_path / "run-1", spoil={9: {"first_ms": "15500"}})                    # asked at 184.5, answered at 200
    assert status.checker("chat").check(folder)["break_kind"] == "VOX"
    dropped(folder, t, 186, 196)
    r = status.checker("chat").check(folder)
    assert r["result"] == "pass" and r["net_recovered"][0]["recovered_after_s"] == 14.0 and r["breaks"] == []
    dropped(folder, t, 184, 196)                                                            # 16 s after the drop began
    r = status.checker("chat").check(folder)
    assert r["result"] == "fail" and r["break_kind"] == "NET"
    dropped(folder, t, 400, 410)                                                            # a drop at another time excuses nothing
    assert status.checker("chat").check(folder)["break_kind"] == "VOX"
    lost = chat(tmp_path / "run-2", spoil={9: {"answer": None, "first_ms": None, "ms": None}})
    dropped(lost, t, 186, 190)                                                              # the question was never answered
    assert status.checker("chat").check(lost)["result"] == "fail" and status.checker("chat").check(lost)["break_kind"] == "NET"
    spoken = voice(tmp_path / "v" / "run-1", spoil={30: {"first_ms": 9500}})                 # asked until 513, answered at 522.5
    rows = common.lines(spoken / "timings.jsonl")
    rows[-1] |= {"wall": "2027-01-01T10:21:00+00:00", "clock": "21:00.0"}
    (spoken / "timings.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    judge_says(spoken, spoken / "timings.jsonl", breaks=[{"at": "08:33", "what": "more than 8 s of silence"}])
    assert heard().check(spoken)["break_kind"] == "VOX"
    dropped(spoken, t, 512, 520)
    assert heard().check(spoken)["result"] == "pass" and len(heard().check(spoken)["net_recovered"]) == 2


def _timed(folder, own, **spoil):
    """A run by voice whose turns have ids, and the time that each answer itself took."""
    voice(folder, spoil={n: {"turn": f"00000000-0000-0000-0000-{n:012d}", **(spoil if n == 30 else {})} for n in range(1, 71)})
    if own is not None:
        (folder / "waits.json").write_text(json.dumps({f"00000000-0000-0000-0000-{n:012d}": ms for n, ms in own.items()}))
    return folder


@pytest.mark.parametrize("own, result, reason", [({30: 15_400}, "fail", "the answer itself began after 15.4 s"), ({30: 14_800}, "pass", None), ({30: 300}, "pass", None), (None, "pass", None)])
def test_a_line_that_covers_the_silence_excuses_no_slow_answer(tmp_path, heard, own, result, reason):
    r = heard().check(_timed(tmp_path / "run-1", own, first_ms=2600))
    assert (r["result"], r["break_reason"]) == (result, reason) and r["break_at"] == ("08:33" if reason else None)


def test_silence_is_still_a_break_whatever_the_record_says(tmp_path, heard):
    r = heard().check(_timed(tmp_path / "run-1", {30: 900}, first_ms=8980))
    assert r["result"] == "fail" and r["break_reason"] == "no sound for 9.0 s" and len(r["breaks"]) == 1


def test_the_speed_is_that_of_the_answers_and_both_numbers_are_told(tmp_path, heard):
    gate = heard()
    folder = _timed(tmp_path / "run-1", {n: 9000 for n in range(1, 71)})
    m = gate.check(folder)["measured"]
    assert (m["first_sound_ms_p95"], m["answer_ms_p95"], m["p95_last_5_min"], m["answers_by_their_own_time"]) == (700, 9000, 9000, 70)
    assert "VOX after 700 ms (only a line of waiting: the answer itself after 9000 ms)" in gate.evidence(folder)
    without = gate.check(_timed(tmp_path / "run-2", None))["measured"]
    assert "answer_ms_p95" not in without and without["p95_last_5_min"] == 700


def test_the_report_tells_both_times_or_that_one_is_not_known(tmp_path, heard, monkeypatch):
    import report

    gate = heard()
    for name, own, told in (("run-1", {n: 9000 for n in range(1, 71)}, "p50 9000 ms, p95 9000 ms, most 9000 ms (70 of 70 by their own time)"), ("run-2", None, "only the first sound is known")):
        folder = _timed(tmp_path / name, own)
        timings = folder / "timings.jsonl"
        timings.write_text(timings.read_text().replace('"kind": "end",', '"kind": "end", "clock": "21:00.0",'))        # both clocks, as the rig writes them
        assert '"clock"' in timings.read_text()
        rows = dict((r[0], r[1]) for r in report.stats(gate, folder, gate.check(folder), {}, "Mara"))
        assert rows["Until the first sound"].startswith("p50 700 ms") and told in rows["Until the answer begins"] and rows["Silences over 8 s"] == 0


def test_how_long_the_answers_took_is_asked_once_and_reading_only(tmp_path, monkeypatch):
    turn, asked = "00000000-0000-0000-0000-000000000030", []

    def run(command, **kw):
        asked.append(kw["input"])
        return type("Done", (), {"stdout": f"SET\n{turn}|9100\n"})()

    monkeypatch.setattr(common, "config", lambda: {"host": "user@server", "psql": "psql"})
    monkeypatch.setattr(common.subprocess, "run", run)
    assert common.ask_waits(tmp_path, [turn, turn]) and common.ask_waits(tmp_path, [turn]) and len(asked) == 1
    assert json.loads((tmp_path / "waits.json").read_text()) == {turn: 9100} and asked[0].startswith("SET default_transaction_read_only = on;")
    with pytest.raises(ValueError):
        common.ask_waits(tmp_path / "other", ["'; DROP TABLE x; --"])
