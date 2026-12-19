<div align="center">
  <img src="assets/icon.png" width="112" alt="AniSub Studio icon">
  <h1>AniSub Studio</h1>
  <p><b>Translate anime subtitles with an LLM that understands anime, and embed them back into the MKV — losslessly.</b></p>
  <p>Free · open source · macOS (Apple Silicon &amp; Intel) · Windows 10/11 · English and العربية interface · dark and light themes</p>
</div>

| Dark | Light |
| --- | --- |
| ![AniSub Studio, dark theme](docs/screenshot.png) | ![AniSub Studio, light theme](docs/screenshot-light.png) |

AniSub Studio extracts the dialogue track from `.mkv` / `.mp4` episodes, translates it with
deep anime-localization awareness (honorifics, names and attack names stay intact), and muxes
the new track back into the container with `ffmpeg -c copy`. Video and audio are never
re-encoded. Image-based subtitles from Blu-ray and DVD rips are read with on-device OCR first,
so they work too.

## Download

Get the installer for your system from the project page — it detects your OS and always links
to the latest release:

**https://mohammed-balkhair-hub.github.io/anisub-studio** &nbsp;·&nbsp; or straight from [GitHub Releases](../../releases/latest)

| System | File |
| --- | --- |
| macOS, Apple Silicon | `AniSub-Studio-macOS.dmg` |
| macOS, Intel | `AniSub-Studio-macOS-Intel.dmg` |
| Windows 10 / 11 | `AniSub-Studio-Windows.exe` (portable, nothing to install) |

The Windows file is larger (about 150 MB) because it carries its own OCR engine, and as a
single self-unpacking program it takes a few seconds to start.

### First-time launch

The builds are not signed with a paid Apple / Microsoft certificate, so the first launch needs
one extra click. After that the app opens normally.

- **macOS** — drag the app into *Applications*, then **right-click → Open → Open**.
  On macOS 15 Sequoia or newer, open **System Settings → Privacy & Security** and click
  **Open Anyway** instead.
- **Windows** — on the blue “Windows protected your PC” screen click **More info → Run anyway**.

The installers are built from this repository by GitHub Actions on every release tag.

## How to use it

1. **Drop a folder or episode** (or use *Browse*). Each file is inspected with `ffprobe`; the
   full dialogue track is selected automatically and small “Signs & Songs” tracks are skipped.
   Use the per-episode dropdown to pick a different track.
2. **Pick languages.** Source: Auto-detect, English, Japanese, Spanish, French, German,
   Portuguese, Russian, Chinese, Korean, Italian. Target: Arabic (default), English, Spanish,
   French, German, Portuguese, Turkish, Indonesian.
3. **Click “Translate & Embed”.** The estimated API cost is shown next to the button before
   you start.

Everything else is tucked away until you need it:

- **Series Glossary & AI Settings** — the model picker with *Test connection*;
  *Scan Ep 1 for Names & Terms* builds an editable `Original → Target` glossary so names are
  spelled identically in every episode; output mode (embed into MKV, or an external
  `.ar.ass` sidecar) and 1–4 parallel episodes.
- **Preview / edit** — click an episode for a side-by-side `Time | Original | Translation`
  table. Double-click a line to fix it, then *Save & re-embed* (no extra API calls).
- **Remove AI track** — one click strips the `Arabic [AniSub AI]` track again.
- **Already translated?** Every translation is stamped (target language, date, model) on the
  track itself, or in the header of a sidecar file. Drop a folder in again and the episodes
  that already have a translation for the selected language show *Translated 2026-12-19* and
  are skipped; *Translate again* re-queues one, and *Remove translated from queue* clears
  them from the list. The check is per language, so an episode done in Arabic is still
  pending for Spanish.
- **Logs** — the raw activity log.
- **EN | عربي** — switches the whole interface, including full right-to-left layout.
- **☀ / ☾** — the sun / moon button next to it flips between the dark and the light theme;
  the choice is remembered.

FFmpeg is found automatically (bundled → system PATH → app data folder). If it is missing, a
banner offers a one-click download; no terminal needed.

### Models and keys

On the main page you only pick a **model**. Keys are entered once under **Settings (gear
icon) → API keys**:

