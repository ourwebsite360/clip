# Shorts Clipper

1. Create a GitHub repo and upload everything in this folder (keep the folder structure).
2. Drop royalty-free music in `assets/music/` and sound effects in `assets/sfx/`.
3. Go to **Actions -> Make Short -> Run workflow**, fill the form, run.
4. When it finishes, open the run and download the **short** artifact (output/short.mp4).

## If YouTube blocks the download
GitHub's servers are often flagged as bots. Fixes:
- Upload the video to `input/` and use the `input_file` field, or
- Export your YouTube cookies (browser extension "Get cookies.txt") and save them as
  a repo secret named `YT_COOKIES`.

## Run locally
    pip install -r requirements.txt   # + install ffmpeg
    python clipper.py --url URL --start 01:00 --end 01:45 --hook "Wait for it" \
        --music random --voiceover "Your script here" --mute-original
