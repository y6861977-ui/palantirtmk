from typing import Any

from pydantic import BaseModel, ConfigDict


class FrigateBaseModel(BaseModel):
    # validation errors end up in the logs and an input can hold a password
    model_config = ConfigDict(
        extra="forbid", protected_namespaces=(), hide_input_in_errors=True
    )

    def get_nested_object(self, path: str) -> Any:
        parts = path.split("/")
        obj = self
        for part in parts:
            if part == "config":
                continue

            if isinstance(obj, BaseModel):
                try:
                    obj = getattr(obj, part)
                except AttributeError:
                    return None
            elif isinstance(obj, dict):
                try:
                    obj = obj[part]
                except KeyError:
                    return None
            else:
                return None

        return obj
