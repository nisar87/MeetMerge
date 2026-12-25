"""Entry point of the isolated recorder process:  python -m meetmerge.audio <pipe address>
Started only by audio.process.RecorderProcess."""
import sys

from .process import child_main

if __name__ == "__main__":
    sys.exit(child_main(sys.argv[1:]))
