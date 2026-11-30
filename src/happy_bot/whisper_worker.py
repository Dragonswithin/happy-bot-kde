"""Invoked with the optional private CPU engine's Python for one WAV recording."""
import sys

from pywhispercpp.model import Model


if __name__ == "__main__":
    model, recording, language = sys.argv[1:]
    recognizer = Model(model, language=language or "auto", print_progress=False, print_realtime=False)
    print(" ".join(segment.text.strip() for segment in recognizer.transcribe(recording)))
