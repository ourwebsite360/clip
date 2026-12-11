#!/usr/bin/env python3
"""
Shorts Clipper - turns a section of a video into a 1080x1920 YouTube Short with:
  * blurred-background 9:16 framing (or centre crop)
  * word-by-word animated captions (Whisper, highlighted word in gold)
  * optional AI voice-over (edge-tts, free)
  * optional background music with auto-ducking + intro sound effect
  * loudness normalised to -14 LUFS, high-quality H.264 export
"""
import argparse, asyncio, glob, json, os, random, re, shutil, subprocess, sys, tempfile

W, H = 1080, 1920
GOLD = "&H0037AFD4&"      # #D4AF37 in ASS BGR
WHITE = "&H00FFFFFF&"


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def probe_duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(path)])
    return float(json.loads(out)["format"]["duration"])


def has_audio(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index", "-of", "json", str(path)])
    return bool(json.loads(out)["streams"])


# ---------------------------------------------------------------- download / cut
def get_source(args, tmp):
    if args.input:
        return args.input
    out = os.path.join(tmp, "source.%(ext)s")
    cmd = ["yt-dlp", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
           "--merge-output-format", "mp4", "--no-playlist", "-o", out]
    if args.cookies and os.path.exists(args.cookies):
        cmd += ["--cookies", args.cookies]
    cmd.append(args.url)
    run(cmd)
    return glob.glob(os.path.join(tmp, "source.*"))[0]


def cut(src, start, end, dst):
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start:
        cmd += ["-ss", start]
    cmd += ["-i", src]
    if end:
        # -to relative to input seek point
        cmd += ["-t", str(ts(end) - ts(start or "0"))]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
            "-c:a", "aac", "-b:a", "192k", dst]
    run(cmd)


def ts(s):
    parts = [float(p) for p in str(s).split(":")]
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec


# ---------------------------------------------------------------- voice-over
def make_voiceover(text, voice, rate, dst):
    import edge_tts

    async def go():
        await edge_tts.Communicate(text, voice, rate=rate).save(dst)
    asyncio.run(go())


# ---------------------------------------------------------------- captions
def transcribe(audio_path, model_size, language):
    from faster_whisper import WhisperModel
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        audio_path, word_timestamps=True, vad_filter=True,
        language=language or None, beam_size=5)
    words = []
    for seg in segments:
        for w in seg.words or []:
            t = w.word.strip()
            if t:
                words.append({"t": t, "s": w.start, "e": w.end})
    print(f"Transcribed {len(words)} words (lang={info.language})")
    return words


def ass_time(sec):
    sec = max(sec, 0)
    h = int(sec // 3600); m = int(sec % 3600 // 60); s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def chunk_words(words, max_words=3, max_gap=0.6):
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w["s"] - cur[-1]["e"] > max_gap
                    or re.search(r"[.!?,;:]$", cur[-1]["t"])):
            chunks.append(cur); cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def clean(t):
    return re.sub(r"[{}\\]", "", t).upper()


def build_ass(words, dst, hook=None, hook_secs=3.0, font="Montserrat ExtraBold",
              size=88, margin_v=620, hl=GOLD):
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cap,{font},{size},{WHITE},{WHITE},&H00000000&,&H96000000&,-1,0,0,0,100,100,0,0,1,7,3,2,60,60,{margin_v},1
Style: Hook,{font},{int(size*0.8)},{hl},{hl},&H00000000&,&H96000000&,-1,0,0,0,100,100,0,0,1,7,3,8,70,70,260,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    ev = []
    if hook:
        h = clean(hook)
        ev.append(f"Dialogue: 1,{ass_time(0)},{ass_time(hook_secs)},Hook,,0,0,0,,"
                  f"{{\\fad(200,300)\\fscx80\\fscy80\\t(0,250,\\fscx100\\fscy100)}}{h}")
    for chunk in chunk_words(words):
        for i, w in enumerate(chunk):
            start = w["s"]
            end = chunk[i + 1]["s"] if i + 1 < len(chunk) else w["e"] + 0.05
            parts = []
            for j, x in enumerate(chunk):
                if j == i:
                    parts.append(f"{{\\c{hl}\\fscx118\\fscy118}}{clean(x['t'])}{{\\r}}")
                else:
                    parts.append(clean(x["t"]))
            ev.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,"
                      f"{{\\fad(40,0)}}{' '.join(parts)}")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(ev) + "\n")


# ---------------------------------------------------------------- render
def pick_music(arg):
    if not arg:
        return None
    if arg == "random":
        files = glob.glob("assets/music/*.mp3") + glob.glob("assets/music/*.wav") \
            + glob.glob("assets/music/*.m4a")
        return random.choice(files) if files else None
    return arg if os.path.exists(arg) else None


