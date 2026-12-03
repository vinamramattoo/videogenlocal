"""VideoGen Studio — Minimalist local video creator."""

from __future__ import annotations

import glob
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import requests
import streamlit as st
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths & Environment
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
ENGINE_DIR = BASE_DIR / "engine"
WORKSPACE_ROOT = BASE_DIR / "studio_workspace"

DIRS = {
    "root": WORKSPACE_ROOT,
    "outputs": WORKSPACE_ROOT / "outputs",
    "library": WORKSPACE_ROOT / "media_library",
    "recordings": WORKSPACE_ROOT / "recordings",
    "bgm": ENGINE_DIR / "storage" / "bgm",
}
for _p in DIRS.values():
    _p.mkdir(parents=True, exist_ok=True)

ENV_PATH = WORKSPACE_ROOT / ".env"
DRAFT_PATH = WORKSPACE_ROOT / "draft.json"
LIBRARY_INDEX_PATH = DIRS["library"] / "library_index.json"

VOICES = {
    "Andrew (Warm, US)": "en-US-AndrewNeural",
    "Brian (Clear, US)": "en-US-BrianNeural",
    "Christopher (Deep, US)": "en-US-ChristopherNeural",
    "Jenny (Conversational, US)": "en-US-JennyNeural",
    "Aria (Expressive, US)": "en-US-AriaNeural",
    "Ryan (British)": "en-GB-RyanNeural",
    "Sonia (British)": "en-GB-SoniaNeural",
    "Prabhat (Indian English)": "en-IN-PrabhatNeural",
    "Neerja (Indian English)": "en-IN-NeerjaNeural",
}


