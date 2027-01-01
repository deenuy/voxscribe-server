"""The person in a long conversation with Vox: stays running, says each line as soon as Vox is quiet, and gives the reply back at once.

    python talk.py <run folder>       the talker, begun by ../runner.py start. Listens on talk.sock, logs to <run folder>/timings.jsonl
    ../runner.py send '{"say": ".."}' one line (see the commands in Talker.do)

Times come from the sound: left what Vox hears, right what Vox says, both on the host clock. What Vox heard and said as text is read from the engine's rows."""
import json, os, re, shutil, signal, socket, subprocess, sys, threading, time, datetime as dt
from pathlib import Path
V = Path(os.environ["VOX_EVAL_WORK"]); sys.path.insert(0, str(Path(__file__).resolve().parent)); os.chdir(V)
CFG = json.loads(Path(os.environ.get("VOX_EVAL_CONFIG", "~/.voxscribe/eval.json")).expanduser().read_text())
SOCK = V / "talk.sock"; VOICE = CFG.get("say_voice", "Daniel"); DEAD_S = 8.0; IDLE_FILL_S = 9.0; LATE = re.compile(r"^\s*(?:one moment|let me see|give me a second|let me think)\b", re.I)

class DB:
    """One psql kept open on the server, reading only."""
    SEP = "\x1f"
    def __init__(self): self.lock = threading.Lock(); self.p = None
    def _open(self):
        self.p = subprocess.Popen(["ssh", CFG["host"], f'PGOPTIONS="-c default_transaction_read_only=on" {CFG["psql"]} -X -q -A -t -F "$(printf "\\037")" -d {CFG.get("database", "voxscribe")}'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
    def rows(self, sql):
        with self.lock:
            if self.p is None or self.p.poll() is not None: self._open()
            self.p.stdin.write(sql + ";\n\\echo __END__\n"); self.p.stdin.flush(); out = []
            while (line := self.p.stdout.readline()):
                if line.strip() == "__END__": return out
                if line.strip(): out.append(line.rstrip("\n").split(self.SEP))
            self.p = None; return out
    def turns(self, since_iso):
        return [dict(zip(("id", "session", "n", "heard", "reply", "category", "cut", "at"), r)) for r in self.rows(
            "select t.id, t.meeting_id, t.turn_n, translate(coalesce(t.user_text,''),E'\\n\\r','  '), translate(coalesce(r.text,''),E'\\n\\r','  '), coalesce(r.gate_category,''), coalesce(r.barge_in::text,''), t.started_at "
            f"from turns t left join replies r on r.meeting_id=t.meeting_id and r.turn_n=t.turn_n where t.started_at > '{since_iso}' order by t.started_at limit 8")]

def iso(wall): return dt.datetime.fromtimestamp(wall, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
def longer_than(segs, least): return next((a for a, b in segs if b - a >= least), None)

class Talker:
    """`r` is the rig: now(), segments(since, gap), say(text, voice, level), clean(since). `db` gives the turns since a moment."""
    def __init__(self, r, db, log, wall):
        self.r, self.db, self.log, self.wall = r, db, log, wall
        self.zero = None; self.n = 0; self.session = None; self.last_end = 0.0; self.expect_s = 0.0; self.waiting = False; self.fill = []; self.missed = []; self.breaks = []
    def clock(self, t):
        if self.zero is None: return "--:--"
        s = max(0, t - self.zero); return f"{int(s // 60):02d}:{s % 60:04.1f}"
    def quiet(self, gap, most=45):
        """Waits until Vox has been quiet for `gap` s. The look goes back to the last line that was said, never further, so its cost stays the same."""
        end = self.r.now() + most
        while self.r.now() < end:
            segs = self.r.segments(self.last_end)
            if not segs: return self.last_end
            if self.r.now() - segs[-1][1] > gap: return segs[-1][1]
            time.sleep(0.03)
        return None
    def wake(self):
        for k in range(4):
            s, e = self.r.say("Hey Vox", VOICE); self.zero = s if self.zero is None else self.zero; end = self.r.now() + 6
            while self.r.now() < end:
                if (g := self.r.segments(e - 0.2)): time.sleep(0.75); self.last_end = self.r.now(); return {"woke": True, "tries": k + 1, "cue_ms": round((g[0][0] - e) * 1000), "at": self.clock(s)}
                time.sleep(0.03)
            time.sleep(1.5)
        return {"woke": False}
    def answer(self, s, e, wall_s, extra):
        """From the end of a line to the reply: its first sound, its words."""
        out = {"n": self.n, "at": self.clock(s), **extra}; first = row = None; dead = False; t_end = self.r.now() + 40; polled = 0
        while self.r.now() < t_end:
            if first is None: first = longer_than(self.r.segments(e + 0.05), 0.4)
            if self.r.now() - polled > 0.4:
                polled = self.r.now(); got = self.db.turns(iso(wall_s)); row = got[-1] if got else None
            if first is None and not dead and self.r.now() - e > DEAD_S: dead = True; self.breaks.append((self.clock(e), "no sound for 8 s")); out["BREAK"] = "no sound for 8 s"
            if row and row["category"] not in ("", "pending") and (first is not None or self.r.now() - e > DEAD_S + 6): break
            if dead and row is None and self.r.now() - e > 14: break
            time.sleep(0.04)
        if row:
            if self.session and row["session"] != self.session: out["NEW_SESSION"] = True; self.breaks.append((self.clock(e), "another conversation: the session had ended"))
            self.session = row["session"]; out |= {"heard": row["heard"], "vox": row["reply"], "cat": row["category"], "turn": row["id"], "session": row["session"][:8], "engine_n": row["n"], "late_line": bool(LATE.match(row["reply"]))}; self.expect_s = len(row["reply"].split()) / 2.6
        else: out["NO_ROW"] = True; self.expect_s = 0
        out |= {"first_ms": None if first is None else round((first - e) * 1000), "line_s": round(e - s, 2), "clean": self.r.clean(s - 0.05), "s": round(s, 3), "e": round(e, 3)}; self.last_end, self.waiting = e, True
        return out
    def line(self, c, filler=False):
        text = c["say"]; self.r.prepare(text); "then" in c and self.r.prepare(c["then"]); end = self.quiet(c.get("gap", 1.5))       # between two clauses Vox can be quiet for more than a second
        self.n += 1; self.waiting = False; wall_s = self.wall() - 0.3; s, e = self.r.say(text, VOICE, c.get("level", "normal")); slow = {}
        if "then" in c:                         # a pause in the middle of a sentence
            e0 = e; time.sleep(max(0, e0 + c["pause"] - self.r.now())); _, e = self.r.say(c["then"], VOICE, c.get("level", "normal")); slow = {"then": c["then"], "pause_s": c["pause"], "took_over": any(a < e and b - a > 0.4 for a, b in self.r.segments(e0 + 0.05))}
        out = self.answer(s, e, wall_s, {"said": text, **slow, "topic": c.get("topic", ""), "after_vox_s": None if end is None else round(s - end, 2), **({"filler": True} if filler else {})}); self.log(out)
        if "mmhm" in c and out.get("first_ms") is not None: self.log(m := self.over(c.get("mmhm_text", "mm-hm"), e + out["first_ms"] / 1000, c["mmhm"], "quiet", back=True)); out["mmhm"] = m
        if "cut" in c and out.get("first_ms") is not None: self.log(m := self.over(c["cut_text"], e + out["first_ms"] / 1000, c["cut"], "normal", back=False)); out["cut"] = m
        return out
    def over(self, text, f, after, level, back):
        """Said while Vox speaks. `back`: a mm-hm, and Vox is to go on. Else it is to stop and answer."""
        self.r.prepare(text)
        while self.r.now() < f + after: time.sleep(0.005)
        talking = bool(self.r.segments(self.r.now() - 0.4)); wall_s = self.wall() - 0.3; s, e = self.r.say(text, VOICE, level)
        if back:
            time.sleep(2.2); g = self.r.segments(s - 0.05, gap=0.18); gone = [x for x in g if x[1] > e + 0.3]
            return {"kind": "mmhm", "at": self.clock(s), "was_speaking": talking, "went_on": bool(gone), "vox_after": g[:4], "turn_made": len(self.db.turns(iso(wall_s))) > 0, "clean": self.r.clean(s - 0.05)}
        self.n += 1; first_end = None; t = self.r.now() + 3
        while self.r.now() < t and first_end is None:
            g = self.r.segments(s - 0.05, gap=0.18)
            if g and g[0][0] <= s + 0.1 and self.r.now() - g[0][1] > 0.25: first_end = g[0][1]
            time.sleep(0.03)
        frm = max(e, first_end or 0); out = self.answer(s, frm, wall_s, {"kind": "cut", "said": text, "was_speaking": talking, "stop_ms": None if first_end is None else round((first_end - s) * 1000)})
        if out.get("first_ms") is not None: out["first_ms"] = round(out["first_ms"] + (frm - e) * 1000)
        return out
    def idle(self):
        """Nobody gave a line for too long after Vox ended: something of the prepared ones is said, so that the rig never ends the conversation."""
        if not self.waiting or not self.fill: return
        segs = self.r.segments(self.last_end); now = self.r.now(); end = segs[-1][1] if segs else self.last_end
        if now - end > IDLE_FILL_S and now - self.last_end > self.expect_s + 3: self.missed.append(self.line({"say": self.fill.pop(0), "topic": "filler"}, filler=True))
    def do(self, c):
        if "fill" in c: self.fill = list(c["fill"])
        if "wake" in c: out = self.wake(); self.log({"kind": "wake", **out})
        elif "say" in c: out = self.line(c)
        elif "status" in c: out = {"clock": self.clock(self.r.now()), "n": self.n, "breaks": self.breaks, "fill_left": len(self.fill)}
        else: out = {}
        if self.missed: out = {"while_you_were_away": self.missed, **out}; self.missed = []
        return out

def serve(folder):
    import rig
    class R(rig.Rig):
        """The rig, with the left side placed by its time stamps, and the time taken from the host clock: a lost block moves nothing."""
        lost = 0
        def _in(self, k, buf, x, ti):
            if k not in self.t0: self.t0[k] = ti.inputBufferAdcTime; self.wall0 = time.time()
            n = len(x); j = int(round((ti.inputBufferAdcTime - self.t0[k]) * rig.SR))
            if abs(j - self.uend) < 240: j = self.uend
            else: self.lost += 1
            if 0 <= j and j + n < len(self.ubuf): self.ubuf[j:j + n] = x[:, 0]; self.uend = j + n
        def now(self): return self.iu.time - self.t0["u"] if "u" in self.t0 else 0.0
        def prepare(self, text): rig.tts(text, VOICE)
    r = R(); d = Path(folder); (d / "screenshots").mkdir(parents=True, exist_ok=True); f = open(d / "timings.jsonl", "a", buffering=1)
    log = lambda o: f.write(json.dumps({"wall": dt.datetime.now().isoformat(timespec="milliseconds"), **o}, ensure_ascii=False) + "\n")
    tk = Talker(r, DB(), log, time.time); tk.db.rows("select 1"); log({"kind": "start", "voice": VOICE, "room": "quiet"}); stop = threading.Event()
    last_picture = [b""]
    def shots():
        while not stop.wait(1 if tk.zero is None else 120):
            if tk.zero is None: continue
            p = d / "screenshots" / f"{tk.clock(r.now())[:5].replace(':', 'm')}.jpg"; f = V / "shot.png"        # only the bar with the state of Vox: no mail, no calendar
            subprocess.run(["screencapture", "-x", "-o", f"-l{os.environ.get('VOX_EVAL_WINDOW') or 0}", str(f)], stderr=subprocess.DEVNULL)
            if f.exists(): subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "55", "--cropToHeightWidth", *CFG.get("crop", ["112", "1044"]), "--cropOffset", *CFG.get("crop_at", ["0", "1980"]), str(f), "--out", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); f.unlink()
            if p.exists():                          # the pictures of runs 1 and 2 were all one old image, and nobody noticed
                seen = p.read_bytes(); log({"kind": "picture", "clock": tk.clock(r.now()), "same_as_before": seen == last_picture[0]}); print("PICTURE IS THE SAME AS BEFORE" if seen == last_picture[0] else "picture ok", flush=True); last_picture[0] = seen
    def save(*_):
        if stop.is_set(): return
        stop.set(); a = max(0, (tk.zero or 0) - 1); p = r.save(d.name, a, r.now()); subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "96000", str(p), str(d / "audio.m4a")]); shutil.move(str(p), str(d / "audio.wav"))
        log({"kind": "end", "clock": tk.clock(r.now()), "breaks": tk.breaks, "lost_blocks": r.lost, "zero_in_wav_s": round((tk.zero or 0) - a, 3)}); print("saved", flush=True)
    def battery():
        """At 12 percent the sound is given back: nobody is there to plug the MacBook in."""
        while not stop.wait(20):
            m = re.search(r"(\d+)%", subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout); left = int(m[1]) if m else 100
            if left <= 12:
                log({"kind": "battery", "percent": left}); tk.breaks.append((tk.clock(r.now()), "the battery was empty")); save(); subprocess.run([str(V / "restore.sh")], stdout=subprocess.DEVNULL); SOCK.unlink(missing_ok=True); os._exit(3)
    threading.Thread(target=battery, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: (save(), SOCK.unlink(missing_ok=True), os._exit(0))); threading.Thread(target=shots, daemon=True).start()
    import atexit; atexit.register(save)            # also when a fault of the rig itself ends it
    SOCK.unlink(missing_ok=True); srv = socket.socket(socket.AF_UNIX); srv.bind(str(SOCK)); srv.listen(4); srv.settimeout(0.15); print("ready", flush=True)
    while True:
        try: conn, _ = srv.accept()
        except TimeoutError: tk.idle(); continue
        conn.settimeout(10)
        try: c = json.loads(conn.makefile().readline()); assert isinstance(c, dict)
        except (ValueError, OSError, AssertionError) as x: log({"kind": "no_command", "why": type(x).__name__}); conn.close(); continue      # nobody's mistake may end a recording
        conn.settimeout(None)
        if "end" in c: save(); conn.sendall((json.dumps({"saved": str(d)}) + "\n").encode()); conn.close(); break
        try: out = tk.do(c)
        except Exception as x: out = {"FAULT": f"{type(x).__name__}: {x}"}; log(out)
        try: conn.sendall((json.dumps(out, ensure_ascii=False) + "\n").encode())
        except OSError: pass
        conn.close()
    r.close(); SOCK.unlink(missing_ok=True); os._exit(0)
if __name__ == "__main__": serve(sys.argv[1])