def render(clip, ass, voice, music, sfx, args, dst, dur):
    inputs = ["-i", clip]
    idx = 1
    v_idx = m_idx = s_idx = None
    if voice:
        inputs += ["-i", voice]; v_idx = idx; idx += 1
    if music:
        inputs += ["-stream_loop", "-1", "-i", music]; m_idx = idx; idx += 1
    if sfx:
        inputs += ["-i", sfx]; s_idx = idx; idx += 1

    # ---- video graph
    if args.framing == "crop":
        vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
              f"crop={W}:{H}")
    else:
        vf = (f"[0:v]split=2[bg][fg];"
              f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"boxblur=40:6,eq=brightness=-0.12:saturation=1.1[b];"
              f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease[f];"
              f"[b][f]overlay=(W-w)/2:(H-h)/2")
    vf += (",eq=contrast=1.06:saturation=1.08,unsharp=5:5:0.6,"
           f"fps=30,format=yuv420p,ass={ass}[v]")

    # ---- audio graph
    a = []
    speech_parts = []
    if has_audio(clip):
        og = 0.0 if (voice and args.mute_original) else (args.orig_volume if voice else 1.0)
        if og > 0:
            a.append(f"[0:a]volume={og}[orig]"); speech_parts.append("[orig]")
    if voice:
        a.append(f"[{v_idx}:a]volume=1.15[vo]"); speech_parts.append("[vo]")
    if speech_parts:
        if len(speech_parts) > 1:
            a.append("".join(speech_parts) + f"amix=inputs={len(speech_parts)}:normalize=0[speech]")
        else:
            a.append(f"{speech_parts[0]}anull[speech]")
    final = "speech"
    if music and speech_parts:
        a.append("[speech]asplit=2[sp1][sp2]")
        a.append(f"[{m_idx}:a]volume={args.music_volume},atrim=0:{dur}[mus]")
        a.append("[mus][sp1]sidechaincompress=threshold=0.04:ratio=10:attack=20:release=500[duck]")
        a.append("[duck][sp2]amix=inputs=2:normalize=0[mix]")
        final = "mix"
    elif music:
        a.append(f"[{m_idx}:a]volume={args.music_volume * 2.5},atrim=0:{dur}[mix]")
        final = "mix"
    if sfx:
        a.append(f"[{s_idx}:a]volume=0.9[fx]")
        a.append(f"[{final}][fx]amix=inputs=2:normalize=0:duration=longest[mixfx]")
        final = "mixfx"
    a.append(f"[{final}]loudnorm=I=-14:TP=-1.5:LRA=11,"
             f"afade=t=out:st={max(dur - 0.4, 0)}:d=0.4[aout]")

    graph = vf + ";" + ";".join(a)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
           "-filter_complex", graph, "-map", "[v]", "-map", "[aout]",
           "-t", f"{dur}", "-c:v", "libx264", "-preset", "slow", "-crf", str(args.crf),
           "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", "30",
           "-b:v", "0", "-maxrate", "16M", "-bufsize", "32M",
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-movflags", "+faststart", dst]
    run(cmd)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url"); p.add_argument("--input")
    p.add_argument("--start", default=""); p.add_argument("--end", default="")
    p.add_argument("--hook", default="", help="Big text shown first 3s")
    p.add_argument("--voiceover", default="", help="Text for AI voice-over")
    p.add_argument("--voice", default="en-GB-RyanNeural")
    p.add_argument("--rate", default="+0%")
    p.add_argument("--mute-original", action="store_true")
    p.add_argument("--orig-volume", type=float, default=0.15)
    p.add_argument("--music", default="", help="path or 'random'")
    p.add_argument("--music-volume", type=float, default=0.12)
    p.add_argument("--sfx", default="", help="intro sound effect file")
    p.add_argument("--framing", choices=["blur", "crop"], default="blur")
    p.add_argument("--whisper", default="small")
    p.add_argument("--language", default="")
    p.add_argument("--no-captions", action="store_true")
    p.add_argument("--crf", type=int, default=18)
    p.add_argument("--cookies", default="cookies.txt")
    p.add_argument("--out", default="output/short.mp4")
    args = p.parse_args()
    if not (args.url or args.input):
        sys.exit("Provide --url or --input")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        src = get_source(args, tmp)
        clip = os.path.join(tmp, "clip.mp4")
        cut(src, args.start, args.end, clip)
        dur = probe_duration(clip)
        if dur > 180:
            print("WARNING: Shorts max length is 3 min; consider a shorter clip.")

        voice = None
        if args.voiceover.strip():
            voice = os.path.join(tmp, "voice.mp3")
            make_voiceover(args.voiceover, args.voice, args.rate, voice)
            dur = max(dur, probe_duration(voice) + 0.3) if args.mute_original else dur

        words = []
        if not args.no_captions:
            wav = os.path.join(tmp, "speech.wav")
            speech_src = voice if (voice and args.mute_original) else clip
            if has_audio(speech_src):
                run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", speech_src,
                     "-ac", "1", "-ar", "16000", wav])
                words = transcribe(wav, args.whisper, args.language)

        ass = os.path.join(tmp, "subs.ass")
        build_ass(words, ass, hook=args.hook or None)
        shutil.copy(ass, "output/subs.ass") if os.path.isdir("output") else None

        music = pick_music(args.music)
        sfx = args.sfx if args.sfx and os.path.exists(args.sfx) else None
        # ffmpeg's ass filter needs a plain path
        safe_ass = ass.replace("\\", "/").replace(":", "\\:")
        render(clip, safe_ass, voice, music, sfx, args, args.out, dur)
    print("Done ->", args.out)


if __name__ == "__main__":
    main()
