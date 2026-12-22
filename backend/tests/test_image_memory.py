"""The image caps glibc's malloc arenas (Dockerfile ENV MALLOC_ARENA_MAX).

Without the cap every concurrently running thread gets its own arena, and arenas are never
returned: after a burst of threads (a slow upstream pinning the anyio workers) the freed JSON
buffers stay resident in each arena and RSS ratchets up with flat live objects. This checks that
the Dockerfile still sets the cap and that, with it, 32 threads parsing JSON at once share at
most that many arenas (glibc's malloc_info counts them).
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"

CHILD = r"""
import ctypes, json, threading
libc = ctypes.CDLL("libc.so.6")
libc.open_memstream.restype = ctypes.c_void_p
libc.open_memstream.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t)]
libc.malloc_info.argtypes = [ctypes.c_int, ctypes.c_void_p]
libc.fclose.argtypes = [ctypes.c_void_p]
doc = json.dumps({"items": [{"k": str(i) * 20, "v": list(range(10))} for i in range(20000)]})
barrier = threading.Barrier(32)

def work():
    barrier.wait()
    for _ in range(3):
        json.loads(doc)

threads = [threading.Thread(target=work) for _ in range(32)]
for t in threads:
    t.start()
for t in threads:
    t.join()
buf, size = ctypes.c_char_p(), ctypes.c_size_t()
f = libc.open_memstream(ctypes.byref(buf), ctypes.byref(size))
libc.malloc_info(0, f)
libc.fclose(f)
print(ctypes.string_at(buf, size.value).decode().count("<heap nr="))
"""


def runtime_env() -> dict[str, str]:
    """ENV of the Dockerfile's runtime stage."""
    stage = DOCKERFILE.read_text().split(" AS runtime", 1)[1]
    out = {}
    for block in re.findall(r"^ENV ((?:.*\\\n)*.*)$", stage, re.M):
        for k, v in re.findall(r"([A-Z_][A-Z0-9_]*)=(\S+)", block):
            out[k] = v
    return out


def arenas(env: dict[str, str]) -> int:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("MALLOC_")}
    res = subprocess.run(
        [sys.executable, "-c", CHILD],
        env={**clean, **env},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return int(res.stdout.strip())


def test_dockerfile_caps_malloc_arenas():
    assert runtime_env().get("MALLOC_ARENA_MAX") == "2"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="glibc malloc only")
def test_arena_cap_holds_under_a_thread_burst():
    cap = int(runtime_env()["MALLOC_ARENA_MAX"])
    assert arenas({"MALLOC_ARENA_MAX": str(cap)}) <= cap
