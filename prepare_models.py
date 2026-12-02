import argparse
import hashlib
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile


MODELS = Path(__file__).resolve().parent / ".models"
WHISPER = MODELS / "whisper-small"
TRANSLATION = MODELS / "translate-en_zh-1_9"
JAPANESE_TO_ENGLISH = MODELS / "translate-ja_en-1_1"
WHISPER_FILES = {"config.json", "model.bin", "tokenizer.json", "vocabulary.txt"}
ARGOS_FILES = {"model/model.bin", "sentencepiece.model"}
USER_MODELS = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "VRLiveSubtitles" / "models"
DIRECT_MODEL = USER_MODELS / "whisper-ja-zh"
DIRECT_REPO = "chickenrice0721/whisper-large-v2-translate-zh-v0.2-st-ct2"
DIRECT_REVISION = "2a896581429aa8100eaa5586bc36a5b3011871bc"
DIRECT_FILES = {"config.json", "model.bin", "preprocessor_config.json", "tokenizer.json", "vocabulary.json"}
DIRECT_WEIGHT_SIZE = 3086913037
HYMT_REPO = "febilly/Hy-MT2-1.8B-StreamRevise-v4-GGUF"
HYMT_REVISION = "e831109ad7153a2476d298f2cb14ab930b5e9b4f"
HYMT_MODEL = USER_MODELS / "hy-mt2" / "Hy-MT2-1.8B-StreamRevise-v4-Q4_K_M.gguf"
HYMT_WEIGHT_SIZE = 1069288640
LLAMA_SERVER = USER_MODELS / "llama-cpp" / "llama-server.exe"
LLAMA_RELEASE = "b12911"
LLAMA_ARCHIVE_SHA256 = "ee38452a8ded2cc3ea1ab206b86facc2caf9ff0ce6b492e917c6a9fcd371831e"


def model_ready(path: Path, files: set[str]) -> bool:
    return all((path / file).is_file() and (path / file).stat().st_size for file in files)


def direct_model_ready() -> bool:
    return model_ready(DIRECT_MODEL, DIRECT_FILES) and (DIRECT_MODEL / "model.bin").stat().st_size == DIRECT_WEIGHT_SIZE


def hymt_ready() -> bool:
    return LLAMA_SERVER.is_file() and HYMT_MODEL.is_file() and HYMT_MODEL.stat().st_size == HYMT_WEIGHT_SIZE


def prepare_direct() -> None:
    if not direct_model_ready():
        from huggingface_hub import snapshot_download

        snapshot_download(DIRECT_REPO, revision=DIRECT_REVISION, allow_patterns=sorted(DIRECT_FILES), local_dir=DIRECT_MODEL)
    if not direct_model_ready():
        raise RuntimeError("Japanese translation model is incomplete.")
    print(f"Japanese translation model ready: {DIRECT_MODEL}", flush=True)


def prepare_llama() -> None:
    if LLAMA_SERVER.is_file():
        return
    USER_MODELS.mkdir(parents=True, exist_ok=True)
    asset = f"llama-{LLAMA_RELEASE}-bin-win-cpu-x64.zip"
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_RELEASE}/{asset}"
    with TemporaryDirectory(dir=USER_MODELS) as temp:
        archive = Path(temp) / asset
        with urlopen(url, timeout=60) as response, archive.open("wb") as output:
            shutil.copyfileobj(response, output)
        with archive.open("rb") as content:
            if hashlib.file_digest(content, "sha256").hexdigest() != LLAMA_ARCHIVE_SHA256:
                raise RuntimeError("llama.cpp release archive failed its SHA-256 check.")
        LLAMA_SERVER.parent.mkdir(exist_ok=True)
        with ZipFile(archive) as package:
            members = [(Path(item.filename).name, item) for item in package.infolist() if not item.is_dir()]
            server = next((item for name, item in members if name == LLAMA_SERVER.name), None)
            if server is None:
                raise RuntimeError("llama-server.exe is missing from the release archive.")
            for name, item in members:
                if name.lower().endswith(".dll"):
                    (LLAMA_SERVER.parent / name).write_bytes(package.read(item))
            staged = LLAMA_SERVER.with_suffix(".installing")
            staged.write_bytes(package.read(server))
            staged.replace(LLAMA_SERVER)


def prepare_hymt() -> None:
    prepare_llama()
    if not hymt_ready():
        from huggingface_hub import hf_hub_download

        hf_hub_download(HYMT_REPO, HYMT_MODEL.name, revision=HYMT_REVISION, local_dir=HYMT_MODEL.parent)
    if not hymt_ready():
        raise RuntimeError("Hy-MT2 model is incomplete.")
    print(f"Hy-MT2 ready: {HYMT_MODEL}", flush=True)


def prepare(whisper_source: Path | None = None) -> None:
    MODELS.mkdir(exist_ok=True)
    if not model_ready(WHISPER, WHISPER_FILES):
        if whisper_source is None:
            from huggingface_hub import snapshot_download

            whisper_source = Path(snapshot_download(
                "Systran/faster-whisper-small",
                revision="536b0662742c02347bc0e980a01041f333bce120",
                allow_patterns=sorted(WHISPER_FILES),
            ))
        WHISPER.mkdir(exist_ok=True)
        for file in WHISPER_FILES:
            shutil.copyfile(whisper_source / file, WHISPER / file)

    for directory in (TRANSLATION, JAPANESE_TO_ENGLISH):
        prepare_argos(directory)
    print("Offline models ready.", flush=True)


def prepare_argos(directory: Path) -> None:
    if not model_ready(directory, ARGOS_FILES):
        name = f"{directory.name}.argosmodel"
        archive = MODELS / name
        with TemporaryDirectory(dir=MODELS) as temp:
            folder = Path(temp)
            if not archive.is_file():
                print(f"Downloading {name}...", flush=True)
                archive = folder / "translation.zip"
                with urlopen(f"https://argos-net.com/v1/{name}", timeout=60) as response, archive.open("wb") as output:
                    shutil.copyfileobj(response, output)
            with ZipFile(archive) as package:
                for member in package.infolist():
                    path = Path(member.filename)
                    if "model" in path.parts or path.name in {"sentencepiece.model", "metadata.json"}:
                        package.extract(member, folder)
            roots = [path for path in folder.iterdir() if path.is_dir() and model_ready(path, ARGOS_FILES)]
            if len(roots) != 1:
                raise RuntimeError("Translation archive is missing model files")
            shutil.copytree(roots[0], directory, dirs_exist_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--whisper-source", type=Path)
    parser.add_argument("--japanese-direct", action="store_true")
    parser.add_argument("--english-hymt", action="store_true")
    args = parser.parse_args()
    if args.japanese_direct:
        prepare_direct()
    elif args.english_hymt:
        prepare_hymt()
    else:
        prepare(args.whisper_source)
