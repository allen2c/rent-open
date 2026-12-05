"""Decode Nuxt's <script id="__NUXT_DATA__"> (devalue format) into plain JSON; used by Nuxt sites."""

from __future__ import annotations

import json
import re

NUXT_DATA = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
WRAPPERS = {"Reactive", "ShallowReactive", "Ref", "ShallowRef", "skipHydrate"}


def decode_nuxt_data(html: str) -> dict:
    """Revive the devalue array in <script id="__NUXT_DATA__"> into plain JSON."""
    match = NUXT_DATA.search(html)
    if not match:
        raise ValueError("no __NUXT_DATA__ in page")
    values = json.loads(match.group(1))
    memo: dict[int, object] = {}

    def revive(index):
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return None  # negative indexes are undefined / NaN / holes
        if index in memo:
            return memo[index]
        value = values[index]
        if isinstance(value, list) and value and isinstance(value[0], str):
            tag = value[0]
            if tag in WRAPPERS:
                out = revive(value[1])
            elif tag == "Set":
                out = [revive(i) for i in value[1:]]
            elif tag == "Map":
                out = {str(revive(k)): revive(v) for k, v in zip(value[1::2], value[2::2])}
            elif tag == "Date":
                out = value[1]
            else:  # EmptyRef, null, NuxtError, ...
                out = None
        elif isinstance(value, list):
            out = [revive(i) for i in value]
        elif isinstance(value, dict):
            out = {key: revive(i) for key, i in value.items()}
        else:
            out = value
        memo[index] = out
        return out

    return revive(0) or {}
