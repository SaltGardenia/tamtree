"""The runtime wire contract, as an importable facade.

The generated tree under `tamtree.runtime.v1` is protoc's shape, regenerated
wholesale on every contract change, and pinning a consumer's imports to it would
make every regeneration a potential rename. Import from here instead.

The `.proto` source lives in this package's `proto/`; `make proto` at the repo
root regenerates `src/tamtree/`, which is committed so a consumer needs no
protoc toolchain to install the wheel.
"""

from tamtree.runtime.v1.runtime_pb2 import (
    AppRef,
    BinaryRef,
    CancelRequest,
    CancelResponse,
    ExecuteRequest,
    ExecuteResponse,
    ExecutionError,
    ExecutionResult,
    ExecutionSpec,
    HealthRequest,
    HealthResponse,
    Heartbeat,
    InlineCode,
    IsolationReport,
    Language,
    Limits,
    LogLine,
    LogStream,
    NetworkLevel,
    ObjectRef,
    ServingStatus,
    SubmitRequest,
    SubmitResponse,
    WatchRequest,
    WatchResponse,
)
from tamtree.runtime.v1.runtime_pb2_grpc import (
    RuntimeServiceServicer,
    RuntimeServiceStub,
    add_RuntimeServiceServicer_to_server,
)

__version__ = "0.1.0"

#: The major this generated tree speaks. The agent advertises it in
#: `HealthResponse.contract_version` and the client refuses to dispatch to a
#: major it does not know — so it is declared here, once, rather than
#: written out by hand at each end.
CONTRACT_VERSION = 1

__all__ = [
    "CONTRACT_VERSION",
    "AppRef",
    "BinaryRef",
    "CancelRequest",
    "CancelResponse",
    "ExecuteRequest",
    "ExecuteResponse",
    "ExecutionError",
    "ExecutionResult",
    "ExecutionSpec",
    "HealthRequest",
    "HealthResponse",
    "Heartbeat",
    "InlineCode",
    "IsolationReport",
    "Language",
    "Limits",
    "LogLine",
    "LogStream",
    "NetworkLevel",
    "ObjectRef",
    "RuntimeServiceServicer",
    "RuntimeServiceStub",
    "ServingStatus",
    "SubmitRequest",
    "SubmitResponse",
    "WatchRequest",
    "WatchResponse",
    "__version__",
    "add_RuntimeServiceServicer_to_server",
]
