"""Изолированный процесс распознавания. Вход содержит только моно PCM с частотой 16 кГц."""

import json
import sys
from pathlib import Path


def main() -> None:
    import numpy as np
    from pywhispercpp.model import Model

    model = Path(sys.argv[1])
    if not model.is_file():
        raise FileNotFoundError
    pcm = np.frombuffer(sys.stdin.buffer.read(), dtype="<f4").copy()
    if not 0 < pcm.size <= 16000 * 61:
        raise ValueError
    whisper = Model(
        str(model),
        n_threads=4,
        context_params={"use_gpu": False} if sys.platform == "darwin" else None,
        print_progress=False,
        print_realtime=False,
        print_timestamps=False,
        no_context=True,
        language="auto",
    )
    segments = whisper.transcribe(pcm)
    print(
        json.dumps(
            [
                {"start": round(s.t0 / 100, 2), "end": round(s.t1 / 100, 2), "text": s.text.strip()}
                for s in segments
                if s.text.strip()
            ],
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
