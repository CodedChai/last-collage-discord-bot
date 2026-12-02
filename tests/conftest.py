import os

os.environ["TESTING"] = "1"


# aiohttp 3.14 added a required ``stream_writer`` argument to ClientResponse,
# which aioresponses (<=0.7.9) does not pass yet. Patch in a compatible
# response class until aioresponses ships a fix.
import inspect
from types import SimpleNamespace

import aiohttp
import aioresponses.core as _aioresponses_core

if "stream_writer" in inspect.signature(aiohttp.ClientResponse.__init__).parameters:

    class _CompatClientResponse(aiohttp.ClientResponse):
        def __init__(self, *args, **kwargs):
            kwargs.setdefault("stream_writer", SimpleNamespace(output_size=0))
            super().__init__(*args, **kwargs)

    _aioresponses_core.ClientResponse = _CompatClientResponse
