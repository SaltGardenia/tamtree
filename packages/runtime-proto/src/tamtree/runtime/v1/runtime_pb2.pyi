from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Language(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    LANGUAGE_UNSPECIFIED: _ClassVar[Language]
    LANGUAGE_PYTHON: _ClassVar[Language]
    LANGUAGE_NODE: _ClassVar[Language]

class NetworkLevel(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    NETWORK_LEVEL_UNSPECIFIED: _ClassVar[NetworkLevel]
    NETWORK_LEVEL_OFF: _ClassVar[NetworkLevel]
    NETWORK_LEVEL_ALLOWLIST: _ClassVar[NetworkLevel]
    NETWORK_LEVEL_FULL: _ClassVar[NetworkLevel]

class LogStream(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    LOG_STREAM_UNSPECIFIED: _ClassVar[LogStream]
    LOG_STREAM_STDOUT: _ClassVar[LogStream]
    LOG_STREAM_STDERR: _ClassVar[LogStream]

class ServingStatus(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    SERVING_STATUS_UNSPECIFIED: _ClassVar[ServingStatus]
    SERVING_STATUS_SERVING: _ClassVar[ServingStatus]
    SERVING_STATUS_NOT_SERVING: _ClassVar[ServingStatus]
    SERVING_STATUS_STARTING: _ClassVar[ServingStatus]
LANGUAGE_UNSPECIFIED: Language
LANGUAGE_PYTHON: Language
LANGUAGE_NODE: Language
NETWORK_LEVEL_UNSPECIFIED: NetworkLevel
NETWORK_LEVEL_OFF: NetworkLevel
NETWORK_LEVEL_ALLOWLIST: NetworkLevel
NETWORK_LEVEL_FULL: NetworkLevel
LOG_STREAM_UNSPECIFIED: LogStream
LOG_STREAM_STDOUT: LogStream
LOG_STREAM_STDERR: LogStream
SERVING_STATUS_UNSPECIFIED: ServingStatus
SERVING_STATUS_SERVING: ServingStatus
SERVING_STATUS_NOT_SERVING: ServingStatus
SERVING_STATUS_STARTING: ServingStatus

class ExecutionSpec(_message.Message):
    __slots__ = ("workspace_id", "idempotency_key", "inline", "app", "input_json", "input_ref", "limits", "binaries")
    WORKSPACE_ID_FIELD_NUMBER: _ClassVar[int]
    IDEMPOTENCY_KEY_FIELD_NUMBER: _ClassVar[int]
    INLINE_FIELD_NUMBER: _ClassVar[int]
    APP_FIELD_NUMBER: _ClassVar[int]
    INPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    INPUT_REF_FIELD_NUMBER: _ClassVar[int]
    LIMITS_FIELD_NUMBER: _ClassVar[int]
    BINARIES_FIELD_NUMBER: _ClassVar[int]
    workspace_id: str
    idempotency_key: str
    inline: InlineCode
    app: AppRef
    input_json: bytes
    input_ref: ObjectRef
    limits: Limits
    binaries: _containers.RepeatedCompositeFieldContainer[BinaryRef]
    def __init__(self, workspace_id: _Optional[str] = ..., idempotency_key: _Optional[str] = ..., inline: _Optional[_Union[InlineCode, _Mapping]] = ..., app: _Optional[_Union[AppRef, _Mapping]] = ..., input_json: _Optional[bytes] = ..., input_ref: _Optional[_Union[ObjectRef, _Mapping]] = ..., limits: _Optional[_Union[Limits, _Mapping]] = ..., binaries: _Optional[_Iterable[_Union[BinaryRef, _Mapping]]] = ...) -> None: ...

class InlineCode(_message.Message):
    __slots__ = ("language", "source", "package_set_hash")
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_SET_HASH_FIELD_NUMBER: _ClassVar[int]
    language: Language
    source: str
    package_set_hash: str
    def __init__(self, language: _Optional[_Union[Language, str]] = ..., source: _Optional[str] = ..., package_set_hash: _Optional[str] = ...) -> None: ...

class AppRef(_message.Message):
    __slots__ = ("app_id", "version", "entrypoint")
    APP_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    ENTRYPOINT_FIELD_NUMBER: _ClassVar[int]
    app_id: str
    version: str
    entrypoint: str
    def __init__(self, app_id: _Optional[str] = ..., version: _Optional[str] = ..., entrypoint: _Optional[str] = ...) -> None: ...

class Limits(_message.Message):
    __slots__ = ("timeout_s", "memory_mb", "allow_network", "network", "egress_allowlist")
    TIMEOUT_S_FIELD_NUMBER: _ClassVar[int]
    MEMORY_MB_FIELD_NUMBER: _ClassVar[int]
    ALLOW_NETWORK_FIELD_NUMBER: _ClassVar[int]
    NETWORK_FIELD_NUMBER: _ClassVar[int]
    EGRESS_ALLOWLIST_FIELD_NUMBER: _ClassVar[int]
    timeout_s: int
    memory_mb: int
    allow_network: bool
    network: NetworkLevel
    egress_allowlist: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, timeout_s: _Optional[int] = ..., memory_mb: _Optional[int] = ..., allow_network: _Optional[bool] = ..., network: _Optional[_Union[NetworkLevel, str]] = ..., egress_allowlist: _Optional[_Iterable[str]] = ...) -> None: ...

class ObjectRef(_message.Message):
    __slots__ = ("url", "size_bytes", "sha256")
    URL_FIELD_NUMBER: _ClassVar[int]
    SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    url: str
    size_bytes: int
    sha256: str
    def __init__(self, url: _Optional[str] = ..., size_bytes: _Optional[int] = ..., sha256: _Optional[str] = ...) -> None: ...

class BinaryRef(_message.Message):
    __slots__ = ("name", "mime_type", "url", "size_bytes")
    NAME_FIELD_NUMBER: _ClassVar[int]
    MIME_TYPE_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    name: str
    mime_type: str
    url: str
    size_bytes: int
    def __init__(self, name: _Optional[str] = ..., mime_type: _Optional[str] = ..., url: _Optional[str] = ..., size_bytes: _Optional[int] = ...) -> None: ...

class ExecutionResult(_message.Message):
    __slots__ = ("ok", "output_json", "output_ref", "error", "duration_ms", "deduplicated", "binaries", "stdout_tail", "stderr_tail")
    OK_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_REF_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    DURATION_MS_FIELD_NUMBER: _ClassVar[int]
    DEDUPLICATED_FIELD_NUMBER: _ClassVar[int]
    BINARIES_FIELD_NUMBER: _ClassVar[int]
    STDOUT_TAIL_FIELD_NUMBER: _ClassVar[int]
    STDERR_TAIL_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    output_json: bytes
    output_ref: ObjectRef
    error: ExecutionError
    duration_ms: int
    deduplicated: bool
    binaries: _containers.RepeatedCompositeFieldContainer[BinaryRef]
    stdout_tail: str
    stderr_tail: str
    def __init__(self, ok: _Optional[bool] = ..., output_json: _Optional[bytes] = ..., output_ref: _Optional[_Union[ObjectRef, _Mapping]] = ..., error: _Optional[_Union[ExecutionError, _Mapping]] = ..., duration_ms: _Optional[int] = ..., deduplicated: _Optional[bool] = ..., binaries: _Optional[_Iterable[_Union[BinaryRef, _Mapping]]] = ..., stdout_tail: _Optional[str] = ..., stderr_tail: _Optional[str] = ...) -> None: ...

class ExecutionError(_message.Message):
    __slots__ = ("code", "message", "retryable")
    CODE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    RETRYABLE_FIELD_NUMBER: _ClassVar[int]
    code: str
    message: str
    retryable: bool
    def __init__(self, code: _Optional[str] = ..., message: _Optional[str] = ..., retryable: _Optional[bool] = ...) -> None: ...

class ExecuteRequest(_message.Message):
    __slots__ = ("spec",)
    SPEC_FIELD_NUMBER: _ClassVar[int]
    spec: ExecutionSpec
    def __init__(self, spec: _Optional[_Union[ExecutionSpec, _Mapping]] = ...) -> None: ...

class ExecuteResponse(_message.Message):
    __slots__ = ("result",)
    RESULT_FIELD_NUMBER: _ClassVar[int]
    result: ExecutionResult
    def __init__(self, result: _Optional[_Union[ExecutionResult, _Mapping]] = ...) -> None: ...

class SubmitRequest(_message.Message):
    __slots__ = ("spec",)
    SPEC_FIELD_NUMBER: _ClassVar[int]
    spec: ExecutionSpec
    def __init__(self, spec: _Optional[_Union[ExecutionSpec, _Mapping]] = ...) -> None: ...

class SubmitResponse(_message.Message):
    __slots__ = ("job_id",)
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    def __init__(self, job_id: _Optional[str] = ...) -> None: ...

class WatchRequest(_message.Message):
    __slots__ = ("job_id", "from_seq")
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    FROM_SEQ_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    from_seq: int
    def __init__(self, job_id: _Optional[str] = ..., from_seq: _Optional[int] = ...) -> None: ...

class WatchResponse(_message.Message):
    __slots__ = ("seq", "log", "result", "heartbeat")
    SEQ_FIELD_NUMBER: _ClassVar[int]
    LOG_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    HEARTBEAT_FIELD_NUMBER: _ClassVar[int]
    seq: int
    log: LogLine
    result: ExecutionResult
    heartbeat: Heartbeat
    def __init__(self, seq: _Optional[int] = ..., log: _Optional[_Union[LogLine, _Mapping]] = ..., result: _Optional[_Union[ExecutionResult, _Mapping]] = ..., heartbeat: _Optional[_Union[Heartbeat, _Mapping]] = ...) -> None: ...

class LogLine(_message.Message):
    __slots__ = ("stream", "text", "emitted_at_ms")
    STREAM_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    EMITTED_AT_MS_FIELD_NUMBER: _ClassVar[int]
    stream: LogStream
    text: str
    emitted_at_ms: int
    def __init__(self, stream: _Optional[_Union[LogStream, str]] = ..., text: _Optional[str] = ..., emitted_at_ms: _Optional[int] = ...) -> None: ...

class Heartbeat(_message.Message):
    __slots__ = ("elapsed_ms",)
    ELAPSED_MS_FIELD_NUMBER: _ClassVar[int]
    elapsed_ms: int
    def __init__(self, elapsed_ms: _Optional[int] = ...) -> None: ...

class CancelRequest(_message.Message):
    __slots__ = ("job_id", "reason")
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    reason: str
    def __init__(self, job_id: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class CancelResponse(_message.Message):
    __slots__ = ("cancelled",)
    CANCELLED_FIELD_NUMBER: _ClassVar[int]
    cancelled: bool
    def __init__(self, cancelled: _Optional[bool] = ...) -> None: ...

class HealthRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class HealthResponse(_message.Message):
    __slots__ = ("status", "contract_version", "agent_version", "isolation")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CONTRACT_VERSION_FIELD_NUMBER: _ClassVar[int]
    AGENT_VERSION_FIELD_NUMBER: _ClassVar[int]
    ISOLATION_FIELD_NUMBER: _ClassVar[int]
    status: ServingStatus
    contract_version: int
    agent_version: str
    isolation: IsolationReport
    def __init__(self, status: _Optional[_Union[ServingStatus, str]] = ..., contract_version: _Optional[int] = ..., agent_version: _Optional[str] = ..., isolation: _Optional[_Union[IsolationReport, _Mapping]] = ...) -> None: ...

class IsolationReport(_message.Message):
    __slots__ = ("runtime_class", "network_policy_enforced", "seccomp_enforced", "read_only_root_fs")
    RUNTIME_CLASS_FIELD_NUMBER: _ClassVar[int]
    NETWORK_POLICY_ENFORCED_FIELD_NUMBER: _ClassVar[int]
    SECCOMP_ENFORCED_FIELD_NUMBER: _ClassVar[int]
    READ_ONLY_ROOT_FS_FIELD_NUMBER: _ClassVar[int]
    runtime_class: str
    network_policy_enforced: bool
    seccomp_enforced: bool
    read_only_root_fs: bool
    def __init__(self, runtime_class: _Optional[str] = ..., network_policy_enforced: _Optional[bool] = ..., seccomp_enforced: _Optional[bool] = ..., read_only_root_fs: _Optional[bool] = ...) -> None: ...