def has_cuda() -> bool:
    return (
        shutil.which("nvidia-smi") is not None
        and subprocess.run(
            ["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ).returncode
        == 0
    )


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def load_secrets(override: bool = False) -> dict[str, str]:
    for candidate in (BASE_DIR / ".env", ENV_PATH, ENGINE_DIR / ".env"):
        if candidate.exists():
            load_dotenv(candidate, override=override)
    return {
        "LLM_PROVIDER": (os.getenv("LLM_PROVIDER") or "openai").strip(),
        "OPENAI_API_KEY": (os.getenv("OPENAI_API_KEY") or "").strip(),
        "OPENAI_BASE_URL": (os.getenv("OPENAI_BASE_URL") or "").strip(),
        "OPENAI_MODEL": (os.getenv("OPENAI_MODEL") or "gemini-3.8-medium").strip(),
        "PIXABAY_API_KEY": (os.getenv("PIXABAY_API_KEY") or "").strip(),
    }


def save_env_file(secrets: dict[str, str]) -> None:
    (BASE_DIR / ".env").write_text(
        "\n".join(f"{k}={v}" for k, v in secrets.items()) + "\n", encoding="utf-8"
    )
    for k, v in secrets.items():
        os.environ[k] = v


def write_config_toml(
    secrets: dict[str, str], subtitle_provider: str, video_source: str
) -> None:
    example_cfg = ENGINE_DIR / "config.example.toml"
    target_cfg = ENGINE_DIR / "config.toml"
    if not target_cfg.exists() and example_cfg.exists():
        shutil.copyfile(example_cfg, target_cfg)

    pixabay_keys = [
        k.strip() for k in secrets.get("PIXABAY_API_KEY", "").split(",") if k.strip()
    ]
    updates = {
        "llm_provider": secrets.get("LLM_PROVIDER", "openai"),
        "openai_api_key": secrets.get("OPENAI_API_KEY", ""),
        "openai_base_url": secrets.get("OPENAI_BASE_URL", ""),
        "openai_model_name": secrets.get("OPENAI_MODEL", "gemini-3.8-medium"),
        "video_source": video_source,
        "pixabay_api_keys": pixabay_keys,
        "subtitle_provider": subtitle_provider,
    }

    content = target_cfg.read_text(encoding="utf-8")
    for key, value in updates.items():
        toml_val = json.dumps(value)
        content = re.sub(
            rf"^({re.escape(key)}\s*=\s*).*$",
            lambda m, v=toml_val: f"{m.group(1)}{v}",
            content,
            count=1,
            flags=re.MULTILINE,
        )

    if subtitle_provider == "whisper":
        cuda = has_cuda()
        for wkey, wval in [
            ("device", "cuda" if cuda else "cpu"),
            ("compute_type", "float16" if cuda else "int8"),
        ]:
            content = re.sub(
                rf"^({wkey}\s*=\s*).*$",
                lambda m, v=json.dumps(wval): f"{m.group(1)}{v}",
                content,
                count=1,
                flags=re.MULTILINE,
            )

    target_cfg.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Media Library
# ---------------------------------------------------------------------------
class MediaLibrary:
    VALID_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".jpg", ".jpeg", ".png"}

    def __init__(self, library_dir: Path, index_path: Path):
        self.library_dir = library_dir
        self.index_path = index_path
        self.data = self._load()
        self.sync_local_files()

    def _load(self) -> dict:
        if self.index_path.exists():
            try:
                return json.loads(self.index_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def save(self) -> None:
        self.index_path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def sync_local_files(self) -> None:
        existing = {
            p.name
            for p in self.library_dir.iterdir()
            if p.is_file() and p.suffix.lower() in self.VALID_EXTS
        }
        for fname in list(self.data.keys()):
            if fname not in existing:
                del self.data[fname]

        changed = False
        for fname in sorted(existing):
            if fname not in self.data:
                self.data[fname] = {
                    "source": "local",
                    "pixabay_id": None,
                    "tags": ["local"],
                    "added_at": datetime.now().isoformat(timespec="seconds"),
                }
                changed = True
        if changed:
            self.save()

    def fetch_pixabay(
        self, api_key: str, query: str, count: int = 4, aspect: str = "9:16"
    ) -> list[str]:
        key = api_key.split(",")[0].strip()
        if not key:
            raise ValueError("Add your Pixabay API key in Settings first.")

        existing_ids = {
            m.get("pixabay_id") for m in self.data.values() if m.get("pixabay_id")
        }
        downloaded: list[str] = []

        for q in [x.strip() for x in query.split(",") if x.strip()]:
            resp = requests.get(
                "https://pixabay.com/api/videos/",
                params={"key": key, "q": q, "per_page": 12, "safesearch": "true"},
                timeout=15,
            )
            resp.raise_for_status()
            hits = resp.json().get("hits", [])

            def _score(hit: dict) -> int:
                v = (
                    hit.get("videos", {}).get("medium")
                    or hit.get("videos", {}).get("large")
                    or {}
                )
                w, h = v.get("width", 0), v.get("height", 0)
                if aspect == "9:16":
                    return 0 if h >= w else 1
                if aspect == "16:9":
                    return 0 if w >= h else 1
                return 0

            hits.sort(key=_score)
            grabbed = 0
            for hit in hits:
                if grabbed >= count:
                    break
                pid = hit.get("id")
                if hit.get("duration", 0) < 4:
                    continue
                if pid in existing_ids:
                    for fname, meta in self.data.items():
                        if meta.get("pixabay_id") == pid:
                            downloaded.append(fname)
                            grabbed += 1
                            break
                    continue

                videos_map = hit.get("videos", {})
                stream = (
                    videos_map.get("large")
                    or videos_map.get("medium")
                    or videos_map.get("small")
                )
                if not stream or not stream.get("url"):
                    continue

                fname = f"pixabay_{pid}.mp4"
                dest = self.library_dir / fname
                with requests.get(stream["url"], stream=True, timeout=45) as r:
                    r.raise_for_status()
                    with open(dest, "wb") as f:
                        for chunk in r.iter_content(chunk_size=1024 * 256):
                            f.write(chunk)

                self.data[fname] = {
                    "source": "pixabay",
                    "pixabay_id": pid,
                    "tags": [q.lower()],
                    "added_at": datetime.now().isoformat(timespec="seconds"),
                }
                existing_ids.add(pid)
                downloaded.append(fname)
                grabbed += 1

        self.save()
        return downloaded


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def sanitize_text(text: str) -> str:
    for k, v in {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2014": " - ",
        "\u2013": " - ",
        "\u2026": "...",
    }.items():
        text = text.replace(k, v)
    return text


def slugify(text: str) -> str:
    return (re.sub(r"[^a-zA-Z0-9]+", "_", text.strip()).strip("_")[:40] or "video").lower()


def test_ai_creds(base_url: str, api_key: str, model: str = "") -> tuple[bool, str]:
    """Zero-cost AI API check using GET /models (consumes no tokens)."""
    if not api_key:
        return False, "Not set"
    endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/models"
    try:
        r = requests.get(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=5,
        )
        if r.status_code in (401, 403):
            return False, "Invalid API key"
        if r.status_code >= 500:
            return False, f"Unreachable (HTTP {r.status_code})"
        if model and r.status_code == 200:
            try:
                data = r.json().get("data", [])
                available = [
                    str(m.get("id", "")) for m in data if isinstance(m, dict) and m.get("id")
                ]
                stripped = [m.removeprefix("models/") for m in available]
                if available and model not in available and model not in stripped:
                    sample = ", ".join(stripped[:4])
                    return False, f"Model '{model}' not found (available: {sample})"
            except Exception:
                pass
        return True, "Working"
    except Exception:
        return False, "Unreachable"


def test_pixabay_creds(api_key: str) -> tuple[bool, str]:
    """Minimal-data Pixabay API check (3 metadata results, no video download)."""
    key = api_key.split(",")[0].strip()
    if not key:
        return False, "Not set"
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": key, "q": "sky", "per_page": 3},
            timeout=5,
        )
        if r.status_code == 200:
            return True, "Working"
        if r.status_code in (400, 401, 403):
            return False, "Invalid API key"
        return False, f"Error (HTTP {r.status_code})"
    except Exception:
        return False, "Unreachable"


def check_ai_endpoint(base_url: str, api_key: str) -> bool:
    """Return True if the configured OpenAI-compatible endpoint responds."""
    return test_ai_creds(base_url, api_key)[0]


def open_folder(path: Path) -> None:
    target = str(path)
    sys_name = platform.system()
    if sys_name == "Darwin":
        subprocess.Popen(["open", target])
    elif sys_name == "Windows":
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target])


