from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path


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

    def at(self, position_ms: int) -> Cue | None:
        index = bisect_right(self.starts, position_ms) - 1
        if index >= 0 and position_ms < self.cues[index].end_ms:
            return self.cues[index]
        return None

    def write_srt(self, path: Path, bilingual: bool) -> None:
        with path.open("w", encoding="utf-8-sig", newline="\r\n") as output:
            for index, cue in enumerate(self.cues, start=1):
                output.write(f"{index}\n{timestamp(cue.start_ms)} --> {timestamp(cue.end_ms)}\n")
                output.write(f"{cue.translated}\n")
                if bilingual:
                    output.write(f"{cue.original}\n")
                output.write("\n")


def timestamp(milliseconds: int) -> str:
    seconds, remainder = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{remainder:03}"
