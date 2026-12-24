import json
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path

import pytest


def first_line(stream, timeout):
    """Ждёт строку в потоке: select() в Windows не работает с pipe."""
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(stream.readline()), daemon=True).start()
    try:
        return lines.get(timeout=timeout)
    except queue.Empty:
        pytest.fail(f"Mock server did not start in {timeout} seconds")


@pytest.fixture
def upstreams():
    """Настоящие HTTP-соединения с теми же handlers, что используются Postman simulation."""
    if not shutil.which("node"):
        pytest.skip("Для HTTP-симуляций установите Node.js (в CI он есть)")
    processes = []
    urls = {}
    try:
        for name in ("fkn-wiki", "openai", "dsba"):
            path = Path("postman/mocks") / name / "default.js"
            process = subprocess.Popen(
                ["node", str(path)],
                env={**os.environ, "PORT": "0"},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            processes.append(process)
            line = first_line(process.stdout, timeout=5)
            assert line, "Mock server exited before listening"
            port = json.loads(line)["port"]
            urls[name] = f"http://127.0.0.1:{port}"
        yield urls
    finally:
        for process in processes:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