| Key | Reaches |
| --- | --- |
| **OpenRouter** | every model in the picker, including OpenAI, Anthropic and Google ones |
| OpenAI | `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.3-astra`, … |
| Anthropic | `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, … |
| Google Gemini | `gemini-3.5-flash-lite`, `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-carbon`, … |
| Custom endpoint | whatever an OpenAI-compatible server offers (Ollama, DeepSeek, a local server) |

**Routing.** A model uses its own company's key when one is saved; otherwise the request goes
through your OpenRouter key (`gemini-3.5-flash-lite` becomes `google/gemini-3.5-flash-lite`).
So an OpenRouter key alone is enough for everything, and adding a company key later simply
takes over for that company. The line under the model picker always says which key will be
used. Finished work is shared between the two routes: switching keys does not re-translate.

Vendors retire models regularly, so the built-in names (checked December 2026) are only a
starting point. The picker is filled from what is actually on offer — the company's own list
when its key is known, and OpenRouter's public catalogue (with exact prices for the cost
estimate) when an OpenRouter key is saved; ⟳ reloads it. You can also type any model name,
or part of one to search.

Keys are stored in the macOS Keychain / Windows Credential Manager (a local file is available
as a fallback in *Settings*). With no Anthropic key and no OpenRouter key, the Anthropic SDK
falls back to `ANTHROPIC_API_KEY` or an `ant auth login` profile if one exists.

For a fully local, free setup: install [Ollama](https://ollama.com), pull a model, choose
a model from the *Custom* group (the endpoint defaults to `http://localhost:11434/v1`
in Settings).

## What happens to a subtitle line

- **Image subtitles (OCR).** Blu-ray PGS and DVD VobSub tracks are pictures of text. The app
  detects them, decodes the pictures, cleans them up (dark text on white, enlarged for DVD
  sizes) and reads them **on your computer**: Apple Vision on macOS, RapidOCR (PaddleOCR models
  on ONNX Runtime) on Windows and Linux. Timing and top/bottom placement are kept, the result is
  cached, and from there the track is handled like any text track. When a file has both, a
  full text track is preferred because it is exact. On tricky test lines both engines read
  96–98% of lines without a single wrong character; what slips through is typically an
  `I`/`l` mix-up, which the translation model reads past and the editor lets you check.
- **Tag protection.** ASS override tags (`{\pos(x,y)}`, `{\i1}`, `\N`, `\h`) are replaced by
  `[[TAG_n]]` placeholders before the model sees a line and restored afterwards. Leading and
  trailing blocks never leave your machine. Vector drawings (`{\p1}…`) and karaoke-timed lines
  are skipped untouched.
- **Context window.** Lines go out in JSON batches of 80–120 (default 100) together with the
  previous 5–10 translated lines as read-only context, so speaker gender and tone stay
  consistent. Replies must be `[{"id": 1, "translated": "..."}]`; a reply with the wrong line
  count is retried, then the batch is split in half.
- **Checkpoints.** Every finished batch is saved to a local SQLite cache keyed by
  `(file_hash, track_index, target_lang, model, glossary_hash)`. Close the app or lose the
  connection mid-season and the next run resumes from the last finished batch — without paying
  for it again. Rate limits (HTTP 429) back off automatically.
- **Localization prompt.** The model acts as an anime localizer, not a literal translator.
  Honorifics and iconic terms are transliterated (`-san → سان`, `-kun → كون`, `-chan → تشان`,
  `Senpai → سينباي`, `Sensei → سينسي`, `Nakama → ناكاما`); names, places and technique names
  keep their sound. For Arabic it writes natural Modern Standard Arabic with correct
  masculine / feminine agreement.
- **Arabic rendering.** Arabic `.ass` output uses style encoding `178`, UTF-8 with BOM, an
  Arabic-capable font (Noto Sans Arabic → Arial → Segoe UI), and right-to-left embedding marks
  per visual line so `!`, `?` and `...` stay on the correct side in VLC, IINA and mpv.
- **Lossless mux.** `ffmpeg -c copy` writes a temporary file next to the original; it is
  verified with `ffprobe` (same video/audio streams, same duration) and only then swapped in
  atomically. The new track is tagged `language=ara`, `title="Arabic [AniSub AI]"`. An MP4
  input is left untouched and gets a sibling `.mkv`.

Only subtitle text is sent to the provider you choose. Videos never leave your computer.

### About the keychain prompt on macOS