def save_mic_audio(raw_bytes: bytes) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    tmp_wav = DIRS["recordings"] / f"_tmp_{ts}.wav"
    out_mp3 = DIRS["recordings"] / f"recording_{ts}.mp3"
    tmp_wav.write_bytes(raw_bytes)
    if shutil.which("ffmpeg"):
        res = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(tmp_wav),
                "-ar",
                "44100",
                "-ac",
                "1",
                "-b:a",
                "192k",
                str(out_mp3),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if res.returncode == 0 and out_mp3.exists():
            tmp_wav.unlink(missing_ok=True)
            return out_mp3
    return tmp_wav


def handle_stock_cache(lib: MediaLibrary, save_locally: bool) -> int:
    """Save or discard stock clips downloaded into engine/storage/cache_videos."""
    cache_dir = ENGINE_DIR / "storage" / "cache_videos"
    if not cache_dir.exists():
        return 0
    saved_count = 0
    for clip in sorted(cache_dir.glob("*.mp4")):
        if save_locally:
            dest = DIRS["library"] / clip.name
            if not dest.exists():
                shutil.move(str(clip), str(dest))
                saved_count += 1
            else:
                clip.unlink(missing_ok=True)
        else:
            clip.unlink(missing_ok=True)
    if save_locally and saved_count:
        lib.sync_local_files()
    return saved_count


def fetch_cc0_music(topic: str, dest_dir: Path) -> Path | None:
    """Fetch a relevant CC0 (public domain, copyright-free) MP3 track via Openverse."""
    queries = []
    clean_topic = re.sub(r"[^a-zA-Z0-9\s]+", " ", topic or "").strip()
    if clean_topic:
        queries.append(f"{clean_topic} instrumental music")
    queries.append("ambient instrumental music")

    for q in queries:
        try:
            resp = requests.get(
                "https://api.openverse.org/v1/audio/",
                params={"q": q, "license": "cc0", "page_size": 8},
                timeout=10,
            )
            resp.raise_for_status()
            results = [
                r for r in resp.json().get("results", [])
                if r.get("url") and str(r["url"]).lower().endswith(".mp3")
            ]
            if not results:
                continue
            pick = random.choice(results[:5])
            audio_id = pick.get("id") or slugify(pick.get("title", "track"))
            dest = dest_dir / f"cc0_{audio_id}.mp3"
            if not dest.exists():
                with requests.get(pick["url"], stream=True, timeout=25) as r:
                    r.raise_for_status()
                    with open(dest, "wb") as f:
                        for chunk in r.iter_content(chunk_size=65536):
                            f.write(chunk)
            if dest.exists() and dest.stat().st_size > 0:
                return dest
        except Exception:
            continue
    return None


