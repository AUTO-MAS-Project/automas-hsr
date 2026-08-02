from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Config(BaseModel):
    """Plugin-level config entrypoint; M7A settings belong to HSR records."""

    model_config = ConfigDict(extra="forbid")
