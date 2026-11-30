import re
from bisect import bisect_right
from dataclasses import dataclass
from glob import escape
from html import unescape
from itertools import chain, count
from pathlib import Path
from tempfile import TemporaryDirectory


SRT_TIME = r"[0-9]+:[0-5][0-9]:[0-5][0-9][,.][0-9]{3}"
SRT_TIMING = re.compile(rf"^({SRT_TIME})[ \t]*-->[ \t]*({SRT_TIME})(?:[ \t]+.*)?$")
SRT_STYLE_TAG = re.compile(r"</?(?:b|i|u|font)(?:\s+[^>]*)?\s*>", re.IGNORECASE)


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    original: str
    translated: str


class Timeline:
    def __init__(self, cues=()):
        self.cues = sorted(cues, key=lambda cue: cue.start_ms)
        self.starts = [cue.start_ms for cue in self.cues]
        self.latest_end = []
        last = 0
        for cue in self.cues:
            last = max(last, cue.end_ms)
            self.latest_end.append(last)

    def at(self, position_ms: int) -> Cue | None:
        index = bisect_right(self.starts, position_ms) - 1
        while index >= 0 and self.latest_end[index] > position_ms:
            cue = self.cues[index]
            if position_ms < cue.end_ms:
                return cue
            index -= 1
        return None

    @classmethod
    def find_beside(cls, media: Path):
        numbered = media.parent.glob(f"{escape(media.stem)}.zh.*.srt", case_sensitive=False)
        candidates = [*sidecar_paths(media), *(
            path for path in numbered if path.name[len(media.stem) + 4:-4].isdigit()
        )]
        ranked = []
        error = ""
        for candidate in candidates:
            try:
                if candidate.is_file():
                    ranked.append((candidate.stat().st_mtime_ns, candidate))
            except OSError as exc:
                error = f"无法检查 {candidate.name}。{exc}"
        ranked.sort(key=lambda item: item[0], reverse=True)
        for _, candidate in ranked:
            try:
                return candidate, cls.read_srt(candidate)
            except (OSError, ValueError) as exc:
                error = f"无法加载 {candidate.name}。{exc}"
        if error:
            raise ValueError(error)
        return None

    @classmethod
    def read_srt(cls, path: Path):
        raw = path.read_bytes()
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            content = raw.decode("utf-16")
        else:
            try:
                content = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                content = raw.decode("gb18030")

        content = content.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not content:
            raise ValueError("SRT 文件没有可显示的字幕。")
        cues = []
        for number, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", content), 1):
            lines = block.splitlines()
            timing_line = 1 if lines and lines[0].strip().isdecimal() else 0
            timing = SRT_TIMING.fullmatch(lines[timing_line].strip()) if len(lines) > timing_line else None
            if timing is None:
                raise ValueError(f"第 {number} 段的 SRT 时间格式无效。")
            start, end = map(parse_srt_time, timing.groups())
            if end <= start:
                raise ValueError(f"第 {number} 段的结束时间必须晚于开始时间。")
            caption = unescape(SRT_STYLE_TAG.sub("", "\n".join(lines[timing_line + 1:]))).strip()
            if caption:
                cues.append(Cue(start, end, "", caption))
        if not cues:
            raise ValueError("SRT 文件没有可显示的字幕。")
        return cls(cues)

    def write_srt(self, path: Path, bilingual: bool) -> None:
        with path.open("w", encoding="utf-8-sig", newline="\r\n") as output:
            for index, cue in enumerate(self.cues, start=1):
                output.write(f"{index}\n{timestamp(cue.start_ms)} --> {timestamp(cue.end_ms)}\n")
                output.write(f"{cue.translated}\n")
                if bilingual and cue.original:
                    output.write(f"{cue.original}\n")
                output.write("\n")

    def save_beside(self, media: Path, bilingual: bool) -> Path:
        # Stage on the same volume. Windows rename rejects an existing destination.
        candidates = chain(
            sidecar_paths(media),
            (media.with_suffix(f".zh.{index}.srt") for index in count(2)),
        )
        with TemporaryDirectory(dir=media.parent, prefix=".vr-subtitles-") as folder:
            staged = Path(folder) / "caption.srt"
            self.write_srt(staged, bilingual)
            payload = staged.read_bytes()
            for destination in candidates:
                try:
                    staged.rename(destination)
                except FileExistsError:
                    try:
                        if destination.stat().st_size == len(payload) and destination.read_bytes() == payload:
                            return destination
                    except OSError:
                        pass
                else:
                    return destination


def sidecar_paths(media: Path) -> tuple[Path, Path]:
    return media.with_suffix(".srt"), media.with_suffix(".zh.srt")


def parse_srt_time(value: str) -> int:
    hours, minutes, seconds, remainder = map(int, re.split(r"[:,.]", value))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + remainder


def timestamp(milliseconds: int) -> str:
    seconds, remainder = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{remainder:03}"
