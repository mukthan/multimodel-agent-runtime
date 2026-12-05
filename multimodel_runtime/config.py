from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Union

import yaml

from multimodel_runtime.schema import FleetConfig


def load_config(path: Union[str, Path]) -> FleetConfig:
    path = Path(path)
    raw = yaml.safe_load(path.read_text()) or {}
    return FleetConfig.model_validate(raw)


def dump_config(config: FleetConfig) -> str:
    payload: Dict[str, Any] = config.model_dump(mode="json", exclude_none=True)
    return yaml.safe_dump(payload, sort_keys=False)