def estimate_progress(line: str, current_pct: int, current_label: str) -> tuple[int, str]:
    """Map engine log output to a monotonic percentage and friendly status label."""
    low = line.lower()
    stages = [
        ("generating script", 15, "Writing script..."),
        ("generate_script", 15, "Writing script..."),
        ("video_terms", 25, "Picking keywords..."),
        ("generate_terms", 25, "Picking keywords..."),
        ("generating audio", 35, "Creating voiceover..."),
        ("edge_tts", 35, "Creating voiceover..."),
        ("subtitle", 50, "Generating captions..."),
        ("whisper", 50, "Generating captions..."),
        ("downloading", 65, "Getting background clips..."),
        ("searching videos", 60, "Finding stock clips..."),
        ("combining", 80, "Combining clips..."),
        ("combine_videos", 80, "Combining clips..."),
        ("generating video", 90, "Rendering final video..."),
        ("moviepy", 92, "Rendering final video..."),
        ("final-", 96, "Finishing up..."),
    ]
    for marker, pct, label in stages:
        if marker in low and pct > current_pct:
            return pct, label
    return current_pct, current_label


# ---------------------------------------------------------------------------
# Minimalist UI
# ---------------------------------------------------------------------------
st.set_page_config(page_title="VideoGen Studio", page_icon="🎬", layout="centered")

if "secrets" not in st.session_state:
    st.session_state["secrets"] = load_secrets()
if "last_video" not in st.session_state:
    st.session_state["last_video"] = ""
if "last_subtitle" not in st.session_state:
    st.session_state["last_subtitle"] = ""
if "recorded_audio" not in st.session_state:
    st.session_state["recorded_audio"] = ""
if "is_generating" not in st.session_state:
    st.session_state["is_generating"] = False
if "build_error" not in st.session_state:
    st.session_state["build_error"] = ""
if "build_logs" not in st.session_state:
    st.session_state["build_logs"] = []


def _start_generation() -> None:
    st.session_state["is_generating"] = True
    st.session_state["build_error"] = ""
    st.session_state["build_logs"] = []


DEFAULT_DRAFT = {
    "title": "",
    "script": "",
    "narration_choice": "Write script",
    "voice_label": next(iter(VOICES)),
    "speed_label": "Normal",
    "video_aspect": "9:16",
    "captions_label": "On",
    "music_choice": "None",
    "bgm_volume": 0.20,
    "clip_source": "Auto-find stock clips",
    "video_terms": "",
    "save_stock_clips": False,
    "use_env": True,
}


