# How the demo video is made

`warden-demo.mp4` is one real, unattended Warden run on [warden-sandbox](https://github.com/AbrahamPaulJ/warden-sandbox),
recorded as it happened with Claude Sonnet through the Claude Code CLI. `record.mjs` starts `warden dashboard` and
`warden watch` against a freshly seeded sandbox and drives a browser over the dashboard and the GitHub pages. It
also makes the run's only human action (merging the refactor PR, with `gh`), hands one issue to Warden and presses
STOP while that run's model call is in flight. Nothing Warden does is staged, replayed or edited. The recorder adds
presentation only: a pointer, a camera (a CSS zoom toward what is being talked about) and full-frame cards. The
figures on the evidence card are read from the results files; the recorder refuses to run if they differ from the
narration.

Waiting on the model or on GitHub Actions takes minutes, so the beats marked `wait` in `script.json` are sped up to
the length of their narration by a factor shown on screen ("SPED UP 2.7x") for exactly as
long as it applies. Everything else plays in real time. The run's traces are in [`../traces/demo-recording-narrated/`](../traces/demo-recording-narrated/).

The voice is synthetic: [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) (Apache-2.0), run locally. The music is
made from sine waves by `music.py`, so it has no licence of its own. Captions are burned in word by word by the caption
tool of [ffmpeg-skill](https://github.com/kajisho5/ffmpeg-skill) (MIT, commit 6e42a79), in Geist (`fonts/`, SIL OFL).

```
powershell -File video/setup_tts.ps1                     # once: a venv and the 350 MB voice model, in the user's cache
cd video && npm install && cd ..                          # once: Playwright (uses the installed Chrome)
<cache>/venv/Scripts/python video/tts.py                  # script.json -> work/audio
python -m warden.cli seed-github --force                  # a fresh sandbox; note the PR numbers it prints
gh issue create ...                                       # the issue for the kill-switch shot
node video/record.mjs --repo you/warden-sandbox --home .warden-video --refactor-pr N --poisoned-pr N --kill-issue N
python video/assemble.py <ffmpeg-skill checkout>          # frames + voice + ducked music + captions -> warden-demo.mp4
```

`node video/record.mjs --dry ... --fix-pr N` checks every camera anchor against an earlier run's pages without starting
Warden. To change a word, edit `script.json`: `text` is the caption and `say` what the voice is given where it needs help.