macOS asks for permission when an app reads a password it did not store under the same code
signature — which, for an app without a paid Developer ID, means after every update. AniSub
Studio therefore reads a key at most once per session and only when a translation, a
connection test or a model refresh actually needs it; opening the app, estimating costs and
previewing never touch the keychain. Choose **Always Allow** in the prompt and it stays quiet
until the next update. To never be asked, switch *Settings → API key storage* to the local
file (kept in the app's own folder, readable only by your user account).

## Run from source

Requires Python 3.11+ and Git.

```bash
git clone https://github.com/Mohammed-Balkhair-hub/anisub-studio.git
cd anisub-studio
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
python -m anisub
```

Run the tests with `pip install -e ".[dev]"` and `python -m pytest`. The end-to-end tests
build a real MKV with ffmpeg, translate it with a fake LLM and check that the video and audio
packets are bit-identical after muxing; they are skipped when ffmpeg is not installed.

## Build the installers

```bash
pip install -r requirements-dev.txt

./scripts/build_mac.sh                                             # dist/AniSub-Studio-macOS.dmg
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1  # dist\AniSub-Studio-Windows.exe
```

- `brew install create-dmg` gives the macOS image its drag-to-Applications layout; without it
  the script falls back to `hdiutil`.
- To ship FFmpeg inside the app, place `ffmpeg` and `ffprobe` (`.exe` on Windows) in
  `vendor/bin/` before building. Otherwise the app offers the one-click download.
- `python assets/make_icons.py` regenerates `icon.png` / `.ico` / `.icns` from the logo drawn
  in `src/anisub/ui/logo.py`.

## Publishing your own copy

1. Push the repository to GitHub.
2. **Releases:** push a version tag and GitHub Actions builds and publishes all installers.

   ```bash
   git tag v0.1.0
   git push origin v0.1.0
   ```

   The workflow stamps the version and the repository name into the build, so the in-app
   update banner and the download page point at *your* repository without editing any file.
3. **Download page:** *Settings → Pages → Deploy from a branch → `main` / `/docs`*. The page at
   `https://<you>.github.io/<repo>` reads the repository from its own address and fetches the
   latest release links from the GitHub API.

When running from source, the update check uses `REPO_SLUG` in `src/anisub/__init__.py`;
change it if you publish under another account or repository name.

## Project layout

```
src/anisub/
  main.py                entry point (python -m anisub)
  config.py              settings.json + API keys (keyring)
  core/
    binaries.py          find or download ffmpeg / ffprobe
    extractor.py         ffprobe, track extraction, smart track selection
    bitmap_subs.py       PGS (.sup) and VobSub decoders for image-based subtitles
    ocr.py               local OCR: Apple Vision / RapidOCR, picture clean-up, text fixes
    tags.py              ASS tag protection / restoration
    translator.py        prompt, batching, context window, JSON validation
    llm.py               OpenAI, Anthropic, Gemini, custom endpoint; 429 backoff
    cache.py             SQLite checkpoint cache and manual edits
    glossary.py          series glossary + "Scan Ep 1"
    arabic_rtl.py        Arabic charset, font and RTL / punctuation fixes
    muxer.py             lossless mux, atomic replace, "Remove AI Track"
    cost.py, tokens.py   pre-flight token and cost estimate
    pipeline.py          one episode end to end
    updater.py           GitHub release check
  ui/                    PySide6 interface (main window, drawers, editor, EN/AR strings)
assets/                  icon.png, icon.ico, icon.icns, make_icons.py
scripts/                 build_mac.sh, build_windows.ps1
docs/index.html          GitHub Pages download site
.github/workflows/       release.yml
tests/
```

Settings live in `~/Library/Application Support/AniSub Studio` (macOS) or
`%APPDATA%\AniSub Studio` (Windows); the checkpoint cache and extracted tracks live in the
system cache folder.

## Limitations

- Image subtitles are read by OCR, which is very good but not perfect; italics and colours
  of the original pictures are not carried over. DVB and XSUB bitmap formats are not decoded.
- RapidOCR's bundled model covers English, Japanese, Chinese and Latin-script languages;
  Korean and Russian discs make it fetch a small extra model on first use (Windows/Linux only —
  Apple Vision needs nothing).
- The cost shown is an estimate: tokens are approximated without a tokenizer, and reasoning
  models bill extra "thinking" tokens.
- Machine translation still benefits from a human pass — that is what the editor is for.

## Credits

Developed by **Mohammed Balkhair**.

## License

[MIT](LICENSE). FFmpeg is a separate program under its own license (LGPL/GPL); AniSub Studio
calls it as an external tool.
