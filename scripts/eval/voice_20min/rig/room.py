"""A quiet room on BlackHole for as long as the evaluation runs: an exactly silent line is a dead microphone to the app."""
import time, numpy as np, sounddevice as sd
SR=48000; rng=np.random.default_rng(3); w=rng.standard_normal(SR*11); w=np.convolve(w,np.ones(6)/6,"same"); w=(w/np.sqrt((w**2).mean())*0.0008).astype("float32"); pos=[0]
i=next(i for i,d in enumerate(sd.query_devices()) if "BlackHole 2ch" in d["name"] and d["max_output_channels"]>0)
def out(x,n,ti,st): k=np.arange(pos[0],pos[0]+n)%len(w); x[:,0]=w[k]; pos[0]+=n
with sd.OutputStream(device=i,samplerate=SR,channels=1,callback=out):
    while True: time.sleep(1)
