"""Provider contract: any model, or none. No provider is paid for or called by default.

A provider turns a prompt into text, under a token limit and a timeout. ``OfflineProvider``
is the default: it is always unavailable, so the deterministic report is used. No provider
here reaches the network; a real one belongs in an adapter that the Product Owner authorises
(it may cost money) and that is wired at the composition root, never inside this package.
"""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Protocol


class ProviderError(RuntimeError):
    """The provider could not answer (unavailable, failed or too slow)."""


@dataclass(frozen=True, slots=True)
class Prompt:
    system: str
    data: str
    instruction: str

    def text(self) -> str:
        return f"{self.system}\n\n{self.data}\n\n{self.instruction}"


class Provider(Protocol):
    name: str

    def complete(self, prompt: Prompt, *, max_tokens: int) -> str: ...


class OfflineProvider:
    name = "offline"

    def complete(self, prompt: Prompt, *, max_tokens: int) -> str:
        raise ProviderError("no provider configured")


class ScriptedProvider:
    """Returns prepared answers in order: for tests and for validator evaluation."""

    def __init__(self, answers: Sequence[str | BaseException], name: str = "scripted") -> None:
        self.name = name
        self._answers = list(answers)
        self.calls = 0
        self.last_prompt: Prompt | None = None

    def complete(self, prompt: Prompt, *, max_tokens: int) -> str:
        self.calls += 1
        self.last_prompt = prompt
        answer = self._answers.pop(0) if self._answers else ""
        if isinstance(answer, BaseException):
            raise answer
        return answer


def call_with_timeout(
    provider: Provider, prompt: Prompt, *, max_tokens: int, timeout: float
) -> str:
    """Call a provider in a worker thread and give up after ``timeout`` seconds."""

    # The worker is not cancelled by a timeout: a real provider needs its own network timeout,
    # and the pool is created per call, so slow providers should be rate limited by the caller.
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(provider.complete, prompt, max_tokens=max_tokens)
    try:
        return future.result(timeout=timeout)
    except FutureTimeout:
        raise ProviderError("provider timed out") from None
    except ProviderError:
        raise
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # a provider failure is a fallback, never a crash
        raise ProviderError(type(exc).__name__) from None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
