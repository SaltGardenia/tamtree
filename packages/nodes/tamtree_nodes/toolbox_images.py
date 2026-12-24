"""Toolbox images shipped with core (capability packs B1).

httpx is the first: it probes web hosts and reports what answers (status,
title, server, content type, redirects). It sends ordinary requests, so it is
not intrusive. Pinned to the upstream image by digest; a version change is a
new digest in a reviewed commit.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field
from tamtree_plugin_sdk.toolbox import ToolboxLimits

__all__ = ["TOOLBOX_IMAGES", "HttpxImage", "HttpxParams"]

#: Longest stdout line a parser reads; anything longer is skipped, not parsed.
MAX_LINE = 256 * 1024

#: The fields of an httpx JSON line an item keeps. The rest (raw DNS answers,
#: word counts, resolver lists) is noise for a flow and grows the run.
_HTTPX_FIELDS = (
    "url",
    "input",
    "host",
    "port",
    "scheme",
    "path",
    "method",
    "status_code",
    "title",
    "webserver",
    "content_type",
    "content_length",
    "location",
    "tech",
    "failed",
    "time",
)


class HttpxParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    follow_redirects: bool = False
    tech_detect: bool = False
    timeout_s: int = Field(default=10, ge=1, le=60)
    retries: int = Field(default=1, ge=0, le=3)


class HttpxImage:
    name: ClassVar[str] = "httpx"
    image: ClassVar[str] = (
        # projectdiscovery/httpx v1.13.1, multi-arch index digest.
        "projectdiscovery/httpx@sha256:2dece1996bc88c191c0ec179c9fb4c8d04e3df5abb69584ee13a907ff0200360"
    )
    license: ClassVar[str] = "MIT"
    network: ClassVar[Literal["none", "targets"]] = "targets"
    intrusive: ClassVar[bool] = False
    limits: ClassVar[ToolboxLimits] = ToolboxLimits(timeout_s=300, memory_mb=256, cpus=1.0)
    params_model: ClassVar[type[BaseModel]] = HttpxParams

    def command(self, *, params: BaseModel, hosts: Sequence[str]) -> list[str]:
        assert isinstance(params, HttpxParams)
        rate = str(max(1, int(self.limits.requests_per_s)))
        argv = [
            "-u",
            ",".join(hosts),
            "-json",
            "-silent",
            "-nc",
            "-duc",
            "-sc",
            "-title",
            "-server",
            "-ct",
            "-cl",
            "-location",
            "-timeout",
            str(params.timeout_s),
            "-retries",
            str(params.retries),
            "-rl",
            rate,
            "-t",
            str(self.limits.concurrency),
        ]
        if params.follow_redirects:
            argv.append("-fr")
        if params.tech_detect:
            argv.append("-td")
        return argv

    def parse(self, stdout: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{") or len(line) > MAX_LINE:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                items.append({key: data[key] for key in _HTTPX_FIELDS if key in data})
        return items


TOOLBOX_IMAGES = [HttpxImage()]
