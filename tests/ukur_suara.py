"""Ukur transkripsi pesan suara di dalam image Docker:
    docker run --rm -v "$PWD/tests:/app/tests:ro" IMAGE python -m tests.ukur_suara tests/fixtures/wa/suara-10s.ogg 3

Mencetak lama tiap putaran (termasuk memuat model di proses anak) dan RAM puncak proses anak.
"""
import resource
import sys
import time

from finnfinn import stt


def main():
    path = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    with open(path, "rb") as f:
        data = f.read()
    for i in range(n):
        t = time.monotonic()
        out = stt.run(data)
        print(f"putaran {i + 1}: {time.monotonic() - t:.1f} detik untuk {out['detik']} detik audio | {out['teks']}", flush=True)
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024
    parent = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"RAM puncak proses anak: {child:.0f} MB, proses induk: {parent:.0f} MB")


if __name__ == "__main__":
    main()
