import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

from shared import read_performance as metrics
from shared.worker_capacity import available_mib, parallel_limit


@dataclass(frozen=True)
class QueueSnapshot:
    worker_count: int
    queued_count: int
    processing_count: int
    queued_ids: tuple[int, ...]
    processing_ids: tuple[int, ...]
    oldest_wait_seconds: float = 0.0
    parallel_limit: int = 0


class DocumentTaskQueue:
    def __init__(self, worker_count: int, handler: Callable[[int], None]) -> None:
        self.worker_count = max(1, min(int(worker_count), 10))
        self.handler = handler
        self._queue: queue.Queue[int | None] = queue.Queue()
        self._lock = threading.Lock()
        self._capacity = threading.Condition(self._lock)
        self._queued_ids: dict[int, float] = {}
        self._processing_ids: set[int] = set()
        self._workers: list[threading.Thread] = []
        self._stopping = False

    def start(self) -> None:
        if self._workers:
            return
        for index in range(self.worker_count):
            worker = threading.Thread(
                target=self._worker_loop,
                name=f"doc-worker-{index + 1}",
                daemon=True,
            )
            worker.start()
            self._workers.append(worker)

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            # Sentinels follow every accepted job. Do not silently abandon an
            # upload or replace a worker still executing a provider call.
            for _ in self._workers:
                self._queue.put(None)
        for worker in self._workers:
            worker.join()
        self._workers.clear()

    def enqueue(self, document_id: int) -> bool:
        with self._lock:
            if self._stopping or document_id in self._queued_ids or document_id in self._processing_ids:
                return False
            self._queued_ids[document_id] = time.monotonic()
            metrics.count("ocr_accepted")
            self._queue.put(document_id)
        return True

    def snapshot(self) -> QueueSnapshot:
        with self._lock:
            return QueueSnapshot(
                worker_count=self.worker_count,
                queued_count=len(self._queued_ids),
                processing_count=len(self._processing_ids),
                queued_ids=tuple(sorted(self._queued_ids)),
                processing_ids=tuple(sorted(self._processing_ids)),
                oldest_wait_seconds=(time.monotonic() - next(iter(self._queued_ids.values()))
                                     if self._queued_ids else 0.0),
                parallel_limit=parallel_limit(self.worker_count, available_mib()),
            )

    def _worker_loop(self) -> None:
        while True:
            document_id = self._queue.get()
            if document_id is None:
                self._queue.task_done()
                break

            with self._capacity:
                # Workers holding a job still count as queued until admitted.
                # Even at low memory one worker continues draining the queue.
                if len(self._processing_ids) >= parallel_limit(self.worker_count, available_mib()):
                    metrics.count("ocr_memory_pause")
                while (next(iter(self._queued_ids)) != document_id or
                       len(self._processing_ids) >= parallel_limit(self.worker_count, available_mib())):
                    self._capacity.wait(timeout=1.0)
                started = time.monotonic()
                queued_at = self._queued_ids.pop(document_id)
                self._processing_ids.add(document_id)
                self._capacity.notify_all()
                waiting = len(self._queued_ids)
                running = len(self._processing_ids)
            wait_ms = int((started - queued_at) * 1000)
            metrics.count("ocr_wait_ms", wait_ms)

            try:
                self.handler(document_id)
            except Exception as exc:
                metrics.count("ocr_handler_errors")
                print(f"[doc-worker] processing failed: {type(exc).__name__}")
            finally:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                with self._capacity:
                    self._processing_ids.discard(document_id)
                    self._capacity.notify_all()
                self._queue.task_done()
                metrics.count("ocr_finished")
                metrics.count("ocr_run_ms", elapsed_ms)
                metrics.emit({"ocr_queued": waiting, "ocr_running": running,
                              "ocr_wait_ms": wait_ms, "ocr_run_ms": elapsed_ms})
