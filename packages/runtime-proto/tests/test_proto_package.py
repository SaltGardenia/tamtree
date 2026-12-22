"""The contract's shape, asserted from the facade consumers actually import.

These are not tests of protobuf. They pin the handful of contract properties
the rest of the design leans on, so that regenerating the stubs from an edited
`.proto` cannot quietly move one of them: a field renumbered or an enum's zero
value renamed is a wire break.
"""

import tempfile
from pathlib import Path

import tamtree_runtime_proto as rt
from google.protobuf import descriptor_pb2
from grpc_tools import protoc

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROTO_ROOT = PACKAGE_ROOT / "proto"
PROTO_FILE = PROTO_ROOT / "tamtree" / "runtime" / "v1" / "runtime.proto"


def test_version_and_contract_major() -> None:
    assert rt.__version__ == "0.1.0"
    # The major the health handshake advertises. Bumping it is a deliberate act
    # that breaks every pinned client, which is the point.
    assert rt.CONTRACT_VERSION == 1


def _shape(file: descriptor_pb2.FileDescriptorProto) -> dict[str, object]:
    """What a wire break would change: every message's fields by number, name,
    type and label, every enum's values, every service's methods."""
    return {
        "messages": {
            m.name: sorted((f.number, f.name, f.type, f.label, f.type_name) for f in m.field)
            for m in file.message_type
        },
        "enums": {e.name: sorted((v.number, v.name) for v in e.value) for e in file.enum_type},
        "services": {
            s.name: sorted((m.name, m.input_type, m.output_type) for m in s.method)
            for s in file.service
        },
    }


def test_committed_stubs_match_the_proto() -> None:
    """The `.proto` is the source of truth and the stubs are committed beside it.
    An edit to one without regenerating the other (`make proto`) fails here."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "runtime.pb"
        code = protoc.main(
            ["protoc", f"-I{PROTO_ROOT}", f"--descriptor_set_out={out}", str(PROTO_FILE)]
        )
        assert code == 0, "protoc could not compile runtime.proto"
        compiled = descriptor_pb2.FileDescriptorSet.FromString(out.read_bytes()).file[0]
    committed = descriptor_pb2.FileDescriptorProto()
    rt.ExecutionSpec.DESCRIPTOR.file.CopyToProto(committed)
    assert _shape(compiled) == _shape(committed)


def test_enums_reserve_zero_for_unspecified() -> None:
    """Proto3 has no field presence for enums: an unset value reads as zero. If
    zero meant `PYTHON`, a client that forgot to set the language would run one,
    rather than being told it forgot."""
    assert rt.Language.LANGUAGE_UNSPECIFIED == 0
    assert rt.LogStream.LOG_STREAM_UNSPECIFIED == 0
    assert rt.ServingStatus.SERVING_STATUS_UNSPECIFIED == 0


def test_execution_spec_carries_no_secret_material() -> None:
    """Nothing on this wire is a credential (see the header of runtime.proto):
    the platform mounts a workspace's scoped secret into the pod instead. This
    test is the one that fails when someone adds the convenient field."""
    fields = {f.name for f in rt.ExecutionSpec.DESCRIPTOR.fields}
    assert fields == {
        "workspace_id",
        "idempotency_key",
        "inline",
        "app",
        "input_json",
        "input_ref",
        "limits",
        "binaries",
    }


def test_the_payload_is_json_bytes_not_a_struct() -> None:
    """`google.protobuf.Struct` stores every number as a double, so `{"n": 2}`
    round-trips to `{"n": 2.0}` and the two drivers stop agreeing about a
    customer's data. The payload is JSON at both ends already."""
    for message, field in ((rt.ExecutionSpec, "input_json"), (rt.ExecutionResult, "output_json")):
        descriptor = message.DESCRIPTOR.fields_by_name[field]
        assert descriptor.type == descriptor.TYPE_BYTES


def test_target_is_a_oneof_so_an_execution_is_one_thing() -> None:
    """Inline code and an App reference are alternatives, not a pair — the
    ambiguity of both-set is removed at the type level rather than in a
    validator each end would have to write."""
    oneofs = {o.name for o in rt.ExecutionSpec.DESCRIPTOR.oneofs}
    assert oneofs == {"target"}


def test_network_level_is_carried_as_a_level_not_a_bool() -> None:
    """`allow_network` alone cannot distinguish "anywhere" from "these hosts",
    and only one of those is bounded by `egress_allowlist`. The level is
    authoritative; the bool is the derived view Tamtree's own `ToolLimits`
    exposes as a property."""
    assert rt.NetworkLevel.NETWORK_LEVEL_UNSPECIFIED == 0
    names = {v.name for v in rt.NetworkLevel.DESCRIPTOR.values}
    assert names == {
        "NETWORK_LEVEL_UNSPECIFIED",
        "NETWORK_LEVEL_OFF",
        "NETWORK_LEVEL_ALLOWLIST",
        "NETWORK_LEVEL_FULL",
    }
    fields = {f.name for f in rt.Limits.DESCRIPTOR.fields}
    assert {"network", "allow_network", "egress_allowlist"} <= fields


def test_error_code_is_a_string_for_forward_compatibility() -> None:
    """Tamtree derives an error's category from its dotted prefix, so a newer
    agent's unknown code still classifies on an older client. An enum here
    would have turned that into an unknown-value problem."""
    code = rt.ExecutionError.DESCRIPTOR.fields_by_name["code"]
    assert code.type == code.TYPE_STRING


def test_service_exposes_the_five_v1_rpcs() -> None:
    from tamtree.runtime.v1 import runtime_pb2

    service = runtime_pb2.DESCRIPTOR.services_by_name["RuntimeService"]
    assert {m.name for m in service.methods} == {
        "Execute",
        "Submit",
        "Watch",
        "Cancel",
        "Health",
    }
    # Watch is the only server-streaming method: it is how a long job's logs and
    # heartbeats reach an activity that re-attaches by `job_id`.
    assert [m.name for m in service.methods if m.server_streaming] == ["Watch"]
