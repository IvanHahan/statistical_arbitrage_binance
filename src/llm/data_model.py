from typing import Generic, List, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class ThoughtfulResponse(BaseModel, Generic[T]):
    reasoning: List[str]
    result: T
