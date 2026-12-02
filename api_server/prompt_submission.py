from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from aiohttp import web


@dataclass
class PromptSubmitContext:
    request: web.Request
    original_json: Dict[str, Any]
    prompt: Dict[str, Any]
    prompt_id: str
    number: float
    outputs_to_execute: Optional[List[str]]
    extra_data: Dict[str, Any]
    client_id: Optional[str]
    partial_execution_targets: Optional[List[str]]