def load_draft() -> dict:
    draft = dict(DEFAULT_DRAFT)
    if DRAFT_PATH.exists():
        try:
            data = json.loads(DRAFT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, default_val in DEFAULT_DRAFT.items():
                    if k in data and data[k] is not None:
                        draft[k] = type(default_val)(data[k])
        except Exception:
            pass
    return draft


def save_draft(draft: dict) -> None:
    DRAFT_PATH.write_text(json.dumps(draft, indent=2), encoding="utf-8")


def _idx(options: list, value) -> int:
    try:
        return options.index(value)
    except ValueError:
        return 0


if "saved_draft" not in st.session_state:
    st.session_state["saved_draft"] = load_draft()

_cur_draft = st.session_state["saved_draft"]

secrets = st.session_state["secrets"]
lib = MediaLibrary(DIRS["library"], LIBRARY_INDEX_PATH)

# --- Settings Sidebar (Collapsed by default; only needed once) ---
with st.sidebar:
    st.header("Settings")
    if not has_ffmpeg():
        st.error("FFmpeg is missing. Install it first (`brew install ffmpeg`).")

    use_env = st.checkbox("Use credentials from .env", value=_cur_draft["use_env"])
    if use_env:
        secrets = load_secrets(override=True)
        st.session_state["secrets"] = secrets
        st.caption(
            f"AI Key: {'Ready' if secrets['OPENAI_API_KEY'] else 'Not set'} · "
            f"Pixabay Key: {'Ready' if secrets['PIXABAY_API_KEY'] else 'Not set'}"
        )
    else:
        openai_key = st.text_input(
            "AI API Key (for AI-written scripts)",
            value=secrets["OPENAI_API_KEY"],
            type="password",
        )
        openai_url = st.text_input(
            "AI Endpoint (optional)",
            value=secrets["OPENAI_BASE_URL"],
            placeholder="https://api.openai.com/v1",
        )
        openai_model = st.text_input("AI Model", value=secrets["OPENAI_MODEL"])
        pixabay_key = st.text_input(
            "Pixabay Key (for stock clips)",
            value=secrets["PIXABAY_API_KEY"],
            type="password",
        )

        if st.button("Save Settings", use_container_width=True, type="primary"):
            updated = {
                "LLM_PROVIDER": secrets.get("LLM_PROVIDER", "openai"),
                "OPENAI_API_KEY": openai_key.strip(),
                "OPENAI_BASE_URL": openai_url.strip(),
                "OPENAI_MODEL": openai_model.strip() or "gemini-3.8-medium",
                "PIXABAY_API_KEY": pixabay_key.strip(),
            }
            st.session_state["secrets"] = updated
            save_env_file(updated)
            st.success("Saved!")

    if st.button("Test Creds", use_container_width=True):
        active_url = secrets["OPENAI_BASE_URL"] if use_env else openai_url.strip()
        active_ai_key = secrets["OPENAI_API_KEY"] if use_env else openai_key.strip()
        active_model = secrets["OPENAI_MODEL"] if use_env else openai_model.strip()
        active_pix_key = secrets["PIXABAY_API_KEY"] if use_env else pixabay_key.strip()

        ai_ok, ai_msg = test_ai_creds(active_url, active_ai_key, active_model)
        pix_ok, pix_msg = test_pixabay_creds(active_pix_key)

        (st.success if ai_ok else st.error)(f"AI API: {ai_msg}")
        (st.success if pix_ok else st.error)(f"Pixabay API: {pix_msg}")

    st.divider()
    if st.button("Open Outputs Folder", use_container_width=True):
        open_folder(DIRS["outputs"])

# --- Main Single-Page Flow ---
st.title("🎬 VideoGen Studio")
st.caption("Pick your narration, add background clips, and create your video.")

# 1. Narration
narration_options = ["Write script", "AI writes script", "Upload audio", "Record voice"]
narration_choice = st.radio(
    "How do you want to narrate?",
    narration_options,
    index=_idx(narration_options, _cur_draft["narration_choice"]),
    horizontal=True,
)
mode_map = {
    "Write script": "custom_script",
    "AI writes script": "llm_script",
    "Upload audio": "audio_file",
    "Record voice": "record_mic",
}
mode = mode_map[narration_choice]

subject = st.text_input(
    "Video topic or title",
    value=_cur_draft["title"],
    placeholder="e.g. Morning motivation, Space facts, My poem...",
)

script_text = _cur_draft["script"]
voice_label = _cur_draft["voice_label"]
speed_label = _cur_draft["speed_label"]
voice_name = VOICES.get(voice_label, "en-US-AndrewNeural")
voice_rate = {"Slightly Slower": 0.90, "Normal": 1.00, "Faster": 1.15}.get(
    speed_label, 1.00
)
custom_audio_file = ""

if mode == "custom_script":
    script_text = st.text_area(
        "Your script",
        value=_cur_draft["script"],
        height=150,
        placeholder="Paste or type what you want the narrator to say...",
    )

if mode in ("custom_script", "llm_script"):
    c1, c2 = st.columns([2, 1])
    with c1:
        voice_opts = list(VOICES.keys())
        voice_label = st.selectbox(
            "Voice", options=voice_opts, index=_idx(voice_opts, _cur_draft["voice_label"])
        )
        voice_name = VOICES[voice_label]
    with c2:
        speed_opts = ["Normal", "Slightly Slower", "Faster"]
        speed_label = st.selectbox(
            "Speed", speed_opts, index=_idx(speed_opts, _cur_draft["speed_label"])
        )
        voice_rate = {"Slightly Slower": 0.90, "Normal": 1.00, "Faster": 1.15}[
            speed_label
        ]

elif mode == "audio_file":
    up_audio = st.file_uploader(
        "Drop an audio file", type=["mp3", "wav", "m4a", "ogg"]
    )
    if up_audio is not None:
        dest = DIRS["recordings"] / up_audio.name
        dest.write_bytes(up_audio.getbuffer())
        custom_audio_file = str(dest)
    else:
        saved = sorted(
            [
                p
                for ext in ("*.mp3", "*.wav", "*.m4a", "*.ogg")
                for p in DIRS["recordings"].glob(ext)
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if saved:
            custom_audio_file = st.selectbox(
                "Or reuse a saved audio file",
                options=[str(p) for p in saved],
                format_func=lambda p: Path(p).name,
            )

elif mode == "record_mic":
    mic_data = st.audio_input("Record your voice")
    if mic_data is not None:
        saved_rec = save_mic_audio(mic_data.getvalue())
        st.session_state["recorded_audio"] = str(saved_rec)
    custom_audio_file = st.session_state.get("recorded_audio", "")
    if custom_audio_file and Path(custom_audio_file).exists():
        st.audio(custom_audio_file)

# 2. Style (Shape, Captions, Music)
col1, col2, col3 = st.columns(3)
with col1:
    aspect_opts = ["9:16", "16:9", "1:1"]
    video_aspect = st.selectbox(
        "Shape",
        aspect_opts,
        index=_idx(aspect_opts, _cur_draft["video_aspect"]),
        format_func=lambda x: {
            "9:16": "Vertical (Shorts/Reels)",
            "16:9": "Horizontal (YouTube)",
            "1:1": "Square",
        }[x],
    )
with col2:
    cap_opts = ["On", "Off"]
    captions_label = st.selectbox(
        "Captions", cap_opts, index=_idx(cap_opts, _cur_draft["captions_label"])
    )
    captions_on = captions_label == "On"
with col3:
    music_opts = ["None", "Auto", "Upload"]
    music_choice = st.selectbox(
        "Music", music_opts, index=_idx(music_opts, _cur_draft["music_choice"])
    )

bgm_type = {"None": "none", "Auto": "random", "Upload": "custom"}[music_choice]
bgm_file = ""
bgm_volume = float(_cur_draft["bgm_volume"])

if bgm_type != "none":
    mc1, mc2 = st.columns([2, 1])
    with mc2:
        bgm_volume = st.slider("Music volume", 0.05, 0.80, bgm_volume, 0.05)
    if bgm_type == "custom":
        with mc1:
            up_bgm = st.file_uploader("Upload music", type=["mp3", "wav", "m4a"])
            if up_bgm is not None:
                bgm_dest = DIRS["bgm"] / up_bgm.name
                bgm_dest.write_bytes(up_bgm.getbuffer())
                bgm_file = str(bgm_dest)

# 3. Background Clips
st.divider()
clip_opts = ["Auto-find stock clips", "Use my own clips"]
clip_source = st.radio(
    "Background clips",
    clip_opts,
    index=_idx(clip_opts, _cur_draft["clip_source"]),
    horizontal=True,
)

video_terms = _cur_draft["video_terms"]
selected_clips: list[str] = []
save_stock_clips = bool(_cur_draft["save_stock_clips"])

if clip_source == "Auto-find stock clips":
    footage_mode = "pixabay"
    video_terms = st.text_input(
        "Keywords for stock clips (optional)",
        value=_cur_draft["video_terms"],
        placeholder="e.g. ocean waves, city night, forest (leave blank to auto-pick from topic)",
    )
    save_stock_clips = st.checkbox(
        "Save fetched stock clips locally", value=_cur_draft["save_stock_clips"]
    )
else:
    footage_mode = "local"
    uploads = st.file_uploader(
        "Upload video or image clips",
        type=["mp4", "mov", "mkv", "webm", "jpg", "jpeg", "png"],
        accept_multiple_files=True,
    )
    if uploads:
        for up in uploads:
            (DIRS["library"] / up.name).write_bytes(up.getbuffer())
        lib.sync_local_files()

    all_local = sorted(lib.data.keys())
    if all_local:
        selected_clips = st.multiselect(
            "Clips to include (in order)",
            options=all_local,
            default=all_local,
        )
        with st.expander(f"View saved clips ({len(all_local)})", expanded=False):
            cols = st.columns(3)
            for idx, fname in enumerate(all_local):
                fpath = DIRS["library"] / fname
                with cols[idx % 3]:
                    if fpath.suffix.lower() in {".jpg", ".jpeg", ".png"}:
                        st.image(str(fpath), caption=fname, use_container_width=True)
                    else:
                        st.video(str(fpath))
                        st.caption(fname)
                    if st.button("Remove", key=f"del_clip_{fname}", use_container_width=True):
                        fpath.unlink(missing_ok=True)
                        lib.sync_local_files()
                        st.rerun()
    else:
        st.info("Upload at least one video or image above.")

new_draft = {
    "title": subject,
    "script": script_text,
    "narration_choice": narration_choice,
    "voice_label": voice_label,
    "speed_label": speed_label,
    "video_aspect": video_aspect,
    "captions_label": captions_label,
    "music_choice": music_choice,
    "bgm_volume": bgm_volume,
    "clip_source": clip_source,
    "video_terms": video_terms,
    "save_stock_clips": save_stock_clips,
    "use_env": use_env,
}
if new_draft != _cur_draft:
    st.session_state["saved_draft"] = new_draft
    save_draft(new_draft)

# 4. Create Video
st.divider()
st.button(
    "Creating Video..." if st.session_state["is_generating"] else "Create Video",
    type="primary",
    use_container_width=True,
    disabled=st.session_state["is_generating"],
    on_click=_start_generation,
)

if st.session_state["build_error"]:
    st.error(st.session_state["build_error"])
    if st.session_state["build_logs"]:
        with st.expander("Show technical details"):
            st.code("\n".join(st.session_state["build_logs"]), language="text")

if st.session_state["is_generating"]:
    errors = []
    if not subject.strip() and mode == "llm_script":
        errors.append("Enter a video topic so the AI knows what to write about.")
    if mode == "custom_script" and not script_text.strip():
        errors.append("Type or paste your script above.")
    if mode in ("audio_file", "record_mic") and (
        not custom_audio_file or not Path(custom_audio_file).exists()
    ):
        errors.append("Upload or record your audio first.")
    if footage_mode == "local" and not selected_clips:
        errors.append("Upload or select at least one background clip.")
    if bgm_type == "custom" and (not bgm_file or not Path(bgm_file).exists()):
        errors.append("Upload a music file or switch Music to Auto/None.")

    needs_ai = (mode == "llm_script") or (
        footage_mode == "pixabay" and not video_terms.strip()
    )
    if not errors and needs_ai:
        ai_ok, ai_msg = test_ai_creds(
            secrets.get("OPENAI_BASE_URL", ""),
            secrets.get("OPENAI_API_KEY", ""),
            secrets.get("OPENAI_MODEL", ""),
        )
        if not ai_ok:
            if mode == "llm_script":
                errors.append(
                    f"AI check failed ({ai_msg}). "
                    "Fix the AI endpoint/model/key in Settings (or .env), or switch to 'Write script'."
                )
            else:
                errors.append(
                    f"AI check failed ({ai_msg}), so it cannot auto-pick stock clip keywords. "
                    "Enter keywords manually in 'Keywords for stock clips', or fix your AI settings / .env."
                )

    if errors:
        st.session_state["build_error"] = " ".join(errors)
        st.session_state["is_generating"] = False
        st.rerun()

    pct = 2
    stage_label = "Preparing..."
    progress_bar = st.progress(pct, text=f"{pct}% — {stage_label}")
    with st.expander("Show verbose logs", expanded=False):
        live_log_box = st.empty()

    try:
        sub_provider = (
            "whisper" if mode in ("audio_file", "record_mic") else "edge"
        )
        write_config_toml(
            secrets, subtitle_provider=sub_provider, video_source=footage_mode
        )

        title = subject.strip() or "My Video"
        effective_bgm_type = bgm_type
        effective_bgm_file = bgm_file
        if bgm_type == "random":
            pct = 5
            stage_label = "Finding copyright-free music..."
            progress_bar.progress(pct, text=f"{pct}% — {stage_label}")
            auto_track = fetch_cc0_music(title, DIRS["bgm"])
            if auto_track is not None:
                effective_bgm_type = "custom"
                effective_bgm_file = str(auto_track)
            else:
                effective_bgm_type = "none"

        cmd = [
            sys.executable,
            "-u",
            "cli.py",
            "--video-subject",
            title,
            "--video-aspect",
            video_aspect,
            "--video-source",
            footage_mode,
            "--video-concat-mode",
            "sequential",
            "--video-clip-duration",
            "6",
            "--bgm-type",
            effective_bgm_type,
            "--stop-at",
            "video",
        ]

        if mode == "custom_script":
            cmd += [
                "--video-script",
                sanitize_text(script_text.strip()),
                "--voice-name",
                voice_name,
                "--voice-rate",
                str(voice_rate),
            ]
        elif mode == "llm_script":
            cmd += ["--voice-name", voice_name, "--voice-rate", str(voice_rate)]
        else:
            cmd += [
                "--video-script",
                "Custom narration.",
                "--custom-audio-file",
                custom_audio_file,
            ]

        if footage_mode == "local":
            paths = [str(DIRS["library"] / f) for f in selected_clips]
            cmd += ["--video-terms", "local", "--video-materials", ",".join(paths)]
        elif video_terms.strip():
            cmd += ["--video-terms", video_terms.strip()]

        if effective_bgm_type == "custom":
            cmd += ["--bgm-file", effective_bgm_file, "--bgm-volume", str(bgm_volume)]

        if not captions_on:
            cmd += ["--no-subtitle-enabled"]

        logs: list[str] = []
        result_json = None
        pct = max(pct, 8)
        stage_label = "Starting video engine..."
        progress_bar.progress(pct, text=f"{pct}% — {stage_label}")

        proc = subprocess.Popen(
            cmd,
            cwd=str(ENGINE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            logs.append(line.rstrip("\n"))
            pct, stage_label = estimate_progress(line, pct, stage_label)
            progress_bar.progress(pct, text=f"{pct}% — {stage_label}")
            live_log_box.code("\n".join(logs[-40:]), language="text")
            stripped = line.strip()
            if stripped.startswith("{") and '"task_id"' in stripped:
                try:
                    result_json = json.loads(stripped)
                except Exception:
                    pass
        proc.wait()
        if footage_mode == "pixabay":
            handle_stock_cache(lib, save_stock_clips)

        if proc.returncode != 0:
            st.session_state["build_error"] = "Something went wrong while creating your video."
            st.session_state["build_logs"] = logs[-50:]
        else:
            progress_bar.progress(100, text="100% — Done!")
            latest_video = ""
            latest_sub = ""
            if result_json and isinstance(result_json.get("result"), dict):
                res = result_json["result"]
                vids = res.get("videos") or []
                if vids and os.path.exists(vids[-1]):
                    latest_video = vids[-1]
                latest_sub = res.get("subtitle_path") or ""

            if not latest_video:
                candidates = sorted(
                    glob.glob(str(ENGINE_DIR / "storage/tasks/*/final-*.mp4")),
                    key=os.path.getmtime,
                )
                if candidates:
                    latest_video = candidates[-1]

            if latest_video and os.path.exists(latest_video):
                now = datetime.now()
                out_dir = (
                    DIRS["outputs"]
                    / now.strftime("%Y-%m-%d")
                    / f"{slugify(title)}_{now.strftime('%H%M%S')}"
                )
                out_dir.mkdir(parents=True, exist_ok=True)
                saved_video = out_dir / "video.mp4"
                shutil.copy2(latest_video, saved_video)
                st.session_state["last_video"] = str(saved_video)

                if latest_sub and os.path.exists(latest_sub):
                    saved_sub = out_dir / "subtitles.srt"
                    shutil.copy2(latest_sub, saved_sub)
                    st.session_state["last_subtitle"] = str(saved_sub)
                else:
                    st.session_state["last_subtitle"] = ""
            else:
                st.session_state["build_error"] = "Finished, but no video file was found."
    finally:
        st.session_state["is_generating"] = False
        st.rerun()

# 5. Result Preview
last_vid = st.session_state.get("last_video", "")
if last_vid and os.path.exists(last_vid):
    st.video(last_vid)
    st.caption(f"Saved in: `{Path(last_vid).parent}`")
    c_dl1, c_dl2 = st.columns(2)
    with c_dl1:
        with open(last_vid, "rb") as vf:
            st.download_button(
                "Download Video",
                data=vf,
                file_name=f"{Path(last_vid).parent.name}.mp4",
                mime="video/mp4",
                use_container_width=True,
            )
    with c_dl2:
        if st.button("Open Folder", key="open_out_main", use_container_width=True):
            open_folder(Path(last_vid).parent)
