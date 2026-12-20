from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.assistant_out import AssistantOut


T = TypeVar("T", bound="AssistantResetOut")


@_attrs_define
class AssistantResetOut:
    """
    Attributes:
        assistant (AssistantOut):
        topics_deleted (int):
    """

    assistant: "AssistantOut"
    topics_deleted: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        assistant = self.assistant.to_dict()

        topics_deleted = self.topics_deleted

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "assistant": assistant,
                "topics_deleted": topics_deleted,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.assistant_out import AssistantOut

        d = dict(src_dict)
        assistant = AssistantOut.from_dict(d.pop("assistant"))

        topics_deleted = d.pop("topics_deleted")

        assistant_reset_out = cls(
            assistant=assistant,
            topics_deleted=topics_deleted,
        )

        assistant_reset_out.additional_properties = d
        return assistant_reset_out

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
