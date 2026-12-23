import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.error_details_out import ErrorDetailsOut
    from ..models.plan_step_out import PlanStepOut
    from ..models.studio_test_run_out_error_type_0 import StudioTestRunOutErrorType0
    from ..models.studio_test_run_out_metadata_type_0 import StudioTestRunOutMetadataType0


T = TypeVar("T", bound="StudioTestRunOut")


@_attrs_define
class StudioTestRunOut:
    """A started editor run plus the plan it runs: every
    step and how it gets its output, the same answer `POST …/run-plan` gives
    before the run is started.

        Attributes:
            completed_at (Union[None, datetime.datetime]):
            created_at (datetime.datetime):
            error (Union['StudioTestRunOutErrorType0', None]):
            flow_id (str):
            flow_name (str):
            flow_version (int):
            id (str):
            started_at (Union[None, datetime.datetime]):
            status (str):
            step_count (int):
            tokens_in (int):
            tokens_out (int):
            total_cost_usd (float):
            trace_id (str):
            trigger_type (str):
            trust_status (str):
            conversation_id (Union[None, Unset, str]):
            end_user_id (Union[None, Unset, str]):
            error_details (Union['ErrorDetailsOut', None, Unset]):
            generated_flow (Union[Unset, bool]):  Default: False.
            metadata (Union['StudioTestRunOutMetadataType0', None, Unset]):
            metered_steps (Union[Unset, int]):  Default: 0.
            output_ref (Union[None, Unset, str]):
            pinned_steps (Union[Unset, int]):  Default: 0.
            plan (Union[Unset, list['PlanStepOut']]):
            replay_of_run_id (Union[None, Unset, str]):
            replay_scope (Union[None, Unset, str]):
            replay_step (Union[None, Unset, str]):
            stopped_by (Union[None, Unset, str]):
            stopped_by_name (Union[None, Unset, str]):
            turn (Union[None, Unset, int]):
            unpriced_steps (Union[Unset, int]):  Default: 0.
    """

    completed_at: Union[None, datetime.datetime]
    created_at: datetime.datetime
    error: Union["StudioTestRunOutErrorType0", None]
    flow_id: str
    flow_name: str
    flow_version: int
    id: str
    started_at: Union[None, datetime.datetime]
    status: str
    step_count: int
    tokens_in: int
    tokens_out: int
    total_cost_usd: float
    trace_id: str
    trigger_type: str
    trust_status: str
    conversation_id: Union[None, Unset, str] = UNSET
    end_user_id: Union[None, Unset, str] = UNSET
    error_details: Union["ErrorDetailsOut", None, Unset] = UNSET
    generated_flow: Union[Unset, bool] = False
    metadata: Union["StudioTestRunOutMetadataType0", None, Unset] = UNSET
    metered_steps: Union[Unset, int] = 0
    output_ref: Union[None, Unset, str] = UNSET
    pinned_steps: Union[Unset, int] = 0
    plan: Union[Unset, list["PlanStepOut"]] = UNSET
    replay_of_run_id: Union[None, Unset, str] = UNSET
    replay_scope: Union[None, Unset, str] = UNSET
    replay_step: Union[None, Unset, str] = UNSET
    stopped_by: Union[None, Unset, str] = UNSET
    stopped_by_name: Union[None, Unset, str] = UNSET
    turn: Union[None, Unset, int] = UNSET
    unpriced_steps: Union[Unset, int] = 0
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        from ..models.error_details_out import ErrorDetailsOut
        from ..models.studio_test_run_out_error_type_0 import StudioTestRunOutErrorType0
        from ..models.studio_test_run_out_metadata_type_0 import StudioTestRunOutMetadataType0

        completed_at: Union[None, str]
        if isinstance(self.completed_at, datetime.datetime):
            completed_at = self.completed_at.isoformat()
        else:
            completed_at = self.completed_at

        created_at = self.created_at.isoformat()

        error: Union[None, dict[str, Any]]
        if isinstance(self.error, StudioTestRunOutErrorType0):
            error = self.error.to_dict()
        else:
            error = self.error

        flow_id = self.flow_id

        flow_name = self.flow_name

        flow_version = self.flow_version

        id = self.id

        started_at: Union[None, str]
        if isinstance(self.started_at, datetime.datetime):
            started_at = self.started_at.isoformat()
        else:
            started_at = self.started_at

        status = self.status

        step_count = self.step_count

        tokens_in = self.tokens_in

        tokens_out = self.tokens_out

        total_cost_usd = self.total_cost_usd

        trace_id = self.trace_id

        trigger_type = self.trigger_type

        trust_status = self.trust_status

        conversation_id: Union[None, Unset, str]
        if isinstance(self.conversation_id, Unset):
            conversation_id = UNSET
        else:
            conversation_id = self.conversation_id

        end_user_id: Union[None, Unset, str]
        if isinstance(self.end_user_id, Unset):
            end_user_id = UNSET
        else:
            end_user_id = self.end_user_id

        error_details: Union[None, Unset, dict[str, Any]]
        if isinstance(self.error_details, Unset):
            error_details = UNSET
        elif isinstance(self.error_details, ErrorDetailsOut):
            error_details = self.error_details.to_dict()
        else:
            error_details = self.error_details

        generated_flow = self.generated_flow

        metadata: Union[None, Unset, dict[str, Any]]
        if isinstance(self.metadata, Unset):
            metadata = UNSET
        elif isinstance(self.metadata, StudioTestRunOutMetadataType0):
            metadata = self.metadata.to_dict()
        else:
            metadata = self.metadata

        metered_steps = self.metered_steps

        output_ref: Union[None, Unset, str]
        if isinstance(self.output_ref, Unset):
            output_ref = UNSET
        else:
            output_ref = self.output_ref

        pinned_steps = self.pinned_steps

        plan: Union[Unset, list[dict[str, Any]]] = UNSET
        if not isinstance(self.plan, Unset):
            plan = []
            for plan_item_data in self.plan:
                plan_item = plan_item_data.to_dict()
                plan.append(plan_item)

        replay_of_run_id: Union[None, Unset, str]
        if isinstance(self.replay_of_run_id, Unset):
            replay_of_run_id = UNSET
        else:
            replay_of_run_id = self.replay_of_run_id

        replay_scope: Union[None, Unset, str]
        if isinstance(self.replay_scope, Unset):
            replay_scope = UNSET
        else:
            replay_scope = self.replay_scope

        replay_step: Union[None, Unset, str]
        if isinstance(self.replay_step, Unset):
            replay_step = UNSET
        else:
            replay_step = self.replay_step

        stopped_by: Union[None, Unset, str]
        if isinstance(self.stopped_by, Unset):
            stopped_by = UNSET
        else:
            stopped_by = self.stopped_by

        stopped_by_name: Union[None, Unset, str]
        if isinstance(self.stopped_by_name, Unset):
            stopped_by_name = UNSET
        else:
            stopped_by_name = self.stopped_by_name

        turn: Union[None, Unset, int]
        if isinstance(self.turn, Unset):
            turn = UNSET
        else:
            turn = self.turn

        unpriced_steps = self.unpriced_steps

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "completed_at": completed_at,
                "created_at": created_at,
                "error": error,
                "flow_id": flow_id,
                "flow_name": flow_name,
                "flow_version": flow_version,
                "id": id,
                "started_at": started_at,
                "status": status,
                "step_count": step_count,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "total_cost_usd": total_cost_usd,
                "trace_id": trace_id,
                "trigger_type": trigger_type,
                "trust_status": trust_status,
            }
        )
        if conversation_id is not UNSET:
            field_dict["conversation_id"] = conversation_id
        if end_user_id is not UNSET:
            field_dict["end_user_id"] = end_user_id
        if error_details is not UNSET:
            field_dict["error_details"] = error_details
        if generated_flow is not UNSET:
            field_dict["generated_flow"] = generated_flow
        if metadata is not UNSET:
            field_dict["metadata"] = metadata
        if metered_steps is not UNSET:
            field_dict["metered_steps"] = metered_steps
        if output_ref is not UNSET:
            field_dict["output_ref"] = output_ref
        if pinned_steps is not UNSET:
            field_dict["pinned_steps"] = pinned_steps
        if plan is not UNSET:
            field_dict["plan"] = plan
        if replay_of_run_id is not UNSET:
            field_dict["replay_of_run_id"] = replay_of_run_id
        if replay_scope is not UNSET:
            field_dict["replay_scope"] = replay_scope
        if replay_step is not UNSET:
            field_dict["replay_step"] = replay_step
        if stopped_by is not UNSET:
            field_dict["stopped_by"] = stopped_by
        if stopped_by_name is not UNSET:
            field_dict["stopped_by_name"] = stopped_by_name
        if turn is not UNSET:
            field_dict["turn"] = turn
        if unpriced_steps is not UNSET:
            field_dict["unpriced_steps"] = unpriced_steps

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.error_details_out import ErrorDetailsOut
        from ..models.plan_step_out import PlanStepOut
        from ..models.studio_test_run_out_error_type_0 import StudioTestRunOutErrorType0
        from ..models.studio_test_run_out_metadata_type_0 import StudioTestRunOutMetadataType0

        d = dict(src_dict)

        def _parse_completed_at(data: object) -> Union[None, datetime.datetime]:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                completed_at_type_0 = isoparse(data)

                return completed_at_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, datetime.datetime], data)

        completed_at = _parse_completed_at(d.pop("completed_at"))

        created_at = isoparse(d.pop("created_at"))

        def _parse_error(data: object) -> Union["StudioTestRunOutErrorType0", None]:
            if data is None:
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                error_type_0 = StudioTestRunOutErrorType0.from_dict(data)

                return error_type_0
            except:  # noqa: E722
                pass
            return cast(Union["StudioTestRunOutErrorType0", None], data)

        error = _parse_error(d.pop("error"))

        flow_id = d.pop("flow_id")

        flow_name = d.pop("flow_name")

        flow_version = d.pop("flow_version")

        id = d.pop("id")

        def _parse_started_at(data: object) -> Union[None, datetime.datetime]:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                started_at_type_0 = isoparse(data)

                return started_at_type_0
            except:  # noqa: E722
                pass
            return cast(Union[None, datetime.datetime], data)

        started_at = _parse_started_at(d.pop("started_at"))

        status = d.pop("status")

        step_count = d.pop("step_count")

        tokens_in = d.pop("tokens_in")

        tokens_out = d.pop("tokens_out")

        total_cost_usd = d.pop("total_cost_usd")

        trace_id = d.pop("trace_id")

        trigger_type = d.pop("trigger_type")

        trust_status = d.pop("trust_status")

        def _parse_conversation_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        conversation_id = _parse_conversation_id(d.pop("conversation_id", UNSET))

        def _parse_end_user_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        end_user_id = _parse_end_user_id(d.pop("end_user_id", UNSET))

        def _parse_error_details(data: object) -> Union["ErrorDetailsOut", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                error_details_type_0 = ErrorDetailsOut.from_dict(data)

                return error_details_type_0
            except:  # noqa: E722
                pass
            return cast(Union["ErrorDetailsOut", None, Unset], data)

        error_details = _parse_error_details(d.pop("error_details", UNSET))

        generated_flow = d.pop("generated_flow", UNSET)

        def _parse_metadata(data: object) -> Union["StudioTestRunOutMetadataType0", None, Unset]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                metadata_type_0 = StudioTestRunOutMetadataType0.from_dict(data)

                return metadata_type_0
            except:  # noqa: E722
                pass
            return cast(Union["StudioTestRunOutMetadataType0", None, Unset], data)

        metadata = _parse_metadata(d.pop("metadata", UNSET))

        metered_steps = d.pop("metered_steps", UNSET)

        def _parse_output_ref(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        output_ref = _parse_output_ref(d.pop("output_ref", UNSET))

        pinned_steps = d.pop("pinned_steps", UNSET)

        plan = []
        _plan = d.pop("plan", UNSET)
        for plan_item_data in _plan or []:
            plan_item = PlanStepOut.from_dict(plan_item_data)

            plan.append(plan_item)

        def _parse_replay_of_run_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        replay_of_run_id = _parse_replay_of_run_id(d.pop("replay_of_run_id", UNSET))

        def _parse_replay_scope(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        replay_scope = _parse_replay_scope(d.pop("replay_scope", UNSET))

        def _parse_replay_step(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        replay_step = _parse_replay_step(d.pop("replay_step", UNSET))

        def _parse_stopped_by(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        stopped_by = _parse_stopped_by(d.pop("stopped_by", UNSET))

        def _parse_stopped_by_name(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        stopped_by_name = _parse_stopped_by_name(d.pop("stopped_by_name", UNSET))

        def _parse_turn(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        turn = _parse_turn(d.pop("turn", UNSET))

        unpriced_steps = d.pop("unpriced_steps", UNSET)

        studio_test_run_out = cls(
            completed_at=completed_at,
            created_at=created_at,
            error=error,
            flow_id=flow_id,
            flow_name=flow_name,
            flow_version=flow_version,
            id=id,
            started_at=started_at,
            status=status,
            step_count=step_count,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            total_cost_usd=total_cost_usd,
            trace_id=trace_id,
            trigger_type=trigger_type,
            trust_status=trust_status,
            conversation_id=conversation_id,
            end_user_id=end_user_id,
            error_details=error_details,
            generated_flow=generated_flow,
            metadata=metadata,
            metered_steps=metered_steps,
            output_ref=output_ref,
            pinned_steps=pinned_steps,
            plan=plan,
            replay_of_run_id=replay_of_run_id,
            replay_scope=replay_scope,
            replay_step=replay_step,
            stopped_by=stopped_by,
            stopped_by_name=stopped_by_name,
            turn=turn,
            unpriced_steps=unpriced_steps,
        )

        studio_test_run_out.additional_properties = d
        return studio_test_run_out

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
