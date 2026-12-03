# VideoGen Studio

A local, visual video generation suite with a self-contained core engine. Configure API keys, write or generate scripts, record microphone narration, curate a tagged local/Pixabay media library, and render videos with subtitles and background music—all from a browser UI without editing code.

## Quick Start

### Prerequisites
- **Python 3.11+**
- **FFmpeg & FFprobe** on your `PATH` (e.g., `brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Ubuntu/Debian)

### Launch with `uv` (Recommended)
```bash
uv venv --python 3.11
uv pip install --overrides engine/requirements-security.txt -r requirements.txt
uv run streamlit run studio_app.py
```

### Or Launch with the General Script
```bash
./run_studio.sh
```

## Project Structure
```text
.
├── README.md              # Project documentation & attribution
├── requirements.txt       # Studio + engine dependencies
├── run_studio.sh          # Cross-platform launcher (macOS / Linux)
├── studio_app.py          # Visual Streamlit UI (VideoGen Studio)
├── engine/                # Vendored core video generation engine (editable package)
│   ├── LICENSE            # Original MIT License
│   ├── pyproject.toml     # Package config (videogen-engine)
│   ├── cli.py             # CLI pipeline entry point
│   └── app/               # Core TTS, subtitle, LLM, and video services
├── notebooks/             # Jupyter notebook workflows
│   ├── local_generator.ipynb
│   └── gooogle_collab_generator.ipynb
└── studio_workspace/      # Created at runtime (.env, outputs, media_library, recordings, bgm)
```

## Credits & Attribution

The video generation engine was built on top of **[MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)** by **Harry (`harry0703`)** and its contributors
