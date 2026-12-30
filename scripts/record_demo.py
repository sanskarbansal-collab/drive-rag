"""Record scripts/demo.sh in a pseudo-terminal and render it to an MP4.

    pip install pyte pillow imageio-ffmpeg
    python scripts/record_demo.py docs/demo.mp4

The output is a real run. Waits longer than MAX_WAIT seconds are shortened and
labelled on screen, so model latency is not hidden.
"""
import os
import pty
import select
import subprocess
import sys
import time

import imageio_ffmpeg
import pyte
from PIL import Image, ImageDraw, ImageFont

COLS, ROWS, SIZE, FPS, MAX_WAIT = 110, 32, 20, 10, 2.5
COLORS = {"default": "#d8dee9", "cyan": "#7fd1e0", "green": "#a3d18a"}
FONT = "/System/Library/Fonts/Menlo.ttc"


def record() -> list[tuple[float, bytes]]:
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(TERM="xterm-256color", COLUMNS=str(COLS), LINES=str(ROWS))
        os.execvp("bash", ["bash", "scripts/demo.sh"])
    events, start = [], time.monotonic()
    inputs = [fd, 0]  # forward our stdin, so the Enter in step 7 reaches the demo
    while True:
        try:
            ready = select.select(inputs, [], [])[0]
            if 0 in ready:
                if typed := os.read(0, 1024):
                    os.write(fd, typed)
                else:
                    inputs.remove(0)
            if fd not in ready:
                continue
            data = os.read(fd, 65536)
        except OSError:
            break
        if not data:
            break
        events.append((time.monotonic() - start, data))
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
    if os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]):
        sys.exit("demo.sh failed")
    return events


def render(events, out: str) -> None:
    font, bold = ImageFont.truetype(FONT, SIZE, 0), ImageFont.truetype(FONT, SIZE, 1)
    cw, ch, pad = font.getlength("M"), int(SIZE * 1.35), 24
    width, height = int(COLS * cw + 2 * pad) // 2 * 2, (ROWS * ch + 2 * pad) // 2 * 2
    screen = pyte.Screen(COLS, ROWS)
    screen.set_mode(pyte.modes.LNM)
    stream = pyte.ByteStream(screen)

    def frame(note: str = "") -> bytes:
        im = Image.new("RGB", (width, height), "#1d2128")
        d = ImageDraw.Draw(im)
        for y in range(ROWS):
            for x in range(COLS):
                c = screen.buffer[y][x]
                if c.data.strip():
                    d.text((pad + x * cw, pad + y * ch), c.data, font=bold if c.bold else font,
                           fill=COLORS.get(c.fg, COLORS["default"]))
        if note:
            d.text((width - pad - font.getlength(note), height - pad - SIZE), note, font=font, fill="#e5c07b")
        return im.tobytes()

    ff = subprocess.Popen([
        imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-crf", "24", "-movflags", "+faststart", out], stdin=subprocess.PIPE)
    ends = [t for t, _ in events[1:]] + [events[-1][0] + 4]
    debt = 0.0
    for (t, data), end in zip(events, ends):
        stream.feed(data)
        gap = end - t
        note = f"waited {gap:.0f} s (shortened)" if gap > MAX_WAIT + 1.5 and end != ends[-1] else ""
        debt += min(gap, MAX_WAIT) if note else gap
        if (n := int(debt * FPS)) > 0:
            debt -= n / FPS
            image = frame(note)
            for _ in range(n):
                ff.stdin.write(image)
    ff.stdin.close()
    if ff.wait():
        sys.exit("ffmpeg failed")


if __name__ == "__main__":
    render(record(), sys.argv[1])
