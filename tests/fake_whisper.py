"""Stand-in for whisper-cli in tests: same arguments, same output files, scripted words."""
import json
import os
import sys
import time

a = sys.argv[1:]
arg = {a[i]: a[i + 1] for i in range(len(a) - 1) if a[i].startswith("-")}
wav, out, model = arg["-f"], arg["-of"], arg["-m"]
assert os.path.isfile(model), "no model"
with open(wav, "rb") as f:
    assert f.read(4) == b"RIFF", "not a wav"
dur = int((os.path.getsize(wav) - 44) / 32000 * 1000)          # 16 kHz mono 16-bit
if os.environ.get("PYDM_FAKE_SLOW"):
    for i in range(300):
        sys.stderr.write(f"whisper_print_progress_callback: progress = {i // 3:3d}%\n")
        sys.stderr.flush()
        time.sleep(0.1)
for p in (25, 50, 75, 100):
    sys.stderr.write(f"whisper_print_progress_callback: progress = {p:3d}%\n")
topic = ("today we study gradient descent and backpropagation" if dur > 7000 else
         "this short talk covers gradient boosting trees")
segs = [(0, 1500, " Welcome to the lecture."), (1500, 2000, " [Music]"),
        (2000, 4000, " " + topic),
        (4000, dur, " الشبكات العصبية <script>alert(1)</script> the end")]
data = {"params": {"model": model, "language": arg.get("-l", "auto")},
        "result": {"language": "en"},
        "transcription": [{"timestamps": {"from": "x", "to": "y"},
                           "offsets": {"from": s, "to": e}, "text": t} for s, e, t in segs]}
with open(out + ".json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)
