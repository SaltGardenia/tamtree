import datetime
from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field
from dateutil.parser import isoparse

from ..models.assistant_session_out_status import AssistantSessionOutStatus

T = TypeVar("T", bound="AssistantSessionOut")


@_attrs_define
class AssistantSessionOut:
    """
    Attributes:
        conversation_id (str):
        created_at (datetime.datetime):
        id (str):
        last_active_at (datetime.datetime):
        status (AssistantSessionOutStatus):
        title (str):
    """

    conversation_id: str
    created_at: datetime.datetime
    id: str
    last_active_at: datetime.datetime
    status: AssistantSessionOutStatus
    title: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        conversation_id = self.conversation_id

        created_at = self.created_at.isoformat()

        id = self.id

        last_active_at = self.last_active_at.isoformat()

        status = self.status.value

        title = self.title

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "conversation_id": conversation_id,
                "created_at": created_at,
                "id": id,
                "last_active_at": last_active_at,
                "status": status,
                "title": title,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        conversation_id = d.pop("conversation_id")

        created_at = isoparse(d.pop("created_at"))

        id = d.pop("id")

        last_active_at = isoparse(d.pop("last_active_at"))

        status = AssistantSessionOutStatus(d.pop("status"))

        title = d.pop("title")

        assistant_session_out = cls(
            conversation_id=conversation_id,
            created_at=created_at,
            id=id,
            last_active_at=last_active_at,
            status=status,
            title=title,
        )

        assistant_session_out.additional_properties = d
        return assistant_session_out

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
