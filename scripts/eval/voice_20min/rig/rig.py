"""Plays test speech to Vox over BlackHole and records both sides on one clock. Left: what Vox hears. Right: what Vox says.
In the run in the room the loudspeaker plays it into the real microphone, and the left side has the room in it, Vox's own voice too."""
import hashlib, os, subprocess, threading, time, wave
from pathlib import Path
import numpy as np, sounddevice as sd
HERE = Path(os.environ["VOX_EVAL_WORK"]); SR = 48000            # the folder with tap.raw, never in the repository
for _d in ("utt", "out"): (HERE / _d).mkdir(parents=True, exist_ok=True)
D = sd.query_devices()
def dev(name, kind): return next(i for i, d in enumerate(D) if name in d["name"] and d[f"max_{kind}_channels"] > 0)
LEVEL = {"normal": 0.07, "quiet": 0.02, "far": 0.03, "loud": 0.12, "soft": 0.012}
rng = np.random.default_rng(7)

def _read(p):
    with wave.open(str(p)) as w: return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype("float32") / 32768
def tts(text, voice="Samantha", rate=None):
    """The speech with the quiet at both ends cut off, at an RMS of 1 over its voiced part."""
    p = HERE / "utt" / (hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:12] + ".wav")
    if not p.exists():
        subprocess.run(["say", "-v", voice, *(["-r", str(rate)] if rate else []), "-o", str(p), "--data-format=LEI16@48000", text], check=True)
    a = _read(p); lvl = np.abs(a) > 0.01 * np.abs(a).max(); on = np.where(lvl)[0]; a = a[on[0]:on[-1] + 1]
    fr = a[:len(a) // 480 * 480].reshape(-1, 480); r = np.sqrt((fr ** 2).mean(1)); v = r[r > 0.1 * r.max()]
    return a / np.sqrt((v ** 2).mean())
def far(a):
    n = int(0.45 * SR); ir = rng.standard_normal(n) * np.exp(-np.arange(n) / (0.09 * SR)) * 0.035; ir[0] = 0.6
    out = np.fft.irfft(np.fft.rfft(a, len(a) + n) * np.fft.rfft(ir, len(a) + n))[:len(a) + int(0.15 * SR)]; return (out / np.sqrt((out ** 2).mean()) * 0.8).astype("float32")
def babble(seconds=60):
    """Café: eight voices reading made-up sentences at once, and a hum. RMS 1."""
    lines = ["The bakery on the corner opens before seven and the bread is gone by nine.", "She said the train was late again so they walked along the river instead.", "Two coffees and a slice of the lemon cake please, and could we sit by the window.",
             "He painted the fence green and the neighbours never quite got used to it.", "We drove north for three hours and saw nothing but pine trees and rain.", "The match went to extra time and nobody in the room could sit still.",
             "My sister grows tomatoes on her balcony and gives most of them away.", "They closed the old cinema last spring and turned it into a climbing hall."]
    voices = ["Samantha", "Daniel", "Karen", "Moira", "Tessa", "Rishi", "Fred", "Kathy"]; out = np.zeros(seconds * SR, "float32")
    for k, v in enumerate(voices):
        one = np.concatenate([np.concatenate([tts(lines[(k + j) % 8], v), np.zeros(int(0.3 * SR), "float32")]) for j in range(4)]); one = np.roll(np.tile(one, len(out) // len(one) + 1)[:len(out)], k * 31337); out += one * (0.6 + 0.1 * (k % 4))
    out += np.convolve(rng.standard_normal(len(out)), np.ones(200) / 200, "same") * 3
    return (out / np.sqrt((out ** 2).mean())).astype("float32")

class Rig:
    def __init__(self):
        self.lock = threading.Lock(); self.ubuf = np.zeros(SR * 60 * 75, 'float32'); self.uend = 0; self.played = []; self.t0 = {}; self.q = []; self.pos = 0; self.dac0 = None; self.bed = None; self.bedgain = 0; self.wall0 = time.time()
        self.room = (rng.standard_normal(SR * 7) * 0.0).astype("float32")
        self.iu = sd.InputStream(device=dev(os.environ.get("VOX_EVAL_MIC", "BlackHole 2ch"), "input"), samplerate=SR, channels=1, latency=0.04, callback=lambda x, n, ti, st: self._in("u", None, x, ti))
        self.tapfile = open(HERE / "tap.raw", "rb"); self.tapfile.seek(0, 2); self.part = b""; self.sync = False; self.vbuf = np.zeros(SR * 60 * 75, "float32"); self.vend = 0
        self.o = sd.OutputStream(device=dev(os.environ.get("VOX_EVAL_SPEAKER", "BlackHole 2ch"), "output"), samplerate=SR, channels=1, latency=0.04, callback=self._out)
        self.iu.start(); self.o.start(); [time.sleep(0.05) for _ in range(60) if 'u' not in self.t0]; time.sleep(0.4); self._pull(); assert self.sync, 'no tap'
    def _pull(self):
        """What the tap wrote since: each block goes to its place on the time line, by the host clock."""
        self.part += self.tapfile.read()
        if not self.sync:                               # the file is joined in the middle: find the head of a block
            now = self.iu.time
            for i in range(0, min(len(self.part) - 12, 9000)):
                h = np.frombuffer(self.part[i:i + 8], "<f8")[0]; n = int.from_bytes(self.part[i + 8:i + 12], "little")
                if abs(h - now) < 90 and 0 < n < 5000: self.part = self.part[i:]; self.sync = True; break
            else: return
        i = 0
        while i + 12 <= len(self.part):
            h = np.frombuffer(self.part[i:i + 8], "<f8")[0]; n = int.from_bytes(self.part[i + 8:i + 12], "little")
            if i + 12 + 4 * n > len(self.part): break
            j = int(round((h - self.t0["u"]) * SR)); a = np.frombuffer(self.part[i + 12:i + 12 + 4 * n], "<f4"); i += 12 + 4 * n
            if j >= 0 and j + n < len(self.vbuf): self.vbuf[j:j + n] = a; self.vend = max(self.vend, j + n)
        self.part = self.part[i:]
    def _in(self, k, buf, x, ti):
        if k not in self.t0: self.t0[k] = ti.inputBufferAdcTime; self.wall0 = time.time() if k == "u" else self.wall0
        n = len(x); self.ubuf[self.uend:self.uend + n] = x[:, 0]; self.uend += n
    def _out(self, x, n, ti, st):
        i = np.arange(self.pos, self.pos + n); y = self.room[i % len(self.room)].copy()
        if self.bed is not None: y += self.bed[i % len(self.bed)] * self.bedgain
        with self.lock:
            for e in self.q:
                a = e["a"]; j = e["at"]
                if e["dac"] is None: e["dac"] = ti.outputBufferDacTime
                y[:max(0, min(n, len(a) - j))] += a[j:j + n]; e["at"] += n
            self.q = [e for e in self.q if e["at"] < len(e["a"])]
        x[:, 0] = np.clip(y, -1, 1); self.pos += n
    # one time line: seconds since the first sample of the left side
    def now(self): return self.uend / SR
    def play(self, a, level="normal", wait=True):
        g = LEVEL[level] if isinstance(level, str) else level; e = {"a": (a * g).astype("float32"), "at": 0, "dac": None}
        with self.lock: self.q.append(e)
        while e["dac"] is None: time.sleep(0.002)
        s = e["dac"] - self.t0["u"]; end = s + len(a) / SR
        self.played.append((s, e['a']))
        if wait: time.sleep(max(0, end - self.now() + 0.01))
        return s, end
    def say(self, text, voice="Samantha", level="normal", rate=None, wait=True):
        a = tts(text, voice, rate); return self.play(far(a) if level == "far" else a, level, wait)
    def vox(self, since=0.0):
        """10 ms levels of what Vox says, from `since` on: (times, rms)."""
        self._pull(); k = max(0, int(since * SR)); a = self.vbuf[k:self.vend]; a = a[:len(a) // 480 * 480].reshape(-1, 480)
        return since + np.arange(len(a)) * 0.01, np.sqrt((a ** 2).mean(1)) if len(a) else np.zeros(0)
    def segments(self, since=0.0, gap=0.35, floor=0.0015):
        t, r = self.vox(since); on = t[r > floor]; out = []
        for x in on:
            if out and x - out[-1][1] <= gap: out[-1][1] = x + 0.01
            else: out.append([x, x + 0.01])
        return [(round(float(a), 3), round(float(b), 3)) for a, b in out if b - a > 0.03]
    def wait_speech(self, since, timeout=12, least=0.7):
        """The first thing of Vox that lasts longer than a sound signal. -> its start, or None."""
        end = self.now() + timeout
        while self.now() < end:
            for a, b in self.segments(since):
                if b - a >= least: return a
            time.sleep(0.04)
        return None
    def wait_quiet(self, since, quiet=1.3, timeout=60):
        end = self.now() + timeout
        while self.now() < end:
            s = self.segments(since)
            if s and self.now() - s[-1][1] > quiet: return s[-1][1]
            time.sleep(0.05)
        return None
    def clean(self, since):
        """The worst likeness between what was played since then and what reached the line, piece by piece: 1 is unharmed."""
        worst = 1.0; bed = self.bed is not None
        for s, a in self.played:
            if s < since: continue
            k = int(round(s * SR)); rec = self.ubuf[max(0, k - 2400):k + len(a) + 2400]
            if len(rec) < len(a) or bed: continue
            n = 1 << (len(rec) + len(a)).bit_length(); c = np.fft.irfft(np.fft.rfft(rec, n) * np.conj(np.fft.rfft(a, n)), n)[:len(rec) - len(a) + 1]; o = int(np.argmax(np.abs(c)))
            for q in range(0, len(a) - 4800, 4800):
                x, y = a[q:q + 4800], rec[o + q:o + q + 4800]
                if (x ** 2).mean() > (0.004) ** 2: worst = min(worst, float((x * y).sum() / (np.sqrt((x ** 2).sum() * (y ** 2).sum()) + 1e-9)))
        return round(worst, 3)
    def noise(self, bed, gain): self.bed, self.bedgain = bed, gain
    def save(self, name, a, b):
        self._pull(); i, j = max(0, int(a * SR)), min(int(b * SR), self.uend); L = self.ubuf[i:j].copy(); R = self.vbuf[i:j]; n = min(len(L), len(R))
        x = np.column_stack([L[:n], R[:n]])[:n // 2 * 2].reshape(-1, 2, 2).mean(1); p = HERE / "out" / f"{name}.wav"
        with wave.open(str(p), "wb") as w: w.setnchannels(2); w.setsampwidth(2); w.setframerate(24000); w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        return p
    def close(self):
        [(s.stop(), s.close()) for s in (self.o, self.iu)]
