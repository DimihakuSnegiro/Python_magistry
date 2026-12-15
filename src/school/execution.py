import asyncio
import math
import multiprocessing
import os
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from multiprocessing.connection import Connection
from types import TracebackType
from typing import Protocol

from .application import build_application
from .errors import (
    AnalysisFailure,
    InvalidCodeFailure,
    InvalidReportFailure,
    TransientAnalysisFailure,
)
from .jobs import TERMINAL_STATUSES, AnalysisJob, new_job
from .models import AnalysisContext, AnalysisReport, Submission
from .plugins import load_plugins
from .registry import AnalyzerRegistry
from .reports import validate_report
from .storage import JobRepository


class QueueFull(AnalysisFailure):
    pass


class AnalysisAdapter(Protocol):
    async def run(
        self,
        submission: Submission,
        analyzer_id: str,
        context: AnalysisContext,
    ) -> AnalysisReport: ...


def _analyze_process(
    connection: Connection,
    submission: Submission,
    analyzer_id: str,
    context: AnalysisContext,
    plugins: tuple[str, ...] = (),
) -> None:
    try:
        # Plugin возвращает отчёт через Pipe, его print не является журналом.
        with (
            open(os.devnull, "w", encoding="utf-8") as output,
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            registry = build_application().registry
            load_plugins(registry, plugins)
            analyzer = registry.create(analyzer_id)
            report = analyzer.analyze(submission, context)
            try:
                validate_report(report, submission, context)
            except AnalysisFailure:
                raise InvalidReportFailure("Неверная структура отчёта") from None
            connection.send(report)
    except SyntaxError:
        connection.send(InvalidCodeFailure("Недопустимый синтаксис кода"))
    except InvalidReportFailure:
        connection.send(InvalidReportFailure("Неверная структура отчёта"))
    except (TransientAnalysisFailure, OSError):
        connection.send(TransientAnalysisFailure("Зависимость временно недоступна"))
    except Exception:
        connection.send(AnalysisFailure("Ошибка анализатора или неверный отчёт"))
    finally:
        connection.close()


class ProcessAnalysisAdapter:
    def __init__(self, plugins: tuple[str, ...] = ()) -> None:
        self.plugins = plugins

    async def run(
        self,
        submission: Submission,
        analyzer_id: str,
        context: AnalysisContext,
    ) -> AnalysisReport:
        context_mp = multiprocessing.get_context("spawn")
        receiver, sender = context_mp.Pipe(duplex=False)
        arguments = (sender, submission, analyzer_id, context)
        process = context_mp.Process(
            target=_analyze_process,
            args=(*arguments, self.plugins) if self.plugins else arguments,
        )
        try:
            process.start()
            sender.close()
            while not receiver.poll():
                if not process.is_alive() and not receiver.poll():
                    raise AnalysisFailure(
                        "Процесс анализатора завершился без результата"
                    )
                await asyncio.sleep(0.01)
            result = receiver.recv()
            if isinstance(result, AnalysisFailure):
                raise result
            if not isinstance(result, AnalysisReport):
                raise AnalysisFailure(str(result))
            return result
        finally:
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join()
                process.close()
            receiver.close()
            sender.close()


@dataclass(frozen=True, slots=True)
class SlowAdapter:
    delay: float = 0.1
    mode: str = "delay"

    async def run(
        self,
        submission: Submission,
        analyzer_id: str,
        context: AnalysisContext,
    ) -> AnalysisReport:
        if self.mode == "hang":
            await asyncio.Event().wait()
        await asyncio.sleep(self.delay)
        if self.mode == "error":
            raise AnalysisFailure("Учебная ошибка адаптера")
        return await ProcessAnalysisAdapter().run(submission, analyzer_id, context)


class JobExecutor:
    def __init__(
        self,
        repository: JobRepository,
        registry: AnalyzerRegistry,
        adapter: AnalysisAdapter | None = None,
        *,
        concurrency_limit: int = 3,
        queue_limit: int = 20,
        timeout: float = 10,
    ) -> None:
        for value in (concurrency_limit, queue_limit):
            if type(value) is not int or value < 1:
                raise ValueError("Лимиты должны быть положительными целыми числами")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Тайм-аут должен быть конечным положительным числом")
        self.repository = repository
        self.registry = registry
        self.adapter = adapter if adapter is not None else ProcessAnalysisAdapter()
        self.concurrency_limit = concurrency_limit
        self.queue_limit = queue_limit
        self.timeout = timeout
        self._queue: deque[tuple[str, AnalysisContext]] = deque()
        self._available = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._workers: list[asyncio.Task[None]] = []
        self._running: dict[str, asyncio.Task[None]] = {}
        self._errors: list[BaseException] = []
        self._closed = False

    async def __aenter__(self) -> "JobExecutor":
        if self._workers or self._closed:
            raise AnalysisFailure("Исполнитель уже запускался")
        self._workers = [
            asyncio.create_task(self._worker()) for _ in range(self.concurrency_limit)
        ]
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    def submit(
        self,
        submission_id: str,
        analyzer_id: str,
        context: AnalysisContext,
        idempotency_key: str,
    ) -> AnalysisJob:
        if self._closed or not self._workers:
            raise AnalysisFailure("Исполнитель не запущен")
        self.registry.create(analyzer_id)
        submission = self.repository.get(submission_id)
        if submission is None:
            raise AnalysisFailure("Сдача не найдена")
        candidate = new_job(submission, analyzer_id, context, idempotency_key)
        if any(
            job.idempotency_key == idempotency_key
            for job in self.repository.list_jobs()
        ):
            return self.repository.create_job(candidate)
        if len(self._queue) >= self.queue_limit:
            raise QueueFull("Очередь анализа заполнена; сдача сохранена")
        job = self.repository.create_job(candidate)
        self._queue.append((job.job_id, context))
        self._idle.clear()
        self._available.set()
        return job

    def cancel(self, job_id: str) -> AnalysisJob:
        job = self.repository.request_cancel(job_id)
        if job.status == "pending":
            self._queue = deque(item for item in self._queue if item[0] != job_id)
            job = self.repository.change_status(job_id, "cancelled", "cancelled")
            self._set_idle()
        elif job_id in self._running:
            self._running[job_id].cancel()
        return job

    def _set_idle(self) -> None:
        if not self._queue and not self._running:
            self._idle.set()

    async def wait(self) -> None:
        await self._idle.wait()
        if self._errors:
            raise AnalysisFailure(f"Ошибка сохранения состояния: {self._errors[0]}")

    async def _watch_cancel(self, job_id: str, task: asyncio.Task[None]) -> None:
        while True:
            if self.repository.get_job(job_id).cancel_requested:
                task.cancel()
                return
            await asyncio.sleep(0.05)

    async def _run(self, job_id: str, context: AnalysisContext) -> None:
        job = self.repository.get_job(job_id)
        if job.status in TERMINAL_STATUSES:
            return
        if job.cancel_requested:
            self.repository.change_status(job_id, "cancelled", "cancelled")
            return
        self.repository.change_status(job_id, "running")
        watcher = asyncio.create_task(self._watch_cancel(job_id, self._running[job_id]))
        try:
            submission = self.repository.get(job.submission_id)
            if submission is None:
                raise AnalysisFailure("Сдача не найдена")
            async with asyncio.timeout(self.timeout):
                report = await self.adapter.run(submission, job.analyzer_id, context)
            validate_report(report, submission, context)
            analyzer = self.registry.create(job.analyzer_id)
            if (report.analyzer_id, report.analyzer_version) != (
                analyzer.analyzer_id,
                analyzer.analyzer_version,
            ):
                raise AnalysisFailure("Результат другого анализатора или версии")
            if self.repository.get_job(job_id).cancel_requested:
                raise asyncio.CancelledError
            self.repository.complete(job_id, report)
        except asyncio.CancelledError:
            self.repository.change_status(job_id, "cancelled", "cancelled")
            raise
        except TimeoutError:
            self.repository.change_status(
                job_id, "timed_out", "timeout", "Время анализа истекло"
            )
        except Exception as error:
            if self.repository.get_job(job_id).cancel_requested:
                self.repository.change_status(job_id, "cancelled", "cancelled")
            else:
                self.repository.change_status(
                    job_id, "failed", "analysis_error", str(error)
                )
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def _worker(self) -> None:
        while True:
            await self._available.wait()
            if not self._queue:
                self._available.clear()
                continue
            job_id, context = self._queue.popleft()
            if not self._queue:
                self._available.clear()
            task = asyncio.create_task(self._run(job_id, context))
            self._running[job_id] = task
            (result,) = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, BaseException) and not isinstance(
                result, asyncio.CancelledError
            ):
                self._errors.append(result)
            del self._running[job_id]
            self._set_idle()

    async def close(self) -> None:
        self._closed = True
        try:
            for job_id, _ in list(self._queue):
                self.cancel(job_id)
            for job_id in list(self._running):
                self.cancel(job_id)
            await self.wait()
        finally:
            running = list(self._running.values())
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            for worker in self._workers:
                worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)
