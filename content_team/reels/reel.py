#!/usr/bin/env python3
"""Reels 剪片流程（雲端）。

步驟：
  1. transcribe  影片 → 逐字稿（含每個字的時間）＋建議剪掉的片段（停頓、贅字）
  2. render      依剪輯表輸出：
                   final.mp4      1080x1920，已燒入字幕（直接可發）
                   clean.mp4      同剪輯但沒有字幕（給 CapCut 微調）
                   captions.srt   字幕檔（CapCut：文字 → 本地字幕 → 匯入）

用法：
  python3 reel.py transcribe 影片.mp4 輸出資料夾
  python3 reel.py render 輸出資料夾 [--style chappii|xiaomuwu]
"""
import json, subprocess, sys, re
from pathlib import Path

FILLERS = ["嗯", "呃", "啊", "欸", "那個", "就是說", "然後然後", "對對對"]
GAP = 0.45          # 超過這麼久的停頓建議剪掉（秒）
PAD = 0.08          # 剪點前後保留一點空氣（秒）
MAX_CHARS = 12      # 一行字幕最多幾個字

STYLES = {
    # 主色、描邊、重點字顏色（ASS 色碼為 &HBBGGRR）
    "chappii":  {"font": "Noto Sans TC Black", "primary": "&H00FFFFFF", "outline": "&H00203D44", "hl": "&H006FD9C8"},
    "xiaomuwu": {"font": "Noto Sans TC Black", "primary": "&H00FFFFFF", "outline": "&H0020242B", "hl": "&H005AA6F2"},
}


def run(cmd):
    subprocess.run(cmd, check=True)


def probe(src):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                          "-of", "json", str(src)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def transcribe(src, outdir):
    import whisper
    outdir = Path(outdir); outdir.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    if not any(s["codec_type"] == "audio" for s in info["streams"]):
        sys.exit("這支影片沒有聲音，無法轉文字。")
    model = whisper.load_model("turbo")
    r = model.transcribe(str(src), language="zh", word_timestamps=True,
                         initial_prompt="以下是繁體中文的口說內容，包含 CHAPPii、開心茶事、小木屋鬆餅、開心果奶蓋。")
    words = [{"w": w["word"].strip(), "s": round(w["start"], 3), "e": round(w["end"], 3)}
             for seg in r["segments"] for w in seg.get("words", []) if w["word"].strip()]
    dur = float(info["format"]["duration"])
    # 建議保留的片段：去掉長停頓與贅字
    keep, cur = [], None
    for w in words:
        if w["w"] in FILLERS:
            continue
        if cur and w["s"] - cur[1] <= GAP:
            cur[1] = w["e"]
        else:
            if cur: keep.append(cur)
            cur = [w["s"], w["e"]]
    if cur: keep.append(cur)
    keep = [[max(0, round(a - PAD, 3)), min(dur, round(b + PAD, 3))] for a, b in keep]
    (outdir / "words.json").write_text(json.dumps(words, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / "edit.json").write_text(json.dumps({"source": str(Path(src).resolve()), "keep": keep,
                                                   "highlight": [], "fix": {}}, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / "transcript.txt").write_text(r["text"], encoding="utf-8")
    print(f"逐字稿完成：{len(words)} 字，原長 {dur:.1f}s，建議保留 {sum(b-a for a,b in keep):.1f}s")


def remap(words, keep):
    """把原始時間換算成剪輯後的時間，只留下保留片段裡的字。"""
    out, offset = [], 0.0
    for a, b in keep:
        for w in words:
            if w["s"] >= a and w["e"] <= b + 0.01 and w["w"] not in FILLERS:
                out.append({"w": w["w"], "s": w["s"] - a + offset, "e": w["e"] - a + offset})
        offset += b - a
    return out


def lines(words, fix):
    text_fix = lambda t: fix.get(t, t)
    groups, cur = [], []
    for w in words:
        cur.append(w)
        joined = "".join(x["w"] for x in cur)
        if len(joined) >= MAX_CHARS or re.search(r"[，。！？,.!?]$", w["w"]):
            groups.append(cur); cur = []
    if cur: groups.append(cur)
    res = []
    for g in groups:
        t = re.sub(r"[，。,.]$", "", text_fix("".join(x["w"] for x in g)))
        res.append({"t": t, "s": g[0]["s"], "e": g[-1]["e"]})
    for i in range(len(res) - 1):           # 字幕之間不留空檔
        res[i]["e"] = max(res[i]["e"], min(res[i + 1]["s"], res[i]["e"] + 0.6))
    return res


def ts(t, sep=","):
    h, m, s = int(t // 3600), int(t % 3600 // 60), t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", sep) if sep == "," else f"{h}:{m:02d}:{s:05.2f}"


def render(outdir, style="chappii"):
    outdir = Path(outdir)
    edit = json.loads((outdir / "edit.json").read_text(encoding="utf-8"))
    words = json.loads((outdir / "words.json").read_text(encoding="utf-8"))
    st = STYLES[style]
    caps = lines(remap(words, edit["keep"]), edit.get("fix", {}))
    # SRT（給 CapCut）
    (outdir / "captions.srt").write_text("\n".join(
        f"{i}\n{ts(c['s'])} --> {ts(c['e'])}\n{c['t']}\n" for i, c in enumerate(caps, 1)), encoding="utf-8")
    # ASS（燒入字幕）
    hl = edit.get("highlight", [])
    def color(t):
        for h in hl:
            t = t.replace(h, "{\\c" + st["hl"] + "&}" + h + "{\\c" + st["primary"] + "&}")
        return t
    ass = ["[Script Info]", "PlayResX: 1080", "PlayResY: 1920", "ScaledBorderAndShadow: yes", "",
           "[V4+ Styles]",
           "Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV",
           f"Style: Cap,{st['font']},92,{st['primary']},{st['outline']},&H80000000,0,1,7,2,2,80,80,620", "",
           "[Events]", "Format: Layer,Start,End,Style,Text"]
    ass += [f"Dialogue: 0,{ts(c['s'], '.')},{ts(c['e'], '.')},Cap,{{\\fad(60,0)}}{color(c['t'])}" for c in caps]
    (outdir / "captions.ass").write_text("\n".join(ass), encoding="utf-8")
    # 剪接：select 保留片段 → 直式 1080x1920（裁切置中）→ 聲音標準化
    sel = "+".join(f"between(t,{a},{b})" for a, b in edit["keep"])
    vf = (f"select='{sel}',setpts=N/FRAME_RATE/TB,scale=1080:1920:force_original_aspect_ratio=increase,"
          f"crop=1080:1920,fps=30")
    af = f"aselect='{sel}',asetpts=N/SR/TB,highpass=f=80,afftdn=nf=-25,loudnorm=I=-14:TP=-1.5:LRA=11"
    src = edit["source"]
    run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", vf, "-af", af, "-c:v", "libx264", "-preset", "medium",
         "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
         str(outdir / "clean.mp4")])
    run(["ffmpeg", "-v", "error", "-y", "-i", str(outdir / "clean.mp4"), "-vf", f"ass={outdir / 'captions.ass'}",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy",
         "-movflags", "+faststart", str(outdir / "final.mp4")])
    print(f"完成：{outdir}/final.mp4、clean.mp4、captions.srt（{len(caps)} 句字幕）")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "transcribe":
        transcribe(sys.argv[2], sys.argv[3])
    elif cmd == "render":
        style = sys.argv[sys.argv.index("--style") + 1] if "--style" in sys.argv else "chappii"
        render(sys.argv[2], style)
    else:
        print(__doc__)
