import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.studio_run_out import StudioRunOut


T = TypeVar("T", bound="StudioConversationGroupOut")


@_attrs_define
class StudioConversationGroupOut:
    """A conversation's turns folded into one row of the grouped
    list. `matching_turns` is how many turns the list's filters
    matched — the conversation is listed when any one does — and equals
    `turns` when nothing is filtered. `latest` is the latest turn *overall*,
    not the latest match, so its status says how the chat stands now.

        Attributes:
            conversation_id (str):
            failed_turns (int):
            first_at (datetime.datetime):
            flow_id (str):
            flow_name (str):
            last_active_at (datetime.datetime):
            latest (StudioRunOut): A run as the executions list sees it: `RunOut` plus the flow's name,
                how the run started, and how many steps have been recorded so far.

                The usage rollup is the run row's own (`record_run_status`, terminal
                transition): server truth, where a client-side sum drifts once steps page.
                It reads zero until the run ends; the header falls back to the step sum.
            matching_turns (int):
            tokens_in (int):
            tokens_out (int):
            total_cost_usd (float):
            turns (int):
            duration_ms (Union[Unset, int]):  Default: 0.
            end_user_id (Union[None, Unset, str]):
            flagged_turns (Union[Unset, int]):  Default: 0.
            last_reply (Union[None, Unset, str]):
            metered_steps (Union[Unset, int]):  Default: 0.
            pinned_steps (Union[Unset, int]):  Default: 0.
            rated_down (Union[Unset, int]):  Default: 0.
            rated_up (Union[Unset, int]):  Default: 0.
            step_count (Union[Unset, int]):  Default: 0.
            title (Union[None, Unset, str]):
            unpriced_steps (Union[Unset, int]):  Default: 0.
    """

    conversation_id: str
    failed_turns: int
    first_at: datetime.datetime
    flow_id: str
    flow_name: str
    last_active_at: datetime.datetime
    latest: "StudioRunOut"
    matching_turns: int
    tokens_in: int
    tokens_out: int
    total_cost_usd: float
    turns: int
    duration_ms: Union[Unset, int] = 0
    end_user_id: Union[None, Unset, str] = UNSET
    flagged_turns: Union[Unset, int] = 0
    last_reply: Union[None, Unset, str] = UNSET
    metered_steps: Union[Unset, int] = 0
    pinned_steps: Union[Unset, int] = 0
    rated_down: Union[Unset, int] = 0
    rated_up: Union[Unset, int] = 0
    step_count: Union[Unset, int] = 0
    title: Union[None, Unset, str] = UNSET
    unpriced_steps: Union[Unset, int] = 0
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        conversation_id = self.conversation_id

        failed_turns = self.failed_turns

        first_at = self.first_at.isoformat()

        flow_id = self.flow_id

        flow_name = self.flow_name

        last_active_at = self.last_active_at.isoformat()

        latest = self.latest.to_dict()

        matching_turns = self.matching_turns

        tokens_in = self.tokens_in

        tokens_out = self.tokens_out

        total_cost_usd = self.total_cost_usd

        turns = self.turns

        duration_ms = self.duration_ms

        end_user_id: Union[None, Unset, str]
        if isinstance(self.end_user_id, Unset):
            end_user_id = UNSET
        else:
            end_user_id = self.end_user_id

        flagged_turns = self.flagged_turns

        last_reply: Union[None, Unset, str]
        if isinstance(self.last_reply, Unset):
            last_reply = UNSET
        else:
            last_reply = self.last_reply

        metered_steps = self.metered_steps

        pinned_steps = self.pinned_steps

        rated_down = self.rated_down

        rated_up = self.rated_up

        step_count = self.step_count

        title: Union[None, Unset, str]
        if isinstance(self.title, Unset):
            title = UNSET
        else:
            title = self.title

        unpriced_steps = self.unpriced_steps

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "conversation_id": conversation_id,
                "failed_turns": failed_turns,
                "first_at": first_at,
                "flow_id": flow_id,
                "flow_name": flow_name,
                "last_active_at": last_active_at,
                "latest": latest,
                "matching_turns": matching_turns,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "total_cost_usd": total_cost_usd,
                "turns": turns,
            }
        )
        if duration_ms is not UNSET:
            field_dict["duration_ms"] = duration_ms
        if end_user_id is not UNSET:
            field_dict["end_user_id"] = end_user_id
        if flagged_turns is not UNSET:
            field_dict["flagged_turns"] = flagged_turns
        if last_reply is not UNSET:
            field_dict["last_reply"] = last_reply
        if metered_steps is not UNSET:
            field_dict["metered_steps"] = metered_steps
        if pinned_steps is not UNSET:
            field_dict["pinned_steps"] = pinned_steps
        if rated_down is not UNSET:
            field_dict["rated_down"] = rated_down
        if rated_up is not UNSET:
            field_dict["rated_up"] = rated_up
        if step_count is not UNSET:
            field_dict["step_count"] = step_count
        if title is not UNSET:
            field_dict["title"] = title
        if unpriced_steps is not UNSET:
            field_dict["unpriced_steps"] = unpriced_steps

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.studio_run_out import StudioRunOut

        d = dict(src_dict)
        conversation_id = d.pop("conversation_id")

        failed_turns = d.pop("failed_turns")

        first_at = isoparse(d.pop("first_at"))

        flow_id = d.pop("flow_id")

        flow_name = d.pop("flow_name")

        last_active_at = isoparse(d.pop("last_active_at"))

        latest = StudioRunOut.from_dict(d.pop("latest"))

        matching_turns = d.pop("matching_turns")

        tokens_in = d.pop("tokens_in")

        tokens_out = d.pop("tokens_out")

        total_cost_usd = d.pop("total_cost_usd")

        turns = d.pop("turns")

        duration_ms = d.pop("duration_ms", UNSET)

        def _parse_end_user_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        end_user_id = _parse_end_user_id(d.pop("end_user_id", UNSET))

        flagged_turns = d.pop("flagged_turns", UNSET)

        def _parse_last_reply(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        last_reply = _parse_last_reply(d.pop("last_reply", UNSET))

        metered_steps = d.pop("metered_steps", UNSET)

        pinned_steps = d.pop("pinned_steps", UNSET)

        rated_down = d.pop("rated_down", UNSET)

        rated_up = d.pop("rated_up", UNSET)

        step_count = d.pop("step_count", UNSET)

        def _parse_title(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        title = _parse_title(d.pop("title", UNSET))

        unpriced_steps = d.pop("unpriced_steps", UNSET)

        studio_conversation_group_out = cls(
            conversation_id=conversation_id,
            failed_turns=failed_turns,
            first_at=first_at,
            flow_id=flow_id,
            flow_name=flow_name,
            last_active_at=last_active_at,
            latest=latest,
            matching_turns=matching_turns,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            total_cost_usd=total_cost_usd,
            turns=turns,
            duration_ms=duration_ms,
            end_user_id=end_user_id,
            flagged_turns=flagged_turns,
            last_reply=last_reply,
            metered_steps=metered_steps,
            pinned_steps=pinned_steps,
            rated_down=rated_down,
            rated_up=rated_up,
            step_count=step_count,
            title=title,
            unpriced_steps=unpriced_steps,
        )

        studio_conversation_group_out.additional_properties = d
        return studio_conversation_group_out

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
