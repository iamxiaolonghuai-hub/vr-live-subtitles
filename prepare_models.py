import argparse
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


def model_ready(path: Path, files: set[str]) -> bool:
    return all((path / file).is_file() and (path / file).stat().st_size for file in files)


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
    prepare(parser.parse_args().whisper_source)
