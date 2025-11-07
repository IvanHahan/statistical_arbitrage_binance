"""Utilities for waiting on conditions in integration tests."""

import asyncio
import time
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


async def wait_for_condition(
    condition: Callable[[], Awaitable[bool]],
    timeout: float = 30.0,
    interval: float = 0.5,
    description: str = "condition",
) -> bool:
    """Wait for an async condition to become true.

    Args:
        condition: Async callable that returns True when condition is met
        timeout: Maximum time to wait in seconds
        interval: Time between checks in seconds
        description: Description of what we're waiting for (for error messages)

    Returns:
        True if condition became true within timeout
        False if timeout exceeded

    Raises:
        asyncio.TimeoutError: If timeout exceeded
    """
    start_time = time.time()
    last_error = None

    while time.time() - start_time < timeout:
        try:
            if await condition():
                return True
        except Exception as e:
            last_error = e
            # Continue waiting even if there's an error

        await asyncio.sleep(interval)

    elapsed = time.time() - start_time
    error_msg = f"Timeout waiting for {description} after {elapsed:.1f}s" + (
        f": {last_error}" if last_error else ""
    )
    raise asyncio.TimeoutError(error_msg)


async def wait_for_value(
    getter: Callable[[], Awaitable[T]],
    target_value: T,
    timeout: float = 30.0,
    interval: float = 0.5,
    description: str = "value",
) -> T:
    """Wait for a value to match a target value.

    Args:
        getter: Async callable that returns the current value
        target_value: The value to wait for
        timeout: Maximum time to wait in seconds
        interval: Time between checks in seconds
        description: Description of what we're waiting for

    Returns:
        The matched value

    Raises:
        asyncio.TimeoutError: If timeout exceeded
    """

    async def condition():
        current = await getter()
        return current == target_value

    await wait_for_condition(condition, timeout, interval, description)
    return target_value


def wait_for_condition_sync(
    condition: Callable[[], bool],
    timeout: float = 30.0,
    interval: float = 0.5,
    description: str = "condition",
) -> bool:
    """Wait for a synchronous condition to become true.

    Args:
        condition: Callable that returns True when condition is met
        timeout: Maximum time to wait in seconds
        interval: Time between checks in seconds
        description: Description of what we're waiting for

    Returns:
        True if condition became true within timeout

    Raises:
        TimeoutError: If timeout exceeded
    """
    start_time = time.time()
    last_error = None

    while time.time() - start_time < timeout:
        try:
            if condition():
                return True
        except Exception as e:
            last_error = e
            # Continue waiting even if there's an error

        time.sleep(interval)

    elapsed = time.time() - start_time
    error_msg = f"Timeout waiting for {description} after {elapsed:.1f}s" + (
        f": {last_error}" if last_error else ""
    )
    raise TimeoutError(error_msg)


async def retry_async(
    func: Callable[..., Awaitable[T]],
    *args,
    max_attempts: int = 5,
    delay: float = 1.0,
    backoff: float = 2.0,
    description: str = "operation",
    **kwargs,
) -> T:
    """Retry an async function with exponential backoff.

    Args:
        func: Async function to call
        max_attempts: Maximum number of attempts
        delay: Initial delay between attempts
        backoff: Multiplier for delay after each attempt
        description: Description of operation (for logging)
        *args: Positional arguments for func
        **kwargs: Keyword arguments for func

    Returns:
        Result from func if it succeeds

    Raises:
        Exception: The last exception encountered if all attempts fail
    """
    current_delay = delay
    last_error = None

    for attempt in range(max_attempts):
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            last_error = e
            if attempt < max_attempts - 1:
                await asyncio.sleep(current_delay)
                current_delay *= backoff
            else:
                break

    raise Exception(
        f"Failed to {description} after {max_attempts} attempts: {last_error}"
    )


def retry_sync(
    func: Callable[..., T],
    *args,
    max_attempts: int = 5,
    delay: float = 1.0,
    backoff: float = 2.0,
    description: str = "operation",
    **kwargs,
) -> T:
    """Retry a synchronous function with exponential backoff.

    Args:
        func: Function to call
        max_attempts: Maximum number of attempts
        delay: Initial delay between attempts
        backoff: Multiplier for delay after each attempt
        description: Description of operation (for logging)
        *args: Positional arguments for func
        **kwargs: Keyword arguments for func

    Returns:
        Result from func if it succeeds

    Raises:
        Exception: The last exception encountered if all attempts fail
    """
    current_delay = delay
    last_error = None

    for attempt in range(max_attempts):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            last_error = e
            if attempt < max_attempts - 1:
                time.sleep(current_delay)
                current_delay *= backoff
            else:
                break

    raise Exception(
        f"Failed to {description} after {max_attempts} attempts: {last_error}"
    )
