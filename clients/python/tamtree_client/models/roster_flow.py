from collections.abc import Mapping
from typing import Any, TypeVar, Union

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="RosterFlow")


@_attrs_define
class RosterFlow:
    """
    Attributes:
        flow_id (str):
        name (str):
        tool_id (str):
        description (Union[Unset, str]):  Default: ''.
    """

    flow_id: str
    name: str
    tool_id: str
    description: Union[Unset, str] = ""
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        flow_id = self.flow_id

        name = self.name

        tool_id = self.tool_id

        description = self.description

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "flow_id": flow_id,
                "name": name,
                "tool_id": tool_id,
            }
        )
        if description is not UNSET:
            field_dict["description"] = description

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        flow_id = d.pop("flow_id")

        name = d.pop("name")

        tool_id = d.pop("tool_id")

        description = d.pop("description", UNSET)

        roster_flow = cls(
            flow_id=flow_id,
            name=name,
            tool_id=tool_id,
            description=description,
        )

        roster_flow.additional_properties = d
        return roster_flow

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
