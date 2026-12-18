from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.assistant_session_out import AssistantSessionOut


T = TypeVar("T", bound="AssistantMessageAccepted")


@_attrs_define
class AssistantMessageAccepted:
    """`/api/conversations/{id}/message`'s answer, plus the topic.

    Attributes:
        run_id (str):
        session (AssistantSessionOut):
        disposition (Union[None, Unset, str]):
        message_id (Union[None, Unset, str]):
    """

    run_id: str
    session: "AssistantSessionOut"
    disposition: Union[None, Unset, str] = UNSET
    message_id: Union[None, Unset, str] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        run_id = self.run_id

        session = self.session.to_dict()

        disposition: Union[None, Unset, str]
        if isinstance(self.disposition, Unset):
            disposition = UNSET
        else:
            disposition = self.disposition

        message_id: Union[None, Unset, str]
        if isinstance(self.message_id, Unset):
            message_id = UNSET
        else:
            message_id = self.message_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "run_id": run_id,
                "session": session,
            }
        )
        if disposition is not UNSET:
            field_dict["disposition"] = disposition
        if message_id is not UNSET:
            field_dict["message_id"] = message_id

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.assistant_session_out import AssistantSessionOut

        d = dict(src_dict)
        run_id = d.pop("run_id")

        session = AssistantSessionOut.from_dict(d.pop("session"))

        def _parse_disposition(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        disposition = _parse_disposition(d.pop("disposition", UNSET))

        def _parse_message_id(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        message_id = _parse_message_id(d.pop("message_id", UNSET))

        assistant_message_accepted = cls(
            run_id=run_id,
            session=session,
            disposition=disposition,
            message_id=message_id,
        )

        assistant_message_accepted.additional_properties = d
        return assistant_message_accepted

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
