"""Изолированные диагностические варианты Uvicorn worker."""  # noqa: INP001

import json
import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from fastid.core.workers import MyUvicornWorker


class AsyncioProbeWorker(MyUvicornWorker):
    CONFIG_KWARGS = {**MyUvicornWorker.CONFIG_KWARGS, "loop": "asyncio"}


class H11ProbeWorker(MyUvicornWorker):
    CONFIG_KWARGS = {**MyUvicornWorker.CONFIG_KWARGS, "http": "h11"}


class ProfiledUvicornWorker(MyUvicornWorker):
    """Low-frequency Python stack sampler for an isolated diagnostic run."""

    PROFILE_INTERVAL_SECONDS = 0.1

    def load_wsgi(self):
        # Import FastID before _serve() applies its access-log setting.  The
        # probe wrapper imports the app lazily, which would otherwise let
        # FastID's logging dictConfig re-enable uvicorn.access on first use.
        import fastid.core.app  # noqa: F401, PLC0415

        return super().load_wsgi()

    def init_process(self) -> None:
        self._profile_samples: Counter[tuple[str, ...]] = Counter()
        self._profile_stop = threading.Event()
        self._profile_thread = threading.Thread(target=self._sample_stacks, daemon=True)
        self._profile_thread.start()
        super().init_process()

    def _sample_stacks(self) -> None:
        main_thread_id = threading.main_thread().ident
        next_write = time.monotonic() + 10
        while not self._profile_stop.wait(self.PROFILE_INTERVAL_SECONDS):
            frame = sys._current_frames().get(main_thread_id)
            if frame is not None:
                stack = []
                while frame is not None:
                    code = frame.f_code
                    stack.append(f"{code.co_filename}:{frame.f_lineno}:{code.co_name}")
                    frame = frame.f_back
                self._profile_samples[tuple(reversed(stack))] += 1
            if time.monotonic() >= next_write:
                self._write_profile()
                next_write += 10
        self._write_profile()

    def _write_profile(self) -> None:
        output_dir = Path(os.getenv("FASTID_PROFILE_DIR", "/tmp"))
        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / f"benchmark-profile-{os.getpid()}.json"
        output.write_text(json.dumps({"samples": sum(self._profile_samples.values()), "stacks": [
            {"count": count, "frames": frames}
            for frames, count in self._profile_samples.most_common()
        ]}, indent=2) + "\n")
