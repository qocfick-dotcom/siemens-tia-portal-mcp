from __future__ import annotations

from typing import Dict, List


class SuperPLCPrompts:
    def list_prompts(self) -> List[Dict[str, object]]:
        return [
            {
                "name": "superplc_analyze_block_prompt",
                "description": "Guide the assistant to analyze PLC block code safely",
                "arguments": [
                    {"name": "block_name", "description": "Target block name", "required": True},
                    {"name": "network_index", "description": "Optional network index", "required": False},
                ],
            }
        ]
